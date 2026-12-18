"""Opportunity search from free job APIs.

The LLM never writes links or job details. It only picks from jobs these APIs
returned (by number) and says in one line why each fits. Every link shown to a
user comes straight from the API response.

Sources:
- Remotive (no key): remote jobs. Terms: link back to the listing, name Remotive
  as the source, fetch at most ~4 times a day. We cache the feed for 6 hours.
- Arbeitnow (no key): mostly Europe/remote. Cached for 1 hour.
- Jooble (free key per country site, e.g. ng.jooble.org for Nigeria): local jobs.
- JSearch (RapidAPI, free plan 200 requests a month): Google-for-Jobs listings from local boards such as MyJobMag.
- Himalayas (no key): remote jobs with the countries each one accepts. Terms: show
  a visible credit with a link to himalayas.app, send people to `applicationLink`,
  don't pass the jobs on to other job boards. Data refreshes daily; cached 12 hours.
- Remote OK (no key): remote jobs. Terms: link back to Remote OK where the data is
  shown. The first element of the feed is a legal notice and is skipped. Cached 6 hours.
- We Work Remotely (RSS, no key): remote jobs. Terms: attribute links back to We Work
  Remotely and don't bypass its site when applying, so we link to its listing page.
  Cached 6 hours.
- Jobicy (no key): remote jobs from the last 7 days. Terms: keep Jobicy as the source,
  keep its listing link, don't present the jobs as our own, poll at most once an hour.
  Cached 6 hours.
- Startup job pages (no key): the public job board APIs of Greenhouse, Lever and Ashby,
  one request per company in STARTUP_BOARDS. The link is the company's own job page,
  which also suits cold emails. Cached 6 hours per company.
- Hacker News "Who is hiring" (no key): the monthly thread, read through the free HN
  Search API (hn.algolia.com). Each top-level comment is one company's post; the link
  is that comment on Hacker News. Cached 6 hours.
"""
from __future__ import annotations

import datetime as dt
import email.utils
import html
import logging
import re
import time
import asyncio
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field, replace
from typing import Any

import httpx

from .config import settings
from .llm import LLM, LLMError

log = logging.getLogger(__name__)

REMOTIVE_TTL = 6 * 3600
ARBEITNOW_TTL = 3600
JOOBLE_TTL = 3600
JSEARCH_TTL = 12 * 3600
JSEARCH_STOP_AT = 10  # stop calling JSearch when this few requests are left this month
HIMALAYAS_TTL = 12 * 3600
REMOTEOK_TTL = 6 * 3600
WWR_TTL = 6 * 3600
MYJOBMAG_TTL = 3600
JOBICY_TTL = 6 * 3600
BOARD_TTL = 6 * 3600
HN_TTL = 6 * 3600
HN_SOURCE = "Hacker News: Who is hiring"
# The job cache keeps at most this many searches. Keys include user search words, so without a cap
# it would grow for as long as the bot runs.
CACHE_MAX = 300
CACHE_KEEP = 24 * 3600  # nothing is cached longer than a day (the longest TTL is 12 hours)

# Shown under every listing, so each source gets the visible credit and link back
# its terms ask for.
SOURCE_LINKS = {
    "Remotive": "https://remotive.com",
    "Arbeitnow": "https://www.arbeitnow.com",
    "Jooble": "https://jooble.org",
    "Himalayas": "https://himalayas.app",
    "Remote OK": "https://remoteok.com",
    "We Work Remotely": "https://weworkremotely.com",
    "Jobicy": "https://jobicy.com",
    HN_SOURCE: "https://news.ycombinator.com",
}
# Jobs from a company's own job page are credited to that company ("Supabase careers page").
BOARD_SUFFIX = " careers page"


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
    workplace: str = ""  # "Hybrid" when the source says so
    searched_place: str = ""  # the place a location search (Jooble) was asked for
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
        self._inflight: dict[str, asyncio.Future] = {}  # searches on their way, so two users share one request
        self.status: dict[str, str] = {}  # last result per source, for the start-up check
        self._jsearch_day = ("", 0)  # (date, requests made that day)
        self._jsearch_left: int | None = None  # requests left this month, from JSearch's own header

    # ---- sources ------------------------------------------------------------
    async def _cached(self, key: str, ttl: float, fetch) -> list[Job]:
        hit = self._cache.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
        running = self._inflight.get(key)
        if running:  # the same search is already on its way: wait for it instead of asking twice
            return await asyncio.shield(running)
        task = asyncio.ensure_future(self._fetch_into_cache(key, hit, fetch))
        self._inflight[key] = task
        try:
            return await asyncio.shield(task)
        finally:
            if task.done():
                self._inflight.pop(key, None)
            else:
                task.add_done_callback(lambda _t: self._inflight.pop(key, None))

    async def _fetch_into_cache(self, key: str, hit, fetch) -> list[Job]:
        try:
            jobs = await fetch()
        except Exception as e:  # network or format problems shouldn't break the bot
            err = str(e)
            if settings.jooble_api_key:
                err = err.replace(settings.jooble_api_key, "<key>")  # Jooble puts the key in the address
            if settings.jsearch_api_key:
                err = err.replace(settings.jsearch_api_key, "<key>")
            log.warning("job source %s failed: %s", key, err)
            self.status[key] = f"failed ({err[:120]})"
            return hit[1] if hit else []
        self._cache[key] = (time.time(), jobs)
        self._prune_cache()
        self.status[key] = f"{len(jobs)} jobs"
        return jobs

    def _prune_cache(self, now: float | None = None) -> None:
        """Drop searches older than a day, then the oldest ones while there are more than CACHE_MAX."""
        if len(self._cache) <= CACHE_MAX:
            return
        now = now if now is not None else time.time()
        for key in [k for k, (at, _) in self._cache.items() if now - at > CACHE_KEEP]:
            del self._cache[key]
        if len(self._cache) > CACHE_MAX:
            for key, _ in sorted(self._cache.items(), key=lambda kv: kv[1][0])[:len(self._cache) - CACHE_MAX]:
                del self._cache[key]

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
                    remote=bool(re.search(r"\bremote\b", f"{j.get('title', '')} {j.get('location', '')} {j.get('type', '')}", re.I)),
                    searched_place=location,
                ))
            return out
        return await self._cached(f"jooble:{keywords}|{location}", JOOBLE_TTL, fetch)

    async def jsearch(self, keywords: str, place: str, country_code: str) -> list[Job]:
        """Listings from Google for Jobs through JSearch. Cached for 12 hours and capped per day, because the free
        plan is only 200 requests a month."""
        if not settings.jsearch_api_key or not keywords:
            return []
        query = f"{keywords} in {place}" if place else keywords
        key = f"jsearch:{query.lower()}|{country_code}"
        hit = self._cache.get(key)
        if hit and time.time() - hit[0] < JSEARCH_TTL:
            return hit[1]
        today = dt.date.today().isoformat()
        day, used = self._jsearch_day
        used = used if day == today else 0
        if used >= settings.jsearch_daily_limit or (
                self._jsearch_left is not None and self._jsearch_left <= JSEARCH_STOP_AT):
            return hit[1] if hit else []
        self._jsearch_day = (today, used + 1)

        async def fetch() -> list[Job]:
            params = {"query": query, "num_pages": "1", "date_posted": "month"}
            if country_code:
                params["country"] = country_code
            r = await self._client.get(
                "https://jsearch.p.rapidapi.com/search-v2", params=params,
                headers={"x-rapidapi-host": "jsearch.p.rapidapi.com", "x-rapidapi-key": settings.jsearch_api_key})
            left = r.headers.get("X-RateLimit-Requests-Remaining")
            if left and left.isdigit():
                self._jsearch_left = int(left)
            r.raise_for_status()
            out = []
            for j in (r.json().get("data") or {}).get("jobs", []):
                country = {"NG": "Nigeria", "GH": "Ghana", "KE": "Kenya", "ZA": "South Africa"}.get(
                    str(j.get("job_country") or ""), j.get("job_country"))
                where = ", ".join(dict.fromkeys(x for x in (j.get("job_city"), j.get("job_state"), country) if x))
                types = j.get("job_employment_types") or []
                out.append(Job(
                    id=f"jsearch:{j.get('job_id')}",
                    title=strip_html(j.get("job_title", "")),
                    company=j.get("employer_name") or "",
                    location=where or ("Remote" if j.get("job_is_remote") else ""),
                    url=j.get("job_apply_link") or "",
                    source=j.get("job_publisher") or "Google Jobs",  # the board that really lists it, e.g. MyJobMag
                    job_type=", ".join(t.replace("_", " ").title() for t in types) if types else "",
                    salary=j.get("job_salary_string") or "",
                    posted=(j.get("job_posted_at_datetime_utc") or "")[:10],
                    description=strip_html(j.get("job_description", "")),
                    remote=bool(j.get("job_is_remote")),
                    searched_place=place,
                ))
            return out
        return await self._cached(key, JSEARCH_TTL, fetch)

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

    async def myjobmag(self) -> list[Job]:
        """MyJobMag's public XML feed of Nigerian jobs (published for reuse; each listing links back to MyJobMag)."""
        async def fetch() -> list[Job]:
            r = await self._client.get("https://www.myjobmag.com/jobsxml.xml")
            r.raise_for_status()
            root = ET.fromstring(r.content)
            out = []
            for item in root.iter("item"):
                def text(tag: str) -> str:
                    return (item.findtext(tag) or "").strip()
                raw_title = html.unescape(text("title"))
                title, _, company = raw_title.rpartition(" at ")
                if not title:
                    title, company = raw_title, ""
                try:
                    posted = email.utils.parsedate_to_datetime(text("pubDate")).date().isoformat()
                except (TypeError, ValueError):
                    posted = ""
                link = text("link") or text("guid")
                out.append(Job(
                    id=f"myjobmag:{text('guid') or link}",
                    title=title,
                    company=company,
                    location="Nigeria",
                    url=link,  # the MyJobMag listing, where people apply
                    source="MyJobMag",
                    posted=posted,
                    tags=[t for t in (text("industry"),) if t],
                    description=strip_html(text("description"))[:3000],
                ))
            return out
        return await self._cached("myjobmag", MYJOBMAG_TTL, fetch)

    async def jobicy(self) -> list[Job]:
        async def fetch() -> list[Job]:
            r = await self._client.get("https://jobicy.com/api/jobs", params={"count": 100})
            r.raise_for_status()
            out = []
            for j in r.json().get("jobs", []):
                kinds = j.get("jobType") or []
                kinds = kinds if isinstance(kinds, list) else [kinds]
                industry = j.get("jobIndustry") or []
                industry = industry if isinstance(industry, list) else [industry]
                out.append(Job(
                    id=f"jobicy:{j.get('id')}",
                    title=html.unescape(j.get("jobTitle") or ""),
                    company=html.unescape(j.get("companyName") or ""),
                    location=j.get("jobGeo") or "Anywhere",
                    url=j.get("url") or "",  # Jobicy's own listing, as its terms ask
                    source="Jobicy",
                    job_type=", ".join(str(k) for k in kinds if k),
                    salary=salary_text(j.get("salaryMin"), j.get("salaryMax"), j.get("salaryCurrency"), j.get("salaryPeriod")),
                    posted=str(j.get("pubDate") or "")[:10],
                    tags=[html.unescape(str(t)) for t in industry + [j.get("jobLevel")] if t],
                    description=strip_html(j.get("jobDescription") or j.get("jobExcerpt") or "")[:3000],
                    remote=True,
                ))
            return out
        return await self._cached("jobicy", JOBICY_TTL, fetch)

    async def startup_board(self, ats: str, slug: str, name: str) -> list[Job]:
        """One company's public job board on Greenhouse, Lever or Ashby."""
        fetchers = {"greenhouse": self._greenhouse, "lever": self._lever, "ashby": self._ashby}
        if ats not in fetchers or not re.fullmatch(r"[A-Za-z0-9._-]{1,80}", slug):
            return []
        return await self._cached(f"{ats}:{slug}", BOARD_TTL, lambda: fetchers[ats](slug, name))

    async def startup_boards(self) -> list[Job]:
        results = await asyncio.gather(*(self.startup_board(a, s, n) for a, s, n in settings.startup_boards))
        return [j for jobs in results for j in jobs]

    async def _greenhouse(self, slug: str, name: str) -> list[Job]:
        r = await self._client.get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", params={"content": "true"})
        r.raise_for_status()
        out = []
        for j in r.json().get("jobs", []):
            place = ((j.get("location") or {}).get("name") or "").strip()
            company = j.get("company_name") or name
            out.append(Job(
                id=f"greenhouse:{slug}:{j.get('id')}",
                title=j.get("title", ""),
                company=company,
                location=place,
                url=j.get("absolute_url") or "",
                source=company + BOARD_SUFFIX,
                posted=str(j.get("first_published") or j.get("updated_at") or "")[:10],
                tags=[d.get("name", "") for d in (j.get("departments") or []) if isinstance(d, dict)],
                # Greenhouse sends the description as escaped HTML.
                description=strip_html(html.unescape(j.get("content") or ""))[:3000],
                remote="remote" in place.lower(),
            ))
        return out

    async def _lever(self, slug: str, name: str) -> list[Job]:
        r = await self._client.get(f"https://api.lever.co/v0/postings/{slug}", params={"mode": "json"})
        r.raise_for_status()
        out = []
        for j in r.json():
            cats = j.get("categories") or {}
            place = cats.get("location") or ", ".join(cats.get("allLocations") or [])
            created = j.get("createdAt")
            pay = j.get("salaryRange") or {}
            out.append(Job(
                id=f"lever:{slug}:{j.get('id')}",
                title=j.get("text", ""),
                company=name,
                location=place,
                url=j.get("hostedUrl") or "",
                source=name + BOARD_SUFFIX,
                job_type=cats.get("commitment") or "",
                salary=salary_text(pay.get("min"), pay.get("max"), pay.get("currency"), pay.get("interval")) if pay else "",
                posted=time.strftime("%Y-%m-%d", time.gmtime(created / 1000)) if isinstance(created, (int, float)) else "",
                tags=[t for t in (cats.get("team"), cats.get("department")) if t],
                description=(j.get("descriptionPlain") or "")[:3000],
                remote=(j.get("workplaceType") or "").lower() == "remote" or "remote" in place.lower(),
                workplace="Hybrid" if (j.get("workplaceType") or "").lower() == "hybrid" else "",
            ))
        return out

    async def _ashby(self, slug: str, name: str) -> list[Job]:
        r = await self._client.get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}",
                                   params={"includeCompensation": "true"})
        r.raise_for_status()
        kinds = {"FullTime": "Full time", "PartTime": "Part time", "Intern": "Internship",
                 "Contract": "Contract", "Temporary": "Temporary"}
        out = []
        for j in r.json().get("jobs", []):
            if j.get("isListed") is False:  # only reachable by direct link; the company keeps it off its board
                continue
            pay = j.get("compensation") or {}
            out.append(Job(
                id=f"ashby:{slug}:{j.get('id') or j.get('jobUrl')}",
                title=j.get("title", ""),
                company=name,
                location=j.get("location") or "",
                url=j.get("jobUrl") or "",
                source=name + BOARD_SUFFIX,
                job_type=kinds.get(j.get("employmentType") or "", j.get("employmentType") or ""),
                salary=pay.get("compensationTierSummary") or pay.get("scrapeableCompensationSalarySummary") or "",
                posted=str(j.get("publishedAt") or "")[:10],
                tags=[t for t in (j.get("department"), j.get("team")) if t],
                description=(j.get("descriptionPlain") or "")[:3000],
                # Ashby counts Hybrid as remote; Alice treats only fully remote jobs as remote.
                remote=(j.get("workplaceType") or "") == "Remote" or (j.get("isRemote") is True and not j.get("workplaceType")),
                workplace="Hybrid" if (j.get("workplaceType") or "") == "Hybrid" else "",
            ))
        return out

    async def hn_hiring(self) -> list[Job]:
        async def fetch() -> list[Job]:
            base = "https://hn.algolia.com/api/v1/search_by_date"
            r = await self._client.get(base, params={"tags": "story,author_whoishiring", "hitsPerPage": 10})
            r.raise_for_status()
            story = next((h for h in r.json().get("hits", [])
                          if (h.get("title") or "").lower().startswith("ask hn: who is hiring")), None)
            if not story:
                return []
            story_id = str(story.get("objectID"))
            hits: list[dict[str, Any]] = []
            for page in range(3):  # a month's thread with its replies can pass 1,000 comments
                r = await self._client.get(base, params={"tags": f"comment,story_{story_id}",
                                                         "hitsPerPage": 1000, "page": page})
                r.raise_for_status()
                data = r.json()
                hits += data.get("hits", [])
                if page + 1 >= int(data.get("nbPages") or 1):
                    break
            out = []
            for c in hits:
                if str(c.get("parent_id")) != story_id:  # replies to a post, not job posts
                    continue
                job = hn_post_to_job(c)
                if job:
                    out.append(job)
            return out
        return await self._cached("hn", HN_TTL, fetch)

    async def check_sources(self) -> dict[str, str]:
        """Fetch every source that needs no search words once, and say how each did (for the start-up log)."""
        calls = {"remotive": self.remotive, "arbeitnow": self.arbeitnow, "remoteok": self.remoteok,
                 "weworkremotely": self.weworkremotely, "jobicy": self.jobicy,
                 "startups": self.startup_boards, "hn": self.hn_hiring}
        tasks = [f() for name, f in calls.items() if name in settings.job_sources]
        if "jooble" in settings.job_sources and settings.jooble_api_key:
            tasks.append(self.jooble("developer", settings.default_location))  # a broad search, to test the key
        await asyncio.gather(*tasks)
        return dict(self.status)

    async def candidates(self, profile: dict[str, Any], query: str = "") -> list[Job]:
        terms = search_terms(profile, query)
        location = profile.get("location") or settings.default_location
        city, country = place_of(profile)

        async def jooble() -> list[Job]:
            # Jooble searches server-side; use the top few terms as keywords.
            words = " ".join(terms[:3]) or "graduate"
            found = await self.jooble(words, location)
            if city and country and len(found) < 8:
                found += await self.jooble(words, country)  # few jobs in their city: look across the country
            if len(found) < 5 and len(terms) > 1:
                found += await self.jooble(terms[0], country or location)  # fewer words, more results
            return found

        sources = settings.job_sources
        calls = []  # in the same order as before, so ties and duplicates resolve the same way
        if "remotive" in sources:
            calls.append(self.remotive())
        if "arbeitnow" in sources:
            calls.append(self.arbeitnow())
        if "jooble" in sources:
            calls.append(jooble())
        if "jsearch" in sources and settings.jsearch_api_key and country:
            # A place search, so it only helps when we know where they are.
            calls.append(self.jsearch(" ".join(terms[:2]) or "graduate",
                                      ", ".join(x for x in (city, country) if x), COUNTRY_CODES.get(country, "")))
        if "myjobmag" in sources and country == "Nigeria":
            calls.append(self.myjobmag())  # a Nigeria-only feed, so only for people there
        if "himalayas" in sources:
            calls.append(self.himalayas(terms[0] if terms else "entry level", country_of(location)))
        if "remoteok" in sources:
            calls.append(self.remoteok())
        if "weworkremotely" in sources:
            calls.append(self.weworkremotely())
        if "jobicy" in sources:
            calls.append(self.jobicy())
        if "startups" in sources:
            calls.append(self.startup_boards())
        if "hn" in sources:
            calls.append(self.hn_hiring())
        # All sources at once: a cold first search waits for the slowest one, not for all of them in turn.
        jobs: list[Job] = [j for found in await asyncio.gather(*calls) for j in found]
        jobs = dedupe([j for j in jobs if j.url.startswith("http") and is_fresh(j)])
        remote = remote_wanted(profile, query)
        if remote is not None:
            jobs = [j for j in jobs if j.remote == remote]
        near: dict[str, int] = {}
        if remote is False:
            # Not remote means near them: keep jobs in their city or country, closest first.
            city, country = place_of(profile)
            if city or country:
                near = {j.id: nearness(j, city, country) for j in jobs}
                jobs = [j for j in jobs if near[j.id]]
        scored = [(score_job(j, terms, profile) * (1 + near.get(j.id, 0)), j) for j in jobs]
        scored = [s for s in scored if s[0] > 0]
        scored.sort(key=lambda s: s[0], reverse=True)
        return filter_by_type([j for _, j in scored], wanted_types(profile, query))

    async def aclose(self) -> None:
        await self._client.aclose()


ROLE_WORDS = ("engineer", "developer", "designer", "manager", "analyst", "scientist", "intern", "lead",
              "writer", "marketer", "marketing", "sales", "support", "product", "devops", "sre", "architect",
              "researcher", "specialist", "consultant", "associate", "coordinator", "head of", "founding")
WORKPLACE_WORDS = ("remote", "onsite", "on-site", "on site", "hybrid", "in office", "in-office")


def hn_post_to_job(c: dict[str, Any]) -> Job | None:
    """Turn a top-level "Who is hiring" comment into a Job.

    Posts usually open with a line like "Acme | Backend Engineer | Remote (EU) | Full-time".
    A post without that first line isn't a job post we can read, so it is skipped.
    """
    raw = c.get("comment_text") or ""
    first = re.split(r"<p>|<br\s*/?>|\n", raw, maxsplit=1)[0]
    first = strip_html(first)
    parts = [p.strip() for p in first.split("|") if p.strip()]
    if len(parts) < 2 or not c.get("objectID"):
        return None
    company = re.sub(r"\s*\(.*?\)\s*$", "", parts[0])[:80]
    rest = parts[1:]
    title = next((p for p in rest if any(w in p.lower() for w in ROLE_WORDS)), "")
    places = [p for p in rest if any(w in p.lower() for w in WORKPLACE_WORDS)]
    if not title:
        title = next((p for p in rest if p not in places and not p.lower().startswith("http")), "")
    if not title:
        return None
    low = first.lower()
    remote = "remote" in low and not re.search(r"\bno remote\b|\bnot remote\b", low)
    created = c.get("created_at_i")
    return Job(
        id=f"hn:{c.get('objectID')}",
        title=title[:140],
        company=company,
        location=", ".join(places)[:140] or "See post",
        url=f"https://news.ycombinator.com/item?id={int(c['objectID'])}",
        source=HN_SOURCE,
        job_type=next((p for p in rest if re.search(r"full[- ]?time|part[- ]?time|contract|intern", p, re.I)), ""),
        posted=time.strftime("%Y-%m-%d", time.gmtime(created)) if isinstance(created, (int, float)) else "",
        description=strip_html(raw)[:3000],
        remote=remote,
    )


REMOTE_WORDS = ("remote", "work from home", "wfh", "anywhere")
ONSITE_WORDS = ("on-site", "onsite", "on site", "in-person", "in person", "in office", "office-based",
                "hybrid", "local", "near me", "around me", "close to me", "nearby", "in my area", "in my city",
                "physical")
PLACE_WORDS_RE = re.compile(
    r"\b(?:remote(?:ly)?|work from home|wfh|anywhere|on-?site|on site|in-?person|in office|office-based|hybrid|"
    r"local|near me|around me|close to me|nearby|in my (?:area|city|country)|physical)\b", re.I)

# Countries people are likely to name. Lower case; aliases map to the name job boards use.
COUNTRY_ALIASES = {"uk": "United Kingdom", "u.k.": "United Kingdom", "england": "United Kingdom",
                   "usa": "United States", "us": "United States", "u.s.": "United States", "america": "United States",
                   "uae": "United Arab Emirates", "naija": "Nigeria"}
COUNTRIES = {c.lower(): c for c in (
    "Nigeria", "Ghana", "Kenya", "South Africa", "Egypt", "Morocco", "Rwanda", "Uganda", "Tanzania", "Ethiopia",
    "Senegal", "Cameroon", "Ivory Coast", "Cote d'Ivoire", "Benin", "Togo", "Zambia", "Zimbabwe", "Botswana",
    "Namibia", "Tunisia", "Algeria", "Sierra Leone", "Liberia", "Gambia", "Malawi", "Mozambique", "Angola",
    "United Kingdom", "Ireland", "Germany", "France", "Netherlands", "Belgium", "Spain", "Portugal", "Italy",
    "Switzerland", "Austria", "Sweden", "Norway", "Denmark", "Finland", "Poland", "Czech Republic", "Romania",
    "Greece", "Turkey", "Estonia", "Lithuania", "Latvia", "Ukraine", "United States", "Canada", "Mexico",
    "Brazil", "Argentina", "Chile", "Colombia", "Peru", "India", "Pakistan", "Bangladesh", "Sri Lanka",
    "China", "Japan", "South Korea", "Singapore", "Malaysia", "Indonesia", "Philippines", "Vietnam",
    "Thailand", "Australia", "New Zealand", "United Arab Emirates", "Saudi Arabia", "Qatar", "Israel",
)}
# Two-letter country codes JSearch wants.
COUNTRY_CODES = {"Nigeria": "ng", "Ghana": "gh", "Kenya": "ke", "South Africa": "za", "United Kingdom": "gb",
                 "United States": "us", "Canada": "ca", "India": "in", "Uganda": "ug", "Tanzania": "tz",
                 "Rwanda": "rw", "Egypt": "eg", "Germany": "de", "France": "fr", "Australia": "au"}

# Jooble's country sites, so a Jooble job counts as being in that country.
JOOBLE_COUNTRY = {"ng": "Nigeria", "gh": "Ghana", "ke": "Kenya", "za": "South Africa", "uk": "United Kingdom",
                  "us": "United States", "ca": "Canada", "de": "Germany", "in": "India", "eg": "Egypt"}


GENERIC_WORDS_RE = re.compile(r"\b(?:jobs?|opportunit(?:y|ies)|openings?|vacanc(?:y|ies)|positions?|roles?|"
                              r"show me|find me|any|some)\b", re.I)


def strip_place_words(query: str) -> str:
    """'local designer jobs' -> 'designer': where to work is a filter, not a search word, and
    'jobs' says nothing about which jobs."""
    q = PLACE_WORDS_RE.sub(" ", query or "")
    q = GENERIC_WORDS_RE.sub(" ", q)
    return re.sub(r"\s+", " ", q).strip(" ,.-")


# Cities people often name without a country. Lower case -> country.
KNOWN_CITIES = {c: "Nigeria" for c in (
    "lagos", "abuja", "ibadan", "ilorin", "kano", "kaduna", "port harcourt", "benin city", "enugu", "abeokuta",
    "jos", "owerri", "uyo", "calabar", "akure", "osogbo", "ado ekiti", "onitsha", "warri", "asaba", "awka",
    "ikeja", "lekki", "yaba", "victoria island", "ogbomoso", "ife", "ile-ife", "zaria", "maiduguri", "sokoto",
    "makurdi", "lokoja", "minna", "bauchi", "yola", "abakaliki", "umuahia", "gombe", "jalingo", "lafia")}
KNOWN_CITIES.update({"accra": "Ghana", "kumasi": "Ghana", "nairobi": "Kenya", "mombasa": "Kenya",
                     "johannesburg": "South Africa", "cape town": "South Africa", "kigali": "Rwanda",
                     "kampala": "Uganda", "dar es salaam": "Tanzania", "cairo": "Egypt", "london": "United Kingdom",
                     "manchester": "United Kingdom", "dubai": "United Arab Emirates", "toronto": "Canada",
                     "new york": "United States", "berlin": "Germany", "paris": "France", "amsterdam": "Netherlands"})

PLACE_IN_QUERY_RE = re.compile(r"\b(?:in|near|around|within)\s+([a-z][a-z .'-]*?)(?:\s*,\s*([a-z][a-z .'-]*?))?\s*[.?!]*$",
                               re.I)


def place_in_query(query: str, profile: dict[str, Any] | None = None) -> tuple[str, str, str]:
    """'data jobs in Ibadan' -> ('Ibadan', 'Nigeria', 'data jobs'). ('', '', query) when no place is named.

    A word after "in" counts as a place only when it is a country, a city I know, their own
    city, or written with a capital letter, so "jobs in marketing" stays a search for marketing."""
    m = PLACE_IN_QUERY_RE.search(query or "")
    if not m:
        return "", "", query
    first, second = m.group(1).strip(), (m.group(2) or "").strip()
    if re.fullmatch(r"(?:my (?:area|city|country)|me)", first, re.I):
        return "", "", query
    own_city, own_country = place_of(profile or {})
    rest = (query[:m.start()]).strip(" ,.-")
    if second:
        country = country_name(second) or second.title()
        return first.title() if first.islower() else first, country, rest
    if country_name(first):
        return "", country_name(first), rest
    known = KNOWN_CITIES.get(first.lower())
    if known or (own_city and first.lower() == own_city.lower()) or first[:1].isupper():
        city = first.title() if first.islower() else first
        country = known or (own_country if own_city and first.lower() == own_city.lower() else "") or own_country
        return city, country, rest
    return "", "", query


def country_name(text: str) -> str:
    t = (text or "").strip().strip(".").lower()
    return COUNTRY_ALIASES.get(t) or COUNTRIES.get(t, "")


def place_of(profile: dict[str, Any]) -> tuple[str, str]:
    """(city, country) from the profile's location, '' for what isn't known.
    'Ilorin, Nigeria' -> ('Ilorin', 'Nigeria'); 'Nigeria' -> ('', 'Nigeria'); 'Ilorin' -> ('Ilorin', '')."""
    loc = str(profile.get("location") or "")
    parts = [p.strip() for p in loc.split(",") if p.strip() and not re.search(r"\b(?:remote|yes|no|not)\b", p, re.I)]
    if not parts:
        return "", ""
    country = country_name(parts[-1])
    if country:
        return (parts[0] if len(parts) > 1 else ""), country
    return parts[0], ""


def nearness(job: Job, city: str, country: str) -> int:
    """2: in their city. 1: in their country. 0: elsewhere."""
    loc = job.location.lower()
    if city and city.lower() in loc:
        return 2
    if country and (country.lower() in loc
                    or any(a in re.findall(r"[a-z.]+", loc) for a, c in COUNTRY_ALIASES.items() if c == country)):
        return 1
    if job.source == "Jooble" and country:
        site = JOOBLE_COUNTRY.get(settings.jooble_host.split(".")[0])
        if site == country:
            return 1  # a country's Jooble site only lists jobs in that country
        if not site and job.searched_place and country.lower() in job.searched_place.lower():
            return 1  # the main jooble.org site was searched for this place, and Jooble filters by it
    return 0


def work_mode(job: Job) -> str:
    """Remote, Hybrid or On-site, from the source's own fields and the listing's location."""
    where = f"{job.location} {job.job_type}".lower()
    if job.workplace == "Hybrid" or "hybrid" in where:
        return "Hybrid"
    if job.remote or re.search(r"\bremote\b|\banywhere\b|\bworldwide\b", where):
        return "Remote"
    return "On-site"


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


def has_word(word: str, text: str) -> bool:
    """'intern' in 'UX Intern' or 'Interns wanted', but not in 'Internet' or 'International'.
    Whole words only (a plural s is allowed), so short terms like 'ai' or 'r' don't match inside other words."""
    word = word.strip().lower()
    if not word:
        return False
    return re.search(r"(?<![a-z0-9])" + re.escape(word) + r"s?(?![a-z0-9])", text.lower()) is not None


def has_word_start(word: str, text: str) -> bool:
    """'design' in 'Designer': a word that starts with it."""
    word = word.strip().lower()
    return bool(word) and re.search(r"(?<![a-z0-9])" + re.escape(word), text.lower()) is not None


def job_kinds(job: Job) -> set[str]:
    """What kind of opportunity a listing is, from its type field and title. Empty if unclear."""
    text = f"{job.job_type} {job.title}".lower()
    return {kind for kind, words in TYPE_WORDS.items() if any(has_word(w, text) for w in words)}


def wanted_types(profile: dict[str, Any], query: str = "") -> set[str]:
    """The kinds the user asked for. A query that names a kind overrides the profile."""
    from_query = {k for k, words in TYPE_WORDS.items() if any(has_word(w, query) for w in words)}
    if from_query:
        return from_query
    raw = " ".join(map(str, profile.get("opportunity_types") or [])).lower()
    return {k for k, words in TYPE_WORDS.items() if any(has_word(w, raw) for w in words)}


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
    query = strip_place_words(query)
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
        if has_word(term, title):
            score += 6 * weight
        elif all(has_word(w, title) for w in words):
            score += 4 * weight
        elif any(len(w) > 3 and has_word_start(w, title) for w in words):
            score += 1.5 * weight
        if has_word(term, tags):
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
Pick the best {n} for this person (fewer if few fit). Never pick a job in a different field from their background,
skills and roles (e.g. no software engineering jobs for a nurse): returning fewer picks, or none, is better. Only use numbers from the list. Never invent jobs, companies or links.
If there is a SEARCH, it is what they asked for right now: pick jobs that match it first, then use the profile to choose between them.
For each pick write "why": one short, specific sentence (max 25 words) on why it fits them, mentioning their skills or goals.
Write "why" to the person as "you" and "your". Never use their name, "he", "she", "his" or "her". Don't say a job is
remote unless the listing says so. No dashes.
Reply with JSON only: {{"picks": [{{"n": <number>, "why": "<sentence>"}}]}}"""


async def rank_jobs(llm: LLM, profile: dict[str, Any], jobs: list[Job], n: int = 5, query: str = "") -> list[Job]:
    """Let the LLM choose and explain from the shortlist. Falls back to keyword order."""
    shortlist = jobs[:max(12, n * 3)]
    if not shortlist:
        return []
    # The jobs come from a cache that every user shares, so never write on them: copy, then fill in "why".
    fallback = [replace(j, why="") for j in shortlist[:n]]
    if not llm.available:
        return fallback
    listing = "\n".join(
        f"{i + 1}. {j.title} | {j.company} | {j.location} | {j.job_type} | {j.description[:300]}"
        for i, j in enumerate(shortlist)
    )
    try:
        data = await llm.chat_json([
            {"role": "system", "content": RANK_PROMPT.format(n=n)},
            {"role": "user", "content": f"PROFILE:\n{profile_brief(profile)}\n\n"
                                        + (f"SEARCH: {what}\n\n" if (what := strip_place_words(query)) else "")
                                        + f"LISTINGS:\n{listing}"},
        ], temperature=0.2, max_tokens=max(700, n * 120))
    except LLMError:
        return fallback
    picked: list[Job] = []
    for p in data.get("picks", []) if isinstance(data.get("picks"), list) else []:
        try:
            idx = int(p.get("n")) - 1
        except (TypeError, ValueError, AttributeError):
            continue
        if 0 <= idx < len(shortlist) and all(j.id != shortlist[idx].id for j in picked):
            why = re.sub(r"\s*[\u2014\u2013]\s*", ", ", str(p.get("why", "")))[:200]
            picked.append(replace(shortlist[idx], why=why))
        if len(picked) >= n:
            break
    return picked if isinstance(data.get("picks"), list) else fallback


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


def short_title(title: str, limit: int = 80) -> str:
    """'Engineer, Designer, Marketer, ...' posts can name many roles: keep the first few."""
    if len(title) <= limit:
        return title
    parts = [p.strip() for p in title.split(",")]
    out = parts[0]
    for p in parts[1:]:
        if len(out) + len(p) + 2 > limit - 12:
            break
        out += ", " + p
    if out == title:
        return title[:limit - 3].rstrip() + "..."
    return out + " and more" if len(out) < len(title) else out


def short_location(location: str, country: str = "") -> str:
    """A list of 200 countries reads as noise: say how many, and whether theirs is one."""
    parts = [p.strip() for p in location.split(",") if p.strip()]
    if len(parts) <= 6 and len(location) <= 90:
        return location
    if country and any(country.lower() == p.lower() for p in parts):
        return f"{len(parts)} countries, including {country}"
    return f"{len(parts)} countries" if len(parts) > 6 else location[:87].rstrip(", ") + "..."


def format_job(i: int, job: Job, country: str = "") -> str:
    # Where the work happens goes in the title, so it's the first thing people see about each job.
    lines = [f"**Job {i}: {short_title(job.title)} ({work_mode(job)})**",
             f"   {job.company} · {short_location(job.location, country)}"]
    extra = " · ".join(x for x in (job.job_type, job.salary, f"posted {job.posted}" if job.posted else "") if x)
    if extra:
        lines.append(f"   {extra}")
    if job.why:
        lines.append(f"   Why: {job.why}")
    lines.append(f"   Apply: {job.url}")
    link = SOURCE_LINKS.get(job.source)
    lines.append(f"   Source: {job.source} ({link})" if link else f"   Source: {job.source}")
    return "\n".join(lines)
