# Job Application AI Agent

Slack-controlled job discovery, drafting, and form-prep agent on a zero-cost multi-LLM stack.

## Docker Setup (Ubuntu / GCP e2-micro)

```bash
cp .env.example .env
cp config/vault.example.json config/vault.json
cp persona/master_resume.example.md persona/master_resume.md
mkdir -p memory resumes
touch token.json
docker compose up -d --build
```

View logs:

```bash
docker compose logs -f job-agent
```

## Required Secrets

- `.env`: `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN`, `GEMINI_API_KEY`, `GROQ_API_KEY`, `OPENROUTER_API_KEY`, `TAVILY_API_KEY` or `SERPER_API_KEY`
- `config/vault.json`: local PII fields and `resumes` paths
- `persona/master_resume.md`: local resume markdown
- `credentials.json` & `token.json`: Gmail OAuth2 client secrets and token (generate `token.json` locally before copying to headless VM)

## Slack App

Import [slack_manifest.json](slack_manifest.json) at `api.slack.com/apps` -> **Create New App** -> **From a manifest**, then enable Socket Mode and generate `SLACK_APP_TOKEN` (`connections:write`).

## Architecture

```
.
├── config/       (models.yaml, vault.example.json, vault.json)
├── memory/       (agent_memory.db, application_tracker.md, approved_qa_bank.md, style_deltas.md)
├── persona/      (master_resume.example.md, master_resume.md, projects_deep_dive.md, style_guide.md, ideologies.md)
├── resumes/      (PDF resumes mounted into /app/resumes)
├── src/          (pii_shield.py, llm_router.py, scraper.py, mailer.py, form_prep.py, compactor.py, bot_slack.py)
├── Dockerfile
├── docker-compose.yml
└── slack_manifest.json
```
