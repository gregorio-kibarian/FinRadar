"""Claude for the steps that need reading comprehension (custom careers pages).

Optional: without credentials every caller skips its Claude work and the rest of
the pipeline runs as usual. Two backends, picked automatically:

  cli  CLAUDE_CODE_OAUTH_TOKEN is set and the `claude` command is installed:
       Claude Code runs headless (`claude -p`) on a Claude subscription, so
       nothing is billed per token. ANTHROPIC_API_KEY is removed from its
       environment so it cannot fall back to API billing.
  api  ANTHROPIC_API_KEY is set: the Messages API, billed per token.

Both use Claude Haiku 5.5 with structured outputs (a JSON schema), and every run
stops after CLAUDE_MAX_CALLS calls (default 250); what is left waits for the next run.
"""
import json
import os
import shutil
import subprocess
import threading

from common import fetch

API_MODEL = "claude-haiku-5-5"
CLI_MODEL = "haiku"
API_URL = "https://api.anthropic.com/v1/messages"
MAX_CALLS = int(os.environ.get("CLAUDE_MAX_CALLS") or 250)


class BudgetExceeded(RuntimeError):
    """The per-run call cap (or the subscription's usage limit) was reached."""


def claude_bin() -> str | None:
    found = shutil.which("claude")
    if found:
        return found
    local = os.path.expanduser("~/.local/bin/claude")
    return local if os.path.exists(local) else None


def backend() -> str | None:
    forced = os.environ.get("CLAUDE_BACKEND")
    if forced in ("cli", "api"):
        return forced
    if os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", "").strip() and claude_bin():
        return "cli"
    if os.environ.get("ANTHROPIC_API_KEY", "").strip():
        return "api"
    return None


class Usage:
    def __init__(self):
        self.lock = threading.Lock()
        self.calls = 0
        self.refusals = 0
        self.input_tokens = 0
        self.output_tokens = 0

    def reserve(self):
        with self.lock:
            if self.calls >= MAX_CALLS:
                raise BudgetExceeded(f"per-run cap of {MAX_CALLS} Claude calls reached")
            self.calls += 1

    def add(self, usage: dict | None):
        usage = usage or {}
        with self.lock:
            self.input_tokens += int(usage.get("input_tokens") or 0) + int(usage.get("cache_read_input_tokens") or 0)
            self.output_tokens += int(usage.get("output_tokens") or 0)

    def summary(self) -> dict:
        return {"backend": backend(), "model": CLI_MODEL if backend() == "cli" else API_MODEL, "calls": self.calls,
                "refusals": self.refusals, "input_tokens": self.input_tokens, "output_tokens": self.output_tokens}


USAGE = Usage()


def structured(system: str, user: str, schema: dict, max_tokens: int = 8000):
    """One call whose answer follows `schema`. Returns the parsed object, or None on a refusal."""
    if backend() is None:
        raise RuntimeError("no Claude credentials")
    USAGE.reserve()
    return _cli(system, user, schema) if backend() == "cli" else _api(system, user, schema, max_tokens)


def _api(system: str, user: str, schema: dict, max_tokens: int):
    body = {"model": API_MODEL, "max_tokens": max_tokens, "system": system,
            "messages": [{"role": "user", "content": user}],
            "output_config": {"format": {"type": "json_schema", "schema": schema}}}
    headers = {"x-api-key": os.environ["ANTHROPIC_API_KEY"].strip(), "anthropic-version": "2023-06-01",
               "content-type": "application/json"}
    status, _, text = fetch(API_URL, timeout=300, data=json.dumps(body).encode(), headers=headers,
                            method="POST", accept="application/json", retries=3)
    if status == 429:
        raise BudgetExceeded("API rate limit")
    if status != 200:
        raise RuntimeError(f"Claude API HTTP {status}: {text[:200]}")
    resp = json.loads(text)
    USAGE.add(resp.get("usage"))
    if resp.get("stop_reason") == "refusal":
        USAGE.refusals += 1
        return None
    if resp.get("stop_reason") == "max_tokens":
        raise RuntimeError("Claude answer cut off (max_tokens)")
    out = next((b.get("text") for b in resp.get("content", []) if b.get("type") == "text"), None)
    if out is None:
        raise RuntimeError(f"no text in the answer (stop_reason={resp.get('stop_reason')})")
    return json.loads(out)


def _cli(system: str, user: str, schema: dict):
    env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")}
    # a token pasted from a wrapped terminal line often carries spaces or line breaks
    env["CLAUDE_CODE_OAUTH_TOKEN"] = "".join(env.get("CLAUDE_CODE_OAUTH_TOKEN", "").split())
    cmd = [claude_bin(), "-p", "--model", CLI_MODEL, "--output-format", "json", "--json-schema", json.dumps(schema),
           "--system-prompt", system, "--tools", "", "--no-session-persistence", "--max-turns", "3"]
    proc = subprocess.run(cmd, input=user, capture_output=True, text=True, timeout=420, env=env)
    try:
        out = json.loads(proc.stdout)
    except json.JSONDecodeError:
        raise RuntimeError(f"claude CLI: {(proc.stderr or proc.stdout)[:200]}")
    USAGE.add(out.get("usage"))
    if out.get("is_error"):
        msg = str(out.get("result", ""))[:200]
        if "limit" in msg.lower():
            raise BudgetExceeded(f"subscription limit: {msg}")
        raise RuntimeError(f"claude CLI error: {msg}")
    data = out.get("structured_output")
    if data is None:
        text = (out.get("result") or "").strip()
        if text.startswith("```"):
            text = text.split("\n", 1)[1].rsplit("```", 1)[0]
        data = json.loads(text)
    return data
