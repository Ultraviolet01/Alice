"""Settings, read from environment variables (see .env.example)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _load_dotenv(path: Path) -> None:
    """Tiny .env loader so no extra dependency is needed."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key.strip(), value)


_load_dotenv(Path(__file__).resolve().parent.parent / ".env")


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


DEFAULT_JOB_SOURCES = "remotive,arbeitnow,jooble,jsearch,myjobmag,himalayas,remoteok,weworkremotely,jobicy,startups,hn"
# A starting list of startups that hire remotely. Change it with STARTUP_BOARDS; a wrong name only logs a warning.
DEFAULT_STARTUP_BOARDS = (
    "greenhouse:gitlab=GitLab,greenhouse:vercel=Vercel,greenhouse:figma=Figma,"
    "lever:palantir=Palantir,"
    "ashby:supabase=Supabase,ashby:linear=Linear,ashby:ramp=Ramp,ashby:posthog=PostHog"
)


def parse_startup_boards(raw: str) -> list[tuple[str, str, str]]:
    """'greenhouse:gitlab=GitLab, ashby:linear' -> [('greenhouse', 'gitlab', 'GitLab'), ('ashby', 'linear', 'Linear')]."""
    out = []
    for item in raw.split(","):
        item = item.strip()
        if ":" not in item:
            continue
        ats, rest = item.split(":", 1)
        board, _, name = rest.partition("=")
        ats, board, name = ats.strip().lower(), board.strip(), name.strip()
        if ats in ("greenhouse", "lever", "ashby") and board:
            out.append((ats, board, name or board.replace("-", " ").title()))
    return out


@dataclass
class LLMProvider:
    base_url: str
    api_key: str
    model: str

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.api_key and self.model)


@dataclass
class Settings:
    db_path: str = field(default_factory=lambda: _env("ALICE_DB_PATH", "alice.db"))
    default_timezone: str = field(default_factory=lambda: _env("DEFAULT_TIMEZONE", "Africa/Lagos"))
    default_location: str = field(default_factory=lambda: _env("DEFAULT_LOCATION", "Nigeria"))

    # Main LLM (any OpenAI-compatible endpoint). Defaults to Groq's free tier.
    llm: LLMProvider = field(default_factory=lambda: LLMProvider(
        base_url=_env("LLM_BASE_URL", "https://api.groq.com/openai/v1"),
        api_key=_env("LLM_API_KEY"),
        model=_env("LLM_MODEL", "llama-3.3-70b-versatile"),
    ))
    # Optional fallback LLM, used when the main one errors or hits its rate limit.
    llm_fallback: LLMProvider = field(default_factory=lambda: LLMProvider(
        base_url=_env("LLM_FALLBACK_BASE_URL"),
        api_key=_env("LLM_FALLBACK_API_KEY"),
        model=_env("LLM_FALLBACK_MODEL"),
    ))
    # More backups, tried in this order after the fallback: Z.ai, then NVIDIA.
    # Each one is used only when its API key is set.
    llm_zai: LLMProvider = field(default_factory=lambda: LLMProvider(
        base_url=_env("ZAI_BASE_URL", "https://api.z.ai/api/paas/v4"),
        api_key=_env("ZAI_API_KEY"),
        model=_env("ZAI_MODEL", "glm-4.7-flash"),
    ))
    llm_nvidia: LLMProvider = field(default_factory=lambda: LLMProvider(
        base_url=_env("NVIDIA_BASE_URL", "https://integrate.api.nvidia.com/v1"),
        api_key=_env("NVIDIA_API_KEY"),
        model=_env("NVIDIA_MODEL", "qwen/qwen3-next-80b-a3b-instruct"),
    ))

    @property
    def llm_chain(self) -> list[LLMProvider]:
        """The AI services Alice uses, in order: main, fallback, Z.ai, NVIDIA (configured ones only)."""
        return [p for p in (self.llm, self.llm_fallback, self.llm_zai, self.llm_nvidia) if p.configured]

    # Job sources: comma-separated subset of
    # remotive,arbeitnow,jooble,jsearch,myjobmag,himalayas,remoteok,weworkremotely,jobicy,startups,hn
    job_sources: list[str] = field(default_factory=lambda: [
        s.strip().lower() for s in _env("JOB_SOURCES", DEFAULT_JOB_SOURCES).split(",") if s.strip()
    ])
    # Startup job pages to read for the "startups" source: ats:board=Company Name, comma-separated.
    # ats is greenhouse, lever or ashby; board is the name in the company's job page address,
    # e.g. job-boards.greenhouse.io/gitlab, jobs.lever.co/palantir, jobs.ashbyhq.com/supabase.
    startup_boards: list[tuple[str, str, str]] = field(default_factory=lambda: parse_startup_boards(
        _env("STARTUP_BOARDS") or DEFAULT_STARTUP_BOARDS))
    jooble_api_key: str = field(default_factory=lambda: _env("JOOBLE_API_KEY"))
    # Each Jooble site has its own key: ng.jooble.org = Nigeria, jooble.org = the main site (searches by location).
    jooble_host: str = field(default_factory=lambda: _env("JOOBLE_HOST", "ng.jooble.org"))
    # JSearch (RapidAPI): Google-for-Jobs listings, including Nigerian boards. The free plan is 200 requests a month.
    jsearch_api_key: str = field(default_factory=lambda: _env("JSEARCH_API_KEY"))
    # Most JSearch requests Alice makes in one day, so the free monthly quota lasts.
    jsearch_daily_limit: int = field(default_factory=lambda: int(_env("JSEARCH_DAILY_LIMIT", "6")))

    telegram_token: str = field(default_factory=lambda: _env("TELEGRAM_BOT_TOKEN"))

    whatsapp_token: str = field(default_factory=lambda: _env("WHATSAPP_TOKEN"))
    whatsapp_phone_number_id: str = field(default_factory=lambda: _env("WHATSAPP_PHONE_NUMBER_ID"))
    whatsapp_verify_token: str = field(default_factory=lambda: _env("WHATSAPP_VERIFY_TOKEN"))
    whatsapp_app_secret: str = field(default_factory=lambda: _env("WHATSAPP_APP_SECRET"))
    # Only for local testing: accept webhook calls that aren't signed by Meta. Never in production.
    whatsapp_allow_unsigned: bool = field(default_factory=lambda: _env("WHATSAPP_ALLOW_UNSIGNED").lower() == "true")
    whatsapp_api_version: str = field(default_factory=lambda: _env("WHATSAPP_API_VERSION", "v21.0"))

    # Chat messages older than this are deleted automatically.
    message_retention_days: int = field(default_factory=lambda: int(_env("MESSAGE_RETENTION_DAYS", "30")))
    # Jobs posted longer ago than this are skipped (when the source gives a date).
    max_job_age_days: int = field(default_factory=lambda: int(_env("MAX_JOB_AGE_DAYS", "45")))

    # Per-user limits, so one person (or someone who finds the bot) can't use up the free AI and job-search
    # quotas for everyone. 0 turns a limit off.
    rate_limit_per_minute: int = field(default_factory=lambda: int(_env("RATE_LIMIT_PER_MINUTE", "12")))
    daily_message_limit: int = field(default_factory=lambda: int(_env("DAILY_MESSAGE_LIMIT", "150")))

    # Seconds between daily-update sends, so a burst doesn't hit free-tier rate limits.
    daily_stagger_seconds: float = field(default_factory=lambda: float(_env("DAILY_STAGGER_SECONDS", "6")))


settings = Settings()
