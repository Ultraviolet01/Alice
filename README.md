# Alice: your AI career agent on Telegram and WhatsApp

Many young people finish school or skills training but struggle to turn what they know into real
opportunities. Alice is a personal AI agent in the chat app they already use. She remembers their
skills, course background and preferences, writes them a tailored profile and custom proposals,
finds matching opportunities with real links, sends a daily update at the time they choose, and lets
them practise interviews and client calls.

Built for Zura Hack: Beta Edition, AI and agents track. Runs entirely on free tiers.

**Build guide:** [BUILD_GUIDE.md](BUILD_GUIDE.md), the full steps, notes and history.

**Try it on Telegram:** [@aliceins_bot](https://t.me/aliceins_bot). Say hi, or send your CV.
**Website:** https://usealice.vercel.app

## What Alice does

| Feature | How to use it |
|---|---|
| Profile and memory | No sign-up. A quick introduction (name, one message about their study, skills and the work they want, and where they live), or just **send a CV (PDF or Word)**. Alice also picks up new facts from normal chat ("I just learned React"). |
| Tailored profile | `profile` shows a headline, About section, key skills, highlights, roles to target and next steps. `profile redo` rewrites it. |
| Opportunity search | `find` or `find data analyst internship`. Real listings from job APIs, ranked for the user, each with why it fits, whether it's remote, hybrid or on-site, and the apply link. `find local ...` (or "jobs near me") shows only on-site and hybrid jobs in the user's city or country, and asks which city and country first if Alice doesn't know. |
| Custom proposals | `proposal 2` writes one for job 2 from the last search. `proposal` then paste any job or gig description. |
| Cold emails to startups | `email 2` writes one to the startup behind job 2, `email acme.com` to any startup. Alice studies the startup's own website first (about, product, customers, team, careers, blog) and matches your CV to what they need, and puts the user's portfolio link in (`portfolio github.com/you`, or `no portfolio`). |
| Daily updates | `daily 08:00` (or `daily 7:30pm`), `daily off`, `timezone Africa/Lagos`. Only new jobs are sent; nothing repeats. |
| Check-ins | The day after Alice sends jobs, it asks whether the user applied (`applied 1 3` or `none`). A few hours after a proposal or practice session, it asks how it went. `applied` lists what they've applied to. |
| Conversation practice | `practice interview`, `practice client`, `practice salary`, `practice networking`. One coaching tip per turn, then a score and feedback on `end`. |
| Free chat | Ask anything about careers. Alice decides when to search, write a proposal, start practice or set a schedule. |
| Privacy | `privacy` explains what Alice keeps and who processes it. `reset` or `forget me` deletes everything. |

## How it works

```mermaid
flowchart LR
    subgraph Chat["Chat apps"]
        TG["Telegram<br/>(polling)"]
        WA["WhatsApp<br/>(webhook)"]
    end

    subgraph Alice["Alice service (Railway)"]
        CORE["core.py: the agent<br/>routing, profile, proposals,<br/>cold emails, practice"]
        SCH["scheduler.py<br/>daily digests and check-ins"]
        TOOLS["resume.py (CV reader)<br/>research.py (startup sites)<br/>writing.py (no made-up links)"]
        DB[("SQLite<br/>profile, chat history,<br/>jobs already shown")]
    end

    subgraph Ext["External services"]
        LLM["LLM: Groq with fallbacks<br/>(any OpenAI-compatible API)"]
        JOBS["Job sources: Remotive, Arbeitnow,<br/>Himalayas, Remote OK, We Work Remotely,<br/>Jobicy, Jooble, JSearch, MyJobMag, Greenhouse,<br/>Lever, Ashby, Hacker News"]
    end

    Chat <-->|messages| CORE
    SCH -->|"daily updates<br/>(WhatsApp: inside the 24h window)"| Chat
    SCH --> CORE
    CORE <--> DB
    CORE --> TOOLS
    CORE <--> LLM
    CORE --> JOBS
```



- **The agent loop.** Free-text messages go to the LLM with the user's profile, recent chat and last
  job list. It answers with JSON: a reply, facts to remember, and an action (find jobs, write a
  proposal, start practice, set a daily time, show profile). The code carries out the action.
- **No made-up links.** The LLM never writes job details or URLs. It only picks jobs by number from
  what the APIs returned and writes one line on why each fits. Every link comes from the API.
  Listings older than 45 days are skipped. Remote work is treated as where someone works, not a
  kind of job: someone who said no to remote work only gets jobs that aren't remote, and "find
  remote ..." or "find on-site ..." narrows one search. The user's preferred kinds (internship, freelance,
  part-time, full-time) come first, and every list reminds users that listings come from public job
  boards, aren't verified, and that they should never pay to apply. The same role posted on two
  boards is shown once, and every listing names its source with a link to that board.
- **Check-ins.** Alice follows up on two things: the last job list it sent ("did you apply to any
  of yesterday's jobs?", asked the next morning) and the last thing it did for the user (a proposal
  or a practice session, asked 4 hours later). It only checks in between 09:00 and 21:00 in the
  user's time zone (later than that moves to 09:00 the next morning), at most once a day, never
  within 30 minutes of the user's last message, and both questions go in one message. Users with
  daily updates get the question inside the update instead of a second message. On WhatsApp, where
  Alice can't message first after 24 hours, it asks when the user next writes. Answers are recorded
  as applications; an unanswered follow-up is dropped after 3 days. These messages need no LLM call.
- **Cold emails.** Before writing, Alice studies the startup on its own website: the home page,
  then one page each for about, product, customers, team, careers and blog (up to 7 pages), plus
  the job listing. For a listed job it finds the startup's site from the listing itself (a link
  whose address matches the company name, never a job board or LinkedIn) and says so; otherwise it
  asks for the website (`skip` writes from the listing only). A first model call turns what it
  read into a brief: what they do, what they need, specific facts to open with, and how the user's
  real CV skills match those needs (plus gaps). The user sees that brief, then the email written
  from it. The model may only use facts from those pages and the user's profile. This is free (no
  search API), so it can't read news, funding, LinkedIn or reviews, or pages that need JavaScript.
  If it can't open the site and there's no job listing, it doesn't write the email rather than make
  things up. Addresses typed by users or found in listings are only opened over http(s) on public
  hosts (private, local and reserved networks are refused, after
  every redirect too), with size and time limits.
- **Writing rules, checked in code.** Every email and proposal follows these rules, which are in the
  prompt and then enforced on the text: Nigeria is never mentioned (Alice asks the model to rewrite
  once, then removes any sentence that still names it), no em or en dashes, no links or email
  addresses the model made up (only the user's portfolio, the real job link, and addresses on pages
  Alice read), and the portfolio link is always in a cold email when the user has one. The
  portfolio comes only from the user: a GitHub, Behance, Dribbble or similar link in their CV or
  introduction, a link they send, or `portfolio <link>`. With none, Alice asks; `no portfolio` makes
  the email say the CV is attached.
- **Free-tier friendly.** About 1 to 2 LLM calls per action. All nine job sources are free.
  Remotive, Remote OK, We Work Remotely, Jobicy, the startup job pages and Hacker News are cached for 6 hours, Himalayas for 12 hours (its data
  refreshes daily) and Arbeitnow and Jooble for 1 hour. Daily digests are sent a few seconds apart. If the main LLM is rate-limited,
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
3. **Backup AI services (optional, recommended for the demo).** When one service fails or runs out
   of free quota, Alice moves straight to the next, in this order: Groq, then the fallback, then
   Z.ai, then NVIDIA. Set only the ones you want:
   - **Fallback (Gemini):** a free key from [aistudio.google.com](https://aistudio.google.com) in
     `LLM_FALLBACK_API_KEY`, with a current model name in `LLM_FALLBACK_MODEL`, such as `gemini-3.5-flash-lite`
     (new keys can't use the older `gemini-2.5` models).
   - **Z.ai:** a key from [z.ai](https://z.ai) in `ZAI_API_KEY`. The default model is the free
     `glm-4.7-flash`; set `ZAI_MODEL` to use another, such as the paid `glm-5.3-flash`.
   - **NVIDIA:** a key from [build.nvidia.com](https://build.nvidia.com) in `NVIDIA_API_KEY`. The
     default model is `qwen/qwen3-next-80b-a3b-instruct`; set `NVIDIA_MODEL` to use another.
4. **Jooble key (optional, for Nigerian listings).** Request a free key at ng.jooble.org/api/about and
   put it in `JOOBLE_API_KEY`. Each Jooble site has its own key: set `JOOBLE_HOST` to the site the key came from (`ng.jooble.org` by default, or `jooble.org` for a main-site key). Without it, Alice uses
   the other sources, which are mostly remote jobs.
   **JSearch key (optional, more local listings).** Subscribe to JSearch on RapidAPI (the free plan is 200
   requests a month) and put the key in `JSEARCH_API_KEY`. It returns Google-for-Jobs listings, including
   Nigerian boards such as MyJobMag, and each job names the board that lists it. To make the free quota last,
   results are cached for 12 hours, Alice makes at most `JSEARCH_DAILY_LIMIT` requests a day (6 by default),
   and it stops when 10 requests are left in the month. It only runs for users whose country Alice knows.
   Himalayas is searched with the user's country, so it favours remote roles open to Nigeria.
   **Startup job pages:** `STARTUP_BOARDS` lists the startups whose own job pages Alice reads, as
   `ats:board=Company`, comma-separated. `ats` is `greenhouse`, `lever` or `ashby`, and `board` is
   the name in the company's job page address (job-boards.greenhouse.io/**gitlab**,
   jobs.lever.co/**palantir**, jobs.ashbyhq.com/**supabase**). A starting list is built in; a name
   that's wrong only logs a warning. At start-up the logs show "Job source check" with how many jobs
   each source returned, so you can see which ones answered.
5. **WhatsApp (optional).** See below.
   **MyJobMag (automatic, Nigeria only).** Alice reads MyJobMag's public XML job feed (cached for an hour) for users whose country is Nigeria. Each job shows MyJobMag as the source and links back to its page. No key needed; remove `myjobmag` from `JOB_SOURCES` to turn it off.

Run it:

```bash
python main.py            # Telegram (plus WhatsApp if its settings are filled in)
python cli.py             # chat with Alice in the terminal, no Telegram needed
python cli.py --cv cv.pdf # same, starting from a CV
```

## WhatsApp (optional)

1. At [developers.facebook.com](https://developers.facebook.com) create an app, add **WhatsApp**, and
   copy the temporary access token and phone number ID into `WHATSAPP_TOKEN` and
   `WHATSAPP_PHONE_NUMBER_ID`. Copy the app secret into `WHATSAPP_APP_SECRET`. It's required: Alice
   rejects any webhook call that isn't signed with it.
2. Run Alice on a public HTTPS URL (Railway, see below, or ngrok for testing).
3. In the WhatsApp settings, set the webhook URL to `https://<your-host>/webhook`, the verify token to
   your `WHATSAPP_VERIFY_TOKEN`, and subscribe to `messages`.

WhatsApp only allows free messages within 24 hours of the user's last message. A daily push outside
that window needs a paid template, so Alice skips those and tells WhatsApp users to reply once a day.
Telegram has no such limit, so it is the main channel for daily updates.

### WhatsApp status

The WhatsApp channel is built and connected, but it is **not open to the public yet**. Telegram is
the live channel.

- **Working:** Alice runs on Railway with a public `/webhook`. Meta's verification call and a signed
  test message from the Meta dashboard both reached Alice and were accepted (HTTP 200).
- **Blocked:** Meta disabled the WhatsApp test account ("does not comply with WhatsApp Business's
  Commerce Policy", error 131031 "Business Account locked"), so no message can be sent or received
  through it, including Meta's own "Hello World" test. Alice had sent no messages. A review has to be
  requested from Meta's Business support home. This comes from Meta, not from Alice's code.
- **Needed to open it to the public later:** Meta business verification. It needs a website on a
  domain the business owns (Meta rejects free `*.vercel.app` addresses) and a document that matches
  the business name and address.
- **Once it is unlocked:** nothing in the code changes. Create a permanent System User token for
  `WHATSAPP_TOKEN` (the temporary one expires in 24 hours), register a real phone number, set
  `WHATSAPP_PHONE_NUMBER_ID` to it, and message that number.

## Deploy on Railway

Railway builds the repo's `Dockerfile` and runs Alice as one always-on service, with the SQLite
database on a Railway volume at `/data` so memory survives redeploys. Railway bills by usage.

1. In your Railway project, add a service from this GitHub repo (New > GitHub Repo). It deploys
   from `main` on every push.
2. Add a volume to the service, mounted at `/data`.
3. In the service's **Variables** tab, add these, typed in yourself (never commit them or paste
   them in a chat):
   - `LLM_API_KEY`: your Groq key
   - `TELEGRAM_BOT_TOKEN`: your bot token from @BotFather
   - `ALICE_DB_PATH` = `/data/alice.db`
   - `DEFAULT_TIMEZONE` = `Africa/Lagos`

   Add `JOOBLE_API_KEY` and the backup keys (`LLM_FALLBACK_API_KEY` with `LLM_FALLBACK_MODEL`,
   `ZAI_API_KEY`, `NVIDIA_API_KEY`) the same way if you have them. Anything else
   from `.env.example` can go there too.
4. Saving variables redeploys the service. In **Deployments > View logs** you should see
   "Telegram bot is running". Message your bot on Telegram.

Keep it to one replica: Telegram allows one polling bot per token, and the database lives on one
volume. Don't add a healthcheck path for Telegram, since Alice doesn't serve web pages in that mode.

**WhatsApp on Railway:** set the `WHATSAPP_*` variables, generate a public domain for the service
under **Settings > Networking**, and use `https://<your-domain>/webhook` as the webhook URL.
Railway sets `PORT` for you.

**Landing page:** `web/` is a static site. Deploy it separately (Netlify or Vercel, root directory
`web`), or skip it for the bot.

## Privacy and safety

- **One-to-one only.** On Telegram, Alice only works in private chats, so nobody in a group can see
  someone else's profile or CV details.
- **Startup websites.** For a cold email, Alice's server opens the startup's site and the job
  listing to read them. Nothing is sent to the startup; the user sends the email themselves.
- **CVs.** Alice reads a CV once to build the profile. The file and its full text are not stored.
- **AI providers.** Messages, profile and CV text are sent to the configured LLM provider to write
  replies, and to each backup service when the ones before it fail or run out of quota. The `privacy` command names
  every provider that is set up, and the first message points to it.
- **Retention.** Chat messages are deleted after `MESSAGE_RETENTION_DAYS` (30 by default).
  `reset confirm` deletes the user's profile, settings, messages and job history immediately.
- **Storage.** SQLite isn't encrypted by Alice. On a server, keep the database on a private volume.
- **WhatsApp duplicates.** Meta can deliver the same message more than once. Alice keeps the ids of
  messages it has handled in the database for a week, so a repeat is ignored even after a restart.
- **Daily updates** only count as sent once Telegram or WhatsApp accepts the message. Failed sends are
  retried, and Alice stops for the day if the user blocked the bot.

## Tests

```bash
python -m unittest discover -s tests -v
```

105 offline tests use a fake LLM and mocked job APIs, so no keys or network are needed. GitHub
Actions runs them on every push. They cover the introduction, CV reading (PDF and Word), search,
ranking and type filtering, proposals, cold emails (website research, the writing rules, portfolio links, refused private addresses), the agent's actions and memory, practice sessions, daily
scheduling (no repeats, delivery confirmation, retries, the WhatsApp window), check-ins (timing, answers, one message a day), reset and retention,
Telegram private-only handling, the signed WhatsApp webhook, and LLM fallback.

## Roadmap

**Now (live)**
- Telegram bot with profile memory, job search, proposals, cold emails, daily updates and practice.
- WhatsApp channel built and connected to Railway (see [WhatsApp status](#whatsapp-status)).

**Next**
- Get WhatsApp open to the public: Meta account review, business verification on an own domain, a
  permanent System User token and a registered phone number.
- Paid WhatsApp templates so daily updates can reach users outside the 24-hour window.
- Expand job search coverage, especially for Nigeria: Nigerian startups' own job pages, and local job
  boards that allow reuse of their listings, so users see more jobs near them.
- A standalone privacy policy page on the website.

**Later**
- More job sources across the rest of Africa, and more local on-site work.
- Save and track applications with reminders to follow up.
- Interview practice with a score history, and CV feedback against a specific job.
- More languages.

## Notes

- **Remotive terms.** Remotive asks apps to link back to each listing, name Remotive as the source,
  fetch at most about 4 times a day, and not resubmit its jobs to aggregators. Alice links back, names
  the source and caches for 6 hours. If you take Alice beyond the hackathon, check that its use fits
  their terms, or remove `remotive` from `JOB_SOURCES`.
- **Himalayas terms.** Show a visible Himalayas credit with a link to himalayas.app, send people to
  each job's `applicationLink`, and don't pass the jobs on to other job boards or aggregators. Alice
  does the first two and keeps the jobs inside the chat.
- **Remote OK terms.** Link back to Remote OK where its data is shown. Alice links to the Remote OK
  listing page and credits Remote OK under each job.
- **We Work Remotely terms.** Its RSS page lets anyone use the feed if links are attributed back to
  We Work Remotely, and its API terms ask that people apply through its site. Alice links to the We
  Work Remotely listing and credits it. Those API terms also say the API may not be used to build a
  job search service. Alice uses the public RSS feed, not the API, but if you take Alice beyond the
  hackathon, check with We Work Remotely or remove `weworkremotely` from `JOB_SOURCES`.
- **Jobicy terms.** Keep Jobicy as the source, link to its listing, don't present the jobs as your
  own, and fetch at most once an hour. Alice links to each Jobicy listing, credits Jobicy and caches
  for 6 hours. Remove `jobicy` from `JOB_SOURCES` to turn it off.
- **Startup job pages.** Greenhouse, Lever and Ashby publish these job board APIs so companies can
  show their own jobs anywhere. Alice links to each company's own job page and names the company as
  the source. Remove `startups` from `JOB_SOURCES` to turn it off.
- **Hacker News "Who is hiring".** Read through the free HN Search API by Algolia (no key, 10,000
  requests an hour). Each top-level comment is one company's post; Alice reads the company, role and
  place from its first line, links to the comment on Hacker News and credits it. Posts that don't
  start with that line are skipped. Remove `hn` from `JOB_SOURCES` to turn it off.
- **Scanned CVs.** Image-only PDFs have no text to read; Alice asks for a text PDF or Word file.
- **Data.** Profiles and chat history live in the SQLite file. `reset confirm` deletes a user's data.
