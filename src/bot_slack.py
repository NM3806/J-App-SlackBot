import json
import os
import re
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


def _resume_pool() -> dict[str, str]:
    pool = shield.vault.get("resumes")
    if isinstance(pool, dict) and pool:
        return {str(k): str(v).strip() for k, v in pool.items() if str(v).strip()}
    single = (shield.vault.get("resume_path") or "").strip()
    return {"default": single} if single else {}


def _resolve_resume_path(resume_key: str = "") -> str | None:
    pool = _resume_pool()
    if not pool:
        return None
    key = resume_key if resume_key in pool else next(iter(pool))
    path = pool.get(key, "")
    return path if path and Path(path).exists() else None


def _crawl_context(url: str, fallback: str) -> str:
    if not url:
        return fallback
    crawled = ""
    try:
        crawled = scraper.crawl_sync(url).strip()
    except Exception:
        crawled = ""

    head = crawled[:500].lower()
    is_blocked = "linkedin.com" in url.lower() and (
        len(crawled) < 200 or "sign in" in head or "join linkedin" in head
    )
    if (not crawled or is_blocked):
        try:
            hits = scraper.dork_jobs(url, num_results=3)
            snippets = "\n".join(h.get("description", "") for h in hits if h.get("description"))
            if snippets.strip():
                crawled = snippets.strip()
        except Exception:
            pass

    return crawled[:6000] if crawled else fallback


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


def _draft_from_url(url: str, notes: str = "") -> dict:
    jd_text = _crawl_context(url, notes or url)
    emails = re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", jd_text)
    found_email = emails[0] if emails else "set-recipient@company.com"
    persona = _load_persona()
    memory = compactor.get_recent_context()
    prompt = (
        "Extract job details from the posting below and write a concise, tailored application email "
        "following the style guide. Return ONLY valid JSON with keys: "
        '{"company": "", "role": "", "recipient": "", "subject": "", "body": ""}. '
        f'If no recipient email is in the posting, set "recipient" to "{found_email}".\n\n'
        f"Persona:\n{persona}\n\n"
        f"Memory:\n{memory}\n\n"
        f"Extra Notes: {notes}\n"
        f"Job URL: {url}\n"
        f"Job Posting Content:\n{jd_text}"
    )
    raw = router.complete([{"role": "user", "content": prompt}], scrub_pii=True).strip()
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.DOTALL).strip()
    try:
        data = json.loads(cleaned)
        return {
            "company": str(data.get("company") or "Unknown"),
            "role": str(data.get("role") or "Role"),
            "recipient": str(data.get("recipient") or found_email),
            "subject": str(data.get("subject") or "Job Application"),
            "body": str(data.get("body") or raw),
        }
    except Exception:
        return {
            "company": "Unknown",
            "role": "Role",
            "recipient": found_email,
            "subject": "Job Application",
            "body": raw,
        }


def _approval_blocks(app_id: int, to: str, subject: str, body: str, resume_key: str = "") -> list[dict]:
    payload = json.dumps({"app_id": app_id})
    pool = _resume_pool()
    active_key = resume_key if resume_key in pool else (next(iter(pool)) if pool else "none")
    elements: list[dict] = [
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
            "value": payload,
        },
    ]
    if pool:
        options = [
            {
                "text": {"type": "plain_text", "text": k},
                "value": json.dumps({"app_id": app_id, "key": k}),
            }
            for k in pool
        ]
        initial = next((o for o in options if o["text"]["text"] == active_key), options[0])
        elements.append(
            {
                "type": "static_select",
                "action_id": "select_resume",
                "placeholder": {"type": "plain_text", "text": "Select Resume"},
                "initial_option": initial,
                "options": options,
            }
        )
    return [
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": f"*To:* `{to}`\n*Subject:* {subject}\n*Resume:* `{active_key}`\n\n{body}",
            },
        },
        {
            "type": "actions",
            "elements": elements,
        },
    ]


def _post_error(client, channel_id: str | None, respond, exc: Exception) -> None:
    msg = f"Error: `{exc}`"
    if channel_id:
        client.chat_postMessage(channel=channel_id, text=msg)
    elif respond:
        respond(msg)


@app.command("/discover")
def handle_discover(ack, respond, say, command, client):
    ack()
    channel_id = command.get("channel_id")
    try:
        raw = (command.get("text") or "").strip()
        parts = [p.strip() for p in raw.split("|")]
        role = parts[0] if parts and parts[0] else "Software Engineer"
        location = parts[1] if len(parts) > 1 else ""
        dork = f'site:greenhouse.io OR site:lever.co OR site:ashbyhq.com "{role}"'

        jobs = scraper.discover(role=role, location=location, dork_query=dork, results_wanted=5)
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
            meta = json.dumps({"app_id": app_id})
            blocks.append(
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": f"*{job.get('title')}* — {job.get('company')}\n{job.get('url')}",
                    },
                }
            )
            blocks.append(
                {
                    "type": "actions",
                    "elements": [
                        {
                            "type": "button",
                            "text": {"type": "plain_text", "text": "Fill Form"},
                            "action_id": "fill_job_form",
                            "value": meta,
                        },
                        {
                            "type": "button",
                            "text": {"type": "plain_text", "text": "Draft Email"},
                            "action_id": "draft_job_email",
                            "value": meta,
                        },
                    ],
                }
            )
        say(text=f"Discovered jobs for {role}", blocks=blocks)
    except Exception as exc:
        _post_error(client, channel_id, respond, exc)


def _handle_url_draft(url: str, notes: str, say) -> None:
    draft = _draft_from_url(url, notes)
    app_id = compactor.log_application(
        company=draft["company"],
        role=draft["role"],
        url=url,
        source="url",
        status="drafted",
    )
    compactor.save_draft(app_id, draft["recipient"], draft["subject"], draft["body"])
    say(
        text=f"Draft for {draft['company']} — {draft['role']}",
        blocks=_approval_blocks(app_id, draft["recipient"], draft["subject"], draft["body"]),
    )


@app.command("/draft")
def handle_draft(ack, respond, say, command, client):
    ack()
    channel_id = command.get("channel_id")
    try:
        raw = (command.get("text") or "").strip()
        parts = [p.strip() for p in raw.split("|")]
        if parts and parts[0].startswith(("http://", "https://")):
            notes = " | ".join(parts[1:]) if len(parts) > 1 else ""
            _handle_url_draft(parts[0], notes, say)
            return
        if len(parts) < 3:
            respond("Usage: `/draft <url>` or `/draft recipient@example.com | Subject | Context`")
            return

        to, subject, context = parts[0], parts[1], " | ".join(parts[2:])
        body = _draft_email(to, subject, context)
        app_id = compactor.log_application(company=to, role=subject, source="email", status="drafted")
        compactor.save_draft(app_id, to, subject, body)
        say(text=f"Draft for {to}: {subject}", blocks=_approval_blocks(app_id, to, subject, body))
    except Exception as exc:
        _post_error(client, channel_id, respond, exc)


@app.command("/appstas")
def handle_status(ack, respond, command, client):
    ack()
    try:
        counts = compactor.get_status_counts()
        if not counts:
            respond("No applications tracked yet.")
            return
        lines = [f"• *{k}*: {v}" for k, v in sorted(counts.items())]
        respond("\n".join(["*Application Status:*", *lines]))
    except Exception as exc:
        _post_error(client, command.get("channel_id"), respond, exc)


@app.command("/compact")
def handle_compact(ack, respond, command, client):
    ack()
    try:
        compactor.compact(days=60)
        counts = compactor.get_status_counts()
        total = sum(counts.values())
        respond(f"Memory compacted. Tracked applications: {total}.")
    except Exception as exc:
        _post_error(client, command.get("channel_id"), respond, exc)


@app.action("draft_job_email")
def handle_draft_job_email(ack, body, client, respond):
    ack()
    channel_id = body.get("channel", {}).get("id")
    try:
        app_id = json.loads(body["actions"][0]["value"])["app_id"]
        row = compactor.get_application(app_id)
        if not row:
            return
        jd_context = _crawl_context(row["url"], f"{row['role']} at {row['company']}")
        subject = f"Application: {row['role']} at {row['company']}"
        recipient = row.get("recipient") or "set-recipient@company.com"
        draft_body = _draft_email(recipient, subject, jd_context)
        compactor.save_draft(app_id, recipient, subject, draft_body)
        client.chat_postMessage(
            channel=channel_id,
            text=f"Draft for {row['role']}",
            blocks=_approval_blocks(app_id, recipient, subject, draft_body),
        )
    except Exception as exc:
        _post_error(client, channel_id, respond, exc)


@app.action("select_resume")
def handle_select_resume(ack, body, client, respond):
    ack()
    channel_id = body.get("channel", {}).get("id")
    try:
        selected = json.loads(body["actions"][0]["selected_option"]["value"])
        app_id, key = selected["app_id"], selected["key"]
        compactor.update_resume_key(app_id, key)
        row = compactor.get_application(app_id)
        if not row:
            return
        blocks = _approval_blocks(app_id, row["recipient"], row["subject"], row["draft_body"], key)
        msg_ts = body.get("message", {}).get("ts")
        if msg_ts:
            client.chat_update(
                channel=channel_id,
                ts=msg_ts,
                text=f"Draft for {row['recipient']}: {row['subject']}",
                blocks=blocks,
            )
    except Exception as exc:
        _post_error(client, channel_id, respond, exc)


@app.action("approve_send_email")
def handle_approve_send(ack, body, client, respond):
    ack()
    channel_id = body.get("channel", {}).get("id")
    try:
        app_id = json.loads(body["actions"][0]["value"])["app_id"]
        row = compactor.get_application(app_id)
        if not row:
            return
        mailer.send_email(
            to=row["recipient"],
            subject=row["subject"],
            body=row["draft_body"],
            attachment_path=_resolve_resume_path(row.get("resume_key", "")),
            approved=True,
        )
        compactor.update_application_status(app_id, "applied")
        msg_ts = body.get("message", {}).get("ts")
        if msg_ts:
            client.chat_update(
                channel=channel_id,
                ts=msg_ts,
                text=f"Sent to {row['recipient']} ({row['subject']})",
                blocks=[],
            )
        else:
            respond(text=f"Sent to {row['recipient']} ({row['subject']})", replace_original=True)
    except Exception as exc:
        _post_error(client, channel_id, respond, exc)


@app.action("reject_email_draft")
def handle_reject_draft(ack, body, client, respond):
    ack()
    channel_id = body.get("channel", {}).get("id")
    try:
        app_id = json.loads(body["actions"][0]["value"])["app_id"]
        compactor.update_application_status(app_id, "rejected")
        msg_ts = body.get("message", {}).get("ts")
        if msg_ts:
            client.chat_update(
                channel=channel_id,
                ts=msg_ts,
                text="Draft rejected.",
                blocks=[],
            )
        else:
            respond(text="Draft rejected.", replace_original=True)
    except Exception as exc:
        _post_error(client, channel_id, respond, exc)


@app.action("edit_email_draft")
def handle_edit_modal(ack, body, client, respond):
    ack()
    channel_id = body.get("channel", {}).get("id")
    try:
        app_id = json.loads(body["actions"][0]["value"])["app_id"]
        row = compactor.get_application(app_id)
        if not row:
            return
        meta = {
            "app_id": app_id,
            "channel_id": channel_id,
            "message_ts": body.get("message", {}).get("ts", ""),
        }
        client.views_open(
            trigger_id=body["trigger_id"],
            view={
                "type": "modal",
                "callback_id": "submit_edited_email",
                "private_metadata": json.dumps(meta),
                "title": {"type": "plain_text", "text": "Edit Draft"},
                "submit": {"type": "plain_text", "text": "Save Draft"},
                "blocks": [
                    {
                        "type": "input",
                        "block_id": "recipient_block",
                        "label": {"type": "plain_text", "text": "Recipient Email"},
                        "element": {
                            "type": "plain_text_input",
                            "action_id": "recipient_input",
                            "initial_value": row["recipient"],
                        },
                    },
                    {
                        "type": "input",
                        "block_id": "subject_block",
                        "label": {"type": "plain_text", "text": "Subject"},
                        "element": {
                            "type": "plain_text_input",
                            "action_id": "subject_input",
                            "initial_value": row["subject"],
                        },
                    },
                    {
                        "type": "input",
                        "block_id": "body_block",
                        "label": {"type": "plain_text", "text": "Email Body"},
                        "element": {
                            "type": "plain_text_input",
                            "action_id": "body_input",
                            "multiline": True,
                            "initial_value": row["draft_body"],
                        },
                    },
                ],
            },
        )
    except Exception as exc:
        _post_error(client, channel_id, respond, exc)


@app.view("submit_edited_email")
def handle_edited_submission(ack, body, client):
    ack()
    meta = json.loads(body["view"]["private_metadata"])
    try:
        values = body["view"]["state"]["values"]
        edited_recipient = values["recipient_block"]["recipient_input"]["value"]
        edited_subject = values["subject_block"]["subject_input"]["value"]
        edited_body = values["body_block"]["body_input"]["value"]
        row = compactor.get_application(meta["app_id"])
        if not row:
            return
        compactor.log_style_delta(row["draft_body"], edited_body, note="Slack modal edit")
        compactor.save_draft(meta["app_id"], edited_recipient, edited_subject, edited_body)
        blocks = _approval_blocks(
            meta["app_id"],
            edited_recipient,
            edited_subject,
            edited_body,
            row.get("resume_key", ""),
        )
        if meta.get("message_ts"):
            client.chat_update(
                channel=meta["channel_id"],
                ts=meta["message_ts"],
                text=f"Draft for {edited_recipient}: {edited_subject}",
                blocks=blocks,
            )
        else:
            client.chat_postMessage(
                channel=meta["channel_id"],
                text=f"Draft for {edited_recipient}: {edited_subject}",
                blocks=blocks,
            )
    except Exception as exc:
        _post_error(client, meta.get("channel_id"), None, exc)


@app.action("fill_job_form")
def handle_fill_form(ack, body, client, respond):
    ack()
    channel_id = body.get("channel", {}).get("id")
    try:
        app_id = json.loads(body["actions"][0]["value"])["app_id"]
        row = compactor.get_application(app_id)
        if not row or not row.get("url"):
            return
        jd_context = _crawl_context(row["url"], f"{row['role']} at {row['company']}")
        result = filler.fill(
            url=row["url"],
            job_context=jd_context,
            resume_path=_resolve_resume_path(row.get("resume_key", "")),
        )
        for q, a in result["custom"].items():
            compactor.log_qa(q, a, company=row["company"])
        compactor.update_application_status(app_id, "applied")
        client.chat_postMessage(
            channel=channel_id,
            text=f"Filled form for *{row['role']}* ({len(result['static'])} static, {len(result['custom'])} custom fields).",
        )
    except Exception as exc:
        _post_error(client, channel_id, respond, exc)


if __name__ == "__main__":
    compactor.start_scheduler()
    SocketModeHandler(app, os.getenv("SLACK_APP_TOKEN")).start()
