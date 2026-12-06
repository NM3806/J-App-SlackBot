import json
import re
from pathlib import Path
from presidio_analyzer import AnalyzerEngine


TOKEN_PATTERN = re.compile(r"\{\{[A-Z0-9_]+\}\}")

PRESIDIO_ENTITIES = [
    "PERSON",
    "EMAIL_ADDRESS",
    "PHONE_NUMBER",
    "LOCATION",
    "CREDIT_CARD",
    "US_SSN",
    "IP_ADDRESS",
]


class PIIShield:
    def __init__(self, vault_path: str = "config/vault.json"):
        self.vault_path = Path(vault_path)
        self.vault = self._load_vault()
        self.vault_tokens = self._build_vault_tokens()
        self.analyzer = AnalyzerEngine()

    def _load_vault(self) -> dict:
        if not self.vault_path.exists():
            return {}
        with self.vault_path.open("r", encoding="utf-8") as f:
            return json.load(f)

    def _build_vault_tokens(self) -> dict[str, str]:
        tokens: dict[str, str] = {}
        scalar_fields = [
            ("full_name", "{{FULL_NAME}}"),
            ("phone", "{{PHONE}}"),
            ("address", "{{ADDRESS}}"),
            ("pin_code", "{{PIN_CODE}}"),
            ("linkedin", "{{LINKEDIN}}"),
            ("github", "{{GITHUB}}"),
            ("portfolio", "{{PORTFOLIO}}"),
            ("leetcode", "{{LEETCODE}}"),
        ]
        for key, token in scalar_fields:
            val = self.vault.get(key)
            if isinstance(val, str) and val.strip():
                tokens[token] = val.strip()

        emails = self.vault.get("emails") or []
        for idx, email in enumerate(emails):
            if isinstance(email, str) and email.strip():
                tokens[f"{{{{EMAIL_{idx}}}}}"] = email.strip()

        return tokens

    def scrub(self, text: str) -> tuple[str, dict[str, str]]:
        if not text:
            return text, {}

        mapping: dict[str, str] = {}
        scrubbed = text

        sorted_vault = sorted(
            self.vault_tokens.items(),
            key=lambda item: len(item[1]),
            reverse=True,
        )
        for token, value in sorted_vault:
            if value in scrubbed:
                scrubbed = scrubbed.replace(value, token)
                mapping[token] = value

        protected_spans = [(m.start(), m.end()) for m in TOKEN_PATTERN.finditer(scrubbed)]
        results = self.analyzer.analyze(
            text=scrubbed,
            entities=PRESIDIO_ENTITIES,
            language="en",
        )

        filtered = []
        for res in sorted(results, key=lambda r: (r.start, -(r.end - r.start))):
            if any(not (res.end <= ps or res.start >= pe) for ps, pe in protected_spans):
                continue
            if any(not (res.end <= f.start or res.start >= f.end) for f in filtered):
                continue
            filtered.append(res)

        counters: dict[str, int] = {}
        replacements = []
        for res in filtered:
            count = counters.get(res.entity_type, 0) + 1
            counters[res.entity_type] = count
            token = f"{{{{{res.entity_type}_{count}}}}}"
            replacements.append((res.start, res.end, token, scrubbed[res.start:res.end]))

        for start, end, token, original in sorted(replacements, key=lambda x: x[0], reverse=True):
            scrubbed = scrubbed[:start] + token + scrubbed[end:]
            mapping[token] = original

        return scrubbed, mapping

    def rehydrate(self, text: str, mapping: dict[str, str] | None = None) -> str:
        if not text:
            return text

        combined = dict(self.vault_tokens)
        if mapping:
            combined.update(mapping)

        result = text
        for token, original in combined.items():
            if token in result:
                result = result.replace(token, original)

        return result

