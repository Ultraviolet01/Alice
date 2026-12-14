"""Telegram channel (python-telegram-bot, long polling)."""
from __future__ import annotations

import logging

from telegram import BotCommand, ReplyKeyboardMarkup, ReplyKeyboardRemove, Update
from telegram.constants import ChatAction
from telegram.ext import Application, ContextTypes, MessageHandler, filters

from ..core import BUTTON_ROWS, Alice
from telegram.constants import ParseMode
from telegram.error import BadRequest, Forbidden, RetryAfter, TelegramError

from . import DeliveryError, plain_text, split_message, telegram_html

log = logging.getLogger(__name__)

COMMANDS = [
    BotCommand("find", "Find jobs that match you"),
    BotCommand("profile", "See your tailored profile"),
    BotCommand("proposal", "Write an application, e.g. /proposal 1 for job 1"),
    BotCommand("email", "Cold email a company, e.g. /email 1 for job 1"),
    BotCommand("applied", "Tell Alice you applied, e.g. /applied 1"),
    BotCommand("daily", "Daily job updates, e.g. /daily 08:00"),
    BotCommand("practice", "Practise an interview, client call or salary talk"),
    BotCommand("update", "Tell Alice something new about you"),
    BotCommand("help", "Everything Alice can do"),
    BotCommand("start", "Start, or say hi"),
]

MAIN_BUTTONS = ReplyKeyboardMarkup(BUTTON_ROWS, resize_keyboard=True, is_persistent=True,
                                   input_field_placeholder="Tap a button or type a message")


async def send_formatted(bot, chat_id: int, text: str, reply_markup=None) -> None:
    """Send with Telegram formatting; if Telegram can't parse it, send the plain text instead.
    reply_markup (the buttons) goes on the last chunk."""
    chunks = split_message(text, 3500)  # room for the HTML tags
    for n, chunk in enumerate(chunks):
        markup = reply_markup if n == len(chunks) - 1 else None
        try:
            await bot.send_message(chat_id=chat_id, text=telegram_html(chunk), parse_mode=ParseMode.HTML,
                                   disable_web_page_preview=True, reply_markup=markup)
        except BadRequest as e:
            if "parse" not in str(e).lower() and "entit" not in str(e).lower():
                raise
            await bot.send_message(chat_id=chat_id, text=plain_text(chunk), disable_web_page_preview=True,
                                   reply_markup=markup)


def buttons_for(alice: Alice, chat_id) -> object | None:
    """The main buttons once a profile is ready; hidden while setting up or mid-practice."""
    wants = alice.wants_buttons("telegram", str(chat_id))
    if wants is None:
        return None
    return MAIN_BUTTONS if wants else ReplyKeyboardRemove()


def build_application(alice: Alice, token: str) -> Application:
    app = Application.builder().token(token).build()

    async def reply_all(update: Update, replies: list[str]) -> None:
        chat_id = update.effective_chat.id
        markup = buttons_for(alice, chat_id)
        for n, reply in enumerate(replies):
            await send_formatted(app.bot, chat_id, reply, markup if n == len(replies) - 1 else None)

    async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.message or not update.message.text:
            return
        await update.effective_chat.send_action(ChatAction.TYPING)
        replies = await alice.handle("telegram", str(update.effective_chat.id), update.message.text)
        await reply_all(update, replies)

    async def on_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        doc = update.message.document
        await update.effective_chat.send_message("Reading your file...")
        await update.effective_chat.send_action(ChatAction.TYPING)
        if doc.file_size and doc.file_size > 10 * 1024 * 1024:
            await update.effective_chat.send_message("That file is over 10 MB. Please send a smaller PDF or Word file.")
            return
        tg_file = await doc.get_file()
        data = bytes(await tg_file.download_as_bytearray())
        replies = await alice.handle_document(
            "telegram", str(update.effective_chat.id), doc.file_name or "", data, doc.mime_type or ""
        )
        await reply_all(update, replies)

    async def on_other(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if update.message:
            await update.message.reply_text(
                "I can read text messages and CVs sent as PDF or Word files. Send /help to see what I can do."
            )

    async def on_group(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        # Profiles and CVs are private, so Alice never works inside group chats.
        if update.message:
            await update.message.reply_text(
                "For your privacy I only chat one-to-one. Message me directly to get started."
            )

    private = filters.ChatType.PRIVATE
    app.add_handler(MessageHandler(private & filters.TEXT, on_text))  # commands included; Alice parses them
    app.add_handler(MessageHandler(private & filters.Document.ALL, on_document))
    app.add_handler(MessageHandler(private & ~filters.TEXT & ~filters.Document.ALL & ~filters.StatusUpdate.ALL, on_other))
    # In groups, only answer commands, and only to point people to a private chat.
    app.add_handler(MessageHandler(filters.ChatType.GROUPS & filters.COMMAND, on_group))
    return app


async def set_commands(app: Application) -> None:
    try:
        await app.bot.set_my_commands(COMMANDS)
    except Exception as e:  # not fatal
        log.warning("couldn't set Telegram commands: %s", e)


def make_sender(app: Application):
    async def send(chat_id: str, text: str) -> None:
        try:
            await send_formatted(app.bot, int(chat_id), text)
        except Forbidden as e:  # the user blocked the bot or deleted the chat
            raise DeliveryError(f"Telegram: {e}", permanent=True) from e
        except RetryAfter as e:
            raise DeliveryError(f"Telegram rate limit: {e}") from e
        except TelegramError as e:
            raise DeliveryError(f"Telegram: {e}") from e
    return send
