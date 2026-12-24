"use strict";
importScripts("clip_page.js");

// 연결 코드와 센터 요청은 확장 내부에서만 다룬다. 클립 탭에는 전달하지 않는다.
const CENTER = "https://center.invalid/api/clip/device/";
const ALARM = "clip-check";
const AUTH = Symbol("auth");
const restricted = chrome.storage.local.setAccessLevel({ accessLevel: "TRUSTED_CONTEXTS" })
  .then(() => true, () => false);
let busy = false;
let reviewing = false;

async function readDevice() {
  if (!await restricted) throw Error();
  return (await chrome.storage.local.get("device")).device;
}

async function request(route, token, body = {}) {
  const res = await fetch(CENTER + route, {
    method: "POST", credentials: "omit", redirect: "error", cache: "no-store",
    referrerPolicy: "no-referrer", signal: AbortSignal.timeout(10000),
    headers: { Authorization: "Bearer " + token, "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (res.status === 401) throw AUTH;
  if (!res.ok) throw Error();
  const data = await res.json();
  if (route === "poll" || route === "ping") {
    if (typeof data.paused !== "boolean") throw Error();
  }
  if (route !== "poll" && data.ok !== true) throw Error();
  return data;
}

async function save(token, state) {
  await chrome.storage.local.set({ device: { token, state, checked: Date.now() } });
}

async function disconnect() {
  await chrome.storage.local.remove("device");
  await chrome.alarms.clear(ALARM);
}

async function schedule() {
  if (!await chrome.alarms.get(ALARM)) {
    await chrome.alarms.create(ALARM, { periodInMinutes: 1 });
  }
}

async function restore() {
  if ((await readDevice())?.token) await schedule();
}

function view(device, error) {
  return { connected: !!device?.token, state: reviewing ? "running" : device?.state || "off",
    checked: device?.checked, error };
}

async function handle(message) {
  if (message.type === "status") return view(await readDevice());
  if (busy) return view(await readDevice(), "busy");
  busy = true;
  try {
    const current = await readDevice();
    if (message.type === "disconnect") {
      await disconnect();
      return view();
    }
    if (current?.token) return view(current);
    const token = message.code;
    if (typeof token !== "string" || !/^[A-Za-z0-9_-]{43}$/.test(token)) return view(null, "auth");
    const { paused } = await request("ping", token);
    await schedule();
    await save(token, paused ? "paused" : "waiting");
    return view(await readDevice());
  } catch (e) {
    return view(await readDevice(), e === AUTH ? "auth" : "offline");
  } finally {
    busy = false;
  }
}

function validJob(job) {
  return typeof job?.media_id === "string" && /^[a-f0-9]{16,64}$/i.test(job.media_id)
    && typeof job.lease === "string" && job.lease.trim()
    && typeof job.author === "string" && job.author.trim()
    && typeof job.text === "string" && job.text.trim() && Array.from(job.text).length <= 3000
    && job.url === "https://m.naver.com/shorts/?seedMediaId=" + job.media_id + "&serviceType=CLIP";
}

async function processJob(token, job) {
  const { media_id, lease, text, url, author, author_url } = job;
  let asked = false, began = false, revoked = false;
  async function begin() {
    if (asked) return false;
    asked = true;
    try {
      await request("begin", token, { media_id, lease, text, viewer: "shorts" });
      began = true;
    } catch (e) {
      revoked = e === AUTH;
    }
    return began;
  }
  let outcome;
  try {
    outcome = await reviewClip(Object.freeze({ media_id, text, url, author, author_url }), begin);
  } catch {
    outcome = { code: "page" };
  }
  if (revoked) throw AUTH;
  // 시작 허가 전에는 실패만, 허가 뒤에는 확인된 성공 또는 확인 필요만 기록한다.
  const status = !began ? "failed" : outcome?.status === "sent" && !outcome.code ? "sent" : "uncertain";
  const allowed = ["login", "unverified", "mismatch", "page", "existing", "blocked", "temporary"];
  const code = status === "sent" ? "" : allowed.includes(outcome?.code) ? outcome.code : "";
  const result = { media_id, lease, status, code };
  // 응답이 끊겨도 같은 처리 결과만 한 번 더 전송한다. 화면 동작은 반복하지 않는다.
  for (let attempt = 0; attempt < 2; attempt++) {
    try {
      await request("result", token, result);
      return status === "uncertain" ? status : code || status;
    } catch (e) {
      if (e === AUTH) throw e;
    }
  }
  return "result";
}

async function poll() {
  if (busy) return;
  busy = true;
  let device;
  try {
    device = await readDevice();
    if (!device?.token) return;
    const { job, paused } = await request("poll", device.token, { viewer: "shorts" });
    let state;
    if (paused) state = "paused";
    else if (job === null) state = "waiting";
    else if (!validJob(job)) state = "mismatch";
    else {
      reviewing = true;
      state = await processJob(device.token, job);
    }
    await save(device.token, state);
  } catch (e) {
    if (e === AUTH) {
      await disconnect();
      await save(null, "auth");
    } else if (device?.token) {
      await save(device.token, "offline");
    }
  } finally {
    reviewing = false;
    busy = false;
  }
}

chrome.runtime.onMessage.addListener((message, sender, respond) => {
  if (sender.id !== chrome.runtime.id || sender.url !== chrome.runtime.getURL("popup.html")
      || !["status", "connect", "disconnect"].includes(message?.type)) return false;
  handle(message).then(respond, () => respond(view(null, "unavailable")));
  return true;
});
chrome.runtime.onInstalled.addListener(restore);
chrome.runtime.onStartup.addListener(restore);
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === ALARM) return poll();
});
