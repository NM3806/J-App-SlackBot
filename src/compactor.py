import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from apscheduler.schedulers.background import BackgroundScheduler
from src.llm_router import LLMRouter


class MemoryCompactor:
    def __init__(
        self,
        db_path: str = "memory/agent_memory.db",
        memory_dir: str = "memory",
        router: LLMRouter | None = None,
    ):
        self.db_path = Path(db_path)
        self.memory_dir = Path(memory_dir)
        self.router = router
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.memory_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS applications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    company TEXT NOT NULL,
                    role TEXT NOT NULL,
                    url TEXT DEFAULT '',
                    source TEXT DEFAULT '',
                    status TEXT DEFAULT 'discovered',
                    recipient TEXT DEFAULT '',
                    subject TEXT DEFAULT '',
                    draft_body TEXT DEFAULT '',
                    applied_at TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS qa_bank (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    question TEXT NOT NULL,
                    answer TEXT NOT NULL,
                    company TEXT DEFAULT '',
                    approved_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS style_feedback (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    original_text TEXT NOT NULL,
                    edited_text TEXT NOT NULL,
                    note TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    compacted INTEGER DEFAULT 0
                );
                """
            )
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(applications)").fetchall()}
            for col in ("recipient", "subject", "draft_body", "resume_key"):
                if col not in cols:
                    conn.execute(f"ALTER TABLE applications ADD COLUMN {col} TEXT DEFAULT ''")

    def _now_iso(self) -> str:
        return datetime.now(timezone.utc).isoformat()

    def log_application(
        self,
        company: str,
        role: str,
        url: str = "",
        source: str = "",
        status: str = "discovered",
    ) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO applications (company, role, url, source, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (company, role, url, source, status, self._now_iso()),
            )
            return cur.lastrowid

    def update_application_status(self, app_id: int, status: str) -> None:
        applied_at = self._now_iso() if status == "applied" else ""
        with self._connect() as conn:
            if applied_at:
                conn.execute(
                    "UPDATE applications SET status = ?, applied_at = ? WHERE id = ?",
                    (status, applied_at, app_id),
                )
            else:
                conn.execute(
                    "UPDATE applications SET status = ? WHERE id = ?",
                    (status, app_id),
                )

    def save_draft(
        self,
        app_id: int,
        recipient: str,
        subject: str,
        draft_body: str,
        resume_key: str = "",
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE applications
                SET recipient = ?, subject = ?, draft_body = ?, resume_key = COALESCE(NULLIF(?, ''), resume_key), status = 'drafted'
                WHERE id = ?
                """,
                (recipient, subject, draft_body, resume_key, app_id),
            )

    def update_resume_key(self, app_id: int, resume_key: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE applications SET resume_key = ? WHERE id = ?",
                (resume_key, app_id),
            )

    def get_application(self, app_id: int) -> dict | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM applications WHERE id = ?",
                (app_id,),
            ).fetchone()
            return dict(row) if row else None

    def get_status_counts(self) -> dict[str, int]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM applications GROUP BY status"
            ).fetchall()
            return {r["status"]: r["cnt"] for r in rows}

    def log_qa(self, question: str, answer: str, company: str = "") -> int:
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO qa_bank (question, answer, company, approved_at)
                VALUES (?, ?, ?, ?)
                """,
                (question, answer, company, self._now_iso()),
            )
            return cur.lastrowid

    def log_style_delta(
        self,
        original_text: str,
        edited_text: str,
        note: str = "",
    ) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO style_feedback (original_text, edited_text, note, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (original_text, edited_text, note, self._now_iso()),
            )
            return cur.lastrowid

    def get_recent_context(self) -> str:
        sections = []
        for name in ("application_tracker.md", "style_deltas.md", "approved_qa_bank.md"):
            path = self.memory_dir / name
            if path.exists():
                sections.append(path.read_text(encoding="utf-8").strip())
        return "\n\n".join(sections)

    def compact(self, days: int = 60) -> None:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        with self._connect() as conn:
            apps = conn.execute(
                """
                SELECT company, role, status, source, created_at
                FROM applications
                ORDER BY created_at DESC
                LIMIT 100
                """
            )
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(applications)").fetchall()}
            for col in ("recipient", "subject", "draft_body", "resume_key"):
                if col not in cols:
                    conn.execute(f"ALTER TABLE applications ADD COLUMN {col} TEXT DEFAULT ''").fetchall()

            qas = conn.execute(
                """
                SELECT question, answer, company, approved_at
                FROM qa_bank
                ORDER BY approved_at DESC
                LIMIT 50
                """
            )
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(applications)").fetchall()}
            for col in ("recipient", "subject", "draft_body", "resume_key"):
                if col not in cols:
                    conn.execute(f"ALTER TABLE applications ADD COLUMN {col} TEXT DEFAULT ''").fetchall()

            feedbacks = conn.execute(
                """
                SELECT id, original_text, edited_text, note
                FROM style_feedback
                WHERE compacted = 0
                ORDER BY created_at ASC
                """
            )
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(applications)").fetchall()}
            for col in ("recipient", "subject", "draft_body", "resume_key"):
                if col not in cols:
                    conn.execute(f"ALTER TABLE applications ADD COLUMN {col} TEXT DEFAULT ''").fetchall()

            conn.execute(
                "DELETE FROM applications WHERE created_at < ? AND status IN ('discovered', 'rejected', 'archived')",
                (cutoff,),
            )

        self._write_tracker(apps)
        self._write_qa_bank(qas)
        self._write_style_deltas(feedbacks)

        if feedbacks:
            ids = [r["id"] for r in feedbacks]
            placeholders = ",".join("?" for _ in ids)
            with self._connect() as conn:
                conn.execute(
                    f"UPDATE style_feedback SET compacted = 1 WHERE id IN ({placeholders})",
                    ids,
                )

    def _write_tracker(self, rows: list[sqlite3.Row]) -> None:
        lines = [
            "# Application Tracker",
            "",
            "| Date | Company | Role | Status | Source |",
            "| :--- | :--- | :--- | :--- | :--- |",
        ]
        for r in rows:
            date_str = r["created_at"][:10]
            lines.append(
                f"| {date_str} | {r['company']} | {r['role']} | {r['status']} | {r['source']} |"
            )
        (self.memory_dir / "application_tracker.md").write_text(
            "\n".join(lines) + "\n", encoding="utf-8"
        )

    def _write_qa_bank(self, rows: list[sqlite3.Row]) -> None:
        lines = [
            "# Approved Q&A Bank",
            "",
            "Reusable approved answers for application forms:",
            "",
        ]
        for r in rows:
            tag = f" ({r['company']})" if r["company"] else ""
            lines.append(f"- **Q{tag}:** {r['question']}")
            lines.append(f"  - **A:** {r['answer']}")
        (self.memory_dir / "approved_qa_bank.md").write_text(
            "\n".join(lines) + "\n", encoding="utf-8"
        )

    def _write_style_deltas(self, rows: list[sqlite3.Row]) -> None:
        if not rows:
            return
        path = self.memory_dir / "style_deltas.md"
        existing = path.read_text(encoding="utf-8") if path.exists() else "# Style Deltas\n"

        if self.router:
            samples = "\n".join(
                f"- Note: {r['note']} | Before: {r['original_text'][:200]} | After: {r['edited_text'][:200]}"
                for r in rows
            )
            prompt = (
                "Distill these user edits into 3-5 concise bullet-point style rules. "
                "Merge with existing rules and avoid duplicates.\n\n"
                f"Existing:\n{existing}\n\nNew edits:\n{samples}"
            )
            distilled = self.router.complete(
                [{"role": "user", "content": prompt}],
                scrub_pii=True,
            )
            path.write_text(f"# Style Deltas\n\n{distilled.strip()}\n", encoding="utf-8")
            return

        lines = [existing.rstrip(), ""]
        for r in rows:
            note = r["note"] or "User edit"
            lines.append(f"- {note}: prefer `{r['edited_text'][:120]}`")
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def start_scheduler(self, interval_days: int = 1) -> BackgroundScheduler:
        scheduler = BackgroundScheduler()
        scheduler.add_job(self.compact, "interval", days=interval_days, kwargs={"days": 60})
        scheduler.start()
        return scheduler

