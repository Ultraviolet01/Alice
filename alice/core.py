"""Alice's brain. Channel-agnostic: Telegram and WhatsApp both call Alice.handle()."""
from __future__ import annotations

import datetime as dt
import logging
import re
from dataclasses import dataclass
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import prompts
from .config import settings
from .db import DB
from .llm import LLM, LLMError
from .resume import ResumeError, extract_text
from .opportunities import Job, JobSearch, format_job, profile_brief, rank_jobs, remote_wanted

log = logging.getLogger(__name__)

NOT_VERIFIED = ("Note: these come from public job boards and I haven't verified them. Check the company "
                "before you apply, and never pay a fee to apply for a job.")


@dataclass
class Digest:
    text: str
    jobs: list[Job]
    day: str

ONBOARDING = [
    ("name", "Hi, I'm Alice 👋 I help you turn what you've learned into real opportunities: a strong profile, "
             "proposals that get replies, matching jobs with links, daily updates and interview practice.\n\n"
             "No sign-up needed, just a quick introduction. (I remember what you tell me so I can help you. "
             "Send \"privacy\" to see what I keep, or \"reset\" to delete it all.)\n\nWhat's your name?"),
    ("intro", "Nice to meet you, {name}! Tell me a little about yourself in one message:\n"
              "- what you studied or trained in\n"
              "- your skills\n"
              "- the kind of work you want (e.g. remote design gigs, a data internship)\n\n"
              "Or just send your CV as a PDF or Word file and I'll read it. I only keep the profile I build "
              "from it, not the file itself."),
    ("location", "Last one: where are you based, and are you open to remote work? (e.g. \"Ilorin, yes remote\")"),
]

# "forget me", "Forget me please", "forget me confirm" (the last word confirms the delete)
FORGET_ME = re.compile(r"^/?forget\s+me\b[\s!.,]*(?:please\s*)?(confirm)?[\s!.]*$", re.IGNORECASE)

MENU = (
    "Here's what I can do. Just type a command or tell me in your own words:\n\n"
    "profile: see your tailored profile\n"
    "find: find opportunities that match you (or \"find data analyst internship\")\n"
    "proposal 2: write a proposal for job 2 from your last search (or paste any job description after \"proposal\")\n"
    "daily 08:00: get matching opportunities every day at 8:00 (\"daily off\" to stop)\n"
    "timezone Africa/Lagos: set your time zone\n"
    "practice interview: practise an interview (also: client, salary, networking). \"end\" to finish\n"
    "update I also know React: tell me something new about you\n"
    "Send your CV (PDF or Word) any time and I'll update your profile from it\n"
    "privacy: what I keep about you and who processes it\n"
    "reset (or \"forget me\"): delete everything I know about you"
)

PROFILE_KEYS = {"name", "background", "skills", "experience_level", "experience", "desired_roles",
                "opportunity_types", "location", "remote_ok", "goals", "search_keywords", "notes"}
LIST_KEYS = {"skills", "desired_roles", "opportunity_types", "search_keywords", "notes"}

PRIVACY = (
    "Your privacy:\n"
    "- I keep your profile (name, background, skills, the work you want, location), your settings, "
    "the jobs I've shown you and your recent messages, so I can help you over time.\n"
    "- When you send a CV, I read it once to build your profile. I don't keep the file or its full text.\n"
    "- To write replies, your messages, profile and CV text are sent to an AI provider ({provider}; "
    "a backup service is only used if the main one is busy). "
    "Don't send ID numbers, bank details or passwords.\n"
    "- Chat messages are deleted automatically after {days} days.\n"
    "- Send \"reset\" or \"forget me\" any time to delete everything I know about you."
)

def says_yes_to_remote(answer: str) -> bool:
    """'Ilorin, yes remote' -> True. 'Kano, no remote' or 'Lagos, not open to remote' -> False.
    Whole words only, so a place like Kano doesn't read as a no."""
    return not re.search(r"\b(no|not|nope|don't|dont|won't|rather not)\b", answer.lower())


def provider_hosts() -> str:
    """Every AI service that may see users' messages: the main one and the fallback."""
    hosts = []
    for provider in (settings.llm, settings.llm_fallback):
        if provider.configured:
            host = re.sub(r"^https?://([^/]+).*$", r"\1", provider.base_url)
            if host and host not in hosts:
                hosts.append(host)
    return " and ".join(hosts) if hosts else "your configured AI service"


TIME_RE = re.compile(r"^(\d{1,2})(?::|\.)?(\d{2})?\s*(am|pm)?$", re.I)


def parse_time(text: str) -> str | None:
    m = TIME_RE.match(text.strip().lower().replace(" ", ""))
    if not m:
        return None
    hour, minute, ampm = int(m.group(1)), int(m.group(2) or 0), m.group(3)
    if ampm:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if ampm.lower() == "pm" else 0)
    if hour > 23 or minute > 59:
        return None
    return f"{hour:02d}:{minute:02d}"


def split_list(text: str) -> list[str]:
    return [p.strip(" .") for p in re.split(r",|\n|;| and ", text) if p.strip(" .")]


def merge_profile(profile: dict[str, Any], updates: dict[str, Any]) -> dict[str, Any]:
    """Merge new facts into the profile: lists are unioned, other values replaced if non-empty."""
    out = dict(profile)
    for key, value in (updates or {}).items():
        base = key[:-4] if key.endswith("_add") else key
        if base not in PROFILE_KEYS or value in (None, "", [], {}):
            continue
        if base in LIST_KEYS:
            items = value if isinstance(value, list) else [value]
            current = list(out.get(base) or [])
            lowered = {str(c).lower() for c in current}
            for item in items:
                item = str(item).strip()
                if item and item.lower() not in lowered:
                    current.append(item)
                    lowered.add(item.lower())
            out[base] = current
        else:
            out[base] = value
    return out


class Alice:
    def __init__(self, db: DB, llm: LLM, jobs: JobSearch):
        self.db = db
        self.llm = llm
        self.jobs = jobs

    # ------------------------------------------------------------------ entry
    async def handle(self, channel: str, chat_id: str, text: str, now: float | None = None) -> list[str]:
        user = self.db.get_or_create_user(channel, str(chat_id))
        key = user["user_key"]
        self.db.update_user(key, last_inbound_at=now if now is not None else dt.datetime.now().timestamp())
        text = (text or "").strip()
        if not text:
            return ["I can only read text for now. Type \"menu\" to see what I can do."]
        try:
            replies = await self._route(user, text)
        except LLMError:
            log.exception("LLM failure")
            replies = ["Sorry, my AI brain is busy right now (free-tier limit). Please try again in a minute."]
        except Exception:
            log.exception("handler failure")
            replies = ["Sorry, something went wrong on my side. Please try again."]
        if self.db.get_user(key) is None:
            return replies  # the user just deleted their data: store nothing about this exchange
        self.db.add_message(key, "user", text)
        for r in replies:
            self.db.add_message(key, "assistant", r)
        return replies

    async def handle_document(self, channel: str, chat_id: str, filename: str, data: bytes,
                              mime: str = "", now: float | None = None) -> list[str]:
        """A user sent a file. Treat it as a CV: read it, update the profile, regenerate it."""
        user = self.db.get_or_create_user(channel, str(chat_id))
        key = user["user_key"]
        self.db.update_user(key, last_inbound_at=now if now is not None else dt.datetime.now().timestamp())
        self.db.add_message(key, "user", f"[sent a file: {filename or 'document'}]")
        try:
            replies = await self._resume(user, filename, data, mime)
        except ResumeError as e:
            replies = [str(e)]
        except LLMError:
            log.exception("LLM failure")
            replies = ["I read your CV, but my AI brain is busy right now (free-tier limit). Please send it again in a minute."]
        except Exception:
            log.exception("document failure")
            replies = ["Sorry, I couldn't process that file. Please try again, or answer my questions instead."]
        for r in replies:
            self.db.add_message(key, "assistant", r)
        return replies

    async def _resume(self, user: dict[str, Any], filename: str, data: bytes, mime: str) -> list[str]:
        if user["state"] == "practice":
            return ["Let's finish the practice first. Send \"end\", then send your CV again."]
        text = extract_text(filename, data, mime)
        raw = dict(user["profile"].get("_raw", {})) if user["state"] == "onboarding" else {}
        answers = "\n".join(f"{k}: {v}" for k, v in raw.items())
        structured = await self.llm.chat_json([
            {"role": "system", "content": prompts.EXTRACT_RESUME},
            {"role": "user", "content": (f"ONBOARDING ANSWERS:\n{answers}\n\n" if answers else "") + f"CV TEXT:\n{text}"},
        ], temperature=0.1, max_tokens=700)
        structured = {k: v for k, v in structured.items() if k in PROFILE_KEYS}
        was_new = user["state"] in ("new", "onboarding")
        base = {} if was_new else {k: v for k, v in user["profile"].items() if k != "_raw"}
        if raw.get("name"):
            base["name"] = raw["name"]
        profile = merge_profile(base, structured)
        profile.pop("_raw", None)  # keep only the structured profile, never the CV text or file
        self.db.update_user(user["user_key"], profile=profile, state="ready")
        user = self.db.get_user(user["user_key"])
        generated = await self._generate_profile(user)
        missing = [label for k, label in (("location", "where you're based"), ("desired_roles", "what roles you want"))
                   if not profile.get(k)]
        out = ["I've read your CV. Here's your tailored profile:", generated]
        if missing:
            out.append("One more thing: tell me " + " and ".join(missing) +
                       ", e.g. \"update I'm in Lagos and want remote product design roles\".")
        if was_new:
            out.append("Want matching opportunities every morning? Send \"daily 08:00\".\n"
                       "Or send \"find\" to search right now.\n\n" + MENU)
        else:
            out.append("Send \"find\" to see opportunities that match your updated profile.")
        return out

    async def _route(self, user: dict[str, Any], text: str) -> list[str]:
        forget = FORGET_ME.match(text.strip())
        if forget:  # "forget me" is a plain-words way to say "reset"
            text = "reset " + (forget.group(1) or "")
        cmd, _, arg = text.lstrip("/").partition(" ")
        cmd = cmd.lower().split("@")[0]  # Telegram adds @botname in groups
        arg = arg.strip()
        key = user["user_key"]

        if cmd in ("start", "restart") and user["state"] in ("new", "onboarding"):
            return self._start_onboarding(user)
        if user["state"] == "new":
            return self._start_onboarding(user)
        if cmd == "privacy":
            return [PRIVACY.format(provider=provider_hosts(), days=settings.message_retention_days)]
        if cmd == "reset":
            if arg.lower() == "confirm":
                self.db.delete_user(key)
                return ["Done. I've deleted everything I knew about you. Send \"start\" any time to begin again."]
            word = "forget me" if forget else "reset"
            return [f"This deletes your profile, history and settings. Send \"{word} confirm\" to go ahead."]
        if user["state"] == "onboarding":
            return await self._onboarding_answer(user, text)
        if user["state"] == "practice":
            if cmd in ("end", "stop", "done", "quit", "exit"):
                return await self._end_practice(user)
            return await self._practice_turn(user, text)
        if user["state"] == "awaiting_job":
            self.db.update_user(key, state="ready")
            if cmd not in ("menu", "help", "cancel"):
                return await self._proposal(user, job_text=text)

        if cmd in ("menu", "help", "start", "hi", "hello", "cancel"):
            return [MENU] if cmd != "cancel" else ["Okay, cancelled. " + MENU]
        if cmd == "profile":
            if arg.lower() in ("new", "redo", "regenerate", "refresh") or not user["generated_profile"]:
                return [await self._generate_profile(user)]
            return [user["generated_profile"] + "\n\n(Send \"profile redo\" for a fresh version, or \"update ...\" to add something.)"]
        if cmd in ("update", "remember", "add"):
            return await self._update(user, arg)
        if cmd in ("find", "jobs", "search", "opportunities"):
            return [await self._find(user, arg)]
        if cmd in ("proposal", "cover", "apply"):
            return await self._proposal_command(user, arg)
        if cmd == "daily":
            return [self._set_daily(user, arg)]
        if cmd in ("timezone", "tz"):
            return [self._set_timezone(user, arg)]
        if cmd == "practice":
            return await self._start_practice(user, arg)
        return await self._agent(user, text)

    # ------------------------------------------------------------- onboarding
    def _start_onboarding(self, user: dict[str, Any]) -> list[str]:
        self.db.update_user(user["user_key"], state="onboarding", onboarding_step=0, profile={})
        return [ONBOARDING[0][1]]

    async def _onboarding_answer(self, user: dict[str, Any], text: str) -> list[str]:
        step = user["onboarding_step"]
        profile = dict(user["profile"])
        raw = dict(profile.get("_raw", {}))
        field = ONBOARDING[step][0]
        raw[field] = text
        profile["_raw"] = raw
        if field == "name":
            profile["name"] = text.split("\n")[0][:60]
        step += 1
        if step < len(ONBOARDING):
            self.db.update_user(user["user_key"], profile=profile, onboarding_step=step)
            return [ONBOARDING[step][1].format(name=profile.get("name", "there"))]

        # All answers in: structure them, then write the tailored profile.
        structured = await self._extract_profile(raw)
        profile = merge_profile({"name": profile.get("name")}, structured)  # raw answers are not kept
        self.db.update_user(user["user_key"], profile=profile, state="ready", onboarding_step=step)
        user = self.db.get_user(user["user_key"])
        generated = await self._generate_profile(user)
        return [
            "Thanks! Here's your tailored profile:",
            generated,
            "Want matching opportunities every morning? Send \"daily 08:00\" (any time works).\n"
            "Or send \"find\" to search right now.\n\n" + MENU,
        ]

    async def _extract_profile(self, raw: dict[str, str]) -> dict[str, Any]:
        intro = raw.get("intro", "")
        fallback = {
            "background": intro[:300],
            "skills": split_list(intro)[:10],
            "location": raw.get("location", "").split(",")[0],
            "remote_ok": says_yes_to_remote(raw.get("location", "")),
            "search_keywords": split_list(intro)[:6],
        }
        if not self.llm.available:
            return fallback
        answers = "\n".join(f"{k}: {v}" for k, v in raw.items())
        try:
            data = await self.llm.chat_json([
                {"role": "system", "content": prompts.EXTRACT},
                {"role": "user", "content": answers},
            ], temperature=0.1, max_tokens=600)
        except LLMError:
            return fallback
        data = {k: v for k, v in data.items() if k in PROFILE_KEYS}
        return merge_profile(fallback, data) if not data.get("skills") else merge_profile({}, data)

    async def _generate_profile(self, user: dict[str, Any]) -> str:
        brief = profile_brief(user["profile"])
        text = await self.llm.chat([
            {"role": "system", "content": prompts.GENERATE_PROFILE},
            {"role": "user", "content": brief},
        ], temperature=0.5, max_tokens=700)
        self.db.update_user(user["user_key"], generated_profile=text)
        return text

    async def _update(self, user: dict[str, Any], text: str) -> list[str]:
        if not text:
            return ["Tell me what's new, e.g. \"update I just finished a Python course\"."]
        data = await self.llm.chat_json([
            {"role": "system", "content": prompts.AGENT},
            {"role": "user", "content": f"PROFILE:\n{profile_brief(user['profile'])}\n\nThe user says (save this): {text}"},
        ], temperature=0.1, max_tokens=400)
        remember = data.get("remember") if isinstance(data.get("remember"), dict) else {}
        if not any(v not in (None, "", []) for v in remember.values()):
            remember = {"notes_add": [text]}
        profile = merge_profile(user["profile"], remember)
        self.db.update_user(user["user_key"], profile=profile)
        return ["Got it, I'll remember that. Send \"profile redo\" if you'd like your profile rewritten with it."]

    # ------------------------------------------------------------ opportunities
    async def _find(self, user: dict[str, Any], query: str = "", *, exclude_seen: bool = False,
                    n: int = 5) -> str:
        jobs = await self.find_jobs(user, query, exclude_seen=exclude_seen, n=n)
        if not jobs and remote_wanted(user["profile"], query) is False:
            return ("I couldn't find on-site openings near you right now. Most of my sources list remote jobs, "
                    "so send \"find remote\" plus a role to see those, or \"update I'm open to remote work\".")
        if not jobs:
            return ("I couldn't find matching opportunities right now. Try different words, e.g. "
                    "\"find remote customer support\", or check again later.")
        head = f"Here are {len(jobs)} opportunities that match you" + (f" for \"{query}\"" if query else "") + ":"
        body = "\n\n".join(format_job(i + 1, j) for i, j in enumerate(jobs))
        return f"{head}\n\n{body}\n\nWant a proposal for one? Send \"proposal 1\" (or 2, 3...).\n{NOT_VERIFIED}"

    async def find_jobs(self, user: dict[str, Any], query: str = "", *, exclude_seen: bool = False,
                        n: int = 5, record: bool = True) -> list[Job]:
        candidates = await self.jobs.candidates(user["profile"], query)
        if exclude_seen:
            seen = self.db.seen_job_ids(user["user_key"])
            candidates = [j for j in candidates if j.id not in seen]
        picked = await rank_jobs(self.llm, user["profile"], candidates, n=n)
        if picked and record:
            self._record_shown(user, picked)
        return picked

    def _record_shown(self, user: dict[str, Any], jobs: list[Job]) -> None:
        self.db.update_user(user["user_key"], last_results=[j.to_dict() for j in jobs])
        self.db.mark_jobs_seen(user["user_key"], [j.id for j in jobs])

    # ---------------------------------------------------------------- proposals
    async def _proposal_command(self, user: dict[str, Any], arg: str) -> list[str]:
        if arg.isdigit():
            return await self._proposal(user, job_number=int(arg))
        if len(arg) > 20:
            return await self._proposal(user, job_text=arg)
        self.db.update_user(user["user_key"], state="awaiting_job")
        hint = " or send a number from your last search" if user["last_results"] else ""
        return [f"Paste the job or gig description (title, company and what they need){hint}, and I'll write your proposal."]

    async def _proposal(self, user: dict[str, Any], job_number: int | None = None, job_text: str = "") -> list[str]:
        if job_number is not None:
            results = user["last_results"]
            if not 1 <= job_number <= len(results):
                return [f"I don't have a job {job_number} from your last search. Send \"find\" first, or paste a job description after \"proposal\"."]
            job = Job.from_dict(results[job_number - 1])
            job_text = f"Title: {job.title}\nCompany: {job.company}\nLocation: {job.location}\nDetails: {job.description[:2500]}"
            header = f"Proposal for {job.title} at {job.company}:\n\n"
            footer = f"\n\nApply here: {job.url}"
        else:
            header, footer = "Here's your proposal:\n\n", ""
        text = await self.llm.chat([
            {"role": "system", "content": prompts.PROPOSAL},
            {"role": "user", "content": f"USER PROFILE:\n{profile_brief(user['profile'])}\n\nOPPORTUNITY:\n{job_text}"},
        ], temperature=0.6, max_tokens=800)
        return [header + text + footer]

    # ------------------------------------------------------------ daily updates
    def _user_tz(self, user: dict[str, Any]) -> ZoneInfo:
        try:
            return ZoneInfo(user.get("timezone") or settings.default_timezone)
        except (ZoneInfoNotFoundError, ValueError):
            return ZoneInfo("UTC")

    def _set_daily(self, user: dict[str, Any], arg: str) -> str:
        if arg.lower() in ("off", "stop", "no", "cancel"):
            self.db.update_user(user["user_key"], daily_time=None)
            return "Daily updates are off. Send \"daily 08:00\" to turn them back on."
        t = parse_time(arg)
        if not t:
            return "Tell me a time, e.g. \"daily 08:00\" or \"daily 7:30pm\"."
        tz = user.get("timezone") or settings.default_timezone
        self.db.update_user(user["user_key"], daily_time=t, timezone=tz)
        msg = f"Done. Every day at {t} ({tz}) I'll send you new opportunities that match you."
        if user["channel"] == "whatsapp":
            msg += ("\n\nNote: WhatsApp only lets me message you within 24 hours of your last message, "
                    "so reply to me at least once a day to keep the updates coming.")
        return msg + "\nTo change your time zone, send e.g. \"timezone Europe/London\"."

    def _set_timezone(self, user: dict[str, Any], arg: str) -> str:
        try:
            ZoneInfo(arg)
        except (ZoneInfoNotFoundError, ValueError):
            return "I don't know that time zone. Use a name like Africa/Lagos, Africa/Accra or Europe/London."
        self.db.update_user(user["user_key"], timezone=arg)
        return f"Time zone set to {arg}."

    def is_daily_due(self, user: dict[str, Any], now: dt.datetime | None = None) -> bool:
        if not user.get("daily_time") or user.get("state") in ("new", "onboarding"):
            return False
        local = (now or dt.datetime.now(dt.timezone.utc)).astimezone(self._user_tz(user))
        today = local.date().isoformat()
        if user.get("last_daily_date") == today:
            return False
        return local.strftime("%H:%M") >= user["daily_time"]

    async def prepare_digest(self, user: dict[str, Any], now: dt.datetime | None = None) -> "Digest":
        """Build today's digest without recording anything. Call confirm_digest once it's delivered."""
        local = (now or dt.datetime.now(dt.timezone.utc)).astimezone(self._user_tz(user))
        name = user["profile"].get("name") or "there"
        jobs = await self.find_jobs(user, exclude_seen=True, n=3, record=False)
        parts = [f"Good day, {name}! Your Alice update for {local.strftime('%a %d %b')}:"]
        if jobs:
            parts.append("\n\n".join(format_job(i + 1, j) for i, j in enumerate(jobs)))
            parts.append("Send \"proposal 1\" (or 2, 3) and I'll write your application.\n" + NOT_VERIFIED)
        else:
            parts.append("No new matches today. Try \"find\" with other words, or \"practice interview\" to stay sharp.")
        try:
            tip = await self.llm.chat([
                {"role": "system", "content": prompts.DAILY_TIP},
                {"role": "user", "content": profile_brief(user["profile"])},
            ], temperature=0.8, max_tokens=120)
            parts.append("Tip of the day: " + tip)
        except LLMError:
            pass
        return Digest(text="\n\n".join(parts), jobs=jobs, day=local.date().isoformat())

    def confirm_digest(self, user: dict[str, Any], digest: "Digest") -> None:
        """The digest reached the user: record the day, the jobs shown and the message."""
        self.db.update_user(user["user_key"], last_daily_date=digest.day)
        if digest.jobs:
            self._record_shown(user, digest.jobs)
        self.db.add_message(user["user_key"], "assistant", digest.text)

    def skip_digest_today(self, user: dict[str, Any], day: str) -> None:
        self.db.update_user(user["user_key"], last_daily_date=day)

    # ---------------------------------------------------------------- practice
    async def _start_practice(self, user: dict[str, Any], arg: str) -> list[str]:
        kind = (arg.split() or ["interview"])[0].lower()
        if kind not in prompts.PRACTICE_TYPES:
            return ["Which kind? \"practice interview\", \"practice client\", \"practice salary\" or \"practice networking\"."]
        roles = user["profile"].get("desired_roles") or ["entry-level role"]
        role = " ".join(arg.split()[1:]) or roles[0]
        session = {"type": kind, "role": role, "history": []}
        data = await self._practice_llm(user, session)
        session["history"].append({"role": "assistant", "content": data["reply"]})
        self.db.update_user(user["user_key"], state="practice", practice=session)
        return [f"Practice: {kind} ({role}). Answer as you really would. Send \"end\" any time for feedback.",
                data["reply"]]

    async def _practice_turn(self, user: dict[str, Any], text: str) -> list[str]:
        session = user["practice"]
        session["history"].append({"role": "user", "content": text})
        if sum(1 for m in session["history"] if m["role"] == "user") >= 8:
            self.db.update_user(user["user_key"], practice=session)
            user = self.db.get_user(user["user_key"])
            return ["That's a full session, great work!"] + await self._end_practice(user)
        data = await self._practice_llm(user, session)
        session["history"].append({"role": "assistant", "content": data["reply"]})
        self.db.update_user(user["user_key"], practice=session)
        out = f"Tip: {data['tip']}\n\n{data['reply']}" if data.get("tip") else data["reply"]
        return [out]

    async def _practice_llm(self, user: dict[str, Any], session: dict[str, Any]) -> dict[str, str]:
        scenario = prompts.PRACTICE_TYPES[session["type"]].format(role=session["role"])
        system = prompts.PRACTICE.format(scenario=scenario, brief=profile_brief(user["profile"]))
        messages = [{"role": "system", "content": system}] + session["history"][-14:]
        if not session["history"]:
            messages.append({"role": "user", "content": "(Start the conversation now.)"})
        data = await self.llm.chat_json(messages, temperature=0.7, max_tokens=300)
        reply = str(data.get("reply") or "").strip() or "Could you tell me a bit more about that?"
        return {"tip": str(data.get("tip") or "").strip(), "reply": reply}

    async def _end_practice(self, user: dict[str, Any]) -> list[str]:
        session = user["practice"] or {}
        self.db.update_user(user["user_key"], state="ready", practice={})
        history = session.get("history") or []
        if not any(m["role"] == "user" for m in history):
            return ["Practice ended. Send \"practice interview\" whenever you want to try again."]
        transcript = "\n".join(
            f"{'User' if m['role'] == 'user' else 'Them'}: {m['content']}" for m in history
        )
        feedback = await self.llm.chat([
            {"role": "system", "content": prompts.PRACTICE_FEEDBACK},
            {"role": "user", "content": f"Scenario: {session.get('type')} for {session.get('role')}\n\n{transcript}"},
        ], temperature=0.4, max_tokens=500)
        return [feedback + "\n\nSend \"practice " + session.get("type", "interview") + "\" to go again."]

    # ------------------------------------------------------------- free chat
    async def _agent(self, user: dict[str, Any], text: str) -> list[str]:
        history = self.db.recent_messages(user["user_key"], limit=10)
        last = "\n".join(f"{i + 1}. {j['title']} at {j['company']}" for i, j in enumerate(user["last_results"]))
        system = (prompts.AGENT + f"\n\nToday: {dt.date.today().isoformat()}\nUSER PROFILE:\n"
                  f"{profile_brief(user['profile'])}\n\nLAST JOB LIST:\n{last or '(none)'}")
        data = await self.llm.chat_json(
            [{"role": "system", "content": system}] + history + [{"role": "user", "content": text}],
            temperature=0.5, max_tokens=700,
        )
        remember = data.get("remember") if isinstance(data.get("remember"), dict) else {}
        if remember:
            profile = merge_profile(user["profile"], remember)
            if profile != user["profile"]:
                self.db.update_user(user["user_key"], profile=profile)
                user = self.db.get_user(user["user_key"])
        reply = str(data.get("reply") or "").strip()
        action = str(data.get("action") or "none")
        args = data.get("args") if isinstance(data.get("args"), dict) else {}
        out = [reply] if reply else []
        if action == "find_jobs":
            out.append(await self._find(user, str(args.get("query") or "")))
        elif action == "show_profile":
            out.append(user["generated_profile"] or await self._generate_profile(user))
        elif action == "write_proposal":
            num = args.get("job_number")
            if isinstance(num, (int, str)) and str(num).isdigit():
                out += await self._proposal(user, job_number=int(num))
            elif args.get("job_text"):
                out += await self._proposal(user, job_text=str(args["job_text"]))
            else:
                out += await self._proposal_command(user, "")
        elif action == "start_practice":
            out += await self._start_practice(user, str(args.get("practice_type") or "interview"))
        elif action == "set_daily":
            out.append(self._set_daily(user, str(args.get("time") or "")))
        return out or ["I'm here to help with your career. Type \"menu\" to see what I can do."]
