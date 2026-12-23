import json
import re
from pathlib import Path

import pytest

from bot import compose, customer_consent_ok

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / ".generated" / "expanded"
REQUIRED = {"body", "cta", "send_as", "suppression_key", "rationale"}
VALID_CTA = {"none", "open_ended", "binary_yes_no", "binary_confirm_cancel", "multi_choice_slot"}


def load_json(path: Path):
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


@pytest.fixture(scope="module")
def pairs():
    return load_json(DATA / "test_pairs.json")["pairs"]


def contexts_for(pair):
    trigger = load_json(DATA / "triggers" / f"{pair['trigger_id']}.json")
    merchant = load_json(DATA / "merchants" / f"{pair['merchant_id']}.json")
    category = load_json(DATA / "categories" / f"{merchant['category_slug']}.json")
    customer = None
    if pair.get("customer_id"):
        customer = load_json(DATA / "customers" / f"{pair['customer_id']}.json")
    return category, merchant, trigger, customer


def test_all_canonical_pairs_compose(pairs):
    assert len(pairs) == 30
    for pair in pairs:
        category, merchant, trigger, customer = contexts_for(pair)
        result = compose(category, merchant, trigger, customer)
        assert set(result) == REQUIRED, pair["test_id"]
        assert result["body"].strip(), pair["test_id"]
        assert result["cta"] in VALID_CTA, pair["test_id"]
        assert result["suppression_key"], pair["test_id"]
        assert result["rationale"], pair["test_id"]
        expected_send_as = "merchant_on_behalf" if trigger.get("scope") == "customer" else "vera"
        assert result["send_as"] == expected_send_as, pair["test_id"]


def test_bodies_pass_hard_failure_checks(pairs):
    for pair in pairs:
        category, merchant, trigger, customer = contexts_for(pair)
        body = compose(category, merchant, trigger, customer)["body"]
        assert not re.search(r"https?://|www\.", body, re.IGNORECASE), pair["test_id"]
        assert not re.search(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b", body), pair["test_id"]
        assert not re.search(r"(?<!\d)(?:\+91[\s-]?)?[6-9]\d{9}(?!\d)", body), pair["test_id"]
        assert not re.search(r"\b(?:m|c|trg)_[A-Za-z0-9_-]+\b", body), pair["test_id"]
        assert body.count("?") <= 1, pair["test_id"]


def test_composer_is_deterministic(pairs):
    for pair in pairs:
        category, merchant, trigger, customer = contexts_for(pair)
        assert compose(category, merchant, trigger, customer) == compose(category, merchant, trigger, customer)


def test_category_voice_and_language(pairs):
    by_id = {pair["test_id"]: pair for pair in pairs}
    # Hindi customer gets a Hindi/Hinglish greeting.
    category, merchant, trigger, customer = contexts_for(by_id["T04"])
    body = compose(category, merchant, trigger, customer)["body"]
    assert "Namaste" in body and "Kal" in body
    # English customer stays English.
    category, merchant, trigger, customer = contexts_for(by_id["T03"])
    body = compose(category, merchant, trigger, customer)["body"]
    assert body.startswith("Hi ")
    assert "Namaste" not in body


def test_planning_intent_uses_prior_conversation_facts(pairs):
    by_id = {pair["test_id"]: pair for pair in pairs}
    category, merchant, trigger, customer = contexts_for(by_id["T01"])
    body = compose(category, merchant, trigger, customer)["body"]
    assert "₹149" in body and "₹1,490" in body and "18 orders/day" in body
    assert "corporate thali draft" in body.lower()


def test_expired_offers_are_not_used(pairs):
    by_id = {pair["test_id"]: pair for pair in pairs}
    category, merchant, trigger, customer = contexts_for(by_id["T09"])
    merchant = dict(merchant)
    merchant["offers"] = [
        {"id": "old", "title": "Deep Cleaning @ ₹499", "status": "expired"},
        {"id": "new", "title": "Dental Cleaning @ ₹299", "status": "active"},
    ]
    body = compose(category, merchant, trigger, customer)["body"]
    assert "Deep Cleaning" not in body
    assert "Dental Cleaning @ ₹299" in body


def test_missing_customer_context_is_not_composed(pairs):
    by_id = {pair["test_id"]: pair for pair in pairs}
    category, merchant, trigger, _ = contexts_for(by_id["T28"])
    result = compose(category, merchant, trigger, None)
    assert result["body"] == ""
    assert result["send_as"] == "merchant_on_behalf"


def test_consent_gate(pairs):
    by_id = {pair["test_id"]: pair for pair in pairs}

    # Priya explicitly consented to recall reminders.
    _, merchant, trigger, customer = contexts_for(by_id["T28"])
    assert customer_consent_ok(trigger, merchant, customer) is True

    # Generated appointment pair only has promotional consent; a reminder is
    # therefore blocked by the API even though compose() can still render it.
    _, merchant, trigger, customer = contexts_for(by_id["T03"])
    assert customer_consent_ok(trigger, merchant, customer) is False

    # Empty consent is never permission.
    _, merchant, trigger, customer = contexts_for(by_id["T28"])
    customer = dict(customer)
    customer["consent"] = {"scope": []}
    assert customer_consent_ok(trigger, merchant, customer) is False

    # Explicit reminder opt-out blocks reminders.
    customer = dict(customer)
    customer["consent"] = {"scope": ["recall_reminders"]}
    customer["preferences"] = {"reminder_opt_in": False}
    assert customer_consent_ok(trigger, merchant, customer) is False


def test_reminders_do_not_add_unrelated_offers(pairs):
    for pair in pairs:
        cat, merchant, trigger, customer = contexts_for(pair)
        if trigger["kind"] in {"recall_due", "chronic_refill_due", "appointment_tomorrow"}:
            body = compose(cat, merchant, trigger, customer)["body"]
            assert "₹" not in body and "metformin" not in body and "OFF" not in body


def test_mismatched_customer_is_never_used(pairs):
    cat, merchant, trigger, customer = contexts_for(pairs[27])
    wrong = dict(customer, customer_id="different")
    assert not customer_consent_ok(trigger, merchant, wrong)
    assert not compose(cat, merchant, trigger, wrong)["body"]
    assert not customer_consent_ok(dict(trigger, kind="new_purpose"), merchant, customer)


def test_performance_injection_changes_draft(pairs):
    cat, merchant, trigger, _ = contexts_for(pairs[26])
    merchant["performance"]["delta_7d"] = {"calls_pct":.37}
    assert "37%" in compose(cat, merchant, trigger)["body"]
    merchant["performance"]["delta_7d"]["calls_pct"] = -.12
    assert not compose(cat, merchant, trigger)["body"]


def test_match_dates_do_not_assume_weekday_or_attendance(pairs):
    cat, merchant, trigger, _ = contexts_for(pairs[20])
    text = compose(cat, merchant, trigger)["body"]
    assert "26 Apr" in text and "Saturday" not in text and "12%" not in text


def test_recent_send_uses_alternative_without_repeating(pairs):
    category, merchant, trigger, _ = contexts_for(pairs[4])
    first = compose(category, merchant, trigger)
    merchant["conversation_history"] = [{"from":"vera","body":first["body"]}]
    second = compose(category, merchant, trigger)
    assert second["body"] and first["body"] != second["body"]
    assert second["send_as"] == first["send_as"]


def test_strongest_rising_demand_uses_updated_context(pairs):
    category, merchant, trigger, _ = contexts_for(pairs[4])
    trigger["payload"]["trends"] = ["sunscreen_demand_+18", "ORS_demand_+55"]
    text = compose(category, merchant, trigger)["body"]
    assert "ORS" in text and "55%" in text and "18%" not in text
