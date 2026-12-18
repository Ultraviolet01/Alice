"""Run Alice.

    python main.py            # Telegram, plus WhatsApp if its settings are present
    python main.py telegram   # Telegram only
    python main.py whatsapp   # WhatsApp webhook only (PORT env var, default 8000)
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys

from alice.config import settings
from alice.core import Alice
from alice.db import DB
from alice.llm import LLM
from alice.opportunities import JobSearch
from alice.scheduler import run_scheduler

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)  # don't log URLs that contain bot tokens
log = logging.getLogger("alice")


async def log_ai_check(llm: LLM) -> None:
    for host, model, ok, reason in await llm.check():
        (log.info if ok else log.warning)("AI check: %s (%s): %s", host, model, "OK" if ok else reason)


async def log_job_source_check(search: JobSearch) -> None:
    for source, result in sorted((await search.check_sources()).items()):
        (log.warning if result.startswith("failed") else log.info)("Job source check: %s: %s", source, result)


_background: set[asyncio.Task] = set()  # keep references so these tasks aren't garbage-collected mid-run


def in_background(coro) -> None:
    task = asyncio.create_task(coro)
    _background.add(task)
    task.add_done_callback(_background.discard)


async def main(mode: str) -> None:
    llm = LLM()
    if not llm.available:
        log.warning("No LLM key set (LLM_API_KEY). Alice will fail on AI replies until you add one.")
    else:
        in_background(log_ai_check(llm))  # in the background, so the bot starts straight away
    search = JobSearch()
    alice = Alice(DB(settings.db_path), llm, search)
    in_background(log_job_source_check(search))  # fills the job cache and logs which sources answered
    senders = {}
    jobs = []

    use_telegram = mode in ("all", "telegram") and settings.telegram_token
    use_whatsapp = mode in ("all", "whatsapp") and settings.whatsapp_token and settings.whatsapp_phone_number_id
    if mode == "telegram" and not use_telegram:
        sys.exit("Set TELEGRAM_BOT_TOKEN in .env first.")
    if use_whatsapp and not settings.whatsapp_app_secret and not settings.whatsapp_allow_unsigned:
        sys.exit("Set WHATSAPP_APP_SECRET so Alice can check that webhook calls really come from Meta.")
    if mode == "whatsapp" and not use_whatsapp:
        sys.exit("Set WHATSAPP_TOKEN, WHATSAPP_PHONE_NUMBER_ID and WHATSAPP_VERIFY_TOKEN in .env first.")
    if not (use_telegram or use_whatsapp):
        sys.exit("No channel configured. Set TELEGRAM_BOT_TOKEN (and/or the WHATSAPP_* settings) in .env.")

    tg_app = None
    if use_telegram:
        from alice.channels.telegram_bot import build_application, make_sender, set_commands

        tg_app = build_application(alice, settings.telegram_token)
        await tg_app.initialize()
        await set_commands(tg_app)
        await tg_app.start()
        await tg_app.updater.start_polling(drop_pending_updates=True)
        senders["telegram"] = make_sender(tg_app)
        log.info("Telegram bot is running (polling).")

    if use_whatsapp:
        import uvicorn

        from alice.channels.whatsapp import WhatsApp, build_app

        wa = WhatsApp()
        senders["whatsapp"] = wa.send
        server = uvicorn.Server(uvicorn.Config(build_app(alice, wa), host="0.0.0.0",
                                               port=int(os.environ.get("PORT", "8000")), log_level="info"))
        jobs.append(server.serve())
        log.info("WhatsApp webhook listening on /webhook")

    jobs.append(run_scheduler(alice, senders))
    try:
        await asyncio.gather(*jobs)
    finally:
        if tg_app:
            await tg_app.updater.stop()
            await tg_app.stop()
            await tg_app.shutdown()


if __name__ == "__main__":
    try:
        asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else "all"))
    except KeyboardInterrupt:
        pass
