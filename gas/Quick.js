/** Free fast path: answers simple messages and button taps without calling Claude. */
const THANKS_RE = /^(thanks?|thank you|thank u|thx|ty|tq|dhanyavad|shukriya|👍|🙏|👌|❤️)[\s!.]*$/u;
const LIST_RE = /^(list|my list|tasks|my tasks|todo|to-?do|to do list|show (me )?(my )?(tasks|list)|what'?s on my list|whats on my list|what is on my list)[\s?!.]*$/;
const DONE_RE = /^(done|completed|finished|ho gaya|hogaya|ho gya|kar liya)(\s+#?(\d+))?[\s!.]*$/;
const SNOOZE_RE = /^snooze(\s+(\d+))?\s*(m|min|mins|minute|minutes)?[\s!.]*$/;
const HELP_RE = /^(help|\?|menu)[\s!.]*$/;
const USAGE_RE = /^(usage|credits?|spend|spending|cost|budget|balance)[\s?!.]*$/;
const CLOCK_RE = /^(?:at\s+)?(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?$/;

const HELP_TEXT = "Here's what I can do:\n" +
  '- Add tasks: _"meeting tomorrow 5pm"_\n' +
  '- Reminders: _"remind me 30 and 10 min before"_ or _"call me 10 min before"_\n' +
  '- See your list: _"list"_\n' +
  '- Finish a task: _"done"_ (after a reminder) or _"done 3"_\n' +
  '- Snooze a reminder: _"snooze 10"_\n' +
  '- See AI spending: _"usage"_\n' +
  "Just chat normally, I'll figure out the rest.";

function formatList() {
  const tasks = listTasks(false);
  if (!tasks.length) return 'Your list is empty 🎉';
  const now = new Date();
  const lines = tasks.map(function (t) {
    let due = parseTime(t.due);
    if (!due && t.due) { due = parseDate_(t.due); if (due) due = new Date(due.getTime() + 86400000); }
    const overdue = !!due && due < now;
    const line = t.id + '. *' + t.title + '*' + (t.due ? ' · ' + fmt(t.due) : '') +
      (t.reminders.length ? ' 🔔' : '') + (overdue ? ' ⚠️ overdue' : '');
    return [overdue ? 0 : 1, line];
  });
  lines.sort(function (a, b) { return a[0] - b[0]; });
  return '📝 Your tasks:\n' + lines.map(function (l) { return l[1]; }).join('\n');
}

// ---------- reminder menu (sent by the app, tapped for free) ----------
const MENU_OPTIONS = [
  ['m30', '30 min before', 'WhatsApp message'],
  ['m10', '10 min before', 'WhatsApp message'],
  ['m5', '5 min before', 'WhatsApp message'],
  ['m30.10.5', '30, 10 & 5 min before', 'Three WhatsApp messages'],
  ['m0', 'At the time', "WhatsApp message when it's due"],
  ['c10', '📞 Call 10 min before', 'Phone call + WhatsApp message'],
  ['custom', '🕒 Pick my own time', 'Type a time, e.g. 4:45 pm'],
  ['none', 'No reminder', ''],
];

function reminderMenu(task, callsEnabled) {
  const rows = MENU_OPTIONS.filter(function (o) { return callsEnabled || o[0].charAt(0) !== 'c'; })
    .map(function (o) {
      const row = { id: 'remset:' + task.id + ':' + o[0], title: o[1] };
      if (o[2]) row.description = o[2];
      return row;
    });
  return {
    type: 'list',
    body: { text: '🔔 When should I remind you about *' + task.title + '* (' + fmt(task.due) + ')?' },
    action: { button: 'Choose reminder', sections: [{ title: 'Remind me', rows: rows }] },
  };
}

function applyMenuChoice_(task, code) {
  if (!parseTime(task.due)) return '*' + task.title + "* has no time set, so I can't schedule a reminder. Tell me the time first.";
  if (code === 'none') { clearReminders(task.id); return '👍 No reminder for *' + task.title + '*.'; }
  if (code === 'custom') {
    setPendingTime(task.id);
    return '🕒 What time should I remind you about *' + task.title + '*? e.g. _4:45 pm_ or _16:45_';
  }
  const ch = code.charAt(0) === 'c' ? 'call' : 'message';
  const minutes = code.slice(1).split('.').filter(function (m) { return /^\d+$/.test(m); }).map(Number);
  clearReminders(task.id);
  const times = setReminders(task.id, minutes, ch);
  const upcoming = (typeof times === 'string' ? [] : times).filter(function (t) { return parseTime(t) > new Date(); });
  if (!upcoming.length) return '⚠️ That time has already passed for *' + task.title + '*. Pick a shorter one or type a time.';
  return '🔔 Done! I\'ll ' + (ch === 'call' ? 'call you' : 'remind you') + ' at ' +
    upcoming.map(fmtClock_).join(', ') + ' for *' + task.title + '*.';
}

/** "4:45 pm", "16:45", "4pm" -> Date on the task's day (before its due time when ambiguous). */
function parseClock_(msg, task) {
  const m = CLOCK_RE.exec(msg);
  if (!m || (m[2] == null && m[3] == null)) return null; // a bare number is too ambiguous
  let h = parseInt(m[1], 10);
  const mins = parseInt(m[2] || '0', 10);
  const ampm = (m[3] || '').replace(/\./g, '');
  if (mins > 59 || h > 23 || (ampm && (h < 1 || h > 12))) return null;
  const due = parseTime(task.due) || new Date();
  const day = Utilities.formatDate(due, TZ, 'yyyy-MM-dd');
  const at = function (hh) { return parseTime(day + 'T' + ('0' + hh).slice(-2) + ':' + ('0' + mins).slice(-2)); };
  let candidates;
  if (ampm) {
    h = (h % 12) + (ampm === 'pm' ? 12 : 0);
    candidates = [at(h)];
  } else {
    candidates = [at(h)];
    if (h < 12) candidates.push(at(h + 12));
  }
  const now = new Date();
  const good = candidates.filter(function (c) { return now < c && c <= due; });
  const pick = good.length ? good : candidates;
  return pick.reduce(function (a, b) { return a > b ? a : b; });
}

function done_(task) {
  setDone(task.id, true);
  return '✅ Marked *' + task.title + '* as done. Nice work!';
}

function snooze_(task, minutes) {
  const at = fmtIso_(new Date(Date.now() + minutes * 60000));
  addReminderAt(task.id, at, 'message');
  return "😴 Snoozed. I'll remind you about *" + task.title + '* again at ' + fmt(at) + '.';
}

/** A reply string if this message can be handled without Claude, else null. */
function tryQuickReply(text, buttonId) {
  if (buttonId && buttonId.indexOf('remset:') === 0) {
    const p = buttonId.split(':');
    const task = /^\d+$/.test(p[1] || '') ? getTask(Number(p[1])) : null;
    if (!task || task.done) return 'That task is already done or no longer exists.';
    return applyMenuChoice_(task, p[2] || '');
  }

  const pending = getPendingTime();
  if (pending && !buttonId) {
    const at = parseClock_(String(text || '').trim().toLowerCase(), pending);
    if (at) {
      setPendingTime(null);
      if (at <= new Date()) return '⚠️ ' + fmt(at) + ' has already passed. Send another time.';
      addReminderAt(pending.id, fmtIso_(at), 'message');
      return "🔔 Got it! I'll remind you at " + fmt(at) + ' for *' + pending.title + '*.';
    }
  }

  if (buttonId && buttonId.indexOf('rem:') === 0) {
    const parts = buttonId.split(':');
    const task = /^\d+$/.test(parts[2] || '') ? getTask(Number(parts[2])) : null;
    if (!task) return 'That task no longer exists.';
    if (parts[1] === 'done') return task.done ? '*' + task.title + '* was already done ✅' : done_(task);
    if (parts[1] === 'snooze') return snooze_(task, /^\d+$/.test(parts[3] || '') ? Number(parts[3]) : 10);
  }

  const msg = String(text || '').trim().toLowerCase();
  if (THANKS_RE.test(msg)) return '😊 Anytime!';
  if (HELP_RE.test(msg)) return HELP_TEXT;
  if (LIST_RE.test(msg)) return formatList();
  if (USAGE_RE.test(msg)) return usageText();

  let m = DONE_RE.exec(msg);
  if (m) {
    if (m[3]) {
      const task = getTask(Number(m[3]));
      return task ? done_(task) : "I couldn't find task " + m[3] + '. Send _list_ to see your tasks.';
    }
    const last = getLastReminded();
    return last ? done_(last) : null; // no recent reminder: let Claude work out which task
  }
  m = SNOOZE_RE.exec(msg);
  if (m) {
    const last = getLastReminded();
    return last ? snooze_(last, Number(m[2] || 10)) : null;
  }
  return null;
}
