"""SQLite storage for tasks, reminders, preferences, chat history and processed message ids."""
import json
import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path

DB_PATH = Path(__file__).with_name("assistant.db")
_lock = threading.Lock()


def _conn():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with _lock, _conn() as c:
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user TEXT NOT NULL,
                title TEXT NOT NULL,
                due TEXT,
                notes TEXT,
                done INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                done_at TEXT
            );
            CREATE TABLE IF NOT EXISTS reminders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user TEXT NOT NULL,
                task_id INTEGER NOT NULL,
                remind_at TEXT NOT NULL,
                minutes_before INTEGER,      -- NULL for one-off reminders (e.g. snooze)
                sent INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS prefs (
                user TEXT PRIMARY KEY,
                default_reminders TEXT       -- JSON list of minutes before, e.g. [30, 20, 10]
            );
            CREATE TABLE IF NOT EXISTS history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS seen_messages (
                msg_id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL
            );
            """
        )
        # Migration: reminders can be a WhatsApp message or a phone call
        cols = [r["name"] for r in c.execute("PRAGMA table_info(reminders)")]
        if "channel" not in cols:
            c.execute("ALTER TABLE reminders ADD COLUMN channel TEXT NOT NULL DEFAULT 'message'")
        # Migration: remember which task the user was last reminded about ("done" / "snooze" replies)
        pcols = [r["name"] for r in c.execute("PRAGMA table_info(prefs)")]
        if "last_task_id" not in pcols:
            c.execute("ALTER TABLE prefs ADD COLUMN last_task_id INTEGER")
            c.execute("ALTER TABLE prefs ADD COLUMN last_reminded_at TEXT")
        # Migration: waiting for the user to type a custom reminder time
        if "pending_time_task" not in pcols:
            c.execute("ALTER TABLE prefs ADD COLUMN pending_time_task INTEGER")
            c.execute("ALTER TABLE prefs ADD COLUMN pending_time_at TEXT")
        # Migration: tasks imported from Google Calendar / Gmail carry a source id (e.g. "cal:<event id>")
        tcols = [r["name"] for r in c.execute("PRAGMA table_info(tasks)")]
        if "source_id" not in tcols:
            c.execute("ALTER TABLE tasks ADD COLUMN source_id TEXT")
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS processed_emails (
                msg_id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sync_state (
                key TEXT PRIMARY KEY,
                value TEXT
            );
            """
        )


def _now():
    return datetime.now().isoformat(timespec="seconds")


def parse_time(value):
    """Parse an ISO date/datetime; returns None for date-only or invalid values."""
    if not value or "T" not in value:
        return None
    try:
        return datetime.fromisoformat(value).replace(tzinfo=None)
    except ValueError:
        return None


# ---------- de-duplication (Meta retries webhooks) ----------
def mark_seen(msg_id: str) -> bool:
    """Return True if this message id is new, False if already handled."""
    with _lock, _conn() as c:
        try:
            c.execute("INSERT INTO seen_messages VALUES (?, ?)", (msg_id, _now()))
            return True
        except sqlite3.IntegrityError:
            return False


# ---------- tasks ----------
def add_task(user, title, due=None, notes=None):
    with _lock, _conn() as c:
        cur = c.execute(
            "INSERT INTO tasks (user, title, due, notes, created_at) VALUES (?,?,?,?,?)",
            (user, title, due, notes, _now()),
        )
        return cur.lastrowid


def get_task_by_source(user, source_id):
    with _lock, _conn() as c:
        r = c.execute("SELECT * FROM tasks WHERE source_id=? AND user=?", (source_id, user)).fetchone()
        return dict(r) if r else None


def set_source(task_id, source_id):
    with _lock, _conn() as c:
        c.execute("UPDATE tasks SET source_id=? WHERE id=?", (source_id, task_id))


def open_tasks_with_source_prefix(user, prefix):
    with _lock, _conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT * FROM tasks WHERE user=? AND done=0 AND source_id LIKE ?", (user, prefix + "%"))]


def get_task(user, task_id):
    with _lock, _conn() as c:
        r = c.execute("SELECT * FROM tasks WHERE id=? AND user=?", (task_id, user)).fetchone()
        return dict(r) if r else None


def list_tasks(user, include_done=False):
    q = "SELECT id, title, due, notes, done FROM tasks WHERE user=?"
    if not include_done:
        q += " AND done=0"
    q += " ORDER BY done, due IS NULL, due, id"
    with _lock, _conn() as c:
        tasks = [dict(r) for r in c.execute(q, (user,))]
        for t in tasks:
            t["reminders"] = [
                f"{r['remind_at']} ({r['channel']})"
                for r in c.execute(
                    "SELECT remind_at, channel FROM reminders WHERE task_id=? AND sent=0 ORDER BY remind_at",
                    (t["id"],),
                )
            ]
    return tasks


def set_done(user, task_id, done=True):
    with _lock, _conn() as c:
        cur = c.execute(
            "UPDATE tasks SET done=?, done_at=? WHERE id=? AND user=?",
            (1 if done else 0, _now() if done else None, task_id, user),
        )
        return cur.rowcount > 0


def update_task(user, task_id, title=None, due=None, notes=None):
    fields = {k: v for k, v in (("title", title), ("due", due), ("notes", notes)) if v is not None}
    if not fields:
        return False
    sets = ", ".join(f"{k}=?" for k in fields)
    with _lock, _conn() as c:
        cur = c.execute(
            f"UPDATE tasks SET {sets} WHERE id=? AND user=?",
            (*fields.values(), task_id, user),
        )
        ok = cur.rowcount > 0
    if ok and due is not None:
        _reschedule_relative(user, task_id)
    return ok


def delete_task(user, task_id):
    with _lock, _conn() as c:
        r = c.execute("SELECT source_id FROM tasks WHERE id=? AND user=?", (task_id, user)).fetchone()
        if r and r["source_id"]:  # remember it, so a calendar sync doesn't bring it back
            c.execute("INSERT OR IGNORE INTO sync_state VALUES (?, '1')", ("dismissed:" + r["source_id"],))
        c.execute("DELETE FROM reminders WHERE task_id=? AND user=?", (task_id, user))
        cur = c.execute("DELETE FROM tasks WHERE id=? AND user=?", (task_id, user))
        return cur.rowcount > 0


# ---------- reminders ----------
def set_reminders(user, task_id, minutes_before, channel="message"):
    """Replace the task's 'N minutes before due' reminders for one channel ('message' or 'call').
    Returns the times scheduled, or an error string."""
    task = get_task(user, task_id)
    if not task:
        return "task not found"
    due = parse_time(task["due"])
    if not due:
        return "task has no due time (only a date or nothing); set a time first"
    times = []
    with _lock, _conn() as c:
        c.execute(
            "DELETE FROM reminders WHERE task_id=? AND user=? AND sent=0 "
            "AND minutes_before IS NOT NULL AND channel=?",
            (task_id, user, channel),
        )
        for m in sorted({int(m) for m in minutes_before if int(m) >= 0}, reverse=True):
            at = due - timedelta(minutes=m)
            c.execute(
                "INSERT INTO reminders (user, task_id, remind_at, minutes_before, channel) VALUES (?,?,?,?,?)",
                (user, task_id, at.isoformat(timespec="minutes"), m, channel),
            )
            times.append(at.isoformat(timespec="minutes"))
    return times


def add_reminder_at(user, task_id, at_iso, channel="message"):
    """One-off reminder at an exact time (used for snoozing or 'remind me at 4pm')."""
    at = parse_time(at_iso)
    if not at:
        return "invalid time; use YYYY-MM-DDTHH:MM"
    if not get_task(user, task_id):
        return "task not found"
    with _lock, _conn() as c:
        c.execute(
            "INSERT INTO reminders (user, task_id, remind_at, minutes_before, channel) VALUES (?,?,?,NULL,?)",
            (user, task_id, at.isoformat(timespec="minutes"), channel),
        )
    return at.isoformat(timespec="minutes")


def clear_reminders(user, task_id):
    with _lock, _conn() as c:
        c.execute("DELETE FROM reminders WHERE task_id=? AND user=? AND sent=0", (task_id, user))


def _reschedule_relative(user, task_id):
    """After a due-time change, move the 'N minutes before' reminders to match."""
    by_channel = {}
    with _lock, _conn() as c:
        for r in c.execute(
            "SELECT DISTINCT minutes_before, channel FROM reminders WHERE task_id=? AND minutes_before IS NOT NULL",
            (task_id,),
        ):
            by_channel.setdefault(r["channel"], []).append(r["minutes_before"])
    for channel, mins in by_channel.items():
        set_reminders(user, task_id, mins, channel)


def pop_due_reminders(late_grace_minutes=15):
    """Return reminders that should fire now and mark them sent.
    Reminders missed by more than the grace period (e.g. the PC was off) are dropped."""
    now = datetime.now()
    out = []
    with _lock, _conn() as c:
        rows = c.execute(
            """SELECT r.id, r.user, r.task_id, r.remind_at, r.minutes_before, r.channel, t.title, t.due, t.done
               FROM reminders r JOIN tasks t ON t.id = r.task_id
               WHERE r.sent=0 AND r.remind_at <= ?""",
            (now.isoformat(timespec="minutes"),),
        ).fetchall()
        for r in rows:
            # Claim atomically, so a second running copy of the app can't send it twice
            if c.execute("UPDATE reminders SET sent=1 WHERE id=? AND sent=0", (r["id"],)).rowcount == 0:
                continue
            late = now - datetime.fromisoformat(r["remind_at"])
            if r["done"] or late > timedelta(minutes=late_grace_minutes):
                continue
            out.append(dict(r))
    return out


# ---------- preferences ----------
def get_default_reminders(user):
    """Returns {"message": [...], "call": [...]} or None."""
    with _lock, _conn() as c:
        r = c.execute("SELECT default_reminders FROM prefs WHERE user=?", (user,)).fetchone()
    if not r or not r["default_reminders"]:
        return None
    val = json.loads(r["default_reminders"])
    return {"message": val, "call": []} if isinstance(val, list) else val


def set_default_reminders(user, message_minutes_before, call_minutes_before=None):
    def clean(ms):
        return sorted({int(m) for m in ms or []}, reverse=True)

    prefs = {"message": clean(message_minutes_before), "call": clean(call_minutes_before)}
    val = json.dumps(prefs) if prefs["message"] or prefs["call"] else None
    with _lock, _conn() as c:
        c.execute(
            "INSERT INTO prefs (user, default_reminders) VALUES (?,?) "
            "ON CONFLICT(user) DO UPDATE SET default_reminders=excluded.default_reminders",
            (user, val),
        )


def set_last_reminded(user, task_id):
    with _lock, _conn() as c:
        c.execute(
            "INSERT INTO prefs (user, last_task_id, last_reminded_at) VALUES (?,?,?) "
            "ON CONFLICT(user) DO UPDATE SET last_task_id=excluded.last_task_id, "
            "last_reminded_at=excluded.last_reminded_at",
            (user, task_id, _now()),
        )


def get_last_reminded(user, max_age_hours=6):
    """The task the user was last reminded about, if that was recent and it's still open."""
    with _lock, _conn() as c:
        r = c.execute("SELECT last_task_id, last_reminded_at FROM prefs WHERE user=?", (user,)).fetchone()
    if not r or not r["last_task_id"] or not r["last_reminded_at"]:
        return None
    if datetime.now() - datetime.fromisoformat(r["last_reminded_at"]) > timedelta(hours=max_age_hours):
        return None
    task = get_task(user, r["last_task_id"])
    return task if task and not task["done"] else None


def set_pending_time(user, task_id):
    """Remember that the user picked 'my own time' and we're waiting for them to type it (None clears)."""
    with _lock, _conn() as c:
        c.execute(
            "INSERT INTO prefs (user, pending_time_task, pending_time_at) VALUES (?,?,?) "
            "ON CONFLICT(user) DO UPDATE SET pending_time_task=excluded.pending_time_task, "
            "pending_time_at=excluded.pending_time_at",
            (user, task_id, _now() if task_id else None),
        )


def get_pending_time(user, max_age_minutes=30):
    with _lock, _conn() as c:
        r = c.execute("SELECT pending_time_task, pending_time_at FROM prefs WHERE user=?", (user,)).fetchone()
    if not r or not r["pending_time_task"] or not r["pending_time_at"]:
        return None
    if datetime.now() - datetime.fromisoformat(r["pending_time_at"]) > timedelta(minutes=max_age_minutes):
        return None
    task = get_task(user, r["pending_time_task"])
    return task if task and not task["done"] else None


def has_pending_reminders(task_id):
    with _lock, _conn() as c:
        return c.execute("SELECT 1 FROM reminders WHERE task_id=? AND sent=0", (task_id,)).fetchone() is not None


# ---------- Google sync bookkeeping ----------
def email_is_new(msg_id):
    """Mark a Gmail message as processed; True the first time only."""
    with _lock, _conn() as c:
        try:
            c.execute("INSERT INTO processed_emails VALUES (?, ?)", (msg_id, _now()))
            return True
        except sqlite3.IntegrityError:
            return False


def forget_email(msg_id):
    with _lock, _conn() as c:
        c.execute("DELETE FROM processed_emails WHERE msg_id=?", (msg_id,))


def get_state(key, default=None):
    with _lock, _conn() as c:
        r = c.execute("SELECT value FROM sync_state WHERE key=?", (key,)).fetchone()
    return r["value"] if r else default


def set_state(key, value):
    with _lock, _conn() as c:
        c.execute(
            "INSERT INTO sync_state VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )


# ---------- chat history ----------
def add_history(user, role, content):
    with _lock, _conn() as c:
        c.execute(
            "INSERT INTO history (user, role, content, created_at) VALUES (?,?,?,?)",
            (user, role, content, _now()),
        )


def recent_history(user, limit=20):
    with _lock, _conn() as c:
        rows = c.execute(
            "SELECT role, content FROM history WHERE user=? ORDER BY id DESC LIMIT ?",
            (user, limit),
        ).fetchall()
    msgs = [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]
    # The conversation must start with a user turn
    while msgs and msgs[0]["role"] != "user":
        msgs.pop(0)
    return msgs


def clear_history(user):
    with _lock, _conn() as c:
        c.execute("DELETE FROM history WHERE user=?", (user,))


def to_json(obj):
    return json.dumps(obj, ensure_ascii=False)
