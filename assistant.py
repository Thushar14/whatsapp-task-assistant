"""Claude-powered task assistant: turns a WhatsApp message into a reply,
using tools that read and write the user's tasks and reminders."""
import os
from datetime import datetime
from typing import List, Optional

import anthropic
from anthropic import beta_tool

import quick
import store

HISTORY_MESSAGES = 8  # how many past chat messages Claude sees (tasks are always sent in full)

MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-5-5")

# $ per million tokens: (input, output, cache read). Cache writes cost 1.25x input.
PRICES = {
    "claude-sonnet-5-5": (2.00, 10.00, 0.10),
    "claude-opus-5-5": (4.00, 20.00, 0.20),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
}


class _Usage:
    """Adds up token usage across the requests of one message and prints an estimated cost."""

    def __init__(self):
        self.inp = self.out = self.read = self.write = self.requests = 0

    def add(self, u):
        self.requests += 1
        self.inp += u.input_tokens or 0
        self.out += u.output_tokens or 0
        self.read += u.cache_read_input_tokens or 0
        self.write += u.cache_creation_input_tokens or 0

    def log(self):
        p_in, p_out, p_read = PRICES.get(MODEL, PRICES["claude-sonnet-5-5"])
        cost = (self.inp * p_in + self.write * p_in * 1.25 + self.read * p_read + self.out * p_out) / 1e6
        print(f"[usage] {self.requests} requests | input {self.inp} | cache read {self.read} | "
              f"cache write {self.write} | output {self.out} | ~${cost:.4f}")

client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY from the environment

SYSTEM_PROMPT = """You are a friendly personal assistant the user chats with on WhatsApp. You manage their tasks
and reminders like a good human PA would: you pick up details from casual messages, ask for what's missing,
and confirm what you did.

Talking style
- Chat naturally and briefly, like a helpful friend texting back (usually 1-3 short lines). No preamble.
- Understand casual language, typos, short forms and Hinglish ("kal 5 baje", "tmrw", "remind me abt gym").
  Reply in the language the user writes in.
- Use WhatsApp formatting only: *bold*, _italic_, simple "1." or "-" lists. No Markdown headings or tables.
- Several tasks in one message is fine: handle all of them.

Gathering details (be an agent, not a form)
- When the user mentions something to do, save it right away with whatever you know, then ask only for
  what's genuinely missing and useful. Ask at most one short question per message, combining points
  if needed (e.g. "What time tomorrow? And should I remind you before?").
- A time matters for anything that happens at a specific moment (calls, meetings, appointments, pickups,
  medicine). For loose to-dos ("buy groceries") a day is enough; don't push for a time unless they want a reminder.
- Do NOT ask about reminders. When a task gets a time and the user didn't say what reminders they want,
  the app automatically sends a reminder menu (30 / 10 / 5 min before, at the time, a call, own time, none)
  right after your reply. Just confirm the task; don't mention the menu or offer reminder buttons yourself.
- When you ask some other question with a few clear answers, call offer_choices so the user can tap a button
  instead of typing, e.g. ["Morning", "Afternoon", "Evening"]. Still write the question itself in your reply text.
- Don't ask things you can reasonably infer, and never ask more than once about the same detail;
  if the user ignores a question, move on.

Dates and times
- Each message comes with the current local time. Convert anything relative ("tomorrow 5pm", "in 2 hours",
  "next Monday") to absolute ISO: YYYY-MM-DDTHH:MM for times, YYYY-MM-DD for date-only.
- When you show times to the user, use a friendly format like "Sat 5 Dec, 5:30 PM".

Reminders
- A reminder is either a WhatsApp *message* or a phone *call* (a voice reads out that the deadline is near;
  a WhatsApp message is sent alongside every call too, in case it's missed).
- Use set_reminders with minutes before, separately for messages and calls,
  e.g. message_minutes_before=[30, 20], call_minutes_before=[10].
  For "remind me at 4pm", "call me at 4pm" or snoozing ("remind me again in 10 min") use remind_at.
- Only set reminders when the user asks for them in words (e.g. "remind me 15 min before", "call me at 4").
- If the user says something like "always remind me 30 min before and call me 10 min before", save it with
  set_default_reminders. The app then applies those defaults to new timed tasks by itself.
- If the user replies to a reminder with "done", "snooze 10", "postpone to 7pm" etc., act on the task the
  reminder was about.

Task list
- Every message comes with the user's current open tasks (id, title, due, pending reminders).
  Use that directly; only call list_tasks when you need completed tasks.
- When listing, show number, title and due (overdue first, marked ⚠️ overdue). Keep it compact.
- "done with X" that matches exactly one open task -> complete it. If several match, ask which.
- Never claim you added, changed, completed or scheduled something unless the tool call succeeded.
- You can also chat, plan the user's day, or break a big task into steps when asked.
"""


class _Turn:
    """Per-message state the tools can write to (e.g. buttons to show with the reply)."""

    def __init__(self):
        self.buttons: Optional[List[str]] = None
        self.picker_tasks: List[int] = []  # timed tasks that need the reminder menu
        self.notes: List[str] = []  # short notes appended to the reply (e.g. defaults applied)


def _after_time_set(user: str, task_id: int, turn: _Turn):
    """A task now has a time but no reminders: apply saved defaults, or queue the reminder menu.
    Done in code, so choosing reminders costs no Claude credits."""
    task = store.get_task(user, task_id)
    if not task or not store.parse_time(task["due"]) or store.has_pending_reminders(task_id):
        return
    defaults = store.get_default_reminders(user)
    if defaults and (defaults["message"] or defaults["call"]):
        if defaults["message"]:
            store.set_reminders(user, task_id, defaults["message"], "message")
        if defaults["call"] and os.environ.get("TWILIO_ACCOUNT_SID"):
            store.set_reminders(user, task_id, defaults["call"], "call")
        turn.notes.append(f"🔔 Your usual reminders are set for *{task['title']}*.")
    elif task_id not in turn.picker_tasks:
        turn.picker_tasks.append(task_id)


def _build_tools(user: str, turn: _Turn):
    """Tools bound to one WhatsApp user, so each person only sees their own data."""

    @beta_tool
    def add_task(
        title: str,
        due: Optional[str] = None,
        notes: Optional[str] = None,
        remind_minutes_before: Optional[List[int]] = None,
        call_minutes_before: Optional[List[int]] = None,
    ) -> str:
        """Add a new task.

        Args:
            title: Short description of the task.
            due: Optional due date (YYYY-MM-DD) or date and time (YYYY-MM-DDTHH:MM).
            notes: Optional extra details.
            remind_minutes_before: Optional WhatsApp message reminders, minutes before the due time, e.g. [30, 20, 10]. Needs a due time.
            call_minutes_before: Optional phone-call reminders, minutes before the due time, e.g. [10]. Needs a due time.
        """
        task_id = store.add_task(user, title, due, notes)
        result = {"ok": True, "id": task_id}
        if remind_minutes_before:
            result["message_reminders"] = store.set_reminders(user, task_id, remind_minutes_before, "message")
        if call_minutes_before:
            result["call_reminders"] = store.set_reminders(user, task_id, call_minutes_before, "call")
        _after_time_set(user, task_id, turn)
        return store.to_json(result)

    @beta_tool
    def list_tasks(include_done: bool = False) -> str:
        """List the user's tasks with their pending reminder times. Open tasks only unless include_done is true.

        Args:
            include_done: Also include completed tasks.
        """
        return store.to_json(store.list_tasks(user, include_done))

    @beta_tool
    def complete_task(task_id: int) -> str:
        """Mark a task as done (its pending reminders stop).

        Args:
            task_id: The task's id number.
        """
        return store.to_json({"ok": store.set_done(user, task_id, True)})

    @beta_tool
    def reopen_task(task_id: int) -> str:
        """Mark a completed task as not done again.

        Args:
            task_id: The task's id number.
        """
        return store.to_json({"ok": store.set_done(user, task_id, False)})

    @beta_tool
    def update_task(
        task_id: int,
        title: Optional[str] = None,
        due: Optional[str] = None,
        notes: Optional[str] = None,
    ) -> str:
        """Change a task's title, due date/time or notes. Only the fields given change.
        'Minutes before' reminders automatically move with a new due time.

        Args:
            task_id: The task's id number.
            title: New title.
            due: New due date (YYYY-MM-DD) or date and time (YYYY-MM-DDTHH:MM).
            notes: New notes.
        """
        ok = store.update_task(user, task_id, title, due, notes)
        if ok and due:
            _after_time_set(user, task_id, turn)
        return store.to_json({"ok": ok})

    @beta_tool
    def delete_task(task_id: int) -> str:
        """Permanently delete a task and its reminders (use complete_task for finished tasks).

        Args:
            task_id: The task's id number.
        """
        return store.to_json({"ok": store.delete_task(user, task_id)})

    @beta_tool
    def set_reminders(
        task_id: int,
        message_minutes_before: List[int],
        call_minutes_before: Optional[List[int]] = None,
    ) -> str:
        """Set (replace) a task's reminders, as minutes before its due time. Empty lists remove them.
        The task must have a due time.

        Args:
            task_id: The task's id number.
            message_minutes_before: WhatsApp message reminders, e.g. [30, 20, 10]. 0 means at the due time.
            call_minutes_before: Phone-call reminders, e.g. [10]. Leave out or [] for no calls.
        """
        store.clear_reminders(user, task_id)
        out = {}
        for channel, mins in (("message", message_minutes_before), ("call", call_minutes_before or [])):
            if mins:
                result = store.set_reminders(user, task_id, mins, channel)
                if isinstance(result, str):
                    return store.to_json({"ok": False, "error": result})
                out[f"{channel}_reminders"] = result
        return store.to_json({"ok": True, **out})

    @beta_tool
    def remind_at(task_id: int, at: str, call: bool = False) -> str:
        """Add a one-off reminder at an exact time, e.g. for snoozing or "remind me at 4pm" / "call me at 4pm".

        Args:
            task_id: The task's id number.
            at: Reminder time as YYYY-MM-DDTHH:MM.
            call: True to phone the user instead of only messaging.
        """
        result = store.add_reminder_at(user, task_id, at, "call" if call else "message")
        ok = not result.startswith(("invalid", "task not"))
        return store.to_json({"ok": ok, "remind_at" if ok else "error": result})

    @beta_tool
    def set_default_reminders(
        message_minutes_before: List[int], call_minutes_before: Optional[List[int]] = None
    ) -> str:
        """Save the user's usual reminder preference, applied to new timed tasks. Empty lists clear it.

        Args:
            message_minutes_before: WhatsApp message reminders, e.g. [30, 20].
            call_minutes_before: Phone-call reminders, e.g. [10].
        """
        store.set_default_reminders(user, message_minutes_before, call_minutes_before)
        return store.to_json({"ok": True, "default_reminders": store.get_default_reminders(user)})

    @beta_tool
    def offer_choices(options: List[str]) -> str:
        """Show up to 3 tap-able reply buttons under your reply. Use when your question has a few clear answers.
        Write the question itself in your reply text. Each option must be 20 characters or fewer.

        Args:
            options: 2 or 3 short button labels, e.g. ["30, 20, 10 min", "Just 10 min", "No reminder"].
        """
        opts = [o.strip()[:20] for o in options if o and o.strip()][:3]
        if len(opts) < 2:
            return store.to_json({"ok": False, "error": "give 2 or 3 options"})
        turn.buttons = opts
        return store.to_json({"ok": True, "note": "Buttons will appear under your reply."})

    return [
        add_task, list_tasks, complete_task, reopen_task, update_task, delete_task,
        set_reminders, remind_at, set_default_reminders, offer_choices,
    ]


def _open_tasks_context(user, limit=40):
    lines = []
    for t in store.list_tasks(user)[:limit]:
        rem = f" | reminders: {', '.join(t['reminders'])}" if t["reminders"] else ""
        lines.append(f"#{t['id']} {t['title']} | due: {t['due'] or 'none'}{rem}")
    return "Open tasks:\n" + ("\n".join(lines) if lines else "(none)")


def reply_to(user: str, text: str, button_id: Optional[str] = None):
    """Run one conversational turn for `user`.
    Returns (reply_text, buttons_or_None, task_ids_needing_the_reminder_menu)."""
    if text.strip().lower() in {"/reset", "reset"}:
        store.clear_history(user)
        return "Conversation memory cleared. Your tasks are untouched.", None, []

    # Simple replies (list, done, snooze, thanks, reminder buttons) cost nothing: no Claude call
    quick_reply = quick.try_quick_reply(user, text, button_id)
    if quick_reply:
        print("[usage] answered without Claude: $0")
        store.add_history(user, "user", text)
        store.add_history(user, "assistant", quick_reply)
        return quick_reply, None, []

    now = datetime.now().astimezone().strftime("%A %d %B %Y, %H:%M (%Z)")
    defaults = store.get_default_reminders(user)
    context = f"[Current time: {now}"
    if defaults:
        context += (f" | User's default reminders: messages {defaults['message']} and "
                    f"calls {defaults['call']} min before")
    if not os.environ.get("TWILIO_ACCOUNT_SID"):
        context += " | Phone-call reminders are not set up yet: offer WhatsApp messages only"
    context += "]\n" + _open_tasks_context(user)
    messages = store.recent_history(user, limit=HISTORY_MESSAGES) + [
        {"role": "user", "content": f"{context}\n\nUser message:\n{text}"}
    ]

    turn = _Turn()
    try:
        runner = client.beta.messages.tool_runner(
            model=MODEL,
            max_tokens=16000,
            # Cache breakpoint 1: tools + system prompt (identical on every request)
            system=[{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}],
            # Cache breakpoint 2 (automatic): the growing conversation inside the tool loop
            cache_control={"type": "ephemeral"},
            output_config={"effort": "low"},  # chat-style work: fast and cheap
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",  # retry on a fallback model if a request is declined
            tools=_build_tools(user, turn),
            messages=messages,
            max_iterations=12,
        )
        final, usage = None, _Usage()
        for final in runner:
            usage.add(final.usage)
        usage.log()
    except anthropic.AuthenticationError:
        return "⚠️ My Claude API key is missing or invalid. Check ANTHROPIC_API_KEY in .env.", None, []
    except anthropic.RateLimitError:
        return "⚠️ I'm being rate limited right now. Please try again in a minute.", None, []
    except anthropic.APIStatusError as e:
        print("Claude API error:", e.status_code, e.message)
        return "⚠️ Something went wrong talking to Claude. Please try again.", None, []
    except anthropic.APIConnectionError:
        return "⚠️ I couldn't reach Claude (network problem). Please try again.", None, []

    if final.stop_reason == "refusal":
        reply = "Sorry, I can't help with that one."
        turn.buttons = None
    else:
        reply = "\n".join(b.text for b in final.content if b.type == "text").strip() or "Done."

    if turn.notes:
        reply += "\n" + "\n".join(turn.notes)
    # A task that got reminders from the user's own words in this turn doesn't need the menu
    pickers = [t for t in turn.picker_tasks if not store.has_pending_reminders(t)]
    if pickers:
        turn.buttons = None  # the reminder menu replaces any reply buttons

    # Store plain text only; tasks and reminders live in the database.
    store.add_history(user, "user", text)
    store.add_history(user, "assistant", reply)
    return reply, turn.buttons, pickers


def log_reminder(user: str, text: str):
    """Put a sent reminder into the chat history so replies like 'snooze 10' have context."""
    store.add_history(user, "assistant", text)
