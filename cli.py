"""Chat with Alice in your terminal (no Telegram needed). Uses your real LLM key and job APIs.

    python cli.py
    python cli.py --cv path/to/cv.pdf     # send a CV first
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from alice.config import settings
from alice.core import Alice
from alice.db import DB
from alice.channels import plain_text
from alice.llm import LLM
from alice.opportunities import JobSearch


async def main() -> None:
    alice = Alice(DB(settings.db_path), LLM(), JobSearch())
    if "--cv" in sys.argv:
        path = Path(sys.argv[sys.argv.index("--cv") + 1])
        for r in await alice.handle_document("cli", "local", path.name, path.read_bytes()):
            print(f"\nAlice: {plain_text(r)}")
    print("Type a message (\"menu\" for options, Ctrl+C to quit).")
    while True:
        try:
            text = await asyncio.to_thread(input, "\nYou: ")
        except (EOFError, KeyboardInterrupt):
            return
        for r in await alice.handle("cli", "local", text):
            print(f"\nAlice: {plain_text(r)}")


if __name__ == "__main__":
    asyncio.run(main())
