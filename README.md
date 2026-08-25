# Vobiz + OpenAI — Realtime SIP Voice Agent

A runnable Python example that connects inbound calls on a [Vobiz](https://vobiz.ai) number straight to [OpenAI's Realtime API](https://developers.openai.com/api/docs/guides/realtime-sip) over native SIP — the AI answers the phone, holds a natural spoken conversation, and can hand the caller to a human agent with SIP REFER.

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](./LICENSE)
[![Python 3.8+](https://img.shields.io/badge/Python-3.8%2B-blue.svg)](https://www.python.org/downloads/)
[![Docs](https://img.shields.io/badge/Docs-docs.vobiz.ai-000000.svg)](https://docs.vobiz.ai)

---

## Overview

Most voice-AI integrations put your server in the middle of the audio. You open a
WebSocket, receive raw frames off the trunk, resample them, forward them to a
model, and push the reply back — and every millisecond your process spends doing
that lands in the caller's ear as latency.

This example does none of that. Vobiz hands the SIP INVITE directly to OpenAI,
and OpenAI terminates the media itself. Audio never touches your application.
What your server does instead is control-plane work over HTTPS and a WebSocket:
verify a webhook, accept the call, and then watch the session — reading
transcripts, and issuing a transfer when the conversation calls for one.

`app.py` is the whole service. When someone dials your Vobiz number, the trunk
routes the call to OpenAI's SIP endpoint, OpenAI fires a `realtime.call.incoming`
webhook at your server, and you accept the call with a single REST call. From
that moment the agent is talking to the caller and you are a spectator with a
control channel — able to see what both sides said, and able to hand the call
off to a person the moment the caller asks for one.

You will finish with a service you can run locally behind ngrok, a Vobiz trunk
configured for TLS signalling and SRTP media, live transcripts of both sides of
every call, and a working escalation path from the AI to a human agent.

---

## What you can build with it

- **An AI front door.** Answer every inbound call on a Vobiz number with a
  conversational agent instead of a phone tree — no menu, no keypresses, the
  caller just says what they want.
- **Escalation that feels seamless.** The agent decides when it is out of depth,
  calls a function tool, and the caller is transferred to a human over SIP REFER
  without being asked to hang up and dial another number.
- **After-hours and overflow cover.** Point a number at the agent outside
  business hours, or when the queue is deep, so calls are answered and triaged
  rather than abandoned.
- **Qualification before a human picks up.** Let the agent gather the reason for
  the call, an account number, or an order reference, then transfer with that
  context already collected.
- **Live transcripts for every call.** Both the caller's speech and the agent's
  replies arrive on the control socket, so logging, analytics, and prompt tuning
  need no extra audio pipeline.
- **Low-latency conversation without infrastructure.** Because OpenAI holds the
  media, adding call capacity is a trunk setting rather than a scaling exercise
  on your own servers.

---

## How it works

```
Caller dials your Vobiz number
      ↓
Vobiz DID  →  Inbound Trunk  (transport: TLS, secure: true)
      ↓
Origination URI  →  sip:{PROJECT_ID}@sip.api.openai.com:5061
      ↓
OpenAI fires  realtime.call.incoming  ──►  your webhook
      ↓
POST /v1/realtime/calls/{call_id}/accept
      ↓
wss://api.openai.com/v1/realtime?call_id=…      ← control channel
      ↓
SRTP media flows  OpenAI ⟷ caller             ← never touches your server
```

Because OpenAI terminates the media, VobizXML verbs such as `<Stream>` play no
part in this integration and no audio resampling is required.

---

## Architecture

| Component | Responsibility |
|---|---|
| Vobiz DID + inbound trunk | Receives the PSTN call, routes it to OpenAI over TLS with SRTP |
| Origination URI | Points the trunk at `sip:{PROJECT_ID}@sip.api.openai.com:5061` |
| OpenAI Realtime | Terminates media, runs the model, generates speech |
| `app.py` — webhook | Verifies the signature and accepts the call |
| `app.py` — control socket | Greets the caller, streams transcripts, issues transfers |

---

## Prerequisites

| Requirement | Detail |
|---|---|
| OpenAI account | API key, Project ID (`proj_…`), webhook secret (`whsec_…`) |
| Vobiz account | An active phone number and permission to create trunks |
| Public HTTPS endpoint | Required for webhook delivery — [ngrok](https://ngrok.com) in development |
| Python | 3.8 or newer |

### Network requirements

| Channel | Protocol | Detail |
|---|---|---|
| SIP signalling | TCP/**TLS** | Port **5061** only — OpenAI does not accept UDP or plain TCP |
| Media | **SRTP** over UDP | Bidirectional with OpenAI's media ranges |

```
13.79.45.80/28    23.98.140.64/28    40.67.149.176/28    40.83.204.240/28
```

### Regional endpoints

| Endpoint | Use |
|---|---|
| `sip.api.openai.com` | Default |
| `sip-eu.api.openai.com` | EU data residency |

---

## Setup

### 1. Create the Origination URI

Console: **SIP → Inbound → Origination URIs**

| Field | Value |
|---|---|
| URI | `proj_xxxxxxxx@sip.api.openai.com:5061` |
| Transport | **TLS** |
| Active | enabled |

> **The port `:5061` is mandatory.** OpenAI accepts SIP only on 5061. Without an
> explicit port the URI resolves to the SIP default (5060), where nothing is
> listening — the call is refused back to the carrier before it reaches OpenAI,
> and the CDR shows `hangup_disposition: send_refuse` with
> `terminated_to: inbound_carrier`.

Your Project ID is at **platform.openai.com → Settings → Project → General**.

### 2. Create the inbound trunk

Console: **SIP → Inbound → Trunks**

| Field | Value |
|---|---|
| Direction | Inbound |
| Origination URI | the URI from step 1 |
| Transport | TLS |
| **Secure (SRTP)** | **enabled** |
| Status | active |

> **`secure` is not the same setting as `transport`.** `transport` encrypts
> **signalling** (TLS); `secure` encrypts **media** (SRTP). OpenAI requires SRTP.
> With TLS set but `secure` disabled, the call completes signalling, answers and
> bills normally — and no audio passes. The symptom is a connected, billed call
> with total silence and elevated `packet_loss` in the CDR.

```bash
# enable SRTP on an existing trunk
curl -X PUT https://api.vobiz.ai/api/v1/account/$AUTH_ID/trunks/$TRUNK_ID \
  -H "X-Auth-ID: $AUTH_ID" -H "X-Auth-Token: $AUTH_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"secure": true, "transport": "tls"}'
```

### 3. Assign your number

```bash
# encode "+" as %2B
curl -X POST "https://api.vobiz.ai/api/v1/account/$AUTH_ID/numbers/%2B919999999999/assign" \
  -H "X-Auth-ID: $AUTH_ID" -H "X-Auth-Token: $AUTH_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"trunk_group_id": "<trunk-id>"}'
```

A successful assignment returns `204 No Content`.

### 4. Register the OpenAI webhook

**platform.openai.com → Settings → Webhooks → Create**

| Field | Value |
|---|---|
| Event type | `realtime.call.incoming` |
| URL | your public HTTPS endpoint (root path) |

Copy the signing secret shown once at creation. If it is lost, delete the
webhook and create it again.

### 5. Install

```bash
git clone https://github.com/vobiz-ai/Vobiz-Openai-Realtime.git
cd Vobiz-Openai-Realtime
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

---

## Configuration

| Variable | Required | Description |
|---|---|---|
| `OPENAI_API_KEY` | yes | API key from platform.openai.com |
| `OPENAI_PROJECT_ID` | yes | Must match the user part of the Origination URI |
| `OPENAI_WEBHOOK_SECRET` | yes | Signing secret shown when the webhook was created |
| `SKIP_SIGNATURE_VALIDATION` | no | Bypasses webhook verification. Development only. |
| `VOBIZ_PHONE_NUMBER` | no | The DID assigned to the trunk, E.164 |
| `SERVICE_PORT` | no | Listen port, default `8000` |
| `AI_MODEL` | no | Default `gpt-realtime-2.1` |
| `AI_VOICE` | no | Default `alloy` |
| `AI_INSTRUCTIONS` | no | System prompt for the agent |
| `AI_GREETING` | no | First line the agent speaks |
| `REFER_TARGET` | no | Transfer destination. Leave blank to disable the transfer tool. |

Two things worth knowing about `.env`:

- Keys are **case-sensitive** and must be uppercase. A key containing a space is
  silently ignored by `python-dotenv`, which surfaces later as a webhook
  signature failure rather than an obvious error.
- `OPENAI_PROJECT_ID` must be identical to the user part of the Origination URI.
  A mismatch routes the INVITE to a different project and the webhook never fires.

---

## Running it

### Development

```bash
ngrok http 8000          # register the HTTPS URL as your webhook endpoint
python app.py
```

ngrok issues a new domain on each restart, so the webhook URL in the OpenAI
console must be updated whenever it changes.

### Production

```bash
gunicorn -w 4 -b 0.0.0.0:8000 app:app
```

- Terminate HTTPS with a valid certificate — OpenAI does not deliver webhooks
  over plain HTTP.
- Keep `SKIP_SIGNATURE_VALIDATION=false`.
- Gunicorn workers do not share memory. Any per-call state read outside the
  worker that accepted the call belongs in shared storage such as Redis.

### Verify the webhook

**platform.openai.com → Settings → Webhooks → Send test event**, selecting
`realtime.call.incoming`. A correctly configured service returns `200`.

Test events carry an empty `data` object and no live SIP session, so an accept
attempt returns `404 call_id_not_found`. `app.py` acknowledges this with `200`
rather than an error — repeated `5xx` responses count against the endpoint's
delivery health.

### Take a call

Dial the assigned number. The agent answers within a few seconds and speaks the
configured greeting. Your log shows both sides of the conversation:

```
webhook received: realtime.call.incoming
[rtc_…] accepted
[rtc_…] ws open
[rtc_…] AI    : Thank you for calling, how can I help?
[rtc_…] CALLER: I'd like to check my order status
```

---

## Handling the call

### Accepting

Returning `200` to the webhook does **not** accept the call. Acceptance is a
separate REST call:

```python
requests.post(
    f"https://api.openai.com/v1/realtime/calls/{call_id}/accept",
    headers={"Authorization": f"Bearer {API_KEY}",
             "Content-Type": "application/json"},
    json={
        "type": "realtime",
        "model": "gpt-realtime-2.1",
        "instructions": INSTRUCTIONS,
        "audio": {"output": {"voice": "alloy"}},
    },
)
```

Codecs are negotiated by OpenAI — audio format fields are not set for SIP calls.

### Transcripts

Caller-side transcription is off by default and is enabled after the socket
opens:

```python
ws.send(json.dumps({
    "type": "session.update",
    "session": {
        "type": "realtime",
        "audio": {"input": {"transcription": {"model": "whisper-1"}}},
    },
}))
```

Caller speech then arrives as
`conversation.item.input_audio_transcription.completed` and agent speech as
`response.output_audio_transcript.done`, both carrying a `transcript` field.

### Other call controls

| Action | Endpoint |
|---|---|
| Reject | `POST /v1/realtime/calls/{id}/reject` — optional `status_code`, defaults to `603` |
| Hang up | `POST /v1/realtime/calls/{id}/hangup` |

---

## Transferring to a human

Set `REFER_TARGET` and the agent is given a `transfer_to_human` function tool.
When the caller asks for a person, the model calls it and the service issues a
SIP REFER:

```python
requests.post(
    f"https://api.openai.com/v1/realtime/calls/{call_id}/refer",
    headers={"Authorization": f"Bearer {API_KEY}",
             "Content-Type": "application/json"},
    json={"target_uri": "tel:+919888888888"},
)
```

OpenAI sends the REFER down the Vobiz trunk, which creates a new leg to the
target and bridges the caller to it. The transferred leg appears in CDR as a
separate outbound record carrying the trunk ID.

**Target requirements**

- The target must be reachable and able to **receive** an INVITE.
- An endpoint that can place calls is not necessarily able to receive them. A
  registered SIP user needs an active contact binding in the registrar; without
  one the INVITE cannot be delivered and the call clears instead of transferring.
- `tel:` targets take E.164 form, e.g. `tel:+919888888888`.

---

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Call refused, never reaches OpenAI. CDR shows `send_refuse` / `terminated_to: inbound_carrier` | Origination URI missing port `:5061` | Add the explicit port |
| Call connects, answers and bills, but is silent. Elevated `packet_loss` | Trunk `secure` disabled — RTP offered where SRTP is required | Enable `secure` on the trunk |
| Webhook returns `400` | Signature mismatch, or a malformed `.env` key preventing the secret from loading | Check `OPENAI_WEBHOOK_SECRET`; ensure the key name is uppercase with no spaces |
| Webhook returns `500` on a test event | Accept attempted against a synthetic `call_id` | Acknowledge test events with `200` |
| No webhook on a real call, though test events succeed | Project ID mismatch, or number not assigned to the trunk | Align the Project ID; confirm the DID is attached |
| Transfer clears the call instead of connecting | Target unreachable or has no registrar contact | Use a target able to receive an INVITE |

### Useful CDR fields

| Field | Meaning |
|---|---|
| `trunk_id` | Trunk that handled the leg |
| `hangup_disposition` | `send_refuse` means the call was rejected before routing |
| `terminated_to` | `inbound_carrier` means the call never left Vobiz |
| `packet_loss` | Elevated values indicate a media-path problem |
| `answer_time` / `billsec` | `null` / `0` means the call was never answered |

---

## Security notes

- Never commit `.env` — it is already in `.gitignore`.
- Keep `SKIP_SIGNATURE_VALIDATION=false` outside local development. With
  verification off, anyone who learns your webhook URL can drive your agent.
- The webhook secret is shown once. Rotate it by deleting and recreating the
  webhook.
- Webhook endpoints must be HTTPS with a valid certificate.

---

## Roadmap

- Outbound calling — dial a customer and bridge them to the agent
- Function-calling examples beyond transfer, for CRM and order lookups
- Recording and post-call summary hooks

---

## Contributing

Issues and pull requests are welcome. For substantial changes, please open an
issue first to discuss the approach.

---

## License

MIT — see [LICENSE](./LICENSE).

---

## Built by Team Vobiz

[vobiz.ai](https://vobiz.ai) · [docs.vobiz.ai](https://docs.vobiz.ai) · [console.vobiz.ai](https://console.vobiz.ai)
