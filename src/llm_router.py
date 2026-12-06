import os
from pathlib import Path
import yaml
import litellm
from dotenv import load_dotenv
from src.pii_shield import PIIShield


load_dotenv()


class LLMRouter:
    def __init__(
        self,
        config_path: str = "config/models.yaml",
        shield: PIIShield | None = None,
    ):
        self.config = self._load_config(config_path)
        self.shield = shield or PIIShield()
        self.default_temperature = self.config.get("default_temperature", 0.3)
        self.max_tokens = self.config.get("max_tokens", 2048)
        self.timeout = self.config.get("timeout", 30)
        self.fallback_chain = self.config.get("fallback_chain", [])

    def _load_config(self, config_path: str) -> dict:
        with Path(config_path).open("r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}

    def complete(
        self,
        messages: list[dict[str, str]],
        temperature: float | None = None,
        max_tokens: int | None = None,
        scrub_pii: bool = True,
    ) -> str:
        merged_mapping: dict[str, str] = {}
        prepared_messages: list[dict[str, str]] = []

        for msg in messages:
            content = msg.get("content", "")
            if scrub_pii and content:
                scrubbed, mapping = self.shield.scrub(content)
                merged_mapping.update(mapping)
                prepared_messages.append({**msg, "content": scrubbed})
            else:
                prepared_messages.append(msg)

        temp = self.default_temperature if temperature is None else temperature
        tokens = self.max_tokens if max_tokens is None else max_tokens
        errors: list[str] = []

        for provider in self.fallback_chain:
            api_key_env = provider.get("api_key_env")
            if api_key_env and not os.getenv(api_key_env):
                errors.append(f"{provider.get('name')}: missing {api_key_env}")
                continue

            try:
                response = litellm.completion(
                    model=provider["model"],
                    messages=prepared_messages,
                    temperature=temp,
                    max_tokens=tokens,
                    timeout=self.timeout,
                )
                content = response.choices[0].message.content or ""
                if scrub_pii:
                    return self.shield.rehydrate(content, merged_mapping)
                return content
            except Exception as exc:
                errors.append(f"{provider.get('name')}: {exc}")

        raise RuntimeError("All LLM providers failed: " + " | ".join(errors))

