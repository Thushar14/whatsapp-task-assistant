// Runs gas/*.js in a sandbox with fake Google/WhatsApp/Twilio services and checks the retry behaviour.
// Run: node tests/reminder_retry.test.js gas
const fs = require('fs'), vm = require('vm'), path = require('path'), assert = require('assert');
const GAS = process.argv[2];

function makeEnv(sendPlan, callOk) {
  const props = {};
  const log = { sends: 0, calls: 0, errors: [] };
  let clock = Date.parse('2026-12-13T10:00:00+05:30');
  const RealDate = Date;
  class FakeDate extends RealDate {
    constructor(...a) { super(...(a.length ? a : [clock])); }
    static now() { return clock; }
  }
  const ctx = {
    Date: FakeDate, JSON, Math, Object, String, Number, Array, RegExp, parseInt, encodeURIComponent,
    console: { log() {}, warn() {}, error: (m) => log.errors.push(String(m)) },
    PropertiesService: { getScriptProperties: () => ({
      getProperties: () => Object.assign({}, props),
      setProperty: (k, v) => { props[k] = v; },
      deleteProperty: (k) => { delete props[k]; },
    }) },
    Utilities: {
      formatDate: (d, tz, f) => {
        const s = new RealDate(d.getTime() + 330 * 60000).toISOString(); // IST
        if (f === "yyyy-MM-dd'T'HH:mm") return s.slice(0, 16);
        if (f === "yyyy-MM-dd'T'HH:mm:ss") return s.slice(0, 19);
        if (f === 'yyyy-MM-dd') return s.slice(0, 10);
        return s.slice(0, 16).replace('T', ' ');
      },
      base64Encode: (s) => Buffer.from(s).toString('base64'),
    },
    LockService: { getScriptLock: () => ({ tryLock: () => true, releaseLock() {} }) },
    UrlFetchApp: { fetch: (url) => {
      if (url.includes('twilio')) {
        log.calls++;
        return { getResponseCode: () => (callOk ? 201 : 500), getContentText: () => '{}' };
      }
      const outcome = sendPlan[log.sends++] || 'ok';
      if (process.env.DBG) console.log('SEND', log.sends, outcome, new Error().stack.split('\n').slice(2, 6).map((l) => l.trim()).join(' / '));
      if (outcome === 'throw') throw new Error('Address unavailable');
      const code = outcome === 'ok' ? 200 : 500;
      return { getResponseCode: () => code, getContentText: () => JSON.stringify(code === 200 ? { messages: [{}] } : { error: { code: 1 } }) };
    } },
    ScriptApp: { getService: () => ({ getUrl: () => 'https://example.test/exec' }) },
  };
  vm.createContext(ctx);
  let src = fs.readFileSync(path.join(GAS, 'Config.example.js'), 'utf8');
  for (const f of ['Store.js', 'Quick.js', 'Assistant.js', 'Google.js', 'Main.js']) src += '\n' + fs.readFileSync(path.join(GAS, f), 'utf8');
  src += '\nCONFIG.ALLOWED_NUMBERS = "919999999999"; CONFIG.TWILIO_ACCOUNT_SID = "AC"; CONFIG.TWILIO_AUTH_TOKEN = "x"; CONFIG.TWILIO_FROM_NUMBER = "+1";';
  vm.runInContext(src, ctx);
  ctx.__advance = (min) => { clock += min * 60000; };
  ctx.__log = log;
  ctx.__props = props;
  return ctx;
}

function addDue(ctx, ch) {
  const id = vm.runInContext('addTask("Pay rent", fmtIso_(new Date(Date.now() + 10*60000)), "", null)', ctx);
  vm.runInContext(`addReminderAt(${typeof id === 'object' ? id.id : id}, fmtIso_(new Date()), "${ch}")`, ctx);
}
function tick(ctx, min) { if (min) ctx.__advance(min); vm.runInContext('DB_ = null; reminderTick()', ctx); }
const queue = (ctx) => JSON.parse(ctx.__props.retry || '[]');

// 1. Works first time: one send, nothing queued
let c = makeEnv(['ok'], true); addDue(c, 'message'); tick(c);
assert.strictEqual(c.__log.sends, 1); assert.strictEqual(queue(c).length, 0);
console.log('ok  delivered first time, nothing queued');

// 2. Network error, then success on the 1-minute retry
c = makeEnv(['throw', 'ok'], true); addDue(c, 'message'); tick(c);
assert.strictEqual(queue(c).length, 1);
tick(c, 1);
assert.strictEqual(c.__log.sends, 2); assert.strictEqual(queue(c).length, 0); assert.strictEqual(c.__log.calls, 0);
console.log('ok  network error -> retried after 1 min -> delivered');

// 3. Retry waits for its time (not resent on the very next tick before 3 min)
c = makeEnv(['fail', 'fail', 'fail', 'ok'], true); addDue(c, 'message'); tick(c); // try 1 (interactive fail, text fail)
const s1 = c.__log.sends; tick(c, 1); // retry 1 at +1 min
const s2 = c.__log.sends; tick(c, 1); // +2 min: retry 2 not due yet (due +3 after retry 1)
assert.strictEqual(c.__log.sends, s2, 'should not resend before backoff'); assert.ok(s2 > s1);
console.log('ok  backoff respected');

// 4. WhatsApp keeps failing -> 3 retries then a phone call as last resort
c = makeEnv(Array(20).fill('fail'), true); addDue(c, 'message');
tick(c); tick(c, 1); tick(c, 3); tick(c, 10);
assert.strictEqual(queue(c).length, 0); assert.strictEqual(c.__log.calls, 1);
tick(c, 30); assert.strictEqual(c.__log.calls, 1, 'no more attempts after giving up');
console.log('ok  3 retries then fallback call, then stops');

// 5. Call reminder: call succeeds, WhatsApp fails -> retry does NOT ring again
c = makeEnv(['fail', 'fail', 'ok'], true); addDue(c, 'call'); tick(c);
assert.strictEqual(c.__log.calls, 1); tick(c, 1);
assert.strictEqual(c.__log.calls, 1); assert.strictEqual(queue(c).length, 0);
console.log('ok  call reminder not re-rung on retry');

// 6. Task marked done before retry -> retry dropped
c = makeEnv(['throw', 'ok'], true); addDue(c, 'message'); tick(c);
vm.runInContext('setDone(queueRetryTask = JSON.parse(DB_["retry"])[0].task_id, true)', c);
const before = c.__log.sends; tick(c, 1);
assert.strictEqual(c.__log.sends, before); assert.strictEqual(queue(c).length, 0);
console.log('ok  done task skipped on retry');

console.log('\nall retry tests passed');
