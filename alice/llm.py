"""Minimal client for any OpenAI-compatible chat API (Groq, Gemini's OpenAI endpoint, OpenRouter...)."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

import httpx

from .config import LLMProvider, settings

log = logging.getLogger(__name__)


class LLMError(RuntimeError):
    pass


class LLM:
    def __init__(self, providers: list[LLMProvider] | None = None, timeout: float = 60):
        if providers is None:
            providers = settings.llm_chain
        self.providers = providers
        self._client = httpx.AsyncClient(timeout=timeout)

    @property
    def available(self) -> bool:
        return bool(self.providers)

    async def chat(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.6,
        max_tokens: int = 900,
        json_mode: bool = False,
    ) -> str:
        if not self.providers:
            raise LLMError("No LLM configured. Set LLM_API_KEY in .env")
        last_err: Exception | None = None
        for i, provider in enumerate(self.providers):
            has_next = i < len(self.providers) - 1
            use_json = json_mode
            for attempt in range(3):
                try:
                    return await self._call(provider, messages, temperature, max_tokens, use_json)
                except httpx.HTTPStatusError as e:
                    last_err = e
                    status = e.response.status_code
                    if status == 429 and has_next:
                        break  # out of quota or rate limited: go straight to the next service
                    if status == 429 or (status >= 500 and attempt == 0):
                        # Rate limited or a server hiccup: back off, then retry.
                        await asyncio.sleep(2 * (attempt + 1))
                        continue
                    if status == 400 and use_json:
                        # Some models reject response_format; retry once without it.
                        use_json = False
                        continue
                    break  # bad key, unknown model, etc.: try the next service
                except (httpx.TransportError, KeyError, IndexError) as e:
                    last_err = e
                    if has_next:
                        break
                    await asyncio.sleep(1)
            log.warning("LLM provider %s failed: %s", provider.base_url, _short(last_err))
        raise LLMError(f"All LLM providers failed: {_short(last_err)}")

    async def _call(self, p: LLMProvider, messages, temperature, max_tokens, json_mode) -> str:
        body: dict[str, Any] = {
            "model": p.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        if "gpt-oss" in p.model:
            # A reasoning model: keep its thinking short so the reply fits in max_tokens.
            body["reasoning_effort"] = "low"
        r = await self._client.post(
            p.base_url.rstrip("/") + "/chat/completions",
            headers={"Authorization": f"Bearer {p.api_key}"},
            json=body,
        )
        r.raise_for_status()
        text = (r.json()["choices"][0]["message"].get("content") or "").strip()
        if not text and max_tokens > 50:
            raise KeyError("empty reply")  # e.g. a reasoning model used up its tokens: try the next one
        return text

    async def check(self) -> list[tuple[str, str, bool, str]]:
        """Send each AI service a tiny request: (host, model, ok, reason). Used at start-up so the
        logs show which keys work. Keys never appear in the result."""
        results = []
        for p in self.providers:
            host = re.sub(r"^https?://([^/]+).*$", r"\1", p.base_url)
            try:
                await self._call(p, [{"role": "user", "content": "Reply with the word OK."}], 0, 5, False)
                results.append((host, p.model, True, "works"))
            except Exception as e:  # noqa: BLE001 - report every kind of failure
                results.append((host, p.model, False, _short(e)))
        return results

    async def chat_json(self, messages: list[dict[str, str]], **kw: Any) -> dict[str, Any]:
        text = await self.chat(messages, json_mode=True, **kw)
        return parse_json(text)

    async def aclose(self) -> None:
        await self._client.aclose()


def parse_json(text: str) -> dict[str, Any]:
    """Parse a JSON object out of a model reply, tolerating code fences and chatter."""
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            return {}
        try:
            data = json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            return {}
    return data if isinstance(data, dict) else {}


def _short(err: Exception | None) -> str:
    """An error for the log, without the request URL or any key."""
    if isinstance(err, httpx.HTTPStatusError):
        detail = ""
        try:
            body = err.response.json()
            e = body[0] if isinstance(body, list) and body else body
            e = e.get("error", e) if isinstance(e, dict) else e
            detail = e.get("message", "") if isinstance(e, dict) else str(e)
        except Exception:
            detail = err.response.text
        detail = re.sub(r"\s+", " ", str(detail)).strip()[:200]
        return f"HTTP {err.response.status_code}" + (f" ({detail})" if detail else "")
    return type(err).__name__ if err else "unknown error"
