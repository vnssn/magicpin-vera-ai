import pytest
from fastapi.testclient import TestClient
import bot
import conversation
from demo_ui import SCENARIOS


@pytest.fixture
def client():
    bot.reset_runtime_state()
    with TestClient(bot.app) as c:
        yield c
    bot.reset_runtime_state()


def start(client, mode):
    return client.post("/demo/start", json={"scenario_id":mode}).json()


def reply(client, chat, message):
    data = {k:chat[k] for k in ("conversation_id", "merchant_id", "customer_id")}
    return client.post("/demo/reply", json=dict(data, message=message)).json()


@pytest.mark.parametrize("mode", [s["id"] for s in SCENARIOS])
def test_restart_and_greet(client, mode):
    first = start(client, mode)
    second = start(client, mode)
    assert first["conversation_id"] != second["conversation_id"]
    assert reply(client, first, "STOP")["action"] == "end"
    assert not conversation.is_opted_out(first["merchant_id"], first["customer_id"])
    for _ in range(2):
        result = reply(client, second, "hi")
        assert second["merchant_name"] in result["body"]
        assert "auto-reply" not in result["body"]


def test_switch_from_dentist_to_ipl(client):
    dentist = start(client, "research")
    match = start(client, "ipl")
    assert "JIDA" in reply(client, dentist, "YES")["body"]
    answer = reply(client, match, "YES")["body"]
    assert "SK Pizza Junction" in answer and "DC vs MI" in answer
    assert "JIDA" not in answer

@pytest.mark.parametrize("mode, message, expected", [
    ("planning", "25", "₹3,725"),
    ("festival", "Hair Spa", "Hair Spa @ ₹499"),
    ("competitor", "YES", "Dental Cleaning @ ₹299"),
    ("lapsed_gym", "YES", "Which evening"),
    ("supply", "YES", "AT2024-1108"),
    ("cde", "YES", "Primescan"),
    ("perf_dip", "YES", "Get verified"),
    ("recall", "2", "Thu 6 Nov"),
])
def test_concrete_followup(client, mode, message, expected):
    answer = reply(client, start(client, mode), message)
    assert expected in answer["body"]


def test_pickup_cutoff_updates_post(client):
    chat = start(client, "ipl")
    reply(client, chat, "yes")
    assert "6:15pm" in reply(client, chat, "6:15pm")["body"]


def test_festival_accept_does_not_choose_service(client):
    chat = start(client, "festival")
    assert "Reply 1" in reply(client, chat, "yes")["body"]
    answer = reply(client, chat, "2")["body"]
    assert "Hair Spa" in answer and "Haircut" not in answer
