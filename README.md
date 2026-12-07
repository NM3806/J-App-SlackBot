# Job Application AI Agent

Slack-controlled job discovery, drafting, and application automation on a zero-cost multi-LLM stack.

## Setup

```bash
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
python -m spacy download en_core_web_lg
playwright install chromium
cp config/vault.example.json config/vault.json
```

Create `.env` with:
- `SLACK_BOT_TOKEN`
- `SLACK_APP_TOKEN`
- `GEMINI_API_KEY`
- `GROQ_API_KEY`
- `OPENROUTER_API_KEY`
- `TAVILY_API_KEY` or `SERPER_API_KEY`

Place Gmail OAuth2 `credentials.json` in the project root, then run:

```bash
python -m src.bot_slack
```

## Architecture

```
.
├── config/
│   ├── models.yaml           # litellm fallback chain (Gemini -> Groq -> OpenRouter)
│   ├── vault.example.json    # PII vault template
│   └── vault.json            # local PII values (gitignored)
├── memory/
│   ├── agent_memory.db       # SQLite store (gitignored)
│   ├── application_tracker.md
│   ├── approved_qa_bank.md
│   └── style_deltas.md
├── persona/
│   ├── master_resume.md      # local resume with PII (gitignored)
│   ├── projects_deep_dive.md
│   ├── style_guide.md
│   └── ideologies.md
└── src/
    ├── pii_shield.py         # vault + Presidio {{TOKEN}} scrubbing & local rehydration
    ├── llm_router.py         # litellm fallback router with PII shield
    ├── scraper.py            # jobspy + Tavily/Serper dorking + crawl4ai
    ├── mailer.py             # approval-gated Gmail API sender
    ├── form_filler.py        # headed Playwright vault + LLM form filler
    ├── compactor.py          # SQLite + apscheduler 60-day markdown compaction
    └── bot_slack.py          # slack-bolt Socket Mode & Block Kit approval workflows
```

