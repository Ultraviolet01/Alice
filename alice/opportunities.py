"""Opportunity search from free job APIs.

The LLM never writes links or job details. It only picks from jobs these APIs
returned (by number) and says in one line why each fits. Every link shown to a
user comes straight from the API response.

Sources:
- Remotive (no key): remote jobs. Terms: link back to the listing, name Remotive
  as the source, fetch at most ~4 times a day. We cache the feed for 6 hours.
- Arbeitnow (no key): mostly Europe/remote. Cached for 1 hour.
- Jooble (free key per country site, e.g. ng.jooble.org for Nigeria): local jobs.
- Himalayas (no key): remote jobs with the countries each one accepts. Terms: show
  a visible credit with a link to himalayas.app, send people to `applicationLink`,
  don't pass the jobs on to other job boards. Data refreshes daily; cached 12 hours.
- Remote OK (no key): remote jobs. Terms: link back to Remote OK where the data is
  shown. The first element of the feed is a legal notice and is skipped. Cached 6 hours.
- We Work Remotely (RSS, no key): remote jobs. Terms: attribute links back to We Work
  Remotely and don't bypass its site when applying, so we link to its listing page.
  Cached 6 hours.
"""
from __future__ import annotations

import datetime as dt
import email.utils
import html
import logging
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from typing import Any

import httpx

from .config import settings
from .llm import LLM, LLMError

log = logging.getLogger(__name__)

REMOTIVE_TTL = 6 * 3600
ARBEITNOW_TTL = 3600
JOOBLE_TTL = 3600
HIMALAYAS_TTL = 12 * 3600
REMOTEOK_TTL = 6 * 3600
WWR_TTL = 6 * 3600

# Shown under every listing, so each source gets the visible credit and link back
# its terms ask for.
SOURCE_LINKS = {
    "Remotive": "https://remotive.com",
    "Arbeitnow": "https://www.arbeitnow.com",
    "Jooble": "https://jooble.org",
    "Himalayas": "https://himalayas.app",
    "Remote OK": "https://remoteok.com",
    "We Work Remotely": "https://weworkremotely.com",
}


@dataclass
class Job:
    id: str
    title: str
    company: str
    location: str
    url: str
    source: str
    job_type: str = ""
    salary: str = ""
    posted: str = ""
    tags: list[str] = field(default_factory=list)
    description: str = ""
    remote: bool = False
    why: str = ""  # filled in by the ranker

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["description"] = d["description"][:1500]
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Job":
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


def strip_html(text: str) -> str:
    text = re.sub(r"<(br|p|li|div)[^>]*>", " ", text or "", flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


class JobSearch:
    def __init__(self, client: httpx.AsyncClient | None = None):
        self._client = client or httpx.AsyncClient(timeout=30, headers={"User-Agent": "AliceCareerBot/0.1"})
        self._cache: dict[str, tuple[float, list[Job]]] = {}

    # ---- sources ------------------------------------------------------------
    async def _cached(self, key: str, ttl: float, fetch) -> list[Job]:
        hit = self._cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
        try:
            jobs = await fetch()
        except Exception as e:  # network or format problems shouldn't break the bot
            log.warning("job source %s failed: %s", key, e)
            return hit[1] if hit else []
        self._cache[key] = (time.time(), jobs)
        return jobs

    async def remotive(self) -> list[Job]:
        async def fetch() -> list[Job]:
            r = await self._client.get("https://remotive.com/api/remote-jobs")
            r.raise_for_status()
            out = []
            for j in r.json().get("jobs", []):
                out.append(Job(
                    id=f"remotive:{j.get('id')}",
                    title=j.get("title", ""),
                    company=j.get("company_name", ""),
                    location=j.get("candidate_required_location") or "Remote",
                    url=j.get("url", ""),
                    source="Remotive",
                    job_type=(j.get("job_type") or "").replace("_", " "),
                    salary=j.get("salary") or "",
                    posted=(j.get("publication_date") or "")[:10],
                    tags=[j.get("category", "")] + list(j.get("tags") or []),
                    description=strip_html(j.get("description", ""))[:3000],
                    remote=True,
                ))
            return out
        return await self._cached("remotive", REMOTIVE_TTL, fetch)

    async def arbeitnow(self) -> list[Job]:
        async def fetch() -> list[Job]:
            out: list[Job] = []
            for page in (1, 2):
                r = await self._client.get("https://www.arbeitnow.com/api/job-board-api", params={"page": page})
                r.raise_for_status()
                for j in r.json().get("data", []):
                    created = j.get("created_at")
                    posted = time.strftime("%Y-%m-%d", time.gmtime(created)) if isinstance(created, (int, float)) else ""
                    out.append(Job(
                        id=f"arbeitnow:{j.get('slug')}",
                        title=j.get("title", ""),
                        company=j.get("company_name", ""),
                        location=j.get("location") or ("Remote" if j.get("remote") else ""),
                        url=j.get("url", ""),
                        source="Arbeitnow",
                        job_type=", ".join(j.get("job_types") or []),
                        posted=posted,
                        tags=list(j.get("tags") or []),
                        description=strip_html(j.get("description", ""))[:3000],
                        remote=bool(j.get("remote")),
                    ))
            return out
        return await self._cached("arbeitnow", ARBEITNOW_TTL, fetch)

    async def jooble(self, keywords: str, location: str) -> list[Job]:
        if not settings.jooble_api_key:
            return []

        async def fetch() -> list[Job]:
            r = await self._client.post(
                f"https://{settings.jooble_host}/api/{settings.jooble_api_key}",
                json={"keywords": keywords, "location": location, "page": "1", "ResultOnPage": "30"},
            )
            r.raise_for_status()
            out = []
            for j in r.json().get("jobs", []):
                out.append(Job(
                    id=f"jooble:{j.get('id')}",
                    title=strip_html(j.get("title", "")),
                    company=j.get("company", ""),
                    location=j.get("location", ""),
                    url=j.get("link", ""),
                    source="Jooble",
                    job_type=j.get("type", ""),
                    salary=j.get("salary", ""),
                    posted=(j.get("updated") or "")[:10],
                    description=strip_html(j.get("snippet", "")),
                ))
            return out
        return await self._cached(f"jooble:{keywords}|{location}", JOOBLE_TTL, fetch)

    async def himalayas(self, keywords: str, country: str = "") -> list[Job]:
        async def get(params: dict[str, str]) -> httpx.Response:
            r = await self._client.get("https://himalayas.app/jobs/api/search", params=params)
            r.raise_for_status()
            return r

        async def fetch() -> list[Job]:
            params = {"q": keywords, "sort": "recent"}
            try:
                r = await get({**params, "country": country} if country else params)
            except httpx.HTTPStatusError as e:
                if not country or e.response.status_code != 400:
                    raise
                r = await get(params)  # country name it didn't know; search without it
            out = []
            for j in r.json().get("jobs", []):
                places = [str(x) for x in (j.get("locationRestrictions") or [])]
                pub = j.get("pubDate")
                out.append(Job(
                    id=f"himalayas:{j.get('guid') or j.get('applicationLink')}",
                    title=j.get("title", ""),
                    company=j.get("companyName", ""),
                    location=", ".join(places) if places else "Worldwide",
                    url=j.get("applicationLink") or "",  # their terms: apply through this link
                    source="Himalayas",
                    job_type=str(j.get("employmentType") or ""),
                    salary=salary_text(j.get("minSalary"), j.get("maxSalary"), j.get("currency"), j.get("salaryPeriod")),
                    posted=time.strftime("%Y-%m-%d", time.gmtime(pub)) if isinstance(pub, (int, float)) else "",
                    tags=[str(t) for t in (j.get("categories") or []) + (j.get("parentCategories") or [])],
                    description=strip_html(j.get("description") or j.get("excerpt") or "")[:3000],
                    remote=True,
                ))
            return out
        return await self._cached(f"himalayas:{keywords}|{country}", HIMALAYAS_TTL, fetch)

    async def remoteok(self) -> list[Job]:
        async def fetch() -> list[Job]:
            r = await self._client.get("https://remoteok.com/api")
            r.raise_for_status()
            out = []
            for j in r.json():
                # The first element is Remote OK's legal notice, not a job.
                if not isinstance(j, dict) or not j.get("id") or not j.get("position"):
                    continue
                out.append(Job(
                    id=f"remoteok:{j.get('id')}",
                    title=j.get("position", ""),
                    company=j.get("company", ""),
                    location=j.get("location") or "Worldwide",
                    url=j.get("url") or "",  # the Remote OK listing page, which is the link back they ask for
                    source="Remote OK",
                    salary=salary_text(j.get("salary_min"), j.get("salary_max"), "USD", "year"),
                    posted=(j.get("date") or "")[:10],
                    tags=[str(t) for t in (j.get("tags") or [])],
                    description=strip_html(j.get("description", ""))[:3000],
                    remote=True,
                ))
            return out
        return await self._cached("remoteok", REMOTEOK_TTL, fetch)

    async def weworkremotely(self) -> list[Job]:
        async def fetch() -> list[Job]:
            r = await self._client.get("https://weworkremotely.com/remote-jobs.rss")
            r.raise_for_status()
            root = ET.fromstring(r.content)
            out = []
            for item in root.iter("item"):
                def text(tag: str) -> str:
                    return (item.findtext(tag) or "").strip()
                raw_title = text("title")
                company, _, title = raw_title.partition(": ")
                if not title:
                    company, title = "", raw_title
                try:
                    posted = email.utils.parsedate_to_datetime(text("pubDate")).date().isoformat()
                except (TypeError, ValueError):
                    posted = ""
                link = text("link") or text("guid")
                out.append(Job(
                    id=f"wwr:{text('guid') or link}",
                    title=title,
                    company=company,
                    location=text("region") or "Remote",
                    url=link,  # the We Work Remotely listing; their terms ask that people apply through it
                    source="We Work Remotely",
                    job_type=text("type"),
                    posted=posted,
                    tags=[t for t in (text("category"), text("skills")) if t],
                    description=strip_html(text("description"))[:3000],
                    remote=True,
                ))
            return out
        return await self._cached("wwr", WWR_TTL, fetch)

    # ---- search ---------------------------------------------------------------
    async def candidates(self, profile: dict[str, Any], query: str = "") -> list[Job]:
        terms = search_terms(profile, query)
        location = profile.get("location") or settings.default_location
        jobs: list[Job] = []
        if "remotive" in settings.job_sources:
            jobs += await self.remotive()
        if "arbeitnow" in settings.job_sources:
            jobs += await self.arbeitnow()
        if "jooble" in settings.job_sources:
            # Jooble searches server-side; use the top few terms as keywords.
            jobs += await self.jooble(" ".join(terms[:3]) or "graduate", location)
        if "himalayas" in settings.job_sources:
            jobs += await self.himalayas(terms[0] if terms else "entry level", country_of(location))
        if "remoteok" in settings.job_sources:
            jobs += await self.remoteok()
        if "weworkremotely" in settings.job_sources:
            jobs += await self.weworkremotely()
        jobs = dedupe([j for j in jobs if j.url.startswith("http") and is_fresh(j)])
        remote = remote_wanted(profile, query)
        if remote is not None:
            jobs = [j for j in jobs if j.remote == remote]
        scored = [(score_job(j, terms, profile), j) for j in jobs]
        scored = [s for s in scored if s[0] > 0]
        scored.sort(key=lambda s: s[0], reverse=True)
        return filter_by_type([j for _, j in scored], wanted_types(profile, query))

    async def aclose(self) -> None:
        await self._client.aclose()


REMOTE_WORDS = ("remote", "work from home", "wfh", "anywhere")
ONSITE_WORDS = ("on-site", "onsite", "on site", "in-person", "in person", "in office", "office-based",
                "hybrid", "local", "near me")


def remote_wanted(profile: dict[str, Any], query: str = "") -> bool | None:
    """True: only remote jobs. False: only jobs that aren't remote. None: either.

    Remote is where someone works, not a kind of job, so it's a filter of its own. A
    query that says remote or on-site wins; otherwise a profile that said no to remote
    work keeps remote jobs out."""
    q = query.lower()
    says_onsite = any(w in q for w in ONSITE_WORDS)
    says_remote = any(w in q for w in REMOTE_WORDS)
    if says_remote and not says_onsite:
        return True
    if says_onsite and not says_remote:
        return False
    if profile.get("remote_ok") is False:
        return False
    return None


def salary_text(low: Any, high: Any, currency: Any = "", period: Any = "") -> str:
    """'USD 40,000 - 60,000 a year' from whatever parts a source gives. Empty if none."""
    nums = [f"{int(v):,}" for v in (low, high) if isinstance(v, (int, float)) and v > 0]
    if not nums:
        return ""
    amount = " - ".join(dict.fromkeys(nums))
    per = {"annual": "year", "yearly": "year", "monthly": "month", "hourly": "hour"}.get(str(period or "").lower(), str(period or ""))
    return " ".join(x for x in (str(currency or ""), amount, f"a {per}" if per else "") if x)


def country_of(location: str) -> str:
    """The country part of 'Ilorin, Nigeria' (the last comma-separated part)."""
    part = (location or "").split(",")[-1].strip()
    return part if re.fullmatch(r"[A-Za-z .'-]{2,40}", part) else ""


def dedupe(jobs: list[Job]) -> list[Job]:
    """The same role often appears on several boards. Keep the first copy."""
    seen: set[tuple[str, str]] = set()
    out = []
    for j in jobs:
        key = (re.sub(r"\W+", " ", j.title.lower()).strip(), re.sub(r"\W+", " ", j.company.lower()).strip())
        if key in seen:
            continue
        seen.add(key)
        out.append(j)
    return out


def is_fresh(job: Job, today: dt.date | None = None) -> bool:
    """Skip listings older than MAX_JOB_AGE_DAYS when the source gives a date."""
    try:
        posted = dt.date.fromisoformat(job.posted[:10])
    except ValueError:
        return True
    return ((today or _today()) - posted).days <= settings.max_job_age_days


def _today() -> dt.date:
    return dt.date.today()  # a function so tests can pin the date


TYPE_WORDS = {
    "internship": ("intern", "internship", "trainee", "graduate programme", "graduate program", "siwes", "nysc"),
    "freelance": ("freelance", "contract", "contractor", "gig", "project-based", "temporary"),
    "part-time": ("part-time", "part time", "part_time"),
    "full-time": ("full-time", "full time", "full_time", "permanent"),
}


def job_kinds(job: Job) -> set[str]:
    """What kind of opportunity a listing is, from its type field and title. Empty if unclear."""
    text = f"{job.job_type} {job.title}".lower()
    return {kind for kind, words in TYPE_WORDS.items() if any(w in text for w in words)}


def wanted_types(profile: dict[str, Any], query: str = "") -> set[str]:
    """The kinds the user asked for. A query that names a kind overrides the profile."""
    from_query = {k for k, words in TYPE_WORDS.items() if any(w in query.lower() for w in words)}
    if from_query:
        return from_query
    raw = " ".join(map(str, profile.get("opportunity_types") or [])).lower()
    return {k for k, words in TYPE_WORDS.items() if any(w in raw for w in words)}


def filter_by_type(jobs: list[Job], wanted: set[str], minimum: int = 3) -> list[Job]:
    """Keep jobs of the wanted kinds (or of unclear kind). If that leaves too few, put
    matching kinds first and the rest after, rather than showing nothing."""
    if not wanted:
        return jobs
    keep = [j for j in jobs if not job_kinds(j) or job_kinds(j) & wanted]
    if len(keep) >= minimum:
        exact = [j for j in keep if job_kinds(j) & wanted]
        return exact + [j for j in keep if j not in exact]
    rest = [j for j in jobs if j not in keep]
    return keep + rest


STOPWORDS = {"and", "or", "the", "a", "an", "of", "in", "for", "with", "to", "i", "my", "jobs", "job", "work"}


def search_terms(profile: dict[str, Any], query: str = "") -> list[str]:
    """Search terms, most important first: the user's query, then roles, keywords and skills."""
    raw: list[str] = []
    if query:
        raw.append(query)
    for key in ("search_keywords", "desired_roles", "skills"):
        val = profile.get(key) or []
        raw += val if isinstance(val, list) else [str(val)]
    seen, out = set(), []
    for t in raw:
        t = re.sub(r"\s+", " ", str(t).lower()).strip()
        if t and t not in STOPWORDS and t not in seen:
            seen.add(t)
            out.append(t)
    return out[:15]


BLOCKING_LOCATIONS = ("usa only", "us only", "u.s. only", "united states only", "uk only", "canada only",
                      "europe only", "eu only", "north america", "latam", "americas")
FRIENDLY_LOCATIONS = ("worldwide", "anywhere", "africa", "emea", "nigeria", "global")


def score_job(job: Job, terms: list[str], profile: dict[str, Any]) -> float:
    title = job.title.lower()
    tags = " ".join(job.tags).lower()
    desc = job.description.lower()
    score = 0.0
    for rank, term in enumerate(terms):
        weight = 1.5 if rank < 3 else 1.0
        words = [w for w in re.split(r"[\s/,]+", term) if w and w not in STOPWORDS]
        if not words:
            continue
        if term in title:
            score += 6 * weight
        elif all(w in title for w in words):
            score += 4 * weight
        elif any(len(w) > 3 and w in title for w in words):
            score += 1.5 * weight
        if term in tags:
            score += 2 * weight
        if re.search(r"\b" + re.escape(term) + r"\b", desc):
            score += 1 * weight
    if score == 0:
        return 0

    loc = job.location.lower()
    home = str(profile.get("location") or settings.default_location).lower()
    remote_ok = profile.get("remote_ok", True)
    if any(b in loc for b in BLOCKING_LOCATIONS) and home not in loc:
        score *= 0.2
    if any(f in loc for f in FRIENDLY_LOCATIONS) or (home and home in loc):
        score *= 1.4
    if not job.remote and home and home not in loc and job.source != "Jooble":
        score *= 0.3 if remote_ok else 0.1
    level = str(profile.get("experience_level", "")).lower()
    if level in ("entry", "student", "graduate", "beginner", "junior") and re.search(r"\b(senior|lead|principal|staff|head of)\b", title):
        score *= 0.3
    if re.search(r"\b(intern|internship|junior|entry|graduate|trainee)\b", title) and level in ("entry", "student", "graduate", "beginner", "junior"):
        score *= 1.3
    return score


RANK_PROMPT = """You help a young job seeker pick opportunities. You get their profile and a numbered list of real job listings.
Pick the best {n} for this person (fewer if few fit). Only use numbers from the list. Never invent jobs, companies or links.
For each pick write "why": one short, specific sentence (max 25 words) on why it fits them, mentioning their skills or goals.
Reply with JSON only: {{"picks": [{{"n": <number>, "why": "<sentence>"}}]}}"""


async def rank_jobs(llm: LLM, profile: dict[str, Any], jobs: list[Job], n: int = 5) -> list[Job]:
    """Let the LLM choose and explain from the shortlist. Falls back to keyword order."""
    shortlist = jobs[:12]
    if not shortlist:
        return []
    if not llm.available:
        return shortlist[:n]
    listing = "\n".join(
        f"{i + 1}. {j.title} | {j.company} | {j.location} | {j.job_type} | {j.description[:300]}"
        for i, j in enumerate(shortlist)
    )
    try:
        data = await llm.chat_json([
            {"role": "system", "content": RANK_PROMPT.format(n=n)},
            {"role": "user", "content": f"PROFILE:\n{profile_brief(profile)}\n\nLISTINGS:\n{listing}"},
        ], temperature=0.2, max_tokens=700)
    except LLMError:
        return shortlist[:n]
    picked: list[Job] = []
    for p in data.get("picks", []) if isinstance(data.get("picks"), list) else []:
        try:
            idx = int(p.get("n")) - 1
        except (TypeError, ValueError, AttributeError):
            continue
        if 0 <= idx < len(shortlist) and shortlist[idx] not in picked:
            job = shortlist[idx]
            job.why = str(p.get("why", ""))[:200]
            picked.append(job)
        if len(picked) >= n:
            break
    return picked or shortlist[:n]


def profile_brief(profile: dict[str, Any]) -> str:
    keys = ["name", "background", "skills", "experience_level", "experience", "desired_roles",
            "opportunity_types", "location", "remote_ok", "goals"]
    lines = []
    for k in keys:
        v = profile.get(k)
        if v in (None, "", []):
            continue
        lines.append(f"{k}: {', '.join(map(str, v)) if isinstance(v, list) else v}")
    return "\n".join(lines) or "(no profile yet)"


def format_job(i: int, job: Job) -> str:
    lines = [f"**Job {i}: {job.title}**", f"   {job.company} · {job.location}"]
    extra = " · ".join(x for x in (job.job_type, job.salary, f"posted {job.posted}" if job.posted else "") if x)
    if extra:
        lines.append(f"   {extra}")
    if job.why:
        lines.append(f"   Why: {job.why}")
    lines.append(f"   Apply: {job.url}")
    link = SOURCE_LINKS.get(job.source)
    lines.append(f"   Source: {job.source} ({link})" if link else f"   Source: {job.source}")
    return "\n".join(lines)
