// Chrome과 센터, 한 건을 검토하는 화면은 모두 가짜로 대체한다.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const base = "https://center.invalid/api/clip/device/";
const code = "A".repeat(43);
const mid = "ab".repeat(16);
const job = {
  media_id: mid, lease: "test-only", text: "확인한 문구",
  url: "https://m.naver.com/shorts/?seedMediaId=" + mid + "&serviceType=CLIP",
  author: "김직원", author_url: "",
};

function fixture({ review, reply } = {}) {
  const stored = {}, alarms = new Map(), requests = [], actions = [];
  const event = () => ({ addListener(fn) { this.emit = fn; } });
  const runtime = {
    id: "fixture", getURL: (name) => "chrome-extension://fixture/" + name,
    onInstalled: event(), onStartup: event(), onMessage: event(),
  };
  let restricted = false;
  const chrome = {
    runtime,
    storage: { local: {
      async setAccessLevel(options) { restricted = options.accessLevel === "TRUSTED_CONTEXTS"; },
      async get() { assert.ok(restricted); return structuredClone(stored); },
      async set(value) { assert.ok(restricted); Object.assign(stored, structuredClone(value)); },
      async remove(key) { delete stored[key]; },
    } },
    alarms: {
      onAlarm: event(),
      async get(name) { return alarms.get(name); },
      async create(name, opts) { alarms.set(name, { name, ...opts }); },
      async clear(name) { alarms.delete(name); },
    },
  };
  const ctx = {
    chrome, AbortSignal,
    importScripts(file) { assert.equal(file, "clip_page.js"); },
    async fetch(url, opts) {
      assert.ok(url.startsWith(base));
      const route = url.slice(base.length);
      assert.equal(opts.method, "POST");
      assert.equal(opts.credentials, "omit");
      assert.equal(opts.redirect, "error");
      assert.equal(opts.cache, "no-store");
      assert.equal(opts.headers.Authorization, "Bearer " + code);
      const body = JSON.parse(opts.body);
      requests.push({ route, body });
      const data = await reply?.(route, body) ??
        (route === "poll" ? { paused: false, job: { ...job } } : { ok: true, paused: false });
      return { ok: !data.error, status: data.error || 200, json: async () => data };
    },
    async reviewClip(item, begin) {
      actions.push(item.text);
      if (review) return review(item, begin);
      assert.ok(await begin());
      return { status: "sent", code: "" };
    },
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../clip_extension/worker.js"), "utf8"), ctx);
  const sender = { id: runtime.id, url: runtime.getURL("popup.html") };
  const send = (type, extra = {}) => new Promise((resolve) => {
    assert.equal(runtime.onMessage.emit({ type, ...extra }, sender, resolve), true);
  });
  const poll = () => chrome.alarms.onAlarm.emit([...alarms.values()][0]);
  return { send, poll, stored, requests, actions, alarms, runtime, sender };
}

test("연결 전에 점검하고 팝업 응답과 저장 정보에 작업 내용을 넣지 않는다", async () => {
  const f = fixture();
  assert.equal(f.runtime.onMessage.emit({ type: "connect", code }, { ...f.sender, url: job.url }, () => assert.fail()), false);
  assert.equal((await f.send("connect", { code: "짧음" })).error, "auth");
  assert.equal(f.requests.length, 0);
  const info = await f.send("connect", { code });
  assert.ok(info.connected);
  assert.equal(JSON.stringify(info).includes(code), false);
  assert.equal([...f.alarms.values()][0].periodInMinutes, 1);
  await f.poll();
  assert.deepEqual(f.requests.map(r => r.route), ["ping", "poll", "begin", "result"]);
  assert.deepEqual(f.requests[1].body, { viewer: "shorts" });
  assert.deepEqual(f.requests[2].body, { media_id: mid, lease: job.lease, text: job.text, viewer: "shorts" });
  assert.deepEqual(f.requests[3].body, { media_id: mid, lease: job.lease, status: "sent", code: "" });
  assert.equal((await f.send("status")).state, "sent");
  for (const value of [job.text, job.author, job.lease, mid]) assert.ok(!JSON.stringify(f.stored).includes(value));
  assert.equal((await f.send("disconnect")).connected, false);
  assert.equal(f.alarms.size, 0);
  assert.ok(!JSON.stringify(f.stored).includes(code));
});

test("잘못된 코드나 연결 실패는 저장하지 않는다", async () => {
  for (const error of [401, 500]) {
    const f = fixture({ reply: () => ({ error }) });
    assert.equal((await f.send("connect", { code })).error, error === 401 ? "auth" : "offline");
    assert.ok(!JSON.stringify(f.stored).includes(code));
    assert.equal(f.alarms.size, 0);
  }
});

test("정지·빈 대기열·승인 주소 불일치·연결 해제 시 화면을 열지 않는다", async () => {
  for (const data of [{ paused: true, job }, { paused: false, job: null },
    { paused: false, job: { ...job, url: job.url.replace(mid, "B".repeat(32)) } },
    { paused: false, job: { ...job, url: job.url.replace("/shorts/", "/") } },
    { paused: false, job: { ...job, url: job.url + "#other" } }, { error: 401 }]) {
    const f = fixture({ reply: (route) => route === "poll" ? data : undefined });
    await f.send("connect", { code });
    await f.poll();
    assert.equal(f.actions.length, 0);
    assert.equal(f.requests.some(r => r.route === "begin"), false);
    if (data.error) assert.equal((await f.send("status")).connected, false);
  }
});

test("시작 허가 없이는 성공으로 보고하지 않는다", async () => {
  const attempts = [];
  const f = fixture({
    reply: (route) => route === "begin" ? { ok: false } : undefined,
    review: async (_, begin) => {
      attempts.push(await begin());
      return { status: "sent", code: "" };
    },
  });
  await f.send("connect", { code });
  await f.poll();
  assert.deepEqual(attempts, [false]);
  assert.equal(f.requests.at(-1).body.status, "failed");
});

test("허가 뒤 오류는 확인 필요, 전송 오류 시 결과만 다시 보낸다", async () => {
  let results = 0;
  const attempts = [];
  const f = fixture({
    reply: (route) => {
      if (route === "result" && ++results === 1) throw Error("연결 끊김");
    },
    review: async (_, begin) => {
      attempts.push(await begin(), await begin());
      throw Error("화면 닫힘");
    },
  });
  await f.send("connect", { code });
  await f.poll();
  assert.deepEqual(attempts, [true, false]);
  assert.deepEqual(f.requests.map(r => r.route), ["ping", "poll", "begin", "result", "result"]);
  assert.deepEqual(f.requests.at(-1).body, f.requests.at(-2).body);
  assert.equal(f.requests.at(-1).body.status, "uncertain");
  assert.equal(f.actions.length, 1);
});

test("동시에 알람이 울려도 한 건만 처리한다", async () => {
  const f = fixture();
  await f.send("connect", { code });
  await Promise.all([f.poll(), f.poll()]);
  assert.equal(f.actions.length, 1);
  assert.equal(f.requests.filter(r => r.route === "poll").length, 1);
});

test("크롬을 다시 시작한 뒤 알람을 복구하고 재개 여부는 센터가 정한다", async () => {
  let paused = true;
  const f = fixture({
    reply: (route) => route === "poll" ? { paused, job } : undefined,
  });
  await f.send("connect", { code });
  f.alarms.clear();
  await f.runtime.onStartup.emit();
  assert.equal(f.alarms.size, 1);
  await f.poll();
  assert.equal((await f.send("status")).state, "paused");
  assert.equal(f.actions.length, 0);
  paused = false;
  await f.poll();
  assert.equal(f.actions.length, 1);
});

test("센터에 결과를 전달하지 못해도 작업을 반복하지 않는다", async () => {
  const f = fixture({ reply: (route) => route === "result" ? { error: 503 } : undefined });
  await f.send("connect", { code });
  await f.poll();
  assert.equal((await f.send("status")).state, "result");
  assert.equal(f.requests.filter(r => r.route === "begin").length, 1);
  assert.equal(f.requests.filter(r => r.route === "result").length, 2);
  assert.equal(f.actions.length, 1);
});

test("영상 열기 오류는 등록 허가를 요청하지 않고 그대로 보고한다", async () => {
  const f = fixture({review: async () => ({status: "failed", code: "temporary"})});
  await f.send("connect", {code});
  await f.poll();
  assert.deepEqual(f.requests.map(r => r.route), ["ping", "poll", "result"]);
  assert.equal(f.requests.at(-1).body.code, "temporary");
  assert.equal((await f.send("status")).state, "temporary");
});
