"""Daily updates and check-ins: every 30 seconds, send the digest to users whose chosen time has
come, and any follow-up question that is due.

A digest only counts as sent once the channel confirms delivery. Temporary failures are
retried; after a few failed rounds (or a permanent failure such as the user blocking the
bot) Alice gives up for that day instead of retrying forever.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
from typing import Awaitable, Callable

from .channels import DeliveryError, mask_id
from .config import settings
from .core import Alice

log = logging.getLogger(__name__)

Sender = Callable[[str, str], Awaitable[None]]  # (chat_id, text); raises DeliveryError on failure

WHATSAPP_WINDOW = 24 * 3600 - 15 * 60  # stay inside Meta's 24-hour customer-service window
SEND_ATTEMPTS = 3       # tries per round, with a short backoff
MAX_FAILED_ROUNDS = 3   # rounds (ticks) before giving up for the day


_failed_rounds: dict[tuple[str, str], int] = {}  # (user_key, day) -> failed rounds


async def run_scheduler(alice: Alice, senders: dict[str, Sender], interval: float = 30) -> None:
    log.info("Daily-update scheduler started for channels: %s", ", ".join(senders))
    last_prune = 0.0
    while True:
        try:
            await tick(alice, senders)
            await checkin_tick(alice, senders)
            now = asyncio.get_running_loop().time()
            if not last_prune or now - last_prune > 3600:  # hourly: delete messages past retention
                removed = alice.db.prune_messages(settings.message_retention_days)
                if removed:
                    log.info("deleted %d old chat messages", removed)
                alice.db.prune_processed(7)  # Meta stops retrying a webhook within a week
                last_prune = now
        except Exception:
            log.exception("scheduler tick failed")
        await asyncio.sleep(interval)


async def deliver(send: Sender, chat_id: str, text: str, attempts: int = SEND_ATTEMPTS,
                  backoff: float = 2.0) -> None:
    for attempt in range(1, attempts + 1):
        try:
            await send(chat_id, text)
            return
        except DeliveryError as e:
            if e.permanent or attempt == attempts:
                raise
        except Exception as e:  # unexpected sender error: treat as temporary
            if attempt == attempts:
                raise DeliveryError(str(e)) from e
        await asyncio.sleep(backoff * attempt)


async def tick(alice: Alice, senders: dict[str, Sender], now: dt.datetime | None = None,
               backoff: float = 2.0) -> int:
    """Send every due digest once. Returns how many were delivered."""
    now = now or dt.datetime.now(dt.timezone.utc)
    sent = 0
    for user in alice.db.all_users_with_daily():
        send = senders.get(user["channel"])
        if not send or not alice.is_daily_due(user, now):
            continue
        day = now.astimezone(alice._user_tz(user)).date().isoformat()
        if user["channel"] == "whatsapp":
            last = user.get("last_inbound_at") or 0
            if now.timestamp() - last > WHATSAPP_WINDOW:
                # Outside the free window a paid template would be needed, so skip today.
                alice.skip_digest_today(user, day)
                log.info("skipped WhatsApp digest for %s (outside 24h window)", mask_id(user["user_key"]))
                continue
        if sent:
            await asyncio.sleep(settings.daily_stagger_seconds)  # stay under free-tier rate limits
        try:
            digest = await alice.prepare_digest(user, now)
        except Exception:
            log.exception("couldn't build digest for %s", mask_id(user["user_key"]))
            _note_failure(alice, user, day, permanent=False)
            continue
        try:
            await deliver(send, user["chat_id"], digest.text, backoff=backoff)
        except DeliveryError as e:
            log.warning("digest delivery failed for %s: %s", mask_id(user["user_key"]), e)
            _note_failure(alice, user, day, permanent=e.permanent)
            continue
        alice.confirm_digest(user, digest)
        _failed_rounds.pop((user["user_key"], day), None)
        sent += 1
    return sent


def _note_failure(alice: Alice, user: dict, day: str, permanent: bool) -> None:
    key = (user["user_key"], day)
    _failed_rounds[key] = _failed_rounds.get(key, 0) + 1
    if permanent or _failed_rounds[key] >= MAX_FAILED_ROUNDS:
        alice.skip_digest_today(user, day)
        _failed_rounds.pop(key, None)
        log.warning("giving up on today's digest for %s", mask_id(user["user_key"]))


async def checkin_tick(alice: Alice, senders: dict[str, Sender], now: dt.datetime | None = None,
                       backoff: float = 2.0) -> int:
    """Send due follow-up questions (one a day at most). Returns how many were delivered.

    Alice.prepare_checkin decides what is due and whether now is a good moment; users with daily
    updates mostly get their question inside the update instead.
    """
    now = now or dt.datetime.now(dt.timezone.utc)
    sent = 0
    for user in alice.db.users_with_followups():
        send = senders.get(user["channel"])
        if not send:
            continue
        checkin = alice.prepare_checkin(user, now)
        if not checkin:
            continue
        if user["channel"] == "whatsapp" and now.timestamp() - (user.get("last_inbound_at") or 0) > WHATSAPP_WINDOW:
            continue  # can't message first on WhatsApp: Alice asks when they next write
        if sent:
            await asyncio.sleep(settings.daily_stagger_seconds)
        try:
            await deliver(send, user["chat_id"], checkin.text, backoff=backoff)
        except DeliveryError as e:
            log.warning("check-in delivery failed for %s: %s", mask_id(user["user_key"]), e)
            alice.skip_checkin_today(user, checkin.day)  # try again tomorrow, or when they write
            continue
        alice.confirm_checkin(user, checkin)
        sent += 1
    return sent
