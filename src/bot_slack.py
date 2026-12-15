import json
import os
import re
from pathlib import Path
from urllib.parse import quote
from dotenv import load_dotenv
from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler
from src.compactor import MemoryCompactor
from src.form_prep import FormPrep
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
form_prep = FormPrep(router=router, scraper=scraper)


def _resume_pool() -> dict[str, str]:
    pool = shield.vault.get("resumes")
    if isinstance(pool, dict) and pool:
        valid = {str(k): str(v).strip() for k, v in pool.items() if str(v).strip() and Path(str(v).strip()).exists()}
        if valid:
            return valid
    single = (shield.vault.get("resume_path") or "").strip()
    if single and Path(single).exists():
        return {"default": single}
    discovered = {}
    for pdf in sorted(Path("persona").glob("*.pdf")):
        label = pdf.stem.removeprefix("resume_") or pdf.stem
        discovered[label] = str(pdf)
    return discovered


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


PERSONAL_EMAIL_DOMAINS = {
    "gmail.com",
    "yahoo.com",
    "outlook.com",
    "hotmail.com",
    "icloud.com",
    "proton.me",
    "protonmail.com",
}


def _clean_subject(subject: str) -> str:
    cleaned = re.sub(r"^(?:subject\s*:\s*)+", "", subject.strip(), flags=re.IGNORECASE)
    cleaned = re.sub(r"[*_`#{}]+", "", cleaned).replace("\r", " ").replace("\n", " ")
    return cleaned.strip()


def _clean_body(body: str) -> str:
    cleaned = re.sub(r"\{\*\*(.*?)\*\*\}", r"\1", body)
    cleaned = re.sub(r"\*\*(.*?)\*\*", r"\1", cleaned)
    cleaned = re.sub(r"^#{1,6}\s+", "", cleaned, flags=re.MULTILINE)
    return cleaned.strip()


def _company_url_from_email(email: str) -> str:
    if "@" not in email:
        return ""
    domain = email.split("@", 1)[1].strip().lower()
    if not domain or domain in PERSONAL_EMAIL_DOMAINS:
        return ""
    return f"https://{domain}"


def _load_style_deltas() -> str:
    path = Path("memory") / "style_deltas.md"
    return path.read_text(encoding="utf-8").strip() if path.exists() else ""


def _parse_json_response(raw: str) -> dict:
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.DOTALL).strip()
    return json.loads(cleaned)


def _draft_email(
    to: str,
    subject_hint: str,
    context: str,
    site_context: str = "",
) -> tuple[str, str]:
    persona = _load_persona()
    style_deltas = _load_style_deltas()
    prompt = (
        "Draft a concise, natural, conversational job application email in the candidate's voice "
        "matching the style guide and reference example. Avoid rigid boilerplate or mentioning any other company. "
        'Return ONLY valid JSON: {"subject": "<Role> - <Full Name>", "body": "..."}. '
        "Do not put 'Subject:' or markdown in the subject field.\n\n"
        f"Persona & Style Guide:\n{persona}\n\n"
        f"Style Deltas:\n{style_deltas}\n\n"
        f"Recipient: {to}\n"
        f"Role / Subject Hint: {subject_hint}\n"
        f"Job Context: {context}\n"
        f"Live Company Site Context:\n{site_context or 'None'}"
    )
    raw = router.complete([{"role": "user", "content": prompt}], scrub_pii=True).strip()
    try:
        data = _parse_json_response(raw)
        clean_subj = _clean_subject(str(data.get("subject") or subject_hint))
        body = _clean_body(str(data.get("body") or raw))
        return clean_subj, body
    except Exception:
        return _clean_subject(subject_hint), _clean_body(raw)


def _draft_from_url(url: str, notes: str = "") -> dict:
    jd_text = _crawl_context(url, notes or url)
    emails = re.findall(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", jd_text)
    found_email = emails[0] if emails else "set-recipient@company.com"
    persona = _load_persona()
    style_deltas = _load_style_deltas()
    prompt = (
        "Extract job details from the posting below and write a concise, natural, conversational application email "
        "in the candidate's voice matching the style guide and reference example. "
        "Avoid rigid boilerplate or mentioning any other company. "
        'Return ONLY valid JSON: {"company": "", "role": "", "recipient": "", "subject": "<Role> - <Full Name>", "body": ""}. '
        "Do not put 'Subject:' or markdown in the subject field. "
        f'If no recipient email is in the posting, set "recipient" to "{found_email}".\n\n'
        f"Persona & Style Guide:\n{persona}\n\n"
        f"Style Deltas:\n{style_deltas}\n\n"
        f"Extra Notes: {notes}\n"
        f"Job URL: {url}\n"
        f"Job Posting Content:\n{jd_text}"
    )
    raw = router.complete([{"role": "user", "content": prompt}], scrub_pii=True).strip()
    try:
        data = _parse_json_response(raw)
        return {
            "company": str(data.get("company") or "Unknown"),
            "role": str(data.get("role") or "Role"),
            "recipient": str(data.get("recipient") or found_email),
            "subject": _clean_subject(str(data.get("subject") or "Job Application")),
            "body": _clean_body(str(data.get("body") or raw)),
        }
    except Exception:
        return {
            "company": "Unknown",
            "role": "Role",
            "recipient": found_email,
            "subject": "Job Application",
            "body": _clean_body(raw),
        }


def _gmail_compose_url(to: str, subject: str, body: str) -> str:
    return (
        "https://mail.google.com/mail/?view=cm&fs=1"
        f"&to={quote(to)}&su={quote(subject)}&body={quote(body[:1500])}"
    )


def _approval_blocks(app_id: int, to: str, subject: str, body: str, resume_key: str = "") -> list[dict]:
    payload = json.dumps({"app_id": app_id})
    pool = _resume_pool()
    active_key = resume_key if resume_key in pool else (next(iter(pool)) if pool else "none")
    resume_label = f"`{active_key}` (`{Path(pool[active_key]).name}`)" if active_key in pool else "`none`"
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
            "text": {"type": "plain_text", "text": "Open in Gmail"},
            "action_id": "open_in_gmail",
            "url": _gmail_compose_url(to, subject, body),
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
                "text": f"*To:* `{to}`\n*Subject:* {subject}\n*Resume:* {resume_label}\n\n{body}",
            },
        },
        {
            "type": "actions",
            "block_id": f"draft_actions_{app_id}_{active_key}",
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
                            "text": {"type": "plain_text", "text": "Prep Form"},
                            "action_id": "prep_job_form",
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
    default_key = next(iter(_resume_pool()), "")
    compactor.save_draft(app_id, draft["recipient"], draft["subject"], draft["body"], default_key)
    say(
        text=f"Draft for {draft['company']} — {draft['role']}",
        blocks=_approval_blocks(app_id, draft["recipient"], draft["subject"], draft["body"], default_key),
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

        to, subject_hint, context = parts[0], parts[1], " | ".join(parts[2:])
        url_match = re.search(r"https?://\S+", context)
        site_url = url_match.group(0) if url_match else _company_url_from_email(to)
        site_context = _crawl_context(site_url, "") if site_url else ""
        subject, body = _draft_email(to, subject_hint, context, site_context=site_context)
        default_key = next(iter(_resume_pool()), "")
        app_id = compactor.log_application(company=to, role=subject, source="email", status="drafted")
        compactor.save_draft(app_id, to, subject, body, default_key)
        say(text=f"Draft for {to}: {subject}", blocks=_approval_blocks(app_id, to, subject, body, default_key))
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
        subject_hint = f"{row['role']} - {row['company']}"
        recipient = row.get("recipient") or "set-recipient@company.com"
        subject, draft_body = _draft_email(recipient, subject_hint, jd_context, site_context=jd_context)
        default_key = next(iter(_resume_pool()), "")
        compactor.save_draft(app_id, recipient, subject, draft_body, default_key)
        client.chat_postMessage(
            channel=channel_id,
            text=f"Draft for {row['role']}",
            blocks=_approval_blocks(app_id, recipient, subject, draft_body, default_key),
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


@app.action("open_in_gmail")
def handle_open_in_gmail(ack):
    ack()


@app.action("approve_send_email")
def handle_approve_send(ack, body, client, respond):
    ack()
    channel_id = body.get("channel", {}).get("id")
    try:
        app_id = json.loads(body["actions"][0]["value"])["app_id"]
        row = compactor.get_application(app_id)
        if not row:
            return
        attachment_path = _resolve_resume_path(row.get("resume_key", ""))
        if not attachment_path:
            raise FileNotFoundError("No valid resume PDF found in config/vault.json or persona/*.pdf")
        mailer.send_email(
            to=row["recipient"],
            subject=row["subject"],
            body=row["draft_body"],
            attachment_path=attachment_path,
            approved=True,
        )
        compactor.update_application_status(app_id, "applied")
        sent_msg = f"Sent to {row['recipient']} ({row['subject']}) — attached `{Path(attachment_path).name}`"
        msg_ts = body.get("message", {}).get("ts")
        if msg_ts:
            client.chat_update(
                channel=channel_id,
                ts=msg_ts,
                text=sent_msg,
                blocks=[],
            )
        else:
            respond(text=sent_msg, replace_original=True)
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


def _format_prep_result(title: str, result: dict) -> str:
    lines = [f"*Form Prep: {title}*"]
    std = result.get("standard_fields") or {}
    if std:
        lines.append("\n*Standard Fields:*")
        for k, v in std.items():
            lines.append(f"• *{k}:* `{v}`")
    custom = result.get("custom_qa") or []
    if custom:
        lines.append("\n*Custom Q&A:*")
        for item in custom:
            lines.append(f"*Q:* {item['question']}\n```{item['answer']}```")
    if not std and not custom:
        lines.append("No form fields detected. Try pasting the questions directly with `/prep`.")
    return "\n".join(lines)[:3800]


@app.command("/prep")
def handle_prep(ack, respond, say, command, client):
    ack()
    channel_id = command.get("channel_id")
    try:
        raw = (command.get("text") or "").strip()
        if not raw:
            respond("Usage: `/prep <form-url>` or `/prep question 1\\nquestion 2`")
            return
        result = form_prep.prepare(raw)
        for item in result.get("custom_qa") or []:
            compactor.log_qa(item["question"], item["answer"])
        say(text=_format_prep_result("Application Form", result))
    except Exception as exc:
        _post_error(client, channel_id, respond, exc)


@app.action("prep_job_form")
def handle_prep_form(ack, body, client, respond):
    ack()
    channel_id = body.get("channel", {}).get("id")
    try:
        app_id = json.loads(body["actions"][0]["value"])["app_id"]
        row = compactor.get_application(app_id)
        if not row or not row.get("url"):
            return
        jd_context = _crawl_context(row["url"], f"{row['role']} at {row['company']}")
        result = form_prep.prepare(row["url"], company_context=jd_context)
        for item in result.get("custom_qa") or []:
            compactor.log_qa(item["question"], item["answer"], company=row["company"])
        client.chat_postMessage(
            channel=channel_id,
            text=_format_prep_result(f"{row['role']} — {row['company']}", result),
        )
    except Exception as exc:
        _post_error(client, channel_id, respond, exc)


if __name__ == "__main__":
    compactor.start_scheduler()
    SocketModeHandler(app, os.getenv("SLACK_APP_TOKEN")).start()
