"""Daily updates: every 30 seconds, send the digest to users whose chosen time has come."""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
from typing import Awaitable, Callable

from .config import settings
from .core import Alice

log = logging.getLogger(__name__)

Sender = Callable[[str, str], Awaitable[None]]  # (chat_id, text)

WHATSAPP_WINDOW = 24 * 3600 - 15 * 60  # stay inside Meta's 24-hour customer-service window


async def run_scheduler(alice: Alice, senders: dict[str, Sender], interval: float = 30) -> None:
    log.info("Daily-update scheduler started for channels: %s", ", ".join(senders))
    while True:
        try:
            await tick(alice, senders)
        except Exception:
            log.exception("scheduler tick failed")
        await asyncio.sleep(interval)


async def tick(alice: Alice, senders: dict[str, Sender], now: dt.datetime | None = None) -> int:
    """Send every due digest once. Returns how many were sent."""
    now = now or dt.datetime.now(dt.timezone.utc)
    sent = 0
    for user in alice.db.all_users_with_daily():
        send = senders.get(user["channel"])
        if not send or not alice.is_daily_due(user, now):
            continue
        if user["channel"] == "whatsapp":
            last = user.get("last_inbound_at") or 0
            if now.timestamp() - last > WHATSAPP_WINDOW:
                # Outside the free window a paid template would be needed, so skip today.
                local_day = now.astimezone(alice._user_tz(user)).date().isoformat()
                alice.db.update_user(user["user_key"], last_daily_date=local_day)
                log.info("skipped WhatsApp digest for %s (outside 24h window)", user["user_key"])
                continue
        if sent:
            await asyncio.sleep(settings.daily_stagger_seconds)  # stay under free-tier rate limits
        try:
            text = await alice.daily_digest(user, now)
            await send(user["chat_id"], text)
            sent += 1
        except Exception:
            log.exception("daily digest failed for %s", user["user_key"])
    return sent
