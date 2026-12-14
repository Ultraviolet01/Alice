"""Telegram channel (python-telegram-bot, long polling)."""
from __future__ import annotations

import logging

from telegram import BotCommand, Update
from telegram.constants import ChatAction
from telegram.ext import Application, ContextTypes, MessageHandler, filters

from ..core import Alice
from telegram.constants import ParseMode
from telegram.error import BadRequest, Forbidden, RetryAfter, TelegramError

from . import DeliveryError, plain_text, split_message, telegram_html

log = logging.getLogger(__name__)

COMMANDS = [
    BotCommand("start", "Set up your profile"),
    BotCommand("profile", "See your tailored profile"),
    BotCommand("find", "Find matching opportunities"),
    BotCommand("proposal", "Write a proposal (e.g. /proposal 2)"),
    BotCommand("daily", "Daily updates (e.g. /daily 08:00, /daily off)"),
    BotCommand("practice", "Practise: interview, client, salary, networking"),
    BotCommand("update", "Tell Alice something new about you"),
    BotCommand("menu", "Everything Alice can do"),
]


async def send_formatted(bot, chat_id: int, text: str) -> None:
    """Send with Telegram formatting; if Telegram can't parse it, send the plain text instead."""
    for chunk in split_message(text, 3500):  # room for the HTML tags
        try:
            await bot.send_message(chat_id=chat_id, text=telegram_html(chunk), parse_mode=ParseMode.HTML,
                                   disable_web_page_preview=True)
        except BadRequest as e:
            if "parse" not in str(e).lower() and "entit" not in str(e).lower():
                raise
            await bot.send_message(chat_id=chat_id, text=plain_text(chunk), disable_web_page_preview=True)


def build_application(alice: Alice, token: str) -> Application:
    app = Application.builder().token(token).build()

    async def reply_all(update: Update, replies: list[str]) -> None:
        for reply in replies:
            await send_formatted(app.bot, update.effective_chat.id, reply)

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
                "I can read text messages and CVs sent as PDF or Word files. Type /menu to see what I can do."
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
