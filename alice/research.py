"""Read a startup's own website before Alice writes to it.

Free and simple: no search API. Alice opens the site the user gives (and the job listing, when the
email is about a listed job), then up to two of the site's own pages that usually say what the company
does (about, team, mission, product, careers). It keeps the page titles, descriptions, headings and
paragraph text, and hands that to the model as the only facts it may use about the company.

What this can't do: search the wider web, read news, funding rounds, LinkedIn or reviews, or open pages
that need JavaScript to show their text. The user is told which pages were read.

Safety: the bot runs on a server, so addresses typed by users are checked before they are opened.
Only http(s), no logins in the address, and no hosts that resolve to private, local or reserved
networks (checked again after every redirect). Each connection goes to the address that was just
checked, so a name can't answer one way for the check and another for the connection (DNS rebinding).
Pages are capped in size and time.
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

import httpcore
import httpx

MAX_BYTES = 400_000
MAX_CHARS_PER_PAGE = 2500
MAX_EXTRA_PAGES = 6
MAX_TOTAL_CHARS = 14_000
MAX_REDIRECTS = 3
# The parts of a startup's own site worth reading before writing to them, in order of use.
SECTIONS: list[tuple[str, re.Pattern[str], str | None]] = [
    ("about", re.compile(r"about|company|mission|story|who-we-are|our-why|manifesto", re.I), "/about"),
    ("product", re.compile(r"product|platform|solution|feature|how-it-works|services|what-we-do", re.I), None),
    ("customers", re.compile(r"customer|case-stud|clients|success-stor|testimonial|our-work|portfolio", re.I), None),
    ("team", re.compile(r"team|people|leadership|founders", re.I), None),
    ("careers", re.compile(r"career|jobs|join-us|hiring|work-with-us", re.I), "/careers"),
    ("blog", re.compile(r"blog|news|press|changelog|updates|insights|stories", re.I), "/blog"),
]
USEFUL_PATH = re.compile("|".join(p.pattern for _, p, _ in SECTIONS), re.I)
# Hosts that are job boards, applicant tracking systems or social sites, never the startup's own site.
NOT_COMPANY = re.compile(
    r"(^|\.)(remotive|arbeitnow|jooble|himalayas|remoteok|weworkremotely|linkedin|indeed|glassdoor|wellfound|"
    r"angel|greenhouse|lever|ashbyhq|workable|bamboohr|recruitee|teamtailor|smartrecruiters|breezy|jobvite|"
    r"workday|myworkdayjobs|personio|twitter|x|facebook|instagram|youtube|tiktok|medium|github|google|apple|"
    r"bit|t|wa|notion|typeform|forms)\.[a-z.]+$", re.I)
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


def _all_public(addrs: list[str]) -> bool:
    """True if there is at least one address and every one is a public internet address."""
    if not addrs:
        return False
    for addr in addrs:
        try:
            ip = ipaddress.ip_address(addr.split("%")[0])
        except ValueError:
            return False
        if not ip.is_global or ip.is_multicast:
            return False
    return True


class PinnedBackend(httpcore.AsyncNetworkBackend):
    """Looks the name up, checks every address, and connects to the address it just checked.

    Without this, httpx would look the name up a second time when connecting, and a hostile name
    could answer with a public address for Alice's check and a private one for the connection
    (DNS rebinding). Only the TCP connection uses the address: TLS still checks the certificate
    against the name, and the Host header still carries the name, because httpcore takes both
    from the URL."""

    def __init__(self, resolve: Callable[[str], list[str]], inner: httpcore.AsyncNetworkBackend | None = None):
        self._resolve = resolve
        self._inner = inner or httpcore.AnyIOBackend()

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        try:
            addrs = await asyncio.to_thread(self._resolve, host)
        except OSError as e:
            raise httpcore.ConnectError(f"could not look up {host}") from e
        if not _all_public(addrs):
            raise httpcore.ConnectError(f"{host} does not point only to public addresses")
        return await self._inner.connect_tcp(addrs[0].split("%")[0], port, timeout=timeout,
                                             local_address=local_address, socket_options=socket_options)

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise httpcore.ConnectError("local sockets are not allowed")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


def pinned_client(resolve: Callable[[str], list[str]] = _default_resolve,
                  inner: httpcore.AsyncNetworkBackend | None = None) -> httpx.AsyncClient:
    """An httpx client whose every connection goes through PinnedBackend. Proxy settings from the
    environment are ignored on purpose: a proxy would look the name up itself."""
    transport = httpx.AsyncHTTPTransport()
    transport._pool = httpcore.AsyncConnectionPool(  # httpx has no public way to pass a network backend
        ssl_context=httpx.create_ssl_context(), network_backend=PinnedBackend(resolve, inner))
    return httpx.AsyncClient(
        transport=transport, trust_env=False, timeout=12,
        headers={"User-Agent": "AliceCareerBot/0.1 (reads company sites for cover emails)"})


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
    outside: list[tuple[str, str]] = field(default_factory=list)  # links to other sites, with their text
    section: str = ""  # home, about, product, customers, team, careers, blog or listing


@dataclass
class Research:
    pages: list[Page] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        out, total = [], 0
        for p in self.pages:
            block = f"PAGE ({p.section or 'page'}): {p.url}\nTITLE: {p.title}\n{p.text}"
            if total + len(block) > MAX_TOTAL_CHARS:
                block = block[: max(0, MAX_TOTAL_CHARS - total)]
            if block:
                out.append(block)
                total += len(block)
        return "\n\n".join(out)

    @property
    def site_pages(self) -> list[Page]:
        return [p for p in self.pages if p.section != "listing"]

    def read_list(self) -> str:
        return ", ".join(short_url(p.url) for p in self.pages)


def short_url(url: str) -> str:
    parts = urlsplit(url)
    host = parts.netloc.removeprefix("www.")
    path = parts.path.rstrip("/")
    return host + path


class Researcher:
    def __init__(self, client: httpx.AsyncClient | None = None, resolve: Callable[[str], list[str]] | None = None):
        self._resolve = resolve or _default_resolve
        self._client = client or pinned_client(self._resolve)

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
        return _all_public(addrs)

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
            outside = [(urljoin(url, h), t) for h, t in parser.links
                       if urlsplit(urljoin(url, h)).scheme in ("http", "https")
                       and urlsplit(urljoin(url, h)).hostname != urlsplit(url).hostname]
            return Page(url=url, title=re.sub(r"\s+", " ", parser.title).strip(), text=text, links=links,
                        outside=outside)
        return None

    async def research(self, site: str | None, listing: str | None = None) -> Research:
        """Read the startup's own site in depth (home page, then about, product, customers, team,
        careers and blog pages, at most one of each) and the job listing."""
        out = Research()
        if site:
            home = await self.fetch(site)
            if home is None:
                out.failed.append(site)
            else:
                home.section = "home"
                out.pages.append(home)
                for page in await self._sections(home):
                    out.pages.append(page)
        if listing:
            page = await self.fetch(listing)
            if page:
                page.section = "listing"
                out.pages.append(page)
        return out

    async def _sections(self, home: Page) -> list[Page]:
        host = urlsplit(home.url).hostname
        root = f"{urlsplit(home.url).scheme}://{host}"
        seen = {home.url.split("#")[0].rstrip("/")}
        picks: list[tuple[str, str]] = []
        for name, pattern, fallback in SECTIONS:
            choice = None
            for link in home.links:
                clean = link.split("#")[0].rstrip("/")
                if urlsplit(clean).hostname != host or clean in seen:
                    continue
                if pattern.search(urlsplit(clean).path):
                    choice = clean
                    break
            if choice is None and fallback:
                choice = root + fallback
                if choice in seen:
                    choice = None
            if choice:
                seen.add(choice)
                picks.append((name, choice))
        picks = picks[:MAX_EXTRA_PAGES]
        pages = await asyncio.gather(*(self.fetch(url) for _, url in picks))
        out = []
        for (name, _), page in zip(picks, pages):
            if page and urlsplit(page.url).hostname == host and page.url.rstrip("/") != home.url.rstrip("/"):
                page.section = name
                out.append(page)
        return out

    async def find_site(self, job: dict) -> str | None:
        """The startup's own website, from the job's details or its listing page. None if unsure."""
        company = (job.get("company") or "").lower()
        slug = re.sub(r"\b(inc|ltd|llc|limited|gmbh|corp|co|technologies|technology|labs|hq|group)\b", "", company)
        slug = re.sub(r"[^a-z0-9]", "", slug)
        if len(slug) < 3:
            return None

        def pick(candidates: list[tuple[str, str]]) -> str | None:
            for url, text in candidates:
                host = (urlsplit(url).hostname or "").lower()
                if not host or NOT_COMPANY.search(host):
                    continue
                label = re.sub(r"[^a-z0-9]", "", host.removeprefix("www.").split(".")[0])
                if label and (label == slug or slug.startswith(label) and len(label) >= 4
                              or label.startswith(slug)):
                    return f"https://{host}"
            return None

        found = pick([(u, "") for u in find_urls(job.get("description") or "")])
        if found:
            return found
        if job.get("url"):
            page = await self.fetch(job["url"])
            if page:
                return pick(page.outside)
        return None

