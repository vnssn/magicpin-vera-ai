"""Vera — deterministic four-context WhatsApp composer + judge API.

The public entry point is ``compose(category, merchant, trigger, customer=None)``.
It returns exactly the five fields required by the challenge brief:
``body, cta, send_as, suppression_key, rationale``.

The same function powers both ``POST /v1/tick`` and ``scripts/build_submission.py``.
No LLM, database, queue or external data call is required.
"""

from __future__ import annotations

import hashlib
import os
import re
import time
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

import conversation
import llm_composer
from context_store import ContextStore, InvalidContext, VALID_SCOPES, store


APP_START = time.time()
app = FastAPI(title="Vera — magicpin AI Challenge", version="2.0.0")

CTA_VALUES = {
    "none",
    "open_ended",
    "binary_yes_no",
    "binary_confirm_cancel",
    "multi_choice_slot",
}

# Template names and the exact placeholder order the composer fills.  The
# judge does not call Meta, but this keeps first-touch template metadata honest.
TEMPLATES: dict[str, tuple[str, ...]] = {
    "vera_merchant_engagement_v1": ("recipient_name", "event", "body"),
    "vera_research_digest_v1": ("recipient_name", "digest_title", "body"),
    "vera_cde_opportunity_v1": ("recipient_name", "event", "body"),
    "vera_compliance_alert_v1": ("recipient_name", "event", "body"),
    "vera_supply_alert_v1": ("recipient_name", "event", "body"),
    "vera_performance_update_v1": ("recipient_name", "event", "body"),
    "vera_local_event_v1": ("recipient_name", "event", "body"),
    "merchant_recall_reminder_v1": ("customer_name", "merchant_name", "event", "body"),
    "merchant_appointment_reminder_v1": ("customer_name", "merchant_name", "event", "body"),
    "merchant_refill_reminder_v1": ("customer_name", "merchant_name", "event", "body"),
    "merchant_winback_v1": ("customer_name", "merchant_name", "event", "body"),
    "merchant_program_followup_v1": ("customer_name", "merchant_name", "event", "body"),
    "merchant_customer_engagement_v1": ("customer_name", "merchant_name", "event", "body"),
}

SUPPORTED_KINDS = {
    "research_digest",
    "research_digest_release",
    "cde_opportunity",
    "regulation_change",
    "supply_alert",
    "category_seasonal",
    "festival_upcoming",
    "festival",
    "perf_dip",
    "seasonal_perf_dip",
    "perf_spike",
    "milestone_reached",
    "review_theme_emerged",
    "active_planning_intent",
    "curious_ask_due",
    "scheduled_recurring",
    "competitor_opened",
    "renewal_due",
    "dormant_with_vera",
    "winback_eligible",
    "gbp_unverified",
    "ipl_match_today",
    "appointment_tomorrow",
    "appointment_reminder",
    "recall_due",
    "chronic_refill_due",
    "customer_lapsed_soft",
    "customer_lapsed_hard",
    "trial_followup",
    "wedding_package_followup",
    "weather_heatwave",
    "local_news_event",
    "category_trend_movement",
    "unplanned_slot_open",
}

# A tiny in-memory dedup ledger for /v1/tick.
_sent_suppressions: set[tuple[str, str, str]] = set()
_recent_sends: dict[tuple[str, str], list[tuple[datetime, str]]] = {}


# ---------------------------------------------------------------------------
# Small formatting helpers
# ---------------------------------------------------------------------------
def _norm(value: Any) -> str:
    return str(value or "").strip()


def _human_kind(kind: str) -> str:
    return _norm(kind).replace("_", " ") or "update"


def _fmt_num(value: Any) -> str:
    try:
        number = int(float(value))
        return f"{number:,}"
    except (TypeError, ValueError):
        return _norm(value)


def _pct_abs(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "0%"
    if abs(number) <= 2:
        number *= 100
    return f"{abs(number):.0f}%"


def _pct_signed(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "0%"
    if abs(number) <= 2:
        number *= 100
    return f"{number:+.0f}%"


def _parse_dt(value: Any) -> Optional[datetime]:
    raw = _norm(value)
    if not raw:
        return None
    raw = raw.replace("Z", "+00:00")
    try:
        if len(raw) == 10:
            raw = raw + "T00:00:00+00:00"
        parsed = datetime.fromisoformat(raw)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    except ValueError:
        return None


def _human_date(value: Any, with_year: bool = False) -> str:
    parsed = _parse_dt(value)
    if not parsed:
        return _norm(value)
    if with_year:
        return f"{parsed.day} {parsed:%b %Y}"
    return f"{parsed.day} {parsed:%b}"


def _human_datetime(value: Any) -> str:
    parsed = _parse_dt(value)
    if not parsed:
        return _norm(value)
    hour = parsed.hour
    suffix = "am" if hour < 12 else "pm"
    hour12 = hour % 12 or 12
    minute = "" if parsed.minute == 0 else f":{parsed.minute:02d}"
    return f"{parsed.day} {parsed:%b}, {hour12}{minute}{suffix}"


def _first_sentence(text: Any, max_len: int = 190) -> str:
    raw = re.sub(r"\s+", " ", _norm(text)).strip()
    if not raw:
        return ""
    match = re.search(r"(?<=[.!?])\s+", raw)
    sentence = raw[: match.start()].strip() if match else raw
    return sentence[:max_len].rstrip()


TOKEN_LABELS = {
    "skin_prep_program_30day": "30-day skin-prep program",
    "delivery_late": "late delivery",
    "post_resolution_window_apr_jun": "Apr-Jun post-resolution lull",
    "kids_yoga_post": "kids yoga post",
    "weight_loss": "weight loss",
    "subscription_expiry": "subscription expiry",
    "what_service_in_demand_this_week": "what service is in demand this week",
    "postcard_or_phone_call": "postcard or phone call",
    "corporate_bulk_thali_package": "corporate bulk thali package",
    "kids_yoga_summer_camp": "kids yoga summer camp",
}


def _clean_list_item(value: Any) -> str:
    raw = _norm(value)
    if raw.lower() in TOKEN_LABELS:
        return TOKEN_LABELS[raw.lower()]
    text = raw.replace("_", " ")
    text = re.sub(r"(\d+)\s+month", lambda m: m.group(1) + "-month", text)
    text = re.sub(r"\bcold cough\b", "cold/cough", text)
    return text


def _trend_text(value: Any) -> str:
    text = _clean_list_item(value)
    return re.sub(r"([+-]\d+)$", lambda m: m.group(1) + "%", text)


def _window_text(value: Any) -> str:
    text = _norm(value) or "7 days"
    match = re.fullmatch(r"(\d+)d", text)
    return f"{match.group(1)} days" if match else text


def _language_mode(customer: Optional[dict[str, Any]]) -> str:
    if not customer:
        return "english"
    pref = _norm((customer.get("identity") or {}).get("language_pref")).lower()
    if pref == "hi" or (pref.startswith("hi") and "mix" not in pref):
        return "hindi"
    if "hi" in pref:
        return "hinglish"
    return "english"


def _owner_salutation(merchant: dict[str, Any], category: dict[str, Any]) -> str:
    identity = merchant.get("identity") or {}
    owner = _norm(identity.get("owner_first_name"))
    name = _norm(identity.get("name")) or "there"
    slug = _norm(merchant.get("category_slug") or category.get("slug")).lower()
    if slug == "dentists":
        if owner:
            return owner if owner.lower().startswith("dr") else f"Dr. {owner}"
        return name
    return owner or name


def _merchant_name(merchant: dict[str, Any]) -> str:
    return _norm((merchant.get("identity") or {}).get("name")) or "the business"


def _locality(merchant: dict[str, Any]) -> str:
    identity = merchant.get("identity") or {}
    return _norm(identity.get("locality")) or _norm(identity.get("city")) or "your area"


def _customer_name(customer: Optional[dict[str, Any]]) -> str:
    if not customer:
        return "there"
    raw = _norm((customer.get("identity") or {}).get("name")) or "there"
    if "(" in raw:
        raw = raw.split("(", 1)[0].strip()
    return raw


def _customer_greeting(customer: Optional[dict[str, Any]]) -> str:
    name = _customer_name(customer)
    if _language_mode(customer) in {"hindi", "hinglish"}:
        return f"Namaste {name}"
    return f"Hi {name}"


def _parent_or_customer_name(customer: Optional[dict[str, Any]]) -> str:
    if not customer:
        return "there"
    raw = _norm((customer.get("identity") or {}).get("name"))
    match = re.search(r"parent:\s*([^)]+)", raw, flags=re.IGNORECASE)
    prefs = customer.get("preferences") or {}
    if match and "parent" in _norm(prefs.get("channel")).lower():
        return match.group(1).strip()
    return _customer_name(customer)


def _active_offers(merchant: dict[str, Any]) -> list[str]:
    return [
        _norm(item.get("title"))
        for item in (merchant.get("offers") or [])
        if isinstance(item, dict) and item.get("status") == "active" and item.get("title")
    ]


def _offer_sentence(merchant: dict[str, Any]) -> str:
    offers = _active_offers(merchant)
    if not offers:
        return ""
    if len(offers) == 1:
        return f"You still have {offers[0]} active."
    return f"You still have {offers[0]} and {offers[1]} active."


def _offer_by_keyword(merchant: dict[str, Any], keyword: str) -> Optional[str]:
    for title in _active_offers(merchant):
        if keyword.lower() in title.lower():
            return title
    return None


def _price_from_offer(title: Optional[str]) -> Optional[int]:
    if not title:
        return None
    match = re.search(r"₹\s*([\d,]+)", title)
    if not match:
        return None
    try:
        return int(match.group(1).replace(",", ""))
    except ValueError:
        return None


def _perf_line(merchant: dict[str, Any]) -> str:
    perf = merchant.get("performance") or {}
    pieces = []
    if perf.get("views") is not None:
        pieces.append(f"{_fmt_num(perf.get('views'))} views")
    if perf.get("calls") is not None:
        pieces.append(f"{_fmt_num(perf.get('calls'))} calls")
    return " and ".join(pieces) or "no recent activity figures"


def _aggregate_fact(merchant: dict[str, Any]) -> str:
    agg = merchant.get("customer_aggregate") or {}
    if agg.get("high_risk_adult_count"):
        return f"{_fmt_num(agg['high_risk_adult_count'])} high-risk adult patients"
    if agg.get("total_active_members"):
        return f"{_fmt_num(agg['total_active_members'])} active members"
    if agg.get("chronic_rx_count"):
        return f"{_fmt_num(agg['chronic_rx_count'])} chronic-Rx customers"
    if agg.get("lapsed_180d_plus"):
        return f"{_fmt_num(agg['lapsed_180d_plus'])} patients lapsed 180+ days"
    if agg.get("lapsed_90d_plus"):
        return f"{_fmt_num(agg['lapsed_90d_plus'])} customers lapsed 90+ days"
    if agg.get("total_unique_ytd"):
        return f"{_fmt_num(agg['total_unique_ytd'])} unique customers YTD"
    return ""


def _digest_item(category: dict[str, Any], trigger: dict[str, Any]) -> Optional[dict[str, Any]]:
    payload = trigger.get("payload") or {}
    digest = category.get("digest") or []
    ids = [
        payload.get("top_item_id"),
        payload.get("digest_item_id"),
        payload.get("alert_id"),
        payload.get("item_id"),
    ]
    for candidate in ids:
        if not candidate:
            continue
        for item in digest:
            if isinstance(item, dict) and item.get("id") == candidate:
                return item
    top_item = payload.get("top_item")
    if isinstance(top_item, dict) and top_item.get("title"):
        return top_item
    if payload.get("title"):
        return {
            "id": payload.get("id"),
            "title": payload.get("title"),
            "source": payload.get("source"),
            "summary": payload.get("summary"),
        }
    return None


def _item_line(item: Optional[dict[str, Any]], field: str) -> str:
    if not item:
        return ""
    return _norm(item.get(field))


def _slot_labels(payload: dict[str, Any]) -> list[str]:
    slots = payload.get("available_slots") or payload.get("next_session_options") or []
    labels = []
    for slot in slots:
        if isinstance(slot, dict):
            label = _norm(slot.get("label")) or _human_datetime(slot.get("iso"))
            if label:
                labels.append(label)
        elif slot:
            labels.append(_norm(slot))
    return labels


def _metric_word(metric: Any) -> str:
    value = _norm(metric).lower()
    return {
        "calls": "calls",
        "views": "profile views",
        "directions": "direction requests",
        "ctr": "click-through rate",
        "leads": "leads",
        "review_count": "reviews",
    }.get(value, _human_kind(value) or "performance")


def _safe_body(body: str) -> str:
    """Strip anything the judge treats as a hard failure."""

    text = _norm(body)
    text = re.sub(r"https?://\S+|www\.\S+", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b", "", text)
    text = re.sub(r"(?<!\d)(?:\+91[\s-]?)?[6-9]\d{9}(?!\d)", "", text)
    text = re.sub(r"\b(?:m|c|trg)_[A-Za-z0-9_-]+\b", "", text)
    text = re.sub(r"\s+([,.;:!?])", lambda m: m.group(1), text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _rationale(
    trigger: dict[str, Any],
    category: dict[str, Any],
    customer: Optional[dict[str, Any]],
    facts: str,
    cta: str,
) -> str:
    tone = _norm((category.get("voice") or {}).get("tone")) or "category-appropriate"
    audience = "customer" if customer else "merchant"
    kind = _norm(trigger.get("kind")) or "trigger"
    fact_text = re.sub(r"\s+", " ", _norm(facts)).strip().rstrip(".")
    return f"{audience.capitalize()} · {tone} · {fact_text}."


# ---------------------------------------------------------------------------
# Trigger handlers
# ---------------------------------------------------------------------------
def _h_research(category, merchant, trigger, customer):
    item = _digest_item(category, trigger)
    if not item:
        return "", "none", "digest item missing"
    who = _owner_salutation(merchant, category)
    source = _item_line(item, "source") or "The new digest"
    title = _item_line(item, "title")
    trial_n = item.get("trial_n")
    segment = _item_line(item, "patient_segment").replace("_", " ")
    segment = segment.replace("high risk adults", "high-risk adult").replace("high risk adult", "high-risk adult")
    agg = _aggregate_fact(merchant)
    audience = f" for your {agg}" if agg and segment and "high-risk" in segment and "high-risk" in agg else ""
    sample = f" (n={_fmt_num(trial_n)})" if trial_n else ""
    body = f"{who}, new from {source}{audience}: {title.rstrip('.')}{sample}. Want the study summary here?"
    return body, "binary_yes_no", f"Offer the supplied findings from {source} for clinical review."


def _h_cde(category, merchant, trigger, customer):
    item = _digest_item(category, trigger)
    if not item:
        return "", "none", "CDE item missing"
    who = _owner_salutation(merchant, category)
    title = _item_line(item, "title")
    source = _item_line(item, "source")
    when = _human_datetime(item.get("date"))
    credits = item.get("credits") or (trigger.get("payload") or {}).get("credits")
    fee = _first_sentence(item.get("actionable")) or _norm((trigger.get("payload") or {}).get("fee")).replace("_", " ")
    body = f"{who}, {title}"
    if when:
        body += f" on {when}"
    tail = []
    if credits:
        tail.append(f"{credits} CDE credits")
    if fee:
        tail.append(fee)
    if tail:
        body += " — " + ". ".join(tail)
    body += ". Want the session outline here before you decide?"
    return body, "binary_yes_no", f"CDE '{title}' on {when or 'the listed date'}"


def _h_regulation(category, merchant, trigger, customer):
    item = _digest_item(category, trigger)
    if not item:
        return "", "none", "compliance item missing"
    who = _owner_salutation(merchant, category)
    source = _item_line(item, "source")
    title = _item_line(item, "title")
    summary = _first_sentence(item.get("summary"))
    deadline = (trigger.get("payload") or {}).get("deadline_iso")
    deadline_text = ""
    if deadline and "effective" not in title.lower() and _norm(deadline) not in title:
        deadline_text = f" effective {_human_date(deadline, with_year=True)}"
    body = f"{who}, {source}: {title}{deadline_text}. {summary} Want me to draft a 5-point audit checklist for your team?"
    return body, "binary_yes_no", f"compliance item '{title}' from {source}"


def _h_supply(category, merchant, trigger, customer):
    payload = trigger.get("payload") or {}
    item = _digest_item(category, trigger)
    molecule = _norm(payload.get("molecule"))
    batches = payload.get("affected_batches") or []
    manufacturer = _norm(payload.get("manufacturer"))
    if not molecule and item:
        title = _item_line(item, "title")
        molecule = title.split(":")[-1].strip() or title
    if not molecule:
        return "", "none", "supply alert missing molecule"
    batch_text = ", ".join(_norm(b) for b in batches if b)
    mfr_text = f" by {manufacturer}" if manufacturer else ""
    source = _item_line(item, "source") or "Supply notice"
    body = f"{_owner_salutation(merchant, category)}, {source} — please check {molecule}{mfr_text}"
    if batch_text:
        body += f" against batches {batch_text}"
    body += f" at {_merchant_name(merchant)}. Shall I draft a stock-check sheet for your pharmacist?"
    return body, "binary_yes_no", "Check supplied batch identifiers before any customer outreach."


def _h_category_seasonal(category, merchant, trigger, customer):
    payload = trigger.get("payload") or {}
    trends = ", ".join(_trend_text(t).replace(" demand ", " ") for t in payload.get("trends", []) if t)
    if not trends:
        return "", "none", "No trend data."
    season = _clean_list_item(payload.get("season")) or "this season"
    who = _owner_salutation(merchant, category)
    body = (f"{who}, {season} pharmacy demand: {trends}. "
            f"Before the next order for {_merchant_name(merchant)}, shall I turn these shifts into a stock-check list?")
    return body, "binary_yes_no", f"Use {season} demand to prioritize inventory review."


def _h_festival(category, merchant, trigger, customer):
    payload = trigger.get("payload") or {}
    who = _owner_salutation(merchant, category)
    name = _merchant_name(merchant)
    festival = payload.get("festival")
    days = payload.get("days_until")
    offers = _active_offers(merchant)
    if not festival:
        return (f"{who}, {name} has {_perf_line(merchant)}. Let’s help members keep their festive workouts on track. "
                "Which class time should lead the holiday schedule?" if merchant.get("category_slug") == "gyms" else
                f"{who}, which festive hours should we show for {name}?"), "open_ended", "Confirm festive schedule before publishing."
    timing = f" is {days} days away" if days is not None else " is coming up"
    if len(offers) >= 2:
        ask = f"Before we plan {name}’s festive post, which service books up first: {offers[0]} or {offers[1]}?"
    else:
        ask = f"Shall I draft a holiday hours post for {name}?"
    return f"{who}, {festival}{timing}. {ask}", "open_ended" if len(offers)>=2 else "binary_yes_no", f"Plan for {festival} without announcing an unapproved package."


def _h_perf_dip(category, merchant, trigger, customer):
    payload = trigger.get("payload") or {}
    who = _owner_salutation(merchant, category)
    metric = _metric_word(payload.get("metric"))
    delta = payload.get("delta_pct")
    window = _window_text(payload.get("window"))
    baseline = payload.get("vs_baseline")
    perf = _perf_line(merchant)
    if delta is None:
        deltas = (merchant.get("performance") or {}).get("delta_7d") or {}
        negatives = sorted(
            [(key, value) for key, value in deltas.items() if isinstance(value, (int, float)) and value < 0],
            key=lambda item: item[1],
        )
        if negatives:
            key, value = negatives[0]
            metric = _metric_word(key.replace("_pct", ""))
            delta = value
    name = _merchant_name(merchant)
    if delta is None or float(delta) >= 0:
        return (f"{who}, I can’t verify a dip at {name}. Your profile shows {perf}. "
                "Shall I draft a quick way to track which services callers ask for this week?"), "binary_yes_no", "Check demand before diagnosing a decline."
    base = f" against a baseline of {_fmt_num(baseline)}" if baseline is not None else ""
    ask = ("Your Google listing is unverified. Shall I outline the verification steps first?"
           if (merchant.get("identity") or {}).get("verified") is False else
           "Shall I draft a quick check of the phone number and opening hours on your listing?")
    return f"{who}, {metric} at {name} fell {_pct_abs(delta)} over {window}{base}. {ask}", "binary_yes_no", "Check listing access before attributing the decline."


def _h_seasonal_dip(category, merchant, trigger, customer):
    payload = trigger.get("payload") or {}
    who = _owner_salutation(merchant, category)
    metric = _metric_word(payload.get("metric"))
    delta = payload.get("delta_pct")
    season_note = _clean_list_item(payload.get("season_note")) or "seasonal acquisition"
    agg = _aggregate_fact(merchant)
    window = _window_text(payload.get("window"))
    audience = f"your {agg}" if agg else "members"
    body = f"{who}, {metric} fell {_pct_abs(delta)} in {window}."
    if payload.get("is_expected_seasonal") and payload.get("season_note"):
        body += f" That fits the {season_note}."
    body += f" Want a one-week attendance challenge for {audience}?"
    return body, "binary_yes_no", f"seasonal dip {_pct_abs(delta)} in {metric}; retention focus"


def _h_perf_spike(category, merchant, trigger, customer):
    payload = trigger.get("payload") or {}
    who = _owner_salutation(merchant, category)
    metric = _metric_word(payload.get("metric"))
    delta = payload.get("delta_pct")
    window = _window_text(payload.get("window"))
    baseline = payload.get("vs_baseline")
    driver = _clean_list_item(payload.get("likely_driver"))
    if delta is None:
        deltas = (merchant.get("performance") or {}).get("delta_7d") or {}
        positives = sorted(
            [(key, value) for key, value in deltas.items() if isinstance(value, (int, float)) and value > 0],
            key=lambda item: item[1],
            reverse=True,
        )
        if positives:
            key, value = positives[0]
            metric = _metric_word(key.replace("_pct", ""))
            delta = value
    baseline_text = f" (baseline {_fmt_num(baseline)})" if baseline is not None else ""
    if delta is None or float(delta) <= 0:
        return "", "none", "No increase in current figures."
    name = _merchant_name(merchant)
    ask = f"The {driver} may have helped. Shall I draft a follow-up for it?" if driver else "Shall I draft a post with your opening hours?"
    if (merchant.get("identity") or {}).get("verified") is False:
        ask = "Your Google listing is still unverified. Want the verification steps while interest is up?"
    body = f"{who}, {metric} at {name} rose {_pct_abs(delta)} over {window}{baseline_text}. {ask}"
    return body, "binary_yes_no", f"Follow up on the {_pct_abs(delta)} increase without assuming its cause."


def _h_milestone(category, merchant, trigger, customer):
    payload = trigger.get("payload") or {}
    who = _owner_salutation(merchant, category)
    metric = _metric_word(payload.get("metric"))
    value_now = payload.get("value_now")
    milestone = payload.get("milestone_value")
    if value_now is not None and milestone is not None:
        if float(value_now) < float(milestone):
            gap = float(milestone) - float(value_now)
            gap_text = f"{gap:.0f}" if gap % 1 else f"{int(gap)}"
            body = (
                f"{who}, you're at {_fmt_num(value_now)} {metric} — {gap_text} away from "
                f"{_fmt_num(milestone)}. "
            )
            if "review" in metric:
                body += f"Shall I draft a one-line request for honest feedback for {_merchant_name(merchant)}’s receipts?"
            else:
                body += "Shall I draft a progress update for your team?"
            return body, "binary_yes_no", f"{metric} {value_now}/{milestone}, {gap_text} to go"
        body = (
            f"{who}, you've crossed {_fmt_num(milestone)} {metric}. Want me to draft a short "
            "thank-you GBP post and a 3-line WhatsApp for your regulars?"
        )
        return body, "binary_yes_no", f"{metric} crossed {milestone}"
    perf = _perf_line(merchant)
    return (f"{who}, {_merchant_name(merchant)} recorded {perf}. "
            "Which number should we set a target for next?"), "open_ended", "Set a measurable goal without claiming an unspecified milestone."


def _h_review_theme(category, merchant, trigger, customer):
    payload = trigger.get("payload") or {}
    who = _owner_salutation(merchant, category)
    theme = _clean_list_item(payload.get("theme")) or "a recurring theme"
    occurrences = payload.get("occurrences_30d")
    quote = _norm(payload.get("common_quote"))
    body = f"{who}, {_fmt_num(occurrences) if occurrences else 'Several'} reviews in 30 days mention {theme}"
    if quote:
        body += f" — one says '{quote}'"
    body += ". Want a reply your team can use without promising a delivery time?"
    return body, "binary_yes_no", f"review theme {theme} ({occurrences or 'multiple'} mentions)"


def _history_numbers(merchant: dict[str, Any]) -> dict[str, Any]:
    history = merchant.get("conversation_history") or []
    text = " ".join(_norm(turn.get("body")) for turn in history if isinstance(turn, dict))
    result: dict[str, Any] = {"text": text}
    for key, pattern in {
        "orders_per_day": r"(\d+)\s*orders/day",
        "weeks": r"(\d+)-week",
        "classes_per_week": r"(\d+)\s*classes/week",
        "price": r"₹\s*([\d,]+)",
    }.items():
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            result[key] = match.group(1)
    ages = re.search(r"age[s]?\s*(\d+)\s*-\s*(\d+)", text, flags=re.IGNORECASE)
    if ages:
        result["age_min"], result["age_max"] = ages.group(1), ages.group(2)
    return result


def _h_planning(category, merchant, trigger, customer):
    payload = trigger.get("payload") or {}
    topic = _clean_list_item(payload.get("intent_topic")) or "your plan"
    who = _owner_salutation(merchant, category)
    low = topic.lower()
    history = _history_numbers(merchant)

    if "thali" in low:
        offer = _offer_by_keyword(merchant, "thali")
        price = _price_from_offer(offer)
        orders = history.get("orders_per_day")
        if price:
            body = (f"{who}, corporate thali draft for {_locality(merchant)} offices: "
                    f"10 weekday lunches at ₹{price} each come to ₹{price * 10:,}. ")
            if orders:
                body += f"With your usual {orders} orders/day, I’d start with one office. "
            body += "How many extra thalis can the kitchen handle at noon?"
            return body, "open_ended", f"planning draft using live {offer} and {orders or 'existing'} orders/day"

    if "yoga" in low and "kids" in low:
        terms = []
        for key, unit in (("weeks","weeks"), ("classes_per_week","classes/week")):
            if key in history:
                terms.append(f"{history[key]} {unit}")
        if "age_min" in history:
            terms.append(f"ages {history['age_min']}–{history['age_max']}")
        if "price" in history:
            terms.append(f"₹{history['price']} per child")
        details = ", ".join(terms) or "a trial class for families"
        body = (f"{who}, proposed parent invite: “Kids’ summer yoga at {_merchant_name(merchant)} — "
                f"{details}.” Which start date should I add?")
        return body, "open_ended", "Turn the earlier program proposal into a parent invite pending a start date."

    offer = (_active_offers(merchant) or [None])[0]
    anchor = f"your live {offer}" if offer else f"your current profile ({_perf_line(merchant)})"
    body = (
        f"{who}, here's a starter draft for {topic}: I'll use {anchor} as the anchor and keep it to "
        "one simple ask. Want me to send the full draft here for a quick review?"
    )
    return body, "binary_yes_no", f"planning intent for {topic}; anchor {anchor}"


def _h_curious(category, merchant, trigger, customer):
    payload = trigger.get("payload") or {}
    who = _owner_salutation(merchant, category)
    offers = _active_offers(merchant)
    perf = merchant.get("performance") or {}
    calls = (perf.get("delta_7d") or {}).get("calls_pct")
    anchor = f"calls {_pct_signed(calls)} over 7 days" if calls else _perf_line(merchant)
    if len(offers) > 1:
        ask = f"Which gets more enquiries this week: {offers[0]} or {offers[1]}?"
    elif offers:
        ask = f"Are people asking about {offers[0]} for dine-in or takeaway?" if merchant.get("category_slug") == "restaurants" else f"What do people ask about {offers[0]}?"
    else:
        ask = "What are callers asking for most this week?"
    return f"{who}, {_merchant_name(merchant)}: {anchor}. {ask}", "open_ended", "Use recent demand to choose the next profile highlight."


def _h_competitor(category, merchant, trigger, customer):
    payload = trigger.get("payload") or {}
    who = _owner_salutation(merchant, category)
    competitor = _norm(payload.get("competitor_name"))
    distance = payload.get("distance_km")
    their_offer = _norm(payload.get("their_offer"))
    opened = _human_date(payload.get("opened_date"), with_year=True)
    own_offer = (_active_offers(merchant) or [None])[0]
    if competitor:
        body = f"{who}, {competitor} opened"
        if distance:
            body += f" {distance} km away"
        if opened:
            body += f" on {opened}"
        if their_offer:
            body += f" and is advertising {their_offer}"
        body += "."
        if own_offer:
            body += f" Your {own_offer} is live in {_locality(merchant)}."
        else:
            body += f" Your profile is still doing {_perf_line(merchant)}, so lead with your actual service proof."
        body += " Shall I draft a Google post explaining what your service includes?"
        return body, "binary_yes_no", f"competitor {competitor} at {distance or 'nearby'} km"
    anchor = own_offer or _perf_line(merchant)
    body = (f"{who}, your profile has {_perf_line(merchant)}. With local competition in {_locality(merchant)}, "
            f"shall I spotlight {anchor} in a post for {_merchant_name(merchant)}?")
    return body, "binary_yes_no", "Differentiate with the live listing without asserting an unverified opening."


def _h_renewal(category, merchant, trigger, customer):
    payload = trigger.get("payload") or {}
    who = _owner_salutation(merchant, category)
    days = payload.get("days_remaining")
    plan = _norm(payload.get("plan")) or _norm((merchant.get("subscription") or {}).get("plan")) or "current"
    amount = payload.get("renewal_amount")
    body = f"{who}, your {plan} plan renews in {_fmt_num(days)} days"
    if amount:
        body += f" (₹{_fmt_num(amount)})"
    body += f". Want a quick rundown of {_merchant_name(merchant)}’s results before you decide?"
    return body, "binary_yes_no", f"renewal in {days} days for {plan}"


def _h_dormant(category, merchant, trigger, customer):
    payload = trigger.get("payload") or {}
    who = _owner_salutation(merchant, category)
    days = payload.get("days_since_last_merchant_message")
    intro = f"it’s been {days} days since we spoke" if days else "it’s been a while. Here’s a quick update"
    change = ((merchant.get("performance") or {}).get("delta_7d") or {}).get("calls_pct")
    fact = f"calls {_pct_signed(change)} over 7 days" if change else _perf_line(merchant)
    topic = "menu" if merchant.get("category_slug") == "restaurants" else "service list"
    body = f"{who}, {intro}. {_merchant_name(merchant)}: {fact}. Can I draft a clearer {topic} for your Google profile?"
    return body, "binary_yes_no", "Restart with one practical listing improvement tied to recent demand."


def _h_winback(category, merchant, trigger, customer):
    payload = trigger.get("payload") or {}
    who = _owner_salutation(merchant, category)
    days = payload.get("days_since_expiry")
    dip = payload.get("perf_dip_pct")
    lapsed = payload.get("lapsed_customers_added_since_expiry")
    body = f"{who}, your plan expired"
    if days:
        body += f" {_fmt_num(days)} days ago"
    if not lapsed and dip is not None:
        body += f" and profile actions are down {_pct_abs(dip)} since"
    if lapsed:
        body += f"; {_fmt_num(lapsed)} more customers have lapsed"
    body += ". Want a short return invite for customers who opted in?"
    return body, "binary_yes_no", f"winback after {days or 'multi'} days; {lapsed or 'several'} lapsed customers"


def _h_unverified(category, merchant, trigger, customer):
    payload = trigger.get("payload") or {}
    if (merchant.get("identity") or {}).get("verified") is True or payload.get("verified") is True:
        return "", "none", "Already verified."
    path = _clean_list_item(payload.get("verification_path"))
    route = f" by {path}" if path else ""
    body = (f"{_owner_salutation(merchant, category)}, {_merchant_name(merchant)} is still unverified on Google in {_locality(merchant)}. "
            f"Your listing had {_perf_line(merchant)}. Want the steps to verify{route}?")
    return body, "binary_yes_no", "Guide verification without promising an uplift."


def _h_ipl(category, merchant, trigger, customer):
    payload = trigger.get("payload") or {}
    who = _owner_salutation(merchant, category)
    event = payload.get("match") or "the match"
    if payload.get("venue"):
        event += f" at {payload['venue']}"
    when = _human_datetime(payload.get("match_time_iso"))
    if when:
        event += f" ({when})"
    body = (f"{who}, ahead of {event}, shall I draft a match-day takeaway post for "
            f"{_merchant_name(merchant)} in {_locality(merchant)} with a pre-match pickup reminder?")
    return body, "binary_yes_no", "Use local kickoff timing without assuming a weekday offer applies."


def _h_appointment(category, merchant, trigger, customer):
    payload = trigger.get("payload") or {}
    name = _merchant_name(merchant)
    when = _human_datetime(payload.get("appointment_time_iso") or payload.get("appointment_iso"))
    tomorrow = trigger.get("kind") == "appointment_tomorrow"
    hindi = _language_mode(customer) != "english"
    service = _clean_list_item(payload.get("service")) or "appointment"
    detail = when or (("Kal" if hindi else "tomorrow") if tomorrow else "")
    if hindi:
        body = f"Namaste {_customer_name(customer)}, {name}, {_locality(merchant)} se. {detail} ki {service} confirm karne ke liye 1 bhejein, time badalne ke liye 2."
    else:
        body = f"Hi {_customer_name(customer)}, {name} in {_locality(merchant)} here. For your {service} {detail}, reply 1 to confirm or 2 to reschedule."
    return body, "binary_confirm_cancel", "Confirm the appointment without inventing a time or adding a promotion."


def _h_recall(category, merchant, trigger, customer):
    payload = trigger.get("payload") or {}
    service = _clean_list_item(payload.get("service_due")) or "follow-up"
    slots = _slot_labels(payload)[:2]
    due = _human_date(payload.get("due_date"))
    hindi = _language_mode(customer) != "english"
    intro = f"{_customer_greeting(customer)}, {_merchant_name(merchant)}"
    if due:
        intro += f" se. Aapki {service} {due} ko due hai." if hindi else f" here. Your {service} is due on {due}."
    else:
        last = _human_date((customer.get("relationship") or {}).get("last_visit"))
        intro += " se." if hindi else " here."
        if last:
            intro += f" Hamare record ke mutabik aapki last visit {last} ko thi." if hindi else f" Your last visit was on {last}."
    if len(slots) == 2:
        ask = (f"1 — {slots[0]} ya 2 — {slots[1]}. Apna preferred slot 1 ya 2 bhejkar batayein."
               if hindi else f"Reply 1 for {slots[0]} or 2 for {slots[1]}.")
        return f"{intro} {ask}", "multi_choice_slot", f"Offer the two supplied slots for {service}."
    if slots:
        ask = f"{slots[0]} theek rahega?" if hindi else f"Would {slots[0]} work?"
    else:
        visit = "class" if merchant.get("category_slug") == "gyms" else service
        ask = f"{visit} ke liye timings bhejein?" if hindi else f"Would you like {visit} times for this week?"
    return f"{intro} {ask}", "binary_yes_no", f"Ask about timing for {service} without implying a booking."


def _h_refill(category, merchant, trigger, customer):
    payload = trigger.get("payload") or {}
    due = _human_date(payload.get("stock_runs_out_iso"))
    name = _customer_name(customer)
    shop = _merchant_name(merchant)
    prefs = customer.get("preferences") or {}
    if not due:
        last = _human_date((customer.get("relationship") or {}).get("last_visit"))
        if not last:
            return "", "none", "No refill or visit date."
        body = (f"Hi {name}, {shop} here. After your {last} visit, would you like our team to check whether a refill is due?"
                if _language_mode(customer) == "english" else
                f"Namaste {name}, {shop} se. {last} ki visit ke baad refill due hai ya nahi, check karein?")
        return body, "binary_yes_no", "Verify refill status before proposing any supply."
    previous = _human_date(payload.get("last_refill"))
    cycle = f"pichhla refill {previous} ko tha. Agla " if previous else ""
    morning = prefs.get("preferred_slots") == "morning_delivery"
    if _language_mode(customer) != "english":
        request = "Subah ki delivery ke liye availability" if morning else "Availability"
        body = f"Namaste, {shop}, {_locality(merchant)} se. {name} ka {cycle}refill {due} ke aas-paas due hai. {request} check kar dein?"
    else:
        body = f"Hi {name}, {shop} here. Your refill is expected around {due}. Shall we check availability?"
    return body, "binary_yes_no", "Confirm interest before dispatch and keep medication details private."


def _h_lapsed(category, merchant, trigger, customer):
    payload = trigger.get("payload") or {}
    last = _human_date((customer.get("relationship") or {}).get("last_visit"))
    days = payload.get("days_since_last_visit")
    shop = _merchant_name(merchant)
    slug = merchant.get("category_slug")
    hindi = _language_mode(customer) != "english"
    greeting = f"{_customer_greeting(customer)}, {shop}"
    if hindi:
        detail = f" Hamare record ke mutabik aapki last visit {last} ko thi." if last else ""
        ask = "Dobara aane se pehle pickup timings bhej dein?" if slug == "pharmacies" else "Is hafte ke timings bhejein?"
        return f"{greeting} se.{detail} {ask}", "binary_yes_no", "Check interest in returning in the preferred language."
    detail = f" It’s been {days} days since your last visit." if days else (f" Our records show we last saw you on {last}." if last else "")
    if slug == "gyms":
        timing = "a weekday evening" if (customer.get("preferences") or {}).get("preferred_slots") == "weekday_evening" else "this week"
        ask = f"Ready to ease back in with one session on {timing}?" if timing != "this week" else "Up for one easy session this week?"
    elif slug == "dentists":
        ask = "Would you like us to check when your next dental review is due?"
    else:
        ask = "Would you like our opening hours for this week?"
    return f"{greeting} here.{detail} {ask}", "binary_yes_no", "Offer an easy return without assuming eligibility or a commitment."


def _h_trial(category, merchant, trigger, customer):
    if not customer:
        return "", "none", "customer context missing"
    payload = trigger.get("payload") or {}
    name = _parent_or_customer_name(customer)
    child = _customer_name(customer)
    merchant_name = _merchant_name(merchant)
    trial_date = _human_date(payload.get("trial_date"), with_year=True)
    labels = _slot_labels(payload)
    date = f" on {trial_date}" if trial_date else ""
    if _norm((customer.get("identity") or {}).get("language_pref")).startswith("ta") and labels:
        body = (f"Vanakkam {name}, {merchant_name} here. Thanks for bringing {child} to the trial{date}. "
                f"Next session {labels[0]}. Indha time ungaḷukku okay-va?")
    else:
        subject = f"bringing {child} to the trial" if child != name else "joining the trial"
        ask = f"Does {labels[0]} work for the next session?" if labels else "Would you like the next session times?"
        body = f"Hi {name}, {merchant_name} here. Thanks for {subject}{date}. {ask}"
    return body, "binary_yes_no", f"Follow up on the trial with {name}."


def _h_wedding(category, merchant, trigger, customer):
    payload = trigger.get("payload") or {}
    name = _customer_name(customer)
    shop = _merchant_name(merchant)
    wedding = _human_date(payload.get("wedding_date"))
    trial = _human_date(payload.get("trial_completed"))
    prefs = customer.get("preferences") or {}
    stylist = prefs.get("preferred_stylist")
    who = f" with {stylist}" if stylist else ""
    event = f" on {wedding}" if wedding else ""
    intro = f"Following your {trial} bridal trial" if trial else "For your bridal plan"
    ask = f"shall we check availability{who} for a skin-prep consultation?"
    if _norm((customer.get("identity") or {}).get("language_pref")).startswith("te"):
        ask = f"skin-prep consultation{who} ki timings pampinchala?"
    return (f"Hi {name}, {shop} here. {intro} for your wedding{event}, {ask}",
            "binary_yes_no", "Use the trial and stylist preference without claiming an open booking.")


def _h_weather(category, merchant, trigger, customer):
    payload = trigger.get("payload") or {}
    who = _owner_salutation(merchant, category)
    temp = payload.get("temp_c") or payload.get("temperature_c")
    city = _norm(payload.get("city")) or _locality(merchant)
    slug = _norm(merchant.get("category_slug") or category.get("slug")).lower()
    temp_text = f"{_fmt_num(temp)}°C" if temp is not None else "the heatwave"
    idea = {"restaurants": "a takeaway timing update", "gyms": "a class timing update",
            "pharmacies": "a summer stock checklist", "salons": "a summer hair-care post"}.get(slug, "an opening-hours update")
    body = f"{who}, the heatwave alert for {city} lists {temp_text}. Shall I draft {idea} for {_merchant_name(merchant)}?"
    return body, "binary_yes_no", "Respond to the heat alert without predicting demand."


def _h_local_news(category, merchant, trigger, customer):
    payload = trigger.get("payload") or {}
    who = _owner_salutation(merchant, category)
    event = _norm(payload.get("event")) or _norm(payload.get("headline"))
    area = _norm(payload.get("area")) or _locality(merchant)
    if not event:
        return "", "none", "local news event missing"
    body = f"{who}, {event} is affecting {area}. Want me to draft a short local GBP post and a 3-line WhatsApp that tells customers how you're responding?"
    return body, "binary_yes_no", f"local event '{event}' in {area}"


def _h_trend(category, merchant, trigger, customer):
    payload = trigger.get("payload") or {}
    who = _owner_salutation(merchant, category)
    query = _norm(payload.get("query")) or "a category search"
    delta = payload.get("delta_yoy")
    segment = _clean_list_item(payload.get("segment_age"))
    if delta is None:
        return "", "none", "Missing trend magnitude."
    body = f"{who}, searches for '{query}' changed by {_pct_signed(delta)} year-on-year"
    if segment:
        body += f" ({segment})"
    body += f". Shall I draft a Google post for {_merchant_name(merchant)} around that search?"
    return body, "binary_yes_no", f"trend '{query}' {_pct_signed(delta)} YoY"


def _h_unplanned_slot(category, merchant, trigger, customer):
    if not customer:
        return "", "none", "customer context missing"
    payload = trigger.get("payload") or {}
    name = _customer_name(customer)
    merchant_name = _merchant_name(merchant)
    labels = _slot_labels(payload)
    slot_text = labels[0] if labels else _norm(payload.get("slot_label")) or "a slot"
    body = f"Hi {name}, {merchant_name} here. A {slot_text} slot just opened up. Want me to hold it for you? Reply YES and the team will confirm."
    return body, "binary_yes_no", f"unplanned slot {slot_text} for {name}"


def _h_generic(category, merchant, trigger, customer):
    payload = trigger.get("payload") or {}
    topic = _clean_list_item(payload.get("headline") or payload.get("title") or payload.get("event")
                             or payload.get("topic") or payload.get("metric_or_topic"))
    if not topic:
        return "", "none", "No verifiable event detail."
    name = _merchant_name(merchant)
    if customer:
        return (f"{_customer_greeting(customer)}, {name} here. {topic}. Would you like the details?",
                "binary_yes_no", "Ask before sharing more details.")
    who = _owner_salutation(merchant, category)
    body = f"{who}, {topic}. Shall I draft a short update for {name} in {_locality(merchant)}?"
    return body, "binary_yes_no", "Use the supplied event without inferring its impact."


HANDLERS = {
    "research_digest": _h_research,
    "research_digest_release": _h_research,
    "cde_opportunity": _h_cde,
    "regulation_change": _h_regulation,
    "supply_alert": _h_supply,
    "category_seasonal": _h_category_seasonal,
    "festival_upcoming": _h_festival,
    "festival": _h_festival,
    "perf_dip": _h_perf_dip,
    "seasonal_perf_dip": _h_seasonal_dip,
    "perf_spike": _h_perf_spike,
    "milestone_reached": _h_milestone,
    "review_theme_emerged": _h_review_theme,
    "active_planning_intent": _h_planning,
    "curious_ask_due": _h_curious,
    "scheduled_recurring": _h_curious,
    "competitor_opened": _h_competitor,
    "renewal_due": _h_renewal,
    "dormant_with_vera": _h_dormant,
    "winback_eligible": _h_winback,
    "gbp_unverified": _h_unverified,
    "ipl_match_today": _h_ipl,
    "appointment_tomorrow": _h_appointment,
    "appointment_reminder": _h_appointment,
    "recall_due": _h_recall,
    "chronic_refill_due": _h_refill,
    "customer_lapsed_soft": _h_lapsed,
    "customer_lapsed_hard": _h_lapsed,
    "trial_followup": _h_trial,
    "wedding_package_followup": _h_wedding,
    "weather_heatwave": _h_weather,
    "local_news_event": _h_local_news,
    "category_trend_movement": _h_trend,
    "unplanned_slot_open": _h_unplanned_slot,
}


# ---------------------------------------------------------------------------
# Public composer
# ---------------------------------------------------------------------------
def _message_options(category, merchant, trigger, customer, original):
    """Return grounded alternatives with the same delivery purpose and reply contract."""
    yield original, 0.0
    body, cta, reason = original
    if not body:
        return
    data = trigger.get("payload") or {}
    kind = trigger.get("kind")
    shop = _merchant_name(merchant)
    who = _owner_salutation(merchant, category)
    area = _locality(merchant)
    name = _customer_name(customer)
    hindi = _language_mode(customer) != "english"
    slug = merchant.get("category_slug")
    if customer:
        if kind == "appointment_tomorrow" and data.get("placeholder") and hindi:
            yield (f"Namaste {name}, {shop}, {area} se. Kal aap aa paayenge? "
                   "Appointment confirm karne ke liye 1, time badalne ke liye 2 bhejein.", cta, reason), 1.0
        return

    # Keep alternate phrasing for follow-ups when the default wording was recently used.
    perf = merchant.get("performance") or {}
    change = (perf.get("delta_7d") or {}).get("calls_pct")
    if kind == "dormant_with_vera" and isinstance(change, (int, float)) and change and slug in {"restaurants", "salons"}:
        topic = "menu" if slug == "restaurants" else "service list"
        days = data.get("days_since_last_merchant_message")
        intro = f"it’s been {days} days. " if days else "a quick update. "
        direction = "fell" if change < 0 else "rose"
        yield (f"{who}, {intro}Calls to {shop} {direction} {_pct_abs(change)} in 7 days. "
               f"Want a clearer {topic} for your Google listing?", cta, reason), -0.5
    if kind == "perf_spike" and data.get("likely_driver") and isinstance(data.get("delta_pct"), (float, int)) and data["delta_pct"] > 0:
        driver = _clean_list_item(data["likely_driver"])
        window = _window_text(data.get("window"))
        metric = _metric_word(data.get("metric"))
        yield (f"{who}, {metric} at {shop} rose {_pct_abs(data['delta_pct'])} in {window}. "
               f"The {driver} may be helping. Want a follow-up post while interest is up?", cta, reason), -0.5
    if kind == "category_seasonal" and data.get("season"):
        for trend in data.get("trends") or []:
            match = re.fullmatch(r"(.+)_demand_([+-]\d+)", str(trend))
            if match and int(match[2]) > 0:
                item = _clean_list_item(match[1])
                season = _clean_list_item(data["season"])
                yield (f"{who}, {season} demand for {item} is up {match[2][1:]}%. "
                       f"Want a stock checklist for {shop} before the next order?", cta,
                       f"Prioritize the rise in {item} demand before restocking."), min(int(match[2]), 100) / 100


def _choose_message(category, merchant, trigger, customer, original):
    history = (customer or merchant).get("conversation_history") or []
    previous = [_norm(t.get("body")).casefold() for t in history
                if isinstance(t, dict) and t.get("from") in {"vera", "bot", "merchant_on_behalf"}]

    def quality(candidate):
        option, relevance = candidate
        text = option[0].casefold()
        words = set(text.split())
        overlap = max((len(words & set(old.split())) / max(1,len(words | set(old.split())))
                       for old in previous[-5:]), default=0)
        # Prefer a single signal and avoid near-duplicates of recent outreach.
        return (relevance - 3 * overlap - max(0, text.count("%") - 1)
                - max(0, len(text) - 160) / 80)

    candidates = [(o, weight) for o, weight in _message_options(category, merchant, trigger, customer, original)
                  if o[0] and o[0].casefold() not in previous and o[0].count("?") <= 1]
    if not candidates:
        return "", "none", "No new message to send."
    return max(candidates, key=quality)[0]


def compose(
    category: dict[str, Any],
    merchant: dict[str, Any],
    trigger: dict[str, Any],
    customer: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Compose one deterministic WhatsApp message from the four contexts."""

    category = category or {}
    merchant = merchant or {}
    trigger = trigger or {}
    kind = _norm(trigger.get("kind"))
    scope = _norm(trigger.get("scope")) or ("customer" if customer else "merchant")
    if scope != "customer" and (kind in REMINDER_SCOPES or kind in MARKETING_SCOPES):
        return {"body": "", "cta": "none", "send_as": "vera",
                "suppression_key": _norm(trigger.get("suppression_key")) or kind,
                "rationale": "Customer message requires a matching audience."}

    if scope == "customer" and not customer:
        return {
            "body": "",
            "cta": "none",
            "send_as": "merchant_on_behalf",
            "suppression_key": _norm(trigger.get("suppression_key")) or f"{kind}:missing_customer",
            "rationale": "Customer-scoped trigger has no matching customer context; skipped.",
        }

    if scope != "customer":
        customer = None
    elif customer and (
        (merchant.get("merchant_id") and merchant["merchant_id"] != customer.get("merchant_id"))
        or (trigger.get("customer_id") and trigger["customer_id"] != customer.get("customer_id"))
    ):
        return {"body": "", "cta": "none", "send_as": "merchant_on_behalf",
                "suppression_key": _norm(trigger.get("suppression_key")) or kind,
                "rationale": "Customer identity mismatch."}

    if customer and customer.get("merchant_id") and trigger.get("merchant_id"):
        if customer.get("merchant_id") != trigger.get("merchant_id"):
            return {
                "body": "",
                "cta": "none",
                "send_as": "merchant_on_behalf",
                "suppression_key": _norm(trigger.get("suppression_key")) or f"{kind}:mismatch",
                "rationale": "Customer does not belong to the trigger merchant; skipped.",
            }

    handler = HANDLERS.get(kind, _h_generic)
    if customer and kind not in REMINDER_SCOPES and kind not in MARKETING_SCOPES:
        handler = _h_generic
    original = handler(category, merchant, trigger, customer)
    body, cta, facts = _choose_message(category, merchant, trigger, customer, original)
    identity = merchant.get("identity") or {}
    languages = identity.get("languages") or []
    preference = identity.get("language_pref") or (languages[0] if languages else "")
    if body and not customer and _norm(preference).lower().startswith("hi"):
        # Keep technical facts and proper names verbatim while localising the ask.
        body = "Namaste " + body
        body = re.sub(r"(?i)\b(?:shall I|want me to|can I) draft (.+)\?$", r"\1 ka draft bana doon?", body)
    body = _safe_body(body)
    if cta == "open_ended" and re.search(r"(?i)\b(want me to|shall I|would you like)\b[^?]*\?$", body):
        cta = "binary_yes_no"
    if cta not in CTA_VALUES:
        cta = "none"

    send_as = "merchant_on_behalf" if (customer is not None and scope == "customer") else "vera"
    suppression_key = _norm(trigger.get("suppression_key")) or (
        f"{kind}:{_norm(trigger.get('merchant_id')) or _norm(merchant.get('merchant_id'))}:"
        f"{_norm(trigger.get('id'))}"
    )
    rationale = _rationale(trigger, category, customer, facts or kind, cta)

    return {
        "body": body,
        "cta": cta,
        "send_as": send_as,
        "suppression_key": suppression_key,
        "rationale": rationale,
    }


# ---------------------------------------------------------------------------
# Consent + eligibility
# ---------------------------------------------------------------------------
REMINDER_SCOPES = {
    "appointment_tomorrow": {"appointment_reminders"},
    "appointment_reminder": {"appointment_reminders"},
    "recall_due": {"recall_reminders", "recall_alerts"},
    "chronic_refill_due": {"refill_reminders"},
}

MARKETING_SCOPES = {
    "customer_lapsed_soft": {"winback_offers", "promotional_offers", "program_updates", "kids_program_updates"},
    "customer_lapsed_hard": {"winback_offers", "promotional_offers", "program_updates", "kids_program_updates"},
    "trial_followup": {"program_updates", "kids_program_updates", "promotional_offers"},
    "wedding_package_followup": {"bridal_package_followup", "appointment_reminders", "promotional_offers"},
    "unplanned_slot_open": {"appointment_reminders", "promotional_offers"},
}


def customer_consent_ok(
    trigger: dict[str, Any],
    merchant: dict[str, Any],
    customer: Optional[dict[str, Any]],
) -> bool:
    """Return True only when the customer context explicitly permits this send."""

    if not customer:
        return False
    if _norm(trigger.get("scope")) != "customer":
        return False
    if not merchant.get("merchant_id") or merchant["merchant_id"] != customer.get("merchant_id"):
        return False
    if trigger.get("customer_id") and trigger["customer_id"] != customer.get("customer_id"):
        return False
    if customer.get("merchant_id") != trigger.get("merchant_id"):
        return False
    prefs = customer.get("preferences") or {}
    if prefs.get("reminder_opt_in") is False:
        return False
    scopes = set((customer.get("consent") or {}).get("scope") or [])
    if not scopes:
        return False
    kind = _norm(trigger.get("kind"))
    required = REMINDER_SCOPES.get(kind)
    if required:
        return bool(scopes & required)
    allowed = MARKETING_SCOPES.get(kind)
    if allowed:
        return bool(scopes & allowed)
    return False  # Unknown purposes require an explicit permission mapping.


def _payload_meaningful(payload: dict[str, Any]) -> bool:
    if not isinstance(payload, dict) or not payload:
        return False
    if payload.get("placeholder") is True:
        return False
    ignored = {"category", "placeholder", "metric_or_topic"}
    return any(value not in (None, "", [], {}) for key, value in payload.items() if key not in ignored)


def _message_is_safe(body: str) -> bool:
    if not body or len(body) < 20:
        return False
    if re.search(r"https?://|www\.", body, flags=re.IGNORECASE):
        return False
    if re.search(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b", body):
        return False
    if re.search(r"(?<!\d)(?:\+91[\s-]?)?[6-9]\d{9}(?!\d)", body):
        return False
    if re.search(r"\b(?:m|c|trg)_[A-Za-z0-9_-]+\b", body):
        return False
    if body.count("?") > 1:
        return False
    return True


def _is_expired(trigger: dict[str, Any], now: datetime) -> bool:
    expires = _parse_dt(trigger.get("expires_at"))
    return bool(expires and expires <= now)


def _conversation_id(merchant_id: str, trigger: dict[str, Any]) -> str:
    key = _norm(trigger.get("suppression_key")) or _norm(trigger.get("id")) or "event"
    kind = _norm(trigger.get("kind")) or "event"
    stem = re.sub(r"[^A-Za-z0-9_]+", "_", f"{merchant_id}_{kind}_{key}").strip("_")[:52]
    digest = hashlib.sha1(f"{merchant_id}|{trigger.get('customer_id')}|{kind}|{key}".encode("utf-8")).hexdigest()[:8]
    return f"conv_{stem}_{digest}"


def _event_line(trigger: dict[str, Any], category: dict[str, Any]) -> str:
    item = _digest_item(category, trigger)
    if item and item.get("title"):
        return _norm(item.get("title"))[:120]
    payload = trigger.get("payload") or {}
    for key in ("match", "festival", "competitor_name", "metric", "intent_topic", "theme", "molecule"):
        if payload.get(key):
            return _clean_list_item(payload.get(key))[:120]
    return _human_kind(trigger.get("kind"))


def _template_payload(name: str, params: list[Any]) -> tuple[str, list[str]]:
    expected = TEMPLATES.get(name)
    if expected is not None and len(params) != len(expected):
        raise ValueError(f"template {name} expects {len(expected)} params, got {len(params)}")
    return name, [str(p) for p in params]


def _template_metadata(
    result: dict[str, Any],
    category: dict[str, Any],
    merchant: dict[str, Any],
    trigger: dict[str, Any],
    customer: Optional[dict[str, Any]],
) -> tuple[str, list[str]]:
    kind = _norm(trigger.get("kind"))
    body = result.get("body") or ""
    event = _event_line(trigger, category)
    if customer is None:
        recipient = _owner_salutation(merchant, category)
        if kind in {"research_digest", "research_digest_release"}:
            return _template_payload("vera_research_digest_v1", [recipient, event, body])
        if kind == "cde_opportunity":
            return _template_payload("vera_cde_opportunity_v1", [recipient, event, body])
        if kind == "regulation_change":
            return _template_payload("vera_compliance_alert_v1", [recipient, event, body])
        if kind == "supply_alert":
            return _template_payload("vera_supply_alert_v1", [recipient, event, body])
        if kind in {"perf_dip", "seasonal_perf_dip", "perf_spike", "milestone_reached", "review_theme_emerged"}:
            return _template_payload("vera_performance_update_v1", [recipient, event, body])
        if kind == "ipl_match_today":
            return _template_payload("vera_local_event_v1", [recipient, event, body])
        return _template_payload("vera_merchant_engagement_v1", [recipient, event, body])

    customer_name = _customer_name(customer)
    merchant_name = _merchant_name(merchant)
    if kind in {"recall_due"}:
        return _template_payload("merchant_recall_reminder_v1", [customer_name, merchant_name, event, body])
    if kind in {"appointment_tomorrow", "appointment_reminder"}:
        return _template_payload("merchant_appointment_reminder_v1", [customer_name, merchant_name, event, body])
    if kind == "chronic_refill_due":
        return _template_payload("merchant_refill_reminder_v1", [customer_name, merchant_name, event, body])
    if kind in {"customer_lapsed_soft", "customer_lapsed_hard", "winback_eligible"}:
        return _template_payload("merchant_winback_v1", [customer_name, merchant_name, event, body])
    if kind in {"trial_followup", "wedding_package_followup", "unplanned_slot_open"}:
        return _template_payload("merchant_program_followup_v1", [customer_name, merchant_name, event, body])
    return _template_payload("merchant_customer_engagement_v1", [customer_name, merchant_name, event, body])


def reset_runtime_state() -> None:
    """Clear all process-local state. Used by tests and /v1/teardown."""

    store.clear()
    conversation.reset()
    _sent_suppressions.clear()
    _recent_sends.clear()


# ---------------------------------------------------------------------------
# API models
# ---------------------------------------------------------------------------
class ContextBody(BaseModel):
    scope: str
    context_id: str
    version: int
    payload: dict[str, Any]
    delivered_at: Optional[str] = None


class TickBody(BaseModel):
    now: str
    available_triggers: list[str] = Field(default_factory=list)


class ReplyBody(BaseModel):
    conversation_id: str
    merchant_id: Optional[str] = None
    customer_id: Optional[str] = None
    from_role: str = "merchant"
    message: str
    received_at: Optional[str] = None
    turn_number: int = 1


@app.exception_handler(RequestValidationError)
async def _validation_handler(request: Request, exc: RequestValidationError):
    return JSONResponse(
        status_code=400,
        content={
            "accepted": False,
            "reason": "malformed_request",
            "details": str(exc.errors())[:500],
        },
    )


@app.get("/v1/healthz")
async def healthz():
    return {
        "status": "ok",
        "uptime_seconds": int(time.time() - APP_START),
        "contexts_loaded": store.counts(),
    }


@app.get("/v1/metadata")
async def metadata():
    members = [m.strip() for m in os.getenv("TEAM_MEMBERS", "Vansh Singh").split(",") if m.strip()]
    return {
        "team_name": os.getenv("TEAM_NAME", "Vansh Singh"),
        "team_members": members or ["Vansh Singh"],
        "model": "Deterministic composer" + (
            f" + Groq {os.getenv('GROQ_MODEL', 'openai/gpt-oss-20b')} for replies" if llm_composer.enabled() else ""
        ),
        "approach": os.getenv(
            "VERA_APPROACH",
            "Four-context deterministic composer with trigger-specific rules; shared by /v1/tick and submission.jsonl",
        ),
        "contact_email": os.getenv("CONTACT_EMAIL", "your-team@example.com"),
        "version": os.getenv("VERA_VERSION", "2.0.0"),
        "submitted_at": os.getenv("SUBMITTED_AT", "2026-12-23T00:00:00Z"),
    }


@app.post("/v1/context")
async def push_context(body: ContextBody):
    if body.scope not in VALID_SCOPES:
        return JSONResponse(
            status_code=400,
            content={
                "accepted": False,
                "reason": "invalid_scope",
                "details": f"scope must be one of {list(VALID_SCOPES)}",
            },
        )
    if not _norm(body.context_id):
        return JSONResponse(
            status_code=400,
            content={"accepted": False, "reason": "malformed_request", "details": "context_id is required"},
        )
    try:
        accepted, current_version = store.push(
            body.scope,
            body.context_id,
            body.version,
            body.payload,
            body.delivered_at,
        )
    except InvalidContext as exc:
        return JSONResponse(
            status_code=400,
            content={"accepted": False, "reason": "malformed_request", "details": str(exc)},
        )

    if not accepted:
        return JSONResponse(
            status_code=409,
            content={
                "accepted": False,
                "reason": "stale_version",
                "current_version": current_version,
            },
        )

    now = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return {
        "accepted": True,
        "ack_id": f"ack_{body.context_id}_v{body.version}",
        "stored_at": now,
    }


def _priority(trigger: dict, now: datetime, requested_id: str) -> tuple:
    """Lower sort keys win. Prefer urgent, actionable, time-sensitive requests."""
    raw = trigger.get("urgency")
    urgency = int(raw) if str(raw) in {"1", "2", "3", "4", "5"} else 1
    kind = trigger.get("kind")
    direct = kind == "active_planning_intent"
    expires = _parse_dt(trigger.get("expires_at"))
    remaining = (expires - now).total_seconds() if expires else float("inf")
    return (-urgency, not direct, remaining, requested_id)


def _ranked_events(ids, now):
    events = []
    for key in dict.fromkeys(ids):
        trigger = store.find_trigger(key)
        if not trigger or _is_expired(trigger, now):
            continue
        events.append((_priority(trigger, now, key), key, trigger))
    for _, key, trigger in sorted(events):
        yield key, trigger


@app.post("/v1/tick")
async def tick(body: TickBody):
    now = _parse_dt(body.now)
    if now is None:
        return JSONResponse(
            status_code=400,
            content={"accepted": False, "reason": "malformed_request", "details": "now must be ISO-8601"},
        )
    if not isinstance(body.available_triggers, list):
        return JSONResponse(
            status_code=400,
            content={"accepted": False, "reason": "malformed_request", "details": "available_triggers must be a list"},
        )

    actions: list[dict[str, Any]] = []
    delivered = set()
    for requested_id, trigger in _ranked_events(body.available_triggers, now):
        if len(actions) >= 20:
            break
        try:
            payload = trigger.get("payload") or {}
            if payload.get("placeholder") is True:
                continue
            kind = _norm(trigger.get("kind"))
            if kind not in SUPPORTED_KINDS and not _payload_meaningful(payload):
                continue
            if kind in SUPPORTED_KINDS and not _payload_meaningful(payload) and kind not in {
                "curious_ask_due",
                "scheduled_recurring",
                "dormant_with_vera",
            }:
                # A known kind with an empty payload is not enough to make a
                # useful message. Restraint is safer than filler.
                continue

            merchant_id = _norm(trigger.get("merchant_id"))
            merchant = store.find_merchant(merchant_id)
            if not merchant:
                continue
            category = store.find_category(_norm(merchant.get("category_slug")))
            if not category:
                continue

            customer = None
            customer_id = _norm(trigger.get("customer_id"))
            recipient = (merchant_id, customer_id)
            history = _recent_sends.get(recipient, [])
            if recipient in delivered or (history and history[-1][0] >= now):
                continue
            if _norm(trigger.get("scope")) == "customer" or customer_id:
                customer = store.find_customer(customer_id)
                if not customer:
                    continue
                if not customer_consent_ok(trigger, merchant, customer):
                    continue

            if conversation.is_opted_out(merchant_id, customer_id or None):
                continue

            suppression_key = _norm(trigger.get("suppression_key")) or (
                f"{kind}:{merchant_id}:{_norm(trigger.get('id')) or requested_id}"
            )
            recipient_key = (merchant_id, customer_id, suppression_key)
            if recipient_key in _sent_suppressions:
                continue

            conversation_id = _conversation_id(merchant_id, trigger)
            if conversation.conversation_exists(conversation_id):
                # Never reuse a conversation ID to start a second conversation.
                continue

            # Only actual deliveries count. An ineligible higher-priority event
            # must leave the recipient available to the next candidate.
            prior = [{"from": "vera", "body": text} for _, text in history]
            if prior:
                target = customer or merchant
                updated = dict(target, conversation_history=(target.get("conversation_history") or []) + prior)
                if customer:
                    customer = updated
                else:
                    merchant = updated
            result = compose(category, merchant, trigger, customer)
            if not result.get("body") or not _message_is_safe(result["body"]):
                continue

            template_name, template_params = _template_metadata(result, category, merchant, trigger, customer)
            action = {
                "conversation_id": conversation_id,
                "merchant_id": merchant_id,
                "customer_id": _norm(customer.get("customer_id")) if customer else None,
                "send_as": result["send_as"],
                "trigger_id": _norm(trigger.get("id")) or requested_id,
                "template_name": template_name,
                "template_params": [str(p) for p in template_params],
                "body": result["body"],
                "cta": result["cta"],
                "suppression_key": result["suppression_key"],
                "rationale": result["rationale"],
            }
            conversation.start_conversation(
                conversation_id,
                merchant_id=merchant_id,
                customer_id=action["customer_id"],
                trigger=trigger,
                merchant=merchant,
                customer=customer,
                category=category,
                first_body=result["body"],
            )
            _sent_suppressions.add(recipient_key)
            delivered.add(recipient)
            _recent_sends[recipient] = (history + [(now, result["body"])])[-5:]
            actions.append(action)
        except Exception:
            # Never let one malformed trigger take down the whole tick.
            continue

    return {"actions": actions[:20]}


@app.post("/v1/reply")
async def reply(body: ReplyBody):
    return conversation.handle_reply(
        {
            "conversation_id": body.conversation_id,
            "merchant_id": body.merchant_id,
            "customer_id": body.customer_id,
            "from_role": body.from_role,
            "message": body.message,
            "received_at": body.received_at,
            "turn_number": body.turn_number,
        }
    )


@app.post("/v1/teardown")
async def teardown():
    reset_runtime_state()
    return {"status": "ok", "cleared": True}

@app.get("/")
async def root():
    return RedirectResponse(url="/chat")


@app.get("/status", response_class=HTMLResponse)
async def status():
    counts = store.counts()
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Vera is running</title>
  <style>
    body {{ font-family: system-ui, -apple-system, Segoe UI, sans-serif; margin: 3rem auto; max-width: 760px; padding: 0 1.25rem; line-height: 1.55; }}
    code, a {{ color: #0b5cad; }}
    .card {{ border: 1px solid #d0d7de; border-radius: 12px; padding: 1.25rem 1.5rem; }}
    ul {{ padding-left: 1.25rem; }}
  </style>
</head>
<body>
  <div class="card">
    <h1>Vera is running</h1>
    <p>The magicpin AI Challenge service is live on port 8080.</p>
    <p><strong>Contexts loaded:</strong> category {counts['category']}, merchant {counts['merchant']}, customer {counts['customer']}, trigger {counts['trigger']}</p>
    <ul>
      <li><a href="/v1/healthz">/v1/healthz</a> - liveness and context counts</li>
      <li><a href="/v1/metadata">/v1/metadata</a> - bot identity</li>
      <li><a href="/docs">/docs</a> - interactive API docs</li>
      <li><a href="/openapi.json">/openapi.json</a> - OpenAPI schema</li>
    </ul>
    <p>Use <code>http://localhost:8080</code>, not <code>0.0.0.0:8080</code>, in a browser.</p>
  </div>
</body>
</html>"""


from demo_ui import build_router as _build_demo_router

app.include_router(_build_demo_router(compose))
