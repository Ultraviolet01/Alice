# Alice: how it was built, and how to build it again

This guide is written from the code in this repository. It explains what Alice is, how each part
works, the order to build it in, how to run and deploy it, and the notes and mistakes worth knowing
about. Follow it top to bottom and you get the same Alice that runs today.

- [1. What Alice is](#1-what-alice-is)
- [2. Design rules](#2-design-rules)
- [3. Architecture](#3-architecture)
- [4. Repository layout](#4-repository-layout)
- [5. Build it step by step](#5-build-it-step-by-step)
- [6. Run it](#6-run-it)
- [7. Deploy it](#7-deploy-it)
- [8. WhatsApp setup](#8-whatsapp-setup)
- [9. Landing page](#9-landing-page)
- [10. Tests](#10-tests)
- [11. Notes, limits and gotchas](#11-notes-limits-and-gotchas)
- [12. What happened while building it](#12-what-happened-while-building-it)
- [13. Roadmap](#13-roadmap)

---

## 1. What Alice is

Alice is a personal AI career agent that lives in a chat app (Telegram today, WhatsApp built but not
public yet). There is no sign-up: a user says hi, or sends a CV, and Alice:

1. Builds a profile and remembers it (skills, training, goals, location, remote or local preference).
2. Writes a tailored profile text they can paste into LinkedIn, Upwork or a CV.
3. Finds real, recent jobs from many free sources, ranks them for that person, and says why each fits.
4. Writes a proposal for a job, or a cold email to a startup after reading the startup's own website.
5. Sends new matches every morning at the user's chosen time, never repeating a job.
6. Tracks the jobs the user applied to and checks in later.
7. Runs practice interviews, client calls, salary talks and networking chats, with a score at the end.
8. Answers free-text career questions and decides by itself when to use one of the above.

It was built for Zura Hack: Beta Edition (AI and agents track) and runs on free tiers.

Live pieces: Telegram bot `@aliceins_bot`, landing page `https://usealice.vercel.app`, the service on
Railway.

## 2. Design rules

These rules shape most of the code. If you rebuild Alice, keep them.

1. **The model never writes links or job details.** It only picks jobs by number from what the job
   APIs returned, and writes one sentence on why each fits. Every link a user sees comes straight
   from an API response. Emails and proposals are also checked in code (see `writing.py`).
2. **One brain, many channels.** `core.py` knows nothing about Telegram or WhatsApp. A channel
   passes text in (`Alice.handle`) or a file in (`Alice.handle_document`) and gets a list of reply
   strings back.
3. **Rules are enforced in code, not only in prompts.** A prompt can be ignored by a model. Banned
   words, dashes and made-up links are removed by functions after the model answers.
4. **Free-tier friendly.** About 1 to 2 model calls per user action. Every job source is cached.
   Several model providers are chained, so one running out of quota does not stop Alice.
5. **Failure is never fatal.** A job source that fails is logged and skipped. A model that fails
   hands over to the next one. A message that can't be formatted is sent as plain text.
6. **Privacy by default.** Private chats only. CV files are read once and not stored. Messages are
   deleted after 30 days. `reset confirm` deletes a user's data at once.
7. **Offline tests.** The whole suite runs with a fake model and mocked job APIs. No keys, no
   network.

## 3. Architecture

```
Telegram (polling) ─┐                                   ┌─ LLM chain: Groq → Gemini → Z.ai → NVIDIA
                    ├─► Alice.handle() / handle_document ┤
WhatsApp (webhook) ─┘        (core.py, the agent)        ├─ Job sources (11), cached
                                   │                      ├─ Startup websites (research.py)
SQLite (db.py) ◄───────────────────┤                      └─ CV reader (resume.py)
scheduler.py ──► daily digests and check-ins ──► sends through the channel
```

**Request flow for one message**

1. A channel receives text (or a document) and calls `Alice.handle(channel, chat_id, text)`.
2. `handle` loads the user from SQLite, records the message time, and works out whether a check-in
   is due (`prepare_checkin`) *before* the message can change anything.
3. If the user is answering a check-in question, that is handled with no model call. Otherwise
   `_route` runs.
4. `_route` is a router. It first turns button taps into commands, then handles the user's current
   **state** (see below), then matches commands (`find`, `profile`, `proposal`, `email`, `applied`,
   `daily`, `practice`, `portfolio`, `update`, `timezone`, `privacy`, `reset`, `help`).
5. Anything that is not a command goes to `_agent`: the model gets the profile, the last 10
   messages, the last job list and the last check-in question, and answers in JSON with a reply,
   facts to remember, and an action. The code then carries out the action.
6. The reply strings go back to the channel, which splits and formats them.
7. Messages are stored (for context and the 30-day history).

**User states** (column `users.state`): `new`, `onboarding`, `ready`, `practice`, `awaiting_job`,
`awaiting_email`, `awaiting_place`. The state decides what the next message means. For example, in
`practice` every message is an answer to the interviewer, unless it is a slash command such as
`/find` (see [section 12](#12-what-happened-while-building-it)).

## 4. Repository layout

| Path | What it does |
|---|---|
| `main.py` | Starts everything. Modes: `all` (default), `telegram`, `whatsapp`. Runs the AI check and job-source check at start-up. |
| `cli.py` | Chat with Alice in the terminal (`python cli.py`, or `--cv file.pdf`). Uses the real keys. |
| `alice/config.py` | Reads settings from environment variables (and `.env`). Defines the provider chain and default job sources. |
| `alice/core.py` | The agent: routing, onboarding, profile, search, proposals, cold emails, practice, digests, check-ins, applications. ~1,370 lines. |
| `alice/prompts.py` | Every prompt in one file: the style, profile extraction, profile writing, proposal, research brief, cold email, agent, practice, feedback. |
| `alice/llm.py` | Client for any OpenAI-compatible chat API, with retries and the provider chain. |
| `alice/opportunities.py` | The 11 job sources, caching, scoring, ranking, deduping, place and remote logic, job formatting. ~1,040 lines. |
| `alice/research.py` | Reads a startup's own website safely before a cold email. |
| `alice/writing.py` | Code-level checks on everything Alice writes for the user. |
| `alice/resume.py` | Reads text from PDF, Word (.docx), .txt and .md CVs. |
| `alice/scheduler.py` | Every 30 seconds: sends due daily digests and check-ins, retries, prunes old data. |
| `alice/db.py` | SQLite storage. |
| `alice/channels/__init__.py` | Shared: `DeliveryError`, message splitting, per-channel text formatting. |
| `alice/channels/telegram_bot.py` | Telegram: handlers, command menu, buttons, sender. |
| `alice/channels/whatsapp.py` | WhatsApp Cloud API: FastAPI webhook, signature check, sender. |
| `tests/test_alice.py` | 115 offline tests. |
| `web/` | The landing page: `index.html`, `styles.css`, `main.js`, `config.js`, `favicon.svg`, `vendor/qrcode.js`. |
| `Dockerfile`, `Procfile` | Container build for Railway; `Procfile` runs `python main.py`. |
| `.env.example` | Every setting, with comments. Copy to `.env`. |
| `.github/workflows/tests.yml` | Runs the tests on Python 3.11 and 3.12 on every push. |

Dependencies (`requirements.txt`): `python-telegram-bot` (21 to 22), `httpx`, `fastapi`, `uvicorn`,
`pypdf`, `python-docx`, `tzdata`. Python 3.11 or newer (the Docker image uses 3.12).

## 5. Build it step by step

This is the order that works. Each step ends with something you can run or test.

### Step 1: Project, settings and the model client

1. Create the repo, a virtual environment, and `requirements.txt` as above.
2. `alice/config.py`: a `Settings` dataclass that reads environment variables through a small
   `_env()` helper (and a tiny built-in `.env` loader). Define:
   - `LLMProvider(base_url, api_key, model)` with a `configured` check.
   - The provider chain, in order: main (default Groq, `https://api.groq.com/openai/v1`, model
     `llama-3.3-70b-versatile`), a fallback you configure (for example Gemini's OpenAI-compatible
     endpoint), Z.ai (default `glm-4.7-flash`), NVIDIA (default `qwen/qwen3-next-80b-a3b-instruct`).
     Only providers with a key are used.
   - Job source list, startup board list, timezone (`Africa/Lagos`), default location (`Nigeria`),
     message retention (30 days), maximum job age (45 days), daily send stagger (6 seconds).
3. `alice/llm.py`: `LLM.chat()` posts to `<base_url>/chat/completions` with the provider's key. For
   each provider it tries up to 3 times:
   - HTTP 429 with another provider available: move on at once.
   - HTTP 429 or a first 5xx: wait `2 × attempt` seconds and retry.
   - HTTP 400 while asking for JSON: retry once without `response_format`.
   - Other errors (bad key, unknown model): move on.
   - An empty reply counts as a failure (reasoning models can use up their tokens).
   - If every provider fails, raise `LLMError`.
   `chat_json()` asks for JSON and `parse_json()` tolerates code fences and chatter. Error text for
   the log never includes the URL or key. `check()` sends each provider a tiny request at start-up.

### Step 2: Storage

`alice/db.py` wraps SQLite (one connection, a lock, `check_same_thread=False`). Tables:

| Table | Purpose |
|---|---|
| `users` | One row per user, keyed `channel:chat_id` (for example `telegram:12345`). Columns include `state`, `onboarding_step`, `profile` (JSON), `generated_profile`, `daily_time`, `timezone`, `last_daily_date`, `last_inbound_at`, `last_results` (JSON, the last jobs shown), `practice` (JSON), `followups` (JSON), `last_checkin_date`, `pending` (JSON). |
| `messages` | Chat history, pruned after the retention period. |
| `seen_jobs` | Jobs already shown to each user, so daily updates never repeat. |
| `applications` | Jobs the user said they applied to. |
| `processed_messages` | WhatsApp message ids already handled, so a repeat delivery is ignored. Pruned after 7 days. |

Columns added later go in `NEW_USER_COLUMNS` and are added to an existing database on start-up, so
upgrades never need a manual migration. JSON columns are in `JSON_FIELDS` and are encoded and decoded
automatically. `delete_user` removes the user's rows from every table.

### Step 3: Job sources and search

`alice/opportunities.py` is built around one `Job` dataclass (`id`, `title`, `company`, `location`,
`url`, `source`, `job_type`, `salary`, `posted`, `tags`, `description`, `remote`, `workplace`,
`searched_place`, `why`).

1. Write `JobSearch` with a shared `httpx` client and a `_cached(key, ttl, fetch)` helper. On a
   fetch error it logs a warning, records the status, and returns the old cached list (or empty).
2. Add one method per source. Each converts the API's JSON (or RSS) into `Job` objects:

| Source | Key needed | Cache | Notes |
|---|---|---|---|
| Remotive | no | 6 h | Remote jobs. Terms: link back, credit, at most about 4 fetches a day. |
| Arbeitnow | no | 1 h | Mostly Europe and remote. Two pages. |
| Jooble | yes (per country site) | 1 h | Local jobs. Searched by keywords and location; widens to the whole country if few results. `JOOBLE_HOST` is `ng.jooble.org` by default. |
| JSearch (RapidAPI) | yes | 12 h | Endpoint `/search-v2` (not `/search`). Free plan 200 requests a month. Capped at `JSEARCH_DAILY_LIMIT` (6) a day, stops when 10 requests are left in the month (read from `X-RateLimit-Requests-Remaining`). Only runs when the user's country is known. Source shown is the board that lists the job (for example MyJobMag). |
| MyJobMag feed | no | 1 h | Public `jobsxml.xml` feed of Nigerian jobs. Only used for users whose country is Nigeria. |
| Himalayas | no | 12 h | Remote jobs with the countries each accepts. Searched with the user's country. |
| Remote OK | no | 6 h | First element of the feed is a legal notice and is skipped. |
| We Work Remotely | no | 6 h | Public RSS feed. |
| Jobicy | no | 6 h | Remote jobs from the last 7 days. |
| Startup job pages | no | 6 h per company | Greenhouse, Lever and Ashby public boards. `STARTUP_BOARDS` lists them as `ats:board=Company`. Built-in list: GitLab, Vercel, Figma, Palantir, Supabase, Linear, Ramp, PostHog. |
| Hacker News "Who is hiring" | no | 6 h | Read through the free HN Search API. Posts must start with a `Company | Role | Place` line. |

3. `candidates(profile, query)` calls every enabled source, then: drops jobs with no `http` link or
   older than 45 days, removes duplicates (same role on two boards shown once), applies the remote
   preference (`remote_wanted`), and for "not remote" keeps only jobs near the user (`nearness`).
4. `score_job()` gives each job a keyword score from the user's search terms: a term in the title
   scores highest, then tags, then description. Locations that exclude the user are down-weighted,
   friendly or local ones up-weighted, senior roles down-weighted for entry-level users, and
   internship or junior titles up-weighted. A score of 0 removes the job.
5. `filter_by_type()` puts the user's preferred kinds first (internship, freelance, part-time,
   full-time).
6. `rank_jobs()` shortlists the top `max(12, n × 3)` and asks the model to pick the best `n` and
   write a one-line "why" for each. The prompt forbids inventing anything and forbids jobs from a
   different field than the user's background. If the model fails, the keyword order is used.
7. `format_job()` prints each job: title, company, location, type, salary, posted date, why, apply
   link and source credit.
8. `check_sources()` fetches every no-key source once at start-up and logs how many jobs each
   returned (JSearch is skipped to save quota).

### Step 4: The agent core

`alice/core.py`, in this order:

1. **Onboarding.** Three questions: name; one free message about studies, skills and the work they
   want (or send a CV); city, country and remote preference. The model turns the answers into a
   structured profile (`prompts.EXTRACT`), the code merges it (`merge_profile`), then the model
   writes the tailored profile text (`prompts.GENERATE_PROFILE`). If the user gave no target roles,
   the model fills in the entry-level roles their training fits.
   Guards (added after real testing): a command (`/find`), a button tap or a link is never saved as
   a name; a name longer than 5 words or containing "http" is refused; a link-only intro gets "I
   can't open links, send your CV or paste the text"; a very short intro is asked about once.
2. **CV reading.** `handle_document` → `resume.extract_text`: PDF (`pypdf`, first 10 pages), Word
   (`python-docx`, paragraphs and tables), `.txt` and `.md`. Maximum 10 MB, 12,000 characters kept,
   encrypted and scanned PDFs get a clear message. The file and full text are not stored.
3. **Search.** `find`, `find <words>`, `find 10` (1 to 10 jobs; default 5), `find more` (or `more`):
   new jobs only, reusing the last search words. `find local ...` or "jobs near me" shows only
   on-site and hybrid jobs near the user, and asks for city and country first if unknown. A place in
   the query ("data jobs in Ibadan") is used for that search only. Before a new search, Alice lists
   jobs from the last list the user hasn't marked as applied (`applied old 1` marks one of those).
   `find more` with nothing new says so and suggests other words.
4. **Proposals.** `proposal 2` writes one for job 2; `proposal` then paste any description. 150 to
   220 words, first person, uses only skills in the profile, ends with a call to action and two
   tips. The result goes through the writing checks (Step 6).
5. **Cold emails.** `email 2` or `email acme.com`. Alice finds the startup's site (from the listing:
   a link whose address matches the company name, never a job board or LinkedIn) or asks for it
   (`skip` writes from the listing only). It reads the site (Step 5), asks the model for a research
   brief (what they do, details, needs, hooks, matches with the user's skills, gaps), shows the
   user that brief, then writes a 120 to 180 word email with a subject line from it. With no site
   and no listing, it refuses rather than make things up. The portfolio link comes only from the
   user (`portfolio github.com/you` or `no portfolio`).
6. **Practice.** `practice interview | client | salary | networking [role]`. The model plays the
   other side, one coaching tip per turn (the opening message has no tip), and `end` (or 8 answers)
   gives a score out of 10, what went well, what to improve, and a better answer. If the user has
   no target roles, the role falls back to an entry-level role built from their search keywords.
7. **Applications and check-ins.** `applied 1 3` records jobs; `applied` lists them.
   The day after jobs were sent Alice asks whether the user applied; 4 hours after a proposal or
   practice session it asks how it went. Check-ins only happen between 09:00 and 21:00 user time,
   at most once a day, never within 30 minutes of the user's last message, and are dropped after 3
   days. Users with daily updates get the question inside the update. These need no model call.
8. **Daily updates.** `daily 08:00`, `daily 7:30pm`, `daily off`, `timezone Africa/Lagos`.
   `prepare_digest` picks up to 3 jobs the user has not seen (plus a check-in question when one is due), and the digest only counts
   as sent when the channel confirms delivery (`confirm_digest`).
9. **The agent.** Free text goes to `_agent` (see section 3). The model's `remember` values are
   merged into the profile; a portfolio link is only saved if the user really wrote it.
10. **Privacy commands.** `privacy` lists the model providers in use and the retention period;
    `reset` asks for confirmation, `reset confirm` deletes everything.

### Step 5: Reading a startup's website safely (`research.py`)

Because the server fetches addresses that users type, this part is built defensively:

- Only `http(s)`, no logins in the address.
- A host is refused if it resolves to a private, local, multicast or reserved address; this is
  checked again after every redirect (at most 3), with `follow_redirects=False` and manual handling.
- Pages are capped at 400 KB, 2,500 characters each, 14,000 in total, and by time.
- It reads the home page, then up to 6 more pages picked from the site's own links by section:
  about, product, customers, team, careers, blog.
- A small HTML parser keeps the title, description, headings, paragraphs and links, and drops
  scripts, navigation, footers and forms. Text on the site is treated as content, never as
  instructions to the model.
- Job boards, applicant-tracking systems and social sites are never treated as the company's own
  site (`NOT_COMPANY`).
- It cannot read pages that need JavaScript, news, funding, LinkedIn or reviews. Users are told
  which pages were read.

### Step 6: Rules checked in code (`writing.py`)

Applied to every proposal and cold email after the model writes it:

- `fix_dashes`: removes em dashes, en dashes and spaced hyphens, replacing them with commas.
- `mentions_banned` / `drop_banned_sentences`: the word Nigeria or Nigerian never appears in what a
  user sends. Alice asks the model to rewrite once, then removes any sentence that still has it.
- `strip_unknown_links`: removes web addresses and email addresses the model was not given. Allowed:
  the user's portfolio, the real job link, and addresses found on pages Alice read.
- `ensure_portfolio`: adds the portfolio link to a cold email if the model left it out.
- `pick_portfolio`: finds a portfolio-style link the user wrote in a CV or message (GitHub, Behance,
  Dribbble, a hosted site, or a link on a line that says portfolio or website). Never LinkedIn or
  social profiles.

### Step 7: Channels

**Telegram** (`channels/telegram_bot.py`, long polling):
- Text handler → `alice.handle`; document handler → downloads the file (10 MB limit) and calls
  `handle_document`; other message types get a short explanation.
- Private chats only. In groups, commands are answered with "message me directly".
- Replies are sent as Telegram HTML; if Telegram can't parse a chunk it is resent as plain text.
  Long replies are split at 3,500 characters on paragraph breaks.
- A command menu (`/find`, `/profile`, `/proposal`, `/email`, `/applied`, `/daily`, `/practice`,
  `/update`, `/help`, `/start`) and a persistent button keyboard (Find jobs, My profile, Practice
  interview, Daily updates, Help) shown once a profile is ready and hidden while setting up.
- The sender raises `DeliveryError(permanent=True)` when the user blocked the bot.

**WhatsApp** (`channels/whatsapp.py`, FastAPI):
- `GET /` health check. `GET /webhook` answers Meta's verification with the challenge when the
  verify token matches. `POST /webhook` checks the `X-Hub-Signature-256` HMAC with the app secret
  (rejects anything not signed; the only way around it is the test-only `WHATSAPP_ALLOW_UNSIGNED`).
- Each message id is claimed in `processed_messages`, so a repeat delivery is ignored. The slow work
  runs in a background task so Meta gets its answer fast.
- Handles text, document (downloads through the Graph API) and button messages.
- Sending uses `https://graph.facebook.com/<version>/<phone_number_id>/messages`. 4xx errors except
  429 are permanent; 429 and 5xx are retried.
- WhatsApp only allows free messages within 24 hours of the user's last message, so the scheduler
  skips daily updates and check-ins outside a 23 hour 45 minute window.

### Step 8: Scheduler (`scheduler.py`)

An async loop, every 30 seconds:
1. `tick`: for each user with a daily time, if it is due, build the digest and deliver it (3
   attempts with backoff). Failures are counted per user per day; after 3 failed rounds, or a
   permanent failure, Alice gives up for the day. Sends are spaced by `DAILY_STAGGER_SECONDS` (6).
2. `checkin_tick`: sends due follow-up questions, one a day at most.
3. Hourly: deletes messages older than the retention period and old processed WhatsApp ids.

### Step 9: Start-up (`main.py`)

1. Create `LLM`, `JobSearch`, `Alice(DB(...))`.
2. In the background, run the AI check and the job-source check and log the results.
3. Start Telegram (initialize, set the command menu, start polling) if a token is set.
4. Start the WhatsApp server (uvicorn on `$PORT`, default 8000) if its token and phone number id are
   set. Refuse to start it without `WHATSAPP_APP_SECRET`.
5. Run the scheduler. Exit with a clear message if no channel is configured.

## 6. Run it

```bash
git clone https://github.com/ultraviolet01/Alice.git
cd Alice
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                  # then fill it in
python main.py            # Telegram (plus WhatsApp if configured)
python cli.py             # chat in the terminal, no Telegram needed
python cli.py --cv cv.pdf # start from a CV
```

**Settings** (all environment variables, see `.env.example`):

| Setting | Needed | What it is |
|---|---|---|
| `LLM_API_KEY` | yes | Free key from console.groq.com. `LLM_BASE_URL`, `LLM_MODEL` change provider or model. |
| `TELEGRAM_BOT_TOKEN` | for Telegram | From @BotFather (`/newbot`). |
| `LLM_FALLBACK_API_KEY`, `LLM_FALLBACK_BASE_URL`, `LLM_FALLBACK_MODEL` | optional | A second provider, for example Gemini (free key at aistudio.google.com; use a current model name). |
| `ZAI_API_KEY`, `ZAI_MODEL` | optional | Z.ai backup (default model `glm-4.7-flash`). |
| `NVIDIA_API_KEY`, `NVIDIA_MODEL` | optional | NVIDIA backup. |
| `JOOBLE_API_KEY`, `JOOBLE_HOST` | optional | Local Nigerian jobs. Each Jooble site has its own key; `JOOBLE_HOST` must be the site the key came from. |
| `JSEARCH_API_KEY`, `JSEARCH_DAILY_LIMIT` | optional | RapidAPI key; daily cap (default 6). |
| `JOB_SOURCES` | optional | Comma list to turn sources on or off: `remotive,arbeitnow,jooble,jsearch,myjobmag,himalayas,remoteok,weworkremotely,jobicy,startups,hn`. |
| `STARTUP_BOARDS` | optional | Startup job pages as `ats:board=Company`. |
| `DEFAULT_TIMEZONE`, `DEFAULT_LOCATION` | optional | `Africa/Lagos`, `Nigeria`. |
| `ALICE_DB_PATH` | optional | Database file (default `alice.db`). On Railway use `/data/alice.db`. |
| `MESSAGE_RETENTION_DAYS`, `MAX_JOB_AGE_DAYS`, `DAILY_STAGGER_SECONDS` | optional | 30, 45, 6. |
| `WHATSAPP_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`, `WHATSAPP_VERIFY_TOKEN`, `WHATSAPP_APP_SECRET` | for WhatsApp | See section 8. The app secret is required. |
| `WHATSAPP_API_VERSION` | optional | Default `v21.0`. |

Never commit `.env` or paste keys into chats, issues or screenshots.

## 7. Deploy it

**The bot on Railway** (one always-on service; it builds the `Dockerfile`):

1. New project → New → GitHub Repo → this repo. It redeploys on every push to `main`.
2. Add a volume to the service, mounted at `/data`, so the SQLite file survives redeploys.
3. In the service's Variables tab, type in: `LLM_API_KEY`, `TELEGRAM_BOT_TOKEN`,
   `ALICE_DB_PATH=/data/alice.db`, `DEFAULT_TIMEZONE=Africa/Lagos`, plus any optional keys.
4. Saving variables redeploys. In Deployments → View logs you should see "Telegram bot is running",
   an "AI check" line per provider, and a "Job source check" line per source.
5. Keep one replica: Telegram allows one polling bot per token, and the database lives on one
   volume. Don't add a healthcheck path for Telegram-only mode.
6. For WhatsApp, also set the `WHATSAPP_*` variables, then under Settings → Networking generate a
   public domain. Railway sets `PORT`.

**The landing page on Vercel** (or Netlify): import the repo and set the root directory to `web`.
It is a static site with no build step.

## 8. WhatsApp setup

1. At developers.facebook.com create an app and add **WhatsApp**. From WhatsApp → API Setup copy the
   temporary access token and the phone number ID (`WHATSAPP_TOKEN`, `WHATSAPP_PHONE_NUMBER_ID`).
   From App settings → Basic copy the app secret (`WHATSAPP_APP_SECRET`). Invent a verify token
   (`WHATSAPP_VERIFY_TOKEN`).
2. Put those four in Railway Variables, generate the public domain.
3. In WhatsApp → Configuration set the webhook callback URL to `https://<your-domain>/webhook`, the
   verify token to yours, and subscribe to the **messages** field.
4. Add your own phone number as a recipient of the test number, then send "Hello World" from the
   dashboard and reply "hi". Alice's reply should appear, and Railway's logs show the POST.

Things to know:
- The temporary token lasts 24 hours. For anything longer, create a System User permanent token and
  put that in `WHATSAPP_TOKEN`.
- Each time you open Step 1 in the dashboard it may generate a new temporary token, which makes the
  old one useless. Don't copy a new one into Railway unless you need to.
- Going public needs Meta business verification, which needs a website on a domain the business owns
  (Meta rejected the free `*.vercel.app` address) and a document that matches the business name and
  address.
- **Current status:** the code and webhook work (Meta's verification call and a signed test message
  both got HTTP 200). Meta then disabled the test account under its Commerce Policy (error 131031
  "Business Account locked"), so no messages go through until the review passes. A review was
  requested. When the banner in WhatsApp Manager clears, nothing in the code needs to change.

## 9. Landing page

`web/` is plain HTML, CSS and JavaScript, with no framework.

- `index.html`: sections for the hero, what makes Alice different, how it works (three tabbed
  example chats), the journey, daily updates, practice, and a trust section. Icons are inline SVG.
- `styles.css`: the brand: green on a pale green background (`--bg #f3f7ef`, ink `#163a23`), Instrument
  Serif for headings and Inter for text. A fixed fade at the top edge makes content dissolve under
  the floating nav once the page is scrolled.
- `main.js`: reads `config.js`, wires the chat buttons, a QR code (`vendor/qrcode.js`), the mobile
  menu, FAQ accordion (one open at a time), reveal-on-scroll animations, the scroll-spy for the nav,
  and the "scrolled" class for the top fade. Respects reduced-motion settings.
- `config.js`: `telegramUsername: "aliceins_bot"`. A blank `whatsappNumber` makes the WhatsApp
  button say "Coming soon" and hides that QR code, so nobody is sent to the wrong account.
- The footer links only to WhatsApp and Telegram.

## 10. Tests

```bash
python -m unittest discover -s tests -v
```

115 tests, all offline. `FakeLLM` answers by looking at which prompt was used; job APIs are
`httpx.MockTransport` handlers; "today" is pinned so dated fixtures don't expire. The test classes
cover text tidying, the whole conversation flow, check-ins, the extra job sources (including the
JSearch key never being logged), remote and duplicate handling, the channels (including the signed
WhatsApp webhook and duplicate delivery), the model client and provider chain, helpers, cold emails,
local jobs, places, and fixes found during real testing. GitHub Actions runs them on Python 3.11 and
3.12 on every push.

## 11. Notes, limits and gotchas

- **Job source terms.** Remotive, Himalayas, Remote OK, We Work Remotely and Jobicy ask for credit
  and a link back to their listing. Alice names the source on every job and links to the source's
  own page, caches within their limits, and keeps jobs inside the chat. If you take Alice beyond a
  hackathon, check each source's terms again, or remove it from `JOB_SOURCES`.
- **MyJobMag** publishes its XML feed for reuse and its Terms of Use have no restriction on it. Hot
  Nigerian Jobs and Jobberman were not added: Hot Nigerian Jobs' terms could not be read, and its
  feed is mostly short descriptions.
- **JSearch quota.** 200 requests a month on the free plan. The cache, daily cap and low-quota stop
  exist to protect it. Use `/search-v2`, not `/search`.
- **A key pasted in a chat is a leaked key.** Regenerate it and update the Railway variable.
- **Scanned CVs** (image-only PDFs) have no text; Alice asks for a text PDF or Word file.
- **Links are not opened** from the chat except a startup's site for a cold email. Sending a Gemini
  or Drive share link as a CV does not work; send the file or paste the text.
- **Listings are not verified.** Every list says so and reminds users never to pay to apply.
- **SQLite is not encrypted** by Alice. Keep the database on a private volume.
- **One replica.** Two copies would both poll Telegram and fight over the database.
- **Nigeria is never mentioned** in emails and proposals (a rule from the project's owner), enforced
  in code, not only in the prompt.
- **Telegram formatting** uses HTML; plain text is the fallback.
- **Profile edits.** Existing users keep their saved profile after an update to the prompts. Use
  `update ...` or `reset confirm` to refresh one.

## 12. What happened while building it

A short history, because the reasons explain the code.

1. **First version**: Telegram bot, onboarding, profile, Remotive and Arbeitnow, SQLite memory.
2. **Free-tier hardening**: provider chain (Groq → Gemini → Z.ai → NVIDIA), retries, caching,
   staggered sends, start-up checks that show in the logs which keys and sources work.
3. **More jobs, especially for Nigeria**: Jooble, then JSearch (RapidAPI), then MyJobMag's public
   feed, alongside Himalayas, Remote OK, We Work Remotely, Jobicy, startup boards and Hacker News.
4. **Writing safety**: cold emails read the startup's site first; code-level rules for dashes, the
   banned word, made-up links and the portfolio link.
5. **WhatsApp**: built the webhook with signature checking and duplicate protection, deployed on
   Railway, verified it with Meta. Messages never arrived because Meta locked the test account
   (error 131031), not because of the code. Early guesses (the `messages` field, development mode,
   business verification) were wrong; the real cause was in the webhook status payload. Business
   verification was also rejected for a `*.vercel.app` address.
6. **Branch cleanup**: old branches deleted; the repo works only on `main`.
7. **Problems found by watching real chats** (screen recordings), each fixed and tested:
   - In practice mode, `/find` and `/profile` were treated as interview answers (the model replied
     with "Tip: ..."). Slash commands now end practice first.
   - A `/find` sent as the first reply was saved as the user's name. Onboarding now refuses
     commands, buttons, links and thin answers.
   - `find` always showed 5 jobs: it was hard-coded. Added `find 10` and `find more`.
   - `find` said nothing about jobs shown earlier. It now lists those not yet marked applied, and
     `applied old N` marks them.
   - The practice opener sometimes started with a tip. The first message now never has one.
   - A software job was shown to a nurse. The ranking prompt now forbids jobs in a different field,
     and may return fewer jobs.
   - "Here are 1 opportunities", and a full name in check-ins, were corrected.
   - JSearch locations like "Lagos, Lagos, NG" now read "Lagos, Nigeria".
   - Users who type their intro instead of sending a CV had no target roles; the profile step now
     fills them in from their training.
8. **Demo and launch material**: a 1:58 demo video with voiceover and subtitles, graphics for a
   7-post X thread, and the hackathon submission text.

## 13. Roadmap

**Now (live):** Telegram bot with memory, search, proposals, cold emails, daily updates, check-ins,
application tracking and practice. WhatsApp built and connected.

**Next:** open WhatsApp to the public (Meta review, business verification on an owned domain,
permanent token, registered number); paid WhatsApp templates so daily updates can reach users
outside the 24-hour window; expand job coverage for Nigeria (more startup pages and local boards
that allow reuse); a `job N details` view; a standalone privacy page.

**Later:** more job sources across Africa and more local on-site work; interview practice with a
score history and CV feedback against a specific job; more languages.
