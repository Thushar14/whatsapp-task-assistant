"""Writes gas/Config.js (settings from .env) and gas/Seed.js (open tasks from assistant.db) for Apps Script."""
import json
import sqlite3
from pathlib import Path

from dotenv import dotenv_values

HERE = Path(__file__).parent
env = dotenv_values(HERE / ".env")
keys = ["VERIFY_TOKEN", "WHATSAPP_TOKEN", "PHONE_NUMBER_ID", "ANTHROPIC_API_KEY", "ALLOWED_NUMBERS",
        "TWILIO_ACCOUNT_SID", "TWILIO_AUTH_TOKEN", "TWILIO_FROM_NUMBER", "CLAUDE_MODEL", "REMINDER_TEMPLATE",
        "CALL_VOICE", "GMAIL_FILTER", "MY_EMAIL", "WEB_APP_URL", "MONTHLY_BUDGET"]
cfg = {k: env.get(k) or "" for k in keys}
# Optional second (work) Google account, signed in with connect_work.py
if (HERE / "token_work.json").exists():
    tok = json.loads((HERE / "token_work.json").read_text())
    cfg.update(WORK_REFRESH_TOKEN=tok["refresh_token"], GOOGLE_CLIENT_ID=tok["client_id"],
               GOOGLE_CLIENT_SECRET=tok["client_secret"])
(HERE / "gas" / "Config.js").write_text(
    "/** Settings (private: this project is only in your own Google account). */\nconst CONFIG = "
    + json.dumps(cfg, indent=2) + ";\n", encoding="utf-8")

c = sqlite3.connect(HERE / "assistant.db")
c.row_factory = sqlite3.Row
tasks = []
for t in c.execute("SELECT * FROM tasks WHERE done=0"):
    rem = [{"at": r["remind_at"], "mb": r["minutes_before"], "ch": r["channel"], "sent": False}
           for r in c.execute("SELECT * FROM reminders WHERE task_id=? AND sent=0", (t["id"],))]
    tasks.append({"id": t["id"], "title": t["title"], "due": t["due"], "notes": t["notes"], "done": False,
                  "createdAt": t["created_at"], "doneAt": None, "source": None, "rem": rem})
max_id = c.execute("SELECT MAX(id) FROM tasks").fetchone()[0] or 0
prefs = c.execute("SELECT default_reminders FROM prefs LIMIT 1").fetchone()
defaults = json.loads(prefs[0]) if prefs and prefs[0] else None
if isinstance(defaults, list):
    defaults = {"message": defaults, "call": []}
hist = [{"role": r["role"], "content": r["content"][:1500]}
        for r in c.execute("SELECT role, content FROM history ORDER BY id DESC LIMIT 8")][::-1]
seed = {"tasks": tasks, "meta": {"nextId": max_id + 1, "defaults": defaults}, "hist": hist, "dismissed": []}
(HERE / "gas" / "Seed.js").write_text("/** Tasks copied from the PC version (used once by setup). */\nconst SEED = "
                                       + json.dumps(seed, ensure_ascii=False, indent=1) + ";\n", encoding="utf-8")
print(f"Config.js written; Seed.js has {len(tasks)} open tasks, next id {max_id + 1}, defaults {defaults}")
