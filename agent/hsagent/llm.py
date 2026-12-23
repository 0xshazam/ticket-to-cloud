"""LLM client: it reads text and has no access."""

from __future__ import annotations

import json
import time

import requests

from .config import Config


class LLMError(Exception):
    pass


class LLMFiltered(LLMError):
    """The provider refused the text."""


class LLM:
    def __init__(self, config: Config, session: requests.Session | None = None, timeout_s: int = 60):
        config.require(need_llm=True)
        self.config = config
        self.session = session or requests.Session()
        self.timeout_s = timeout_s
        self.retries = 3            # rate limit or busy provider: wait and try again, a few times only
        self.sleep = time.sleep

    def chat(self, messages: list[dict], *, json_mode: bool = False, max_tokens: int = 400) -> tuple[str, dict]:
        """Return (text, info) where info has latency_ms and token usage."""
        body = {
            "model": self.config.llm_model,
            "messages": messages,
            "temperature": 0,
            "max_tokens": max_tokens,
        }
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        started = time.monotonic()
        for attempt in range(self.retries + 1):
            try:
                resp = self.session.post(
                    f"{self.config.llm_base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {self.config.llm_api_key}"},
                    json=body,
                    timeout=self.timeout_s,
                )
            except requests.RequestException as exc:
                raise LLMError(f"LLM unreachable: {type(exc).__name__}") from exc
            if resp.status_code not in (429, 503) or attempt == self.retries:
                break
            try:
                wait = float(resp.headers.get("Retry-After", ""))
            except ValueError:
                wait = 5 * 2 ** attempt
            self.sleep(min(max(wait, 1), 30))
        latency_ms = int((time.monotonic() - started) * 1000)
        if resp.status_code == 400 and "content_filter" in resp.text:
            raise LLMFiltered("blocked by the provider content filter")
        if resp.status_code != 200:
            raise LLMError(f"LLM HTTP {resp.status_code}: {resp.text[:200]}")
        data = resp.json()
        if (data.get("choices") or [{}])[0].get("finish_reason") == "content_filter":
            raise LLMFiltered("blocked by the provider content filter")
        try:
            text = data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError("LLM answer has no content") from exc
        return text, {"latency_ms": latency_ms, "usage": data.get("usage", {}), "model": data.get("model")}

    def ping(self) -> dict:
        """One small call that proves the URL, key and model work."""
        text, info = self.chat(
            [
                {"role": "system", "content": "Reply with JSON only."},
                {"role": "user", "content": 'Return exactly {"ok": true}'},
            ],
            json_mode=True,
            max_tokens=20,
        )
        try:
            ok = json.loads(text).get("ok") is True
        except (json.JSONDecodeError, AttributeError):
            ok = False
        if not ok:
            raise LLMError(f"unexpected ping answer: {text[:100]!r}")
        return info
