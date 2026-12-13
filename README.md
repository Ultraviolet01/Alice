# Alice: your AI career agent on Telegram and WhatsApp

Many young people finish school or skills training but struggle to turn what they know into real
opportunities. Alice is a personal AI agent in the chat app they already use. She remembers their
skills, course background and preferences, writes them a tailored profile and custom proposals,
finds matching opportunities with real links, sends a daily update at the time they choose, and lets
them practise interviews and client calls.

Built for the Kwara AI Summit 2.0 hackathon (Work track). Runs entirely on free tiers.

## What Alice does

| Feature | How to use it |
|---|---|
| Profile and memory | No sign-up. A quick introduction (name, one message about their study, skills and the work they want, and where they live), or just **send a CV (PDF or Word)**. Alice also picks up new facts from normal chat ("I just learned React"). |
| Tailored profile | `profile` shows a headline, About section, key skills, highlights, roles to target and next steps. `profile redo` rewrites it. |
| Opportunity search | `find` or `find data analyst internship`. Real listings from job APIs, ranked for the user, each with why it fits and the apply link. |
| Custom proposals | `proposal 2` writes one for job 2 from the last search. `proposal` then paste any job or gig description. |
| Daily updates | `daily 08:00` (or `daily 7:30pm`), `daily off`, `timezone Africa/Lagos`. Only new jobs are sent; nothing repeats. |
| Conversation practice | `practice interview`, `practice client`, `practice salary`, `practice networking`. One coaching tip per turn, then a score and feedback on `end`. |
| Free chat | Ask anything about careers. Alice decides when to search, write a proposal, start practice or set a schedule. |
| Privacy | `reset` deletes everything Alice knows about the user. |

## How it works

```
Telegram (polling) ─┐                ┌─ LLM (Groq free tier, any OpenAI-compatible API, with fallback)
                    ├─> alice/core.py┼─ Job APIs: Remotive, Arbeitnow, Jooble (Nigeria)
WhatsApp (webhook) ─┘   (the agent)  ├─ CV reader: PDF and Word
                                     └─ SQLite memory: profile, chat history, jobs already shown
                    scheduler.py ──> daily digests at each user's chosen time
```

- **The agent loop.** Free-text messages go to the LLM with the user's profile, recent chat and last
  job list. It answers with JSON: a reply, facts to remember, and an action (find jobs, write a
  proposal, start practice, set a daily time, show profile). The code carries out the action.
- **No made-up links.** The LLM never writes job details or URLs. It only picks jobs by number from
  what the APIs returned and writes one line on why each fits. Every link comes from the API.
- **Free-tier friendly.** About 1 to 2 LLM calls per action. Remotive is cached for 6 hours and
  Arbeitnow for 1 hour. Daily digests are sent a few seconds apart. If the main LLM is rate-limited,
  Alice retries, then uses the fallback provider.

## Setup

You need Python 3.11 or newer.

```bash
git clone https://github.com/ultraviolet01/Alice.git
cd Alice
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
```

Then fill in `.env`:

1. **LLM key (required).** Create a free key at [console.groq.com](https://console.groq.com) and put it
   in `LLM_API_KEY`. The default model is `llama-3.3-70b-versatile`.
2. **Telegram bot token (required for Telegram).** Message @BotFather, use `/newbot` (or `/token` for
   your existing bot), and put the token in `TELEGRAM_BOT_TOKEN`.
3. **Fallback LLM (optional, recommended for the demo).** A free Gemini key from
   [aistudio.google.com](https://aistudio.google.com) in `LLM_FALLBACK_API_KEY`, with a current free
   model name in `LLM_FALLBACK_MODEL`.
4. **Jooble key (optional, for Nigerian listings).** Request a free key at ng.jooble.org/api/about and
   put it in `JOOBLE_API_KEY`. Each Jooble country site has its own key. Without it, Alice uses
   Remotive and Arbeitnow, which are mostly remote and European jobs.
5. **WhatsApp (optional).** See below.

Run it:

```bash
python main.py            # Telegram (plus WhatsApp if its settings are filled in)
python cli.py             # chat with Alice in the terminal, no Telegram needed
python cli.py --cv cv.pdf # same, starting from a CV
```

## WhatsApp (optional)

1. At [developers.facebook.com](https://developers.facebook.com) create an app, add **WhatsApp**, and
   copy the temporary access token and phone number ID into `WHATSAPP_TOKEN` and
   `WHATSAPP_PHONE_NUMBER_ID`. Copy the app secret into `WHATSAPP_APP_SECRET` so webhooks are verified.
2. Run `python main.py whatsapp` on a public HTTPS URL (Railway, or ngrok for testing).
3. In the WhatsApp settings, set the webhook URL to `https://<your-host>/webhook`, the verify token to
   your `WHATSAPP_VERIFY_TOKEN`, and subscribe to `messages`.

WhatsApp only allows free messages within 24 hours of the user's last message. A daily push outside
that window needs a paid template, so Alice skips those and tells WhatsApp users to reply once a day.
Telegram has no such limit, so it is the main channel for daily updates.

## Deploy on Railway

1. Create a project from the GitHub repo.
2. Add the variables from `.env` in the service's Variables tab.
3. Add a volume mounted at `/data` and set `ALICE_DB_PATH=/data/alice.db`, so memory survives redeploys.
4. Start command: `python main.py`. For WhatsApp, also generate a public domain for the service
   (Railway sets `PORT`).

## Tests

```bash
python -m unittest discover -s tests -v
```

21 offline tests use a fake LLM and mocked job APIs, so no keys or network are needed. They cover
the introduction, CV reading (PDF and Word), search and ranking, proposals, the agent's actions and memory,
practice sessions, daily scheduling (including no repeats and the WhatsApp window), the WhatsApp
webhook, and LLM fallback.

## Notes

- **Remotive terms.** Remotive asks apps to link back to each listing, name Remotive as the source,
  fetch at most about 4 times a day, and not resubmit its jobs to aggregators. Alice links back, names
  the source and caches for 6 hours. If you take Alice beyond the hackathon, check that its use fits
  their terms, or remove `remotive` from `JOB_SOURCES`.
- **Scanned CVs.** Image-only PDFs have no text to read; Alice asks for a text PDF or Word file.
- **Data.** Profiles and chat history live in the SQLite file. `reset confirm` deletes a user's data.

## Project layout

```
alice/
  core.py           the agent: routing, onboarding, profile, proposals, practice, daily digest
  prompts.py        all prompts
  opportunities.py  job APIs, keyword scoring, LLM ranking, formatting
  resume.py         PDF / Word CV text extraction
  llm.py            OpenAI-compatible client with retries and fallback
  scheduler.py      daily updates
  db.py             SQLite storage
  config.py         settings from .env
  channels/         telegram_bot.py, whatsapp.py
main.py             run the bot
cli.py              chat in the terminal
tests/              offline tests
```
