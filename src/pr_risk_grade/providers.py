"""Model providers: one chat call that returns the grades as structured JSON.

Configured from the environment:
  RISK_GRADE_PROVIDER            anthropic or openai (default: whichever API key is set, Anthropic first)
  RISK_GRADE_MODEL               the model id (required)
  RISK_GRADE_ESCALATE_PROVIDER   the second look's provider (default: RISK_GRADE_PROVIDER)
  RISK_GRADE_ESCALATE_MODEL      the second look's model; unset means no second look
  RISK_GRADE_TEMPERATURE         sent only when set (some models accept only their default)
  ANTHROPIC_API_KEY, ANTHROPIC_BASE_URL (default https://api.anthropic.com)
  OPENAI_API_KEY, OPENAI_BASE_URL (default https://api.openai.com/v1; any OpenAI-compatible
                                   chat completions server that supports json_schema output)
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request

from .policy import DIMENSION_IDS, LEVELS

TOOL = "submit_grades"
MAX_OUTPUT_TOKENS = 8192
TIMEOUT = 180
RETRY_STATUSES = (429, 500, 502, 503, 504, 529)
TOO_LONG = re.compile(r"context_length|context window|maximum context|prompt is too long|too many tokens|too long", re.I)


class ProviderError(Exception):
    pass


class TooLong(ProviderError):
    pass


class Refused(ProviderError):
    pass


def _dimension_schema() -> dict:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["level", "why", "p"],
        "properties": {
            "level": {"type": "string", "enum": LEVELS},
            "why": {"type": "string"},
            "p": {
                "type": "object",
                "additionalProperties": False,
                "required": LEVELS,
                "properties": {lvl: {"type": "number"} for lvl in LEVELS},
            },
        },
    }


SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["dimensions", "sync"],
    "properties": {
        "dimensions": {
            "type": "object",
            "additionalProperties": False,
            "required": DIMENSION_IDS,
            "properties": {i: _dimension_schema() for i in DIMENSION_IDS},
        },
        "sync": {"type": "boolean"},
    },
}


def http_post(url: str, headers: dict, payload: dict) -> tuple[int, str]:
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json", **headers})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(errors="replace")
    except (urllib.error.URLError, TimeoutError) as e:
        return 0, str(e)


class Provider:
    name = ""

    def __init__(self, model: str, key: str, base_url: str, temperature: float | None = None, post=None, sleep=time.sleep):
        self.model, self.key, self.base_url = model, key, base_url.rstrip("/")
        self.temperature = temperature
        self.post, self.sleep = post or http_post, sleep

    @property
    def label(self) -> str:
        return f"{self.name}:{self.model}"

    @property
    def fingerprint(self) -> str:
        return f"{self.name}|{self.model}|{self.base_url}|{self.temperature}"

    def grade(self, system: str, user: str) -> dict:
        """The grades as a dict in SCHEMA's shape. Raises TooLong, Refused or ProviderError."""
        url, headers, payload = self.request(system, user)
        for attempt in range(3):
            status, body = self.post(url, headers, payload)
            if status == 200:
                return self.parse(body)
            if self.adapt(status, body, payload):
                url, headers, payload = self.request(system, user)
                status, body = self.post(url, headers, payload)
                if status == 200:
                    return self.parse(body)
            if status in (400, 413) and TOO_LONG.search(body or ""):
                raise TooLong(f"{self.label}: the input is too long")
            if status in RETRY_STATUSES and attempt < 2:
                self.sleep(5 * (attempt + 1))
                continue
            first = body.splitlines()[0][:200] if body else ""
            raise ProviderError(f"{self.label} returned {status}: {first}")
        raise AssertionError("unreachable")

    def adapt(self, status: int, body: str, sent: dict) -> bool:
        """Change the request after a rejection of `sent` this provider can work around; True to resend it."""
        return False

    def request(self, system: str, user: str) -> tuple[str, dict, dict]:
        raise NotImplementedError

    def parse(self, body: str) -> dict:
        raise NotImplementedError


class Anthropic(Provider):
    """The Messages API, with the grades forced through one tool call."""

    name = "anthropic"
    # Some models reject a forced tool call; for those the tool is offered and the prompt asks for it.
    forced = True

    def adapt(self, status, body, sent):
        # Judged by the request that was rejected, not self.forced: parallel replay jobs share a provider.
        if status == 400 and "tool_choice" in (body or "") and sent.get("tool_choice", {}).get("type") == "tool":
            self.forced = False
            return True
        return False

    def request(self, system, user):
        if not self.forced:
            system += f"\n\nAnswer only by calling the {TOOL} tool, once. Don't answer in text."
        payload = {
            "model": self.model,
            "max_tokens": MAX_OUTPUT_TOKENS,
            "system": system,
            "messages": [{"role": "user", "content": user}],
            "tools": [{"name": TOOL, "description": "Submit the risk grades for this pull request.", "input_schema": SCHEMA}],
            "tool_choice": {"type": "tool", "name": TOOL} if self.forced else {"type": "auto"},
        }
        if self.temperature is not None:
            payload["temperature"] = self.temperature
        headers = {"x-api-key": self.key, "anthropic-version": "2023-06-01"}
        return f"{self.base_url}/v1/messages", headers, payload

    def parse(self, body):
        data = json.loads(body)
        if data.get("stop_reason") == "refusal":
            raise Refused(f"{self.label} refused")
        for block in data.get("content") or []:
            if block.get("type") == "tool_use" and block.get("name") == TOOL:
                return block.get("input")
        raise ProviderError(f"{self.label} returned no grades (stop_reason {data.get('stop_reason')})")


class OpenAI(Provider):
    """Chat Completions with a strict json_schema response format."""

    name = "openai"

    def request(self, system, user):
        payload = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": {"type": "json_schema", "json_schema": {"name": TOOL, "strict": True, "schema": SCHEMA}},
        }
        if self.temperature is not None:
            payload["temperature"] = self.temperature
        return f"{self.base_url}/chat/completions", {"Authorization": f"Bearer {self.key}"}, payload

    def parse(self, body):
        data = json.loads(body)
        choice = (data.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        if message.get("refusal"):
            raise Refused(f"{self.label} refused: {str(message['refusal'])[:200]}")
        if choice.get("finish_reason") == "length":
            raise ProviderError(f"{self.label} ran out of output tokens")
        try:
            return json.loads(message.get("content") or "")
        except json.JSONDecodeError:
            raise ProviderError(f"{self.label} returned grades that are not JSON") from None


PROVIDERS = {"anthropic": (Anthropic, "ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "https://api.anthropic.com"),
             "openai": (OpenAI, "OPENAI_API_KEY", "OPENAI_BASE_URL", "https://api.openai.com/v1")}


def _make(name: str, model: str, env) -> Provider:
    if name not in PROVIDERS:
        raise ProviderError(f"unknown provider {name!r}; use {' or '.join(PROVIDERS)}")
    cls, key_var, url_var, default_url = PROVIDERS[name]
    key = env.get(key_var, "").strip()
    if not key:
        raise ProviderError(f"{key_var} is not set")
    temp = env.get("RISK_GRADE_TEMPERATURE", "").strip()
    try:
        temperature = float(temp) if temp else None
    except ValueError:
        raise ProviderError(f"RISK_GRADE_TEMPERATURE must be a number, not {temp!r}") from None
    return cls(model, key, env.get(url_var, "").strip() or default_url, temperature)


def from_env(env=None) -> tuple[Provider, Provider | None]:
    """The first grader and the optional second look, from the environment."""
    env = os.environ if env is None else env
    name = env.get("RISK_GRADE_PROVIDER", "").strip().lower()
    if not name:
        name = next((n for n, (_, key_var, _, _) in PROVIDERS.items() if env.get(key_var, "").strip()), "")
        if not name:
            raise ProviderError("no model provider: set ANTHROPIC_API_KEY or OPENAI_API_KEY (and RISK_GRADE_MODEL)")
    model = env.get("RISK_GRADE_MODEL", "").strip()
    if not model:
        raise ProviderError("RISK_GRADE_MODEL is not set")
    first = _make(name, model, env)
    second_model = env.get("RISK_GRADE_ESCALATE_MODEL", "").strip()
    if not second_model:
        return first, None
    second_name = env.get("RISK_GRADE_ESCALATE_PROVIDER", "").strip().lower() or name
    return first, _make(second_name, second_model, env)
