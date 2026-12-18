"""Alice's brain. Channel-agnostic: Telegram and WhatsApp both call Alice.handle()."""
from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import logging
import re
import time
from collections import deque
from dataclasses import dataclass
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import prompts
from .config import settings
from .db import DB
from .llm import LLM, LLMError
from .resume import ResumeError, extract_text
from .opportunities import (Job, JobSearch, country_name, format_job, place_in_query, place_of, profile_brief, rank_jobs,
                            remote_wanted, strip_place_words)
from .research import Researcher, find_urls, short_url
from .writing import (drop_banned_sentences, ensure_portfolio, fix_dashes, mentions_banned, pick_portfolio,
                      strip_unknown_links)

log = logging.getLogger(__name__)

NOT_VERIFIED = ("Note: these come from public job boards and I haven't verified them. Check the company "
                "before you apply, and never pay a fee to apply for a job.")


@dataclass
class Checkin:
    """A follow-up question Alice is about to ask, and what it asks about."""
    text: str
    due: dict[str, float]   # which follow-ups it covers ("jobs", "action") and when each was recorded
    asked: dict[str, Any]   # what the user's answer will be read against
    day: str                # YYYY-MM-DD in the user's time zone


@dataclass
class Digest:
    text: str
    jobs: list[Job]
    day: str
    at: float = 0.0
    checkin: Checkin | None = None


# Follow-ups: Alice checks back on the jobs it sent and on the last thing it did for the user.
FOLLOWUP_AFTER = dt.timedelta(hours=4)   # a proposal or practice session is followed up 4 hours later...
DAY_START, DAY_END = 9, 21               # ...but only between 09:00 and 21:00 local time, else next morning
FOLLOWUP_EXPIRES = dt.timedelta(days=3)  # a follow-up that couldn't be asked by then is dropped
ANSWER_WINDOW = dt.timedelta(hours=48)   # how long Alice reads replies as answers to its question
ACTIVE_GAP = dt.timedelta(minutes=30)    # never interrupt someone who wrote in the last 30 minutes
NEAR_DIGEST = dt.timedelta(hours=3)      # inside 3 hours of the daily update, the update carries the question

SENT_WORDS = {"sent", "sent it", "i sent it", "i've sent it", "ive sent it", "yes", "yes i sent it", "yeah", "yep",
              "done", "submitted", "i submitted it", "applied", "i applied", "yes sent", "yes i did", "i did"}
NOT_YET_WORDS = {"not yet", "no", "nope", "no not yet", "not sent", "i haven't", "i havent", "not yet sent",
                 "haven't sent it", "havent sent it", "no i haven't", "no i havent", "no i didn't", "no i didnt"}
NONE_WORDS = {"none", "none of them", "no", "nope", "not yet", "no i didn't", "no i didnt", "i didn't", "i didnt",
              "not really", "no none", "nothing", "no not yet"}
APPLIED_RE = re.compile(r"(?:(?:yes|yeah|yep)[\s,]+)?(?:i\s+)?(?:applied|apply)(?:\s+(?:to|for))?\s*(.*)")
NUMBERS_RE = re.compile(r"(?:\d+|all|all of them)(?:\s*(?:,|&|and)?\s*\d+)*")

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
    ("location", "Last one: which city and country are you in, and are you open to remote work? "
                 "(e.g. \"Ilorin, Nigeria, yes remote\")"),
]

# "forget me", "Forget me please", "forget me confirm" (the last word confirms the delete)
FORGET_ME = re.compile(r"^/?forget\s+me\b[\s!.,]*(?:please\s*)?(confirm)?[\s!.]*$", re.IGNORECASE)

MENU = (
    "Here's everything I can do. Type a command, or just tell me what you need in your own words.\n\n"
    "**Jobs**\n"
    "- \"find\": jobs that match your profile\n"
    "- \"find data analyst internship\": search for something specific\n"
    "- \"daily 08:00\": new matches every morning at 8. \"daily off\" stops them\n\n"
    "**Writing to a job**\n"
    "Every job I send you has a number. Use it to pick the job:\n"
    "- \"proposal 1\": an application for job 1\n"
    "- \"email 1\": a cold email to the company behind job 1, after I read their website\n"
    "- \"applied 1\": tell me you applied to job 1\n"
    "- \"portfolio\" and a link: the link I put in your emails\n\n"
    "**Your profile**\n"
    "- \"profile\": see your tailored profile\n"
    "- \"update I also know React\": tell me something new\n"
    "- Send your CV (PDF or Word) any time and I'll refresh your profile\n\n"
    "**Practice**\n"
    "- \"practice interview\": a mock interview. You can also practise client, salary or networking. "
    "\"end\" finishes\n\n"
    "**Settings**\n"
    "- \"timezone Africa/Lagos\": set your time zone\n"
    "- \"privacy\": what I keep about you\n"
    "- \"forget me\": delete everything I know about you"
)

# The short note after a new profile, so the next step isn't buried.
# "which jobs did you show me last?", "send the list again"
LAST_LIST_RE = re.compile(r"\b(?:which|what|show|send|see|repeat|resend)\b.*\b(?:jobs?|list)\b.*"
                          r"\b(?:last|again|before|earlier|showed|sent|gave)\b|\blast (?:jobs?|list)\b", re.I)

NEXT_STEPS = (
    "What next? Send \"find\" to see jobs that match you now, or \"daily 08:00\" to get new matches "
    "every morning.\n\nSend \"help\" any time to see everything I can do."
)

WRITE_TO_JOB = ("To use one of these jobs, send its number: \"proposal 1\" writes an application for job 1, "
                "\"email 1\" writes a cold email to that company, and \"applied 1\" tells me you've applied.")

# Main actions. Telegram shows these as buttons; typing the same words works everywhere.
BUTTONS = {
    "find jobs": "find",
    "my profile": "profile",
    "practice interview": "practice interview",
    "daily updates": "daily",
    "help": "help",
}
BUTTON_ROWS = [["🔍 Find jobs", "👤 My profile"], ["🎤 Practice interview", "⏰ Daily updates"], ["❓ Help"]]


# Commands that leave a practice session when typed with a slash (/find, /profile ...).
SLASH_COMMANDS = {"find", "jobs", "search", "opportunities", "profile", "menu", "help", "applied", "applications",
                  "daily", "timezone", "tz", "privacy", "update", "portfolio", "proposal", "email", "reset"}


def good_name(text: str) -> bool:
    """A real name, not a command, link or long message."""
    t = text.strip()
    return bool(t) and not t.startswith("/") and "http" not in t.lower() and len(t) <= 60 \
        and len(t.split()) <= 5 and button_command(t) is None and any(c.isalpha() for c in t)


def button_command(text: str) -> str | None:
    """'🔍 Find jobs' (a button tap) -> 'find'. None if the text isn't a button label."""
    label = re.sub(r"^[^A-Za-z]+", "", text or "").strip().lower()
    return BUTTONS.get(label)

PROFILE_KEYS = {"name", "background", "skills", "experience_level", "experience", "desired_roles",
                "opportunity_types", "location", "remote_ok", "goals", "search_keywords", "notes", "portfolio"}
LIST_KEYS = {"skills", "desired_roles", "opportunity_types", "search_keywords", "notes"}

PRIVACY = (
    "Your privacy:\n"
    "- I keep your profile (name, background, skills, the work you want, location), your settings, "
    "the jobs I've shown you, the ones you tell me you applied to and your recent messages, "
    "so I can help you over time.\n"
    "- When you send a CV, I read it once to build your profile. I don't keep the file or its full text.\n"
    "- To write replies, your messages, profile and CV text are sent to an AI provider ({provider}; "
    "a backup service is only used if the main one is busy). "
    "Don't send ID numbers, bank details or passwords.\n"
    "- When I write a cold email, I open the startup's website (and the job listing) from my server to read "
    "about them. I never send anything to them: the email is yours to send.\n"
    "- Chat messages are deleted automatically after {days} days.\n"
    "- Send \"reset\" or \"forget me\" any time to delete everything I know about you."
)

def place_answer(answer: str) -> str:
    """'Ilorin, Nigeria, yes remote' -> 'Ilorin, Nigeria'. 'I'm in Lagos Nigeria' -> 'Lagos, Nigeria'."""
    text = re.sub(r"^\s*(?:i'?m|i am|i live|based)?\s*(?:in|at)?\s+", "", answer.strip(), flags=re.I)
    parts = [p.strip(" .!") for p in re.split(r"[,\n]", text)
             if p.strip(" .!") and not re.search(r"\b(?:remote|yes|no|not|open)\b", p, re.I)]
    if len(parts) == 1:  # "Lagos Nigeria": split off a country at the end
        words = parts[0].split()
        for n in (3, 2, 1):
            if len(words) > n and country_name(" ".join(words[-n:])):
                parts = [" ".join(words[:-n]), " ".join(words[-n:])]
                break
    return ", ".join(parts[:3])[:80]


NEGATION = re.compile(r"\b(no|not|nope|don't|dont|won't|rather not)\b")


def says_yes_to_remote(answer: str) -> bool:
    """'Ilorin, yes remote' -> True. 'Kano, no remote' or 'Lagos, not open to remote' -> False.
    Whole words only, so a place like Kano doesn't read as a no. When they mention remote work, only
    that part of the answer counts, so 'Nnewi, not far from Onitsha, yes remote' is a yes."""
    parts = [p for p in re.split(r"[,;\n]|\band\b|\bbut\b", answer.lower()) if p.strip()]
    about_remote = [p for p in parts if "remote" in p]
    if about_remote:
        return not any(NEGATION.search(p) for p in about_remote)
    return not NEGATION.search(answer.lower())


def provider_hosts() -> str:
    """Every AI service that may see users' messages: the main one and each backup."""
    hosts = []
    for provider in settings.llm_chain:
        host = re.sub(r"^https?://([^/]+).*$", r"\1", provider.base_url)
        if host and host not in hosts:
            hosts.append(host)
    if not hosts:
        return "your configured AI service"
    return hosts[0] if len(hosts) == 1 else ", ".join(hosts[:-1]) + " and " + hosts[-1]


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


def said_link(value: Any, said: str) -> str | None:
    """The link in value, but only if it is really in what the user wrote (their message or CV),
    so a link the model made up never gets saved as their portfolio."""
    given = find_urls(str(value or ""))
    if not given:
        return None
    wrote = {u.lower().rstrip("/") for u in find_urls(said or "")}
    return given[0] if given[0].lower().rstrip("/") in wrote else None


SLOW_DOWN = "You're sending messages faster than I can answer. Give me a minute, then send your message again."
DAILY_LIMIT_REACHED = ("That's all the messages I can answer for you today, so free AI limits last for everyone. "
                       "Talk tomorrow!")


class Alice:
    def __init__(self, db: DB, llm: LLM, jobs: JobSearch, research: Researcher | None = None):
        self.db = db
        self.llm = llm
        self.jobs = jobs
        self._research = research
        # One message per user at a time: two messages (or a message and the daily update) must not
        # both read the profile, wait on the AI, and then overwrite each other's changes.
        self._locks: dict[str, list] = {}  # user_key -> [lock, number of tasks using it]
        # Rate limits, kept in memory: they only need to hold back bursts and runaway use.
        self.per_minute = settings.rate_limit_per_minute
        self.per_day = settings.daily_message_limit
        self._recent: dict[str, deque] = {}
        self._today: dict[str, tuple[str, int]] = {}
        self._warned: dict[str, str] = {}

    @contextlib.asynccontextmanager
    async def _user_lock(self, key: str):
        entry = self._locks.setdefault(key, [asyncio.Lock(), 0])
        entry[1] += 1
        try:
            async with entry[0]:
                yield
        finally:
            entry[1] -= 1
            if entry[1] == 0:
                self._locks.pop(key, None)

    def _rate_limited(self, key: str, now: float) -> list[str] | None:
        """None if this message can be answered. Otherwise the reply to send instead (once per minute or
        per day; after that, an empty list, so a flood of messages doesn't get a flood of replies)."""
        if self.per_minute > 0:
            recent = self._recent.setdefault(key, deque())
            while recent and now - recent[0] >= 60:
                recent.popleft()
            if len(recent) >= self.per_minute:
                window = f"m{int(recent[0])}"
                if self._warned.get(key) == window:
                    return []
                self._warned[key] = window
                return [SLOW_DOWN]
        if self.per_day > 0:
            # the person's own day: their time zone, or the default one (Africa/Lagos) if they set none
            user = self.db.get_user(key) or {}
            day = dt.datetime.fromtimestamp(now, self._user_tz(user)).date().isoformat()
            seen_day, count = self._today.get(key, (day, 0))
            count = count if seen_day == day else 0
            if count >= self.per_day:
                if self._warned.get(key) == f"d{day}":
                    return []
                self._warned[key] = f"d{day}"
                return [DAILY_LIMIT_REACHED]
            self._today[key] = (day, count + 1)
        if self.per_minute > 0:
            self._recent[key].append(now)
        if len(self._recent) > 5000:  # forget people who haven't written in the last minute
            for k in [k for k, q in self._recent.items() if not q or now - q[-1] >= 60]:
                self._recent.pop(k, None)
        return None

    @property
    def research(self) -> Researcher:
        if self._research is None:
            self._research = Researcher()
        return self._research

    # ------------------------------------------------------------------ entry
    async def handle(self, channel: str, chat_id: str, text: str, now: float | None = None) -> list[str]:
        key = f"{channel}:{chat_id}"
        limited = self._rate_limited(key, now if now is not None else time.time())
        if limited is not None:
            return limited
        async with self._user_lock(key):
            return await self._handle(channel, chat_id, text, now)

    async def _handle(self, channel: str, chat_id: str, text: str, now: float | None = None) -> list[str]:
        user = self.db.get_or_create_user(channel, str(chat_id))
        key = user["user_key"]
        self.db.update_user(key, last_inbound_at=now if now is not None else dt.datetime.now().timestamp())
        text = (text or "").strip()
        if not text:
            return ["I can only read text for now. Type \"menu\" to see what I can do."]
        now_dt = dt.datetime.fromtimestamp(now, dt.timezone.utc) if now is not None else self._now()
        # A check-in that is due, worked out before this message can change it (a new search
        # replaces the job list that the question is about).
        pending = self.prepare_checkin(user, now_dt, in_chat=True)
        answered = None
        try:
            if user["state"] == "ready" and not FORGET_ME.match(text):
                answered = self._checkin_answer(user, text, now_dt)
            replies = answered if answered is not None else await self._route(user, text)
        except LLMError:
            log.exception("LLM failure")
            replies = ["Sorry, my AI brain is busy right now (free-tier limit). Please try again in a minute."]
        except Exception:
            log.exception("handler failure")
            replies = ["Sorry, something went wrong on my side. Please try again."]
        if self.db.get_user(key) is None:
            return replies  # the user just deleted their data: store nothing about this exchange
        if answered is None and pending and self.db.get_user(key)["state"] == "ready":
            replies.append(pending.text)  # something is due and they're here: ask now, not later
            self._mark_asked(key, pending)
        self.db.add_message(key, "user", text)
        for r in replies:
            self.db.add_message(key, "assistant", r)
        return replies

    async def handle_document(self, channel: str, chat_id: str, filename: str, data: bytes,
                              mime: str = "", now: float | None = None) -> list[str]:
        """A user sent a file. Treat it as a CV: read it, update the profile, regenerate it."""
        key = f"{channel}:{chat_id}"
        limited = self._rate_limited(key, now if now is not None else time.time())
        if limited is not None:
            return limited
        async with self._user_lock(key):
            return await self._handle_document(channel, chat_id, filename, data, mime, now)

    async def _handle_document(self, channel: str, chat_id: str, filename: str, data: bytes,
                               mime: str = "", now: float | None = None) -> list[str]:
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
        if structured.get("portfolio"):  # only a link that is really in their CV, never one the model wrote
            vetted = said_link(structured["portfolio"], text)
            if vetted:
                structured["portfolio"] = vetted
            else:
                structured.pop("portfolio")
        was_new = user["state"] in ("new", "onboarding")
        base = {} if was_new else {k: v for k, v in user["profile"].items() if k != "_raw"}
        if raw.get("name"):
            base["name"] = raw["name"]
        profile = merge_profile(base, structured)
        profile.pop("_raw", None)  # keep only the structured profile, never the CV text or file
        found = pick_portfolio(text)  # only a link that is really in their CV, never one the model wrote
        if found and not profile.get("portfolio"):
            profile["portfolio"] = found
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
            out.append(NEXT_STEPS)
        else:
            out.append("Send \"find\" to see opportunities that match your updated profile.")
        return out

    async def _route(self, user: dict[str, Any], text: str) -> list[str]:
        forget = FORGET_ME.match(text.strip())
        if forget:  # "forget me" is a plain-words way to say "reset"
            text = "reset " + (forget.group(1) or "")
        button = button_command(text)
        if button and user["state"] in ("ready", "awaiting_job", "awaiting_email", "awaiting_place", "practice"):
            if user["state"] == "practice":  # a tap on a button ends the practice session first
                ended = await self._end_practice(user)
                return ended + await self._route(self.db.get_user(user["user_key"]), button)
            if user["state"] != "ready":
                self.db.update_user(user["user_key"], state="ready", pending={})
                user = self.db.get_user(user["user_key"])
            text = button
        cmd, arg = (re.split(r"\s+", text.lstrip("/"), maxsplit=1) + [""])[:2]  # "find\nmore" too
        cmd = cmd.lower().split("@")[0]  # Telegram adds @botname in groups
        arg = arg.strip()
        key = user["user_key"]

        if cmd in ("start", "restart") and user["state"] == "onboarding" and user["profile"].get("name"):
            return self._resume_onboarding(user)  # they already told me their name: don't ask again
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
            if text.startswith("/") and cmd in SLASH_COMMANDS:
                # A slash command is never an interview answer: end the practice, then run the command.
                ended = await self._end_practice(user)
                return ended + await self._route(self.db.get_user(key), text)
            return await self._practice_turn(user, text)
        if user["state"] == "awaiting_email":
            if cmd in ("menu", "help", "cancel", "stop"):
                self.db.update_user(key, state="ready", pending={})
                return ["Okay, I've left that email. " + MENU]
            return await self._email_answer(user, text)
        if user["state"] == "awaiting_place":
            self.db.update_user(key, state="ready", pending={})
            if cmd in ("menu", "help", "cancel", "stop"):
                return ["Okay. " + MENU]
            return [await self._place_answer(user, text)]
        if user["state"] == "awaiting_job":
            self.db.update_user(key, state="ready")
            if cmd not in ("menu", "help", "cancel"):
                return await self._proposal(user, job_text=text)

        if cmd in ("start", "hi", "hello", "hey") and not arg:
            return [self._greeting(user)]
        if cmd in ("menu", "help", "start", "hi", "hello", "cancel"):
            return [MENU] if cmd != "cancel" else ["Okay, cancelled. " + MENU]
        if cmd == "profile":
            if arg.lower() in ("new", "redo", "regenerate", "refresh") or not user["generated_profile"]:
                return [await self._generate_profile(user)]
            return [user["generated_profile"] + "\n\n(Send \"profile redo\" for a fresh version, or \"update ...\" to add something.)"]
        if cmd in ("update", "remember", "add"):
            return await self._update(user, arg)
        if cmd == "more" and not arg:
            return await self._route(user, "find more")
        if cmd in ("find", "jobs", "search", "opportunities"):
            more = re.fullmatch(r"(?:more|next)(?:\s+jobs?)?", arg, re.I) is not None
            count = re.match(r"(\d{1,2})\b\s*(?:jobs?\b)?\s*(.*)", arg, re.I)
            n = 5
            if more:
                arg = (user.get("followups") or {}).get("last_query", "")
            elif count:
                n, arg = max(1, min(int(count.group(1)), 10)), count.group(2)
            self._set_followup(key, "last_query", arg)
            note = "" if more else self._unapplied_note(user)  # worked out before this search replaces the last list
            found = await self._find(user, arg, exclude_seen=more, n=n)
            return [f"{note}\n\n{found}" if note else found]
        if cmd in ("proposal", "cover", "apply"):
            return await self._proposal_command(user, arg)
        if cmd in ("email", "cold", "coldemail", "mail"):
            return await self._email_command(user, re.sub(r"^e-?mail\b\s*", "", arg, flags=re.I) if cmd == "cold" else arg)
        if cmd == "portfolio":
            return [self._portfolio_command(user, arg)]
        if cmd == "no" and arg.lower() == "portfolio":
            return [self._portfolio_command(user, "none")]
        if cmd in ("applied", "applications"):
            return [self._applied_command(user, arg)]
        if cmd == "daily":
            return [self._set_daily(user, arg)]
        if cmd in ("timezone", "tz"):
            return [self._set_timezone(user, arg)]
        if cmd == "practice":
            return await self._start_practice(user, arg)
        if LAST_LIST_RE.search(text):
            return [self._last_list(user)]
        return await self._agent(user, text)

    def _last_list(self, user: dict[str, Any]) -> str:
        jobs = [Job.from_dict(j) for j in user["last_results"]]
        if not jobs:
            return "I haven't shown you any jobs yet. Send \"find\" to see jobs that match you."
        country = place_of(user["profile"])[1]
        body = "\n\n".join(format_job(i + 1, j, country) for i, j in enumerate(jobs))
        return f"Here are the last jobs I showed you:\n\n{body}\n\n{WRITE_TO_JOB}"

    # ------------------------------------------------------------- onboarding
    def _start_onboarding(self, user: dict[str, Any]) -> list[str]:
        self.db.update_user(user["user_key"], state="onboarding", onboarding_step=0, profile={})
        return [ONBOARDING[0][1]]

    def _resume_onboarding(self, user: dict[str, Any]) -> list[str]:
        if not good_name(user["profile"].get("name") or ""):
            return self._start_onboarding(user)  # a command or link was saved as their name: ask again
        name = user["profile"].get("name") or "there"
        step = max(1, min(user["onboarding_step"], len(ONBOARDING) - 1))
        question = ONBOARDING[step][1].format(name=name)
        question = re.sub(r"^(Nice to meet you, [^!]*! |Last one: )", "", question)
        return [f"Hi {name}, welcome back! Let's pick up where we left off.\n\n" + question[0].upper() + question[1:]]

    def wants_buttons(self, channel: str, chat_id: str) -> bool | None:
        """True: show the main buttons. False: hide them (setting up or mid-conversation). None: no user yet."""
        user = self.db.get_user(f"{channel}:{chat_id}")
        if not user:
            return None
        return user["state"] == "ready"

    def _greeting(self, user: dict[str, Any]) -> str:
        name = (user["profile"].get("name") or "").split(" ")[0]
        hello = f"Hi {name}!" if name else "Hi!"
        if user["channel"] == "telegram":
            return f"{hello} What can I help you with today?\n\nTap a button below, or just tell me what you need."
        return (f"{hello} What can I help you with today?\n\n"
                "- \"find\": jobs that match you\n"
                "- \"profile\": your tailored profile\n"
                "- \"practice interview\": a mock interview\n"
                "- \"daily 08:00\": new matches every morning\n\n"
                "Or just tell me what you need. Send \"help\" to see everything.")

    async def _onboarding_answer(self, user: dict[str, Any], text: str) -> list[str]:
        step = user["onboarding_step"]
        profile = dict(user["profile"])
        raw = dict(profile.get("_raw", {}))
        field = ONBOARDING[step][0]
        retry = self._onboarding_retry(field, text, profile, raw)
        if retry:
            self.db.update_user(user["user_key"], profile=profile)  # keeps that I already asked for more
            return [retry]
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
            NEXT_STEPS,
        ]

    def _onboarding_retry(self, field: str, text: str, profile: dict[str, Any], raw: dict[str, Any]) -> str:
        """A reply that doesn't answer the setup question: say why and ask again, keeping what I have."""
        name = profile.get("name") or "there"
        if text.startswith("/") or button_command(text):
            if field == "name":
                return "Let's finish setting you up first, it takes a minute. What's your name?"
            return "Let's finish setting you up first, it takes a minute.\n\n" + re.sub(
                r"^Nice to meet you, [^!]*! ", "", ONBOARDING[[f for f, _ in ONBOARDING].index(field)][1].format(name=name))
        if field == "name" and not good_name(text):
            return "What should I call you? Just your name, e.g. \"Ada\"."
        if field == "intro":
            links = re.findall(r"https?://\S+", text)
            words = re.sub(r"https?://\S+", " ", text).split()
            if links and len(words) < 6:
                return ("I can't open links, so I can't read that. Send your CV as a PDF or Word file, "
                        "or paste the text of it here.")
            if len(words) < 6 and not raw.get("_asked_more"):
                raw["_asked_more"] = True
                profile["_raw"] = raw
                return (f"Tell me a bit more, {name}, so I can find the right jobs: what you studied or "
                        "trained in, your skills, and the kind of work you want. Or send your CV as a PDF or Word file.")
        return ""

    async def _extract_profile(self, raw: dict[str, str]) -> dict[str, Any]:
        intro = raw.get("intro", "")
        fallback = {
            "background": intro[:300],
            "skills": split_list(intro)[:10],
            "location": place_answer(raw.get("location", "")),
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
        data = {k: v for k, v in data.items() if k in PROFILE_KEYS and k != "portfolio"}
        # The model's lists replace my rough word lists, but what they told me directly (where they are,
        # whether they'd work remotely) stays unless the model has something better.
        base = fallback if not data.get("skills") else {k: v for k, v in fallback.items() if k not in LIST_KEYS}
        out = merge_profile(base, data)
        found = pick_portfolio(intro)
        if found:
            out["portfolio"] = found
        return out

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
        if remember.get("portfolio"):
            vetted = said_link(remember["portfolio"], text)
            if vetted:
                remember["portfolio"] = vetted
            else:
                remember.pop("portfolio")  # only a link the user really wrote
        if not any(v not in (None, "", []) for v in remember.values()):
            remember = {"notes_add": [text]}
        profile = merge_profile(user["profile"], remember)
        self.db.update_user(user["user_key"], profile=profile)
        return ["Got it, I'll remember that. Send \"profile redo\" if you'd like your profile rewritten with it."]

    # ------------------------------------------------------------ opportunities
    async def _find(self, user: dict[str, Any], query: str = "", *, exclude_seen: bool = False,
                    n: int = 5, asked: bool = False) -> str:
        named_city, named_country, rest = place_in_query(query, user["profile"])
        if (named_city or named_country) and remote_wanted({}, rest) is not True:
            # "data jobs in Ibadan": search near that place this time, without changing their profile.
            user = dict(user)
            user["profile"] = {**user["profile"], "location": ", ".join(x for x in (named_city, named_country) if x)}
            query = f"{rest} local".strip()
            asked = True  # they just said where
        local = remote_wanted(user["profile"], query) is False
        city, country = place_of(user["profile"])
        if local and not country and not asked:
            # "Near me" means nothing until I know where they are, so ask before searching.
            self.db.update_user(user["user_key"], state="awaiting_place",
                                pending={"kind": "local", "query": query, "city": city})
            if city:
                return (f"Which country is {city} in? I'll look for on-site and hybrid jobs near you there.")
            return ("Which city and country are you in? I'll look for on-site and hybrid jobs near you there, "
                    "e.g. \"Ilorin, Nigeria\".")
        jobs = await self.find_jobs(user, query, exclude_seen=exclude_seen, n=n)
        place = ", ".join(x for x in (city, country) if x) or "your area"
        if not jobs and local:
            return (f"I couldn't find on-site or hybrid jobs in {place} for that right now. Most of my sources "
                    "list remote jobs, so send \"find remote\" plus a role to see those, or try again tomorrow.")
        if not jobs and exclude_seen:
            return ("That's all the new matches I have for you right now; you've seen the best ones. "
                    "Try \"find\" with other words, e.g. \"find "
                    + ((user["profile"].get("desired_roles") or user["profile"].get("search_keywords")
                       or ["remote customer support"])[0]).lower()
                    + "\", or check again tomorrow.")
        if not jobs:
            return ("I couldn't find matching opportunities right now. Try different words, e.g. "
                    "\"find remote customer support\", or check again later.")
        what = strip_place_words(query)
        if local:
            head = (f"Here are {len(jobs)} on-site and hybrid jobs" if len(jobs) > 1 else "Here's 1 on-site or hybrid job") + f" near you in {place}" + (f" for \"{what}\"" if what else "") + ":"
        else:
            head = (f"Here are {len(jobs)} opportunities that match you" if len(jobs) > 1 else "Here's 1 opportunity that matches you") + (f" for \"{what}\"" if what else "") + ":"
        body = "\n\n".join(format_job(i + 1, j, country) for i, j in enumerate(jobs))
        return f"{head}\n\n{body}\n\n{WRITE_TO_JOB} Send \"find more\" for more, or \"find 10\" for a longer list.\n\n{NOT_VERIFIED}"

    async def _place_answer(self, user: dict[str, Any], text: str) -> str:
        """They told me where they are after asking for jobs near them: save it, then search."""
        pending = user.get("pending") or {}
        place = place_answer(text)
        if pending.get("city") and place and "," not in place and country_name(place):
            place = f"{pending['city']}, {country_name(place)}"  # "Nigeria" answers "which country is Ilorin in?"
        profile = merge_profile(user["profile"], {"location": place}) if place else user["profile"]
        self.db.update_user(user["user_key"], profile=profile)
        user = self.db.get_user(user["user_key"])
        # Ask once: if the country still isn't clear, search with what I have.
        return await self._find(user, pending.get("query") or "local", asked=True)

    async def find_jobs(self, user: dict[str, Any], query: str = "", *, exclude_seen: bool = False,
                        n: int = 5, record: bool = True) -> list[Job]:
        candidates = await self.jobs.candidates(user["profile"], query)
        if exclude_seen:
            seen = self.db.seen_job_ids(user["user_key"])
            candidates = [j for j in candidates if j.id not in seen]
        picked = await rank_jobs(self.llm, user["profile"], candidates, n=n, query=query)
        if picked and record:
            self._record_shown(user, picked)
        return picked

    def _record_shown(self, user: dict[str, Any], jobs: list[Job], now: dt.datetime | None = None) -> None:
        if self.db.get_user(user["user_key"]) is None:
            return
        self.db.update_user(user["user_key"], last_results=[j.to_dict() for j in jobs])
        self.db.mark_jobs_seen(user["user_key"], [j.id for j in jobs])
        now = now or self._now()
        self._set_followup(user["user_key"], "jobs", {
            "list": [{"id": j.id, "title": j.title, "company": j.company, "url": j.url} for j in jobs],
            "at": now.timestamp(), "day": now.astimezone(self._user_tz(user)).date().isoformat()})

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
            label = f"{job.title} at {job.company}"
            about = {"id": job.id, "title": job.title, "company": job.company, "url": job.url}
        else:
            header, footer = "Here's your proposal:\n\n", ""
            label, about = "the job you sent me", None
        portfolio = user["profile"].get("portfolio") or None
        text = await self._write(prompts.PROPOSAL, (
            f"USER PROFILE:\n{profile_brief(user['profile'])}\n\n{self._portfolio_line(user, email=False)}\n\n"
            f"OPPORTUNITY:\n{job_text}"), portfolio=portfolio, allowed=[about["url"] if about else ""])
        self._followup_action(user, {"kind": "proposal", "label": label, "job": about})
        return [header + text + footer]

    # ------------------------------------------------- writing rules (emails and proposals)
    def _portfolio_line(self, user: dict[str, Any], email: bool) -> str:
        profile = user["profile"]
        if profile.get("portfolio"):
            return f"PORTFOLIO: {profile['portfolio']}"
        if profile.get("portfolio_declined") or email:
            return "PORTFOLIO: none (say my CV is attached)"
        return "PORTFOLIO: not known (don't mention a portfolio or any link)"

    async def _write(self, system: str, content: str, *, portfolio: str | None, allowed: list[str],
                     known_text: str = "") -> str:
        """Write, then enforce the user's rules in code: no Nigeria, no dashes, no made-up links,
        portfolio included."""
        messages = [{"role": "system", "content": system}, {"role": "user", "content": content}]
        text = await self.llm.chat(messages, temperature=0.6, max_tokens=800)
        if mentions_banned(text):
            text = await self.llm.chat(messages + [
                {"role": "assistant", "content": text},
                {"role": "user", "content": "Rewrite it without mentioning Nigeria or Nigerian anywhere "
                                            "(describe a school or employer instead of naming it). Keep the rest."},
            ], temperature=0.4, max_tokens=800)
        if mentions_banned(text):
            text = drop_banned_sentences(text)
        text = fix_dashes(text)
        text = strip_unknown_links(text, [portfolio or "", *allowed], known_text)
        return ensure_portfolio(text, portfolio).strip()

    def _portfolio_command(self, user: dict[str, Any], arg: str) -> str:
        profile = dict(user["profile"])
        if arg.lower() in ("none", "no", "remove", "delete", "off"):
            profile.pop("portfolio", None)
            profile["portfolio_declined"] = True
            self.db.update_user(user["user_key"], profile=profile)
            return "Okay, no portfolio link. In emails I'll say your CV is attached instead."
        urls = find_urls(arg)
        if urls:
            profile["portfolio"] = urls[0]
            profile.pop("portfolio_declined", None)
            self.db.update_user(user["user_key"], profile=profile)
            return f"Saved. I'll put {urls[0]} in your emails and proposals."
        if profile.get("portfolio"):
            return f"Your portfolio link is {profile['portfolio']}. Send \"portfolio\" with a new link to change it."
        return "Send \"portfolio\" with your link, e.g. \"portfolio github.com/yourname\" or a Behance or personal site."

    # ------------------------------------------------------------ cold emails
    async def _email_command(self, user: dict[str, Any], arg: str) -> list[str]:
        arg = arg.strip()
        m = re.match(r"(\d+)\b\s*(.*)", arg, re.S)
        job, rest = None, arg
        if m:
            results = user["last_results"]
            n = int(m.group(1))
            if not 1 <= n <= len(results):
                return [f"I don't have a job {n} from your last search. Send \"find\" first, or \"email\" with "
                        "the startup's website, e.g. \"email acme.com\"."]
            job, rest = results[n - 1], m.group(2)
        urls = [u for u in find_urls(rest)]
        site = urls[0] if urls else None
        job_text = rest if len(rest) > 40 else ""
        if not (job or site or job_text):
            return ["Which startup should I write to? Send \"email 1\" for job 1 in the last list of jobs I sent you, or \"email\" "
                    "with their website, e.g. \"email acme.com\". I'll read their site before I write."]
        pending = {"kind": "email", "job": job, "job_text": job_text, "site": site}
        return await self._email_next(user, pending)

    async def _email_next(self, user: dict[str, Any], pending: dict[str, Any]) -> list[str]:
        key = user["user_key"]
        if not pending.get("site") and not pending.get("site_skipped") and pending.get("job") \
                and not pending.get("site_looked"):
            pending["site_looked"] = True
            try:
                found = await self.research.find_site(pending["job"])
            except Exception:  # finding the site is a bonus; asking is the fallback
                found = None
            if found:
                pending["site"], pending["site_found"] = found, True
        if not pending.get("site") and not pending.get("site_skipped"):
            company = (pending.get("job") or {}).get("company") or "the startup"
            self.db.update_user(key, state="awaiting_email", pending={**pending, "need": "site"})
            return [f"Before I write to {company}, I want to read about them. What's their website? "
                    "Send the link (like acme.com), or send \"skip\" and I'll work from the job listing only."]
        profile = user["profile"]
        if not profile.get("portfolio") and not profile.get("portfolio_declined"):
            self.db.update_user(key, state="awaiting_email", pending={**pending, "need": "portfolio"})
            return ["Which link should I include so they can see your work (portfolio, GitHub, Behance, Dribbble or "
                    "your own site)? Send it, or send \"no portfolio\" and I'll say your CV is attached instead."]
        self.db.update_user(key, state="ready", pending={})
        return await self._write_email(self.db.get_user(key), pending)

    async def _email_answer(self, user: dict[str, Any], text: str) -> list[str]:
        pending = dict(user.get("pending") or {})
        need = pending.get("need")
        low = text.lower().strip(" .!")
        skip = low in ("skip", "no", "none", "nope", "no website", "i don't know", "i dont know", "dont know",
                       "don't know", "not sure", "no portfolio", "no link")
        urls = find_urls(text)
        if need == "site":
            if urls:
                pending["site"] = urls[0]
            elif skip:
                pending["site_skipped"] = True
            else:
                return ["Send their website (like acme.com), or \"skip\" to write from the job listing only. "
                        "(\"cancel\" stops.)"]
        elif need == "portfolio":
            profile = dict(user["profile"])
            if urls:
                profile["portfolio"] = urls[0]
                profile.pop("portfolio_declined", None)
            elif skip:
                profile["portfolio_declined"] = True
            else:
                return ["Send the link to your work, or \"no portfolio\". (\"cancel\" stops.)"]
            self.db.update_user(user["user_key"], profile=profile)
        if not (pending.get("job") or pending.get("job_text") or pending.get("site")):
            self.db.update_user(user["user_key"], state="ready", pending={})
            return ["Without their website or a job listing I'd have nothing real to say about them. Send "
                    "\"email\" with their website, or paste the job after \"email\"."]
        pending.pop("need", None)
        return await self._email_next(self.db.get_user(user["user_key"]), pending)

    async def _write_email(self, user: dict[str, Any], pending: dict[str, Any]) -> list[str]:
        job = pending.get("job")
        site = pending.get("site")
        listing = job.get("url") if job else None
        found = await self.research.research(site, listing)
        about_job = ""
        if job:
            about_job = (f"JOB LISTING (from {job.get('source', 'a job board')}):\nTitle: {job['title']}\n"
                         f"Company: {job['company']}\nLocation: {job.get('location', '')}\n"
                         f"Details: {(job.get('description') or '')[:2000]}")
        elif pending.get("job_text"):
            about_job = f"JOB OR NOTES THE USER PASTED:\n{pending['job_text'][:2500]}"
        company = (job or {}).get("company") or (short_url(site) if site else "the startup")
        if not found.pages and not about_job:
            return [f"I couldn't open {short_url(site)} from here, so I have nothing real to say about them yet, and I "
                    "won't make it up. Check the address, or send \"email\" with a few lines about what they do."]
        research = found.text or "(I couldn't read their website.)"
        portfolio = user["profile"].get("portfolio") or None
        brief = await self._research_brief(user, company, research, about_job)
        text = await self._write(prompts.COLD_EMAIL, (
            f"USER PROFILE:\n{profile_brief(user['profile'])}\n\n{self._portfolio_line(user, email=True)}\n\n"
            f"STARTUP: {company}\n\nRESEARCH BRIEF:\n{brief_for_writer(brief)}\n\n"
            f"COMPANY RESEARCH:\n{research}\n\n{about_job}"),
            portfolio=portfolio, allowed=[], known_text=research + about_job)
        out = []
        summary = brief_for_user(brief, company, len(found.site_pages))
        if summary:
            out.append(summary)
        notes = []
        if pending.get("site_found") and found.site_pages:
            notes.append(f"I found their website from the job listing: {short_url(site)}. If that's the wrong "
                         "company, send \"email\" with the right site.")
        if found.pages:
            notes.append(f"I read: {found.read_list()}. Check anything specific I mention before you send it.")
        if found.failed:
            notes.append(f"I couldn't open {', '.join(short_url(u) for u in found.failed)}, so this is based on "
                         "the job listing only. Check the facts before you send it.")
        elif not site:
            notes.append("I didn't have their website, so this is based on the job listing only.")
        if job:
            notes.append(f"Job link: {job['url']}")
        about = ({"id": job.get("id"), "title": job["title"], "company": job["company"], "url": job["url"]}
                 if job else None)
        self._followup_action(user, {"kind": "proposal", "what": "email to", "label": company, "job": about})
        return out + [f"Your cold email to {company}:\n\n{text}", "\n".join(notes)]

    async def _research_brief(self, user: dict[str, Any], company: str, research: str,
                              about_job: str) -> dict[str, Any]:
        """Study what Alice read about the startup and match it to the user's CV. Empty if it fails."""
        try:
            data = await self.llm.chat_json([
                {"role": "system", "content": prompts.RESEARCH_BRIEF},
                {"role": "user", "content": f"USER PROFILE:\n{profile_brief(user['profile'])}\n\nSTARTUP: {company}"
                                            f"\n\nCOMPANY RESEARCH:\n{research}\n\n{about_job}"},
            ], temperature=0.2, max_tokens=900)
        except LLMError:
            return {}
        return clean_brief(data, research + "\n" + about_job)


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
        if not arg.strip():
            if user.get("daily_time"):
                tz = user.get("timezone") or settings.default_timezone
                return (f"Your daily update comes at {user['daily_time']} ({tz}). Send \"daily 07:00\" to change "
                        "the time, or \"daily off\" to stop it.")
            return ("I can send you new matching jobs every morning. Send \"daily 08:00\" to start, "
                    "with any time you like.")
        t = parse_time(arg)
        if not t:
            return "Tell me a time, e.g. \"daily 08:00\" or \"daily 7:30pm\"."
        tz = user.get("timezone") or settings.default_timezone
        local = self._now().astimezone(self._user_tz({**user, "timezone": tz}))
        fields: dict[str, Any] = {"daily_time": t, "timezone": tz}
        starts = ""
        if local.strftime("%H:%M") >= t and user.get("last_daily_date") != local.date().isoformat():
            # That time has already passed today: start tomorrow rather than sending one right now.
            fields["last_daily_date"] = local.date().isoformat()
            starts = " The first one comes tomorrow."
        self.db.update_user(user["user_key"], **fields)
        msg = f"Done. Every day at {t} ({tz}) I'll send you new opportunities that match you.{starts}"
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
        checkin = self.prepare_checkin(user, now or self._now(), in_digest=True)
        if checkin:
            parts.append("First, a quick check-in.\n" + checkin.text)
            if jobs:
                parts.append("Today's new matches:")
        if jobs:
            parts.append("\n\n".join(format_job(i + 1, j, place_of(user["profile"])[1]) for i, j in enumerate(jobs)))
            parts.append(WRITE_TO_JOB + "\n\n" + NOT_VERIFIED)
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
        return Digest(text="\n\n".join(parts), jobs=jobs, day=local.date().isoformat(),
                      at=(now or self._now()).timestamp(), checkin=checkin)

    def confirm_digest(self, user: dict[str, Any], digest: "Digest") -> None:
        """The digest reached the user: record the day, the jobs shown and the message."""
        if self.db.get_user(user["user_key"]) is None:
            return  # they deleted their data while it was on its way: record nothing
        self.db.update_user(user["user_key"], last_daily_date=digest.day)
        if digest.checkin:  # before recording today's jobs, which become tomorrow's question
            self._mark_asked(user["user_key"], digest.checkin)
        if digest.jobs:
            self._record_shown(user, digest.jobs, dt.datetime.fromtimestamp(digest.at, dt.timezone.utc)
                               if digest.at else None)
        self.db.add_message(user["user_key"], "assistant", digest.text)

    def skip_digest_today(self, user: dict[str, Any], day: str) -> None:
        self.db.update_user(user["user_key"], last_daily_date=day)

    # --------------------------------------------------------------- follow-ups
    def _now(self) -> dt.datetime:
        return dt.datetime.now(dt.timezone.utc)

    def _set_followup(self, user_key: str, part: str, value: dict[str, Any] | None) -> None:
        user = self.db.get_user(user_key)
        if not user:
            return
        followups = dict(user.get("followups") or {})
        if value is None:
            followups.pop(part, None)
        else:
            followups[part] = value
        self.db.update_user(user_key, followups=followups)

    def _followup_action(self, user: dict[str, Any], action: dict[str, Any]) -> None:
        """Remember the last thing Alice did, to ask how it went a few hours later (or next morning)."""
        now = self._now()
        local = (now + FOLLOWUP_AFTER).astimezone(self._user_tz(user))
        if local.hour < DAY_START:
            local = local.replace(hour=DAY_START, minute=0, second=0, microsecond=0)
        elif local.hour >= DAY_END:
            local = (local + dt.timedelta(days=1)).replace(hour=DAY_START, minute=0, second=0, microsecond=0)
        self._set_followup(user["user_key"], "action", {**action, "at": now.timestamp(), "due": local.timestamp()})

    def _due_followups(self, user: dict[str, Any], now: dt.datetime) -> dict[str, dict[str, Any]]:
        followups = user.get("followups") or {}
        today = now.astimezone(self._user_tz(user)).date().isoformat()
        cutoff = (now - FOLLOWUP_EXPIRES).timestamp()
        applied = {a["job_id"] for a in self.db.applications(user["user_key"])}
        due: dict[str, dict[str, Any]] = {}
        action = followups.get("action")
        if action and action.get("at", 0) >= cutoff and now.timestamp() >= action.get("due", 0):
            due["action"] = action
        jobs = followups.get("jobs")
        if jobs and jobs.get("at", 0) >= cutoff and jobs.get("day", today) < today:
            skip = applied | {((action or {}).get("job") or {}).get("id")} if "action" in due else applied
            items = [j for j in jobs.get("list", []) if j.get("id") not in skip]
            if items:
                due["jobs"] = {**jobs, "list": items}
        return due

    def _digest_is_near(self, user: dict[str, Any], now: dt.datetime) -> bool:
        """True when today's daily update is about to go, or went out a short while ago."""
        if not user.get("daily_time"):
            return False
        local = now.astimezone(self._user_tz(user))
        hour, minute = map(int, user["daily_time"].split(":"))
        at = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if user.get("last_daily_date") == local.date().isoformat():
            return local - at < dt.timedelta(hours=2)
        return at - local < NEAR_DIGEST

    def prepare_checkin(self, user: dict[str, Any] | None, now: dt.datetime, *, in_chat: bool = False,
                        in_digest: bool = False) -> Checkin | None:
        """The check-in question that is due now, or None. One check-in a day at most.

        Standalone check-ins (sent by the scheduler) only go out between 09:00 and 21:00, never while
        the user is mid-conversation, and never near their daily update, which carries the question
        instead. Users with daily updates get the "did you apply?" question in the update itself.
        """
        if not user or user.get("state") != "ready":
            return None
        local = now.astimezone(self._user_tz(user))
        today = local.date().isoformat()
        if user.get("last_checkin_date") == today:
            return None
        due = self._due_followups(user, now)
        if user.get("daily_time") and not in_digest and user.get("last_daily_date") != today:
            due.pop("jobs", None)  # today's update will ask
        if not in_chat and not in_digest:
            if not DAY_START <= local.hour < DAY_END:
                return None
            last_in = user.get("last_inbound_at") or 0
            if now.timestamp() - last_in < ACTIVE_GAP.total_seconds():
                return None
            if self._digest_is_near(user, now):
                return None
            due.pop("jobs", None) if user.get("daily_time") else None
        if not due:
            return None
        lines, asked = [], {"at": now.timestamp(), "standalone": not in_digest}
        action = due.get("action")
        if action and action.get("kind") == "proposal":
            lines.append(f"How did it go with your {action.get('what', 'proposal for')} {action['label']}? "
                         "Reply \"sent\" if you sent it, or \"not yet\".")
            asked["proposal"] = action
        elif action:
            lines.append(f"How are you feeling after your {action['label']}? If the real conversation is "
                         f"coming up, send \"practice {action.get('practice_type', 'interview')}\" for another round.")
        jobs = due.get("jobs")
        if jobs:
            yesterday = (local.date() - dt.timedelta(days=1)).isoformat()
            when = "yesterday" if jobs["day"] == yesterday else \
                "on " + dt.date.fromisoformat(jobs["day"]).strftime("%a %d %b")
            listing = "\n".join(f"{i}. {j['title']} at {j['company']}" for i, j in enumerate(jobs["list"], 1))
            lines.append(f"Did you apply to any of the jobs I sent you {when}?\n{listing}\n"
                         "Reply \"applied 1\" (or \"applied 1 3\"), or \"none\".")
            asked["jobs"] = jobs["list"]
        text = "\n\n".join(lines)
        if not in_chat and not in_digest:
            text = f"Hi {(user['profile'].get('name') or 'there').split()[0]}, quick check-in.\n\n" + text
        asked["text"] = text
        return Checkin(text=text, due={part: f.get("at", 0) for part, f in due.items()}, asked=asked, day=today)

    def _mark_asked(self, user_key: str, checkin: Checkin) -> None:
        user = self.db.get_user(user_key)
        if not user:
            return
        followups = dict(user.get("followups") or {})
        for part, at in checkin.due.items():
            if (followups.get(part) or {}).get("at") == at:  # not replaced since, e.g. by a new search
                followups.pop(part, None)
        if checkin.asked.get("proposal") or checkin.asked.get("jobs"):
            followups["asked"] = checkin.asked
        else:
            followups.pop("asked", None)
        self.db.update_user(user_key, followups=followups, last_checkin_date=checkin.day)

    def confirm_checkin(self, user: dict[str, Any], checkin: Checkin) -> None:
        """A standalone check-in reached the user."""
        if self.db.get_user(user["user_key"]) is None:
            return
        self._mark_asked(user["user_key"], checkin)
        self.db.add_message(user["user_key"], "assistant", checkin.text)

    def skip_checkin_today(self, user: dict[str, Any], day: str) -> None:
        self.db.update_user(user["user_key"], last_checkin_date=day)

    def _checkin_answer(self, user: dict[str, Any], text: str, now: dt.datetime) -> list[str] | None:
        """Read a reply to Alice's last check-in question. None if the message isn't an answer."""
        followups = dict(user.get("followups") or {})
        asked = dict(followups.get("asked") or {})
        if not asked or now.timestamp() - asked.get("at", 0) > ANSWER_WINDOW.total_seconds():
            return None
        t = re.sub(r"\s+", " ", text.lower()).strip(" .!?")
        key = user["user_key"]
        proposal, jobs = asked.get("proposal"), asked.get("jobs")

        def save(reply: str) -> list[str]:
            if not (asked.get("proposal") or asked.get("jobs")):
                followups.pop("asked", None)
            else:
                followups["asked"] = asked
            self.db.update_user(key, followups=followups)
            return [reply]

        if proposal and not re.search(r"\d", t):
            if t in SENT_WORDS:
                if proposal.get("job"):
                    self.db.add_application(key, proposal["job"], now.timestamp())
                asked.pop("proposal")
                return save("Well done for sending it! I've noted it. If they reply, tell me and I'll help you "
                            "get ready for the next step.")
            if t in NOT_YET_WORDS and not (jobs and t in ("none", "none of them")):
                asked.pop("proposal")
                return save("No rush. If something in the proposal doesn't feel right, tell me what to change "
                            "and I'll rewrite it.")
        if jobs:
            m = APPLIED_RE.fullmatch(t)
            picks = m.group(1).strip() if m else None
            if picks is None and asked.get("standalone") and NUMBERS_RE.fullmatch(t):
                picks = t  # a bare "1 3" right after a check-in message
            if picks is not None:
                if picks.startswith("all"):
                    chosen = list(jobs)
                else:
                    nums = [int(n) for n in re.findall(r"\d+", picks)]
                    chosen = [jobs[n - 1] for n in dict.fromkeys(nums) if 1 <= n <= len(jobs)]
                    if not nums:
                        return ["Nice! Which ones? Reply with their numbers, like \"applied 1 3\"."]
                    if not chosen:
                        return [f"I only listed {len(jobs)} job{'s' if len(jobs) > 1 else ''}. "
                                "Reply with their numbers, like \"applied 1\"."]
                for job in chosen:
                    self.db.add_application(key, job, now.timestamp())
                asked.pop("jobs")
                names = " and ".join(f"{j['title']} at {j['company']}" for j in chosen)
                return save(f"Nice one! I've noted that you applied to {names}. Good luck! Tell me if you hear "
                            "back and I'll help you prepare.")
            if t in NONE_WORDS:
                asked.pop("jobs")
                return save("No problem. When one catches your eye, send \"find\" to see your matches and "
                            "\"proposal\" with its number, and I'll write the application with you.")
        return None

    def _unapplied_note(self, user: dict[str, Any]) -> str:
        """Before a new search: the jobs shown last time that they haven't said they applied to.
        They stay reachable as "applied old 1" after the new search replaces the list."""
        last = user.get("last_results") or []
        if not last:
            return ""
        done = {a["job_id"] for a in self.db.applications(user["user_key"])}
        left = [j for j in last if j.get("id") not in done]
        if not left:
            self._set_followup(user["user_key"], "prev_jobs", None)
            return ""
        self._set_followup(user["user_key"], "prev_jobs", {"list": left})
        lines = "\n".join(f"{i}. {j['title']} at {j['company']}" for i, j in enumerate(left, 1))
        return (f"From my last list, I don't have these marked as applied:\n{lines}\n"
                "If you applied to any, send \"applied old 1\" (its number from this short list) and I'll note it.")

    def _applied_command(self, user: dict[str, Any], arg: str) -> str:
        nums = [int(n) for n in re.findall(r"\d+", arg)]
        old = re.match(r"(?:old|earlier|previous|last)\b", arg.strip(), re.I) is not None
        if nums:
            results = ((user.get("followups") or {}).get("prev_jobs") or {}).get("list", []) if old else user["last_results"]
            chosen = [results[n - 1] for n in dict.fromkeys(nums) if 1 <= n <= len(results)]
            if not chosen:
                return "I don't have that job in your last search. Send \"find\" first, then \"applied\" with its number."
            for job in chosen:
                self.db.add_application(user["user_key"], job, self._now().timestamp())
            return "Noted, good luck! " + " and ".join(f"{j['title']} at {j['company']}" for j in chosen) + \
                " added to your applications. Send \"applied\" to see them all."
        apps = self.db.applications(user["user_key"])
        if not apps:
            return ("You haven't told me about any applications yet. After you apply to a job from my list, "
                    "send \"applied\" with its number, like \"applied 1\".")
        tz = self._user_tz(user)
        lines = [f"- {a['title']} at {a['company']} "
                 f"({dt.datetime.fromtimestamp(a['applied_at'], tz).strftime('%a %d %b')})" for a in apps[:20]]
        return "Jobs you've told me you applied to:\n" + "\n".join(lines)

    # ---------------------------------------------------------------- practice
    async def _start_practice(self, user: dict[str, Any], arg: str) -> list[str]:
        kind = (arg.split() or ["interview"])[0].lower()
        if kind not in prompts.PRACTICE_TYPES:
            return ["Which kind? \"practice interview\", \"practice client\", \"practice salary\" or \"practice networking\"."]
        prof = user["profile"]
        roles = prof.get("desired_roles") or [f"entry-level {k} role" for k in (prof.get("search_keywords") or [])[:1]] \
            or ["entry-level role"]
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
        reply = str(data.get("reply") or "").strip()
        tip = str(data.get("tip") or "").strip()
        if not session["history"]:  # nothing to coach on yet: drop a tip the model slipped into the opener
            tip = ""
            reply = re.sub(r"^\s*\**tip\**:.*?(?:\n\s*\n|$)", "", reply, flags=re.I | re.S).strip()
        return {"tip": tip, "reply": reply or "Could you tell me a bit more about that?"}

    async def _end_practice(self, user: dict[str, Any]) -> list[str]:
        session = user["practice"] or {}
        self.db.update_user(user["user_key"], state="ready", practice={})
        history = session.get("history") or []
        if not any(m["role"] == "user" for m in history):
            return ["Practice ended. Send \"practice interview\" whenever you want to try again."]
        transcript = "\n".join(
            f"{'User' if m['role'] == 'user' else 'Them'}: {m['content']}" for m in history
        )
        ptype = session.get("type", "interview")
        self._followup_action(user, {"kind": "practice", "label": f"{ptype} practice", "practice_type": ptype})
        feedback = await self.llm.chat([
            {"role": "system", "content": prompts.PRACTICE_FEEDBACK},
            {"role": "user", "content": f"Scenario: {session.get('type')} for {session.get('role')}\n\n{transcript}"},
        ], temperature=0.4, max_tokens=500)
        return [feedback + "\n\nSend \"practice " + session.get("type", "interview") + "\" to go again."]

    # ------------------------------------------------------------- free chat
    async def _agent(self, user: dict[str, Any], text: str) -> list[str]:
        history = self.db.recent_messages(user["user_key"], limit=10)
        last = "\n".join(f"{i + 1}. {j['title']} at {j['company']}" for i, j in enumerate(user["last_results"]))
        asked = (user.get("followups") or {}).get("asked") or {}
        system = (prompts.AGENT + f"\n\nToday: {dt.date.today().isoformat()}\nUSER PROFILE:\n"
                  f"{profile_brief(user['profile'])}\n\nLAST JOB LIST:\n{last or '(none)'}"
                  f"\n\nYOUR LAST CHECK-IN QUESTION TO THEM (they may be answering it):\n{asked.get('text') or '(none)'}")
        data = await self.llm.chat_json(
            [{"role": "system", "content": system}] + history + [{"role": "user", "content": text}],
            temperature=0.5, max_tokens=700,
        )
        remember = data.get("remember") if isinstance(data.get("remember"), dict) else {}
        if remember.get("portfolio"):
            vetted = said_link(remember["portfolio"], text)
            if vetted:
                remember["portfolio"] = vetted
            else:
                remember.pop("portfolio")  # only a link the user really wrote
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
            query = str(args.get("query") or "")
            mode = str(args.get("work_mode") or "").lower()
            if mode in ("local", "onsite", "on-site") and remote_wanted({}, query) is not False:
                query = f"{query} local".strip()
            elif mode == "remote" and remote_wanted({}, query) is not True:
                query = f"{query} remote".strip()
            found = await self._find(user, query)
            if self.db.get_user(user["user_key"])["state"] == "awaiting_place":
                out = []  # the question about where they are is the whole answer for now
            out.append(found)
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
        elif action == "write_email":
            num = args.get("job_number")
            parts = [str(num) if isinstance(num, (int, str)) and str(num).isdigit() else "",
                     str(args.get("website") or ""), str(args.get("job_text") or "")]
            out += await self._email_command(user, " ".join(p for p in parts if p))
        elif action == "start_practice":
            out += await self._start_practice(user, str(args.get("practice_type") or "interview"))
        elif action == "set_daily":
            out.append(self._set_daily(user, str(args.get("time") or "")))
        return out or ["I'm here to help with your career. Type \"menu\" to see what I can do."]


# --------------------------------------------------------------- research brief
def _strs(value: Any, n: int, size: int = 220) -> list[str]:
    if not isinstance(value, list):
        return []
    return [re.sub(r"\s+", " ", v).strip()[:size] for v in value if isinstance(v, str) and v.strip()][:n]


def clean_brief(data: dict[str, Any], known_text: str) -> dict[str, Any]:
    """Keep only well-formed parts of the model's brief; drop links and addresses Alice didn't read."""
    if not isinstance(data, dict):
        return {}
    brief: dict[str, Any] = {
        "what_they_do": re.sub(r"\s+", " ", str(data.get("what_they_do") or "")).strip()[:300],
        "details": _strs(data.get("details"), 4),
        "needs": _strs(data.get("needs"), 3),
        "hooks": _strs(data.get("hooks"), 2),
        "gaps": _strs(data.get("gaps"), 2),
        "matches": [],
        "contact": "",
    }
    for m in data.get("matches") or []:
        if isinstance(m, dict) and m.get("they_need") and m.get("you_have"):
            brief["matches"].append({"they_need": str(m["they_need"]).strip()[:200],
                                     "you_have": str(m["you_have"]).strip()[:200]})
        if len(brief["matches"]) == 3:
            break
    contact = re.sub(r"\s+", " ", str(data.get("contact") or "")).strip()[:160]
    if contact and all(addr.lower() in known_text.lower() for addr in re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", contact)):
        brief["contact"] = contact
    for key in ("details", "needs", "hooks", "gaps"):
        brief[key] = [strip_unknown_links(v, [], known_text) for v in brief[key]]
    brief["what_they_do"] = strip_unknown_links(brief["what_they_do"], [], known_text)
    return brief if any(brief[k] for k in ("what_they_do", "details", "needs", "matches")) else {}


def brief_for_writer(brief: dict[str, Any]) -> str:
    if not brief:
        return "(none: work from the company research)"
    lines = [f"What they do: {brief['what_they_do']}"] if brief.get("what_they_do") else []
    for key, label in (("details", "Detail"), ("needs", "They need"), ("hooks", "Hook")):
        lines += [f"{label}: {v}" for v in brief.get(key, [])]
    lines += [f"Match: they need {m['they_need']}; the user has {m['you_have']}" for m in brief.get("matches", [])]
    if brief.get("contact"):
        lines.append(f"Who to address: {brief['contact']}")
    return "\n".join(lines)


def brief_for_user(brief: dict[str, Any], company: str, pages: int) -> str:
    """What Alice learned about the startup and how the user's CV fits, shown before the email."""
    if not brief:
        return ""
    head = f"What I learned about {company}" + (f" from {pages} page{'s' if pages != 1 else ''} of their site:"
                                               if pages else " from the job listing:")
    lines = [head]
    if brief.get("what_they_do"):
        lines.append(brief["what_they_do"])
    lines += [f"- {v}" for v in brief.get("details", [])[:3]]
    if brief.get("needs"):
        lines.append("What they need: " + "; ".join(brief["needs"]))
    if brief.get("matches"):
        lines.append("\nHow your CV fits:")
        lines += [f"- {m['they_need']}: {m['you_have']}" for m in brief["matches"]]
    if brief.get("gaps"):
        lines.append("\nThey also ask for (not in your profile yet): " + "; ".join(brief["gaps"]))
    if brief.get("contact"):
        lines.append(f"\nWho to send it to: {brief['contact']}")
    return fix_dashes("\n".join(lines))
