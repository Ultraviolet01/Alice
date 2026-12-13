"""WhatsApp channel (Meta WhatsApp Cloud API webhook, served with FastAPI).

Meta setup: create an app at developers.facebook.com, add the WhatsApp product, get a
phone number ID and an access token, then point the webhook to https://<your-host>/webhook
with the same verify token as WHATSAPP_VERIFY_TOKEN and subscribe to "messages".

Free messages only work within 24 hours of the user's last message. Daily updates
outside that window would need a paid template, so the scheduler skips them.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
from collections import OrderedDict

import httpx
from fastapi import FastAPI, HTTPException, Request, Response

from ..config import settings
from ..core import Alice
from . import DeliveryError, split_message

log = logging.getLogger(__name__)
GRAPH = "https://graph.facebook.com"


class WhatsApp:
    def __init__(self, client: httpx.AsyncClient | None = None):
        self.client = client or httpx.AsyncClient(timeout=30)
        self.base = f"{GRAPH}/{settings.whatsapp_api_version}"

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {settings.whatsapp_token}"}

    async def send(self, to: str, text: str) -> None:
        for chunk in split_message(text, 4000):
            r = await self.client.post(
                f"{self.base}/{settings.whatsapp_phone_number_id}/messages",
                headers=self.headers,
                json={"messaging_product": "whatsapp", "to": to, "type": "text",
                      "text": {"body": chunk, "preview_url": False}},
            )
            if r.status_code >= 400:
                # 429 and 5xx are worth retrying; other 4xx (bad number, outside the 24h window,
                # user blocked) won't succeed on retry.
                permanent = r.status_code < 500 and r.status_code != 429
                raise DeliveryError(f"WhatsApp send failed ({r.status_code}): {r.text[:300]}", permanent=permanent)

    async def download_media(self, media_id: str) -> bytes:
        meta = await self.client.get(f"{self.base}/{media_id}", headers=self.headers)
        meta.raise_for_status()
        url = meta.json()["url"]
        r = await self.client.get(url, headers=self.headers)
        r.raise_for_status()
        return r.content


def build_app(alice: Alice, wa: WhatsApp) -> FastAPI:
    app = FastAPI(title="Alice WhatsApp webhook")
    seen: OrderedDict[str, None] = OrderedDict()  # Meta can deliver the same message twice
    tasks: set[asyncio.Task] = set()  # keep references so background tasks aren't garbage-collected

    @app.get("/")
    async def health() -> dict[str, str]:
        return {"status": "ok", "bot": "Alice"}

    @app.get("/webhook")
    async def verify(request: Request) -> Response:
        q = request.query_params
        if q.get("hub.mode") == "subscribe" and q.get("hub.verify_token") == settings.whatsapp_verify_token:
            return Response(content=q.get("hub.challenge", ""), media_type="text/plain")
        raise HTTPException(status_code=403, detail="verification failed")

    @app.post("/webhook")
    async def receive(request: Request) -> dict[str, str]:
        body = await request.body()
        if settings.whatsapp_app_secret:
            expected = "sha256=" + hmac.new(settings.whatsapp_app_secret.encode(), body, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(expected, request.headers.get("X-Hub-Signature-256", "")):
                raise HTTPException(status_code=401, detail="bad signature")
        elif not settings.whatsapp_allow_unsigned:
            # No app secret means we can't prove the request came from Meta, so refuse it.
            raise HTTPException(status_code=401, detail="webhook signing not configured")
        payload = await request.json()
        for entry in payload.get("entry", []):
            for change in entry.get("changes", []):
                for msg in change.get("value", {}).get("messages", []) or []:
                    mid = msg.get("id", "")
                    if mid in seen:
                        continue
                    seen[mid] = None
                    if len(seen) > 2000:
                        seen.popitem(last=False)
                    # Answer Meta fast; do the slow LLM work in the background.
                    task = asyncio.create_task(_process(alice, wa, msg))
                    tasks.add(task)
                    task.add_done_callback(tasks.discard)
        return {"status": "received"}

    return app


async def _process(alice: Alice, wa: WhatsApp, msg: dict) -> None:
    sender = msg.get("from", "")
    try:
        kind = msg.get("type")
        if kind == "text":
            replies = await alice.handle("whatsapp", sender, msg["text"].get("body", ""))
        elif kind == "document":
            doc = msg["document"]
            await wa.send(sender, "Reading your file...")
            data = await wa.download_media(doc["id"])
            replies = await alice.handle_document("whatsapp", sender, doc.get("filename", ""), data,
                                                  doc.get("mime_type", ""))
        elif kind == "button":
            replies = await alice.handle("whatsapp", sender, msg["button"].get("text", ""))
        else:
            replies = ["I can read text messages and CVs sent as PDF or Word files. Type \"menu\" to see what I can do."]
        for reply in replies:
            await wa.send(sender, reply)
    except DeliveryError as e:
        log.warning("WhatsApp reply to %s not delivered: %s", sender, e)
    except Exception:
        log.exception("WhatsApp message failed")
        try:
            await wa.send(sender, "Sorry, something went wrong on my side. Please try again.")
        except DeliveryError:
            pass
