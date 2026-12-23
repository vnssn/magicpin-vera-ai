# Vera | Vansh Singh

Vera drafts a WhatsApp message from category, merchant, trigger and optional customer context. The same deterministic Python function produces the 30 examples and the first message in each live conversation. It can run offline.

## How it works

The API ranks eligible triggers by urgency, explicit planning intent and time remaining. Each recipient can receive one message at a simulated instant. Lower-priority events remain eligible if the caller offers them again on a later tick. Vera remembers the last five sends per recipient until teardown and checks recent wording before selecting a draft.

- Select the audience and trigger handler. Resolve cited digest items by ID and use only active offers. Prefer the latest merchant figures when the event lacks a metric.
- Give the recipient one decision. A restaurant owner gets a quantity and price calculation. A patient gets times supplied by the clinic. A pharmacy reminder omits medication names and promotions.
- Separate a draft from permission to send. The example file contains every required pair. Live delivery checks ownership, consent, expiry, placeholders, opt-outs and duplicate keys per recipient. An empty action list is intentional when evidence is missing.
- Replies handle delay, opt-out, repeated automated messages and slot selection. A requested time remains subject to confirmation. Optional Groq support is limited to conversational replies.

## Run the API project

Use Python 3.10+ in the project directory.

```sh
python -m pip install -r requirements.txt
python dataset/generate_dataset.py --seed-dir dataset --out .generated/expanded
python scripts/build_submission.py
python -m pytest -q
python -m uvicorn bot:app --port 8080
```

Use one worker because versioned context and conversations live in memory. Send a POST to /v1/teardown to clear them. Set CONTACT_EMAIL and SUBMITTED_AT for the judging run. No credentials are required for offline use.

## Tradeoffs

Rules keep batch latency predictable but handle unfamiliar intents and language variants less flexibly. Template fields simulate WhatsApp delivery. The bot cannot publish posts, book appointments or dispatch orders. Confirmed appointment times, current opening hours, explicit language preferences and more complete event payloads would improve the drafts most.
