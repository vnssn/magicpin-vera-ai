import pytest

import conversation


@pytest.fixture(autouse=True)
def clean_state():
    conversation.reset()
    yield
    conversation.reset()


def reply(message: str, conv: str = "conv_test", turn: int = 2):
    return conversation.handle_reply(
        {
            "conversation_id": conv,
            "merchant_id": "m_001",
            "customer_id": None,
            "from_role": "merchant",
            "message": message,
            "received_at": "2026-04-26T10:42:00Z",
            "turn_number": turn,
        }
    )


def test_explicit_opt_out_ends():
    result = reply("Not interested. Stop messaging me.")
    assert result["action"] == "end"
    assert conversation.is_opted_out("m_001")


def test_auto_reply_backs_off_then_ends():
    canned = "Thank you for contacting us! Our team will respond shortly."
    first = reply(canned, "conv_auto_1", 2)
    second = reply(canned, "conv_auto_2", 3)
    third = reply(canned, "conv_auto_3", 4)
    assert first["action"] == "send"
    assert second["action"] == "wait"
    assert third["action"] == "end"


def test_positive_intent_switches_to_action_mode():
    conversation.start_conversation(
        "conv_intent",
        merchant_id="m_001",
        customer_id=None,
        trigger={"kind": "research_digest", "merchant_id": "m_001"},
        merchant={"identity": {"name": "Dr. Meera's Dental Clinic"}},
    )
    result = conversation.handle_reply(
        {
            "conversation_id": "conv_intent",
            "merchant_id": "m_001",
            "customer_id": None,
            "from_role": "merchant",
            "message": "Ok lets do it. Whats next?",
            "turn_number": 3,
        }
    )
    assert result["action"] == "send"
    body = result["body"].lower()
    assert "draft" in body or "sending" in body
    for qualifying in ("would you", "do you", "can you tell", "what if", "how about"):
        assert qualifying not in body


def test_merchant_asks_for_time_waits():
    result = reply("Later please, busy right now.")
    assert result["action"] == "wait"
    assert result["wait_seconds"] >= 1800


def test_off_topic_is_declined_and_redirected():
    result = reply("Btw can you also help me with my GST filing this month?")
    assert result["action"] == "send"
    assert "GST" in result["body"]
    assert "outside" in result["body"].lower()


def test_ambiguous_reply_is_not_repeated_verbatim():
    first = reply("Hmm okay", "conv_amb", 2)
    second = reply("Hmm okay", "conv_amb", 3)
    assert first["action"] == "send"
    assert second["action"] == "send"
    assert first["body"] != second["body"]


def test_customer_confirmation_never_claims_a_booking():
    result = conversation.handle_reply(
        {
            "conversation_id": "conv_customer",
            "merchant_id": "m_001",
            "customer_id": "c_001",
            "from_role": "customer",
            "message": "Yes, that slot works",
            "turn_number": 2,
        }
    )
    assert result["action"] == "send"
    assert "nothing is booked" in result["body"]


def test_second_merchant_confirmation_ends_without_repeating():
    conversation.start_conversation(
        "conv_confirm_twice",
        merchant_id="m_001",
        customer_id=None,
        trigger={"kind": "research_digest", "merchant_id": "m_001"},
        merchant={"identity": {"name": "Dr. Meera's Dental Clinic"}},
    )
    first = reply("Yes, go ahead", "conv_confirm_twice", 2)
    second = reply("CONFIRM", "conv_confirm_twice", 3)
    assert first["action"] == "send"
    assert second["action"] == "end"
    assert "closing" in second["rationale"].lower()

def test_customer_stop_is_local_and_terminal():
    event = dict(conversation_id="private", merchant_id="merchant", customer_id="one", from_role="customer")
    assert conversation.handle_reply(dict(event, message="STOP"))["action"] == "end"
    assert conversation.is_opted_out("merchant", "one")
    assert not conversation.is_opted_out("merchant", "two")
    assert not conversation.is_opted_out("merchant")
    assert conversation.handle_reply(dict(event, message="yes"))["action"] == "end"


def test_defer_before_positive():
    assert reply("Yes, later please")["action"] == "wait"


def test_reject_proposal_without_permanent_opt_out():
    assert reply("No thanks")["action"] == "end"
    assert not conversation.is_opted_out("m_001")


@pytest.mark.parametrize("kind, choice, expected", [
    ("recall_due", "2", "Friday 5pm"),
    ("appointment_tomorrow", "2", "Which day"),
    ("appointment_tomorrow", "1", "nothing is booked"),
])
def test_numbered_replies(kind, choice, expected):
    conversation.start_conversation("number", merchant_id="m", customer_id="c",
        trigger={"kind": kind, "payload": {"available_slots": [{"label":"Mon"}, {"label":"Friday 5pm"}]}})
    result = conversation.handle_reply(dict(conversation_id="number", merchant_id="m",
                                           customer_id="c", from_role="customer", message=choice))
    assert expected in result["body"]
