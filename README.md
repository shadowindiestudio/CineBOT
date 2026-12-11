# CINEBOT

CINEBOT is an independent Discord bot for discovering movies and TV series directly inside Discord.

> **Current Stage:** Phase 3B — CINEBOT Web Finder Foundation  
> CINEBOT connects to Discord and supports `/search`, `/help`, and `/about`. Phase 3B adds the independent **Web Finder** discovery, crawling, SQLite FTS5 indexing, and search foundation under `services/web_finder/` (disabled by default until sources are reviewed and storage is configured).

---

## Project Files

- `bot.py` — Main entry point: starts the bot, loads extensions, syncs slash commands, and handles errors and shutdown.
- `config.py` — Loads environment variables safely (`DISCORD_BOT_TOKEN`, `TMDB_API_READ_ACCESS_TOKEN`, `DISCORD_GUILD_ID`, `LOG_LEVEL`, optional Web Finder settings) and masks secrets in logs.
- `cogs/core.py` — Defines `/help` and `/about`.
- `cogs/search.py` — Defines `/search`, ranked 3-card result pages, pagination buttons, and detailed movie/TV selection views.
- `services/tmdb.py` — Calls the TMDB API, parses movie/TV metadata, and ranks results using deterministic Python matching.
- `services/web_finder/` — Independent Web Finder foundation (`categories.py`, `sources.py`, `security.py`, `discovery.py`, `crawler.py`, `indexer.py`, `search.py`, `runner.py`).
- `requirements.txt` — Lists Python packages (`discord.py`, `aiohttp`, `python-dotenv`).
- `.env.example` — Environment variable template with safe placeholders only.
- `.gitignore` — Keeps `.env`, local `.db`/`.sqlite` files, and Python cache files out of GitHub.
- `tests/` — Automated unit and structural tests (using mocked network/API responses; no live keys needed).

---

## Deploying & Updating on Bot-Hosting.net (Android Phone Guide)

### Step 1: Get Your TMDB API Read Access Token

1. Sign in or create a free account at [themoviedb.org](https://www.themoviedb.org/) using your phone's browser.
2. Open your **Account Settings** -> **API** and request/view your API credentials.
3. Copy the **API Read Access Token** (the long token used for Bearer authentication — *not* the short API Key).
4. Keep this token private. Never paste it into chat, code files, or GitHub.

### Step 2: Update Your GitHub Repository

1. Upload/push the updated repository files (`bot.py`, `config.py`, `requirements.txt`, `cogs/`, `services/`, `tests/`, `.env.example`, `README.md`) to your GitHub repo.
2. Double-check that no `.env` file or real tokens exist in GitHub.

### Step 3: Add the Secret in Bot-Hosting.net

1. Open your server dashboard on **Bot-Hosting.net** in your mobile browser.
2. Keep your existing `DISCORD_BOT_TOKEN` unchanged.
3. Open the **Environment** (or **Variables / Secrets**) section and add:
   - `TMDB_API_READ_ACCESS_TOKEN` = *(paste your TMDB API Read Access Token)*
4. Ensure your startup configuration still uses:
   - Install packages from `requirements.txt` (`discord.py`, `aiohttp`, `python-dotenv`)
   - Main/entry file: `bot.py`
5. Pull/sync the updated files from GitHub and **Restart** your bot on Bot-Hosting.net.

---

## How to Test

1. Check your Bot-Hosting.net console logs for:
   - `TMDB integration: configured.`
   - `Loaded extension: cogs.core`
   - `Loaded extension: cogs.search`
   - `Synced 3 slash command(s)...: /help, /about, /search`
   - `CINEBOT is online as ...`
2. In your Discord server:
   - Run `/help` and verify it lists `/search`, `/help`, and `/about`.
   - Run `/about` and verify the independent-project disclaimer and TMDB attribution appear.
   - Run `/search query: Interstellar`:
     - Verify up to 3 movie/TV cards appear with posters, year, type, genre, director/creator, runtime, and rating.
     - Tap **Next ▶** and **◀ Previous** to move between pages.
     - Tap a **Select** button to open the full detail embed (with overview and main cast) while the original search cards stay usable.
     - Have another server member try tapping your buttons and verify CINEBOT politely asks them to start their own `/search`.
