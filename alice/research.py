"""Read a startup's own website before Alice writes to it.

Free and simple: no search API. Alice opens the site the user gives (and the job listing, when the
email is about a listed job), then up to two of the site's own pages that usually say what the company
does (about, team, mission, product, careers). It keeps the page titles, descriptions, headings and
paragraph text, and hands that to the model as the only facts it may use about the company.

What this can't do: search the wider web, read news, funding rounds, LinkedIn or reviews, or open pages
that need JavaScript to show their text. The user is told which pages were read.

Safety: the bot runs on a server, so addresses typed by users are checked before they are opened.
Only http(s), no logins in the address, and no hosts that resolve to private, local or reserved
networks (checked again after every redirect). Pages are capped in size and time.
"""
from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Callable
from urllib.parse import urljoin, urlsplit

import httpx

MAX_BYTES = 400_000
MAX_CHARS_PER_PAGE = 2500
MAX_EXTRA_PAGES = 2
MAX_REDIRECTS = 3
USEFUL_PATH = re.compile(r"about|company|team|mission|story|who-we-are|product|platform|solutions|careers|jobs", re.I)
URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>\"'()]+|\b(?:[a-z0-9-]+\.)+(?:com|io|co|ai|app|dev|org|net|tech|xyz|so|me|africa|ng|uk|de|edu|info|biz|site|online|store|design|studio|page|link|tv|us|ca|in|ke|gh|za)(?:/[^\s<>\"'()]*)?", re.I)


def find_urls(text: str) -> list[str]:
    """Web addresses in free text, made into full https URLs (bare "acme.com" counts)."""
    out = []
    for m in URL_RE.finditer(text or ""):
        raw = m.group(0).rstrip(".,;:!?)")
        if "@" in text[max(0, m.start() - 1):m.start()]:
            continue  # the domain of an email address, not a website
        url = raw if raw.lower().startswith("http") else "https://" + raw
        if url not in out:
            out.append(url)
    return out


def _default_resolve(host: str) -> list[str]:
    return [info[4][0] for info in socket.getaddrinfo(host, None)]


class _Text(HTMLParser):
    """Pulls the readable bits out of a page: title, descriptions, headings, paragraphs, links."""

    SKIP = {"script", "style", "noscript", "svg", "nav", "footer", "form", "template"}
    KEEP = {"h1", "h2", "h3", "p", "li"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.description = ""
        self.blocks: list[str] = []
        self.links: list[tuple[str, str]] = []
        self._skip = 0
        self._tag: str | None = None
        self._buf: list[str] = []
        self._in_title = False
        self._href: str | None = None
        self._link_text: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in self.SKIP:
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag == "meta":
            name = (a.get("name") or a.get("property") or "").lower()
            if name in ("description", "og:description") and a.get("content") and not self.description:
                self.description = a["content"].strip()
        elif tag == "a" and a.get("href"):
            self._href, self._link_text = a["href"], []
        if tag in self.KEEP and not self._skip:
            self._flush()
            self._tag = tag

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        elif tag == "title":
            self._in_title = False
        elif tag == "a" and self._href is not None:
            self.links.append((self._href, " ".join(self._link_text)))
            self._href = None
        if tag == self._tag:
            self._flush()

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        if self._href is not None:
            self._link_text.append(data.strip())
        if self._tag and not self._skip:
            self._buf.append(data)

    def _flush(self):
        text = re.sub(r"\s+", " ", "".join(self._buf)).strip()
        if len(text) > 25 and text not in self.blocks:
            self.blocks.append(text)
        self._buf, self._tag = [], None


@dataclass
class Page:
    url: str
    title: str
    text: str
    links: list[str] = field(default_factory=list)  # the site's own about/team/product/careers pages


@dataclass
class Research:
    pages: list[Page] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n\n".join(f"PAGE: {p.url}\nTITLE: {p.title}\n{p.text}" for p in self.pages)

    def read_list(self) -> str:
        return ", ".join(short_url(p.url) for p in self.pages)


def short_url(url: str) -> str:
    parts = urlsplit(url)
    host = parts.netloc.removeprefix("www.")
    path = parts.path.rstrip("/")
    return host + path


class Researcher:
    def __init__(self, client: httpx.AsyncClient | None = None, resolve: Callable[[str], list[str]] | None = None):
        self._client = client or httpx.AsyncClient(
            timeout=12, headers={"User-Agent": "AliceCareerBot/0.1 (reads company sites for cover emails)"})
        self._resolve = resolve or _default_resolve

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _safe(self, url: str) -> bool:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
            return False
        if parts.port not in (None, 80, 443):
            return False
        try:
            addrs = await asyncio.to_thread(self._resolve, parts.hostname)
        except OSError:
            return False
        if not addrs:
            return False
        for addr in addrs:
            ip = ipaddress.ip_address(addr.split("%")[0])
            if not ip.is_global or ip.is_multicast:
                return False
        return True

    async def fetch(self, url: str) -> Page | None:
        """One page, following up to 3 redirects, each one checked. None if it can't be read."""
        for _ in range(MAX_REDIRECTS + 1):
            if not await self._safe(url):
                return None
            try:
                async with self._client.stream("GET", url, follow_redirects=False) as r:
                    if r.is_redirect and r.headers.get("location"):
                        url = urljoin(url, r.headers["location"])
                        continue
                    if r.status_code != 200 or "html" not in r.headers.get("content-type", "html").lower():
                        return None
                    body = b""
                    async for chunk in r.aiter_bytes():
                        body += chunk
                        if len(body) > MAX_BYTES:
                            break
            except httpx.HTTPError:
                return None
            parser = _Text()
            try:
                parser.feed(body.decode(r.encoding or "utf-8", errors="replace"))
            except Exception:  # broken HTML should never break the bot
                return None
            parts = [parser.description] + parser.blocks
            text = "\n".join(p for p in parts if p)[:MAX_CHARS_PER_PAGE]
            if not text.strip():
                return None
            links = [urljoin(url, h) for h, t in parser.links if USEFUL_PATH.search(h + " " + t)]
            return Page(url=url, title=re.sub(r"\s+", " ", parser.title).strip(), text=text, links=links)
        return None

    async def research(self, site: str | None, listing: str | None = None) -> Research:
        """Read the company site (home page plus up to two useful pages) and the job listing."""
        out = Research()
        if site:
            home = await self.fetch(site)
            if home is None:
                out.failed.append(site)
            else:
                out.pages.append(home)
                host = urlsplit(home.url).hostname
                seen = {home.url.rstrip("/")}
                for link in home.links:
                    if len(out.pages) > MAX_EXTRA_PAGES:
                        break
                    if urlsplit(link).hostname != host or link.split("#")[0].rstrip("/") in seen:
                        continue
                    seen.add(link.split("#")[0].rstrip("/"))
                    page = await self.fetch(link.split("#")[0])
                    if page:
                        out.pages.append(page)
        if listing:
            page = await self.fetch(listing)
            if page:
                out.pages.append(page)
        return out
