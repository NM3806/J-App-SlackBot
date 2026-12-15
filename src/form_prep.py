import json
import re
from pathlib import Path
from playwright.sync_api import sync_playwright
from src.llm_router import LLMRouter
from src.scraper import JobScraper


STANDARD_FIELDS = [
    ("Full Name", "full_name", ["full name", "fullname", "your name", "applicant name", "name"]),
    ("Email", "email", ["email", "e-mail", "email address"]),
    ("Phone", "phone", ["phone", "mobile", "telephone", "contact number"]),
    ("Address", "address", ["address", "street", "location", "city"]),
    ("PIN Code", "pin_code", ["zip", "postal", "pin code", "pincode"]),
    ("LinkedIn", "linkedin", ["linkedin"]),
    ("GitHub", "github", ["github"]),
    ("Portfolio", "portfolio", ["portfolio", "website", "personal site"]),
    ("LeetCode", "leetcode", ["leetcode"]),
    ("CodeChef", "codechef", ["codechef"]),
]


class FormPrep:
    def __init__(
        self,
        vault_path: str = "config/vault.json",
        router: LLMRouter | None = None,
        scraper: JobScraper | None = None,
        persona_dir: str = "persona",
        memory_dir: str = "memory",
    ):
        self.vault_path = Path(vault_path)
        self.vault = self._load_vault()
        self.router = router or LLMRouter()
        self.scraper = scraper or JobScraper()
        self.persona_dir = Path(persona_dir)
        self.memory_dir = Path(memory_dir)

    def _load_vault(self) -> dict:
        if not self.vault_path.exists():
            return {}
        return json.loads(self.vault_path.read_text(encoding="utf-8"))

    def _vault_value(self, key: str) -> str:
        if key == "email":
            emails = self.vault.get("emails") or []
            return emails[0] if emails else ""
        val = self.vault.get(key, "")
        return val.strip() if isinstance(val, str) else ""

    def _load_context_files(self) -> tuple[str, str]:
        persona_parts = []
        for name in ("master_resume.md", "projects_deep_dive.md", "style_guide.md", "ideologies.md"):
            path = self.persona_dir / name
            if path.exists():
                persona_parts.append(path.read_text(encoding="utf-8").strip())
        qa_path = self.memory_dir / "approved_qa_bank.md"
        qa_bank = qa_path.read_text(encoding="utf-8").strip() if qa_path.exists() else ""
        return "\n\n".join(persona_parts), qa_bank

    def _extract_from_url(self, url: str) -> tuple[list[str], str]:
        labels: list[str] = []
        page_text = ""
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                page = browser.new_page()
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(1500)
                page_text = page.inner_text("body").strip()[:4000]
                for el in page.locator("label").all():
                    txt = el.inner_text().strip()
                    if txt:
                        labels.append(txt)
                for el in page.locator("input, textarea, select").all():
                    for attr in ("aria-label", "placeholder", "name"):
                        val = (el.get_attribute(attr) or "").strip()
                        if val:
                            labels.append(val)
                            break
                browser.close()
        except Exception:
            pass

        if not labels:
            try:
                md = self.scraper.crawl_sync(url).strip()
                page_text = page_text or md[:4000]
                labels = self._parse_raw_questions(md)
            except Exception:
                pass

        return self._dedupe(labels), page_text

    def _parse_raw_questions(self, raw_text: str) -> list[str]:
        items: list[str] = []
        for line in raw_text.splitlines():
            cleaned = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", line).strip()
            if len(cleaned) >= 2:
                items.append(cleaned)
        return self._dedupe(items)

    def _dedupe(self, items: list[str]) -> list[str]:
        seen: set[str] = set()
        result: list[str] = []
        for item in items:
            key = item.lower().strip()
            if key and key not in seen:
                seen.add(key)
                result.append(item.strip())
        return result

    def _classify_fields(self, raw_labels: list[str]) -> tuple[dict[str, str], list[str]]:
        standard: dict[str, str] = {}
        custom: list[str] = []
        for label in raw_labels:
            norm = label.lower().strip()
            matched = False
            for display_name, vault_key, keywords in STANDARD_FIELDS:
                if any(kw in norm for kw in keywords):
                    val = self._vault_value(vault_key)
                    if val:
                        standard[display_name] = val
                    matched = True
                    break
            if not matched:
                custom.append(label)
        return standard, custom

    def _answer_custom_questions(
        self,
        questions: list[str],
        company_context: str,
    ) -> list[dict[str, str]]:
        if not questions:
            return []

        persona, qa_bank = self._load_context_files()
        numbered = "\n".join(f"{i + 1}. {q}" for i, q in enumerate(questions))
        prompt = (
            "Answer these job application questions in first person. "
            "Be concise, grounded strictly in the candidate's persona and approved Q&A bank, "
            "and write naturally without AI buzzwords or fluff. "
            'Return ONLY valid JSON: [{"question": "...", "answer": "..."}].\n\n'
            f"Persona:\n{persona}\n\n"
            f"Approved Q&A Bank:\n{qa_bank}\n\n"
            f"Company / Job Context:\n{company_context or 'None'}\n\n"
            f"Questions:\n{numbered}"
        )
        raw = self.router.complete([{"role": "user", "content": prompt}], scrub_pii=True).strip()
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.DOTALL).strip()
        try:
            parsed = json.loads(cleaned)
            if isinstance(parsed, list):
                return [
                    {
                        "question": str(item.get("question") or ""),
                        "answer": str(item.get("answer") or ""),
                    }
                    for item in parsed
                    if isinstance(item, dict)
                ]
        except Exception:
            pass
        return [{"question": q, "answer": raw} for q in questions]

    def prepare(self, source: str, company_context: str = "") -> dict:
        text = source.strip()
        if text.startswith(("http://", "https://")):
            labels, page_context = self._extract_from_url(text)
            combined_context = "\n\n".join(p for p in (company_context, page_context) if p)
        else:
            labels = self._parse_raw_questions(text)
            combined_context = company_context

        standard_fields, custom_questions = self._classify_fields(labels)
        custom_qa = self._answer_custom_questions(custom_questions, combined_context)
        return {
            "standard_fields": standard_fields,
            "custom_qa": custom_qa,
        }

