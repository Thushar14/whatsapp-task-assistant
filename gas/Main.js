/** Web app (WhatsApp webhook + Twilio call script) and timed jobs (reminders, Calendar, Gmail). */

function owner_() { return String(CONFIG.ALLOWED_NUMBERS).split(',')[0].trim(); }
function webAppUrl_() { return CONFIG.WEB_APP_URL || ScriptApp.getService().getUrl(); }

// ---------------- WhatsApp sending ----------------
function post_(payload) {
  payload.messaging_product = 'whatsapp';
  let r;
  try {
    r = UrlFetchApp.fetch('https://graph.facebook.com/v25.0/' + CONFIG.PHONE_NUMBER_ID + '/messages', {
      method: 'post', contentType: 'application/json', muteHttpExceptions: true,
      headers: { Authorization: 'Bearer ' + CONFIG.WHATSAPP_TOKEN },
      payload: JSON.stringify(payload),
    });
  } catch (e) { // network error or timeout: report it as a failed send instead of throwing
    console.error('send failed: ' + e);
    return { code: 0, body: {} };
  }
  const res = { code: r.getResponseCode(), body: {} };
  try { res.body = JSON.parse(r.getContentText()); } catch (e) { /* ignore */ }
  if (res.code >= 300) console.error('send failed: ' + res.code + ' ' + r.getContentText().slice(0, 300));
  return res;
}
function closedWindow_(res) { return !!res && res.code >= 300 && res.body.error && res.body.error.code === 131047; }

function sendText(to, body) {
  let res = null;
  for (let i = 0; i < body.length; i += 4000) res = post_({ to: to, type: 'text', text: { body: body.slice(i, i + 4000) } });
  return res;
}

function sendReply_(to, body, buttons) {
  if (buttons && body.length <= 1024) {
    const res = post_({ to: to, type: 'interactive', interactive: {
      type: 'button', body: { text: body },
      action: { buttons: buttons.map(function (b, i) { return { type: 'reply', reply: { id: 'opt' + i, title: b } }; }) },
    } });
    if (res.code < 300) return;
  }
  sendText(to, body);
}

function sendTemplate_(to, title, when) {
  return post_({ to: to, type: 'template', template: {
    name: CONFIG.REMINDER_TEMPLATE || 'task_reminder', language: { code: 'en_US' },
    components: [{ type: 'body', parameters: [
      { type: 'text', text: String(title).slice(0, 200) }, { type: 'text', text: when },
    ] }],
  } });
}

function sendReminderMenu_(to, taskId) {
  const t = getTask(taskId);
  if (!t) return;
  const res = post_({ to: to, type: 'interactive', interactive: reminderMenu(t, callsEnabled_()) });
  if (res.code < 300) addHistory('assistant', "(Sent a reminder menu for '" + t.title + "'.)");
}

/** Proactive message (calendar/email finds); uses the template if the 24h window is closed. */
function sendNotice_(to, body, menuTaskId) {
  const res = sendText(to, body);
  if (closedWindow_(res)) {
    const t = menuTaskId ? getTask(menuTaskId) : null;
    sendTemplate_(to, t ? t.title : body.split('\n')[0], t && t.due ? fmt(t.due) : 'see WhatsApp');
    return;
  }
  addHistory('assistant', body);
  if (menuTaskId) sendReminderMenu_(to, menuTaskId);
}

// ---------------- incoming messages ----------------
function handleMessage_(msg) {
  const from = msg.from;
  let text = null, buttonId = null;
  if (msg.type === 'text') text = msg.text.body;
  else if (msg.type === 'interactive') {
    const c = msg.interactive.button_reply || msg.interactive.list_reply || {};
    text = c.title; buttonId = c.id;
  } else if (msg.type === 'button') text = msg.button.text;

  if (text == null) {
    sendText(from, msg.type === 'audio'
      ? "Got your voice note. Voice notes aren't supported yet, please type it for now."
      : 'I can only handle text messages for now.');
    return;
  }
  post_({ status: 'read', message_id: msg.id, typing_indicator: { type: 'text' } });
  const out = replyTo(text, buttonId);
  sendReply_(from, out.reply, out.buttons);
  out.pickers.forEach(function (id) { sendReminderMenu_(from, id); });
}

function doPost(e) {
  if (e.parameter && e.parameter.say !== undefined) return doGet(e); // Twilio asking for the call script
  let data = {};
  try { data = JSON.parse(e.postData.contents); } catch (err) { return ContentService.createTextOutput('ok'); }
  const allowed = String(CONFIG.ALLOWED_NUMBERS).split(',').map(function (n) { return n.trim(); });
  const msgs = [];
  (data.entry || []).forEach(function (entry) {
    (entry.changes || []).forEach(function (ch) {
      ((ch.value || {}).messages || []).forEach(function (m) { msgs.push(m); });
    });
  });
  if (!msgs.length) return ContentService.createTextOutput('ok'); // delivery/read receipts

  const lock = LockService.getScriptLock();
  if (!lock.tryLock(60000)) return ContentService.createTextOutput('busy');
  try {
    msgs.forEach(function (m) {
      if (allowed.indexOf(m.from) < 0) return;
      if (Date.now() / 1000 - Number(m.timestamp || 0) > 15 * 60) return; // stale re-delivery
      if (!markSeen(m.id)) return; // Meta re-delivered a message we already handled
      try { handleMessage_(m); } catch (err) {
        console.error('error handling message: ' + err + '\n' + err.stack);
        sendText(m.from, '⚠️ Something went wrong on my side. Please try again.');
      }
    });
  } finally {
    lock.releaseLock();
  }
  return ContentService.createTextOutput('ok');
}

function doGet(e) {
  const p = e.parameter || {};
  if (p['hub.mode'] === 'subscribe') { // Meta webhook verification
    return ContentService.createTextOutput(p['hub.verify_token'] === CONFIG.VERIFY_TOKEN ? p['hub.challenge'] : 'Forbidden');
  }
  if (p.say !== undefined) { // Twilio fetches the call script here
    const esc = function (s) { return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'); };
    const line = esc((p.say || 'This is your assistant with a reminder.').slice(0, 500));
    const v = esc(CONFIG.CALL_VOICE || 'Polly.Aditi');
    return ContentService.createTextOutput('<?xml version="1.0" encoding="UTF-8"?><Response><Pause length="1"/>' +
      '<Say voice="' + v + '">' + line + '</Say><Pause length="1"/><Say voice="' + v + '">Again: ' + line +
      ' Goodbye.</Say></Response>').setMimeType(ContentService.MimeType.XML);
  }
  return ContentService.createTextOutput('🤖 Task assistant is running on Google Apps Script.');
}

// ---------------- reminders ----------------
function spokenLead_(r) {
  const m = r.minutes_before;
  if (m == null) return parseTime(r.due) ? 'is at ' + fmt(r.due) : 'needs your attention';
  if (m === 0) return 'is due right now';
  if (m < 60) return 'is due in ' + m + ' minutes';
  const h = Math.floor(m / 60), mm = m % 60;
  return 'is due in ' + h + ' hour' + (h > 1 ? 's' : '') + (mm ? ' and ' + mm + ' minutes' : '');
}

function placeCall_(r) {
  if (!callsEnabled_()) return false;
  const line = 'Hi, this is your assistant. ' + r.title + ' ' + spokenLead_(r) + '.';
  let resp;
  try {
    resp = UrlFetchApp.fetch('https://api.twilio.com/2010-04-01/Accounts/' + CONFIG.TWILIO_ACCOUNT_SID + '/Calls.json', {
    method: 'post', muteHttpExceptions: true,
    headers: { Authorization: 'Basic ' + Utilities.base64Encode(CONFIG.TWILIO_ACCOUNT_SID + ':' + CONFIG.TWILIO_AUTH_TOKEN) },
    payload: { To: '+' + owner_().replace(/^\+/, ''), From: CONFIG.TWILIO_FROM_NUMBER,
      Url: webAppUrl_() + '?say=' + encodeURIComponent(line) },
    });
  } catch (e) { console.error('call failed: ' + e); return false; }
  if (resp.getResponseCode() >= 300) { console.error('call failed: ' + resp.getContentText().slice(0, 300)); return false; }
  return true;
}

/** Deliver one reminder. Returns true once it reached WhatsApp, false if it should be retried. */
function sendReminder_(r) {
  const to = owner_();
  // a retry never rings again if an earlier try already placed the call
  if (r.channel === 'call' && !r.called) r.called = placeCall_(r);
  const prefix = r.called ? '📞 Called you: ' : '';
  const due = parseTime(r.due);
  let body;
  if (r.minutes_before === 0) body = "⏰ It's time: *" + r.title + '*';
  else if (r.minutes_before) {
    const m = r.minutes_before;
    const lead = m < 60 ? 'in ' + m + ' min' : ('in ' + Math.floor(m / 60) + ' h ' + (m % 60) + ' min').replace(' 0 min', '');
    body = '⏰ *' + r.title + '* ' + lead + ' (at ' + fmt(r.due) + ')';
  } else if (due && due > new Date()) body = '⏰ Reminder: *' + r.title + '* (at ' + fmt(r.due) + ')';
  else body = '⏰ Reminder: *' + r.title + '*';
  body = prefix + body;

  const tid = r.task_id;
  let res = post_({ to: to, type: 'interactive', interactive: {
    type: 'button', body: { text: body.slice(0, 1024) },
    action: { buttons: [
      { type: 'reply', reply: { id: 'rem:done:' + tid, title: '✅ Done' } },
      { type: 'reply', reply: { id: 'rem:snooze:' + tid + ':10', title: '😴 Snooze 10 min' } },
    ] },
  } });
  if (res.code >= 300 && !closedWindow_(res)) res = sendText(to, body + '\nReply _done_ or _snooze 10_.');
  if (closedWindow_(res)) {
    res = sendTemplate_(to, r.title, due ? fmt(r.due) : 'now');
    if (res.code >= 300) console.error('reminder template failed (missing or not approved?)');
  }
  if (!res || res.code >= 300 || res.code === 0) return false;
  setLastReminded(tid);
  addHistory('assistant', body);
  return true;
}

/** Send a reminder; on failure queue a retry, and when retries run out ring as a last resort. */
function deliverReminder_(r) {
  let ok = false;
  try { ok = sendReminder_(r); } catch (e) { console.error('reminder failed: ' + e); }
  if (ok) return;
  if (queueRetry_(r)) { console.warn("reminder for '" + r.title + "' failed; retry " + ((r.tries || 0) + 1) + ' queued'); return; }
  if (!r.called && placeCall_(r)) console.warn("WhatsApp kept failing for '" + r.title + "'; called instead");
  else console.error("reminder for '" + r.title + "' could not be delivered after all retries");
}

// ---------------- timed jobs ----------------
function reminderTick() {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(20000)) return; // a message is being handled; next minute catches up
  try {
    popDueReminders(15).forEach(deliverReminder_);
    popDueRetries_().forEach(function (r) {
      const t = getTask(r.task_id);
      if (t && !t.done) deliverReminder_(r); // skip if finished or deleted meanwhile
    });
  } finally { lock.releaseLock(); }
}

function calendarTick() {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(30000)) return;
  try {
    const ids = syncCalendar_();
    if (!ids.length) return;
    const lines = ids.slice(0, 10).map(function (id) {
      const t = getTask(id);
      return '• *' + t.title + '* · ' + fmt(t.due);
    });
    sendNotice_(owner_(), '📅 Added from your calendar:\n' + lines.join('\n') +
      (ids.length > 10 ? '\n…and ' + (ids.length - 10) + ' more' : '') + "\nI'll remind you before each one.");
  } finally { lock.releaseLock(); }
}

function gmailTick() {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(30000)) return;
  try {
    scanGmail_().forEach(function (f) {
      const t = getTask(f.id);
      sendNotice_(owner_(), '📧 Deadline found in ' + (f.work ? 'a work email' : 'an email') + ' from *' + f.name + '*\n_' + f.subject.slice(0, 120) +
        '_\n\nAdded: *' + t.title + '* · ' + fmt(t.due), parseTime(t.due) ? t.id : null);
    });
  } finally { lock.releaseLock(); }
}

function dailyTick() {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(30000)) return;
  try { prune_(); } finally { lock.releaseLock(); }
}

/** Run once from the editor: imports tasks from the PC version and starts the timed jobs. */
function setup() {
  if (!getJ_('meta', null) && typeof SEED !== 'undefined') {
    SEED.tasks.forEach(function (t) { saveTask_(t); });
    const m = SEED.meta;
    m.gmailSince = Math.floor(Date.now() / 1000);
    saveMeta_(m);
    setJ_('hist', SEED.hist || []);
    setJ_('dismissed', SEED.dismissed || []);
    console.log('Imported ' + SEED.tasks.length + ' tasks.');
  }
  ScriptApp.getProjectTriggers().forEach(function (t) { ScriptApp.deleteTrigger(t); });
  ScriptApp.newTrigger('reminderTick').timeBased().everyMinutes(1).create();
  ScriptApp.newTrigger('calendarTick').timeBased().everyMinutes(10).create();
  ScriptApp.newTrigger('gmailTick').timeBased().everyMinutes(15).create();
  ScriptApp.newTrigger('dailyTick').timeBased().everyDays(1).atHour(3).create();
  // touch every service once so all permissions are granted now
  CalendarApp.getDefaultCalendar();
  GmailApp.getInboxUnreadCount();
  UrlFetchApp.fetch('https://api.anthropic.com', { muteHttpExceptions: true });
  console.log('Setup done. Timed jobs: reminders every minute, Calendar every 10 min, Gmail every 15 min.');
}
