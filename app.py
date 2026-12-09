import os
import threading
import time
from datetime import datetime
from urllib.parse import urlencode
from xml.sax.saxutils import escape

import requests
from dotenv import load_dotenv
from flask import Flask, request

load_dotenv()

import assistant  # noqa: E402  (needs env loaded first)
import google_sync  # noqa: E402
import quick  # noqa: E402
import store  # noqa: E402

app = Flask(__name__)

VERIFY_TOKEN = os.environ["VERIFY_TOKEN"]
WHATSAPP_TOKEN = os.environ["WHATSAPP_TOKEN"]
PHONE_NUMBER_ID = os.environ["PHONE_NUMBER_ID"]
GRAPH_URL = f"https://graph.facebook.com/v25.0/{PHONE_NUMBER_ID}/messages"
# Approved message template used for reminders when the 24-hour chat window is closed
REMINDER_TEMPLATE = os.environ.get("REMINDER_TEMPLATE", "task_reminder")

# Comma-separated WhatsApp numbers (country code, digits only) allowed to use the bot.
# Empty = anyone who messages the number (not recommended: every message costs API usage).
ALLOWED_NUMBERS = {n.strip() for n in os.environ.get("ALLOWED_NUMBERS", "").split(",") if n.strip()}

# Phone-call reminders (optional): Twilio account details
TWILIO_SID = os.environ.get("TWILIO_ACCOUNT_SID", "")
TWILIO_TOKEN = os.environ.get("TWILIO_AUTH_TOKEN", "")
TWILIO_FROM = os.environ.get("TWILIO_FROM_NUMBER", "")
CALL_VOICE = os.environ.get("CALL_VOICE", "Polly.Aditi")  # Indian English voice
# Public address of this app (your ngrok URL); Twilio fetches the call script from it
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")

store.init_db()


# ---------------- WhatsApp sending ----------------
def _post(payload):
    r = requests.post(
        GRAPH_URL,
        headers={"Authorization": f"Bearer {WHATSAPP_TOKEN}"},
        json={"messaging_product": "whatsapp", **payload},
        timeout=15,
    )
    if r.status_code >= 300:
        print("send failed:", r.status_code, r.text)
    return r


def send_text(to, body):
    """Send text (split at WhatsApp's 4096-char limit). Returns the last response."""
    r = None
    for i in range(0, len(body), 4000):
        r = _post({"to": to, "type": "text", "text": {"body": body[i : i + 4000]}})
    return r


def send_reply(to, body, buttons=None):
    """Send a reply, with tap-able buttons when given (falls back to plain text)."""
    if buttons and len(body) <= 1024:
        r = _post({
            "to": to,
            "type": "interactive",
            "interactive": {
                "type": "button",
                "body": {"text": body},
                "action": {"buttons": [
                    {"type": "reply", "reply": {"id": f"opt{i}", "title": b}}
                    for i, b in enumerate(buttons)
                ]},
            },
        })
        if r.status_code < 300:
            return
    send_text(to, body)


def show_typing(message_id):
    """Mark the user's message as read and show 'typing…' while Claude thinks."""
    _post({"status": "read", "message_id": message_id, "typing_indicator": {"type": "text"}})


def _closed_window(resp):
    """True if WhatsApp refused a free-form message because the 24-hour window is closed."""
    try:
        return resp is not None and resp.json()["error"]["code"] == 131047
    except Exception:
        return False


# ---------------- incoming messages ----------------
def handle_message(msg):
    sender = msg["from"]
    try:
        text, button_id = None, None
        if msg["type"] == "text":
            text = msg["text"]["body"]
        elif msg["type"] == "interactive":  # user tapped one of our buttons
            inter = msg["interactive"]
            choice = inter.get("button_reply") or inter.get("list_reply") or {}
            text, button_id = choice.get("title"), choice.get("id")
        elif msg["type"] == "button":  # tapped a button on a template message
            text = msg["button"]["text"]

        if text is None:
            if msg["type"] == "audio":
                send_text(sender, "Got your voice note. Voice notes aren't supported yet, please type it for now.")
            else:
                send_text(sender, "I can only handle text messages for now.")
            return

        show_typing(msg["id"])
        reply, buttons, menu_tasks = assistant.reply_to(sender, text, button_id)
        send_reply(sender, reply, buttons)
        for task_id in menu_tasks:
            send_reminder_menu(sender, task_id)
    except Exception as e:  # never let a background thread die silently
        print("error handling message:", repr(e))
        send_text(sender, "⚠️ Something went wrong on my side. Please try again.")


def send_reminder_menu(to, task_id):
    """Send the tap-to-pick reminder menu for a timed task (choices are handled without Claude)."""
    task = store.get_task(to, task_id)
    if not task:
        return
    calls = bool(TWILIO_SID and TWILIO_TOKEN and TWILIO_FROM and PUBLIC_URL)
    r = _post({"to": to, "type": "interactive", "interactive": quick.reminder_menu(task, calls)})
    if r.status_code < 300:
        assistant.log_reminder(to, f"(Sent a reminder menu for '{task['title']}': 30/10/5 min before, "
                                   "at the time, call, own time, or none.)")


def send_notice(to, body, menu_task_id=None):
    """Proactive message (calendar/email finds). Uses the template if the 24h window is closed."""
    resp = send_text(to, body)
    if _closed_window(resp):
        task = store.get_task(to, menu_task_id) if menu_task_id else None
        _post({
            "to": to,
            "type": "template",
            "template": {
                "name": REMINDER_TEMPLATE,
                "language": {"code": "en_US"},
                "components": [{"type": "body", "parameters": [
                    {"type": "text", "text": (task["title"] if task else body.splitlines()[0])[:200]},
                    {"type": "text", "text": _fmt_time(task["due"]) if task and task["due"] else "see WhatsApp"},
                ]}],
            },
        })
        return
    assistant.log_reminder(to, body)
    if menu_task_id:
        send_reminder_menu(to, menu_task_id)


# ---------------- reminders ----------------
def _fmt_time(iso):
    t = store.parse_time(iso)
    return t.strftime("%a %d %b, %I:%M %p").replace(" 0", " ") if t else iso


def _spoken_lead(r):
    m = r["minutes_before"]
    if m is None:
        return f"is at {_fmt_time(r['due'])}" if store.parse_time(r["due"]) else "needs your attention"
    if m == 0:
        return "is due right now"
    if m < 60:
        return f"is due in {m} minutes"
    h, mm = divmod(m, 60)
    return f"is due in {h} hour{'s' if h > 1 else ''}" + (f" and {mm} minutes" if mm else "")


def place_call(r):
    """Phone the user and read out the reminder. Returns True if the call was placed."""
    if not (TWILIO_SID and TWILIO_TOKEN and TWILIO_FROM and PUBLIC_URL):
        print("call reminder skipped: Twilio / PUBLIC_URL not configured in .env")
        return False
    from twilio.rest import Client

    line = f"Hi, this is your assistant. {r['title']} {_spoken_lead(r)}."
    try:
        # Twilio fetches what to say from our /voice page (trial accounts can't send inline TwiML)
        call = Client(TWILIO_SID, TWILIO_TOKEN).calls.create(
            to="+" + r["user"].lstrip("+"),
            from_=TWILIO_FROM,
            url=f"{PUBLIC_URL}/voice?{urlencode({'say': line})}",
        )
        print("call placed:", call.sid)
        return True
    except Exception as e:
        print("call failed:", repr(e))
        return False


def send_reminder(r):
    if r.get("channel") == "call":
        called = place_call(r)
        # Always follow up on WhatsApp too, so a missed call isn't a missed reminder
        r = {**r, "_prefix": "📞 Called you: " if called else ""}
    due = store.parse_time(r["due"])
    if r["minutes_before"]:
        lead = f"in {r['minutes_before']} min" if r["minutes_before"] < 60 else (
            f"in {r['minutes_before'] // 60} h {r['minutes_before'] % 60} min".replace(" 0 min", ""))
        body = f"⏰ *{r['title']}* {lead} (at {_fmt_time(r['due'])})"
    elif due and due > datetime.now():
        body = f"⏰ Reminder: *{r['title']}* (at {_fmt_time(r['due'])})"
    else:
        body = f"⏰ Reminder: *{r['title']}*"
    if r["minutes_before"] == 0:
        body = f"⏰ It's time: *{r['title']}*"
    body = r.get("_prefix", "") + body

    # Tap-able Done / Snooze buttons; taps are handled for free without calling Claude
    tid = r["task_id"]
    resp = _post({
        "to": r["user"],
        "type": "interactive",
        "interactive": {
            "type": "button",
            "body": {"text": body[:1024]},
            "action": {"buttons": [
                {"type": "reply", "reply": {"id": f"rem:done:{tid}", "title": "✅ Done"}},
                {"type": "reply", "reply": {"id": f"rem:snooze:{tid}:10", "title": "😴 Snooze 10 min"}},
            ]},
        },
    })
    if resp.status_code >= 300 and not _closed_window(resp):
        resp = send_text(r["user"], body + "\nReply _done_ or _snooze 10_.")
    if _closed_window(resp):
        # Outside the 24h window WhatsApp only allows approved templates
        resp = _post({
            "to": r["user"],
            "type": "template",
            "template": {
                "name": REMINDER_TEMPLATE,
                "language": {"code": "en_US"},
                "components": [{
                    "type": "body",
                    "parameters": [
                        {"type": "text", "text": r["title"][:200]},
                        {"type": "text", "text": _fmt_time(r["due"]) if due else "now"},
                    ],
                }],
            },
        })
        if resp.status_code >= 300:
            print("reminder could not be delivered (template missing or not approved yet)")
            return
    store.set_last_reminded(r["user"], tid)  # so a plain "done" / "snooze 10" reply knows the task
    assistant.log_reminder(r["user"], body)


def reminder_loop():
    while True:
        try:
            for r in store.pop_due_reminders():
                send_reminder(r)
        except Exception as e:
            print("reminder loop error:", repr(e))
        time.sleep(20)


# ---------------- call script for Twilio ----------------
@app.route("/voice", methods=["GET", "POST"])
def voice():
    line = escape((request.values.get("say") or "This is your assistant with a reminder.")[:500])
    v = escape(CALL_VOICE, {'"': "&quot;"})
    twiml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<Response><Pause length="1"/><Say voice="{v}">{line}</Say>'
        f'<Pause length="1"/><Say voice="{v}">Again: {line} Goodbye.</Say></Response>'
    )
    return twiml, 200, {"Content-Type": "text/xml"}


# ---------------- status page ----------------
@app.get("/")
def status():
    # Shows only setup status, never tasks: this page is also reachable through the public ngrok URL
    def row(label, ok, hint):
        mark = "✅" if ok else "❌"
        return f"<tr><td>{mark}</td><td>{label}</td><td style='color:#666'>{'' if ok else hint}</td></tr>"

    rows = "".join([
        row("WhatsApp", bool(WHATSAPP_TOKEN and PHONE_NUMBER_ID), "Set WHATSAPP_TOKEN and PHONE_NUMBER_ID in .env"),
        row("Claude", bool(os.environ.get("ANTHROPIC_API_KEY")), "Set ANTHROPIC_API_KEY in .env"),
        row("Only answers your number", bool(ALLOWED_NUMBERS), "Set ALLOWED_NUMBERS in .env"),
        row("Phone-call reminders", bool(TWILIO_SID and TWILIO_TOKEN and TWILIO_FROM and PUBLIC_URL),
            "Add TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, TWILIO_FROM_NUMBER, PUBLIC_URL to .env"),
        row("Google Calendar + Gmail", google_sync.is_connected(), "Run: python google_sync.py connect"),
    ])
    return (
        "<!doctype html><meta charset='utf-8'><title>Task assistant</title>"
        "<body style='font-family:system-ui;max-width:640px;margin:40px auto;padding:0 16px'>"
        "<h2>🤖 Task assistant is running</h2>"
        "<p>Message your WhatsApp test number to use it. Meta talks to this app at <code>/webhook</code>.</p>"
        f"<table cellpadding='6'>{rows}</table>"
        f"<p style='color:#666'>Reminder checker: {'running' if REMINDERS_RUNNING else 'not running'}</p>"
    )


@app.get("/privacy")
def privacy():
    return (
        "<!doctype html><meta charset='utf-8'><title>Task Assistant privacy</title>"
        "<body style='font-family:system-ui;max-width:640px;margin:40px auto;padding:0 16px'>"
        "<h2>Task Assistant privacy policy</h2>"
        "<p>Task Assistant is a personal tool used only by its owner. With the owner's permission it reads "
        "(read-only) their Google Calendar events and new Gmail messages to find deadlines and create reminders.</p>"
        "<p>Data is stored only on the owner's own computer. Parts of new emails are sent to Anthropic's Claude "
        "API to detect deadlines; nothing is sold or shared with anyone else. Calendar and Gmail data are never "
        "modified. Access can be removed at any time at myaccount.google.com/permissions.</p>"
    )


REMINDERS_RUNNING = False


# ---------------- webhook ----------------
@app.get("/webhook")
def verify():
    # Meta calls this when the webhook is saved
    if (
        request.args.get("hub.mode") == "subscribe"
        and request.args.get("hub.verify_token") == VERIFY_TOKEN
    ):
        return request.args.get("hub.challenge", ""), 200
    return "Forbidden", 403


@app.post("/webhook")
def incoming():
    data = request.get_json(silent=True) or {}
    for entry in data.get("entry", []):
        for change in entry.get("changes", []):
            for msg in change.get("value", {}).get("messages", []):
                if ALLOWED_NUMBERS and msg.get("from") not in ALLOWED_NUMBERS:
                    print("ignored message from non-allowed number")
                    continue
                if not store.mark_seen(msg["id"]):
                    continue  # Meta re-delivered a message we already handled
                # Reply in the background: Meta wants a fast 200, and Claude can take a few seconds
                threading.Thread(target=handle_message, args=(msg,), daemon=True).start()
    return "ok", 200


if __name__ == "__main__":
    threading.Thread(target=reminder_loop, daemon=True).start()
    REMINDERS_RUNNING = True
    print("Reminder checker running.")
    if google_sync.is_connected() and ALLOWED_NUMBERS:
        owner = sorted(ALLOWED_NUMBERS)[0]
        threading.Thread(target=google_sync.sync_loop, args=(owner, send_notice), daemon=True).start()
        print("Google Calendar + Gmail sync running.")
    app.run(port=5000)
