/** Storage in Script Properties: one property per task (with its reminders), plus small shared records. */
const TZ = 'Asia/Kolkata';
const TZ_OFFSET = '+05:30';

let DB_ = null;
function db_() {
  if (!DB_) DB_ = PropertiesService.getScriptProperties().getProperties();
  return DB_;
}
function getJ_(k, d) {
  const v = db_()[k];
  return v ? JSON.parse(v) : d;
}
function setJ_(k, v) {
  const s = JSON.stringify(v);
  db_()[k] = s;
  PropertiesService.getScriptProperties().setProperty(k, s);
}
function del_(k) {
  delete db_()[k];
  PropertiesService.getScriptProperties().deleteProperty(k);
}

// ---------- time ----------
function fmtIso_(d) { return Utilities.formatDate(d, TZ, "yyyy-MM-dd'T'HH:mm"); }
function nowIso_() { return Utilities.formatDate(new Date(), TZ, "yyyy-MM-dd'T'HH:mm:ss"); }
function todayIso_() { return Utilities.formatDate(new Date(), TZ, 'yyyy-MM-dd'); }
/** "YYYY-MM-DDTHH:MM" (local) -> Date; null for date-only or invalid values. */
function parseTime(v) {
  const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(v || '');
  return m ? new Date(m[1] + '-' + m[2] + '-' + m[3] + 'T' + m[4] + ':' + m[5] + ':00' + TZ_OFFSET) : null;
}
function parseDate_(v) {
  const m = /^(\d{4}-\d{2}-\d{2})/.exec(v || '');
  return m ? new Date(m[1] + 'T00:00:00' + TZ_OFFSET) : null;
}
/** Friendly "Sat 5 Dec, 5:30 PM" (or "Sat 5 Dec" for a date). */
function fmt(v) {
  const t = v instanceof Date ? v : parseTime(v);
  if (t) return Utilities.formatDate(t, TZ, 'EEE d MMM, h:mm a');
  const d = parseDate_(v);
  return d ? Utilities.formatDate(d, TZ, 'EEE d MMM') : (v || '');
}
function fmtClock_(v) {
  const t = v instanceof Date ? v : parseTime(v);
  return t ? Utilities.formatDate(t, TZ, 'h:mm a') : String(v);
}

// ---------- shared records ----------
function meta_() { return getJ_('meta', { nextId: 1 }); }
function saveMeta_(m) { setJ_('meta', m); }

function markSeen(msgId) {
  const seen = getJ_('seen', []);
  if (seen.indexOf(msgId) >= 0) return false;
  seen.push(msgId);
  setJ_('seen', seen.slice(-150));
  return true;
}

// ---------- tasks ----------
function allTasks_() {
  return Object.keys(db_()).filter(function (k) { return k.indexOf('t:') === 0; })
    .map(function (k) { return JSON.parse(db_()[k]); });
}
function getTask(id) { return getJ_('t:' + id, null); }
function saveTask_(t) { setJ_('t:' + t.id, t); }

function addTask(title, due, notes, source) {
  const m = meta_();
  const id = m.nextId || 1;
  m.nextId = id + 1;
  saveMeta_(m);
  saveTask_({
    id: id, title: String(title || '').slice(0, 200), due: due || null, notes: notes || null,
    done: false, createdAt: nowIso_(), doneAt: null, source: source || null, rem: [],
  });
  return id;
}

function getTaskBySource(source) {
  return allTasks_().filter(function (t) { return t.source === source; })[0] || null;
}

function listTasks(includeDone) {
  const tasks = allTasks_().filter(function (t) { return includeDone || !t.done; });
  tasks.sort(function (a, b) {
    if (a.done !== b.done) return a.done ? 1 : -1;
    if (!a.due !== !b.due) return a.due ? -1 : 1;
    if (a.due !== b.due) return a.due < b.due ? -1 : 1;
    return a.id - b.id;
  });
  return tasks.map(function (t) {
    return {
      id: t.id, title: t.title, due: t.due, notes: t.notes, done: t.done,
      reminders: t.rem.filter(function (r) { return !r.sent; })
        .sort(function (a, b) { return a.at < b.at ? -1 : 1; })
        .map(function (r) { return r.at + ' (' + r.ch + ')'; }),
    };
  });
}

function setDone(id, done) {
  const t = getTask(id);
  if (!t) return false;
  t.done = !!done;
  t.doneAt = done ? nowIso_() : null;
  saveTask_(t);
  return true;
}

function updateTask(id, title, due, notes) {
  const t = getTask(id);
  if (!t) return false;
  if (title != null) t.title = String(title).slice(0, 200);
  if (notes != null) t.notes = notes;
  if (due != null) {
    t.due = due;
    // move "N minutes before" reminders with the new time
    const relative = t.rem.filter(function (r) { return !r.sent && r.mb != null; });
    t.rem = t.rem.filter(function (r) { return r.sent || r.mb == null; });
    const d = parseTime(due);
    if (d) relative.forEach(function (r) { r.at = fmtIso_(new Date(d.getTime() - r.mb * 60000)); t.rem.push(r); });
  }
  saveTask_(t);
  return true;
}

function deleteTask(id) {
  const t = getTask(id);
  if (!t) return false;
  if (t.source) { // remember it, so a calendar sync doesn't bring it back
    const dis = getJ_('dismissed', []);
    dis.push(t.source);
    setJ_('dismissed', dis.slice(-300));
  }
  del_('t:' + id);
  return true;
}
function isDismissed(source) { return getJ_('dismissed', []).indexOf(source) >= 0; }

// ---------- reminders ----------
/** Replace the task's "N minutes before" reminders for one channel. Returns times, or an error string. */
function setReminders(id, minutes, ch) {
  ch = ch || 'message';
  const t = getTask(id);
  if (!t) return 'task not found';
  const due = parseTime(t.due);
  if (!due) return 'task has no due time (only a date or nothing); set a time first';
  t.rem = t.rem.filter(function (r) { return r.sent || r.mb == null || r.ch !== ch; });
  const uniq = {};
  (minutes || []).forEach(function (m) { m = parseInt(m, 10); if (m >= 0) uniq[m] = true; });
  const times = [];
  Object.keys(uniq).map(Number).sort(function (a, b) { return b - a; }).forEach(function (m) {
    const at = fmtIso_(new Date(due.getTime() - m * 60000));
    t.rem.push({ at: at, mb: m, ch: ch, sent: false });
    times.push(at);
  });
  saveTask_(t);
  return times;
}

function addReminderAt(id, atIso, ch) {
  const at = parseTime(atIso);
  if (!at) return 'invalid time; use YYYY-MM-DDTHH:MM';
  const t = getTask(id);
  if (!t) return 'task not found';
  t.rem.push({ at: fmtIso_(at), mb: null, ch: ch || 'message', sent: false });
  saveTask_(t);
  return fmtIso_(at);
}

function clearReminders(id) {
  const t = getTask(id);
  if (!t) return;
  t.rem = t.rem.filter(function (r) { return r.sent; });
  saveTask_(t);
}

function hasPendingReminders(id) {
  const t = getTask(id);
  return !!t && t.rem.some(function (r) { return !r.sent; });
}

/** Reminders due now, marked as sent. Ones missed by more than the grace period are dropped. */
function popDueReminders(graceMinutes) {
  const now = new Date();
  const nowStr = fmtIso_(now);
  const out = [];
  allTasks_().forEach(function (t) {
    let changed = false;
    t.rem.forEach(function (r) {
      if (r.sent || r.at > nowStr) return;
      r.sent = true;
      changed = true;
      const late = (now - parseTime(r.at)) / 60000;
      if (!t.done && late <= (graceMinutes || 15)) {
        out.push({ task_id: t.id, title: t.title, due: t.due, minutes_before: r.mb, channel: r.ch });
      }
    });
    if (changed) {
      t.rem = t.rem.filter(function (r) { return !r.sent; }); // sent ones aren't needed any more
      saveTask_(t);
    }
  });
  return out;
}

// ---------- delivery retries ----------
// A reminder whose delivery failed waits here and is tried again after 1, 3, then 10 minutes.
const RETRY_DELAYS_MIN = [1, 3, 10];

/** Queue a failed reminder for another try. Returns false when it has used up its retries. */
function queueRetry_(r) {
  const tries = (r.tries || 0) + 1;
  if (tries > RETRY_DELAYS_MIN.length) return false;
  const q = getJ_('retry', []);
  const item = Object.assign({}, r, { tries: tries, next: Date.now() + RETRY_DELAYS_MIN[tries - 1] * 60000 });
  q.push(item);
  setJ_('retry', q.slice(-50));
  return true;
}

/** Take the queued reminders whose retry time has come. */
function popDueRetries_() {
  const q = getJ_('retry', []);
  if (!q.length) return [];
  const now = Date.now();
  const due = q.filter(function (r) { return r.next <= now; });
  if (due.length) setJ_('retry', q.filter(function (r) { return r.next > now; }));
  return due;
}

// ---------- preferences ----------
function getDefaultReminders() {
  const d = meta_().defaults;
  return d && ((d.message || []).length || (d.call || []).length) ? d : null;
}
function setDefaultReminders(message, call) {
  const clean = function (ms) {
    const u = {};
    (ms || []).forEach(function (m) { u[parseInt(m, 10)] = true; });
    return Object.keys(u).map(Number).filter(function (m) { return m >= 0; }).sort(function (a, b) { return b - a; });
  };
  const m = meta_();
  m.defaults = { message: clean(message), call: clean(call) };
  saveMeta_(m);
}
function setLastReminded(id) { const m = meta_(); m.lastTask = id; m.lastAt = Date.now(); saveMeta_(m); }
function getLastReminded() {
  const m = meta_();
  if (!m.lastTask || Date.now() - (m.lastAt || 0) > 6 * 3600000) return null;
  const t = getTask(m.lastTask);
  return t && !t.done ? t : null;
}
function setPendingTime(id) { const m = meta_(); m.pendingTask = id || null; m.pendingAt = id ? Date.now() : null; saveMeta_(m); }
function getPendingTime() {
  const m = meta_();
  if (!m.pendingTask || Date.now() - (m.pendingAt || 0) > 30 * 60000) return null;
  const t = getTask(m.pendingTask);
  return t && !t.done ? t : null;
}

// ---------- AI spending (hard monthly cap) ----------
function budget_() { return Number(CONFIG.MONTHLY_BUDGET) || 4; }
function spend_() {
  const m = meta_();
  const month = Utilities.formatDate(new Date(), TZ, 'yyyy-MM');
  return m.spend && m.spend.month === month ? m.spend : { month: month, usd: 0, calls: 0, warned: false };
}
function addSpend_(usd) {
  const m = meta_();
  const s = spend_();
  s.usd += usd;
  s.calls += 1;
  m.spend = s;
  saveMeta_(m);
}
function overBudget_() { return spend_().usd >= budget_(); }
/** One-time heads-up when 80% of the month's budget is used. */
function budgetWarning_() {
  const s = spend_();
  if (s.warned || s.usd < 0.8 * budget_()) return null;
  const m = meta_();
  s.warned = true;
  m.spend = s;
  saveMeta_(m);
  return '💰 Heads up: $' + s.usd.toFixed(2) + ' of this month\'s $' + budget_().toFixed(2) + ' AI budget is used.';
}
function usageText() {
  const s = spend_();
  return '💰 AI spending this month: *$' + s.usd.toFixed(3) + '* of $' + budget_().toFixed(2) + ' (' + s.calls + ' AI calls).\n' +
    'Free (no AI): _list_, _done 3_, _snooze 10_, _help_, _usage_ and all buttons.';
}

// ---------- chat history ----------
function addHistory(role, content) {
  let h = getJ_('hist', []);
  h.push({ role: role, content: String(content).slice(0, 1500) });
  h = h.slice(-12);
  while (JSON.stringify(h).length > 8000) h.shift();
  setJ_('hist', h);
}
function recentHistory(limit) {
  const h = getJ_('hist', []).slice(-(limit || 8));
  while (h.length && h[0].role !== 'user') h.shift();
  // the API needs alternating roles: merge neighbours with the same role
  const out = [];
  h.forEach(function (m) {
    if (out.length && out[out.length - 1].role === m.role) out[out.length - 1].content += '\n' + m.content;
    else out.push({ role: m.role, content: m.content });
  });
  return out;
}
function clearHistory() { setJ_('hist', []); }

// ---------- housekeeping ----------
function prune_() {
  const cutoff = Date.now() - 30 * 86400000;
  const now = Date.now();
  allTasks_().forEach(function (t) {
    if (t.done && t.doneAt && parseTime(t.doneAt) && parseTime(t.doneAt).getTime() < cutoff) del_('t:' + t.id);
    // Calendar events are finished once they're over: tick them off half a day later
    else if (!t.done && t.source && t.source.indexOf('cal:') === 0) {
      const start = parseTime(t.due) || parseDate_(t.due);
      if (start && now - start.getTime() > 36 * 3600000) setDone(t.id, true);
    }
  });
}
