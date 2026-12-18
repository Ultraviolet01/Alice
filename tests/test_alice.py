"""Offline tests: a fake LLM and mocked job APIs, so no keys or network are needed.

Run:  python -m unittest discover -s tests -v
"""
from __future__ import annotations

import datetime as dt
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["JOOBLE_API_KEY"] = "test-key"
os.environ["JSEARCH_API_KEY"] = "test-js-key"

import httpx  # noqa: E402

from alice import opportunities, prompts  # noqa: E402
from alice.channels import split_message  # noqa: E402
from alice.core import Alice, merge_profile, parse_time, says_yes_to_remote  # noqa: E402
from alice.db import DB  # noqa: E402
from alice.llm import LLM, parse_json  # noqa: E402
from alice.opportunities import JobSearch  # noqa: E402
from alice.resume import ResumeError, extract_text  # noqa: E402
from alice.channels import DeliveryError  # noqa: E402
from alice.opportunities import (Job, SOURCE_LINKS, filter_by_type, format_job, is_fresh,  # noqa: E402
                                 job_kinds, remote_wanted, wanted_types)
from alice.scheduler import checkin_tick, tick  # noqa: E402
from alice.research import Researcher  # noqa: E402
from alice.writing import drop_banned_sentences, fix_dashes, pick_portfolio  # noqa: E402

REMOTIVE = {"jobs": [
    {"id": 1, "url": "https://remotive.com/remote-jobs/design/junior-ui-designer-1", "title": "Junior UI Designer",
     "company_name": "Brightlabs", "category": "Design", "tags": ["figma", "ui"], "job_type": "full_time",
     "publication_date": "2026-12-10T10:00:00", "candidate_required_location": "Worldwide",
     "salary": "$20k - $30k", "description": "<p>We need a <b>Figma</b> UI designer to build mobile app screens.</p>"},
    {"id": 2, "url": "https://remotive.com/remote-jobs/dev/senior-backend-2", "title": "Senior Backend Engineer (Go)",
     "company_name": "Scaler", "category": "Software Development", "tags": ["go"], "job_type": "full_time",
     "publication_date": "2026-12-09T10:00:00", "candidate_required_location": "USA only",
     "description": "Go, Kubernetes, 8+ years."},
    {"id": 3, "url": "https://remotive.com/remote-jobs/design/product-designer-3", "title": "Product Designer",
     "company_name": "Kora", "category": "Design", "tags": ["figma", "ux"], "job_type": "contract",
     "publication_date": "2026-12-11T10:00:00", "candidate_required_location": "EMEA",
     "description": "UX research and Figma prototypes for a fintech app."},
]}
ARBEITNOW = {"data": [
    {"slug": "ux-intern-berlin", "company_name": "Flow GmbH", "title": "UX Design Intern", "description": "Figma, user research",
     "remote": True, "url": "https://www.arbeitnow.com/jobs/ux-intern-berlin", "tags": ["design"], "job_types": ["internship"],
     "location": "Berlin", "created_at": 1796860800},
]}
JOOBLE = {"totalCount": 1, "jobs": [
    {"id": 99, "title": "Graphic &amp; UI Designer", "location": "Lagos", "snippet": "Figma and Canva skills needed",
     "salary": "150000 - 250000 NGN", "source": "jobberman", "type": "Full-time",
     "link": "https://ng.jooble.org/desc/99", "company": "Paystack Partner", "updated": "2026-12-12T08:00:00"},
]}


HIMALAYAS = {"jobs": [
    {"title": "Junior Product Designer", "companyName": "Lumen", "employmentType": "Internship",
     "minSalary": 12000, "maxSalary": 18000, "currency": "USD", "salaryPeriod": "annual",
     "locationRestrictions": ["Nigeria", "Ghana"], "categories": ["Product-Designer"], "parentCategories": ["Design"],
     "description": "<p>Figma prototypes for a mobile banking app.</p>", "pubDate": 1796947200,
     "applicationLink": "https://himalayas.app/companies/lumen/jobs/junior-product-designer?utm_source=api",
     "guid": "https://himalayas.app/companies/lumen/jobs/junior-product-designer"},
    {"title": "Old Designer Role", "companyName": "Stale Co", "employmentType": "Full Time",
     "locationRestrictions": [], "description": "Figma", "pubDate": 1700000000,
     "applicationLink": "https://himalayas.app/companies/stale/jobs/old", "guid": "https://himalayas.app/companies/stale/jobs/old"},
]}
REMOTEOK = [
    {"legal": "API Terms of Service: please link back to Remote OK."},
    {"id": "777", "position": "UI Designer", "company": "Pixel Farm", "location": "Worldwide",
     "tags": ["design", "figma"], "description": "<p>Design app screens in Figma.</p>",
     "url": "https://remoteok.com/remote-jobs/777-ui-designer-pixel-farm", "apply_url": "https://pixelfarm.example/apply",
     "date": "2026-12-11T09:00:00+00:00", "salary_min": 30000, "salary_max": 45000},
    # The same role as Brightlabs' Remotive listing, posted on Remote OK too.
    {"id": "778", "position": "Junior UI Designer", "company": "Brightlabs", "location": "Worldwide",
     "tags": ["figma"], "description": "Figma", "url": "https://remoteok.com/remote-jobs/778", "date": "2026-12-10T09:00:00+00:00"},
]
WWR_RSS = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>We Work Remotely</title>
<item>
  <title>Canvas Studio: Visual Designer (Figma)</title>
  <region>Anywhere in the World</region>
  <category>Design</category>
  <type>Contract</type>
  <description>&lt;p&gt;Brand and UI work in Figma.&lt;/p&gt;</description>
  <pubDate>Fri, 11 Dec 2026 10:00:00 +0000</pubDate>
  <guid>https://weworkremotely.com/remote-jobs/canvas-studio-visual-designer</guid>
  <link>https://weworkremotely.com/remote-jobs/canvas-studio-visual-designer</link>
</item>
</channel></rss>"""

MYJOBMAG_XML = """<?xml version="1.0" encoding="iso-8859-1"?><rss version="2.0"><channel><title>MyJobMag</title>
<item><title><![CDATA[Data Analyst at Acme Nigeria Ltd]]></title><industry><![CDATA[ICT / Telecommunication]]></industry>
<link><![CDATA[https://www.myjobmag.com/jobs/data-analyst-at-acme-nigeria-ltd]]></link>
<guid isPermaLink="false"><![CDATA[https://www.myjobmag.com/jobs/data-analyst-at-acme-nigeria-ltd]]></guid>
<pubDate>Fri, 11 Dec 2026 07:59:11 GMT</pubDate><description><![CDATA[Acme works with data, SQL and Excel.]]></description></item>
<item><title><![CDATA[Receptionist]]></title><link><![CDATA[https://www.myjobmag.com/jobs/receptionist]]></link>
<pubDate>Fri, 11 Dec 2026 07:00:00 GMT</pubDate><description><![CDATA[Front desk.]]></description></item>
</channel></rss>"""

JOBICY = {"jobCount": 2, "jobs": [
    {"id": 501, "url": "https://jobicy.com/jobs/501-junior-ui-designer", "jobSlug": "501-junior-ui-designer",
     "jobTitle": "Junior UI Designer &amp; Illustrator", "companyName": "Pixel Nest", "jobIndustry": ["Design &amp; Multimedia"],
     "jobType": ["full-time"], "jobGeo": "EMEA", "jobLevel": "Junior", "jobExcerpt": "Figma UI work",
     "jobDescription": "<p>Design app screens in <b>Figma</b>.</p>", "pubDate": "2026-12-12 09:00:00",
     "salaryMin": 20000, "salaryMax": 28000, "salaryCurrency": "USD", "salaryPeriod": "yearly"},
    {"id": 502, "url": "https://jobicy.com/jobs/502-data-analyst", "jobTitle": "Data Analyst", "companyName": "Numbr",
     "jobIndustry": ["Data Science"], "jobType": "contract", "jobGeo": "Anywhere", "jobLevel": "Any",
     "jobExcerpt": "SQL", "jobDescription": "SQL and dashboards", "pubDate": "2026-12-11 09:00:00"},
]}
GREENHOUSE = {"jobs": [
    {"id": 7001, "title": "Product Designer, Growth", "updated_at": "2026-12-10T12:00:00-05:00",
     "first_published": "2026-12-09T12:00:00-05:00",
     "location": {"name": "Remote, EMEA"}, "absolute_url": "https://job-boards.greenhouse.io/acmeco/jobs/7001",
     "content": "&lt;p&gt;You will own &lt;b&gt;Figma&lt;/b&gt; prototypes.&lt;/p&gt;",
     "departments": [{"id": 1, "name": "Design"}]},
]}
LEVER = [
    {"id": "abc-123", "text": "UI Designer (Contract)", "hostedUrl": "https://jobs.lever.co/leverco/abc-123",
     "applyUrl": "https://jobs.lever.co/leverco/abc-123/apply", "createdAt": 1797033600000,
     "categories": {"team": "Design", "location": "Lagos, Nigeria", "commitment": "Contract", "allLocations": ["Lagos, Nigeria"]},
     "workplaceType": "hybrid", "descriptionPlain": "Figma, design systems."},
]
ASHBY = {"jobs": [
    {"id": "a1", "title": "Design Intern", "location": "Remote", "isRemote": True, "workplaceType": "Remote",
     "employmentType": "Intern", "publishedAt": "2026-12-12T08:00:00.000+00:00",
     "jobUrl": "https://jobs.ashbyhq.com/ashco/a1", "applyUrl": "https://jobs.ashbyhq.com/ashco/a1/application",
     "descriptionPlain": "Learn Figma with our design team.", "isListed": True,
     "compensation": {"compensationTierSummary": "$2K per month"}},
    {"id": "a2", "title": "Hidden Designer Role", "location": "Remote", "isRemote": True, "workplaceType": "Remote",
     "employmentType": "FullTime", "publishedAt": "2026-12-12T08:00:00.000+00:00",
     "jobUrl": "https://jobs.ashbyhq.com/ashco/a2", "descriptionPlain": "Figma", "isListed": False},
    {"id": "a3", "title": "Visual Designer", "location": "Berlin", "isRemote": True, "workplaceType": "Hybrid",
     "employmentType": "FullTime", "publishedAt": "2026-12-11T08:00:00.000+00:00",
     "jobUrl": "https://jobs.ashbyhq.com/ashco/a3", "descriptionPlain": "Figma, branding", "isListed": True},
]}
HN_STORIES = {"hits": [
    {"objectID": "4444", "title": "Ask HN: Who wants to be hired? (December 2026)", "created_at_i": 1796112000},
    {"objectID": "4321", "title": "Ask HN: Who is hiring? (December 2026)", "created_at_i": 1796112000},
]}
HN_COMMENTS = {"hits": [
    {"objectID": "5001", "parent_id": 4321, "story_id": 4321, "created_at_i": 1796976000,
     "comment_text": "Fernly | Junior Product Designer | REMOTE (worldwide) | Full-time | https://fernly.example<p>We need a Figma designer for our app."},
    {"objectID": "5002", "parent_id": 5001, "story_id": 4321, "created_at_i": 1796976000,
     "comment_text": "Is this open to juniors?"},
    {"objectID": "5003", "parent_id": 4321, "story_id": 4321, "created_at_i": 1796976000,
     "comment_text": "Shout out to everyone hiring this month!"},
    {"objectID": "5004", "parent_id": 4321, "story_id": 4321, "created_at_i": 1796976000,
     "comment_text": "Orbit Labs (YC W26) | Berlin, ONSITE | Senior Designer<p>Brand and Figma work."},
]}


def extra_sources_transport(calls: list[str]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if request.url.host == "himalayas.app":
            if request.url.params.get("country") == "Atlantis":
                return httpx.Response(400, json={"error": "unknown country"})
            return httpx.Response(200, json=HIMALAYAS)
        if request.url.host == "remoteok.com":
            return httpx.Response(200, json=REMOTEOK)
        if request.url.host == "weworkremotely.com":
            return httpx.Response(200, content=WWR_RSS, headers={"content-type": "application/rss+xml"})
        if request.url.host == "jobicy.com":
            return httpx.Response(200, json=JOBICY)
        if request.url.host == "www.myjobmag.com":
            return httpx.Response(200, content=MYJOBMAG_XML.encode("latin-1"), headers={"content-type": "application/xml"})
        if request.url.host == "boards-api.greenhouse.io":
            if request.url.path == "/v1/boards/acmeco/jobs":
                return httpx.Response(200, json=GREENHOUSE)
            return httpx.Response(404, json={"status": 404, "error": "Job not found"})
        if request.url.host == "api.lever.co" and request.url.path == "/v0/postings/leverco":
            return httpx.Response(200, json=LEVER)
        if request.url.host == "api.ashbyhq.com" and request.url.path == "/posting-api/job-board/ashco":
            return httpx.Response(200, json=ASHBY)
        if request.url.host == "hn.algolia.com":
            tags = request.url.params.get("tags", "")
            if tags == "story,author_whoishiring":
                return httpx.Response(200, json=HN_STORIES)
            if tags == "comment,story_4321":
                return httpx.Response(200, json=HN_COMMENTS)
            return httpx.Response(200, json={"hits": []})
        return mock_transport(calls).handle_request(request)
    return httpx.MockTransport(handler)


REMOTIVE_URLS = [j["url"] for j in REMOTIVE["jobs"]]

# The fixtures are dated December 2026. Pin "today" so the freshness check doesn't
# start dropping them as the real date moves on.
opportunities._today = lambda: dt.date(2026, 12, 13)
JSEARCH = {"status": "OK", "data": {"jobs": [
    {"job_id": "abc", "job_title": "Data Analyst", "employer_name": "Dangote", "job_city": "Lagos", "job_country": "NG",
     "job_publisher": "MyJobMag", "job_apply_link": "https://www.myjobmag.com/job/data-analyst", "job_is_remote": False,
     "job_employment_types": ["FULLTIME"], "job_posted_at_datetime_utc": "2026-12-10T00:00:00.000Z",
     "job_description": "Analyse data with SQL and Excel.", "job_salary_string": ""}], "cursor": "x"}}
OTHER_URLS = [ARBEITNOW["data"][0]["url"], JOOBLE["jobs"][0]["link"]]


def mock_transport(calls: list[str]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if "remotive.com" in request.url.host:
            return httpx.Response(200, json=REMOTIVE)
        if "arbeitnow" in request.url.host:
            page = request.url.params.get("page", "1")
            return httpx.Response(200, json=ARBEITNOW if page == "1" else {"data": []})
        if "jooble" in request.url.host:
            body = json.loads(request.content)
            assert body["location"], "Jooble needs a location"
            return httpx.Response(200, json=JOOBLE)
        if "jsearch" in request.url.host:
            assert request.headers["x-rapidapi-key"] == "test-js-key"
            return httpx.Response(200, json=JSEARCH, headers={"X-RateLimit-Requests-Remaining": "150"})
        return httpx.Response(404)
    return httpx.MockTransport(handler)


class FakeLLM(LLM):
    """Answers by looking at which prompt was used."""

    def __init__(self):
        super().__init__(providers=[])
        self.calls: list[str] = []
        self.last_writing = ""
        self.email_text = ("Subject: Your onboarding flow\nHi Acme team,\nI saw you help small shops take payments by "
                           "QR. I redesigned a fintech app in Figma. You can see it at https://github.com/tolu.\nTolu"
                           "\nTips:\n- Send it to the founder")
        self.email_rewrite = self.email_text

    @property
    def available(self) -> bool:
        return True

    async def chat(self, messages, **kw):
        system = messages[0]["content"]
        user = messages[-1]["content"]
        if system.startswith(prompts.EXTRACT_RESUME[:60]) and "CV TEXT" in user:
            self.calls.append("extract_resume")
            return json.dumps({"name": "Ada Obi", "background": "B.Sc. Computer Science, University of Ilorin",
                               "skills": ["Python", "SQL", "Excel"], "experience_level": "graduate",
                               "desired_roles": ["data analyst"], "search_keywords": ["data analyst", "sql"],
                               "location": "", "remote_ok": True})
        if system == prompts.EXTRACT:
            self.calls.append("extract")
            return json.dumps({"background": "UI/UX bootcamp, Ilorin", "skills": ["Figma", "UI design", "Canva"],
                               "experience_level": "entry", "experience": "Redesigned a fintech app",
                               "desired_roles": ["ui designer", "product designer"],
                               "opportunity_types": ["internship", "remote"], "location": "Nigeria",
                               "remote_ok": True, "search_keywords": ["ui designer", "product designer", "figma"]})
        if system == prompts.GENERATE_PROFILE:
            self.calls.append("profile")
            return "Headline: UI designer\nAbout: I design clean mobile screens."
        if system.startswith("You help a young job seeker"):
            self.calls.append("rank")
            # Pick #2 then #1, plus a bogus number that must be ignored.
            return json.dumps({"picks": [{"n": 2, "why": "Uses Figma"}, {"n": 1, "why": "Entry level"}, {"n": 42, "why": "x"}]})
        if system == prompts.PROPOSAL:
            self.calls.append("proposal")
            self.last_writing = messages[1]["content"]
            return getattr(self, "proposal_text", "Dear team, I'd love to join.\nTips:\n- Add a portfolio link")
        if system == prompts.RESEARCH_BRIEF:
            self.calls.append("brief")
            self.last_brief_input = messages[1]["content"]
            return json.dumps(getattr(self, "brief", {}))
        if system == prompts.COLD_EMAIL:
            self.last_writing = messages[1]["content"]
            if len(messages) > 2:
                self.calls.append("email_rewrite")
                return self.email_rewrite
            self.calls.append("email")
            return self.email_text
        if system.startswith(prompts.AGENT):
            self.calls.append("agent")
            if "save this" in user:
                return json.dumps({"reply": "", "remember": {"skills_add": ["React"]}, "action": "none", "args": {}})
            if "jobs around me" in user.lower():
                return json.dumps({"reply": "Let me look.", "remember": {}, "action": "find_jobs",
                                   "args": {"query": "", "work_mode": "local"}})
            if "jobs" in user.lower():
                return json.dumps({"reply": "Let me look.", "remember": {}, "action": "find_jobs", "args": {"query": ""}})
            if "lagos" in user.lower():
                return json.dumps({"reply": "Noted!", "remember": {"location": "Lagos"}, "action": "none", "args": {}})
            return json.dumps({"reply": "Keep building your portfolio.", "remember": {}, "action": "none", "args": {}})
        if "practice conversation below has ended" in system:
            self.calls.append("feedback")
            return "Score: 7/10"
        if "practice conversation" in system:
            self.calls.append("practice")
            return json.dumps({"tip": "Be specific", "reply": "Tell me about yourself."})
        if system == prompts.DAILY_TIP:
            self.calls.append("tip")
            return "Post one design on LinkedIn today."
        raise AssertionError("unexpected prompt: " + system[:80])


def make_pdf(text: str) -> bytes:
    """Build a tiny valid text PDF by hand (no extra libraries)."""
    content = f"BT /F1 12 Tf 50 750 Td ({text}) Tj ET".encode()
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objs, 1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n" % i + obj + b"\nendobj\n")
    xref = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1))
    for off in offsets:
        out.write(b"%010d 00000 n \n" % off)
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref))
    return out.getvalue()


class AliceBase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DB(os.path.join(self.tmp.name, "t.db"))
        self.llm = FakeLLM()
        self.http_calls: list[str] = []
        self.jobs = JobSearch(httpx.AsyncClient(transport=mock_transport(self.http_calls)))
        self.alice = Alice(self.db, self.llm, self.jobs)

    async def asyncTearDown(self):
        await self.jobs.aclose()
        self.db.close()
        self.tmp.cleanup()

    async def say(self, text, chat="1"):
        return await self.alice.handle("telegram", chat, text)

    async def onboard(self, chat="1"):
        await self.say("/start", chat)
        for answer in ["Tolu", "I did a UI/UX bootcamp in Ilorin. I know Figma, UI design and Canva, and redesigned "
                       "a fintech app. I want UI designer internships or remote gigs", "Ilorin, Nigeria, yes remote"]:
            replies = await self.say(answer, chat)
        return replies


class TidyTextTest(AliceBase):
    async def test_start_with_a_profile_greets_by_name(self):
        await self.onboard()
        reply = (await self.say("/start"))[0]
        self.assertIn("Hi Tolu!", reply)
        self.assertIn("What can I help you with", reply)
        self.assertNotIn("What's your name", reply)
        self.assertIn("Tolu", self.db.get_user("telegram:1")["profile"]["name"])  # profile kept

    async def test_start_after_giving_name_doesnt_ask_again(self):
        await self.say("/start")
        await self.say("Tolu")
        reply = (await self.say("/start"))[0]
        self.assertNotIn("What's your name", reply)
        self.assertIn("Hi Tolu, welcome back", reply)
        self.assertIn("Tell me a little about yourself", reply)

    async def test_new_profile_ends_with_a_short_next_step(self):
        replies = await self.onboard()
        self.assertIn("daily 08:00", replies[-1])
        self.assertLess(len(replies[-1].splitlines()), 6)  # not the whole command list
        self.assertIn("help", replies[-1])

    async def test_buttons_work_like_commands(self):
        from alice.core import button_command
        self.assertEqual(button_command("🔍 Find jobs"), "find")
        self.assertEqual(button_command("❓ Help"), "help")
        self.assertIsNone(button_command("find jobs in Lagos"))
        self.assertIsNone(self.alice.wants_buttons("telegram", "1"))  # no user yet
        await self.say("/start")
        self.assertFalse(self.alice.wants_buttons("telegram", "1"))   # setting up: no buttons
        await self.onboard()
        self.assertTrue(self.alice.wants_buttons("telegram", "1"))
        greeting = (await self.say("/start"))[0]
        self.assertIn("Tap a button", greeting)
        self.assertNotIn("proposal 2", greeting)
        daily = (await self.say("⏰ Daily updates"))[0]
        self.assertIn("daily 08:00", daily)
        self.assertIn("Writing to a job", (await self.say("❓ Help"))[0])

    async def test_button_ends_practice(self):
        await self.onboard()
        await self.say("practice interview")
        replies = await self.say("👤 My profile")
        self.assertIn("Practice ended", replies[0])
        self.assertEqual(self.db.get_user("telegram:1")["state"], "ready")

    async def test_job_numbers_are_explained(self):
        from alice.core import MENU, WRITE_TO_JOB
        from alice.opportunities import Job, format_job
        self.assertIn("Every job I send you has a number", MENU)
        self.assertIn("proposal 1", WRITE_TO_JOB)
        job = Job(id="x", title="UI Designer", company="Acme", location="Remote", url="https://a.co", source="remotive")
        self.assertTrue(format_job(1, job).startswith("**Job 1: UI Designer (Remote)**"))

    def test_telegram_formatting(self):
        from alice.channels import plain_text, telegram_html, whatsapp_text

        text = "**Jobs**\nHeadline: UI <designer> & dev\n- Send \"find\" or \"update I also know React\""
        out = telegram_html(text)
        self.assertIn("<b>Jobs</b>", out)
        self.assertIn("<b>Headline:</b> UI &lt;designer&gt; &amp; dev", out)
        self.assertIn('• Send "<b>find</b>" or "<b>update I also know React</b>"', out)
        self.assertNotIn("<code>", out)  # one font throughout
        self.assertIn('"Hello there"', telegram_html('Say "Hello there"'))  # not a command, left alone
        self.assertIn("*Jobs*", whatsapp_text(text))
        self.assertEqual(plain_text("**Jobs**"), "Jobs")


class AliceTest(AliceBase):
    async def test_onboarding_builds_profile(self):
        first = await self.say("hi")
        self.assertIn("What's your name", first[0])
        self.assertIn("No sign-up", first[0])
        second = await self.say("Tolu")
        self.assertIn("CV", second[0])
        for answer in ["I did a UI/UX bootcamp. Figma, Canva. Want remote UI gigs", "Ilorin, yes remote"]:
            replies = await self.say(answer)
        self.assertIn("Headline", replies[1])
        user = self.db.get_user("telegram:1")
        self.assertEqual(user["state"], "ready")
        self.assertEqual(user["profile"]["name"], "Tolu")
        self.assertIn("Figma", user["profile"]["skills"])

    async def test_find_uses_only_api_links(self):
        await self.onboard()
        reply = (await self.say("find"))[0]
        user = self.db.get_user("telegram:1")
        results = user["last_results"]
        self.assertEqual(len(results), 2)  # bogus pick 42 ignored
        for job in results:
            self.assertIn(job["url"], reply)
            self.assertTrue(job["url"].startswith("https://"))
        self.assertIn("Why: Uses Figma", reply)
        self.assertIn("Source:", reply)
        self.assertNotIn("Senior Backend", reply)  # irrelevant and US-only
        # Remotive is fetched once and cached (their terms: a few times a day max).
        await self.say("find")
        self.assertEqual(sum("remotive" in c for c in self.http_calls), 1)

    async def test_jooble_parsing(self):
        jobs = await self.jobs.jooble("ui designer", "Nigeria")
        self.assertEqual(jobs[0].title, "Graphic & UI Designer")
        self.assertEqual(jobs[0].url, "https://ng.jooble.org/desc/99")

    async def test_jsearch_parsing_and_cache(self):
        jobs = await self.jobs.jsearch("data analyst", "Lagos, Nigeria", "ng")
        self.assertEqual(jobs[0].title, "Data Analyst")
        self.assertEqual(jobs[0].source, "MyJobMag")  # credits the board that really lists it
        self.assertEqual(jobs[0].location, "Lagos, Nigeria")
        self.assertEqual(jobs[0].url, "https://www.myjobmag.com/job/data-analyst")
        await self.jobs.jsearch("data analyst", "Lagos, Nigeria", "ng")
        self.assertEqual(sum("jsearch" in c for c in self.http_calls), 1)  # the second call came from the cache

    async def test_jsearch_daily_limit_and_low_quota(self):
        with mock.patch.object(opportunities.settings, "jsearch_daily_limit", 1):
            await self.jobs.jsearch("data analyst", "Lagos, Nigeria", "ng")
            self.assertEqual(await self.jobs.jsearch("nurse", "Lagos, Nigeria", "ng"), [])  # over the daily limit
        self.assertEqual(sum("jsearch" in c for c in self.http_calls), 1)
        self.jobs._jsearch_day = ("", 0)
        self.jobs._jsearch_left = 5  # JSearch says the month's quota is nearly used up
        self.assertEqual(await self.jobs.jsearch("nurse", "Lagos, Nigeria", "ng"), [])
        self.assertEqual(sum("jsearch" in c for c in self.http_calls), 1)

    async def test_jsearch_key_never_logged(self):
        def boom(request):
            return httpx.Response(500, json={})
        jobs = opportunities.JobSearch(httpx.AsyncClient(transport=httpx.MockTransport(boom)))
        self.assertEqual(await jobs.jsearch("data analyst", "Lagos, Nigeria", "ng"), [])
        self.assertNotIn("test-js-key", " ".join(jobs.status.values()))

    async def test_proposal_from_last_results(self):
        await self.onboard()
        await self.say("find")
        reply = (await self.say("proposal 1"))[0]
        self.assertIn("Proposal for", reply)
        self.assertIn("Apply here: https://", reply)
        bad = (await self.say("proposal 9"))[0]
        self.assertIn("don't have a job 9", bad)

    async def test_proposal_waits_for_pasted_job(self):
        await self.onboard()
        ask = (await self.say("proposal"))[0]
        self.assertIn("Paste the job", ask)
        reply = (await self.say("We need a Canva designer for social media posts, 3 months"))[0]
        self.assertIn("Here's your proposal", reply)
        self.assertEqual(self.db.get_user("telegram:1")["state"], "ready")

    async def test_agent_actions_and_memory(self):
        await self.onboard()
        replies = await self.say("can you get me some jobs?")
        self.assertEqual(replies[0], "Let me look.")
        self.assertIn("Apply:", replies[1])
        await self.say("I moved to Lagos")
        self.assertEqual(self.db.get_user("telegram:1")["profile"]["location"], "Lagos")
        await self.say("update I also know React")
        self.assertIn("React", self.db.get_user("telegram:1")["profile"]["skills"])

    async def test_practice_session(self):
        await self.onboard()
        start = await self.say("practice interview")
        self.assertIn("Practice: interview", start[0])
        self.assertEqual(start[1], "Tell me about yourself.")
        turn = (await self.say("I'm a designer who loves fintech"))[0]
        self.assertIn("Tip: Be specific", turn)
        end = (await self.say("end"))[0]
        self.assertIn("Score", end)
        self.assertEqual(self.db.get_user("telegram:1")["state"], "ready")

    async def test_onboarding_ignores_commands_links_and_thin_answers(self):
        await self.say("/start")
        self.assertIn("finish setting you up", (await self.say("/find"))[0])
        self.assertIn("name", (await self.say("https://example.com/cv"))[0])
        self.assertIn("Clara", (await self.say("Clara Vance"))[0])
        self.assertIn("can't open links", (await self.say("https://share.gemini.google/abc"))[0])
        self.assertIn("a bit more", (await self.say("Clara Vance"))[0])
        user = self.db.get_user("telegram:1")
        self.assertEqual((user["onboarding_step"], user["profile"]["name"]), (1, "Clara Vance"))
        self.assertIn("city", (await self.say("Nursing graduate, BSN, skilled in patient care and charting, want a hospital job"))[0])

    async def test_bad_saved_name_restarts_onboarding(self):
        await self.say("/start")
        self.db.update_user("telegram:1", profile={"name": "/find"}, onboarding_step=1)
        self.assertIn("What's your name?", (await self.say("/start"))[0])

    async def test_slash_command_leaves_practice(self):
        await self.onboard()
        await self.say("practice interview")
        await self.say("I'm a designer")
        replies = await self.say("/find")
        self.assertEqual(self.db.get_user("telegram:1")["state"], "ready")
        self.assertTrue(any("Score" in r for r in replies))  # the practice ended with feedback
        self.assertTrue(any("opportunities" in r for r in replies))  # and the search ran
        self.assertFalse(any(r.startswith("Tip:") for r in replies))  # not taken as an interview answer

    async def test_find_count_and_more(self):
        await self.onboard()
        first = (await self.say("find 2"))[0]
        self.assertIn("Here are 2 ", first)
        seen = {j["id"] for j in self.db.get_user("telegram:1")["last_results"]}
        more = await self.say("find more")
        shown = {j["id"] for j in self.db.get_user("telegram:1")["last_results"]}
        self.assertFalse(seen & shown)  # new jobs only
        self.assertTrue(more)

    async def test_find_reminds_about_unapplied_jobs(self):
        await self.onboard()
        first = await self.say("find")
        self.assertEqual(len(first), 1)  # nothing earlier to remind about
        second = await self.say("find")
        self.assertIn("don't have these marked as applied", second[0])
        self.assertIn("applied old 1", second[0])
        first_old = self.db.get_user("telegram:1")["followups"]["prev_jobs"]["list"][0]
        noted = (await self.say("applied old 1"))[0]
        self.assertIn(first_old["title"], noted)
        self.assertEqual(self.db.applications("telegram:1")[0]["job_id"], first_old["id"])

    async def test_daily_schedule_and_digest(self):
        await self.onboard()
        msg = (await self.say("daily 8am"))[0]
        self.assertIn("08:00", msg)
        sent: list[tuple[str, str]] = []

        async def sender(chat_id, text):
            sent.append((chat_id, text))

        lagos = dt.timezone(dt.timedelta(hours=1))
        early = dt.datetime(2026, 12, 14, 7, 59, tzinfo=lagos)
        on_time = dt.datetime(2026, 12, 14, 8, 0, 30, tzinfo=lagos)
        self.assertEqual(await tick(self.alice, {"telegram": sender}, early), 0)
        self.assertEqual(await tick(self.alice, {"telegram": sender}, on_time), 1)
        self.assertEqual(await tick(self.alice, {"telegram": sender}, on_time), 0)  # once a day
        self.assertIn("Tip of the day", sent[0][1])
        self.assertIn("https://", sent[0][1])
        # Following days: a job already shown is never sent again, until none are left.
        shown = {u for u in REMOTIVE_URLS + OTHER_URLS if u in sent[0][1]}
        for day in (15, 16, 17):
            await tick(self.alice, {"telegram": sender}, dt.datetime(2026, 12, day, 9, 0, tzinfo=lagos))
            new = {u for u in REMOTIVE_URLS + OTHER_URLS if u in sent[-1][1]}
            self.assertFalse(new & shown, "a job was repeated")
            shown |= new
        self.assertIn("No new matches", sent[-1][1])
        off = (await self.say("daily off"))[0]
        self.assertIn("off", off)

    async def test_whatsapp_daily_respects_24h_window(self):
        await self.alice.handle("whatsapp", "234800", "hi", now=1)
        self.db.update_user("whatsapp:234800", state="ready", daily_time="08:00", timezone="Africa/Lagos")
        sent = []

        async def sender(chat_id, text):
            sent.append(text)

        now = dt.datetime(2026, 12, 14, 9, 0, tzinfo=dt.timezone.utc)
        self.assertEqual(await tick(self.alice, {"whatsapp": sender}, now), 0)
        self.assertEqual(sent, [])

    async def test_resume_pdf_onboarding(self):
        await self.say("start")
        pdf = make_pdf("Ada Obi. B.Sc. Computer Science, University of Ilorin. Skills: Python, SQL, Excel. "
                       "Data analysis project on student results.")
        replies = await self.alice.handle_document("telegram", "1", "cv.pdf", pdf, "application/pdf")
        self.assertIn("read your CV", replies[0])
        self.assertIn("where you're based", replies[2])
        user = self.db.get_user("telegram:1")
        self.assertEqual(user["state"], "ready")
        self.assertIn("SQL", user["profile"]["skills"])

    async def test_resume_docx_update(self):
        from docx import Document

        await self.onboard()
        doc = Document()
        doc.add_paragraph("Ada Obi - Data analyst. Skills: Python, SQL, Excel, Power BI. Ilorin, Nigeria.")
        doc.add_paragraph("Projects: built a dashboard of student results for the department using Power BI.")
        buf = io.BytesIO()
        doc.save(buf)
        replies = await self.alice.handle_document("telegram", "1", "cv.docx", buf.getvalue())
        self.assertIn("read your CV", replies[0])
        profile = self.db.get_user("telegram:1")["profile"]
        self.assertIn("Figma", profile["skills"])  # kept old skills
        self.assertIn("SQL", profile["skills"])    # added new ones

    async def test_reset(self):
        await self.onboard()
        await self.say("find")
        self.assertIn("reset confirm", (await self.say("reset"))[0])
        await self.say("reset confirm")
        self.assertIsNone(self.db.get_user("telegram:1"))
        self.assertEqual(self.db.message_count("telegram:1"), 0)   # nothing written back after delete
        self.assertEqual(self.db.seen_job_ids("telegram:1"), set())

    async def test_forget_me_works_like_reset(self):
        await self.onboard()
        self.assertIn("forget me confirm", (await self.say("Forget me please"))[0])
        self.assertIsNotNone(self.db.get_user("telegram:1"))   # asking alone deletes nothing
        await self.say("forget me confirm")
        self.assertIsNone(self.db.get_user("telegram:1"))

    async def test_forget_inside_a_sentence_is_not_a_delete(self):
        await self.onboard()
        await self.say("don't forget me when new design jobs come in")
        self.assertIsNotNone(self.db.get_user("telegram:1"))

    async def test_privacy_command_and_no_cv_text_kept(self):
        reply = (await self.say("hi"))[0]
        self.assertIn("privacy", reply)
        await self.say("Ada")
        pdf = make_pdf("Ada Obi. B.Sc. Computer Science, University of Ilorin. Skills: Python, SQL, Excel. "
                       "Data analysis project on student results.")
        await self.alice.handle_document("telegram", "1", "cv.pdf", pdf, "application/pdf")
        profile = self.db.get_user("telegram:1")["profile"]
        self.assertNotIn("_raw", profile)
        self.assertNotIn("student results", json.dumps(profile))
        info = (await self.say("privacy"))[0]
        self.assertIn("don't keep the file", info)
        self.assertIn("30 days", info)

    async def test_privacy_names_every_ai_provider(self):
        from alice.config import LLMProvider, settings

        main = LLMProvider("https://api.groq.com/openai/v1", "k1", "llama")
        backup = LLMProvider("https://generativelanguage.googleapis.com/v1beta/openai", "k2", "gemini")
        await self.onboard()
        with mock.patch.object(settings, "llm", main), mock.patch.object(settings, "llm_fallback", backup):
            info = (await self.say("privacy"))[0]
        self.assertIn("api.groq.com", info)
        self.assertIn("generativelanguage.googleapis.com", info)
        with mock.patch.object(settings, "llm", main), \
                mock.patch.object(settings, "llm_fallback", LLMProvider("", "", "")):
            info = (await self.say("privacy"))[0]
        self.assertIn("(api.groq.com;", info)

    async def test_no_remote_means_no_remote_jobs(self):
        await self.onboard()
        user = self.db.get_user("telegram:1")
        self.db.update_user("telegram:1", profile={**user["profile"], "remote_ok": False})
        reply = (await self.say("find"))[0]
        self.assertIn("ng.jooble.org/desc/99", reply)  # the Lagos listing isn't remote
        for url in REMOTIVE_URLS + [ARBEITNOW["data"][0]["url"]]:
            self.assertNotIn(url, reply)
        # Asking for remote in one search still works.
        reply = (await self.say("find remote ui designer"))[0]
        self.assertNotIn("ng.jooble.org", reply)
        self.assertIn("remotive.com", reply)

    async def test_no_remote_and_no_local_source_explains(self):
        from alice.config import settings

        await self.onboard()
        user = self.db.get_user("telegram:1")
        self.db.update_user("telegram:1", profile={**user["profile"], "remote_ok": False})
        with mock.patch.object(settings, "job_sources", ["remotive", "arbeitnow"]):
            reply = (await self.say("find"))[0]
        self.assertIn("on-site or hybrid jobs", reply)
        self.assertIn("find remote", reply)

    async def test_find_says_listings_not_verified(self):
        await self.onboard()
        self.assertIn("haven't verified", (await self.say("find"))[0])

    async def test_digest_only_marked_after_delivery(self):
        await self.onboard()
        lagos = dt.timezone(dt.timedelta(hours=1))
        with mock.patch.object(self.alice, "_now", return_value=dt.datetime(2026, 12, 14, 7, 0, tzinfo=lagos)):
            await self.say("daily 08:00")  # set before 08:00, so today's update is still due
        now = dt.datetime(2026, 12, 14, 8, 5, tzinfo=lagos)
        attempts = []

        async def flaky(chat_id, text):
            attempts.append(text)
            raise DeliveryError("network down")

        self.assertEqual(await tick(self.alice, {"telegram": flaky}, now, backoff=0), 0)
        self.assertEqual(len(attempts), 3)  # retried within the round
        user = self.db.get_user("telegram:1")
        self.assertIsNone(user["last_daily_date"])          # not marked as sent
        self.assertEqual(self.db.seen_job_ids("telegram:1"), set())  # jobs not marked as shown
        delivered = []

        async def ok(chat_id, text):
            delivered.append(text)

        self.assertEqual(await tick(self.alice, {"telegram": ok}, now, backoff=0), 1)
        self.assertEqual(self.db.get_user("telegram:1")["last_daily_date"], "2026-12-14")
        self.assertTrue(self.db.seen_job_ids("telegram:1"))

    async def test_digest_gives_up_on_permanent_failure(self):
        await self.onboard()
        await self.say("daily 08:00")
        now = dt.datetime(2026, 12, 14, 8, 5, tzinfo=dt.timezone(dt.timedelta(hours=1)))
        calls = []

        async def blocked(chat_id, text):
            calls.append(1)
            raise DeliveryError("user blocked the bot", permanent=True)

        await tick(self.alice, {"telegram": blocked}, now, backoff=0)
        self.assertEqual(len(calls), 1)  # no pointless retries
        self.assertEqual(self.db.get_user("telegram:1")["last_daily_date"], "2026-12-14")
        await tick(self.alice, {"telegram": blocked}, now, backoff=0)
        self.assertEqual(len(calls), 1)  # nothing more today

    async def test_internship_preference_is_enforced(self):
        await self.onboard()  # fake profile asks for internships
        candidates = await self.jobs.candidates(self.db.get_user("telegram:1")["profile"], "internship")
        self.assertEqual(candidates[0].title, "UX Design Intern")
        self.assertTrue(all("intern" in j.title.lower() or not job_kinds(j) for j in candidates[:1]))

    async def test_old_messages_are_pruned(self):
        await self.onboard()
        self.assertGreater(self.db.message_count("telegram:1"), 0)
        removed = self.db.prune_messages(30, now=dt.datetime.now().timestamp() + 31 * 86400)
        self.assertGreater(removed, 0)
        self.assertEqual(self.db.message_count("telegram:1"), 0)



LAGOS = dt.timezone(dt.timedelta(hours=1))


def at(day, hour, minute=0):
    return dt.datetime(2026, 12, day, hour, minute, tzinfo=LAGOS)


class FollowupTest(AliceBase):
    """Alice asks whether the user applied to the jobs it sent, and how its last piece of help went."""

    async def say_at(self, text, when, chat="1", channel="telegram"):
        self.alice._now = lambda: when
        return await self.alice.handle(channel, chat, text, now=when.timestamp())

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.sent: list[str] = []

        async def sender(chat_id, text):
            self.sent.append(text)
        self.senders = {"telegram": sender, "whatsapp": sender}

    async def onboard_at(self, when):
        for text in ["/start", "Tolu", "I did a UI/UX bootcamp in Ilorin. I know Figma and want UI designer "
                     "internships or remote gigs", "Ilorin, Nigeria, yes remote"]:
            await self.say_at(text, when)

    async def test_asks_next_morning_about_yesterdays_jobs(self):
        await self.onboard_at(at(14, 10))
        found = (await self.say_at("find", at(14, 10, 5)))[0]
        self.assertEqual(await checkin_tick(self.alice, self.senders, at(14, 18)), 0)   # not the same day
        self.assertEqual(await checkin_tick(self.alice, self.senders, at(15, 8)), 0)    # not before 09:00
        self.assertEqual(await checkin_tick(self.alice, self.senders, at(15, 9, 30)), 1)
        self.assertEqual(await checkin_tick(self.alice, self.senders, at(15, 15)), 0)   # one check-in a day
        msg = self.sent[0]
        self.assertIn("Did you apply to any of the jobs I sent you yesterday?", msg)
        self.assertIn("1. ", msg)
        self.assertNotIn("https://", msg)
        first_title = self.db.get_user("telegram:1")["last_results"][0]["title"]
        self.assertIn(first_title, found)
        reply = (await self.say_at("1 2", at(15, 10)))[0]   # bare numbers right after the question
        self.assertIn("I've noted that you applied to", reply)
        apps = self.db.applications("telegram:1")
        self.assertEqual(len(apps), 2)
        self.assertIn(first_title, (await self.say_at("applied", at(15, 10, 5)))[0])
        self.assertNotIn("asked", self.db.get_user("telegram:1")["followups"])

    async def test_none_and_unrelated_replies(self):
        await self.onboard_at(at(14, 10))
        await self.say_at("find", at(14, 10, 5))
        await checkin_tick(self.alice, self.senders, at(15, 9, 30))
        other = await self.say_at("I moved to Lagos", at(15, 10))   # not an answer: handled normally
        self.assertEqual(other, ["Noted!"])
        self.assertIn("asked", self.db.get_user("telegram:1")["followups"])
        self.assertIn("No problem", (await self.say_at("none", at(15, 10, 5)))[0])
        self.assertEqual(self.db.applications("telegram:1"), [])
        self.assertIn("applied 1", (await self.say_at("applied", at(15, 10, 6)))[0])  # nothing yet: how to

    async def test_proposal_followed_up_hours_later_in_one_message(self):
        await self.onboard_at(at(14, 10))
        await self.say_at("find", at(14, 10, 5))
        await self.say_at("proposal 1", at(14, 19, 30))    # 4 hours later is past 21:00, so next morning
        job = self.db.get_user("telegram:1")["last_results"][0]
        self.assertEqual(await checkin_tick(self.alice, self.senders, at(14, 23, 45)), 0)
        self.assertEqual(await checkin_tick(self.alice, self.senders, at(15, 9, 5)), 1)
        self.assertEqual(len(self.sent), 1)                 # both questions in one message
        msg = self.sent[0]
        self.assertIn(f"How did it go with your proposal for {job['title']} at {job['company']}?", msg)
        self.assertIn("Did you apply to any of the jobs", msg)
        self.assertNotIn(f"1. {job['title']} at", msg)      # the proposal question already covers it
        self.assertIn("Well done", (await self.say_at("sent", at(15, 10)))[0])
        self.assertEqual([a["title"] for a in self.db.applications("telegram:1")], [job["title"]])
        self.assertIn("No problem", (await self.say_at("none", at(15, 10, 5)))[0])
        self.assertNotIn("asked", self.db.get_user("telegram:1")["followups"])

    async def test_proposal_in_the_day_is_followed_up_4_hours_later(self):
        await self.onboard_at(at(14, 9))
        await self.say_at("proposal We need a Canva designer for social media posts for 3 months", at(14, 10))
        self.assertEqual(await checkin_tick(self.alice, self.senders, at(14, 13, 55)), 0)
        self.assertEqual(await checkin_tick(self.alice, self.senders, at(14, 14, 1)), 1)
        self.assertIn("proposal for the job you sent me", self.sent[0])
        self.assertIn("No rush", (await self.say_at("not yet", at(14, 15)))[0])
        self.assertEqual(self.db.applications("telegram:1"), [])

    async def test_never_interrupts_an_active_chat(self):
        await self.onboard_at(at(14, 9))
        await self.say_at("proposal We need a Canva designer for social media posts for 3 months", at(14, 10))
        await self.say_at("I moved to Lagos", at(14, 13, 50))
        self.assertEqual(await checkin_tick(self.alice, self.senders, at(14, 14, 5)), 0)   # wrote 15 min ago
        self.assertEqual(await checkin_tick(self.alice, self.senders, at(14, 14, 25)), 1)

    async def test_asks_inside_the_chat_when_they_write(self):
        await self.onboard_at(at(14, 10))
        await self.say_at("find", at(14, 10, 5))
        old_titles = [j["title"] for j in self.db.get_user("telegram:1")["last_results"]]
        replies = await self.say_at("find", at(15, 7))      # before 09:00, but they're here
        self.assertIn("I sent you yesterday", replies[-1])
        self.assertIn(old_titles[0], replies[-1])           # about yesterday's list, not today's
        self.assertEqual(await checkin_tick(self.alice, self.senders, at(15, 12)), 0)   # already asked today

    async def test_daily_update_carries_the_question(self):
        await self.onboard_at(at(13, 10))
        await self.say_at("daily 08:00", at(13, 10, 1))
        await tick(self.alice, self.senders, at(14, 8))
        self.assertNotIn("quick check-in", self.sent[0])    # nothing to ask yet
        self.assertEqual(await checkin_tick(self.alice, self.senders, at(14, 12)), 0)   # the update covers jobs
        await tick(self.alice, self.senders, at(15, 8))
        self.assertIn("First, a quick check-in", self.sent[1])
        self.assertIn("I sent you yesterday", self.sent[1])
        self.assertEqual(await checkin_tick(self.alice, self.senders, at(15, 12)), 0)
        self.assertEqual(len(self.sent), 2)
        self.assertIn("I've noted", (await self.say_at("applied 1", at(15, 9)))[0])

    async def test_practice_is_followed_up(self):
        await self.onboard_at(at(14, 9))
        await self.say_at("practice interview", at(14, 10))
        await self.say_at("I'm a designer who loves fintech", at(14, 10, 1))
        await self.say_at("end", at(14, 10, 2))
        self.assertEqual(await checkin_tick(self.alice, self.senders, at(14, 14, 5)), 1)
        self.assertIn("How are you feeling after your interview practice?", self.sent[0])
        self.assertNotIn("asked", self.db.get_user("telegram:1")["followups"])   # nothing to answer

    async def test_whatsapp_waits_for_the_user_to_write(self):
        for text in ["hi", "Tolu", "I know Figma and want UI design gigs", "Ilorin, yes remote"]:
            await self.say_at(text, at(14, 9), chat="2348", channel="whatsapp")
        await self.say_at("proposal We need a Canva designer for social media posts for 3 months", at(14, 10),
                          chat="2348", channel="whatsapp")
        self.assertEqual(await checkin_tick(self.alice, self.senders, at(15, 11)), 0)   # outside the 24h window
        replies = await self.say_at("hello", at(15, 12), chat="2348", channel="whatsapp")
        self.assertIn("How did it go with your proposal", replies[-1])

    async def test_followups_expire(self):
        await self.onboard_at(at(14, 10))
        await self.say_at("find", at(14, 10, 5))
        self.assertEqual(await checkin_tick(self.alice, self.senders, at(18, 10)), 0)

    async def test_reset_deletes_applications(self):
        await self.onboard_at(at(14, 10))
        await self.say_at("find", at(14, 10, 5))
        await self.say_at("applied 1", at(14, 11))
        self.assertEqual(len(self.db.applications("telegram:1")), 1)
        await self.say_at("reset confirm", at(14, 12))
        self.assertEqual(self.db.applications("telegram:1"), [])

    def test_old_database_gets_new_columns(self):
        path = os.path.join(self.tmp.name, "old.db")
        import sqlite3
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE users (user_key TEXT PRIMARY KEY, channel TEXT NOT NULL, chat_id TEXT NOT NULL, "
                     "state TEXT NOT NULL DEFAULT 'new', onboarding_step INTEGER NOT NULL DEFAULT 0, "
                     "profile TEXT NOT NULL DEFAULT '{}', generated_profile TEXT NOT NULL DEFAULT '', "
                     "daily_time TEXT, timezone TEXT, last_daily_date TEXT, last_inbound_at REAL, "
                     "last_results TEXT NOT NULL DEFAULT '[]', practice TEXT NOT NULL DEFAULT '{}', "
                     "created_at REAL NOT NULL)")
        conn.execute("INSERT INTO users (user_key, channel, chat_id, created_at) VALUES ('telegram:9', 'telegram', '9', 1)")
        conn.commit()
        conn.close()
        db = DB(path)
        user = db.get_user("telegram:9")
        self.assertEqual(user["followups"], {})
        self.assertIsNone(user["last_checkin_date"])
        db.close()


class ExtraSourcesTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls: list[str] = []
        self.jobs = JobSearch(httpx.AsyncClient(transport=extra_sources_transport(self.calls)))
        boards = [("greenhouse", "acmeco", "AcmeCo"), ("lever", "leverco", "LeverCo"),
                  ("ashby", "ashco", "AshCo"), ("greenhouse", "missing", "Missing Inc")]
        patcher = mock.patch.object(opportunities.settings, "startup_boards", boards)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def asyncTearDown(self):
        await self.jobs.aclose()

    async def test_himalayas_parsing_and_apply_link(self):
        jobs = await self.jobs.himalayas("product designer", "Nigeria")
        first = jobs[0]
        self.assertEqual(first.url, HIMALAYAS["jobs"][0]["applicationLink"])  # their terms: apply via this link
        self.assertEqual(first.location, "Nigeria, Ghana")
        self.assertEqual(first.salary, "USD 12,000 - 18,000 a year")
        self.assertEqual(first.posted, "2026-12-11")
        self.assertEqual(jobs[1].location, "Worldwide")
        self.assertIn("country=Nigeria", self.calls[0])
        # Cached: the data only refreshes daily.
        await self.jobs.himalayas("product designer", "Nigeria")
        self.assertEqual(sum("himalayas" in c for c in self.calls), 1)

    async def test_himalayas_retries_without_unknown_country(self):
        jobs = await self.jobs.himalayas("designer", "Atlantis")
        self.assertEqual(len(jobs), 2)
        self.assertNotIn("country", self.calls[-1])

    async def test_remoteok_skips_legal_notice_and_links_back(self):
        jobs = await self.jobs.remoteok()
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0].url, "https://remoteok.com/remote-jobs/777-ui-designer-pixel-farm")
        self.assertEqual(jobs[0].salary, "USD 30,000 - 45,000 a year")
        self.assertEqual(jobs[0].posted, "2026-12-11")

    async def test_weworkremotely_rss(self):
        jobs = await self.jobs.weworkremotely()
        self.assertEqual(len(jobs), 1)
        job = jobs[0]
        self.assertEqual((job.company, job.title), ("Canvas Studio", "Visual Designer (Figma)"))
        self.assertEqual(job.url, "https://weworkremotely.com/remote-jobs/canvas-studio-visual-designer")
        self.assertEqual(job.posted, "2026-12-11")
        self.assertEqual(job.location, "Anywhere in the World")
        self.assertEqual(job.description, "Brand and UI work in Figma.")

    async def test_all_sources_together(self):
        profile = {"skills": ["Figma", "UI design"], "desired_roles": ["UI designer"], "location": "Ilorin, Nigeria"}
        with mock.patch("alice.opportunities.is_fresh", lambda j: not j.title.startswith("Old")):
            jobs = await self.jobs.candidates(profile)
        sources = {j.source for j in jobs}
        self.assertTrue({"Himalayas", "Remote OK", "We Work Remotely", "Remotive", "Jobicy",
                         "AcmeCo careers page", "LeverCo careers page", "AshCo careers page",
                         "Hacker News: Who is hiring"} <= sources)
        brightlabs = [j for j in jobs if j.company == "Brightlabs"]
        self.assertEqual(len(brightlabs), 1)  # the same role on two boards is shown once
        allowed = set(REMOTIVE_URLS + OTHER_URLS) | {j["applicationLink"] for j in HIMALAYAS["jobs"]} \
            | {j["url"] for j in REMOTEOK if "url" in j} | {"https://weworkremotely.com/remote-jobs/canvas-studio-visual-designer"} \
            | {j["url"] for j in JOBICY["jobs"]} | {j["absolute_url"] for j in GREENHOUSE["jobs"]} \
            | {j["hostedUrl"] for j in LEVER} | {j["jobUrl"] for j in ASHBY["jobs"]} \
            | {f"https://news.ycombinator.com/item?id={c['objectID']}" for c in HN_COMMENTS["hits"]}
        for j in jobs:
            self.assertIn(j.url, allowed)  # every link comes from a source's own data

    async def test_old_listings_are_dropped(self):
        profile = {"skills": ["Figma"], "desired_roles": ["designer"], "location": "Nigeria"}
        jobs = await self.jobs.candidates(profile)
        self.assertNotIn("Old Designer Role", [j.title for j in jobs])

    async def test_jobicy_parsing(self):
        jobs = await self.jobs.jobicy()
        first = jobs[0]
        self.assertEqual(first.url, JOBICY["jobs"][0]["url"])  # Jobicy's own listing, as its terms ask
        self.assertEqual(first.title, "Junior UI Designer & Illustrator")
        self.assertEqual(first.source, "Jobicy")
        self.assertEqual(first.location, "EMEA")
        self.assertEqual(first.posted, "2026-12-12")
        self.assertEqual(first.job_type, "full-time")
        self.assertIn("Figma", first.description)
        self.assertNotIn("<", first.description)
        self.assertTrue(first.salary)
        self.assertEqual(jobs[1].job_type, "contract")
        await self.jobs.jobicy()  # cached: Jobicy asks for at most one fetch an hour
        self.assertEqual(sum("jobicy.com" in c for c in self.calls), 1)

    async def test_myjobmag_feed(self):
        jobs = await self.jobs.myjobmag()
        first = jobs[0]
        self.assertEqual((first.title, first.company, first.source), ("Data Analyst", "Acme Nigeria Ltd", "MyJobMag"))
        self.assertEqual(first.url, "https://www.myjobmag.com/jobs/data-analyst-at-acme-nigeria-ltd")  # links back
        self.assertEqual((first.location, first.posted, first.tags), ("Nigeria", "2026-12-11", ["ICT / Telecommunication"]))
        self.assertEqual((jobs[1].title, jobs[1].company), ("Receptionist", ""))
        await self.jobs.myjobmag()  # cached
        self.assertEqual(sum("myjobmag.com" in c for c in self.calls), 1)

    async def test_myjobmag_only_for_nigeria(self):
        profile = {"skills": ["SQL"], "desired_roles": ["data analyst"]}
        await self.jobs.candidates({**profile, "location": "Accra, Ghana"})
        self.assertFalse(any("myjobmag.com" in c for c in self.calls))
        await self.jobs.candidates({**profile, "location": "Lagos, Nigeria"})
        self.assertTrue(any("myjobmag.com" in c for c in self.calls))

    async def test_startup_boards(self):
        jobs = await self.jobs.startup_boards()
        by_url = {j.url: j for j in jobs}
        gh = by_url["https://job-boards.greenhouse.io/acmeco/jobs/7001"]
        self.assertEqual((gh.company, gh.source, gh.posted), ("AcmeCo", "AcmeCo careers page", "2026-12-09"))
        self.assertTrue(gh.remote)
        self.assertEqual(gh.description, "You will own Figma prototypes.")  # escaped HTML is decoded and stripped
        lv = by_url["https://jobs.lever.co/leverco/abc-123"]
        self.assertEqual((lv.company, lv.job_type, lv.location, lv.posted), ("LeverCo", "Contract", "Lagos, Nigeria", "2026-12-12"))
        self.assertFalse(lv.remote)
        self.assertIn("https://jobs.ashbyhq.com/ashco/a1", by_url)
        self.assertNotIn("https://jobs.ashbyhq.com/ashco/a2", by_url)  # unlisted jobs are skipped
        ash = by_url["https://jobs.ashbyhq.com/ashco/a1"]
        self.assertEqual((ash.job_type, ash.salary), ("Internship", "$2K per month"))
        self.assertFalse(by_url["https://jobs.ashbyhq.com/ashco/a3"].remote)  # hybrid isn't remote
        self.assertTrue(self.jobs.status["greenhouse:missing"].startswith("failed"))  # a wrong board only logs

    async def test_startup_board_names_are_checked(self):
        self.assertEqual(await self.jobs.startup_board("greenhouse", "../admin", "X"), [])
        self.assertEqual(await self.jobs.startup_board("workday", "acmeco", "X"), [])
        self.assertFalse(any("admin" in c for c in self.calls))

    async def test_hn_who_is_hiring(self):
        jobs = await self.jobs.hn_hiring()
        self.assertEqual([j.url for j in jobs], ["https://news.ycombinator.com/item?id=5001",
                                                 "https://news.ycombinator.com/item?id=5004"])
        fern, orbit = jobs
        self.assertEqual((fern.company, fern.title, fern.job_type), ("Fernly", "Junior Product Designer", "Full-time"))
        self.assertTrue(fern.remote)
        self.assertEqual(fern.source, "Hacker News: Who is hiring")
        self.assertEqual((orbit.company, orbit.title, orbit.location), ("Orbit Labs", "Senior Designer", "Berlin, ONSITE"))
        self.assertFalse(orbit.remote)
        self.assertTrue(any("story_4321" in c for c in self.calls))  # the hiring thread, not "who wants to be hired"

    async def test_source_check_reports_each_source(self):
        status = await self.jobs.check_sources()
        for key in ("jobicy", "hn", "greenhouse:acmeco", "lever:leverco", "ashby:ashco", "remoteok", "wwr",
                    "jooble:developer|Nigeria"):
            self.assertTrue(status[key].endswith("jobs"), key)
        self.assertTrue(status["greenhouse:missing"].startswith("failed"))

    def test_startup_boards_setting(self):
        from alice.config import parse_startup_boards
        self.assertEqual(parse_startup_boards("greenhouse:gitlab=GitLab, ashby:linear ,bad, workday:x=Y, lever:"),
                         [("greenhouse", "gitlab", "GitLab"), ("ashby", "linear", "Linear")])

    def test_every_source_is_credited_with_a_link(self):
        for source, link in SOURCE_LINKS.items():
            text = format_job(1, Job(id="x", title="T", company="C", location="L", url="https://x.example", source=source))
            self.assertIn(f"Source: {source} ({link})", text)


class RemoteAndDedupTest(unittest.TestCase):
    def test_remote_wanted(self):
        self.assertIs(remote_wanted({}, "remote data analyst"), True)
        self.assertIs(remote_wanted({"remote_ok": True}, "on-site sales job"), False)
        self.assertIs(remote_wanted({"remote_ok": False}, ""), False)
        self.assertIs(remote_wanted({"remote_ok": False}, "remote gigs"), True)  # one search can override
        self.assertIsNone(remote_wanted({"remote_ok": True}, "designer"))
        self.assertIsNone(remote_wanted({}, ""))

    def test_remote_answer_reads_whole_words(self):
        self.assertTrue(says_yes_to_remote("Kano, Nigeria"))  # 'Kano' contains 'no' but isn't a no
        self.assertTrue(says_yes_to_remote("Ilorin, yes remote"))
        self.assertFalse(says_yes_to_remote("Lagos, no remote"))
        self.assertFalse(says_yes_to_remote("Abuja, not open to remote work"))
        self.assertFalse(says_yes_to_remote("Ibadan, I'd rather not work remotely"))

    def test_processed_message_ids_persist_and_expire(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "d.db")
            db = DB(path)
            self.assertTrue(db.claim_message("wamid.A", now=1000))
            self.assertFalse(db.claim_message("wamid.A", now=1001))
            db.close()
            db = DB(path)  # a restart
            self.assertFalse(db.claim_message("wamid.A", now=1002))
            self.assertEqual(db.prune_processed(7, now=1000 + 8 * 86400), 1)
            self.assertTrue(db.claim_message("wamid.A", now=1000 + 8 * 86400))
            db.close()


class ChannelsTest(unittest.IsolatedAsyncioTestCase):
    async def test_whatsapp_webhook(self):
        from fastapi.testclient import TestClient

        from alice.channels import whatsapp as wa_mod
        from alice.config import settings

        settings.whatsapp_verify_token = "verify-me"
        settings.whatsapp_app_secret = "app-secret"
        settings.whatsapp_allow_unsigned = False
        tmp = tempfile.TemporaryDirectory()
        db = DB(os.path.join(tmp.name, "w.db"))
        outbox: list[dict] = []

        def graph(request: httpx.Request) -> httpx.Response:
            outbox.append(json.loads(request.content))
            return httpx.Response(200, json={"messages": [{"id": "x"}]})

        wa = wa_mod.WhatsApp(httpx.AsyncClient(transport=httpx.MockTransport(graph)))
        jobs = JobSearch(httpx.AsyncClient(transport=mock_transport([])))
        app = wa_mod.build_app(Alice(db, FakeLLM(), jobs), wa)
        with TestClient(app) as client:
            ok = client.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "verify-me",
                                                "hub.challenge": "123"})
            self.assertEqual(ok.text, "123")
            bad = client.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "nope"})
            self.assertEqual(bad.status_code, 403)
            msg = {"entry": [{"changes": [{"value": {"messages": [
                {"from": "2348000000000", "id": "wamid.1", "type": "text", "text": {"body": "hi"}}]}}]}]}
            import hashlib
            import hmac
            body = json.dumps(msg).encode()
            sig = "sha256=" + hmac.new(b"app-secret", body, hashlib.sha256).hexdigest()
            headers = {"Content-Type": "application/json", "X-Hub-Signature-256": sig}
            self.assertEqual(client.post("/webhook", content=body).status_code, 401)  # unsigned
            self.assertEqual(client.post("/webhook", content=body, headers={**headers, "X-Hub-Signature-256": "sha256=bad"}).status_code, 401)
            self.assertEqual(client.post("/webhook", content=body, headers=headers).status_code, 200)
            client.post("/webhook", content=body, headers=headers)  # duplicate delivery is ignored
            settings.whatsapp_app_secret = ""
            self.assertEqual(client.post("/webhook", content=body).status_code, 401)  # no secret set: refuse
            settings.whatsapp_app_secret = "app-secret"
            import time as _t
            for _ in range(50):
                if outbox:
                    break
                _t.sleep(0.05)
        self.assertEqual(len(outbox), 1)
        self.assertEqual(outbox[0]["to"], "2348000000000")
        self.assertIn("What's your name", outbox[0]["text"]["body"])
        # After a restart (a new app on the same database) Meta's repeat delivery is still ignored.
        app2 = wa_mod.build_app(Alice(db, FakeLLM(), jobs), wa)
        with TestClient(app2) as client:
            self.assertEqual(client.post("/webhook", content=body, headers=headers).status_code, 200)
            _t.sleep(0.3)
        self.assertEqual(len(outbox), 1)
        db.close()
        tmp.cleanup()

    def test_telegram_only_answers_private_chats(self):
        from alice.channels.telegram_bot import build_application

        app = build_application(Alice.__new__(Alice), "123456:TEST-token-for-build-only")
        handlers = app.handlers[0]
        texts = [repr(h.filters) for h in handlers]
        self.assertEqual(len(handlers), 4)
        for f in texts[:3]:
            self.assertIn("ChatType.PRIVATE", f)
        self.assertIn("GROUPS", texts[3])

    async def test_whatsapp_send_failure_raises(self):
        from alice.channels import whatsapp as wa_mod

        def graph(request: httpx.Request) -> httpx.Response:
            return httpx.Response(400, json={"error": {"code": 131047}})

        wa = wa_mod.WhatsApp(httpx.AsyncClient(transport=httpx.MockTransport(graph)))
        with self.assertRaises(DeliveryError) as ctx:
            await wa.send("2348000000000", "hello")
        self.assertTrue(ctx.exception.permanent)


class LLMClientTest(unittest.IsolatedAsyncioTestCase):
    async def test_falls_back_after_rate_limit(self):
        from alice.config import LLMProvider
        from alice import llm as llm_mod

        hits = []

        def handler(request: httpx.Request) -> httpx.Response:
            hits.append(request.url.host)
            if request.url.host == "main.example":
                return httpx.Response(429, json={"error": "rate limit"})
            return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok": true}'}}]})

        orig_sleep = llm_mod.asyncio.sleep

        async def no_sleep(_):
            return None

        llm_mod.asyncio.sleep = no_sleep
        try:
            client = LLM([LLMProvider("https://main.example/v1", "k", "m"),
                          LLMProvider("https://backup.example/v1", "k", "m")])
            client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            self.assertEqual(await client.chat_json([{"role": "user", "content": "hi"}]), {"ok": True})
        finally:
            llm_mod.asyncio.sleep = orig_sleep
        self.assertEqual(hits.count("main.example"), 1)  # a backup is set, so no waiting on the main one
        self.assertEqual(hits[-1], "backup.example")


class HelpersTest(unittest.TestCase):
    def test_job_type_filter(self):
        intern = Job("a", "Marketing Intern", "X", "Lagos", "https://a", "T")
        full = Job("b", "Marketing Manager", "X", "Lagos", "https://b", "T", job_type="full_time")
        unclear = Job("c", "Marketing Assistant", "X", "Lagos", "https://c", "T")
        wanted = wanted_types({"opportunity_types": ["internship", "remote"]})
        self.assertEqual(wanted, {"internship"})
        self.assertEqual(filter_by_type([full, unclear, intern, intern], wanted), [intern, intern, unclear])
        # Too few matches: nothing is hidden, but matching kinds come first.
        self.assertEqual(filter_by_type([full, intern], wanted), [intern, full])
        self.assertEqual(wanted_types({"opportunity_types": ["internship"]}, "freelance gigs"), {"freelance"})

    def test_is_fresh(self):
        today = dt.date(2026, 12, 13)
        self.assertTrue(is_fresh(Job("a", "t", "c", "l", "https://a", "s", posted="2026-12-01"), today))
        self.assertFalse(is_fresh(Job("a", "t", "c", "l", "https://a", "s", posted="2026-09-01"), today))
        self.assertTrue(is_fresh(Job("a", "t", "c", "l", "https://a", "s", posted=""), today))

    def test_parse_time(self):
        self.assertEqual(parse_time("8am"), "08:00")
        self.assertEqual(parse_time("7:30pm"), "19:30")
        self.assertEqual(parse_time("21:05"), "21:05")
        self.assertIsNone(parse_time("25:00"))
        self.assertIsNone(parse_time("soon"))

    def test_parse_json(self):
        self.assertEqual(parse_json('```json\n{"a": 1}\n```'), {"a": 1})
        self.assertEqual(parse_json('Sure! {"a": 2} hope that helps'), {"a": 2})
        self.assertEqual(parse_json("nope"), {})

    def test_merge_profile(self):
        p = merge_profile({"skills": ["Figma"]}, {"skills_add": ["figma", "React"], "location": "Lagos", "bogus": 1})
        self.assertEqual(p, {"skills": ["Figma", "React"], "location": "Lagos"})

    def test_resume_errors(self):
        with self.assertRaises(ResumeError):
            extract_text("cv.doc", b"x" * 200)
        with self.assertRaises(ResumeError):
            extract_text("photo.jpg", b"x" * 200)
        with self.assertRaises(ResumeError):
            extract_text("cv.txt", b"too short")

    def test_split_message(self):
        chunks = split_message("a" * 3000 + "\n\n" + "b" * 3000, 4000)
        self.assertEqual(len(chunks), 2)
        self.assertTrue(all(len(c) <= 4000 for c in chunks))

    def test_resume_prompt_rewrites_intro(self):
        self.assertIn("CV/resume", prompts.EXTRACT_RESUME)


ACME_HOME = b"""<html><head><title>Acme | Payments for small shops</title>
<meta name="description" content="Acme lets small shops take card and QR payments in minutes.">
<script>var tracking = "ignore me";</script></head>
<body><nav><a href="/pricing">Pricing</a></nav>
<h1>Get paid by QR, card or transfer</h1>
<p>Over 2,000 shops in three cities use Acme to take payments without a terminal.</p>
<a href="/about">About us</a> <a href="/careers">Careers</a> <a href="https://elsewhere.io/about">Partner</a>
<a href="/blog/post-1">Blog</a></body></html>"""
DEEP_HOME = b"""<html><head><title>Deep | Farm data</title></head><body>
<h1>Weather and price alerts for farmers</h1><p>Deep sends farmers daily weather and market price alerts by SMS.</p>
<a href="/about-us">Our story</a> <a href="/product">How it works</a> <a href="/customers">Customers</a>
<a href="/team">Team</a> <a href="/careers">Join us</a> <a href="/blog">Blog</a> <a href="/pricing">Pricing</a>
<a href="/legal/terms">Terms</a></body></html>"""
DEEP_PAGES = {
    "/about-us": b"<html><head><title>Our story</title></head><body><p>We began in a cassava market and now serve 40,000 farmers.</p></body></html>",
    "/product": b"<html><head><title>Product</title></head><body><p>Farmers get an SMS each morning with rain chances and the day's crop prices.</p></body></html>",
    "/customers": b"<html><head><title>Customers</title></head><body><p>Cooperatives use Deep to plan harvests and sell at better prices.</p></body></html>",
    "/team": b"<html><head><title>Team</title></head><body><p>Our small team of engineers and agronomists works remotely.</p></body></html>",
    "/careers": b"<html><head><title>Careers</title></head><body><p>We are hiring a product designer to redesign our farmer dashboard. Write to jobs@deep.io.</p></body></html>",
    "/blog": b"<html><head><title>Blog</title></head><body><p>We just launched voice alerts in three local languages for farmers who can't read SMS.</p></body></html>",
}
ACME_LISTING = b"""<html><head><title>Product Designer at Acme</title></head><body><p>Acme is hiring a product designer.</p>
<a href="https://www.linkedin.com/company/acme">LinkedIn</a> <a href="https://www.acme.io/">Company website</a></body></html>"""
ACME_ABOUT = b"<html><head><title>About Acme</title></head><body><p>We started Acme in 2024 to help market traders get paid.</p></body></html>"
ACME_CAREERS = b"<html><head><title>Careers</title></head><body><p>We are hiring designers who love simple, fast mobile flows.</p></body></html>"
LISTING = b"<html><head><title>Junior UI Designer at Brightlabs</title></head><body><p>Brightlabs builds learning apps for teens across Africa.</p></body></html>"

PUBLIC_IP = "93.184.216.34"
HOSTS = {"acme.io": PUBLIC_IP, "www.acme.io": PUBLIC_IP, "remotive.com": PUBLIC_IP,
         "brightlabs.example": PUBLIC_IP, "intranet.io": "10.0.0.7", "jump.io": PUBLIC_IP,
         "elsewhere.io": PUBLIC_IP, "deep.io": PUBLIC_IP, "www.linkedin.com": PUBLIC_IP}


def fake_resolve(host):
    if host in HOSTS:
        return [HOSTS[host]]
    if host[0].isdigit():
        return [host]
    raise OSError("no such host")


def site_transport(calls):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        host, path = request.url.host, request.url.path
        html = {"content-type": "text/html; charset=utf-8"}
        if host in ("acme.io", "www.acme.io"):
            pages = {"/": ACME_HOME, "/about": ACME_ABOUT, "/careers": ACME_CAREERS}
            if path in pages:
                return httpx.Response(200, content=pages[path], headers=html)
            return httpx.Response(404)
        if host == "deep.io":
            page = DEEP_HOME if path == "/" else DEEP_PAGES.get(path)
            return httpx.Response(200, content=page, headers=html) if page else httpx.Response(404)
        if host == "remotive.com" and path.startswith("/acme"):
            return httpx.Response(200, content=ACME_LISTING, headers=html)
        if host == "remotive.com":
            return httpx.Response(200, content=LISTING, headers=html)
        if host == "jump.io":
            return httpx.Response(302, headers={"location": "http://127.0.0.1/admin"})
        return httpx.Response(500)
    return httpx.MockTransport(handler)


class EmailTest(AliceBase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.site_calls: list[str] = []
        self.researcher = Researcher(httpx.AsyncClient(transport=site_transport(self.site_calls)), resolve=fake_resolve)
        self.alice = Alice(self.db, self.llm, self.jobs, self.researcher)

    async def asyncTearDown(self):
        await self.researcher.aclose()
        await super().asyncTearDown()

    def user(self):
        return self.db.get_user("telegram:1")

    async def test_email_reads_the_site_then_asks_for_portfolio_then_writes(self):
        await self.onboard()
        ask = (await self.say("email acme.io"))[0]
        self.assertIn("Which link should I include", ask)
        self.assertEqual(self.site_calls, [])                    # nothing is fetched until it's time to write
        replies = await self.say("my portfolio is github.com/tolu")
        self.assertEqual(self.user()["profile"]["portfolio"], "https://github.com/tolu")
        self.assertIn("Your cold email to acme.io", replies[0])
        self.assertIn("https://github.com/tolu", replies[0])
        self.assertIn("I read: acme.io, acme.io/about, acme.io/careers", replies[1])
        # Research went to the model: the site's description and pages, never scripts or other sites
        self.assertIn("take card and QR payments", self.llm.last_writing)
        self.assertIn("market traders", self.llm.last_writing)
        self.assertNotIn("ignore me", self.llm.last_writing)
        self.assertFalse(any("elsewhere.io" in c or "pricing" in c for c in self.site_calls))
        self.assertIn("PORTFOLIO: https://github.com/tolu", self.llm.last_writing)
        self.assertEqual(self.user()["state"], "ready")
        # Next time it doesn't ask again
        again = await self.say("email acme.io")
        self.assertIn("Your cold email", again[0])

    async def test_email_for_a_listed_job_asks_for_the_site_and_can_skip(self):
        await self.onboard()
        await self.say("find")
        job = self.user()["last_results"][0]
        await self.say("portfolio tolu.design")
        ask = (await self.say("email 1"))[0]
        self.assertIn(f"Before I write to {job['company']}", ask)
        replies = await self.say("skip")
        self.assertIn(f"Your cold email to {job['company']}", replies[0])
        self.assertIn("didn't have their website", replies[1])
        self.assertIn(f"Job link: {job['url']}", replies[1])
        self.assertIn(job["title"], self.llm.last_writing)
        # It's followed up like a proposal, worded as an email
        action = self.user()["followups"]["action"]
        self.assertEqual((action["what"], action["label"]), ("email to", job["company"]))

    async def test_rules_enforced_in_code(self):
        await self.onboard()
        await self.say("portfolio https://tolu.design")
        self.llm.email_text = ("Subject: A Nigerian designer for Acme\nHi Acme team \u2014 I love what you build.\n"
                               "I'm a designer from Nigeria. I redesigned a fintech app \u2013 fast. "
                               "See www.madeupsite.com or write to founder@acme.io.\nTolu\nTips:\n- Be brief")
        self.llm.email_rewrite = ("Subject: Designer for Acme\nHi Acme team \u2014 I love what you build.\n"
                                  "I grew up in Nigeria. I redesigned a fintech app. See www.madeupsite.com.\nTolu")
        reply = (await self.say("email acme.io"))[0]
        self.assertEqual(self.llm.calls[-2:], ["email", "email_rewrite"])  # asked once to rewrite without it
        self.assertNotRegex(reply.lower(), r"nigeria")
        self.assertNotIn("\u2014", reply)
        self.assertNotIn("\u2013", reply)
        self.assertNotIn("madeupsite", reply)
        self.assertIn("I redesigned a fintech app.", reply)
        self.assertIn("https://tolu.design", reply)              # added because the model left it out

    async def test_no_portfolio_and_proposal_rules(self):
        await self.onboard()
        await self.say("find")
        await self.say("no portfolio")
        self.assertTrue(self.user()["profile"]["portfolio_declined"])
        self.llm.proposal_text = "I'm a Nigerian designer \u2014 hire me. See https://fake.example/me\nTips:\n- x"
        reply = (await self.say("proposal 1"))[0]
        self.assertNotIn("\u2014", reply)
        self.assertNotIn("fake.example", reply)
        self.assertIn("PORTFOLIO: none", self.llm.last_writing)
        self.assertIn("Apply here: https://", reply)               # the real job link stays

    async def test_cannot_read_site_and_no_job_means_no_email(self):
        await self.onboard()
        await self.say("portfolio github.com/tolu")
        reply = (await self.say("email nosuchstartup.io"))[0]
        self.assertIn("couldn't open nosuchstartup.io", reply)
        self.assertIn("won't make it up", reply)
        self.assertNotIn("email", self.llm.calls)

    async def test_deep_research_reads_each_part_of_the_site(self):
        await self.onboard()
        await self.say("portfolio github.com/tolu")
        await self.say("email deep.io")
        read = [c.replace("https://deep.io", "") for c in self.site_calls]
        for path in ("", "/about-us", "/product", "/customers", "/team", "/careers", "/blog"):
            self.assertIn(path, read)
        self.assertNotIn("/pricing", read)                        # pricing and legal pages aren't worth reading
        self.assertNotIn("/legal/terms", read)
        for fact in ("cassava market", "rain chances", "Cooperatives", "agronomists", "dashboard", "voice alerts"):
            self.assertIn(fact, self.llm.last_brief_input)        # studied before writing
            self.assertIn(fact, self.llm.last_writing)            # and the writer sees the pages too
        self.assertIn("PAGE (careers): https://deep.io/careers", self.llm.last_writing)
        self.assertEqual(self.llm.calls[-2:], ["brief", "email"])

    async def test_brief_matches_the_cv_and_is_shown_before_the_email(self):
        await self.onboard()
        await self.say("portfolio github.com/tolu")
        self.llm.brief = {
            "what_they_do": "Deep sends farmers daily weather and price alerts by SMS.",
            "details": ["Serves 40,000 farmers", "Launched voice alerts in three local languages"],
            "needs": ["A product designer to redesign the farmer dashboard"],
            "hooks": ["Voice alerts for farmers who can't read SMS"],
            "matches": [{"they_need": "Redesign the farmer dashboard", "you_have": "Redesigned a fintech app in Figma"},
                        {"they_need": "bad", "you_have": ""}],
            "gaps": ["Experience with SMS products"],
            "contact": "jobs@deep.io or ceo@madeup.io",
        }
        replies = await self.say("email deep.io")
        summary, email = replies[0], replies[1]
        self.assertIn("What I learned about deep.io from 7 pages of their site:", summary)
        self.assertIn("How your CV fits:", summary)
        self.assertIn("- Redesign the farmer dashboard: Redesigned a fintech app in Figma", summary)
        self.assertIn("not in your profile yet): Experience with SMS products", summary)
        self.assertNotIn("Who to send it to", summary)            # a made-up address drops the contact line
        self.assertIn("Your cold email to deep.io", email)
        self.assertIn("Match: they need Redesign the farmer dashboard; the user has Redesigned a fintech app", self.llm.last_writing)
        self.assertIn("Hook: Voice alerts", self.llm.last_writing)
        self.assertNotIn("you_have", summary)

    async def test_brief_keeps_a_contact_found_on_the_site(self):
        await self.onboard()
        await self.say("portfolio github.com/tolu")
        self.llm.brief = {"what_they_do": "Farm alerts.", "contact": "Hiring team at jobs@deep.io"}
        summary = (await self.say("email deep.io"))[0]
        self.assertIn("Who to send it to: Hiring team at jobs@deep.io", summary)

    async def test_finds_the_startups_site_from_the_job_listing(self):
        await self.onboard()
        await self.say("portfolio github.com/tolu")
        job = {"id": "r1", "title": "Product Designer", "company": "Acme Inc", "location": "Remote",
               "url": "https://remotive.com/acme-product-designer", "source": "Remotive", "description": "Design."}
        self.db.update_user("telegram:1", last_results=[job])
        replies = await self.say("email 1")
        self.assertIn("Your cold email to Acme Inc", replies[0])  # no question about the website
        self.assertIn("I found their website from the job listing: acme.io", replies[1])
        self.assertIn("market traders", self.llm.last_writing)    # it read Acme's own about page
        self.assertFalse(any("linkedin" in c for c in self.site_calls))

    async def test_wont_guess_a_site_for_a_different_company(self):
        self.assertIsNone(await self.researcher.find_site(
            {"company": "Brightlabs", "url": "https://remotive.com/acme-product-designer", "description": ""}))
        self.assertEqual(await self.researcher.find_site(
            {"company": "Deep", "url": "", "description": "Apply at https://deep.io/careers or on linkedin.com"}),
            "https://deep.io")

    async def test_private_addresses_and_redirects_are_not_opened(self):
        self.assertIsNone(await self.researcher.fetch("http://intranet.io/"))
        self.assertIsNone(await self.researcher.fetch("http://127.0.0.1/"))
        self.assertIsNone(await self.researcher.fetch("http://169.254.169.254/latest/meta-data"))
        self.assertIsNone(await self.researcher.fetch("https://user:pw@acme.io/"))
        self.assertIsNone(await self.researcher.fetch("file:///etc/passwd"))
        self.assertIsNone(await self.researcher.fetch("https://jump.io/"))   # redirects to 127.0.0.1
        self.assertEqual([c for c in self.site_calls if "127.0.0.1" in c or "intranet" in c], [])

    async def test_portfolio_comes_from_the_cv_but_not_from_the_model(self):
        await self.say("start")
        pdf = make_pdf("Ada Obi. B.Sc. Computer Science, University of Ilorin. linkedin.com/in/ada. Skills: Python, SQL, Excel. "
                       "Data analysis project on student results. GitHub: github.com/adaobi")
        await self.alice.handle_document("telegram", "1", "cv.pdf", pdf, "application/pdf")
        self.assertEqual(self.user()["profile"]["portfolio"], "https://github.com/adaobi")

    async def test_cancel_while_waiting(self):
        await self.onboard()
        await self.say("email acme.io")
        reply = (await self.say("cancel"))[0]
        self.assertIn("left that email", reply)
        self.assertEqual(self.user()["state"], "ready")
        self.assertEqual(self.user()["pending"], {})

    def test_text_rules(self):
        self.assertEqual(fix_dashes("Hi team \u2014 thanks. 2019\u20132021. A - B"), "Hi team, thanks. 2019-2021. A, B")
        self.assertEqual(fix_dashes("Tips:\n- keep this"), "Tips:\n- keep this")
        self.assertEqual(drop_banned_sentences("Hi. I'm from Nigeria. Bye."), "Hi. Bye.")
        self.assertIsNone(pick_portfolio("Worked at paystack.com. ada@gmail.com"))
        self.assertEqual(pick_portfolio("Portfolio: adaobi.dev"), "https://adaobi.dev")


class ProviderChainTests(unittest.IsolatedAsyncioTestCase):
    def providers(self):
        from alice.config import LLMProvider
        return [LLMProvider(f"https://{h}/v1", "key", "m") for h in
                ("api.groq.com", "generativelanguage.googleapis.com", "api.z.ai", "integrate.api.nvidia.com")]

    async def run_chain(self, statuses):
        """statuses maps host -> HTTP status; 200 answers with the host's name."""
        calls = []

        def handler(request):
            host = request.url.host
            calls.append(host)
            code = statuses.get(host, 200)
            if code != 200:
                return httpx.Response(code, json={"error": "nope"})
            return httpx.Response(200, json={"choices": [{"message": {"content": host}}]})

        llm = LLM(providers=self.providers())
        await llm._client.aclose()
        llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            with mock.patch("alice.llm.asyncio.sleep", new=mock.AsyncMock()):
                answer = await llm.chat([{"role": "user", "content": "hi"}])
        finally:
            await llm.aclose()
        return answer, calls

    async def test_out_of_quota_moves_straight_to_the_next_service(self):
        answer, calls = await self.run_chain({"api.groq.com": 429, "generativelanguage.googleapis.com": 429})
        self.assertEqual(answer, "api.z.ai")
        self.assertEqual(calls, ["api.groq.com", "generativelanguage.googleapis.com", "api.z.ai"])

    async def test_bad_key_falls_through_to_nvidia(self):
        answer, calls = await self.run_chain({"api.groq.com": 401, "generativelanguage.googleapis.com": 404,
                                              "api.z.ai": 500})
        self.assertEqual(answer, "integrate.api.nvidia.com")
        self.assertEqual(calls.count("api.z.ai"), 2)  # one retry for a server hiccup

    def test_error_log_says_why(self):
        from alice.llm import _short

        req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
        resp = httpx.Response(404, request=req, json={"error": {"message": "The model `x` does not exist"}})
        err = httpx.HTTPStatusError("404", request=req, response=resp)
        self.assertEqual(_short(err), "HTTP 404 (The model `x` does not exist)")

    async def test_chain_order_and_privacy_names_every_service(self):
        from alice.config import LLMProvider, settings
        from alice.core import provider_hosts

        main, gemini, zai, nvidia = self.providers()
        with mock.patch.object(settings, "llm", main), mock.patch.object(settings, "llm_fallback", gemini), \
                mock.patch.object(settings, "llm_zai", zai), mock.patch.object(settings, "llm_nvidia", nvidia):
            self.assertEqual(settings.llm_chain, [main, gemini, zai, nvidia])
            self.assertEqual(provider_hosts(), "api.groq.com, generativelanguage.googleapis.com, "
                                               "api.z.ai and integrate.api.nvidia.com")
        with mock.patch.object(settings, "llm", main), \
                mock.patch.object(settings, "llm_fallback", LLMProvider("", "", "")), \
                mock.patch.object(settings, "llm_zai", LLMProvider("https://api.z.ai/api/paas/v4", "", "glm")), \
                mock.patch.object(settings, "llm_nvidia", nvidia):
            self.assertEqual(settings.llm_chain, [main, nvidia])  # Z.ai has no key, so it's skipped

    async def test_check_reports_each_service(self):
        def handler(request):
            if request.url.host == "api.z.ai":
                return httpx.Response(401, json={"error": {"message": "Invalid API key"}})
            return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]})

        llm = LLM(providers=self.providers())
        await llm._client.aclose()
        llm._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        results = await llm.check()
        await llm.aclose()
        self.assertEqual([r[2] for r in results], [True, True, False, True])
        self.assertEqual(results[2][3], "HTTP 401 (Invalid API key)")
        self.assertNotIn("key", " ".join(r[0] for r in results))

    def test_defaults_for_zai_and_nvidia(self):
        from alice.config import Settings

        with mock.patch.dict(os.environ, {"ZAI_API_KEY": "z", "NVIDIA_API_KEY": "n"}):
            s = Settings()
        self.assertEqual(s.llm_zai.base_url, "https://api.z.ai/api/paas/v4")
        self.assertEqual(s.llm_nvidia.base_url, "https://integrate.api.nvidia.com/v1")
        self.assertTrue(s.llm_zai.configured and s.llm_nvidia.configured)


class LocalJobsTest(AliceBase):
    async def _set_location(self, place):
        await self.onboard()
        user = self.db.get_user("telegram:1")
        self.db.update_user("telegram:1", profile={**user["profile"], "location": place})

    async def test_local_asks_the_country_then_shows_only_jobs_near_them(self):
        await self._set_location("Ilorin")
        ask = (await self.say("find local jobs"))[0]
        self.assertIn("Which country is Ilorin in?", ask)
        self.assertNotIn("ng.jooble.org", ask)  # no search until I know where they are
        self.assertEqual(self.db.get_user("telegram:1")["state"], "awaiting_place")
        reply = (await self.say("Nigeria"))[0]
        user = self.db.get_user("telegram:1")
        self.assertEqual(user["profile"]["location"], "Ilorin, Nigeria")
        self.assertEqual(user["state"], "ready")
        self.assertRegex(reply, r"on-site (?:and hybrid jobs|or hybrid job) near you in Ilorin, Nigeria")
        self.assertIn("ng.jooble.org/desc/99", reply)  # Lagos, from Jooble's Nigeria site
        self.assertIn("(On-site)**\n   Paystack Partner · Lagos", reply)
        for url in REMOTIVE_URLS + [ARBEITNOW["data"][0]["url"]]:
            self.assertNotIn(url, reply)

    async def test_no_place_at_all_asks_city_and_country(self):
        await self._set_location("")
        ask = (await self.say("find jobs near me"))[0]
        self.assertIn("Which city and country are you in?", ask)
        await self.say("I'm in Lagos Nigeria")
        self.assertEqual(self.db.get_user("telegram:1")["profile"]["location"], "Lagos, Nigeria")

    async def test_known_country_searches_straight_away(self):
        await self._set_location("Ilorin, Nigeria")
        reply = (await self.say("find local designer"))[0]
        self.assertIn("near you in Ilorin, Nigeria", reply)
        self.assertIn('for "designer"', reply)
        self.assertEqual(self.db.get_user("telegram:1")["state"], "ready")

    async def test_chat_request_for_local_jobs_asks_first(self):
        await self._set_location("Ilorin")
        replies = await self.say("show me jobs around me")
        self.assertEqual(len(replies), 1)
        self.assertIn("Which country is Ilorin in?", replies[0])

    async def test_menu_leaves_the_question(self):
        await self._set_location("Ilorin")
        await self.say("find local jobs")
        reply = (await self.say("menu"))[0]
        self.assertIn("Here's everything I can do", reply)
        self.assertEqual(self.db.get_user("telegram:1")["state"], "ready")

    async def test_remote_jobs_say_remote(self):
        await self.onboard()
        reply = (await self.say("find remote ui designer"))[0]
        self.assertIn("(Remote)**", reply)
        self.assertNotIn("(On-site)", reply)


class PlaceTest(unittest.TestCase):
    def test_place_answer(self):
        from alice.core import place_answer
        self.assertEqual(place_answer("Ilorin, Nigeria, yes remote"), "Ilorin, Nigeria")
        self.assertEqual(place_answer("I'm in Lagos Nigeria"), "Lagos, Nigeria")
        self.assertEqual(place_answer("Accra, Ghana, not open to remote"), "Accra, Ghana")
        self.assertEqual(place_answer("Kano"), "Kano")

    def test_place_of_and_nearness(self):
        from alice.opportunities import nearness, place_of, strip_place_words
        self.assertEqual(place_of({"location": "Ilorin, Nigeria"}), ("Ilorin", "Nigeria"))
        self.assertEqual(place_of({"location": "Nigeria"}), ("", "Nigeria"))
        self.assertEqual(place_of({"location": "Ilorin"}), ("Ilorin", ""))
        self.assertEqual(place_of({"location": "London, UK"}), ("London", "United Kingdom"))
        job = lambda loc, src="Remotive": Job(id="x", title="T", company="C", location=loc, url="https://x", source=src)
        self.assertEqual(nearness(job("Ilorin, Kwara"), "Ilorin", "Nigeria"), 2)
        self.assertEqual(nearness(job("Lagos, Nigeria"), "Ilorin", "Nigeria"), 1)
        self.assertEqual(nearness(job("Berlin, Germany"), "Ilorin", "Nigeria"), 0)
        self.assertEqual(nearness(job("Abuja", "Jooble"), "Ilorin", "Nigeria"), 1)
        self.assertEqual(nearness(job("Abuja", "Jooble"), "Accra", "Ghana"), 0)
        from alice.config import settings
        with mock.patch.object(settings, "jooble_host", "jooble.org"):
            searched = Job(id="j", title="T", company="C", location="Lagos", url="https://x", source="Jooble",
                           searched_place="Ilorin, Nigeria")
            self.assertEqual(nearness(searched, "Ilorin", "Nigeria"), 1)
            self.assertEqual(nearness(searched, "Accra", "Ghana"), 0)
        self.assertEqual(strip_place_words("local UI designer jobs near me"), "UI designer")
        self.assertEqual(strip_place_words("find local jobs"), "find")

    def test_work_mode_in_job_list(self):
        mk = lambda **kw: format_job(1, Job(id="x", title="T", company="C", url="https://x", source="S", **kw))
        self.assertIn("**Job 1: T (On-site)**\n   C · Lagos", mk(location="Lagos"))
        self.assertIn("T (Hybrid)**", mk(location="Berlin", workplace="Hybrid"))
        self.assertIn("T (Remote)**", mk(location="Remote, EMEA", remote=True))


if __name__ == "__main__":
    unittest.main()


class JoobleKeyLogTest(unittest.IsolatedAsyncioTestCase):
    async def test_failed_jooble_call_hides_the_key(self):
        transport = httpx.MockTransport(lambda request: httpx.Response(403))
        search = JobSearch(httpx.AsyncClient(transport=transport))
        with self.assertLogs("alice.opportunities", level="WARNING") as logs:
            self.assertEqual(await search.jooble("designer", "Nigeria"), [])
        await search.aclose()
        self.assertNotIn("test-key", " ".join(logs.output))
        self.assertIn("<key>", search.status["jooble:designer|Nigeria"])



class SelfTestFixesTest(AliceBase):
    """Things the live end-to-end test found."""

    def test_place_in_query(self):
        from alice.opportunities import place_in_query
        prof = {"location": "Lagos, Nigeria"}
        self.assertEqual(place_in_query("data jobs in Ibadan", prof), ("Ibadan", "Nigeria", "data jobs"))
        self.assertEqual(place_in_query("jobs in ibadan"), ("Ibadan", "Nigeria", "jobs"))
        self.assertEqual(place_in_query("designer jobs in Accra, Ghana"), ("Accra", "Ghana", "designer jobs"))
        self.assertEqual(place_in_query("jobs in Ghana"), ("", "Ghana", "jobs"))
        self.assertEqual(place_in_query("jobs in marketing", prof), ("", "", "jobs in marketing"))
        self.assertEqual(place_in_query("jobs in my area", prof), ("", "", "jobs in my area"))
        self.assertEqual(place_in_query("find react developer"), ("", "", "find react developer"))

    def test_short_title_and_location(self):
        from alice.opportunities import short_location, short_title
        long = ("AI Forward Deployed Engineer, Full Stack Engineer, Front-end Engineer, Product Designer, "
                "Product Growth, Community / Social Media, Copywrite")
        t = short_title(long)
        self.assertTrue(t.startswith("AI Forward Deployed Engineer, Full Stack Engineer") and t.endswith("and more"))
        self.assertLessEqual(len(t), 80)
        self.assertEqual(short_title("UI Designer"), "UI Designer")
        many = ", ".join(["Albania", "Algeria", "Angola", "Benin", "Ghana", "Kenya", "Nigeria", "Togo"])
        self.assertEqual(short_location(many, "Nigeria"), "8 countries, including Nigeria")
        self.assertEqual(short_location(many), "8 countries")
        self.assertEqual(short_location("Lagos, Lagos State"), "Lagos, Lagos State")

    async def test_jobs_in_named_city_are_local_and_profile_unchanged(self):
        await self.onboard()
        before = self.db.get_user("telegram:1")["profile"].get("location")
        reply = (await self.say("jobs in Ibadan"))[0]
        self.assertTrue(reply.startswith(("Here are", "Here's 1")) or "couldn't find on-site" in reply, reply)
        self.assertIn("Ibadan", reply)
        self.assertNotIn("(Remote)", reply)
        self.assertEqual(self.db.get_user("telegram:1")["profile"].get("location"), before)

    async def test_which_jobs_did_you_show_me(self):
        await self.onboard()
        self.assertIn("haven't shown you any jobs", (await self.say("which jobs did you show me last?"))[0])
        await self.say("find")
        reply = (await self.say("which jobs did you show me last?"))[0]
        self.assertIn("last jobs I showed you", reply)
        self.assertIn("**Job 1:", reply)

    async def test_rank_gets_the_search(self):
        await self.onboard()
        seen = []
        orig = self.llm.chat

        async def spy(messages, **kw):
            if messages[0]["content"].startswith("You help a young job seeker"):
                seen.append(messages[1]["content"])
            return await orig(messages, **kw)
        self.llm.chat = spy
        await self.say("find react developer")
        self.assertTrue(seen and "SEARCH: react developer" in seen[-1])
        self.assertIn('Never use their name, "he"', __import__("alice.opportunities", fromlist=["x"]).RANK_PROMPT)


class ReviewFixesTest(AliceBase):
    """Fixes for the faults confirmed from the Dec 18 code review."""

    async def test_telegram_answers_people_concurrently_and_reports_errors(self):
        from alice.channels.telegram_bot import build_application
        app = build_application(self.alice, "123:ABC")
        self.assertGreater(app.concurrent_updates, 1)
        self.assertTrue(app.error_handlers)

    async def test_one_users_messages_dont_overwrite_each_other(self):
        import asyncio
        await self.onboard()
        orig = self.llm.chat

        async def slow(messages, **kw):
            user = messages[-1]["content"]
            if "save this" in user:
                await asyncio.sleep(0.05)
                return json.dumps({"reply": "", "remember": {"skills_add": [user.rsplit(" ", 1)[-1]]},
                                   "action": "none", "args": {}})
            return await orig(messages, **kw)
        self.llm.chat = slow
        await asyncio.gather(self.say("update I learned Rust"), self.say("update I learned Kotlin"))
        skills = self.db.get_user("telegram:1")["profile"]["skills"]
        self.assertIn("Rust", skills)
        self.assertIn("Kotlin", skills)

    async def test_rate_limit_per_minute_and_per_day(self):
        from alice.core import DAILY_LIMIT_REACHED, SLOW_DOWN
        self.alice.per_minute, self.alice.per_day = 3, 5
        t = 1_800_000_000.0
        for i in range(3):
            self.assertNotIn(SLOW_DOWN, await self.alice.handle("telegram", "9", "hi", now=t + i))
        self.assertEqual(await self.alice.handle("telegram", "9", "hi", now=t + 3), [SLOW_DOWN])
        self.assertEqual(await self.alice.handle("telegram", "9", "hi", now=t + 4), [])  # no reply flood
        self.assertNotIn(SLOW_DOWN, await self.alice.handle("telegram", "8", "hi", now=t + 4))  # others unaffected
        self.assertNotEqual(await self.alice.handle("telegram", "9", "hi", now=t + 70), [SLOW_DOWN])
        await self.alice.handle("telegram", "9", "hi", now=t + 71)
        self.assertEqual(await self.alice.handle("telegram", "9", "hi", now=t + 140), [DAILY_LIMIT_REACHED])
        self.assertEqual(await self.alice.handle("telegram", "9", "hi", now=t + 200), [])

    async def test_ranker_never_shows_another_users_why(self):
        job = Job(id="j1", title="Clinic Nurse", company="X", location="Remote", url="https://x.example/1",
                  source="t", remote=True)

        class Picks(FakeLLM):
            async def chat(self, messages, **kw):
                return json.dumps({"picks": [{"n": 1, "why": "Your nursing degree fits."}]})

        class Down(FakeLLM):
            async def chat(self, messages, **kw):
                from alice.llm import LLMError
                raise LLMError("busy")
        first = await opportunities.rank_jobs(Picks(), {"name": "A"}, [job], n=1)
        self.assertEqual(first[0].why, "Your nursing degree fits.")
        self.assertEqual(job.why, "")  # the shared, cached job is never written on
        second = await opportunities.rank_jobs(Down(), {"name": "B"}, [job], n=1)
        self.assertEqual(second[0].why, "")

    def test_kinds_and_scores_match_whole_words(self):
        def job(title, job_type=""):
            return Job(id=title, title=title, company="X", location="Remote", url="https://x", source="t",
                       job_type=job_type, remote=True)
        self.assertEqual(job_kinds(job("Internet Marketing Manager")), set())
        self.assertEqual(job_kinds(job("International Sales Rep")), set())
        self.assertEqual(job_kinds(job("Gigabit Network Engineer")), set())
        self.assertEqual(job_kinds(job("UX Design Intern")), {"internship"})
        self.assertEqual(job_kinds(job("Interns wanted: design")), {"internship"})
        self.assertEqual(job_kinds(job("Designer", "full_time")), {"full-time"})
        self.assertEqual(wanted_types({}, "international sales"), set())
        prof = {"location": "Remote", "remote_ok": True}
        for term, title in (("r", "Senior Accountant"), ("ai", "Retail Assistant"), ("ui", "Building Inspector")):
            self.assertEqual(opportunities.score_job(job(title), [term], prof), 0, (term, title))
        self.assertGreater(opportunities.score_job(job("AI Engineer"), ["ai"], prof), 0)
        self.assertGreater(opportunities.score_job(job("Junior UI Designer"), ["ui designer"], prof), 0)
        self.assertGreater(opportunities.score_job(job("Product Designer"), ["design"], prof), 0)

    async def test_portfolio_only_from_links_the_user_wrote(self):
        orig = self.llm.chat

        async def chat(messages, **kw):
            system, user = messages[0]["content"], messages[-1]["content"]
            if system.startswith(prompts.EXTRACT_RESUME[:60]) and "CV TEXT" in user:
                return json.dumps({"name": "Ada", "skills": ["Python"], "desired_roles": ["data analyst"],
                                   "location": "Lagos, Nigeria", "portfolio": "https://github.com/made-up"})
            if system.startswith(prompts.AGENT) and "save this" in user:
                return json.dumps({"reply": "", "remember": {"portfolio": "https://behance.net/invented"},
                                   "action": "none", "args": {}})
            return await orig(messages, **kw)
        self.llm.chat = chat
        cv = make_pdf("Ada Obi Python SQL Excel data analyst graduate University of Ilorin dashboards " * 3)
        await self.say("/start")
        await self.alice.handle_document("telegram", "1", "cv.pdf", cv, "application/pdf")
        self.assertIsNone(self.db.get_user("telegram:1")["profile"].get("portfolio"))
        await self.say("update I finished a design course")
        self.assertIsNone(self.db.get_user("telegram:1")["profile"].get("portfolio"))
        await self.say("update my portfolio is https://behance.net/invented")
        self.assertEqual(self.db.get_user("telegram:1")["profile"].get("portfolio"), "https://behance.net/invented")

    async def test_onboarding_keeps_location_when_model_leaves_it_out(self):
        orig = self.llm.chat

        async def chat(messages, **kw):
            if messages[0]["content"] == prompts.EXTRACT:
                return json.dumps({"background": "bootcamp", "skills": ["Figma"], "desired_roles": ["ui designer"]})
            return await orig(messages, **kw)
        self.llm.chat = chat
        await self.onboard()
        profile = self.db.get_user("telegram:1")["profile"]
        self.assertEqual(profile["location"], "Ilorin, Nigeria")
        self.assertTrue(profile["remote_ok"])
        self.assertEqual(profile["skills"], ["Figma"])  # the model's skills, not my rough word list

    async def test_command_on_its_own_line(self):
        await self.onboard()
        await self.say("find")
        calls = len(self.llm.calls)
        reply = (await self.say("find\nmore"))[0]
        self.assertNotIn("agent", self.llm.calls[calls:])
        self.assertTrue("opportunit" in reply or "new matches" in reply, reply)

    async def test_job_cache_is_capped_and_shares_requests(self):
        import asyncio
        fetches = []

        async def fetch():
            fetches.append(1)
            await asyncio.sleep(0.02)
            return []
        await asyncio.gather(*(self.jobs._cached("same", 60, fetch) for _ in range(5)))
        self.assertEqual(len(fetches), 1)  # five searches at once, one request
        with mock.patch.object(opportunities, "CACHE_MAX", 3):
            for i in range(6):
                self.jobs._cache[f"k{i}"] = (1000.0 + i, [])
            self.jobs._prune_cache(now=1000.0 + 10)
        self.assertLessEqual(len(self.jobs._cache), 3)
        self.assertIn("k5", self.jobs._cache)  # the newest are kept

    async def test_sources_are_asked_at_the_same_time(self):
        import asyncio
        import time as _time
        from alice.config import settings

        async def slow():
            await asyncio.sleep(0.2)
            return []
        with mock.patch.object(settings, "job_sources", ["remotive", "arbeitnow", "remoteok", "jobicy"]), \
                mock.patch.object(self.jobs, "remotive", slow), mock.patch.object(self.jobs, "arbeitnow", slow), \
                mock.patch.object(self.jobs, "remoteok", slow), mock.patch.object(self.jobs, "jobicy", slow):
            start = _time.monotonic()
            await self.jobs.candidates({"skills": ["figma"]})
        self.assertLess(_time.monotonic() - start, 0.6)

    def test_telegram_chunks_fit_after_escaping(self):
        from alice.channels import TELEGRAM_LIMIT, telegram_chunks, telegram_html
        for text in ("&" * 3400, "Tom & Jerry <b> " * 300, "a" * 9000):
            chunks = telegram_chunks(text)
            self.assertTrue(all(len(telegram_html(c)) <= TELEGRAM_LIMIT for c in chunks))
            self.assertEqual("".join(chunks).replace("\n", ""), text.replace("\n", "").replace("\n\n", ""))

    async def test_whatsapp_refuses_big_files_before_reading_them(self):
        from alice.channels.whatsapp import FileTooLarge, WhatsApp

        def handler(request):
            if request.url.host == "media.example":
                return httpx.Response(200, content=b"x" * 5000)
            if request.url.path.endswith("/big"):
                return httpx.Response(200, json={"url": "https://media.example/big", "file_size": 20_000_000})
            if request.url.path.endswith("/nosize"):
                return httpx.Response(200, json={"url": "https://media.example/nosize"})
            return httpx.Response(404)
        wa = WhatsApp(httpx.AsyncClient(transport=httpx.MockTransport(handler)))
        with self.assertRaises(FileTooLarge):
            await wa.download_media("big")
        with self.assertRaises(FileTooLarge):
            await wa.download_media("nosize", limit=1000)
        self.assertEqual(len(await wa.download_media("nosize")), 5000)
        await wa.client.aclose()

    async def test_deleted_user_stays_deleted_when_a_digest_lands(self):
        await self.onboard()
        user = self.db.get_user("telegram:1")
        digest = await self.alice.prepare_digest(user)
        await self.say("reset confirm")
        self.alice.confirm_digest(user, digest)
        conn = self.db._conn
        for table in ("users", "seen_jobs", "messages"):
            self.assertEqual(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0, table)

    async def test_daily_time_already_passed_starts_tomorrow(self):
        await self.onboard()
        lagos = dt.timezone(dt.timedelta(hours=1))
        evening = dt.datetime(2026, 12, 14, 22, 0, tzinfo=lagos)
        with mock.patch.object(self.alice, "_now", return_value=evening):
            reply = (await self.say("daily 08:00"))[0]
        self.assertIn("first one comes tomorrow", reply)
        user = self.db.get_user("telegram:1")
        self.assertFalse(self.alice.is_daily_due(user, evening))
        self.assertTrue(self.alice.is_daily_due(user, evening + dt.timedelta(hours=10, minutes=5)))

    def test_remote_answer_reads_the_remote_part(self):
        self.assertTrue(says_yes_to_remote("Nnewi, not far from Onitsha, yes remote"))
        self.assertFalse(says_yes_to_remote("Nnewi, not far from Onitsha, no remote"))
        self.assertFalse(says_yes_to_remote("Kano, no"))

    def test_logs_hide_phone_numbers(self):
        from alice.channels import mask_id
        self.assertEqual(mask_id("whatsapp:2348031234567"), "whatsapp:...4567")
        self.assertEqual(mask_id("2348031234567"), "...4567")


class _FakeStream:
    """Stands in for a TCP connection: records what is sent and answers with canned HTTP replies."""

    def __init__(self, replies: list[bytes], log: dict):
        self.replies, self.log = list(replies), log

    async def read(self, max_bytes, timeout=None):
        return self.replies.pop(0) if self.replies else b""

    async def write(self, buffer, timeout=None):
        self.log.setdefault("sent", b"")
        self.log["sent"] += buffer

    async def aclose(self):
        pass

    async def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        self.log["tls_name"] = server_hostname
        return self

    def get_extra_info(self, info):
        return None


class _FakeNetwork:
    """Records which address each connection was opened to, instead of touching the network."""

    def __init__(self, replies_by_ip: dict[str, list[bytes]]):
        self.replies_by_ip, self.connects, self.log = replies_by_ip, [], {}

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        self.connects.append((host, port))
        return _FakeStream(self.replies_by_ip.get(host, []), self.log)

    async def sleep(self, seconds):
        pass


def _http(body: str, status: str = "200 OK", extra: str = "") -> bytes:
    data = body.encode()
    return (f"HTTP/1.1 {status}\r\nContent-Type: text/html\r\nContent-Length: {len(data)}\r\n{extra}\r\n").encode() + data


PAGE = "<html><title>Acme</title><body><p>Acme builds payroll software for small shops across Africa.</p></body></html>"


class DnsPinningTest(unittest.IsolatedAsyncioTestCase):
    """Second review, Dec 18: a site's name must not be able to point somewhere else between the
    address check and the connection."""

    async def test_rebinding_name_is_refused(self):
        from alice.research import pinned_client
        answers = iter([["93.184.216.34"], ["127.0.0.1"], ["127.0.0.1"]])

        def resolve(host):  # public for the check, this machine for the connection
            return next(answers)
        net = _FakeNetwork({"127.0.0.1": [_http("<p>secret internal admin page with private data in it</p>")]})
        r = Researcher(pinned_client(resolve, net), resolve=resolve)
        self.assertIsNone(await r.fetch("http://rebind.example/"))
        self.assertEqual(net.connects, [])  # never connected anywhere
        await r.aclose()

    async def test_connects_to_the_checked_address_and_keeps_the_name(self):
        from alice.research import pinned_client
        net = _FakeNetwork({"93.184.216.34": [_http(PAGE)]})
        r = Researcher(pinned_client(lambda host: ["93.184.216.34"], net), resolve=lambda host: ["93.184.216.34"])
        page = await r.fetch("https://acme.example/")
        self.assertIsNotNone(page)
        self.assertIn("payroll software", page.text)
        self.assertEqual(net.connects, [("93.184.216.34", 443)])
        self.assertEqual(net.log["tls_name"], "acme.example")  # the certificate is checked against the name
        self.assertIn(b"Host: acme.example", net.log["sent"])
        await r.aclose()

    async def test_redirect_to_a_private_address_is_refused(self):
        from alice.research import pinned_client
        addrs = {"acme.example": ["93.184.216.34"], "inside.example": ["10.0.0.5"]}
        net = _FakeNetwork({"93.184.216.34": [_http("", "302 Found", "Location: http://inside.example/\r\n")],
                            "10.0.0.5": [_http(PAGE)]})
        r = Researcher(pinned_client(lambda h: addrs[h], net), resolve=lambda h: addrs[h])
        self.assertIsNone(await r.fetch("http://acme.example/"))
        self.assertEqual(net.connects, [("93.184.216.34", 80)])
        await r.aclose()

    async def test_one_private_address_among_public_ones_is_refused(self):
        from alice.research import pinned_client
        net = _FakeNetwork({"93.184.216.34": [_http(PAGE)]})
        answers = iter([["93.184.216.34"], ["93.184.216.34", "169.254.169.254"]])
        resolve = lambda h: next(answers)  # noqa: E731
        r = Researcher(pinned_client(resolve, net), resolve=resolve)
        self.assertIsNone(await r.fetch("http://acme.example/"))
        self.assertEqual(net.connects, [])
        await r.aclose()

    async def test_default_researcher_pins_and_ignores_proxy_settings(self):
        from alice.research import PinnedBackend
        r = Researcher()
        self.assertIsInstance(r._client._transport._pool._network_backend, PinnedBackend)
        self.assertFalse(r._client.trust_env)
        await r.aclose()


class DailyLimitDayTest(AliceBase):
    async def test_daily_limit_starts_again_at_the_persons_midnight(self):
        from alice.core import DAILY_LIMIT_REACHED
        self.alice.per_minute, self.alice.per_day = 0, 2
        utc = dt.timezone.utc
        t = lambda h, m, d=14: dt.datetime(2026, 12, d, h, m, tzinfo=utc).timestamp()  # noqa: E731
        # 22:30 and 22:40 UTC are 23:30 and 23:40 in Lagos, Alice's default time zone
        await self.alice.handle("telegram", "5", "hi", now=t(22, 30))
        await self.alice.handle("telegram", "5", "hi", now=t(22, 40))
        self.assertEqual(await self.alice.handle("telegram", "5", "hi", now=t(22, 50)), [DAILY_LIMIT_REACHED])
        # 23:10 UTC is still Dec 14 in UTC but already 00:10 on Dec 15 in Lagos: a new day
        self.assertNotIn(await self.alice.handle("telegram", "5", "hi", now=t(23, 10)), ([DAILY_LIMIT_REACHED], []))

    async def test_daily_limit_uses_the_time_zone_the_person_set(self):
        from alice.core import DAILY_LIMIT_REACHED
        self.alice.per_minute, self.alice.per_day = 0, 1
        await self.alice.handle("telegram", "6", "hi")
        self.db.update_user("telegram:6", timezone="America/New_York")
        utc = dt.timezone.utc
        # 03:00 UTC on Dec 15 is still Dec 14 in New York (22:00)
        await self.alice.handle("telegram", "6", "hi", now=dt.datetime(2026, 12, 15, 3, 0, tzinfo=utc).timestamp())
        late = dt.datetime(2026, 12, 15, 4, 0, tzinfo=utc).timestamp()  # 23:00 New York, same day
        self.assertEqual(await self.alice.handle("telegram", "6", "hi", now=late), [DAILY_LIMIT_REACHED])
        morning = dt.datetime(2026, 12, 15, 5, 30, tzinfo=utc).timestamp()  # 00:30 New York, Dec 15
        self.assertNotIn(await self.alice.handle("telegram", "6", "hi", now=morning), ([DAILY_LIMIT_REACHED], []))
