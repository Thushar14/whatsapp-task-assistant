"""Free fast path: answers simple messages and button taps without calling Claude.
Anything not matched here goes to Claude as usual."""
import re
from datetime import datetime, timedelta

import store

THANKS = re.compile(r"^(thanks?|thank you|thank u|thx|ty|tq|dhanyavad|shukriya|👍|🙏|👌|❤️)[\s!.]*$")
LIST = re.compile(
    r"^(list|my list|tasks|my tasks|todo|to-?do|to do list|show (me )?(my )?(tasks|list)|"
    r"what'?s on my list|whats on my list|what is on my list)[\s?!.]*$"
)
DONE = re.compile(r"^(done|completed|finished|ho gaya|hogaya|ho gya|kar liya)(\s+#?(\d+))?[\s!.]*$")
SNOOZE = re.compile(r"^snooze(\s+(\d+))?\s*(m|min|mins|minute|minutes)?[\s!.]*$")
HELP = re.compile(r"^(help|\?|menu)[\s!.]*$")

HELP_TEXT = (
    "Here's what I can do:\n"
    "- Add tasks: _\"meeting tomorrow 5pm\"_\n"
    "- Reminders: _\"remind me 30 and 10 min before\"_ or _\"call me 10 min before\"_\n"
    "- See your list: _\"list\"_\n"
    "- Finish a task: _\"done\"_ (after a reminder) or _\"done 3\"_\n"
    "- Snooze a reminder: _\"snooze 10\"_\n"
    "Just chat normally, I'll figure out the rest."
)


def _fmt(iso):
    t = store.parse_time(iso)
    if t:
        return t.strftime("%a %d %b, %I:%M %p").replace(" 0", " ")
    try:
        return datetime.fromisoformat(iso).strftime("%a %d %b").replace(" 0", " ")
    except (TypeError, ValueError):
        return iso or ""


def format_list(user):
    tasks = store.list_tasks(user)
    if not tasks:
        return "Your list is empty 🎉"
    now = datetime.now()
    lines = []
    for t in tasks:
        due = store.parse_time(t["due"]) or (
            datetime.fromisoformat(t["due"]) + timedelta(days=1) if t["due"] else None
        )
        overdue = due is not None and due < now
        when = f" · {_fmt(t['due'])}" if t["due"] else ""
        bell = " 🔔" if t["reminders"] else ""
        lines.append((0 if overdue else 1, f"{t['id']}. *{t['title']}*{when}{bell}" + (" ⚠️ overdue" if overdue else "")))
    lines.sort(key=lambda x: x[0])
    return "📝 Your tasks:\n" + "\n".join(line for _, line in lines)


# ---------- reminder menu (sent by the app, tapped for free) ----------
MENU_OPTIONS = [
    # (code, title <=24 chars, description)
    ("m30", "30 min before", "WhatsApp message"),
    ("m10", "10 min before", "WhatsApp message"),
    ("m5", "5 min before", "WhatsApp message"),
    ("m30.10.5", "30, 10 & 5 min before", "Three WhatsApp messages"),
    ("m0", "At the time", "WhatsApp message when it's due"),
    ("c10", "📞 Call 10 min before", "Phone call + WhatsApp message"),
    ("custom", "🕒 Pick my own time", "Type a time, e.g. 4:45 pm"),
    ("none", "No reminder", ""),
]


def reminder_menu(task, calls_enabled):
    """WhatsApp list-message payload offering reminder choices for a timed task."""
    rows = [
        {"id": f"remset:{task['id']}:{code}", "title": title, **({"description": desc} if desc else {})}
        for code, title, desc in MENU_OPTIONS
        if calls_enabled or not code.startswith("c")
    ]
    return {
        "type": "list",
        "body": {"text": f"🔔 When should I remind you about *{task['title']}* ({_fmt(task['due'])})?"},
        "action": {"button": "Choose reminder", "sections": [{"title": "Remind me", "rows": rows}]},
    }


def _apply_menu_choice(user, task, code):
    due = store.parse_time(task["due"])
    if not due:
        return f"*{task['title']}* has no time set, so I can't schedule a reminder. Tell me the time first."
    if code == "none":
        store.clear_reminders(user, task["id"])
        return f"👍 No reminder for *{task['title']}*."
    if code == "custom":
        store.set_pending_time(user, task["id"])
        return f"🕒 What time should I remind you about *{task['title']}*? e.g. _4:45 pm_ or _16:45_"
    channel = "call" if code.startswith("c") else "message"
    minutes = [int(m) for m in code[1:].split(".") if m.isdigit()]
    store.clear_reminders(user, task["id"])
    times = store.set_reminders(user, task["id"], minutes, channel)
    upcoming = [t for t in times if datetime.fromisoformat(t) > datetime.now()]
    if not upcoming:
        return f"⚠️ That time has already passed for *{task['title']}*. Pick a shorter one or type a time."
    how = "call you" if channel == "call" else "remind you"
    return f"🔔 Done! I'll {how} at {', '.join(_fmt(t).split(', ')[-1] for t in upcoming)} for *{task['title']}*."


TIME = re.compile(r"^(?:at\s+)?(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?$")


def _parse_clock(msg, task):
    """Parse '4:45 pm', '16:45', '4pm' into a datetime on the task's day (before its due time when ambiguous)."""
    m = TIME.match(msg)
    if not m or (m.group(2) is None and m.group(3) is None):
        return None  # a bare number like "4" is too ambiguous
    h, mins, ampm = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").replace(".", "")
    if mins > 59 or h > 23 or (ampm and not 1 <= h <= 12):
        return None
    due = store.parse_time(task["due"]) or datetime.now()
    if ampm:
        h = h % 12 + (12 if ampm == "pm" else 0)
        candidates = [due.replace(hour=h, minute=mins, second=0)]
    else:
        candidates = [due.replace(hour=h, minute=mins, second=0)]
        if h < 12:
            candidates.append(due.replace(hour=h + 12, minute=mins, second=0))
    # Prefer a time that's still ahead and not after the task itself
    good = [c for c in candidates if datetime.now() < c <= due]
    return max(good) if good else max(candidates)


def _done(user, task):
    store.set_done(user, task["id"], True)
    return f"✅ Marked *{task['title']}* as done. Nice work!"


def _snooze(user, task, minutes):
    at = (datetime.now() + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M")
    store.add_reminder_at(user, task["id"], at)
    return f"😴 Snoozed. I'll remind you about *{task['title']}* again at {_fmt(at)}."


def try_quick_reply(user, text, button_id=None):
    """Return a reply string if this message can be handled without Claude, else None."""
    # Reminder menu choice
    if button_id and button_id.startswith("remset:"):
        _, tid, code = (button_id.split(":") + ["", ""])[:3]
        task = store.get_task(user, int(tid)) if tid.isdigit() else None
        if not task or task["done"]:
            return "That task is already done or no longer exists."
        return _apply_menu_choice(user, task, code)

    # Waiting for a typed custom reminder time
    pending = store.get_pending_time(user)
    if pending and not button_id:
        at = _parse_clock((text or "").strip().lower(), pending)
        if at:
            store.set_pending_time(user, None)
            if at <= datetime.now():
                return f"⚠️ {_fmt(at.isoformat(timespec='minutes'))} has already passed. Send another time."
            store.add_reminder_at(user, pending["id"], at.isoformat(timespec="minutes"))
            return f"🔔 Got it! I'll remind you at {_fmt(at.isoformat(timespec='minutes'))} for *{pending['title']}*."

    # Buttons on reminder messages carry the task id, so they're always unambiguous
    if button_id and button_id.startswith("rem:"):
        parts = button_id.split(":")
        task = store.get_task(user, int(parts[2])) if len(parts) > 2 and parts[2].isdigit() else None
        if not task:
            return "That task no longer exists."
        if parts[1] == "done":
            return f"*{task['title']}* was already done ✅" if task["done"] else _done(user, task)
        if parts[1] == "snooze":
            return _snooze(user, task, int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 10)

    msg = (text or "").strip().lower()
    if THANKS.match(msg):
        return "😊 Anytime!"
    if HELP.match(msg):
        return HELP_TEXT
    if LIST.match(msg):
        return format_list(user)

    m = DONE.match(msg)
    if m:
        if m.group(3):  # "done 3"
            task = store.get_task(user, int(m.group(3)))
            if not task:
                return f"I couldn't find task {m.group(3)}. Send _list_ to see your tasks."
            return _done(user, task)
        task = store.get_last_reminded(user)
        return _done(user, task) if task else None  # no recent reminder: let Claude work out which task

    m = SNOOZE.match(msg)
    if m:
        task = store.get_last_reminded(user)
        return _snooze(user, task, int(m.group(2) or 10)) if task else None

    return None
