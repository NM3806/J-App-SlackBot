import json
from pathlib import Path
from playwright.sync_api import sync_playwright, Page
from src.llm_router import LLMRouter


STATIC_FIELD_KEYWORDS = {
    "full_name": ["full name", "fullname", "your name", "applicant name", "name"],
    "email": ["email", "e-mail", "email address"],
    "phone": ["phone", "mobile", "telephone", "contact number"],
    "address": ["address", "street", "location", "city"],
    "pin_code": ["zip", "postal", "pin code", "pincode"],
    "linkedin": ["linkedin"],
    "github": ["github"],
    "portfolio": ["portfolio", "website", "personal site", "url"],
    "leetcode": ["leetcode"],
}


class FormFiller:
    def __init__(
        self,
        vault_path: str = "config/vault.json",
        router: LLMRouter | None = None,
        persona_dir: str = "persona",
    ):
        self.vault_path = Path(vault_path)
        self.vault = self._load_vault()
        self.router = router or LLMRouter()
        self.persona_dir = Path(persona_dir)

    def _load_vault(self) -> dict:
        if not self.vault_path.exists():
            return {}
        return json.loads(self.vault_path.read_text(encoding="utf-8"))

    def _vault_value(self, key: str) -> str:
        if key == "email":
            emails = self.vault.get("emails") or []
            return emails[0] if emails else ""
        val = self.vault.get(key, "")
        return val if isinstance(val, str) else ""

    def _load_persona_context(self) -> str:
        parts = []
        for name in ("master_resume.md", "projects_deep_dive.md", "style_guide.md"):
            path = self.persona_dir / name
            if path.exists():
                parts.append(path.read_text(encoding="utf-8").strip())
        return "\n\n".join(parts)

    def _match_static_key(self, hint: str) -> str | None:
        normalized = hint.lower().strip()
        for key, keywords in STATIC_FIELD_KEYWORDS.items():
            if any(kw in normalized for kw in keywords):
                return key
        return None

    def _extract_field_hint(self, page: Page, locator) -> str:
        attrs = []
        for attr in ("name", "id", "placeholder", "aria-label"):
            val = locator.get_attribute(attr)
            if val:
                attrs.append(val)
        el_id = locator.get_attribute("id")
        if el_id:
            label = page.locator(f"label[for='{el_id}']").first
            if label.count() > 0:
                attrs.append(label.inner_text())
        return " ".join(attrs)

    def _answer_custom_question(self, question: str, job_context: str = "") -> str:
        persona = self._load_persona_context()
        prompt = (
            "Answer this job application question concisely in first person, "
            "grounded strictly in the candidate's persona.\n\n"
            f"Persona:\n{persona}\n\n"
            f"Job Context:\n{job_context}\n\n"
            f"Question:\n{question}"
        )
        return self.router.complete([{"role": "user", "content": prompt}], scrub_pii=True)

    def fill(
        self,
        url: str,
        job_context: str = "",
        resume_path: str | None = None,
        keep_open_ms: int = 30000,
    ) -> dict:
        filled_static: dict[str, str] = {}
        filled_custom: dict[str, str] = {}

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=False)
            page = browser.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=30000)

            inputs = page.locator("input[type='text'], input[type='email'], input[type='tel'], input[type='url'], input:not([type])")
            for i in range(inputs.count()):
                el = inputs.nth(i)
                if not el.is_visible():
                    continue
                hint = self._extract_field_hint(page, el)
                static_key = self._match_static_key(hint)
                if static_key:
                    value = self._vault_value(static_key)
                    if value:
                        el.fill(value)
                        filled_static[static_key] = value

            if resume_path and Path(resume_path).exists():
                file_inputs = page.locator("input[type='file']")
                if file_inputs.count() > 0:
                    file_inputs.first.set_input_files(resume_path)
                    filled_static["resume_file"] = resume_path

            textareas = page.locator("textarea")
            for i in range(textareas.count()):
                ta = textareas.nth(i)
                if not ta.is_visible():
                    continue
                hint = self._extract_field_hint(page, ta) or f"Open question #{i + 1}"
                answer = self._answer_custom_question(hint, job_context)
                ta.fill(answer)
                filled_custom[hint] = answer

            page.wait_for_timeout(keep_open_ms)
            browser.close()

        return {"static": filled_static, "custom": filled_custom}

