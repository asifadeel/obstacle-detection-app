# Personal AI Agent (Telegram)

A personal assistant you chat with on Telegram. It helps with:

- **Studies**: explanations, summaries, flashcards, practice questions, revision plans. Send a PDF or a photo of your notes with a question as the caption.
- **Personal assistance**: remembers tasks, deadlines and notes between conversations.
- **Research**: finds and summarises sources (needs web access, see below).
- **Coding**: writes, runs and debugs code in its own sandbox, and sends back any files it creates.

It runs on **Claude Managed Agents**: Anthropic runs the agent loop and a private sandbox (bash, files, Python) for each conversation. This bot is the bridge between that and Telegram.

## How it works

| Part | What it does |
|---|---|
| `setup_agent.py` | Run once. Creates the agent (model, instructions, tools), its sandbox environment, and a memory store. Saves the IDs to `state.json`. Re-run it after you edit the instructions in `config.py`. |
| `bot.py` | The Telegram bot. Each chat gets one long-lived agent session; `/new` starts a fresh one. |
| `config.py` | Model, system prompt (the agent's instructions) and the spend cap. |

Risky actions pause and the bot asks you with **Allow / Deny** buttons. Unanswered requests are denied after 5 minutes. Only your Telegram account (`TELEGRAM_OWNER_ID`) can use the bot.

## Setup

1. **Anthropic API key**: create one at https://platform.claude.com (Settings, API keys) and add billing credit.
2. **Telegram bot**: in Telegram, message **@BotFather**, send `/newbot`, and copy the token.
3. **Your Telegram user ID**: message **@userinfobot** and copy the number.
4. Install and configure:

```bash
cd agent
```

```bash
pip install -r requirements.txt
```

```bash
cp .env.example .env
```

   Then put your three values in `.env`.

5. Create the agent (pick one):

```bash
python setup_agent.py
```

```bash
python setup_agent.py --web
```

   `--web` turns on web search and web page fetching for research. It also gives the agent's sandbox **unrestricted internet access**, so don't upload secrets or sensitive files to it. Without `--web`, the sandbox can only reach package registries (pip, npm, ...) and the agent works from its own knowledge plus the files you send.

6. Start the bot and message it on Telegram:

```bash
python bot.py
```

The bot only answers while `bot.py` is running. To keep it up 24/7, run it on an always-on machine (a small VPS, a Raspberry Pi, or a free-tier cloud VM).

## Commands

- `/start`: what the bot can do
- `/new`: start a fresh conversation (saved notes and tasks are kept)

## Costs

You pay for Claude tokens plus sandbox running time ($0.08 per hour while the agent is working). Each conversation has a hard spend cap, `SESSION_BUDGET_CENTS` in `.env` (default 500 = $5). When it's reached, the bot tells you to send `/new`.

To cut costs, change `MODEL` in `config.py` to `claude-sonnet-5-5` (about half the price) and re-run `setup_agent.py`.

You can see every conversation, its tool calls and its cost in the Claude Console under Sessions.

## Customising

Edit `SYSTEM_PROMPT` in `config.py` (for example, add your courses or how you like explanations), then re-run `python setup_agent.py`. This updates the same agent to a new version. New conversations use the new version; send `/new` to switch.
