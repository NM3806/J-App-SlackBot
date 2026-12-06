import json
import os
from pathlib import Path
from dotenv import load_dotenv
from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler
from src.compactor import MemoryCompactor
from src.form_filler import FormFiller
from src.llm_router import LLMRouter
from src.mailer import GmailMailer
from src.pii_shield import PIIShield
from src.scraper import JobScraper


load_dotenv()

app = App(token=os.getenv("SLACK_BOT_TOKEN"))
shield = PIIShield()
router = LLMRouter(shield=shield)
compactor = MemoryCompactor(router=router)
scraper = JobScraper()
mailer = GmailMailer()
filler = FormFiller(router=router)


def _load_persona() -> str:
    parts = []
    for name in ("master_resume.md", "projects_deep_dive.md", "style_guide.md", "ideologies.md"):
        path = Path("persona") / name
        if path.exists():
            parts.append(path.read_text(encoding="utf-8").strip())
    return "\n\n".join(parts)


def _draft_email(to: str, subject: str, context: str) -> str:
    persona = _load_persona()
    memory = compactor.get_recent_context()
    prompt = (
        "Write a concise, high-signal job application email following the style guide.\n\n"
        f"Persona:\n{persona}\n\n"
        f"Memory:\n{memory}\n\n"
        f"Recipient: {to}\nSubject: {subject}\nContext: {context}"
    )
    return router.complete([{"role": "user", "content": prompt}], scrub_pii=True)


def _approval_blocks(app_id: int, to: str, subject: str, body: str) -> list[dict]:
    payload = json.dumps({"app_id": app_id, "to": to, "subject": subject, "body": body})
    return [
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": f"*To:* `{to}`\n*Subject:* {subject}\n\n{body}",
            },
        },
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Approve & Send"},
                    "style": "primary",
                    "action_id": "approve_send_email",
                    "value": payload,
                },
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Edit"},
                    "action_id": "edit_email_draft",
                    "value": payload,
                },
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Reject"},
                    "style": "danger",
                    "action_id": "reject_email_draft",
                    "value": json.dumps({"app_id": app_id}),
                },
            ],
        },
    ]


@app.command("/discover")
def handle_discover(ack, respond, command):
    ack()
    raw = (command.get("text") or "").strip()
    parts = [p.strip() for p in raw.split("|")]
    role = parts[0] if parts and parts[0] else "Software Engineer"
    location = parts[1] if len(parts) > 1 else ""

    jobs = scraper.discover(role=role, location=location, results_wanted=5)
    if not jobs:
        respond(f"No jobs found for `{role}`.")
        return

    blocks = []
    for job in jobs[:5]:
        app_id = compactor.log_application(
            company=job.get("company") or "Unknown",
            role=job.get("title") or role,
            url=job.get("url") or "",
            source=job.get("source") or "",
            status="discovered",
        )
        meta = json.dumps({"app_id": app_id, "url": job.get("url", ""), "title": job.get("title", "")})
        blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"*{job.get('title')}* — {job.get('company')}\n{job.get('url')}",
                },
                "accessory": {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Fill Form"},
                    "action_id": "fill_job_form",
                    "value": meta,
                },
            }
        )
    respond(blocks=blocks)


@app.command("/draft")
def handle_draft(ack, respond, command):
    ack()
    raw = (command.get("text") or "").strip()
    parts = [p.strip() for p in raw.split("|")]
    if len(parts) < 3:
        respond("Usage: `/draft recipient@example.com | Subject | Role or company context`")
        return

    to, subject, context = parts[0], parts[1], " | ".join(parts[2:])
    body = _draft_email(to, subject, context)
    app_id = compactor.log_application(company=to, role=subject, source="email", status="drafted")
    respond(blocks=_approval_blocks(app_id, to, subject, body))


@app.action("approve_send_email")
def handle_approve_send(ack, body, client):
    ack()
    data = json.loads(body["actions"][0]["value"])
    mailer.send_email(
        to=data["to"],
        subject=data["subject"],
        body=data["body"],
        approved=True,
    )
    compactor.update_application_status(data["app_id"], "applied")
    client.chat_update(
        channel=body["channel"]["id"],
        ts=body["message"]["ts"],
        text=f"Sent to {data['to']} ({data['subject']})",
        blocks=[],
    )


@app.action("reject_email_draft")
def handle_reject_draft(ack, body, client):
    ack()
    data = json.loads(body["actions"][0]["value"])
    compactor.update_application_status(data["app_id"], "rejected")
    client.chat_update(
        channel=body["channel"]["id"],
        ts=body["message"]["ts"],
        text="Draft rejected.",
        blocks=[],
    )


@app.action("edit_email_draft")
def handle_edit_modal(ack, body, client):
    ack()
    data = json.loads(body["actions"][0]["value"])
    data["channel_id"] = body["channel"]["id"]
    data["message_ts"] = body["message"]["ts"]
    client.views_open(
        trigger_id=body["trigger_id"],
        view={
            "type": "modal",
            "callback_id": "submit_edited_email",
            "private_metadata": json.dumps(data),
            "title": {"type": "plain_text", "text": "Edit Draft"},
            "submit": {"type": "plain_text", "text": "Save Draft"},
            "blocks": [
                {
                    "type": "input",
                    "block_id": "body_block",
                    "label": {"type": "plain_text", "text": "Email Body"},
                    "element": {
                        "type": "plain_text_input",
                        "action_id": "body_input",
                        "multiline": True,
                        "initial_value": data["body"],
                    },
                }
            ],
        },
    )


@app.view("submit_edited_email")
def handle_edited_submission(ack, body, client):
    ack()
    meta = json.loads(body["view"]["private_metadata"])
    edited_body = body["view"]["state"]["values"]["body_block"]["body_input"]["value"]
    compactor.log_style_delta(meta["body"], edited_body, note="Slack modal edit")
    client.chat_update(
        channel=meta["channel_id"],
        ts=meta["message_ts"],
        blocks=_approval_blocks(meta["app_id"], meta["to"], meta["subject"], edited_body),
    )


@app.action("fill_job_form")
def handle_fill_form(ack, body, client):
    ack()
    data = json.loads(body["actions"][0]["value"])
    url = data.get("url")
    if not url:
        return
    result = filler.fill(url=url, job_context=data.get("title", ""))
    for q, a in result["custom"].items():
        compactor.log_qa(q, a, company=data.get("title", ""))
    compactor.update_application_status(data["app_id"], "applied")
    client.chat_postMessage(
        channel=body["channel"]["id"],
        text=f"Filled form for *{data.get('title')}* ({len(result['static'])} static, {len(result['custom'])} custom fields).",
    )


if __name__ == "__main__":
    compactor.start_scheduler()
    SocketModeHandler(app, os.getenv("SLACK_APP_TOKEN")).start()

