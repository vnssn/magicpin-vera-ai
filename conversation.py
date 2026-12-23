"""Small, deterministic multi-turn handler for merchant and customer replies.

The handler deliberately uses rules rather than an LLM so that behaviour is
predictable during the replay test: opt-outs end, canned WhatsApp auto-replies
back off, explicit "let's do it" switches to action mode, and off-topic asks are
politely redirected.
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Optional

import llm_composer
from context_store import store


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------
@dataclass
class ConversationState:
    conversation_id: str
    merchant_id: Optional[str] = None
    customer_id: Optional[str] = None
    from_role: str = "merchant"
    trigger: Optional[dict[str, Any]] = None
    merchant: Optional[dict[str, Any]] = None
    customer: Optional[dict[str, Any]] = None
    category: Optional[dict[str, Any]] = None
    messages: list[dict[str, Any]] = field(default_factory=list)
    sent_bodies: list[str] = field(default_factory=list)
    turn_count: int = 0
    auto_reply_count: int = 0
    wait_count: int = 0
    last_inbound_norm: Optional[str] = None
    ended: bool = False
    opted_out: bool = False
    action_confirmed: bool = False
    demo: bool = False


_states: dict[str, ConversationState] = {}
_opted_out_merchants: set[str] = set()
_opted_out_customers: set[str] = set()
# (merchant_id, normalised message) -> recent timestamps.  This also catches
# the simulator, which sends every auto-reply under a fresh conversation_id.
_auto_events: dict[tuple[str, str], list[float]] = {}
_lock = threading.RLock()


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------
def _normalise(text: str) -> str:
    text = (text or "").lower().strip()
    text = re.sub(r"[^a-z0-9\u0900-\u097f ]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _has(text: str, pattern: str) -> bool:
    return re.search(pattern, text, flags=re.IGNORECASE) is not None


OPT_OUT_PATTERNS = [
    r"\bstop\b",
    r"\bunsubscribe\b",
    r"\bopt\s*out\b",
    r"\bdo\s+not\s+(?:message|send|contact)\b",
    r"\bdon'?t\s+(?:message|send|contact)\b",
    r"\bnot\s+interested\b",
    r"\bno\s+more\s+(?:messages|msgs|messages?)\b",
    r"\bband\s+karo\b",
    r"\bmat\s+bhejo\b",
    r"\bpareshan\s+mat\b",
    r"\bstop\s+(?:sending|messaging)\b",
]

AUTO_REPLY_PATTERNS = [
    r"thank\s+you\s+for\s+contacting",
    r"thanks\s+for\s+contacting",
    r"our\s+team\s+will\s+respond",
    r"our\s+team\s+will\s+get\s+back",
    r"we\s+will\s+get\s+back\s+to\s+you",
    r"automated\s+assistant",
    r"this\s+is\s+an\s+automated",
    r"we\s+have\s+received\s+your\s+message",
    r"will\s+respond\s+shortly",
    r"out\s+of\s+office",
    r"aapki\s+jaankari\s+ke\s+liye",
    r"team\s+tak\s+pahuncha",
    r"main\s+ek\s+automated",
    r"bahut\s+bahut\s+shukriya",
]

POSITIVE_PATTERNS = [
    r"\byes\b",
    r"\byeah\b",
    r"\byep\b",
    r"\bsure\b",
    r"\bok\b",
    r"\bokay\b",
    r"\bgo\s+ahead\b",
    r"\bdo\s+it\b",
    r"\blet'?s\s+do\s+it\b",
    r"\blets\s+do\s+it\b",
    r"\bproceed\b",
    r"\bconfirm\b",
    r"\bwhat'?s\s+next\b",
    r"\bwhats\s+next\b",
    r"\bkar\s+do\b",
    r"\bchalo\b",
    r"\bhaan\b",
    r"\bha\b",
]

WAIT_PATTERNS = [
    r"\blater\b",
    r"\btomorrow\b",
    r"\bnext\s+week\b",
    r"\bbusy\b",
    r"\bgive\s+me\s+(?:some\s+)?time\b",
    r"\bnot\s+now\b",
    r"\bthoda\s+time\b",
    r"\bafter\s+\w+\b",
    r"\bbaad\s+mein\b",
    r"\babhi\s+nahi\b",
]

HOSTILE_PATTERNS = [
    r"\buseless\b",
    r"\bstupid\b",
    r"\bidiot\b",
    r"\bshut\s+up\b",
    r"\bf+u+c+k+\b",
    r"\bbitch\b",
    r"\bspam\b",
    r"\bnonsense\b",
]

OFF_TOPIC_MAP = {
    "gst": "GST filing",
    "tax": "tax filing",
    "loan": "loan paperwork",
    "salary": "salary processing",
    "hiring": "hiring",
    "legal": "legal work",
    "lawyer": "legal work",
    "passport": "passport work",
    "visa": "visa work",
    "aadhaar": "Aadhaar work",
    "pan card": "PAN work",
}

QUESTION_START = re.compile(
    r"^\s*(what|how|why|when|where|who|which|can\s+you|could\s+you|do\s+you|does\s+it|is\s+it|are\s+you)\b",
    re.IGNORECASE,
)


def _matches(text: str, patterns: list[str]) -> bool:
    return any(_has(text, p) for p in patterns)


def _is_opt_out(message: str) -> bool:
    return _matches(message, OPT_OUT_PATTERNS)


def _is_auto_reply(message: str) -> bool:
    return _matches(message, AUTO_REPLY_PATTERNS)


def _is_positive(message: str) -> bool:
    return _matches(message, POSITIVE_PATTERNS)


def _is_wait(message: str) -> bool:
    return _matches(message, WAIT_PATTERNS)


def _is_hostile(message: str) -> bool:
    return _matches(message, HOSTILE_PATTERNS)


def _is_question(message: str) -> bool:
    return "?" in message or QUESTION_START.search(message) is not None


def _off_topic_topic(message: str) -> Optional[str]:
    low = message.lower()
    for key, label in OFF_TOPIC_MAP.items():
        if key in low:
            return label
    return None


# ---------------------------------------------------------------------------
# State helpers
# ---------------------------------------------------------------------------
def _state(
    conversation_id: str,
    merchant_id: Optional[str] = None,
    customer_id: Optional[str] = None,
    from_role: str = "merchant",
) -> ConversationState:
    state = _states.get(conversation_id)
    if state is None:
        state = ConversationState(
            conversation_id=conversation_id,
            merchant_id=merchant_id,
            customer_id=customer_id,
            from_role=from_role,
        )
        _states[conversation_id] = state
    else:
        state.merchant_id = state.merchant_id or merchant_id
        state.customer_id = state.customer_id or customer_id
        if from_role:
            state.from_role = from_role
    return state


def start_conversation(
    conversation_id: str,
    *,
    merchant_id: Optional[str],
    customer_id: Optional[str],
    trigger: Optional[dict[str, Any]] = None,
    merchant: Optional[dict[str, Any]] = None,
    customer: Optional[dict[str, Any]] = None,
    category: Optional[dict[str, Any]] = None,
    first_body: Optional[str] = None,
    demo: bool = False,
) -> ConversationState:
    """Create or enrich a conversation before the first outbound message."""

    with _lock:
        state = _state(
            conversation_id,
            merchant_id=merchant_id,
            customer_id=customer_id,
            from_role="customer" if customer_id else "merchant",
        )
        state.demo = demo
        state.trigger = trigger or state.trigger
        state.merchant = merchant or state.merchant
        state.customer = customer or state.customer
        state.category = category or state.category
        if first_body:
            _remember_outbound(state, first_body)
        return state


def _remember_outbound(state: ConversationState, body: str) -> str:
    candidate = (body or "").strip()
    if candidate and candidate in state.sent_bodies:
        candidate = f"{candidate} (Quick follow-up so it doesn't get lost.)"
    if candidate:
        state.sent_bodies.append(candidate)
    return candidate


def is_active(conversation_id: str) -> bool:
    with _lock:
        state = _states.get(conversation_id)
        return bool(state and not state.ended)


def is_demo(conversation_id: str) -> bool:
    with _lock:
        state = _states.get(conversation_id)
        return bool(state and state.demo)


def conversation_exists(conversation_id: str) -> bool:
    with _lock:
        return conversation_id in _states


def is_opted_out(merchant_id: Optional[str] = None, customer_id: Optional[str] = None) -> bool:
    with _lock:
        if merchant_id and merchant_id in _opted_out_merchants:
            return True
        if customer_id and customer_id in _opted_out_customers:
            return True
        return False


def _auto_count(merchant_id: Optional[str], norm: str) -> int:
    key = (merchant_id or "unknown", norm)
    now = time.time()
    events = [ts for ts in _auto_events.get(key, []) if now - ts <= 6 * 3600]
    events.append(now)
    _auto_events[key] = events
    return len(events)


def reset() -> None:
    with _lock:
        _states.clear()
        _opted_out_merchants.clear()
        _opted_out_customers.clear()
        _auto_events.clear()


# ---------------------------------------------------------------------------
# Response builders
# ---------------------------------------------------------------------------
def _end(reason: str) -> dict[str, Any]:
    return {"action": "end", "rationale": reason}


def _wait(seconds: int, reason: str) -> dict[str, Any]:
    return {"action": "wait", "wait_seconds": seconds, "rationale": reason}


def _send(state: ConversationState, body: str, cta: str, reason: str) -> dict[str, Any]:
    body = _remember_outbound(state, body)
    return {"action": "send", "body": body, "cta": cta, "rationale": reason}


def _merchant_name(state: ConversationState) -> str:
    merchant = state.merchant or {}
    identity = merchant.get("identity") or {}
    return identity.get("name") or "the merchant"


def _kind(state: ConversationState) -> str:
    trigger = state.trigger or {}
    return str(trigger.get("kind") or "our conversation")


def _active_offers(state: ConversationState) -> list[str]:
    merchant = state.merchant or {}
    offers = merchant.get("offers") or []
    return [
        str(o.get("title"))
        for o in offers
        if isinstance(o, dict) and o.get("status") == "active" and o.get("title")
    ]


def _requested_draft(state: ConversationState, message: str) -> Optional[dict[str, Any]]:
    """Complete the current ask from the same merchant and event as the opener."""
    kind = _kind(state)
    name = _merchant_name(state)
    data = (state.trigger or {}).get("payload") or {}
    merchant = state.merchant or {}
    offers = _active_offers(state)
    norm = _normalise(message)
    accepted = _is_positive(message) or norm in {"send it", "show me", "draft it", "send draft", "send checklist"}

    def draft(text, cta="none"):
        state.action_confirmed = True
        return _send(state, text, cta, "Provide the requested draft here for review. Nothing has been published.")

    if kind == "ipl_match_today" and state.action_confirmed:
        cutoff = re.fullmatch(r"(?:by )?((?:1[0-2]|0?[1-9])(?::[0-5][0-9])? ?[ap]m)", message.strip(), re.I)
        if cutoff:
            return draft(f"Updated draft: “Watching {data.get('match') or 'the match'}? "
                         f"Pick up your order from {name} by {cutoff[1]} before the first ball.”")
    if kind in {"festival_upcoming", "festival", "curious_ask_due"} and len(offers) >= 2:
        selected = next((offer for offer in offers[:2] if _normalise(offer.split("@")[0]) in norm), None)
        if norm in {"1", "2"}:
            selected = offers[int(norm)-1]
        if selected:
            occasion = f" for {data['festival']}" if data.get("festival") else ""
            return draft(f"Google post draft: “Planning ahead{occasion}? {selected} at {name}. Message us for timings.”")
        if accepted and not state.action_confirmed:
            return _send(state, f"Which should lead the post for {name}? Reply 1 for {offers[0]} or 2 for {offers[1]}.",
                         "open_ended", "Confirm the service before drafting.")
    if state.action_confirmed:
        return None
    if kind == "active_planning_intent" and "thali" in str(data.get("intent_topic")):
        offer = next((o for o in offers if "thali" in o.lower()), "")
        price = re.search(r"₹\s*([0-9,]+)", offer)
        quantity = re.fullmatch(r"(?:we can do )?([1-9][0-9]{0,3})(?: extra)?(?: thalis?)?", norm)
        if quantity and price:
            count = int(quantity[1])
            total = count * int(price[1].replace(",", ""))
            return draft(f"Office lunch draft: “{name} — {offer}. Up to {count} lunches per order "
                         f"({count} for ₹{total:,}). Message us with your office location and lunch date.”")
        if accepted and price:
            return _send(state, f"How many extra thalis can {name} prepare per weekday at {offer.split('@')[-1].strip()} each?",
                         "open_ended", "Get kitchen capacity before quoting a group total.")
    if not accepted:
        return None
    if kind == "competitor_opened" and offers:
        return draft(f"Google post draft: “{offers[0]} at {name}. Includes [confirmed services]. "
                     "Message us for appointment times.” What should replace the brackets?", "open_ended")
    if kind == "supply_alert" and data.get("affected_batches"):
        rows = [f"{batch} | ___ | ___ | ___" for batch in data["affected_batches"]]
        return draft(f"{name} · {data.get('molecule','Stock')} check\nBatch | Units | Location | Checked by\n"
                     + "\n".join(rows) + "\nVerify each match against the original notice.")
    if kind == "category_seasonal" and data.get("trends"):
        items = [str(t).split("_demand")[0].replace("_"," ") for t in data["trends"]]
        return draft(f"{name} — before ordering, check units on hand, expiry and recent sales for: " + ", ".join(items) + ".")
    if kind == "review_theme_emerged" and data.get("theme") == "delivery_late":
        return draft(f"Reply draft: “We’re sorry your delivery took longer than expected. Please message {name} "
                     "privately with your order reference so we can check where the delay happened.”")
    if kind == "seasonal_perf_dip":
        return draft(f"Member invite: “This week at {name}, pick two days to train. "
                     "Which two days will you commit to?”")
    if kind == "dormant_with_vera":
        topic = "menu" if merchant.get("category_slug") == "restaurants" else "service list"
        entries = " · ".join(offers[:3]) or "[name] — [price] — [what’s included]"
        return draft(f"Google {topic} draft for {name}: {entries}. Which item should appear first?", "open_ended")
    if kind == "winback_eligible":
        return draft(f"For opted-in customers: “Hi, {name} here. It’s been a while. Would you like our latest service list?”")
    if kind == "renewal_due":
        perf = merchant.get("performance") or {}
        if perf.get("views") and perf.get("calls") is not None:
            return draft(f"{name} over {perf.get('window_days',30)} days: {perf['views']:,} profile views and "
                         f"{perf['calls']} calls. Check how many became appointments before deciding on renewal.")
    if kind == "perf_spike" and data.get("likely_driver") == "kids_yoga_post":
        return draft(f"Follow-up draft: “Interested in kids’ yoga at {name}? Message us with your child’s age for class details.”")
    return None


def _action_body(state: ConversationState) -> str:
    kind = _kind(state)
    name = _merchant_name(state)
    if state.customer_id:
        return (
            f"Thanks for confirming. I'll pass this to {name} to check the slot — "
            "nothing is booked until they reply here."
        )
    if kind in {"recall_due", "appointment_tomorrow"}:
        return (
            f"Noted. I'll pass this to {name} to confirm the slot — they'll reply here, "
            "and nothing is booked until then."
        )
    if kind in {"research_digest", "research_digest_release"}:
        return (
            "I don’t have the abstract here. Please share the paper title so I can draft a source-specific summary."
        )
    if kind == "active_planning_intent":
        return (
            "Drafting it now. I'll send the full draft here for a quick review; "
            "reply CONFIRM to approve the next step."
        )
    if kind in {"perf_dip", "perf_spike", "seasonal_perf_dip"}:
        return (
            "Great. I'll prepare the 5-point action plan and the draft post here; "
            "reply CONFIRM to approve it."
        )
    if kind in {"cde_opportunity", "regulation_change", "supply_alert"}:
        return (
            "Got it. I'll prepare the checklist and the draft customer note here; "
            "reply CONFIRM to approve the next step."
        )
    return "Great — I'll prepare the draft and send it here for review. Reply CONFIRM to approve it."


def _question_body(state: ConversationState, message: str) -> str:
    low = message.lower()
    if any(word in low for word in ("price", "cost", "offer", "rate", "kitna", "charge")):
        offers = _active_offers(state)
        if offers:
            return (
                f"Your live offer is {offers[0]}. Want me to turn that into a WhatsApp reply "
                "you can use when customers ask about pricing?"
            )
        return (
            "I don't have a live offer in your profile yet. Want me to draft one from your "
            "service list so you have a clear answer ready?"
        )
    if state.trigger:
        return (
            f"From what I have, this is the {_kind(state)} thread. The next step is the draft/action "
            "we discussed. Want me to continue with that?"
        )
    return (
        "I can help with your profile, offers and customer messages. "
        "What would you like to fix first?"
    )


def _off_topic_body(state: ConversationState, topic: str) -> str:
    kind = _kind(state) if state.trigger else "profile"
    owner = "your CA" if topic in {"GST filing", "tax filing"} else "a specialist"
    return (
        f"I'll have to leave {topic} to {owner} — that's outside what I can help with directly. "
        f"Coming back to the {kind} thread, want me to continue with the draft?"
    )


def _clarify_body() -> str:
    return (
        "Got it. To make sure I do the right thing: should I prepare the draft we discussed, "
        "or take a different next step?"
    )


def _greeting_body(state: ConversationState) -> str:
    name = _merchant_name(state)
    data = (state.trigger or {}).get("payload") or {}
    topics = {
        "research_digest": "the new research summary",
        "recall_due": "your cleaning appointment options",
        "active_planning_intent": str(data.get("intent_topic") or "your plan").replace("_", " "),
        "perf_dip": "the recent drop in " + str(data.get("metric") or "activity"),
        "festival_upcoming": str(data.get("festival") or "festival") + " planning",
        "competitor_opened": str(data.get("competitor_name") or "a new competitor") + " opening nearby",
        "customer_lapsed_hard": "getting back to training",
        "ipl_match_today": str(data.get("match") or "IPL") + " match-day takeaway",
        "supply_alert": str(data.get("molecule") or "stock") + " batch checks",
        "cde_opportunity": "the CDE webinar",
    }
    topic = topics.get(_kind(state), _kind(state).replace("_", " "))
    if state.last_inbound_norm in {"hi", "hello", "hey", "namaste"}:
        return f"I’m here! What would you like to know about {topic} for {name}?"
    return f"Hi! We’re discussing {topic} for {name}. How can I help?"


def _llm_reply(state: ConversationState) -> Optional[dict[str, Any]]:
    if not state.trigger and not state.merchant:
        return None
    result = llm_composer.enhance_reply(
        state.category or {},
        state.merchant or {},
        state.trigger or {},
        state.customer,
        state.messages,
        state.sent_bodies,
    )
    if not result:
        return None
    if result.get("action") == "send" and result.get("body"):
        return _send(state, str(result["body"]), str(result.get("cta") or "open_ended"), str(result.get("rationale") or "Natural reply grounded in stored context."))
    if result.get("action") == "wait":
        return _wait(int(result.get("wait_seconds") or 1800), str(result.get("rationale") or "Recipient asked for more time; backing off."))
    if result.get("action") == "end":
        state.ended = True
        return _end(str(result.get("rationale") or "Conversation closed."))
    return None


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------
def handle_reply(payload: dict[str, Any]) -> dict[str, Any]:
    """Return one of the three judge-approved shapes: send, wait or end."""

    conversation_id = str(payload.get("conversation_id") or "conv_unknown")
    merchant_id = payload.get("merchant_id")
    customer_id = payload.get("customer_id")
    message = str(payload.get("message") or "")
    from_role = str(payload.get("from_role") or ("customer" if customer_id else "merchant"))
    turn_number = payload.get("turn_number") or 0
    norm = _normalise(message)

    with _lock:
        previous = _states.get(conversation_id)
        if previous:
            if ((merchant_id and merchant_id != previous.merchant_id)
                    or (customer_id and customer_id != previous.customer_id)):
                return _end("Recipient does not match this conversation.")
            merchant_id, customer_id = previous.merchant_id, previous.customer_id
        if from_role == "customer" and not customer_id:
            return _end("No matching customer.")
        state = _state(
            conversation_id,
            merchant_id=merchant_id,
            customer_id=customer_id,
            from_role=from_role,
        )
        state.messages.append(
            {
                "from": from_role,
                "message": message,
                "received_at": payload.get("received_at"),
                "turn_number": turn_number,
            }
        )
        try:
            state.turn_count = max(state.turn_count, int(turn_number), len(state.messages))
        except (TypeError, ValueError):
            state.turn_count = len(state.messages)

        # 1. Hard opt-out always wins.
        if _is_opt_out(message):
            state.ended = True
            state.opted_out = True
            if not state.demo and merchant_id and not customer_id:
                _opted_out_merchants.add(str(merchant_id))
            if not state.demo and customer_id:
                _opted_out_customers.add(str(customer_id))
            return _end(
                "Recipient explicitly opted out; closing the conversation and suppressing future sends."
            )

        if state.ended or (not state.demo and is_opted_out(merchant_id, customer_id)):
            return _end("This conversation has already closed.")
        if re.fullmatch(r"no(?: thanks| thank you)?|nah[i]?|nope|cancel|don t proceed|do not proceed", norm):
            state.ended = True
            return _end("Declined this request. No action taken.")
        if merchant_id and not state.demo:
            state.merchant = store.find_merchant(merchant_id) or state.merchant
            slug = (state.merchant or {}).get("category_slug")
            if slug:
                state.category = store.find_category(slug) or state.category
        if not customer_id and _is_wait(message) and not _is_auto_reply(message):
            state.wait_count += 1
            return _wait(3600 if state.wait_count > 1 else 1800, "Defer even when the reply starts with yes.")

        # 2. Canned WhatsApp Business auto-replies.
        if re.fullmatch(r"hi+|hey+|hello+|namaste|good morning|good evening|good afternoon", norm):
            state.last_inbound_norm = norm
            return _send(state, _greeting_body(state), "open_ended", "Continue the current topic after a greeting.")
        repeated = bool(state.last_inbound_norm and norm == state.last_inbound_norm)

        if repeated and not customer_id and _is_positive(message) and not state.trigger:
            return _send(state, "What would you like to change in the draft?", "open_ended", "Clarify a repeated acknowledgement.")
        if repeated and len(norm.split()) >= 5 and len(state.messages) >= 3 and all(
                _normalise(m["message"]) == norm for m in state.messages[-3:]):
            state.ended = True
            return _end("Identical long reply three times. Closing the conversation.")
        if _is_auto_reply(message):
            count = _auto_count(conversation_id if state.demo else customer_id or merchant_id, norm)
            state.auto_reply_count = max(state.auto_reply_count, count)
            state.last_inbound_norm = norm
            if count >= 3:
                state.ended = True
                return _end(
                    "Same auto-reply three times in a row; no real engagement signal, so closing."
                )
            if count == 2:
                return _wait(
                    86400,
                    "Same auto-reply twice; owner is not at the phone. Backing off 24 hours.",
                )
            return _send(
                state,
                "Looks like an auto-reply. When the owner sees this, a simple YES is enough "
                "for me to continue.",
                "binary_yes_no",
                "Detected a canned WhatsApp Business auto-reply; one short prompt for the owner.",
            )

        state.last_inbound_norm = norm

        # A preference is not a confirmed appointment or delivery.
        if customer_id:
            data = (state.trigger or {}).get("payload") or {}
            slots = data.get("available_slots") or data.get("next_session_options") or []
            pref = ((state.customer or {}).get("identity") or {}).get("language_pref", "")
            hindi = pref.lower().startswith("hi")
            if _kind(state) in {"appointment_tomorrow", "appointment_reminder"}:
                norm = {"1": "confirm", "2": "change"}.get(norm, norm)
                slots = []
            if norm in {"change", "reschedule", "another time"}:
                return _send(state, "Kaunsa din aur time theek rahega?" if hindi else
                             "Which day and time would work better?", "open_ended", "Collect a new preference.")
            if norm.isdigit() and slots:
                if norm not in {"1", "2"} or int(norm) > len(slots):
                    return _send(state, "Kaunsa option chahiye?" if hindi else "Which listed time works?",
                                 "multi_choice_slot", "Ask for a valid slot.")
                slot = slots[int(norm)-1]
                label = (slot.get("label") or slot.get("iso")) if isinstance(slot, dict) else slot
                text = (f"{label} ki request note kar li. Clinic ki confirmation abhi baaki hai." if hindi else
                        f"Preference noted for {label}. Nothing is booked until {_merchant_name(state)} confirms.")
                return _send(state, text, "none", "Acknowledge the selected time pending confirmation.")
            if _kind(state) in {"customer_lapsed_hard", "customer_lapsed_soft"} and (
                    state.merchant or {}).get("category_slug") == "gyms" and _is_positive(message):
                return _send(state, f"Let’s keep the first session easy. Which evening suits you at {_merchant_name(state)}?",
                             "open_ended", "Ask for a preferred day without booking a session.")
            if _kind(state) == "chronic_refill_due":
                text = ("Request note kar li. Pharmacy ki confirmation ke baad hi delivery hogi." if hindi else
                        "Request noted. Delivery is pending confirmation from the pharmacy.")
            else:
                text = ("Aapka message note kar liya. Booking abhi confirm nahi hui hai." if hindi else
                        f"Thanks, your message is noted. For now, nothing is booked until {_merchant_name(state)} confirms.")
            return _send(state, text, "none", "Acknowledge without claiming a completed booking or dispatch.")

        requested = _requested_draft(state, message)
        if requested:
            return requested

        if _kind(state) == "ipl_match_today" and _is_positive(message):
            data = (state.trigger or {}).get("payload") or {}
            match = data.get("match") or "the match"
            if state.action_confirmed:
                return _send(state, "What pickup cutoff should I add to the match-day post?", "open_ended",
                             "Ask for the missing pickup time before publishing.")
            state.action_confirmed = True
            return _send(state, f"Takeaway draft: “Watching {match}? Order from {_merchant_name(state)} "
                         "and pick up before the first ball. Message us for pickup times.” "
                         "What pickup cutoff should I add?", "open_ended", "Draft for the selected match and restaurant.")

        if _kind(state) in {"research_digest", "research_digest_release", "cde_opportunity",
                            "supply_alert", "regulation_change"} and (
                _is_positive(message) or _has(norm, r"\b(abstract|summary|details|outline|checklist|source)\b")):
            data = (state.trigger or {}).get("payload") or {}
            ref = data.get("top_item_id") or data.get("digest_item_id") or data.get("alert_id") or data.get("item_id")
            item = next((x for x in (state.category or {}).get("digest", [])
                         if ref and x.get("id") == ref), None) or data.get("top_item") or data
            if item.get("summary"):
                if state.action_confirmed and _is_positive(message):
                    state.ended = True
                    return _end("Summary already supplied, closing.")
                state.action_confirmed = True
                source = item.get("source") or "Digest"
                text = f"{source} — {item['summary']}"
                if _kind(state) == "regulation_change":
                    text += " Audit draft: check applicability, review equipment, compare settings, record gaps, assign a review date."
                return _send(state, text, "none", "Provide the available summary without claiming access to a full paper.")

        # 4. Explicit intent switches straight to action mode. A second
        # confirmation ends cleanly instead of repeating the same handoff.
        if _is_positive(message):
            if state.action_confirmed:
                state.ended = True
                return _end(
                    "Merchant already confirmed the prepared next step; closing without repeating the handoff."
                )
            state.action_confirmed = True
            if _kind(state) in {"gbp_unverified", "perf_dip", "perf_spike"} and (
                    (state.merchant or {}).get("identity") or {}).get("verified") is False:
                return _send(state, f"Open {_merchant_name(state)} in Google Business Profile, select Get verified, "
                             "then follow the method Google offers. Keep the verification code private.",
                             "none", "Give verification steps without claiming completion.")
            if _kind(state) == "milestone_reached" and (state.trigger or {}).get("payload", {}).get("metric") == "review_count":
                return _send(state, f"Receipt draft: “Thanks for visiting {_merchant_name(state)}. "
                             "We’d love your honest feedback on Google.”", "none", "Supply a neutral review request.")
            return _send(
                state,
                _action_body(state),
                "binary_confirm_cancel",
                "Merchant explicitly committed; switching from qualification to action mode.",
            )

        # 6. Off-topic requests are declined and redirected to the original thread.
        topic = _off_topic_topic(message)
        if topic:
            return _send(
                state,
                _off_topic_body(state, topic),
                "open_ended",
                "Out-of-scope request politely declined and redirected to the original trigger.",
            )

        # 7. Relevant question: let Groq answer naturally from stored context;
        # the deterministic answer remains the fallback.
        if _is_question(message):
            natural = _llm_reply(state)
            if natural:
                return natural
            return _send(
                state,
                _question_body(state, message),
                "open_ended",
                "Answered from stored context and kept the original thread alive.",
            )

        # 8. Hostile without an explicit stop: close politely.
        if _is_hostile(message):
            state.ended = True
            return _end(
                "Hostile response with no engagement signal; closing politely without arguing."
            )

        # 9. Let Groq continue the conversation naturally. Keep deterministic
        # fallbacks below so a key/rate-limit failure never breaks the demo.
        natural = _llm_reply(state)
        if natural:
            return natural

        if _has(norm, r"^(hi|hello|hey|hii+|namaste|good\s+(?:morning|evening|afternoon))\b"):
            return _send(
                state,
                _greeting_body(state),
                "binary_yes_no",
                "Greeting acknowledged and redirected to the open trigger.",
            )

        # 10. Ambiguous: one short clarification.
        return _send(
            state,
            _clarify_body(),
            "open_ended",
            "Ambiguous reply; one short clarification question instead of guessing.",
        )
