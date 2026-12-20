"""One small LLM helper for the whole bot (MoonBot and /ai).

Uses plain HTTP so it doesn't depend on any provider SDK version.
The first provider that is configured wins:

  1. MOONBOT_API_KEY + MOONBOT_BASE_URL (+ MOONBOT_MODEL): any OpenAI-compatible
     endpoint, e.g. free tiers on Groq (https://api.groq.com/openai/v1),
     OpenRouter (https://openrouter.ai/api/v1) or Gemini
     (https://generativelanguage.googleapis.com/v1beta/openai)
  2. ANTHROPIC_API_KEY: Claude (default model claude-haiku-5-5)
  3. OPENAI: OpenAI (default model gpt-4o-mini)

MOONBOT_MODEL overrides the model for any provider.
"""
import os

import requests

from .settings import OPENAI

def _env(name):
    """Config var with stray whitespace and quotes removed (easy to paste in on Heroku)."""
    return (os.environ.get(name) or "").strip().strip('"').strip("'").strip()


ANTHROPIC_KEY = _env("ANTHROPIC_API_KEY")
CUSTOM_KEY = _env("MOONBOT_API_KEY")
CUSTOM_BASE = _env("MOONBOT_BASE_URL").rstrip("/")

if CUSTOM_KEY and CUSTOM_BASE:
    PROVIDER, _URL, _KEY, _DEFAULT = "custom", CUSTOM_BASE + "/chat/completions", CUSTOM_KEY, ""
elif ANTHROPIC_KEY:
    PROVIDER, _URL, _KEY, _DEFAULT = "anthropic", "https://api.anthropic.com/v1/messages", ANTHROPIC_KEY, "claude-haiku-5-5"
elif OPENAI:
    PROVIDER, _URL, _KEY, _DEFAULT = "openai", "https://api.openai.com/v1/chat/completions", OPENAI, "gpt-4o-mini"
else:
    PROVIDER, _URL, _KEY, _DEFAULT = None, None, None, ""

MODEL = _env("MOONBOT_MODEL") or _DEFAULT


def _check(resp):
    """raise_for_status, but include the provider's error message (e.g. unknown model)."""
    if resp.status_code >= 400:
        try:
            body = resp.json()
            err = body.get("error", body)
            msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
        except ValueError:
            msg = resp.text[:200]
        raise RuntimeError(f"{resp.status_code} from {PROVIDER} (model {MODEL!r}): {msg}")


def describe():
    """Human-readable provider/model, for /models."""
    if PROVIDER is None:
        return "No LLM configured (set MOONBOT_API_KEY+MOONBOT_BASE_URL, ANTHROPIC_API_KEY or OPENAI)."
    return f"{PROVIDER} · {MODEL or '(set MOONBOT_MODEL)'}"


def available_models(timeout=15):
    """Model IDs the configured key can use (OpenAI-compatible /models). Raises on failure."""
    if PROVIDER not in ("custom", "openai"):
        return []
    url = _URL.rsplit("/chat/completions", 1)[0] + "/models"
    resp = requests.get(url, headers={"Authorization": "Bearer " + _KEY}, timeout=timeout)
    _check(resp)
    return sorted(m.get("id", "") for m in resp.json().get("data", []))


def chat(system, user, max_tokens=300, temperature=0.7, timeout=30):
    """Send one system+user prompt and return the reply text. Raises on failure."""
    if PROVIDER is None:
        raise RuntimeError("no LLM configured")
    if not MODEL:
        raise RuntimeError("set MOONBOT_MODEL for the custom endpoint")
    if PROVIDER == "anthropic":
        resp = requests.post(
            _URL,
            headers={"x-api-key": _KEY, "anthropic-version": "2023-06-01",
                     "content-type": "application/json"},
            json={"model": MODEL, "max_tokens": max_tokens, "temperature": temperature,
                  "system": system, "messages": [{"role": "user", "content": user}]},
            timeout=timeout)
        _check(resp)
        return "".join(b.get("text", "") for b in resp.json().get("content", []))
    body = {"model": MODEL, "temperature": temperature, "max_tokens": max_tokens,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}]}
    if "gpt-oss" in MODEL:
        # Reasoning model: its thinking counts against max_tokens, so keep it short
        # and leave room for the actual reply.
        body["reasoning_effort"] = "low"
        body["max_tokens"] = max(max_tokens, 1500)
    resp = requests.post(
        _URL,
        headers={"Authorization": "Bearer " + _KEY, "Content-Type": "application/json"},
        json=body, timeout=timeout)
    _check(resp)
    text = (resp.json()["choices"][0]["message"].get("content") or "").strip()
    if not text:
        raise RuntimeError(f"{PROVIDER} returned an empty reply (model {MODEL!r})")
    return text
