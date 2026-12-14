"""Code-level checks on every email and proposal Alice writes, so the user's rules hold even when
the model slips:

- no em dashes or en dashes (and no spaced " - " used as a dash)
- the word Nigeria (or Nigerian) never appears
- no links or email addresses the model made up: only the user's portfolio, the job link and pages
  Alice actually read are allowed
- the user's portfolio link is in the email when they have one
"""
from __future__ import annotations

import re

from .research import URL_RE, find_urls

BANNED = re.compile(r"\bnigeria(?:n|ns)?\b", re.I)
EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
PORTFOLIO_SKIP = re.compile(r"linkedin\.com|facebook\.com|instagram\.com|twitter\.com|\bx\.com|tiktok\.com|"
                            r"wa\.me|whatsapp\.com|t\.me|youtube\.com/watch|mailto:", re.I)


def mentions_banned(text: str) -> bool:
    return bool(BANNED.search(text or ""))


def fix_dashes(text: str) -> str:
    text = re.sub(r"(\d)\s*[–—]\s*(\d)", r"\1-\2", text)          # 2019–2021 -> 2019-2021
    text = re.sub(r"\s*[—―–]\s*", ", ", text)                 # em/en dash -> comma
    text = re.sub(r"(?<=\S) +- +(?=\S)", ", ", text)                          # "word - word" -> comma
    text = re.sub(r",\s*,", ",", text)
    text = re.sub(r",\s*([.!?;:])", r"\1", text)
    text = re.sub(r"(^|\n),\s*", r"\1", text)
    return text


def drop_banned_sentences(text: str) -> str:
    """Last resort: take out each sentence (or subject line) that still names the country."""
    lines = []
    for line in text.split("\n"):
        if not mentions_banned(line):
            lines.append(line)
            continue
        if line.lower().startswith("subject:"):
            lines.append(re.sub(r"\s{2,}", " ", BANNED.sub("", line)).strip(" ,"))
            continue
        kept = [s for s in re.split(r"(?<=[.!?])\s+", line) if not mentions_banned(s)]
        if kept:
            lines.append(" ".join(kept))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _norm(url: str) -> str:
    url = url.lower().rstrip("/.")
    url = re.sub(r"^https?://", "", url)
    return url.removeprefix("www.")


def strip_unknown_links(text: str, allowed: list[str], known_text: str = "") -> str:
    """Remove web addresses and email addresses the model wasn't given."""
    ok = {_norm(u) for u in allowed if u}
    for m in reversed(list(URL_RE.finditer(text))):
        if "@" in text[max(0, m.start() - 1):m.start()]:
            continue  # part of an email address, handled below
        raw = m.group(0).rstrip(".,;:!?)")
        if _norm(raw) not in ok:
            text = text[:m.start()] + text[m.start() + len(raw):]
    for addr in set(EMAIL_RE.findall(text)):
        if addr.lower() not in (known_text or "").lower():
            text = text.replace(addr, "the right contact")
    text = re.sub(r"\(\s*\)", "", text)
    text = re.sub(r"[ \t]+([.,;:!?])", r"\1", text)
    return re.sub(r"[ \t]{2,}", " ", text)


def ensure_portfolio(text: str, portfolio: str | None) -> str:
    """Put the portfolio link into the email (before the tips) if the model left it out."""
    if not portfolio or _norm(portfolio) in _norm(text) or portfolio.lower() in text.lower():
        return text
    body, sep, tips = text.partition("\nTips:")
    body = body.rstrip() + f"\n\nYou can see my work here: {portfolio}"
    return body + (sep + tips if sep else "")


PORTFOLIO_HOSTS = re.compile(r"github\.com|github\.io|gitlab\.com|behance\.net|dribbble\.com|vercel\.app|"
                             r"netlify\.app|notion\.site|medium\.com|figma\.com|carrd\.co|wixsite\.com|"
                             r"framer\.(?:website|ai)|webflow\.io|about\.me|substack\.com|hashnode\.dev|kaggle\.com", re.I)


def pick_portfolio(text: str) -> str | None:
    """A portfolio-style link the user wrote themselves (CV or message): GitHub, Behance, Dribbble, a
    hosted site, or a link on a line that says portfolio or website. Never LinkedIn or social
    profiles, never a school or employer site picked at random, and never anything made up."""
    lines = (text or "").split("\n")
    for want_host in (True, False):
        for line in lines:
            for url in find_urls(line):
                if PORTFOLIO_SKIP.search(url):
                    continue
                if want_host and PORTFOLIO_HOSTS.search(url):
                    return url
                if not want_host and re.search(r"portfolio|website|personal site|my site|my work", line, re.I):
                    return url
    return None
