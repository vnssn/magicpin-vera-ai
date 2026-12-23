"""Local browser chat demo for Vera.

This is not used by the judge. It exists so a human can start one of the
canonical scenarios, see the composed WhatsApp message, and reply as the
merchant or customer.
"""

from __future__ import annotations

import json
from uuid import uuid4
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

import conversation

ROOT = Path(__file__).resolve().parent
DATA = ROOT / ".generated" / "expanded"

SCENARIOS: list[dict[str, Any]] = [
    {
        "id": "research",
        "label": "Dentist — research digest",
        "merchant_id": "m_001_drmeera_dentist_delhi",
        "trigger_id": "trg_001_research_digest_dentists",
        "description": "JIDA fluoride-recall paper for Dr. Meera's high-risk adult cohort.",
    },
    {
        "id": "recall",
        "label": "Customer — dental recall reminder",
        "merchant_id": "m_001_drmeera_dentist_delhi",
        "trigger_id": "trg_003_recall_due_priya",
        "description": "Priya's 6-month cleaning recall with two weekday-evening slots.",
    },
    {
        "id": "planning",
        "label": "Restaurant — corporate thali planning",
        "merchant_id": "m_006_southindiancafe_restaurant_bangalore",
        "trigger_id": "trg_013_corporate_thali_planning",
        "description": "Mylari's corporate-bulk thali package draft.",
    },
    {
        "id": "perf_dip",
        "label": "Dentist — calls down 50%",
        "merchant_id": "m_002_bharat_dentist_mumbai",
        "trigger_id": "trg_004_perf_dip_bharat",
        "description": "Bharat Dental Care's 7-day call dip with a profile-leak check.",
    },
    {
        "id": "festival",
        "label": "Salon — Diwali planning",
        "merchant_id": "m_003_studio11_salon_hyderabad",
        "trigger_id": "trg_006_festival_diwali",
        "description": "Studio11's festive GBP-post and WhatsApp broadcast.",
    },
    {
        "id": "competitor",
        "label": "Dentist — competitor opened",
        "merchant_id": "m_001_drmeera_dentist_delhi",
        "trigger_id": "trg_023_competitor_opened_dentist",
        "description": "Smile Studio opened 1.3 km away with a ₹199 cleaning offer.",
    },
    {
        "id": "lapsed_gym",
        "label": "Customer — lapsed gym member",
        "merchant_id": "m_007_powerhouse_gym_bangalore",
        "trigger_id": "trg_015_winback_rashmi",
        "description": "Rashmi's no-shame restart message from PowerHouse Fitness.",
    },
    {
        "id": "ipl",
        "label": "Restaurant — IPL match day",
        "merchant_id": "m_005_pizzajunction_restaurant_delhi",
        "trigger_id": "trg_010_ipl_match_delhi",
        "description": "Plan match-day takeaway orders for SK Pizza Junction.",
    },
    {
        "id": "supply",
        "label": "Pharmacy — atorvastatin recall",
        "merchant_id": "m_009_apollo_pharmacy_jaipur",
        "trigger_id": "trg_018_supply_atorvastatin_recall",
        "description": "Apollo Health Plus's affected-batch workflow.",
    },
    {
        "id": "cde",
        "label": "Dentist — CDE webinar",
        "merchant_id": "m_001_drmeera_dentist_delhi",
        "trigger_id": "trg_022_cde_webinar_dentists",
        "description": "IDA Delhi digital-impressions webinar with 2 credits.",
    },
]


def _load(relative: str) -> dict[str, Any]:
    with (DATA / relative).open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _contexts(scenario: dict[str, Any]):
    trigger = _load("triggers/" + scenario["trigger_id"] + ".json")
    merchant = _load("merchants/" + scenario["merchant_id"] + ".json")
    category = _load("categories/" + merchant["category_slug"] + ".json")
    customer = None
    if trigger.get("customer_id"):
        customer = _load("customers/" + trigger["customer_id"] + ".json")
    return category, merchant, trigger, customer


class StartBody(BaseModel):
    scenario_id: str


class DemoReplyBody(BaseModel):
    conversation_id: str
    message: str
    merchant_id: str | None = None
    customer_id: str | None = None
    turn_number: int = 2


def build_router(compose_func: Callable[..., dict[str, Any]]) -> APIRouter:
    router = APIRouter()

    @router.get("/chat", response_class=HTMLResponse)
    async def chat_page():
        return CHAT_HTML

    @router.get("/demo/scenarios")
    async def scenarios():
        items = []
        for scenario in SCENARIOS:
            try:
                _, merchant, trigger, customer = _contexts(scenario)
            except FileNotFoundError:
                continue
            identity = merchant.get("identity") or {}
            customer_identity = (customer or {}).get("identity") or {}
            items.append(
                {
                    "id": scenario["id"],
                    "label": scenario["label"],
                    "description": scenario["description"],
                    "merchant_name": identity.get("name") or scenario["merchant_id"],
                    "trigger_kind": trigger.get("kind"),
                    "customer_name": customer_identity.get("name"),
                }
            )
        return {"scenarios": items}

    @router.post("/demo/start")
    async def start(body: StartBody):
        scenario = next((item for item in SCENARIOS if item["id"] == body.scenario_id), None)
        if scenario is None:
            raise HTTPException(status_code=404, detail="unknown scenario")
        try:
            category, merchant, trigger, customer = _contexts(scenario)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=500, detail=f"demo dataset missing: {exc}") from exc

        result = compose_func(category, merchant, trigger, customer)
        if not result.get("body"):
            return {
                "action": "skip",
                "reason": result.get("rationale") or "No message was appropriate for this scenario.",
                "scenario_id": scenario["id"],
            }

        conversation_id = "demo_" + scenario["id"] + "_" + uuid4().hex
        conversation.start_conversation(
            conversation_id,
            merchant_id=merchant.get("merchant_id"),
            customer_id=(customer or {}).get("customer_id"),
            trigger=trigger,
            merchant=merchant,
            customer=customer,
            category=category,
            first_body=result["body"],
            demo=True,
        )
        identity = merchant.get("identity") or {}
        customer_identity = (customer or {}).get("identity") or {}
        return {
            "action": "send",
            "conversation_id": conversation_id,
            "merchant_id": merchant.get("merchant_id"),
            "customer_id": (customer or {}).get("customer_id"),
            "merchant_name": identity.get("name"),
            "customer_name": customer_identity.get("name"),
            "trigger_kind": trigger.get("kind"),
            "body": result["body"],
            "cta": result["cta"],
            "send_as": result["send_as"],
            "suppression_key": result["suppression_key"],
            "rationale": result["rationale"],
        }

    @router.post("/demo/reply")
    async def reply(body: DemoReplyBody):
        if not conversation.is_demo(body.conversation_id):
            raise HTTPException(status_code=404, detail="Restart this demo to continue.")
        result = conversation.handle_reply(
            {
                "conversation_id": body.conversation_id,
                "merchant_id": body.merchant_id,
                "customer_id": body.customer_id,
                "from_role": "customer" if body.customer_id else "merchant",
                "message": body.message,
                "received_at": "2026-04-26T10:45:00Z",
                "turn_number": body.turn_number,
            }
        )
        return result

    return router


CHAT_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Vera Chat Demo</title>
  <style>
    * { box-sizing: border-box; }
    body { margin: 0; font-family: system-ui, -apple-system, Segoe UI, sans-serif; background: #e5ddd5; color: #111; }
    .app { max-width: 900px; margin: 0 auto; height: 100vh; display: flex; flex-direction: column; background: #efeae2; }
    header { background: #075e54; color: white; padding: 14px 18px; display: flex; justify-content: space-between; align-items: center; gap: 12px; }
    header h1 { font-size: 18px; margin: 0; }
    header p { font-size: 12px; margin: 2px 0 0; opacity: .85; }
    header nav { display: flex; align-items: center; gap: 16px; flex-shrink: 0; }
    header a { color: #fff; font-size: 13px; text-underline-offset: 3px; }
    header .source { font-weight: 600; padding: 8px 12px; border: 1px solid #ffffff80; border-radius: 8px; text-decoration: none; }
    header .source:hover, header .source:focus-visible { background: #fff; color: #075e54; }
    @media (max-width: 650px) {
      header { flex-direction: column; align-items: stretch; }
      header .source { margin-left: auto; }
    }
    .controls { background: #fff; border-bottom: 1px solid #ddd; padding: 12px 16px; display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
    .controls select { flex: 1; min-width: 260px; padding: 9px 10px; border: 1px solid #ccc; border-radius: 8px; font-size: 14px; }
    button { background: #075e54; color: white; border: 0; border-radius: 8px; padding: 9px 14px; font-size: 14px; cursor: pointer; }
    button:disabled { opacity: .45; cursor: not-allowed; }
    .scenario-note { padding: 8px 16px; font-size: 13px; color: #555; background: #f7f7f7; border-bottom: 1px solid #eee; }
    .chat { flex: 1; overflow-y: auto; padding: 18px; display: flex; flex-direction: column; gap: 10px; }
    .msg { display: flex; }
    .msg.user { justify-content: flex-end; }
    .bubble { max-width: 78%; padding: 10px 13px; border-radius: 10px; font-size: 14px; line-height: 1.45; white-space: pre-wrap; box-shadow: 0 1px 1px rgba(0,0,0,.08); }
    .msg.bot .bubble { background: #d9fdd3; border-top-left-radius: 2px; }
    .msg.user .bubble { background: #fff; border-top-right-radius: 2px; }
    .meta { font-size: 11px; color: #666; margin-top: 5px; }
    .system { align-self: center; background: #fff8d6; color: #5e4b00; font-size: 12px; padding: 7px 11px; border-radius: 8px; max-width: 85%; text-align: center; white-space: pre-wrap; }
    .composer { background: #f0f0f0; padding: 12px 16px; display: flex; gap: 10px; border-top: 1px solid #ddd; }
    .composer input { flex: 1; padding: 11px 13px; border: 1px solid #ccc; border-radius: 22px; font-size: 14px; outline: none; }
    .quick { background: #fff; border-top: 1px solid #e2e2e2; padding: 9px 16px; display: flex; gap: 7px; overflow-x: auto; }
    .quick button { background: #e7f3ee; color: #075e54; border: 1px solid #b9d8cf; padding: 6px 10px; font-size: 12px; white-space: nowrap; }
    .small { font-size: 12px; color: #666; }
  </style>
</head>
<body>
  <div class="app">
    <header>
      <div>
        <h1>Vera Chat Demo</h1>
        <p>Vera is the assistant. You reply as the merchant or customer being helped. No real WhatsApp messages are sent.</p>
      </div>
      <nav aria-label="Project links">
        <a href="/docs">API docs</a>
        <a href="/status">Status</a>
        <a class="source" href="https://github.com/vnssn/magicpin-vera-ai" target="_blank" rel="noopener noreferrer">View on GitHub ↗</a>
      </nav>
    </header>

    <div class="controls">
      <select id="scenario"></select>
      <button id="start" onclick="startScenario()">Restart conversation</button>
    </div>
    <div class="scenario-note" id="note">Choose a scenario to start.</div>

    <div class="chat" id="chat">
      <div class="system">Pick a scenario above. Vera will compose the first WhatsApp message, then you can reply as the merchant or customer.</div>
    </div>

    <div class="quick">
      <button onclick="quick('Yes, go ahead. What is next?')">Yes, go ahead</button>
      <button onclick="quick('CONFIRM')">Confirm</button>
      <button onclick="quick('Not interested. Stop messaging me.')">Not interested</button>
      <button onclick="quick('Later please, I am busy right now.')">Later</button>
      <button onclick="quick('Can you also help me with my GST filing?')">Off-topic</button>
      <button onclick="quick('Thank you for contacting us! Our team will respond shortly.')">Auto-reply</button>
    </div>

    <div class="composer">
      <input id="input" placeholder="Type a reply as the merchant or customer..." disabled onkeydown="if(event.key==='Enter'){sendReply()}">
      <button id="send" onclick="sendReply()" disabled>Send</button>
    </div>
  </div>

  <script>
    var conversationId = null;
    var merchantId = null;
    var customerId = null;
    var turn = 1;
    var generation = 0;

    function escapeText(value) {
      return String(value == null ? '' : value);
    }

    function addMessage(role, text, meta) {
      var chat = document.getElementById('chat');
      var wrap = document.createElement('div');
      wrap.className = 'msg ' + role;
      var bubble = document.createElement('div');
      bubble.className = 'bubble';
      bubble.textContent = escapeText(text);
      wrap.appendChild(bubble);
      if (meta) {
        var metaDiv = document.createElement('div');
        metaDiv.className = 'meta';
        metaDiv.textContent = meta;
        bubble.appendChild(metaDiv);
      }
      chat.appendChild(wrap);
      requestAnimationFrame(function() { chat.scrollTop = chat.scrollHeight; });
    }

    function addSystem(text) {
      var chat = document.getElementById('chat');
      var div = document.createElement('div');
      div.className = 'system';
      div.textContent = escapeText(text);
      chat.appendChild(div);
      chat.scrollTop = chat.scrollHeight;
    }

    function setComposer(enabled) {
      document.getElementById('input').disabled = !enabled;
      document.getElementById('send').disabled = !enabled;
      document.querySelectorAll('.quick button').forEach(button => button.disabled = !enabled);
    }

    async function loadScenarios() {
      var select = document.getElementById('scenario');
      try {
        var response = await fetch('/demo/scenarios');
        var data = await response.json();
        select.innerHTML = '';
        data.scenarios.forEach(function(item) {
          var option = document.createElement('option');
          option.value = item.id;
          option.textContent = item.label + ' — ' + item.merchant_name;
          option.dataset.description = item.description;
          option.dataset.kind = item.trigger_kind;
          option.dataset.customer = item.customer_name || '';
          select.appendChild(option);
        });
        updateNote();
      } catch (error) {
        addSystem('Could not load scenarios: ' + error);
      }
    }

    function updateNote() {
      var select = document.getElementById('scenario');
      var option = select.options[select.selectedIndex];
      if (!option) return;
      var note = option.dataset.description || '';
      if (option.dataset.customer) note += ' You are playing: ' + option.dataset.customer + '.';
      document.getElementById('note').textContent = note;
    }

    async function startScenario() {
      var select = document.getElementById('scenario');
      if (!select.value) return;
      const current = ++generation;
      const scenario = select.value;
      updateNote();
      conversationId = merchantId = customerId = null;
      turn = 1;
      setComposer(false);
      const input = document.getElementById('input');
      input.value = '';
      const chat = document.getElementById('chat');
      chat.replaceChildren();
      addSystem('Starting conversation…');
      try {
        const response = await fetch('/demo/start', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({scenario_id: scenario})
        });
        if (!response.ok) throw new Error('HTTP ' + response.status);
        const data = await response.json();
        if (current !== generation) return;
        chat.replaceChildren();
        if (data.action === 'skip') {
          addSystem('No message sent. ' + data.reason);
          return;
        }
        conversationId = data.conversation_id;
        merchantId = data.merchant_id;
        customerId = data.customer_id;
        addMessage('bot', data.body, 'send_as: ' + data.send_as + ' | cta: ' + data.cta + ' | ' + data.rationale);
        addSystem('You are replying as ' + (data.customer_name || data.merchant_name) + '.');
        setComposer(true);
      } catch (error) {
        if (current !== generation) return;
        chat.replaceChildren();
        addSystem('Could not load this conversation. Press Restart conversation to retry.');
      }
    }

    async function sendReply() {
      var input = document.getElementById('input');
      var text = input.value.trim();
      if (input.disabled || !text || !conversationId) return;
      const current = generation;
      input.value = '';
      setComposer(false);
      addMessage('user', text);
      turn += 1;
      try {
        var response = await fetch('/demo/reply', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({
            conversation_id: conversationId,
            message: text,
            merchant_id: merchantId,
            customer_id: customerId,
            turn_number: turn
          })
        });
        if (!response.ok) {
          throw new Error('HTTP ' + response.status);
        }
        var data = await response.json();
        if (current !== generation) return;
        if (data.action === 'send') {
          addMessage('bot', data.body, 'cta: ' + data.cta + ' | ' + data.rationale);
          setComposer(true);
          input.focus();
        } else if (data.action === 'wait') {
          addSystem('Vera is waiting ' + data.wait_seconds + ' seconds. ' + data.rationale);
          setComposer(false);
        } else if (data.action === 'end') {
          addSystem('Conversation ended. ' + data.rationale);
          setComposer(false);
        }
      } catch (error) {
        if (current !== generation) return;
        addSystem('Reply failed: ' + error);
        setComposer(true);
      }
    }

    function quick(text) {
      if (!conversationId) return;
      document.getElementById('input').value = text;
      sendReply();
    }

    setComposer(false);
    document.getElementById('scenario').addEventListener('change', startScenario);
    loadScenarios().then(function() {
      if (document.getElementById('scenario').value) { startScenario(); }
    });
  </script>
</body>
</html>"""
