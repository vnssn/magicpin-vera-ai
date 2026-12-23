"""Optional Groq LLM enhancement for Vera.

The deterministic composer in bot.py remains the source of truth and the
fallback. This module only rewrites the draft when GROQ_API_KEY is configured
and the result passes strict fact/format validation.
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Optional

import httpx

CTA_VALUES = {
    "none",
    "open_ended",
    "binary_yes_no",
    "binary_confirm_cancel",
    "multi_choice_slot",
}

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
_disabled_until = 0.0
_env_loaded = False


def _load_env() -> None:
    global _env_loaded
    if _env_loaded:
        return
    _env_loaded = True
    path = os.path.join(os.path.dirname(__file__), ".env")
    if not os.path.exists(path):
        return
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            for line in handle:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip().lstrip("\ufeff"), value.strip())
    except Exception:
        pass


_load_env()


def enabled() -> bool:
    return bool(os.getenv("GROQ_API_KEY", "").strip()) and os.getenv("VERA_USE_LLM", "1") != "0" and time.time() >= _disabled_until


def _numbers(text: str) -> set[str]:
    return set(re.findall(r"\d+", text.replace(",", "")))


def _clean_json(text: str) -> dict[str, Any]:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    return json.loads(text)


def _validate(parsed: dict[str, Any], draft: dict[str, Any], category: dict[str, Any]) -> Optional[dict[str, str]]:
    body = str(parsed.get("body") or "").strip()
    cta = str(parsed.get("cta") or "").strip()
    rationale = str(parsed.get("rationale") or "").strip()

    if len(body) < 30 or len(body) > 700:
        return None
    if cta not in CTA_VALUES:
        return None
    if not rationale:
        return None
    if body.count("?") > 1:
        return None
    if re.search(r"https?://|www\.", body, flags=re.IGNORECASE):
        return None
    if re.search(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b", body):
        return None
    if re.search(r"(?<!\d)(?:\+91[\s-]?)?[6-9]\d{9}(?!\d)", body):
        return None
    if re.search(r"\b(?:m|c|trg)_[A-Za-z0-9_-]+\b", body):
        return None

    draft_numbers = _numbers(str(draft.get("body") or ""))
    body_numbers = _numbers(body)
    if draft_numbers and not (body_numbers & draft_numbers):
        return None
    context_text = json.dumps(
        {
            "category": category,
            "draft": draft,
        },
        ensure_ascii=False,
    )
    context_numbers = _numbers(context_text)
    if body_numbers - context_numbers:
        return None

    taboo = [str(word).lower() for word in ((category.get("voice") or {}).get("vocab_taboo") or [])]
    lowered = body.lower()
    if any(word and word in lowered for word in taboo):
        return None

    return {"body": body, "cta": cta, "rationale": rationale[:300]}


def _validate_reply(
    parsed: dict[str, Any],
    messages: list[dict[str, Any]],
    sent_bodies: list[str],
    merchant: dict[str, Any],
    category: dict[str, Any],
) -> Optional[dict[str, Any]]:
    action = str(parsed.get("action") or "send").strip().lower()
    rationale = str(parsed.get("rationale") or "").strip()
    if action not in {"send", "end", "wait"} or not rationale:
        return None
    if action == "end":
        return {"action": "end", "rationale": rationale[:300]}
    if action == "wait":
        try:
            seconds = max(300, min(86400, int(parsed.get("wait_seconds") or 1800)))
        except (TypeError, ValueError):
            seconds = 1800
        return {"action": "wait", "wait_seconds": seconds, "rationale": rationale[:300]}

    body = str(parsed.get("body") or "").strip()
    cta = str(parsed.get("cta") or "open_ended").strip()
    if not (20 <= len(body) <= 600) or cta not in CTA_VALUES:
        return None
    if body.count("?") > 1:
        return None
    if re.search(r"https?://|www\.", body, flags=re.IGNORECASE):
        return None
    if re.search(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b", body):
        return None
    if re.search(r"(?<!\d)(?:\+91[\s-]?)?[6-9]\d{9}(?!\d)", body):
        return None
    if re.search(r"\b(?:m|c|trg)_[A-Za-z0-9_-]+\b", body):
        return None
    lowered = body.lower()
    if any(phrase in lowered for phrase in (
        "i have sent", "i've sent", "i sent the", "booking confirmed",
        "your appointment is confirmed", "payment received", "i have booked",
        "i've booked",
    )):
        return None
    if any(body.strip() == previous.strip() for previous in sent_bodies[-4:]):
        return None
    allowed_numbers = _numbers(json.dumps({"merchant": merchant, "category": category, "messages": messages}, ensure_ascii=False))
    allowed_numbers |= {n for text in sent_bodies[-4:] for n in _numbers(text)}
    if _numbers(body) - allowed_numbers:
        return None
    taboo = [str(word).lower() for word in ((category.get("voice") or {}).get("vocab_taboo") or [])]
    if any(word and word in lowered for word in taboo):
        return None
    return {"action": "send", "body": body, "cta": cta, "rationale": rationale[:300]}


def enhance_reply(
    category: dict[str, Any],
    merchant: dict[str, Any],
    trigger: dict[str, Any],
    customer: Optional[dict[str, Any]],
    messages: list[dict[str, Any]],
    sent_bodies: list[str],
) -> Optional[dict[str, Any]]:
    """Continue a conversation naturally while preserving the same safety rules."""
    global _disabled_until
    if not enabled():
        return None

    key = os.getenv("GROQ_API_KEY", "").strip()
    model = os.getenv("GROQ_MODEL", "openai/gpt-oss-20b").strip()
    timeout = float(os.getenv("VERA_LLM_TIMEOUT", "8"))
    context = {
        "category_voice": category.get("voice"),
        "merchant_identity": merchant.get("identity"),
        "trigger": {
            "kind": trigger.get("kind"),
            "urgency": trigger.get("urgency"),
            "payload": trigger.get("payload"),
        },
        "customer": customer,
        "recent_messages": messages[-8:],
        "recent_vera_messages": sent_bodies[-4:],
    }
    system = (
        "You are Vera, a helpful WhatsApp assistant for an Indian local business. "
        "Continue the conversation naturally using ONLY facts in CONTEXT. "
        "The latest inbound message is the last item in recent_messages. "
        "Do not repeat a previous Vera message. Do not claim an action was already completed. "
        "Do not invent prices, dates, sources, offers, slots, competitor names, or bookings. "
        "Never include URLs, phone numbers, emails, or internal IDs. "
        "For a greeting, greet briefly and offer the concrete next step for the open trigger. "
        "For an ambiguous message, ask one useful clarification question. "
        "Use at most one question mark. "
        "Return ONLY JSON: {action, body, cta, rationale, wait_seconds}. "
        "action must be send, wait, or end. cta must be one of: none, open_ended, "
        "binary_yes_no, binary_confirm_cancel, multi_choice_slot. "
        "Use wait only when the user asks for more time; include wait_seconds. "
        "Use end only for an explicit close or opt-out."
    )
    payload = {
        "model": model,
        "temperature": 0,
        "seed": 42,
        "max_tokens": 700,
        "reasoning_effort": "low",
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
        ],
    }
    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.post(
                GROQ_URL,
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json=payload,
            )
            response.raise_for_status()
            content = response.json()["choices"][0]["message"]["content"]
        return _validate_reply(_clean_json(content), messages, sent_bodies, merchant, category)
    except httpx.HTTPStatusError as exc:
        wait = 300.0
        if exc.response.status_code == 429:
            reset = exc.response.headers.get("x-ratelimit-reset-tokens", "").rstrip("s")
            try:
                wait = max(5.0, min(65.0, float(reset)))
            except ValueError:
                wait = 60.0
        _disabled_until = time.time() + wait
        return None
    except Exception:
        _disabled_until = time.time() + 300
        return None


def enhance(
    category: dict[str, Any],
    merchant: dict[str, Any],
    trigger: dict[str, Any],
    customer: Optional[dict[str, Any]],
    draft: dict[str, Any],
) -> Optional[dict[str, str]]:
    global _disabled_until
    if not enabled():
        return None

    key = os.getenv("GROQ_API_KEY", "").strip()
    model = os.getenv("GROQ_MODEL", "openai/gpt-oss-20b").strip()
    timeout = float(os.getenv("VERA_LLM_TIMEOUT", "8"))

    context = {
        "category_voice": category.get("voice"),
        "merchant_identity": merchant.get("identity"),
        "trigger": {
            "kind": trigger.get("kind"),
            "urgency": trigger.get("urgency"),
            "payload": trigger.get("payload"),
        },
        "customer": customer,
        "draft": draft,
    }

    system = (
        "You are Vera, a WhatsApp assistant for Indian local businesses. "
        "Rewrite the DRAFT into one natural, specific WhatsApp message. "
        "Use ONLY facts present in CONTEXT or DRAFT. Never invent numbers, prices, dates, sources, offers, slots, competitor names, or completed actions. "
        "Keep the same language preference. Match the category voice. "
        "Write one main ask only, maximum one question mark. "
        "Never include URLs, phone numbers, emails, or internal IDs. "
        "Return ONLY valid JSON with keys body, cta, rationale. "
        "cta must be one of: none, open_ended, binary_yes_no, binary_confirm_cancel, multi_choice_slot. "
        "rationale must be one short sentence explaining the trigger-specific choice."
    )
    payload = {
        "model": model,
        "temperature": 0,
        "seed": 42,
        "max_tokens": 1000,
        "reasoning_effort": "low",
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
        ],
    }

    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.post(
                GROQ_URL,
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json=payload,
            )
            response.raise_for_status()
            content = response.json()["choices"][0]["message"]["content"]
        parsed = _clean_json(content)
        validated = _validate(parsed, draft, category)
        return validated
    except httpx.HTTPStatusError as exc:
        # Back off on rate limits only until the advertised reset; otherwise
        # fall back to the deterministic draft instead of blocking every tick.
        wait = 300.0
        if exc.response.status_code == 429:
            reset = exc.response.headers.get("x-ratelimit-reset-tokens", "").rstrip("s")
            try:
                wait = max(5.0, min(65.0, float(reset)))
            except ValueError:
                wait = 60.0
        _disabled_until = time.time() + wait
        return None
    except Exception:
        _disabled_until = time.time() + 300
        return None
