"""OpenAI Realtime over SIP — inbound call handler for Vobiz.

Flow:
    caller -> Vobiz DID -> inbound trunk (TLS + SRTP)
           -> sip:$OPENAI_PROJECT_ID@sip.api.openai.com:5061
           -> OpenAI fires realtime.call.incoming to this webhook
           -> we POST /accept, then open the control WebSocket

OpenAI terminates the media, so this process never handles RTP. It only does
control-plane work: verify the webhook, accept the call, and drive the session
over a WebSocket.
"""
import json
import os
import threading

import requests
import websocket
from dotenv import load_dotenv
from flask import Flask, request
from openai import OpenAI

load_dotenv()

API_KEY = os.environ["OPENAI_API_KEY"]
WEBHOOK_SECRET = os.environ["OPENAI_WEBHOOK_SECRET"]
SKIP_SIG = os.getenv("SKIP_SIGNATURE_VALIDATION", "false").lower() == "true"
PORT = int(os.getenv("SERVICE_PORT", "8000"))

MODEL = os.getenv("AI_MODEL", "gpt-realtime-2.1")
VOICE = os.getenv("AI_VOICE", "alloy")
INSTRUCTIONS = os.getenv("AI_INSTRUCTIONS", "You are a helpful support agent.")
GREETING = os.getenv("AI_GREETING", "Thank you for calling, how can I help?")
REFER_TARGET = os.getenv("REFER_TARGET", "")

app = Flask(__name__)
client = OpenAI(api_key=API_KEY)

LIVE_CALLS = {}  # call_id -> websocket

ACCEPT_BODY = {
    "type": "realtime",
    "model": MODEL,
    "instructions": INSTRUCTIONS,
    "audio": {"output": {"voice": VOICE}},
}

TRANSFER_TOOL = {
    "type": "function",
    "name": "transfer_to_human",
    "description": (
        "Transfer the caller to a human agent. Call this as soon as the caller "
        "asks for a person, an agent, or a human."
    ),
    "parameters": {
        "type": "object",
        "properties": {"reason": {"type": "string"}},
        "required": ["reason"],
    },
}


def issue_refer(call_id, target=None):
    """Ask OpenAI to SIP-REFER this call. Vobiz routes it to the target."""
    target = target or REFER_TARGET
    if not target:
        print(f"[{call_id}] REFER skipped: REFER_TARGET not set", flush=True)
        return None
    r = requests.post(
        f"https://api.openai.com/v1/realtime/calls/{call_id}/refer",
        headers={"Authorization": f"Bearer {API_KEY}", "Content-Type": "application/json"},
        json={"target_uri": target},
        timeout=15,
    )
    print(f"[{call_id}] REFER -> {target} : {r.status_code} {r.text[:200]}", flush=True)
    return r


def monitor(call_id):
    """Control channel: greet the caller, then handle transcripts and tool calls."""
    try:
        ws = websocket.WebSocket()
        ws.connect(
            f"wss://api.openai.com/v1/realtime?call_id={call_id}",
            header=[f"Authorization: Bearer {API_KEY}"],
            origin="https://api.openai.com",
        )
    except Exception as e:
        print(f"[{call_id}] ws connect failed: {e}", flush=True)
        return

    print(f"[{call_id}] ws open", flush=True)
    LIVE_CALLS[call_id] = ws

    # Caller-side transcription is off by default. Sent as session.update rather
    # than in the accept body so a rejected field degrades logging, not the call.
    session = {
        "type": "realtime",
        "audio": {"input": {"transcription": {"model": "whisper-1"}}},
    }
    if REFER_TARGET:
        session["tools"] = [TRANSFER_TOOL]
        session["tool_choice"] = "auto"
    ws.send(json.dumps({"type": "session.update", "session": session}))

    ws.send(json.dumps({
        "type": "response.create",
        "response": {"instructions": f"Say to the user: {GREETING}"},
    }))

    try:
        while True:
            evt = json.loads(ws.recv())
            kind = evt.get("type")
            if kind == "error":
                print(f"[{call_id}] ERROR {evt.get('error', evt)}", flush=True)
            elif kind == "conversation.item.input_audio_transcription.completed":
                print(f"[{call_id}] CALLER: {(evt.get('transcript') or '').strip()}", flush=True)
            elif kind == "response.output_audio_transcript.done":
                print(f"[{call_id}] AI    : {(evt.get('transcript') or '').strip()}", flush=True)
            elif kind == "response.function_call_arguments.done":
                if evt.get("name") == "transfer_to_human":
                    print(f"[{call_id}] TOOL transfer_to_human {evt.get('arguments')}", flush=True)
                    issue_refer(call_id)
    except Exception as e:
        print(f"[{call_id}] ws closed: {e}", flush=True)
    finally:
        LIVE_CALLS.pop(call_id, None)


@app.get("/health")
def health():
    return {"ok": True, "model": MODEL}, 200


@app.post("/")
def webhook():
    body = request.get_data()

    if SKIP_SIG:
        event = json.loads(body)
    else:
        try:
            unwrapped = client.webhooks.unwrap(
                body, dict(request.headers), secret=WEBHOOK_SECRET
            )
            event = json.loads(unwrapped.model_dump_json())
        except Exception as e:
            print(f"signature check failed: {e}", flush=True)
            return "invalid signature", 400

    kind = event.get("type")
    print(f"webhook received: {kind}", flush=True)
    if kind != "realtime.call.incoming":
        return "", 200

    data = event.get("data", {})
    call_id = data.get("call_id")
    if not call_id:
        # "Send test event" posts an empty data object. Nothing to accept.
        print("test event: no call_id in payload, acknowledging", flush=True)
        return "", 200

    print(f"[{call_id}] incoming", flush=True)

    resp = requests.post(
        f"https://api.openai.com/v1/realtime/calls/{call_id}/accept",
        headers={"Authorization": f"Bearer {API_KEY}", "Content-Type": "application/json"},
        json=ACCEPT_BODY,
        timeout=10,
    )
    if not resp.ok:
        # A synthetic call_id has no live SIP session. Acknowledge it rather than
        # returning 5xx, which counts against the webhook endpoint's health.
        if resp.status_code == 404 and "call_id_not_found" in resp.text:
            print(f"[{call_id}] no live SIP session (test event), acknowledging", flush=True)
            return "", 200
        print(f"[{call_id}] ACCEPT failed {resp.status_code}: {resp.text}", flush=True)
        return "accept failed", 500

    print(f"[{call_id}] accepted", flush=True)
    threading.Thread(target=monitor, args=(call_id,), daemon=True).start()
    return "", 200


if __name__ == "__main__":
    print(f"listening on http://0.0.0.0:{PORT}  (model={MODEL}, voice={VOICE})")
    app.run(host="0.0.0.0", port=PORT)
