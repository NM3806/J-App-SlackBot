import base64
import mimetypes
import re
from email.message import EmailMessage
from pathlib import Path
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build


SCOPES = ["https://www.googleapis.com/auth/gmail.send"]


class GmailMailer:
    def __init__(
        self,
        credentials_path: str = "credentials.json",
        token_path: str = "token.json",
    ):
        self.credentials_path = Path(credentials_path)
        self.token_path = Path(token_path)

    def _get_service(self):
        creds = None
        if self.token_path.exists():
            creds = Credentials.from_authorized_user_file(str(self.token_path), SCOPES)

        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
            else:
                if not self.credentials_path.exists():
                    raise FileNotFoundError(f"Missing OAuth credentials: {self.credentials_path}")
                flow = InstalledAppFlow.from_client_secrets_file(
                    str(self.credentials_path), SCOPES
                )
                creds = flow.run_local_server(port=0)
            self.token_path.write_text(creds.to_json(), encoding="utf-8")

        return build("gmail", "v1", credentials=creds)

    def _clean_subject(self, subject: str) -> str:
        cleaned = re.sub(r"^(?:subject\s*:\s*)+", "", subject.strip(), flags=re.IGNORECASE)
        cleaned = re.sub(r"[*_`#]+", "", cleaned).replace("\r", " ").replace("\n", " ")
        return cleaned.strip()

    def build_message(
        self,
        to: str,
        subject: str,
        body: str,
        attachment_path: str | None = None,
    ) -> dict:
        msg = EmailMessage()
        msg["To"] = to.strip()
        msg["Subject"] = self._clean_subject(subject)
        msg.set_content(body)

        if attachment_path:
            path = Path(attachment_path)
            if path.exists():
                mime_type, _ = mimetypes.guess_type(str(path))
                maintype, subtype = (mime_type or "application/octet-stream").split("/", 1)
                msg.add_attachment(
                    path.read_bytes(),
                    maintype=maintype,
                    subtype=subtype,
                    filename=path.name,
                )

        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("utf-8")
        return {"raw": raw}

    def send_email(
        self,
        to: str,
        subject: str,
        body: str,
        attachment_path: str | None = None,
        approved: bool = False,
    ) -> dict:
        if not approved:
            raise PermissionError("Email send requires explicit Slack approval")

        service = self._get_service()
        payload = self.build_message(to, subject, body, attachment_path)
        return service.users().messages().send(userId="me", body=payload).execute()

