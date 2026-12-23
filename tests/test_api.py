import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import bot

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / ".generated" / "expanded"


def load_json(path: Path):
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


@pytest.fixture(autouse=True)
def clean_state():
    bot.reset_runtime_state()
    yield
    bot.reset_runtime_state()


@pytest.fixture()
def client():
    return TestClient(bot.app)


def push(client, scope, context_id, version, payload):
    return client.post(
        "/v1/context",
        json={
            "scope": scope,
            "context_id": context_id,
            "version": version,
            "payload": payload,
            "delivered_at": "2026-04-26T09:45:00Z",
        },
    )


def seed_research(client):
    category = load_json(DATA / "categories" / "dentists.json")
    merchant = load_json(DATA / "merchants" / "m_001_drmeera_dentist_delhi.json")
    trigger = load_json(DATA / "triggers" / "trg_001_research_digest_dentists.json")
    # Transport IDs intentionally differ from payload IDs.
    push(client, "category", "cat-key-dentists", 1, category)
    push(client, "merchant", "merchant-key-meera", 1, merchant)
    push(client, "trigger", "trigger-key-research", 1, trigger)
    return merchant, trigger


def seed_recall(client, consent_scope=None):
    category = load_json(DATA / "categories" / "dentists.json")
    merchant = load_json(DATA / "merchants" / "m_001_drmeera_dentist_delhi.json")
    customer = load_json(DATA / "customers" / "c_001_priya_for_m001.json")
    trigger = load_json(DATA / "triggers" / "trg_003_recall_due_priya.json")
    if consent_scope is not None:
        customer = dict(customer)
        customer["consent"] = {"opted_in_at": "2025-11-04", "scope": consent_scope}
    push(client, "category", "cat-dentists", 1, category)
    push(client, "merchant", "merchant-meera", 1, merchant)
    push(client, "customer", "customer-priya", 1, customer)
    push(client, "trigger", "trigger-recall", 1, trigger)
    return merchant, trigger


def test_healthz_and_metadata_contract(client):
    health = client.get("/v1/healthz")
    assert health.status_code == 200
    data = health.json()
    assert data["status"] == "ok"
    assert isinstance(data["uptime_seconds"], int)
    assert data["contexts_loaded"] == {"category": 0, "merchant": 0, "customer": 0, "trigger": 0}

    meta = client.get("/v1/metadata")
    assert meta.status_code == 200
    for key in (
        "team_name",
        "team_members",
        "model",
        "approach",
        "contact_email",
        "version",
        "submitted_at",
    ):
        assert key in meta.json()


def test_context_versions_and_counts(client):
    payload = {"slug": "dentists", "voice": {"tone": "peer_clinical"}}
    first = push(client, "category", "dentists", 1, payload)
    assert first.status_code == 200
    assert first.json()["accepted"] is True

    same = push(client, "category", "dentists", 1, payload)
    assert same.status_code == 409
    body = same.json()
    assert body["accepted"] is False
    assert body["reason"] == "stale_version"
    assert body["current_version"] == 1

    updated = {"slug": "dentists", "voice": {"tone": "updated"}}
    higher = push(client, "category", "dentists", 2, updated)
    assert higher.status_code == 200

    lower = push(client, "category", "dentists", 1, payload)
    assert lower.status_code == 409
    assert lower.json()["current_version"] == 2

    health = client.get("/v1/healthz").json()
    assert health["contexts_loaded"]["category"] == 1


def test_invalid_context_requests(client):
    bad_scope = push(client, "business", "x", 1, {})
    assert bad_scope.status_code == 400
    assert bad_scope.json()["reason"] == "invalid_scope"

    malformed = client.post("/v1/context", json={"scope": "category"})
    assert malformed.status_code == 400
    assert malformed.json()["accepted"] is False


def test_tick_returns_contract_and_uses_transport_id_lookup(client):
    seed_research(client)
    response = client.post(
        "/v1/tick",
        json={"now": "2026-04-26T10:35:00Z", "available_triggers": ["trigger-key-research"]},
    )
    assert response.status_code == 200
    actions = response.json()["actions"]
    assert len(actions) == 1
    action = actions[0]
    for key in (
        "conversation_id",
        "merchant_id",
        "customer_id",
        "send_as",
        "trigger_id",
        "template_name",
        "template_params",
        "body",
        "cta",
        "suppression_key",
        "rationale",
    ):
        assert key in action
    assert action["send_as"] == "vera"
    assert action["customer_id"] is None
    assert action["trigger_id"] == "trg_001_research_digest_dentists"
    assert action["template_name"]
    assert action["template_params"]
    assert len(action["template_params"]) == len(bot.TEMPLATES[action["template_name"]])
    assert "JIDA" in action["body"] or "fluoride" in action["body"].lower()
    assert action["conversation_id"].startswith("conv_")

    # Duplicate trigger in a later tick is suppressed.
    again = client.post(
        "/v1/tick",
        json={"now": "2026-04-26T10:40:00Z", "available_triggers": ["trigger-key-research"]},
    )
    assert again.json() == {"actions": []}


def test_tick_customer_recall_with_consent(client):
    seed_recall(client, consent_scope=["recall_reminders", "appointment_reminders"])
    response = client.post(
        "/v1/tick",
        json={"now": "2026-11-01T10:00:00Z", "available_triggers": ["trigger-recall"]},
    )
    actions = response.json()["actions"]
    assert len(actions) == 1
    action = actions[0]
    assert action["send_as"] == "merchant_on_behalf"
    assert action["customer_id"] == "c_001_priya_for_m001"
    assert action["cta"] == "multi_choice_slot"
    assert "Wed 5 Nov" in action["body"]


def test_tick_skips_customer_without_matching_consent(client):
    seed_recall(client, consent_scope=[])
    response = client.post(
        "/v1/tick",
        json={"now": "2026-11-01T10:00:00Z", "available_triggers": ["trigger-recall"]},
    )
    assert response.json() == {"actions": []}


def test_tick_skips_expired_trigger(client):
    seed_research(client)
    response = client.post(
        "/v1/tick",
        json={"now": "2026-05-10T10:00:00Z", "available_triggers": ["trigger-key-research"]},
    )
    assert response.json() == {"actions": []}


def test_tick_skips_placeholder_trigger(client):
    category = load_json(DATA / "categories" / "salons.json")
    merchant = load_json(DATA / "merchants" / "m_019_karim_salon_lucknow.json")
    customer = load_json(DATA / "customers" / "c_075_aditya_for_m_019_karim_salon_lucknow.json")
    trigger = load_json(DATA / "triggers" / "trg_076_appointment_tomorrow_m_019_karim_salon_lu.json")
    push(client, "category", "salons", 1, category)
    push(client, "merchant", merchant["merchant_id"], 1, merchant)
    push(client, "customer", customer["customer_id"], 1, customer)
    push(client, "trigger", trigger["id"], 1, trigger)
    response = client.post(
        "/v1/tick",
        json={"now": "2026-11-01T10:00:00Z", "available_triggers": [trigger["id"]]},
    )
    assert response.json() == {"actions": []}


def test_reply_shapes(client):
    intent = client.post(
        "/v1/reply",
        json={
            "conversation_id": "conv_intent_api",
            "merchant_id": "m_001",
            "from_role": "merchant",
            "message": "Ok lets do it. Whats next?",
            "received_at": "2026-04-26T10:45:00Z",
            "turn_number": 2,
        },
    )
    assert intent.status_code == 200
    assert intent.json()["action"] == "send"
    assert intent.json()["body"]

    opt_out = client.post(
        "/v1/reply",
        json={
            "conversation_id": "conv_optout_api",
            "merchant_id": "m_002",
            "from_role": "merchant",
            "message": "Stop messaging me.",
            "received_at": "2026-04-26T10:45:00Z",
            "turn_number": 2,
        },
    )
    assert opt_out.json()["action"] == "end"

    canned = "Thank you for contacting us! Our team will respond shortly."
    actions = []
    for index in range(3):
        response = client.post(
            "/v1/reply",
            json={
                "conversation_id": f"conv_auto_api_{index}",
                "merchant_id": "m_003",
                "from_role": "merchant",
                "message": canned,
                "received_at": "2026-04-26T10:45:00Z",
                "turn_number": index + 2,
            },
        )
        actions.append(response.json()["action"])
    assert actions == ["send", "wait", "end"]


def test_teardown_clears_state(client):
    seed_research(client)
    assert client.get("/v1/healthz").json()["contexts_loaded"]["merchant"] == 1
    response = client.post("/v1/teardown")
    assert response.status_code == 200
    counts = client.get("/v1/healthz").json()["contexts_loaded"]
    assert counts == {"category": 0, "merchant": 0, "customer": 0, "trigger": 0}

def test_new_context_version_is_used_in_later_tick(client):
    category_v1 = {
        "slug": "dentists",
        "voice": {"tone": "peer_clinical"},
        "digest": [
            {"id": "item-a", "kind": "research", "title": "Old item A", "source": "Journal A"}
        ],
    }
    category_v2 = {
        "slug": "dentists",
        "voice": {"tone": "peer_clinical"},
        "digest": [
            {"id": "item-b", "kind": "research", "title": "New item B", "source": "Journal B", "trial_n": 500}
        ],
    }
    merchant = load_json(DATA / "merchants" / "m_001_drmeera_dentist_delhi.json")
    trigger = {
        "id": "trg_adaptive_research",
        "scope": "merchant",
        "kind": "research_digest",
        "source": "external",
        "merchant_id": "m_001_drmeera_dentist_delhi",
        "customer_id": None,
        "payload": {"category": "dentists", "top_item_id": "item-b"},
        "urgency": 2,
        "suppression_key": "research:dentists:adaptive-test",
        "expires_at": "2026-05-03T00:00:00Z",
    }
    push(client, "category", "dentists", 1, category_v1)
    push(client, "merchant", merchant["merchant_id"], 1, merchant)
    push(client, "trigger", trigger["id"], 1, trigger)

    before = client.post(
        "/v1/tick",
        json={"now": "2026-04-26T10:35:00Z", "available_triggers": [trigger["id"]]},
    )
    assert before.json() == {"actions": []}

    push(client, "category", "dentists", 2, category_v2)
    after = client.post(
        "/v1/tick",
        json={"now": "2026-04-26T10:40:00Z", "available_triggers": [trigger["id"]]},
    )
    actions = after.json()["actions"]
    assert len(actions) == 1
    assert "New item B" in actions[0]["body"]


def test_shared_suppression_key_and_digest_followup(client):
    merchant, trigger = seed_research(client)
    other = dict(merchant, merchant_id="second")
    other_trigger = dict(trigger, merchant_id="second", id="another")
    push(client, "merchant", "second", 1, other)
    push(client, "trigger", "another", 1, other_trigger)
    tick = {"now": "2026-04-26T10:35:00Z", "available_triggers": [trigger["id"], "another"]}
    actions = client.post("/v1/tick", json=tick).json()["actions"]
    assert len(actions) == 2
    assert client.post("/v1/tick", json=tick).json()["actions"] == []
    updated = load_json(DATA / "categories" / "dentists.json")
    item = next(d for d in updated["digest"] if d["id"] == trigger["payload"]["top_item_id"])
    item["summary"] = "Updated clinical summary."
    push(client, "category", "cat-key-dentists", 2, updated)
    action = next(a for a in actions if a["merchant_id"] == merchant["merchant_id"])
    answer = client.post("/v1/reply", json={"conversation_id": action["conversation_id"],
        "merchant_id":merchant["merchant_id"], "message":"Yes, send the abstract"}).json()
    assert item["summary"] in answer["body"]


def test_seed_replay_in_simulated_time(client):
    for scope, field in [("category","slug"), ("merchant","merchant_id"), ("customer","customer_id"), ("trigger","id")]:
        folder = DATA / ("categories" if scope == "category" else scope + "s")
        for path in folder.glob("*.json"):
            data = load_json(path)
            assert push(client, scope, data[field], 1, data).status_code == 200
    ids = [p.stem for p in sorted((DATA / "triggers").glob("*.json"))]
    tick = dict(now="2026-04-26T10:00:00Z", available_triggers=ids)
    actions = []
    for minute in range(0, 25, 5):
        tick["now"] = f"2026-04-26T10:{minute:02d}:00Z"
        batch = client.post("/v1/tick", json=tick).json()["actions"]
        assert len({(a["merchant_id"],a["customer_id"]) for a in batch}) == len(batch)
        if minute == 0:
            assert len(batch) == 15
            assert any(a["trigger_id"].startswith("trg_018_") for a in batch)
            assert not any(a["trigger_id"].startswith("trg_020_") for a in batch)
        assert len(batch) <= 20
        actions.extend(batch)
    assert not batch
    assert len(actions) == len(set(a["conversation_id"] for a in actions)) == 25
    assert all(bot._message_is_safe(a["body"]) for a in actions)


@pytest.mark.parametrize("reverse", [True, False])
def test_priority_eligibility_and_deferral(client, reverse):
    merchant, original = seed_research(client)
    urgent = dict(original, id="urgent", urgency=4, suppression_key="new",
                  kind="perf_dip", payload={"metric":"calls", "delta_pct":-0.42})
    expired = dict(urgent, id="expired", urgency=5, expires_at="2026-04-20T00:00:00Z")
    missing = dict(original, id="missing", urgency=5, payload={"top_item_id":"absent"})
    for event in [urgent, expired, missing]:
        push(client, "trigger", event["id"], 1, event)
    ids = [original["id"], "urgent", "missing", "expired"]
    tick = dict(now="2026-04-26T10:00:00Z", available_triggers=ids[::-1] if reverse else ids)
    first = client.post("/v1/tick",json=tick).json()["actions"]
    assert [a["trigger_id"] for a in first] == ["urgent"]
    assert "42%" in first[0]["body"]
    assert client.post("/v1/tick",json=tick).json()["actions"] == []
    tick["now"] = "2026-04-26T10:05:00Z"
    later = client.post("/v1/tick",json=tick).json()["actions"]
    assert [a["trigger_id"] for a in later] == [original["id"]]


def test_priority_before_twenty_action_cap(client):
    merchant, original = seed_research(client)
    ids = []
    for index in range(23):
        mid, tid = f"merchant{index}", f"trigger{index}"
        push(client, "merchant", mid, 1, dict(merchant,merchant_id=mid))
        push(client, "trigger", tid, 1, dict(original,id=tid,merchant_id=mid,urgency=5 if index==22 else 1))
        ids.append(tid)
    tick = dict(now="2026-04-26T10:00:00Z", available_triggers=ids)
    actions = client.post("/v1/tick",json=tick).json()["actions"]
    assert len(actions) == 20
    assert actions[0]["trigger_id"] == ids[-1]
