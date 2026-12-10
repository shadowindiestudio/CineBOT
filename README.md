# CINEBOT

CINEBOT is an independent Discord bot for discovering movies and screen content directly inside Discord.

> **Current Stage:** Foundation Milestone (Phase 2)  
> CINEBOT connects to Discord and responds to `/help` and `/about`. Movie search, movie cards, web resource DMs, and caching will be added in later stages.

---

## Project Files

- `bot.py` — Starts the bot, loads commands, syncs slash commands, and handles errors and shutdown cleanly.
- `config.py` — Reads environment variables safely and prevents secrets from appearing in logs.
- `cogs/core.py` — Defines the `/help` and `/about` slash commands.
- `requirements.txt` — Lists the Python packages needed to run CINEBOT (`discord.py` and `python-dotenv`).
- `.env.example` — Shows the environment variable names without any real secrets.
- `.gitignore` — Prevents `.env`, local cache files, and Python temporary files from being uploaded to GitHub.
- `tests/test_bot_foundation.py` — Automated checks for configuration, secret redaction, and bot structure.

---

## Mobile-Friendly Setup Guide (No Laptop Required)

You can set up and test CINEBOT using your Android phone's web browser (Chrome or Firefox).

### Step 1: Create Your Bot in Discord

1. Open [Discord Developer Portal](https://discord.com/developers/applications) in your mobile browser.
2. Tap **New Application**, name it **CINEBOT**, accept the terms, and tap **Create**.
3. Open the menu and tap **Bot**.
4. Tap **Reset Token** (or **View Token**) and copy the **Bot Token** somewhere safe temporarily (like a private password manager).
   - **Important:** Never paste this token into GitHub, Discord chat, or code files.
   - If you ever accidentally share it, tap **Reset Token** immediately to invalidate the old one.
5. On the **Bot** page, leave Privileged Gateway Intents turned **off** for now (CINEBOT only needs default permissions for `/help` and `/about`).

### Step 2: Invite CINEBOT to a Test Server

1. In the Developer Portal, open **OAuth2** -> **URL Generator**.
2. Under **Scopes**, check:
   - `bot`
   - `applications.commands`
3. Under **Bot Permissions**, check:
   - `Send Messages`
   - `Embed Links`
4. Copy the generated URL at the bottom, open it in a new browser tab, pick a private test Discord server where you are an admin, and tap **Authorize**.

### Step 3: Put the Code on GitHub

1. Upload these project files to a **GitHub** repository (keep `.env` out of GitHub—only `.env.example` belongs in the repo).
2. Double-check that your real bot token is **not** in any file in the repository.

### Step 4: Configure Secrets and Run in Cloud Hosting

Pick any Python-capable cloud host with a web dashboard (for example, Railway, Koyeb, Render worker, or a Python VPS/host):

1. Connect your GitHub repository to the cloud host.
2. Set the install command to:
   ```text
   pip install -r requirements.txt
   ```
3. Set the start command to:
   ```text
   python bot.py
   ```
   *(Make sure it runs as a background worker/process, not a website.)*
4. Open the host's **Environment Variables** / **Secrets** section in your phone browser and add:
   - `DISCORD_BOT_TOKEN` = *(paste your Discord Bot Token)*
   - `LOG_LEVEL` = `INFO` *(optional)*
   - `DISCORD_GUILD_ID` = *(optional: your test Discord server's numeric ID for instant slash-command updates while testing)*
5. Start/deploy the service and open the **Logs** tab.

---

## How to Test

1. In your cloud host's **Logs** tab, look for messages like:
   - `Starting CINEBOT (log level: INFO)...`
   - `Loaded extension: cogs.core`
   - `Synced 2 slash command(s)...`
   - `CINEBOT is online as ...`
2. Open the Discord app on your phone and go to your test server.
3. Type `/help` and send it. You should see an embed explaining what CINEBOT does now and what is planned next.
4. Type `/about` and send it. You should see an embed describing CINEBOT and its independent-project disclaimer.
   - *Note:* If you left `DISCORD_GUILD_ID` blank, global slash commands can take up to 1 hour to appear across Discord. Setting `DISCORD_GUILD_ID` to your test server ID makes them appear right away.
