"use strict";

// 답변·댓글 센터 — 왼쪽은 글 목록, 오른쪽은 고른 글의 작업 칸 (휴대폰은 작업 칸이 화면 전체로 열림)

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => [...document.querySelectorAll(sel)];
const STORE_KEY = "jisikin.filters";

const state = {
  view: "feed", // feed: 새 질문 / exposure: 상위노출 글 / cafe · youtube · threads / results: 작업 결과
  kinView: "feed",
  product: "", category: "", status: "todo", sort: "priority",
  unanswered: false, low: false, unseen: false, redo: false, q: "", expUnanswered: true, expMode: "keyword",
  sStatus: "todo", sSort: "priority", ytSort: "views", ytKind: "", sLow: false, sQ: "",
  rPlatform: "", rState: "", rBy: "",
};
const VIEWS = {
  feed: "지식iN 새 질문",
  exposure: "지식iN 상위노출 글",
  cafe: "카페 글",
  youtube: "유튜브 영상",
  results: "작업 결과",
};
// 쓰레드는 따로 [쓰레드] 칸(/threads)으로 옮김 — 예전 주소(#threads)로 오면 그쪽으로 보냄
if (location.hash === "#threads") location.replace("/threads#comment");
const PLATFORM_NAMES = { youtube: "유튜브", threads: "쓰레드", cafe: "네이버 카페" };
// 유튜브는 조회수 많은 순(= 사람들이 많이 보는 영상)이 기본
const SORT_OPTIONS = {
  youtube: [["views", "조회수 많은 순"], ["latest", "최신순"]],
  threads: [["priority", "추천순"], ["latest", "최신순"]],
  cafe: [["latest", "최신순"], ["priority", "추천순"]],
};
const RUN_LABEL = {
  collect: "새 질문 찾는 중", exposure: "상위노출 확인 중", social: "유튜브·쓰레드 찾는 중",
  cafe: "카페 글 찾는 중", keywords: "검색어 만드는 중", track: "작업 결과 확인 중",
};
const isSocial = () => state.view === "youtube" || state.view === "threads" || state.view === "cafe";
const sortKey = () => (state.view === "youtube" ? "ytSort" : "sSort");
const WIDE = window.matchMedia("(min-width: 1280px)");
const isWide = () => WIDE.matches;

let meta = null;
let exposureGroups = null;
let resultItems = null;
let resultLimit = 200;
let wasRunning = false;
let listTimer = null;
let items = []; // 지금 목록의 글 (id · kind 를 붙여 둠)
let selectedId = null;

// 카드 종류별 API 주소 (지식iN 질문 / 유튜브·쓰레드·카페 글)
function itemPath(card, suffix) {
  const base = card.dataset.kind === "social" ? "/api/social/" : "/api/questions/";
  return base + encodeURIComponent(card.dataset.id) + suffix;
}
const itemById = (id) => items.find((i) => i.id === id);
const isTodo = (q) => !!q && (q.status === "new" || q.status === "opened");
const myName = () => (meta?.auth ? meta.user.username : "");

// ---------------------------------------------------------------- 유틸
// 찾기 칸 글자는 기억하지 않는다 — 전에 쓴 글자가 남아서 글이 안 보이는 일이 없게
const NO_SEARCH = { q: "", sQ: "" };
function loadFilters() {
  try { Object.assign(state, JSON.parse(localStorage.getItem(STORE_KEY) || "{}")); } catch (e) { /* 무시 */ }
  Object.assign(state, NO_SEARCH);
}
function saveFilters() {
  try { localStorage.setItem(STORE_KEY, JSON.stringify({ ...state, ...NO_SEARCH })); } catch (e) { /* 무시 */ }
}
function clearSearch() {
  Object.assign(state, NO_SEARCH);
  $("#f-q").value = "";
  $("#s-q").value = "";
}

async function api(path, body) {
  const opts = body === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Jisikin": "1" },
    body: JSON.stringify(body),
  };
  const res = await fetch(path, opts);
  if (res.status === 401) {
    location.href = "/login?next=" + encodeURIComponent(location.pathname);
    throw new Error("로그인이 필요합니다");
  }
  let data = {};
  try { data = await res.json(); } catch (e) { /* 무시 */ }
  if (!res.ok) throw new Error(data.error || `요청 실패 (${res.status})`);
  return data;
}

function personName(username) {
  if (!username) return "";
  return meta?.people?.[username] || username;
}

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

// 찾은 키워드는 노란 칠 대신 굵게
function emph(text, terms) {
  const html = esc(text);
  const list = [...new Set((terms || []).filter((t) => t && t.length >= 1))].sort((a, b) => b.length - a.length);
  if (!list.length) return html;
  const pattern = list.map((t) => esc(t).replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|");
  return html.replace(new RegExp(pattern, "g"), (m) => `<b>${m}</b>`);
}

function relTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  const sec = (Date.now() - d.getTime()) / 1000;
  if (sec < 60) return "방금";
  if (sec < 3600) return `${Math.floor(sec / 60)}분 전`;
  if (sec < 86400) return `${Math.floor(sec / 3600)}시간 전`;
  if (sec < 86400 * 7) return `${Math.floor(sec / 86400)}일 전`;
  return `${d.getFullYear()}.${d.getMonth() + 1}.${d.getDate()}.`;
}
// "3분 전에 새로 찾음" / "방금 새로 찾음"
function agoText(iso, verb) {
  const r = relTime(iso);
  return r === "방금" ? `방금 ${verb}` : `${r}에 ${verb}`;
}
function shortDate(iso) {
  const d = new Date(iso);
  return isNaN(d) ? "" : `${d.getFullYear()}.${d.getMonth() + 1}.${d.getDate()}`;
}
function hourText(h) {
  return h < 12 ? `오전 ${h}시` : `오후 ${h === 12 ? 12 : h - 12}시`;
}

// 직원이 처리한 시각: "23분 전 · 10/7(화) 14:05"
function doneTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d)) return "";
  const pad = (n) => String(n).padStart(2, "0");
  const day = "일월화수목금토"[d.getDay()];
  const abs = `${d.getMonth() + 1}/${d.getDate()}(${day}) ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  const sec = (Date.now() - d.getTime()) / 1000;
  const rel = sec < 86400 * 7 ? relTime(iso) : "";
  return `<span class="done-at" title="${d.getFullYear()}.${d.getMonth() + 1}.${d.getDate()} ${pad(d.getHours())}:${pad(d.getMinutes())}">${rel ? `${rel} · ` : ""}${abs}</span>`;
}

function untilTime(iso) {
  if (!iso) return "";
  const sec = (new Date(iso).getTime() - Date.now()) / 1000;
  if (sec <= 60) return "곧";
  if (sec >= 5400) return `${Math.round(sec / 3600)}시간 후`;
  return `${Math.round(sec / 60)}분 후`;
}

function num(n) {
  return Number(n).toLocaleString("ko-KR");
}

function compactNum(n) {
  if (n == null) return "?";
  if (n >= 100000000) return `${(n / 100000000).toFixed(1).replace(/\.0$/, "")}억`;
  if (n >= 10000) return `${(n / 10000).toFixed(n >= 100000 ? 0 : 1).replace(/\.0$/, "")}만`;
  return num(n);
}

function durationText(sec) {
  if (sec == null) return "";
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  const mm = h ? String(m).padStart(2, "0") : m;
  return `${h ? h + ":" : ""}${mm}:${String(s).padStart(2, "0")}`;
}

let toastTimer = null;
let toastUndo = null;
// undo 를 주면 [되돌리기] 버튼이 붙고 10초 동안 보인다 (실수로 누른 완료·건너뛰기를 바로 되돌릴 수 있게)
function toast(msg, undo) {
  const el = $("#toast");
  el.querySelector(".msg").textContent = msg;
  const btn = el.querySelector(".undo");
  toastUndo = undo || null;
  btn.hidden = !undo;
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { el.classList.remove("show"); toastUndo = null; }, undo ? 10000 : 3000);
}
$("#toast .undo").addEventListener("click", async () => {
  const fn = toastUndo;
  toastUndo = null;
  $("#toast").classList.remove("show");
  if (fn) {
    try { await fn(); } catch (e) { toast(e.message); }
  }
});

// 안내 상자 닫기 (브라우저에 기억)
const DISMISS_KEY = "jisikin.dismissed";
function dismissed(id) {
  try { return (JSON.parse(localStorage.getItem(DISMISS_KEY) || "[]")).includes(id); } catch (e) { return false; }
}
function dismiss(id) {
  try {
    const list = JSON.parse(localStorage.getItem(DISMISS_KEY) || "[]");
    if (!list.includes(id)) list.push(id);
    localStorage.setItem(DISMISS_KEY, JSON.stringify(list));
  } catch (e) { /* 무시 */ }
}

function productById(id) {
  return (meta?.products || []).find((p) => p.id === id);
}

// ---------------------------------------------------------------- 화면 전환 (왼쪽 메뉴 · 주소의 #feed 같은 꼬리)
function viewFromHash() {
  const h = location.hash.slice(1);
  return VIEWS[h] ? h : null;
}

function switchView(v) {
  if (!VIEWS[v] || v === state.view) return;
  state.view = v;
  if (v === "feed" || v === "exposure") state.kinView = v;
  clearSearch();
  saveFilters();
  selectedId = null;
  items = [];
  $("#work").innerHTML = "";
  closeSheet();
  if (location.hash !== "#" + v) history.replaceState(null, "", "#" + v);
  renderViews();
  if (meta) { renderRunBar(); renderTabs(); renderChips(); renderNotice(); }
  $("#list").innerHTML = '<div class="loading">불러오는 중…</div>';
  loadList().catch((e) => toast(e.message));
  window.scrollTo(0, 0);
}
window.addEventListener("hashchange", () => {
  const v = viewFromHash();
  if (v) switchView(v);
});

// ---------------------------------------------------------------- 위쪽: 오늘 한 일 · 새로고침 · 제목
async function loadMeta() {
  meta = await api("/api/meta");
  renderViews();
  renderToday();
  renderRunBar();
  renderTabs();
  renderChips();
  renderNotice();
  if (state.view === "results") renderResultsTools();
  if (state.redo && !meta.redo) {  // 다시 답변할 질문을 다 끝냄 → 전체 목록으로
    state.redo = false;
    saveFilters();
    if (state.view === "feed") loadList({ keep: true });
  }
  renderRedoToggle();
  if (wasRunning && !meta.running) loadList({ keep: true });
  wasRunning = meta.running;
  const newTotal = meta.counts.all ? meta.counts.all.new : Object.values(meta.counts.products).reduce((a, p) => a + p.new, 0);
  document.title = (newTotal ? `(${newTotal}) ` : "") + "답변·댓글 센터";
}

// [다시 답변 83]: 올린 답변이 지워져 새 질문에 다시 넣은 것만 보기. 하나도 없으면 숨김
function renderRedoToggle() {
  const el = $("#f-redo");
  el.hidden = !meta.redo;
  el.textContent = `다시 답변 ${num(meta.redo)}`;
  el.setAttribute("aria-pressed", state.redo ? "true" : "false");
}

function pageDesc() {
  if (state.view === "feed") return `방금 올라온 질문 중 우리 제품과 맞는 것 · ${state.sort === "latest" ? "최신순" : "답하기 좋은 순"}`;
  if (state.view === "exposure") return "검색하면 위에 뜨는 글이에요. 여기 단 답변은 오래 보여요.";
  if (state.view === "results") {
    const h = meta?.track?.hour;
    if (h == null) return "올린 답변·댓글이 지금도 보이는지 확인해요.";
    return h < 0 ? "올린 답변·댓글이 지금도 보이는지 확인해요. (자동 확인은 꺼져 있어요)" : `올린 답변·댓글이 지금도 보이는지 매일 ${hourText(h)}에 확인해요.`;
  }
  const opts = SORT_OPTIONS[state.view];
  const label = (opts.find(([v]) => v === state[sortKey()]) || opts[0])[1];
  const what = { cafe: "네이버 카페 글", youtube: "유튜브 영상", threads: "쓰레드 글" }[state.view];
  return `우리 제품과 맞는 ${what} · ${label}`;
}

function renderViews() {
  $$(".nav-item[data-view]").forEach((a) => a.classList.toggle("on", a.dataset.view === state.view));
  const tab = state.view === "exposure" ? "exposure" : state.view === "results" ? "results" : "todo";
  $$(".tabbar [data-tab]").forEach((a) => a.classList.toggle("on", a.dataset.tab === tab));
  $("#page-title").textContent = VIEWS[state.view];
  $("#page-desc").textContent = pageDesc();
  $("#feed-toolbar").hidden = state.view !== "feed";
  $("#exp-toolbar").hidden = state.view !== "exposure";
  $("#social-toolbar").hidden = !isSocial();
  $("#results-toolbar").hidden = state.view !== "results";
  $("#channels").hidden = state.view !== "results";
  if (state.view === "results") renderChannels();
  $("#split").classList.toggle("single", state.view === "results");
  $("#s-kind-wrap").hidden = state.view !== "youtube";
  if (isSocial()) {
    const sel = $("#s-sort");
    const opts = SORT_OPTIONS[state.view];
    if (!opts.some(([v]) => v === state[sortKey()])) state[sortKey()] = opts[0][0];
    sel.innerHTML = opts.map(([v, label]) => `<option value="${v}">${label}</option>`).join("");
    sel.value = state[sortKey()];
  }
  if (meta) renderGroupCounts();
}

// 왼쪽 메뉴 옆 숫자: 처리할 글 수 (작업 결과는 안 보이는 글 수)
function renderGroupCounts() {
  const sum = (counts) => Object.values(counts || {}).reduce((a, p) => a + p.total, 0);
  const set = (sel, v, title) => {
    const el = $(sel);
    if (!el) return;
    el.textContent = v ? num(v) : "";
    el.title = v ? title : "";
  };
  set("#cnt-kin", meta.counts.all ? meta.counts.all.total : sum(meta.counts.products), "처리할 새 질문");
  set("#cnt-cafe", sum(meta.social.counts.cafe), "처리할 카페 글");
  set("#cnt-youtube", sum(meta.social.counts.youtube), "처리할 영상");
  set("#cnt-threads", sum(meta.social.counts.threads), "댓글 달 쓰레드 글");
  set("#cnt-clip", sum(meta.social.counts.clip), "댓글 달 네이버 클립 영상");
  if (exposureGroups) set("#cnt-exposure", exposureTodoCount(), "아직 답하지 않은 상위노출 글");
  const bad = resultItems ? resultItems.filter((i) => resultBucket(i) === "problem").length : (meta.track.problems || 0);
  $("#cnt-results").textContent = bad ? `안 보임 ${num(bad)}` : "";
  $("#cnt-results").title = bad ? "올렸는데 지금 안 보이는 답변·댓글" : "";
  $("#tab-cnt-results").textContent = bad ? num(bad) : "";
}

function renderToday() {
  const stats = meta.answer_stats;
  const total = stats.reduce((a, s) => a + s.today, 0); // 직원 화면이면 서버가 자기 것만 보내 줌
  const week = stats.reduce((a, s) => a + (s.week || 0), 0);
  const admin = meta.user.role === "admin";
  const who = !meta.auth ? "오늘" : admin ? "오늘 모두" : `오늘 ${esc(meta.user.name || personName(myName()))}님`;
  $("#today").innerHTML = `<b>${who}</b> <span class="muted">· ${num(total)}개 완료</span>`;
  $("#today").title = `지식iN 답변 + 카페·유튜브·쓰레드 댓글 · 이번 주 ${num(week)}개`;
  const goals = meta.goals || [];
  const bar = (it) => {
    const ok = it.done >= it.goal;
    const pct = Math.min(100, Math.round((it.done / it.goal) * 100));
    return `<span class="goal ${ok ? "done" : ""}" title="오늘 완료한 ${esc(it.label)} · 하루 목표 ${it.goal}개">`
      + `<span class="g-label">${esc(it.label)}</span><span class="bar" style="--p:${pct}%"><i></i></span>`
      + `<b>${it.done}</b><span class="g-of">/ ${it.goal}</span></span>`;
  };
  let html;
  if (!admin) {
    html = goals.flatMap((g) => g.items.map(bar)).join("");
  } else {
    html = goals.map((g) => `<span class="goal-person"><span class="nm">${esc(g.name)}</span>${g.items.map(bar).join("")}</span>`).join("");
    // 목표가 없는 사람(관리자 등)이 오늘 한 것
    const inGoals = new Set(goals.map((g) => g.username));
    html += stats.filter((s) => s.today && !inGoals.has(s.username))
      .map((s) => `<span class="goal-person"><span class="nm">${esc(s.name || "관리자")}</span><span class="muted">${s.today}개</span></span>`).join("");
  }
  $("#goals").innerHTML = html;
}

// 오른쪽 위: "3분 전에 새로 찾음 [새로고침]" — 지금 보는 화면 기준
function runInfo() {
  const v = state.view;
  if (v === "feed") {
    const r = meta.last_run;
    return {
      kind: "collect", url: "/api/collect", label: "새로고침", started: "새 질문을 찾기 시작했어요",
      text: r ? agoText(r.finished_at || r.started_at, "새로 찾음") : "아직 찾아본 적이 없어요",
      tip: [meta.interval ? `${meta.interval}분마다 자동으로 찾아요` : "자동으로 찾기 꺼짐",
        meta.next_run_at && !meta.running ? `다음 ${untilTime(meta.next_run_at)}` : "",
        r ? `지난번 새 질문 ${r.new_relevant}건` : ""].filter(Boolean).join(" · "),
      btnTip: "네이버에서 새 질문을 지금 찾아와요",
    };
  }
  if (v === "exposure") {
    const x = meta.exposure;
    return {
      kind: "exposure", url: "/api/exposure/check", label: "새로고침", started: "상위노출 확인을 시작했어요",
      text: x.last_run ? `${agoText(x.last_run.finished_at || x.last_run.started_at, "확인")} · 검색어 ${num(x.keywords)}개` : "아직 확인해 본 적이 없어요",
      tip: [x.interval_hours ? `${x.interval_hours}시간마다 자동 확인` : "자동 확인 꺼짐",
        x.next_at && !meta.running ? `다음 ${untilTime(x.next_at)}` : "",
        x.hanja ? `한자 검색어 ${num(x.hanja)}개 (한 번에 ${x.hanja_per_run}개씩 돌아가며)` : ""].filter(Boolean).join(" · "),
      disabled: !(x.keywords || x.hanja), btnTip: "검색 상위 글을 지금 다시 확인해요 (검색어가 많으면 몇 분 걸려요)",
    };
  }
  if (v === "results") {
    const x = meta.track;
    return {
      kind: "track", url: "/api/results/check", label: "지금 다시 확인", started: "확인을 시작했어요",
      text: x.last_run ? agoText(x.last_run.finished_at || x.last_run.started_at, "확인함") : "아직 확인 전이에요",
      tip: x.hour < 0 ? "자동 확인 꺼짐" : `매일 ${hourText(x.hour)} 자동 확인${x.next_at ? ` · 다음 ${untilTime(x.next_at)}` : ""}`,
      disabled: x.hour < 0, btnTip: "올린 답변·댓글이 보이는지 지금 확인해요 (글이 많으면 몇 분 걸려요)",
    };
  }
  if (v === "cafe") {
    const x = meta.cafe;
    return {
      kind: "cafe", url: "/api/cafe/collect", label: "새로고침", started: "카페 글을 찾기 시작했어요",
      text: x.last_run ? agoText(x.last_run.finished_at || x.last_run.started_at, "새로 찾음") : "아직 찾아본 적이 없어요",
      tip: [x.interval_minutes ? `${x.interval_minutes}분마다 자동` : "자동으로 찾기 꺼짐",
        x.next_at && !meta.running ? `다음 ${untilTime(x.next_at)}` : "", `검색어 ${x.queries}개`].filter(Boolean).join(" · "),
      disabled: !x.enabled || !x.queries, btnTip: "네이버 카페에서 새 글을 지금 찾아와요",
    };
  }
  const x = meta.social;
  return {
    kind: "social", url: "/api/social/collect", label: "새로고침", started: "유튜브·쓰레드에서 찾기 시작했어요",
    text: x.last_run ? agoText(x.last_run.finished_at || x.last_run.started_at, "새로 찾음") : "아직 찾아본 적이 없어요",
    tip: [x.interval_hours ? `${x.interval_hours}시간마다 자동` : "자동으로 찾기 꺼짐",
      x.next_at && !meta.running ? `다음 ${untilTime(x.next_at)}` : "", `검색어 ${x.queries}개`].filter(Boolean).join(" · "),
    disabled: !(x.platforms.youtube || x.platforms.threads),
    btnTip: x.platforms[v] ? "유튜브·쓰레드에서 새 글을 지금 찾아와요" : `${PLATFORM_NAMES[v]} 키가 없어 이 화면은 찾지 않아요`,
  };
}

function renderRunBar() {
  const r = runInfo();
  const busy = meta.running && meta.running_kind === r.kind;
  const other = meta.running && !busy ? RUN_LABEL[meta.running_kind] : "";
  const text = busy ? `<b>${RUN_LABEL[r.kind]}…</b>` : r.text;
  $("#view-status").innerHTML = text + (other ? ` <span class="muted">(${other}…)</span>` : "");
  $("#view-status").title = r.tip;
  const btn = $("#refresh-btn");
  btn.disabled = busy || !!r.disabled;
  btn.textContent = busy ? "하는 중…" : r.label;
  btn.title = r.btnTip || "";
}

$("#refresh-btn").addEventListener("click", async () => {
  const r = runInfo();
  try {
    const res = await api(r.url, {});
    toast(res.started ? (meta.running ? "지금 하는 일이 끝나면 이어서 할게요" : r.started) : "이미 하고 있어요");
    wasRunning = true;
    setTimeout(loadMeta, 800);
  } catch (e) {
    toast(e.message);
  }
});

// [할 일 N] 숫자: 지금 고른 제품 기준
function renderSegCounts() {
  const pick = (counts) => {
    if (!counts) return 0;
    if (state.product) return counts[state.product]?.total || 0;
    return Object.values(counts).reduce((a, p) => a + p.total, 0);
  };
  const f = pick(meta.counts.products);
  $("#f-status [data-count]").textContent = f ? num(f) : "";
  const sc = isSocial() ? pick(meta.social.counts[state.view]) : 0;
  $("#s-status [data-count]").textContent = sc ? num(sc) : "";
}

function exposureCounts() {
  // 제품별: 상위노출 글 중 아직 처리 안 한 글 수
  const counts = {};
  for (const g of exposureGroups || []) {
    const c = counts[g.product] || (counts[g.product] = { total: 0, new: 0, seen: new Set() });
    for (const p of g.posts) {
      const status = (itemById(p.doc_id) || p).status;
      if (c.seen.has(p.doc_id) || !["new", "opened"].includes(status)) continue;
      c.seen.add(p.doc_id);
      c.total += 1;
    }
  }
  return counts;
}
function exposureTodoCount() {
  const seen = new Set();
  for (const g of exposureGroups || []) {
    for (const p of g.posts) if (isTodo(itemById(p.doc_id) || p)) seen.add(p.doc_id);
  }
  return seen.size;
}

function resultCounts() {
  const counts = {};
  for (const i of filteredResults(false)) {
    const c = counts[i.product] || (counts[i.product] = { total: 0, new: 0 });
    c.total += 1;
  }
  return counts;
}

// 제품 알약: [전체 8] [● 닥사렌 4] … (할 일이 없는 제품은 숨김)
function renderTabs() {
  if (meta) renderSegCounts();
  const counts = state.view === "results" ? resultCounts() : state.view === "exposure" ? exposureCounts() : isSocial() ? (meta.social.counts[state.view] || {}) : meta.counts.products;
  const all = counts === meta.counts.products && meta.counts.all
    ? meta.counts.all // 여러 제품에 걸린 질문을 두 번 세지 않게
    : state.view === "exposure" ? { total: exposureTodoCount() }
      : Object.values(counts).reduce((a, p) => ({ total: a.total + p.total }), { total: 0 });
  const hideZero = state.view === "results" || (state.view === "exposure" ? state.expUnanswered
    : isSocial() ? state.sStatus === "todo" : state.status === "todo");
  const tabs = [{ id: "", name: "전체", color: "", c: all }]
    .concat(meta.products.map((p) => ({ ...p, c: counts[p.id] || { total: 0 } })))
    .filter((t) => !t.id || !hideZero || t.c.total || t.id === state.product);
  $("#tabs").innerHTML = tabs.map((t) => `
    <button type="button" class="tab ${state.product === t.id ? "active" : ""}" data-product="${esc(t.id)}" style="${t.color ? `--c:${esc(t.color)}` : ""}" aria-pressed="${state.product === t.id}">
      ${t.color ? '<span class="dot"></span>' : ""}${esc(t.name)} <span class="n">${num(t.c.total)}</span>
    </button>`).join("");
}

function renderChips() {
  const p = productById(state.product);
  if (!p || state.view === "exposure" || state.view === "results" || !p.categories.length) { $("#chips").innerHTML = ""; return; }
  const counts = isSocial() ? (meta.social.counts[state.view] || {}) : meta.counts.products;
  const cc = counts[p.id]?.categories || {};
  const chips = [{ name: "", label: "모든 주제" }].concat(p.categories.map((c) => ({ name: c, label: "#" + c })));
  $("#chips").innerHTML = chips.map((c) => `
    <button type="button" class="chip ${state.category === c.name ? "active" : ""}" data-category="${esc(c.name)}">
      ${esc(c.label)}${c.name ? `<span class="n">${cc[c.name] || 0}</span>` : ""}
    </button>`).join("");
}

function noteHtml(html, bad) {
  return `<div class="notice ${bad ? "bad" : ""}">${html}</div>`;
}
function errorsHtml(title, errors) {
  return `<b>${title}</b><ul>${errors.slice(0, 5).map((e) => `<li>${esc(e)}</li>`).join("")}</ul>`;
}

function renderNotice() {
  if (isSocial()) return renderSocialNotice();
  if (state.view === "results") return renderResultsNotice();
  const r = state.view === "exposure" ? meta.exposure.last_run : meta.last_run;
  const what = state.view === "exposure" ? "상위노출 확인" : "수집";
  const notes = [];
  if (r && r.errors && r.errors.length) notes.push(noteHtml(errorsHtml(`마지막 ${what}에서 오류 ${r.errors.length}건`, r.errors), true));
  if (meta.mode === "web" && state.view === "feed" && meta.user.role === "admin" && !dismissed("webmode")) {
    notes.push(noteHtml(`<button class="close" data-dismiss="webmode" title="닫기" aria-label="닫기">×</button>`
      + "네이버 검색 API 키가 없어 <b>웹 검색 모드</b>로 찾고 있어요. 키를 넣으면 더 빠르고 안정적이에요 → <a href='/settings'>설정</a>"));
  }
  $("#notice").innerHTML = notes.join("");
}

function renderSocialNotice() {
  const name = PLATFORM_NAMES[state.view];
  const notes = [];
  if (state.view === "cafe") {
    const errs = meta.cafe.last_run?.errors || [];
    if (errs.length) notes.push(noteHtml(errorsHtml(`마지막으로 찾을 때 오류 ${errs.length}건`, errs), true));
    if (!meta.cafe.enabled) notes.push(noteHtml("네이버 API 키가 없어 카페 글을 찾지 않아요. 지식iN 과 같은 키를 써요."));
    else if (!meta.cafe.queries && meta.user.role === "admin") notes.push(noteHtml("카페 검색어가 없어요. <a href='/settings'>설정</a>에서 제품에 <b>cafe: keywords</b> 를 넣어 주세요."));
    if (!dismissed("cafe-help")) {
      notes.push(noteHtml(`<button class="close" data-dismiss="cafe-help" title="닫기" aria-label="닫기">×</button>카페 글에 댓글을 달려면 그 카페에 <b>가입</b>해야 하는 경우가 많아요.`));
    }
    $("#notice").innerHTML = notes.join("");
    return;
  }
  const errors = (meta.social.last_run?.errors || []).filter((e) => e.startsWith(name) || !/^(유튜브|쓰레드) /.test(e));
  if (errors.length) notes.push(noteHtml(errorsHtml(`마지막으로 찾을 때 오류 ${errors.length}건`, errors), true));
  if (!meta.social.platforms[state.view]) {
    const key = state.view === "youtube" ? "유튜브 Data API 키" : "쓰레드 액세스 토큰";
    const [missing, obj] = state.view === "youtube" ? ["유튜브 API 키가", "를"] : ["쓰레드 토큰이", "을"];
    const how = meta.user.role === "admin" ? `<a href="/settings">설정</a> → 연결 상태에서 <b>${key}</b>${obj} 넣으면 자동으로 찾아와요.` : `관리자에게 ${key} 등록을 요청하세요.`;
    let links = "";
    if (state.view === "threads") {
      const qs = [...new Set(meta.products.flatMap((p) => p.social_queries || []))];
      links = `<div class="links">토큰 없이 직접 보기: ${qs.map((q) => `<a href="https://www.threads.net/search?q=${encodeURIComponent(q)}&serp_type=recent" target="_blank" rel="noopener">${esc(q)} ↗</a>`).join(" ")}</div>`;
    }
    notes.push(noteHtml(`${missing} 없어요. ${how}${links}`));
  }
  $("#notice").innerHTML = notes.join("");
}

function renderResultsNotice() {
  const notes = [];
  const r = meta.track.last_run;
  if (r && r.errors && r.errors.length) notes.push(noteHtml(errorsHtml(`마지막 확인에서 오류 ${r.errors.length}건 (다음 확인 때 다시 시도해요)`, r.errors), true));
  if (!meta.track.youtube) notes.push(noteHtml("유튜브 API 키가 없어 유튜브 댓글은 확인하지 않아요."));
  $("#notice").innerHTML = notes.join("");
}

// ---------------------------------------------------------------- 목록 불러오기
async function loadList(opts = {}) {
  if (state.view === "results") return loadResults();
  if (state.view === "exposure") return loadExposure(opts);
  if (isSocial()) return loadSocial(opts);
  const params = state.redo && state.status === "todo" ? new URLSearchParams({
    product: state.product, category: state.category, status: "todo", sort: state.sort, q: state.q, redo: "1",
  }) : new URLSearchParams({
    product: state.product, category: state.category, status: state.status, sort: state.sort,
    unanswered: state.unanswered ? "1" : "", include_low: state.low ? "1" : "", q: state.q,
    unseen: state.unseen && state.status === "todo" ? "1" : "",
  });
  const data = await api("/api/questions?" + params);
  if (state.view !== "feed") return;
  items = data.items.map((q) => ({ ...q, id: q.doc_id, kind: "question" }));
  renderList(opts);
  // 자동 새로고침 사이에 도착한 초안은 열어 둔 빈 칸에만 표시해요. 직접 쓰다가 지운 칸도 그대로 둬요.
  if (opts.keep && selectedId && itemById(selectedId)?.draft?.trim()) {
    const card = $("#work .work-card[data-has-draft='0']");
    const ta = card?.querySelector(".draft textarea");
    if (card?.dataset.id === selectedId && ta && !ta.value && !ta.dataset.edited &&
        !card.matches(":focus-within") && !card.querySelector("button:disabled")) {
      const work = $("#work");
      const scroll = work.scrollTop;
      openWork(selectedId);
      work.scrollTop = scroll;
    }
  }
}

async function loadSocial(opts = {}) {
  const view = state.view;
  const params = new URLSearchParams({
    platform: view, product: state.product, category: state.category, status: state.sStatus,
    sort: state[sortKey()],
    shorts: view === "youtube" ? state.ytKind : "",
    include_low: state.sLow ? "1" : "", q: state.sQ,
  });
  const data = await api("/api/social?" + params);
  if (state.view !== view) return; // 그사이 다른 화면으로 옮김
  items = data.items.map((q) => ({ ...q, id: q.post_id, kind: "social" }));
  renderList(opts);
}

async function loadExposure(opts = {}) {
  const data = await api("/api/exposure");
  if (state.view !== "exposure") return;
  exposureGroups = data.groups;
  // 같은 글이 여러 검색어에 걸려 있으면 하나로 합침 (상태를 한 곳에서 바꾸려고)
  const byId = new Map();
  for (const g of exposureGroups) {
    for (const q of g.posts) {
      const cur = byId.get(q.doc_id);
      if (cur) { if (!cur.keywords.includes(g.keyword)) cur.keywords.push(g.keyword); continue; }
      byId.set(q.doc_id, { ...q, id: q.doc_id, kind: "question", keywords: [g.keyword] });
    }
  }
  items = [...byId.values()];
  renderTabs();
  renderGroupCounts();
  renderList(opts);
}

// 목록에 보이는 순서대로의 글 id (같은 글이 두 번 나오면 처음 것만)
function rowIds() {
  return [...new Set($$("#list .row[data-id]").map((r) => r.dataset.id))];
}

function emptyHtml() {
  if (state.view === "exposure") {
    if (!meta.exposure.keywords && !meta.exposure.hanja) {
      const how = meta.user.role === "admin"
        ? '<a href="/keywords">검색어 관리</a>에서 메인 키워드(예: 건선)를 넣어 주세요.'
        : "관리자에게 메인 키워드 등록을 요청하세요.";
      return `<div class="empty">상위노출을 확인할 검색어가 없어요.<br><span class="muted">${how}</span></div>`;
    }
    return `<div class="empty">아직 확인 기록이 없어요.<br><span class="muted">[새로고침]을 누르면 검색어마다 지금 위에 뜨는 지식iN 글을 찾아와요.</span></div>`;
  }
  const word = (isSocial() ? state.sQ : state.q).trim();
  if (word) {
    const what = state.view === "youtube" ? "영상" : isSocial() ? "글" : "질문";
    return `<div class="empty"><div class="big">'${esc(word)}' 찾기 결과가 없어요</div>
      <span class="muted">찾기 칸에 글자가 있으면 그 글자가 들어간 ${what}만 보여요.</span><br>
      <button type="button" class="btn" data-clear-search>찾기 글자 지우기</button></div>`;
  }
  if (isSocial()) {
    const view = state.view;
    const name = view === "youtube" ? "영상" : "글";
    if (!meta.social.platforms[view] && view !== "cafe") return `<div class="empty">아직 찾아온 ${name}이 없어요.<br><span class="muted">키를 넣으면 여기에 쌓여요.</span></div>`;
    if (state.sStatus === "todo") {
      const auto = view === "cafe"
        ? (meta.cafe.interval_minutes ? `새 글은 ${meta.cafe.interval_minutes}분마다 자동으로 찾아와요.` : "[새로고침]을 누르면 새로 찾아와요.")
        : meta.social.interval_hours ? `새 ${name}은 ${meta.social.interval_hours}시간마다 자동으로 찾아와요.` : "[새로고침]을 누르면 새로 찾아와요.";
      return `<div class="empty"><div class="big">🎉 할 일을 다 끝냈어요</div><span class="muted">${auto}</span></div>`;
    }
    return `<div class="empty">해당하는 ${name}이 없어요.<br><span class="muted">위의 조건을 바꿔 보세요.</span></div>`;
  }
  if (state.status === "todo" && state.redo) {
    return `<div class="empty"><div class="big">여기에는 다시 답변할 질문이 없어요</div><span class="muted">[다시 답변]을 끄면 다른 질문이 보여요.</span></div>`;
  }
  if (state.status === "todo" && state.unseen) {
    return `<div class="empty"><div class="big">안 본 질문을 다 봤어요</div><span class="muted">[안 본 글만]을 끄면 본 글도 다시 보여요.</span></div>`;
  }
  if (state.status === "todo") {
    return `<div class="empty"><div class="big">🎉 할 일을 다 끝냈어요</div><span class="muted">${meta.interval ? `새 질문은 ${meta.interval}분마다 자동으로 찾아와요.` : "[새로고침]을 누르면 새 질문을 찾아와요."}</span></div>`;
  }
  return `<div class="empty">해당하는 질문이 없어요.<br><span class="muted">위의 조건을 바꿔 보세요.</span></div>`;
}

// keep: 1분마다 새로 받을 때 — 목록만 다시 그리고 작업 칸(쓰던 초안)은 그대로 둠
function renderList(opts = {}) {
  const list = $("#list");
  let html = "";
  if (state.view === "exposure") html = exposureListHtml();
  else if (items.length) html = `<div class="rows">${items.map(isSocial() ? socialRowHtml : rowHtml).join("")}</div>`;
  if (!html) {
    list.innerHTML = emptyHtml();
    if (!opts.keep) { selectedId = null; $("#work").innerHTML = ""; closeSheet(); }
    return;
  }
  list.innerHTML = html;
  const ids = rowIds();
  if (opts.keep) {
    if (selectedId && ids.includes(selectedId)) markSelected();
    else if (!$("#work").innerHTML.trim() && isWide()) selectFirst(ids);
    return;
  }
  if (selectedId && ids.includes(selectedId)) { openWork(selectedId); return; }
  selectedId = null;
  $("#work").innerHTML = "";
  closeSheet();
  if (isWide()) selectFirst(ids);
}

function selectFirst(ids) {
  const first = ids.find((id) => itemById(id)?.status === "new") || ids.find((id) => isTodo(itemById(id))) || ids[0];
  if (first) openWork(first);
}

function markSelected() {
  $$("#list .row.sel").forEach((r) => r.classList.remove("sel"));
  if (!selectedId) return;
  $$("#list .row[data-id]").forEach((r) => { if (r.dataset.id === selectedId) r.classList.add("sel"); });
}

// ---------------------------------------------------------------- 목록 한 줄
// 제품 탭에서 볼 때는 그 제품 기준으로 (1순위가 다른 제품이어도 이 제품에 관련으로 걸린 질문)
function itemInfo(q) {
  const social = q.kind === "social";
  const tabMatch = !social && state.product ? (q.matches || []).find((m) => m.product_id === state.product && m.relevant) : null;
  const p = tabMatch ? productById(state.product) : productById(q.product);
  const bestMatch = tabMatch || (q.matches || []).find((m) => m.product_id === q.product) || (q.matches || [])[0] || {};
  const lowProduct = !q.product ? productById(bestMatch.product_id) : null;
  const terms = (q.matches || []).flatMap((m) => m.terms || []);
  const cats = tabMatch ? (tabMatch.categories || []) : (q.categories || []).length ? q.categories : (bestMatch.categories || []);
  const others = social ? [] : (q.matches || []).filter((m) => m.relevant && m.product_id !== (p ? p.id : q.product))
    .map((m) => productById(m.product_id)?.name).filter(Boolean);
  return { p, lowProduct, bestMatch, terms, cats, others };
}

function productDot(p, lowProduct) {
  if (!p) return `<span class="pdot" style="${lowProduct ? `--c:${esc(lowProduct.color)}` : ""}">관련도 낮음${lowProduct && !state.product ? " · " + esc(lowProduct.name) : ""}</span>`;
  return state.product ? "" : `<span class="pdot" style="--c:${esc(p.color)}">${esc(p.name)}</span>`;
}

function answerText(q) {
  const ans = q.answer_count;
  if (ans === 0) return `<span class="zero" title="아직 답변이 없어요 — 첫 답변이 가장 잘 보여요">답변 없음</span>`;
  if (ans != null) return `<span>답변 ${ans}</span>`;
  return `<span class="unk" title="질문 화면에서 답변 수를 아직 못 읽었어요 — 글을 누르면 바로 확인해요">답변 수 확인 전</span>`;
}

function statusLabel(q, social) {
  const by = meta.auth && q.status_by ? ` · ${esc(personName(q.status_by))}` : "";
  if (q.status === "answered") return `<b>${social ? "댓글" : "답변"} 완료${by}</b>${doneTime(q.status_changed_at)}`;
  if (q.status === "skipped") return `<b>건너뜀${by}</b>${doneTime(q.status_changed_at)}`;
  const redo = q.redo ? '<span class="redo-txt" title="전에 올린 답변이 지워져서 다시 답변할 질문이에요">다시 답변</span>' : "";
  // 다른 사람이 이미 열어본 글: 같은 질문에 두 명이 답하지 않도록 표시
  if (q.status === "opened" && meta.auth && q.status_by && q.status_by !== myName()) {
    return `${redo}<span class="busy-txt" title="${esc(personName(q.status_by))} 님이 이 글을 열어봤어요">${esc(personName(q.status_by))} 확인 중</span>`;
  }
  if (q.status === "opened") return `${redo}<span>열어봄</span>`;
  return redo;
}

const isRecent = (q, hours) => q.status === "new" && q.first_seen && (Date.now() - new Date(q.first_seen).getTime()) < hours * 3600 * 1000;

function rowHtml(q) {
  const { p, lowProduct } = itemInfo(q);
  const done = q.status === "answered" || q.status === "skipped";
  const time = q.asked_at ? relTime(q.asked_at) : `수집 ${relTime(q.first_seen)}`;
  // 본 글 표시는 할 일 목록에서만 (직원마다 따로): 안 본 글 = 초록 점 + 굵은 제목, 본 글 = 회색 제목
  const look = done ? "done" : q.seen ? "seen" : "unseen";
  const seenTxt = q.seen && q.status === "new" ? '<span class="seen-txt">본 글</span>' : "";
  const draftTxt = !done && q.draft?.trim() ? '<b class="ok-txt">초안 있음</b>' : "";
  return `
  <button type="button" class="row ${q.id === selectedId ? "sel" : ""} ${look} ${!q.product ? "low" : ""}" data-id="${esc(q.id)}">
    ${look === "unseen" ? '<span class="unseen-dot" aria-hidden="true"></span>' : ""}<span class="r-title">${look === "unseen" ? '<span class="sr">안 본 글: </span>' : ""}${esc(q.title)}</span>
    <span class="r-meta">${productDot(p, lowProduct)}${answerText(q)}<span>${time}</span>${draftTxt}${isRecent(q, 3) ? '<span class="new-txt">새 글</span>' : ""}${statusLabel(q)}${seenTxt}</span>
  </button>`;
}

// 쓰레드는 제목이 없으니 첫 줄을 제목처럼
function socialTitleBody(q) {
  let title = q.title, body = q.body || "";
  if (q.platform !== "youtube") {
    const i = body.indexOf("\n");
    title = i >= 0 ? body.slice(0, i) : body;
    body = i >= 0 ? body.slice(i + 1) : "";
    if (title.length > 90) { body = title.slice(90) + (body ? "\n" + body : ""); title = title.slice(0, 90) + "…"; }
    if (q.platform === "cafe" && q.title) { title = q.title; body = q.body || ""; }
  }
  return { title: title || "(내용 없음)", body: body.trim() };
}

function socialRowHtml(q) {
  const { p, lowProduct } = itemInfo(q);
  const yt = q.platform === "youtube";
  const done = q.status === "answered" || q.status === "skipped";
  const { title } = socialTitleBody(q);
  const stats = yt ? [
    `<span title="조회수 ${q.views == null ? "?" : num(q.views)}회">조회 ${compactNum(q.views)}</span>`,
    q.comments != null ? `<span class="${q.comments < 5 ? "zero" : ""}" title="댓글 수">댓글 ${compactNum(q.comments)}</span>` : "",
  ].join("") : "";
  const thumb = yt && q.thumbnail ? `<span class="thumb"><img src="${esc(q.thumbnail)}" alt="" loading="lazy">${q.duration ? `<span class="dur">${durationText(q.duration)}</span>` : ""}</span>` : "";
  return `
  <button type="button" class="row ${thumb ? "has-thumb" : ""} ${q.id === selectedId ? "sel" : ""} ${q.status === "opened" ? "opened" : ""} ${done ? "done" : ""} ${!q.product ? "low" : ""}" data-id="${esc(q.id)}">
    ${thumb}
    <span class="r-main">
      <span class="r-title">${q.is_short ? '<span class="short-tag">숏츠</span>' : ""}${esc(title)}</span>
      <span class="r-meta">${productDot(p, lowProduct)}${stats}${q.author ? `<span>${q.platform === "threads" ? "@" : ""}${esc(q.author)}</span>` : ""}<span>${q.published_at ? relTime(q.published_at) : `수집 ${relTime(q.first_seen)}`}</span>${isRecent(q, 6) ? '<span class="new-txt">새 글</span>' : ""}${statusLabel(q, true)}</span>
    </span>
  </button>`;
}

// ---------------------------------------------------------------- 상위노출: 검색어별 묶음
function bestRank(q) {
  let best = null;
  for (const s of meta.exposure.sources) {
    const r = q.ranks?.[s.id];
    if (r != null && (!best || r < best.rank)) best = { rank: r, src: s };
  }
  return best;
}

function rankChange(q, srcId) {
  if (!q.prev_ranks || !(srcId in q.prev_ranks)) return "";
  const prev = q.prev_ranks[srcId], rank = q.ranks[srcId];
  if (prev == null) return ' <span class="rk-new">새로 뜸</span>';
  if (prev > rank) return ` <span class="rk-up">▲${prev - rank}</span>`;
  if (prev < rank) return ` <span class="rk-down">▼${rank - prev}</span>`;
  return "";
}

function xStateHtml(it) {
  const by = meta.auth && it.status_by ? ` · ${esc(personName(it.status_by))}` : "";
  if (it.status === "answered") return `<span class="r-state muted">완료${by}</span>`;
  if (it.status === "skipped") return `<span class="r-state muted">건너뜀${by}</span>`;
  if (it.status === "opened" && meta.auth && it.status_by && it.status_by !== myName()) return `<span class="r-state muted busy-txt">${esc(personName(it.status_by))} 확인 중</span>`;
  if (it.status === "opened") return `<span class="r-state muted">열어봄</span>`;
  return `<span class="r-state">답할 수 있어요</span>`;
}

function xrowHtml(q, extra) {
  const it = itemById(q.doc_id) || q;
  const best = bestRank(q);
  const done = it.status === "answered" || it.status === "skipped";
  const bits = [
    best ? `${esc(best.src.name)}${rankChange(q, best.src.id)}` : "",
    q.answer_count != null ? `답변 ${q.answer_count}` : "답변 수 확인 전",
    q.asked_at ? `${shortDate(q.asked_at)} 작성` : "",
    q.views != null ? `조회 ${num(q.views)}` : "",
    extra || "",
  ].filter(Boolean);
  return `
  <button type="button" class="row xrow ${done ? "done" : ""} ${q.doc_id === selectedId ? "sel" : ""}" data-id="${esc(q.doc_id)}">
    <span class="rank-num" title="${best ? `${esc(best.src.name)}에서 위에서 ${best.rank}번째` : ""}">${best ? best.rank : "-"}</span>
    <span class="r-main"><span class="r-title">${esc(q.title)}</span><span class="r-meta">${bits.map((b) => `<span>${b}</span>`).join("")}</span></span>
    ${xStateHtml(it)}
  </button>`;
}

function exposureListHtml() {
  if (!exposureGroups || !exposureGroups.length) return "";
  const groups = exposureGroups.filter((g) => !state.product || g.product === state.product);
  const keep = (q) => !state.expUnanswered || isTodo(itemById(q.doc_id) || q);
  if (state.expMode === "views") {
    const posts = [];
    const seen = new Set();
    for (const g of groups) for (const q of g.posts) if (!seen.has(q.doc_id) && keep(q)) { seen.add(q.doc_id); posts.push(q); }
    posts.sort((a, b) => (b.views ?? -1) - (a.views ?? -1));
    const top = posts.slice(0, 300);
    if (!top.length) return `<div class="empty"><div class="big">🎉 상위노출 글을 다 끝냈어요</div></div>`;
    return `<p class="flat-note">검색어 ${groups.length}개에서 찾은 글 ${num(posts.length)}개 · 조회수 높은 순${posts.length > 300 ? " (위 300개)" : ""}</p>`
      + `<div class="rows">${top.map((q) => {
        const kws = itemById(q.doc_id)?.keywords || [];
        return xrowHtml(q, `<span class="kw-chip">검색어 ${esc(kws.slice(0, 2).join(", "))}${kws.length > 2 ? ` 외 ${kws.length - 2}개` : ""}</span>`);
      }).join("")}</div>`;
  }
  const visible = [], rest = [];
  for (const g of groups) {
    const posts = g.posts.filter(keep);
    (posts.length ? visible : rest).push({ g, posts });
  }
  let html = visible.map(({ g, posts }) => groupHtml(g, posts)).join("");
  if (!visible.length) html = `<div class="empty"><div class="big">🎉 상위노출 글을 다 끝냈어요</div><span class="muted">새 글은 다음 확인 때 다시 찾아와요.</span></div>`;
  if (rest.length) {
    html += `<details class="kw-rest"><summary>${state.expUnanswered ? "글이 없거나 다 끝낸" : "지금 위에 뜨는 지식iN 글이 없는"} 검색어 ${num(rest.length)}개</summary><p>`
      + rest.map(({ g }) => `<a href="https://search.naver.com/search.naver?query=${encodeURIComponent(g.keyword)}" target="_blank" rel="noopener">${esc(g.keyword)}</a>`).join(" · ")
      + "</p></details>";
  }
  return html;
}

function groupHtml(g, posts) {
  const p = productById(g.product);
  const all = g.posts.map((q) => itemById(q.doc_id) || q);
  const done = all.filter((q) => q.status === "answered").length;
  const pct = all.length ? Math.round((done / all.length) * 100) : 0;
  const errs = meta.exposure.sources.filter((s) => g.sources?.[s.id]?.error)
    .map((s) => `<span class="src err" title="${esc(g.sources[s.id].error)}">${esc(s.name)} 오류</span>`).join("");
  return `
  <section class="kw-group">
    <header class="kw-head">
      <h2><a href="https://search.naver.com/search.naver?query=${encodeURIComponent(g.keyword)}" target="_blank" rel="noopener" title="네이버에서 직접 검색해 보기">${esc(g.keyword)}</a></h2>
      ${p && !state.product ? `<span class="pdot" style="--c:${esc(p.color)}">${esc(p.name)}</span>` : ""}
      ${g.hanja ? '<span class="tag" title="[검색어 관리] > 한자 검색어 (통합검색에서 돌아가며 확인)">한자</span>' : ""}
      <span class="where">· ${relTime(g.checked_at)} 확인</span>${errs}
      <span class="kw-mine" title="이 검색어로 위에 뜨는 글 중 우리가 답변한 글">내 답변 <span class="bar" style="--p:${pct}%"><i></i></span><b>${done}</b> / ${all.length}</span>
    </header>
    ${posts.map((q) => xrowHtml(q)).join("")}
  </section>`;
}

// ---------------------------------------------------------------- 오른쪽 작업 칸
function openWork(id, { show = false } = {}) {
  const q = itemById(id);
  if (!q) return;
  selectedId = id;
  markSelected();
  const work = $("#work");
  work.innerHTML = workHtml(q);
  work.scrollTop = 0;
  if (show && !isWide()) document.body.classList.add("working");
  if (state.view === "feed" || state.view === "exposure") refreshDetail(q);
}

function closeSheet() {
  document.body.classList.remove("working");
}

function cardData(q) {
  return `data-status="${esc(q.status)}" data-has-draft="${(q.draft || "").trim() ? 1 : 0}"`;
}

function workHtml(q) {
  const social = q.kind === "social";
  const exp = state.view === "exposure";
  const yt = q.platform === "youtube";
  const noun = social ? "댓글" : "답변";
  const what = social ? (yt ? "영상" : "글") : "질문";
  const { p, lowProduct, terms, cats, others } = itemInfo(q);
  const ids = rowIds();
  const pos = ids.indexOf(q.id);
  const done = q.status === "answered" || q.status === "skipped";
  let title = q.title, body = q.body || q.snippet || "";
  if (social) ({ title, body } = socialTitleBody(q));

  // 위 한 줄: 제품 · #주제 · 오른쪽에 조회·시각
  const right = [];
  if (yt) right.push(`조회 ${compactNum(q.views)}`);
  else if (q.views != null) right.push(`조회 ${num(q.views)}`);
  if (q.reward) right.push(`내공 ${q.reward}`);
  right.push(q.asked_at ? `${relTime(q.asked_at)} 작성` : q.published_at ? relTime(q.published_at) : `수집 ${relTime(q.first_seen)}`);
  const pName = p ? `<span class="pdot" style="--c:${esc(p.color)}">${esc(p.name)}</span>`
    : `<span class="pdot" style="${lowProduct ? `--c:${esc(lowProduct.color)}` : ""}">관련도 낮음${lowProduct ? " · " + esc(lowProduct.name) : ""}</span>`;

  // 더 알아둘 것
  const facts = [];
  if (exp) {
    const ranks = meta.exposure.sources.filter((s) => q.ranks?.[s.id] != null)
      .map((s) => `${esc(s.name)} <b>${q.ranks[s.id]}위</b>${rankChange(q, s.id)}`);
    if (ranks.length) facts.push(ranks.join(" · "));
    if (q.keywords?.length) facts.push(`검색어 ${esc(q.keywords.join(", "))}`);
    if (q.views_per_day != null) facts.push(`${q.views_per_day_kind === "recent" ? "최근 하루" : "하루 평균"} 조회 +${num(Math.round(q.views_per_day))}`);
  }
  if (social) {
    if (q.author) facts.push(q.author_url ? `<a href="${esc(q.author_url)}" target="_blank" rel="noopener">${q.platform === "threads" ? "@" : ""}${esc(q.author)}</a>` : esc(q.author));
    if (yt && q.comments != null) facts.push(`댓글 ${compactNum(q.comments)}`);
    if (yt && q.likes != null) facts.push(`♥ ${compactNum(q.likes)}`);
  }
  if (others.length) facts.push(`${esc(others.join(", "))}에도 해당`);

  // 지금 달면 어떤지 (행동을 돕는 한 줄)
  const hint = social ? (yt && q.comments != null && q.comments < 5 ? '<p class="hint good">댓글이 적어요 — 지금 달면 잘 보여요</p>' : "")
    : answerHint(q);
  const busy = q.status === "opened" && meta.auth && q.status_by && q.status_by !== myName()
    ? `<p class="callout"><b>${esc(personName(q.status_by))}</b>님이 이 ${what}을 열어봤어요. 같은 ${what}에 두 명이 ${noun}을 달지 않게 확인해 주세요.</p>` : "";
  const low = !q.product ? `<p class="callout">관련도가 낮은 ${what}이에요. 우리 제품과 맞는지 먼저 확인해 주세요.</p>` : "";

  const redo = q.redo && !done ? `<div class="callout redo-note"><b>전에 올린 답변이 지워진 질문이에요.</b>
      질문을 열어 정말 없는지 먼저 봐 주세요. 똑같은 글은 또 지워질 수 있으니 새로 써 주세요.
      ${q.old_answer ? `<details><summary>전에 올린 답변 보기</summary><p>${esc(q.old_answer)}</p></details>` : ""}</div>` : "";

  const thumb = yt && q.thumbnail
    ? `<a class="w-thumb" href="${esc(q.url)}" target="_blank" rel="noopener" data-open><img src="${esc(q.thumbnail)}" alt="">${q.duration ? `<span class="dur">${durationText(q.duration)}</span>` : ""}</a>` : "";

  return `
  <article class="card work-card" data-id="${esc(q.id)}" data-kind="${q.kind}" ${cardData(q)}>
    <div class="w-top">
      <button type="button" class="back" data-act="close">← 목록</button>
      ${pos >= 0 ? `<span class="muted">${pos + 1} / ${ids.length}</span>` : ""}
    </div>
    <div class="w-meta">${pName}${cats.map((c) => `<span>#${esc(c)}</span>`).join("")}<span class="w-right">${right.join(" · ")}</span></div>
    ${thumb}
    <h2 class="w-title"><a class="title" href="${esc(q.url)}" target="_blank" rel="noopener" data-open title="누르면 새 창으로 열려요">${q.is_short ? '<span class="short-tag">숏츠</span>' : ""}${esc(title || "(제목 없음)")}<span class="ext">새 창 ↗</span></a></h2>
    ${facts.length ? `<div class="w-facts">${facts.map((f) => `<span>${f}</span>`).join("")}</div>` : ""}
    ${body ? `<p class="w-body">${emph(body, terms)}</p>` : ""}
    <div class="w-hint">${hint}</div>${redo}${busy}${low}
    ${draftHtml(q, social, what, noun, done)}
    ${done ? doneHtml(q, noun) : stepsHtml(q, what, noun)}
    ${!social && state.view === "feed" && q.seen && !done ? '<p class="w-seen">내 목록에서 본 글로 표시됨 <button type="button" class="linkish" data-act="unseen" title="목록에서 다시 초록 점(안 본 글)으로 보여요">안 본 글로 되돌리기</button></p>' : ""}
  </article>`;
}

// 답변 수에 따라 지금 달면 어떤지 (모르면 '확인 중')
function answerHint(q) {
  if (q.answer_count === 0) return '<p class="hint good">아직 답변이 없어요 — 먼저 달면 맨 위에 보여요</p>';
  if (q.answer_count > 0) return `<p class="hint">이미 답변 ${q.answer_count}개 · 좋아요가 많은 답변이 위로 가요</p>`;
  if (refreshing.has(q.id)) return '<p class="hint">답변 수 확인 중…</p>';
  if (refreshTried.has(q.id)) return '<p class="hint">답변 수를 아직 못 읽었어요 — 새 창으로 열어 직접 확인해 주세요</p>';
  return "";
}

// ---------------------------------------------------------------- 본 글 · 답변 수 바로 확인
const refreshTried = new Set(); // 이 화면에서 한 번 확인한 글 (같은 글을 여러 번 읽지 않게)
const refreshing = new Set();

// 목록에서 직접 누른 질문 → 본 글 (직원마다 따로, 서버에 저장)
function markSeen(q, seen = true) {
  if (!q || q.kind !== "question" || !!q.seen === seen) return;
  q.seen = seen;
  api(`/api/questions/${encodeURIComponent(q.doc_id)}/seen`, { seen }).catch(() => {});
  if (state.view === "feed") setRowsStatus(q.id);
}

// 답변 수를 아직 모르는 질문을 열면 그 질문 화면을 바로 한 번 읽어 채움
async function refreshDetail(q) {
  if (!q || q.kind !== "question" || q.answer_count != null || refreshTried.has(q.id)) return;
  refreshTried.add(q.id);
  refreshing.add(q.id);
  paintWorkDetail(q);
  let data = null;
  try { data = await api(`/api/questions/${encodeURIComponent(q.doc_id)}/refresh`, {}); } catch (e) { /* 다음에 다시 */ }
  refreshing.delete(q.id);
  const fresh = data && data.item;
  if (fresh) {
    const keys = ["title", "body", "answer_count", "asked_at", "reward", "detail_fetched_at", "product", "score", "categories", "matches", "priority"];
    const targets = [itemById(q.id)].filter(Boolean);
    for (const g of exposureGroups || []) for (const x of g.posts) if (x.doc_id === q.doc_id) targets.push(x);
    for (const t of targets) for (const k of keys) if (k in fresh) t[k] = fresh[k];
    renderList({ keep: true });
    markSelected();
  }
  paintWorkDetail(itemById(q.id) || q);
}

// 작업 칸 전체를 다시 그리지 않고 (쓰던 초안 보존) 제목·본문·답변 수 안내만 고침
function paintWorkDetail(q) {
  const card = $(`#work .work-card[data-id="${CSS.escape(q.id)}"]`);
  if (!card) return;
  const box = card.querySelector(".w-hint");
  if (box) box.innerHTML = answerHint(q);
  const a = card.querySelector(".w-title .title");
  if (a && q.title && a.firstChild && a.firstChild.nodeType === Node.TEXT_NODE) a.firstChild.textContent = q.title;
  const body = card.querySelector(".w-body");
  if (body && q.body) body.innerHTML = emph(q.body, itemInfo(q).terms);
}

function draftHtml(q, social, what, noun, done) {
  const ai = meta.ai.enabled;
  const hasDraft = !!(q.draft || "").trim();
  const limit = social ? 0 : (productById(q.product)?.max_bytes || 0);
  if (done && !hasDraft) return "";
  const head = ai
    ? `<div class="d-head"><b>AI 초안</b><span class="muted">읽고 고친 뒤 올리세요</span>${hasDraft && !done ? '<button type="button" class="btn small" data-act="regen">다시 쓰기</button>' : ""}</div>`
    : `<div class="d-head"><b>올릴 ${noun}</b><span class="muted">여기에 쓰면 복사해서 바로 붙여넣을 수 있어요</span></div>`;
  const make = ai && !hasDraft && !done
    ? `<div class="d-empty"><button type="button" class="btn primary big" data-act="draft">AI 초안 쓰기</button><span class="muted">10초쯤 걸려요. 아래 칸에 직접 써도 돼요.</span></div>` : "";
  return `
    <div class="draft">
      ${head}${make}
      <textarea spellcheck="false" aria-label="${ai ? "AI 초안" : `올릴 ${noun}`}" placeholder="여기에 ${noun}을 쓰거나 붙여넣어도 돼요">${esc(q.draft || "")}</textarea>
      <div class="calc-slot">${social ? "" : calcBoxHtml(q.draft_calc)}</div>
      ${limit ? `<div class="bytes-box" data-limit="${limit}">${bytesHtml(q.draft, limit)}</div>` : ""}
    </div>`;
}

// 한 번에 큰 버튼 하나만 초록: 초안 → ① 복사하고 열기 → ② 달았어요
function stepsHtml(q, what, noun) {
  const hasDraft = !!(q.draft || "").trim();
  const mine = q.status === "opened" && (!meta.auth || !q.status_by || q.status_by === myName());
  const stage = mine ? 2 : (!hasDraft && meta.ai.enabled) ? 0 : 1;
  return `
    <div class="steps">
      <div class="step ${stage <= 1 ? "now" : ""}" data-step="1"><span class="num">1</span>
        <button type="button" class="btn big grow ${stage === 1 ? "primary" : ""}" data-act="copy-open" data-what="${what}">${hasDraft ? `복사하고 ${what} 열기` : `${what} 열기`}</button>
        <button type="button" class="btn big" data-act="copy">복사만</button>
      </div>
      <div class="step ${stage === 2 ? "now" : ""}" data-step="2"><span class="num">2</span>
        <button type="button" class="btn big grow ${stage === 2 ? "primary" : "outline"}" data-act="answered" title="${noun}을 올렸으면 눌러 주세요. [작업 결과]에서 계속 보이는지 매일 확인해요">올렸어요 — ${noun} 달았어요</button>
        <button type="button" class="linkbtn" data-act="skipped" title="${noun}을 달지 않을 글 — 목록에서 빠져요 (되돌리기 가능)">건너뛰기</button>
      </div>
      <p class="note">눌러도 10초 안에 되돌릴 수 있어요. 완료하면 다음 ${what}이 바로 열려요.</p>
    </div>`;
}

function doneHtml(q, noun) {
  const by = meta.auth && q.status_by ? ` · ${esc(personName(q.status_by))}` : "";
  return `
    <div class="done-box">
      <span><b>${q.status === "answered" ? `${noun} 완료` : "건너뜀"}</b>${by} ${doneTime(q.status_changed_at)}</span>
      <button type="button" class="btn" data-act="opened">할 일로 되돌리기</button>
    </div>`;
}

// 지식iN 글자 수 세는 방식: 한글 등 2byte, 영문·숫자·공백 1byte, 줄바꿈 2byte
function answerBytes(text) {
  let n = 0;
  for (const c of (text || "").trim()) n += (c.charCodeAt(0) > 127 || c === "\n") ? 2 : 1;
  return n;
}

function bytesHtml(text, limit) {
  if (!limit) return "";
  const n = answerBytes(text);
  return `<span class="bytes ${n > limit ? "over" : ""}" title="한글 1자 2byte, 영문·숫자·공백 1byte">${num(n)} / ${num(limit)} byte${n > limit ? " · 너무 길어요" : ""}</span>`;
}

// 명연당 계산 결과 (AI 초안이 쓴 사주·이름 계산) — 직원이 만세력·한자 사전과 바로 대조
function calcBoxHtml(calc) {
  if (!calc || (!calc.warning && !(calc.rows || []).length)) return "";
  const rows = (calc.rows || []).map((r) => `
      <div class="calc-row ${r.kind === "error" ? "err" : ""}"><b>${esc(r.title)}</b>${r.lines.map((l) => `<div>${esc(l)}</div>`).join("")}</div>`).join("");
  return `
      <details class="calc-box" open>
        <summary>${calc.warning ? "⚠ " : ""}명연당 계산 결과 ${rows ? `<span class="muted">(초안의 사주·한자 값은 이 결과로 썼어요)</span>` : ""}</summary>
        ${calc.warning ? `<p class="calc-warn">${esc(calc.warning)}</p>` : ""}
        ${rows || `<p class="muted">계산한 것이 없어요 (생년월일·한자가 없는 질문)</p>`}
      </details>`;
}

// ---------------------------------------------------------------- 작업 결과
function resultBucket(i) {
  const st = i.check?.state;
  if (st === "visible") return "visible";
  if (st === "missing" || st === "gone" || st === "comments_off") return "problem";
  return "unknown";
}

const isDropped = (i) => i.platform === "kin" && i.check?.rank && i.check.prev_rank && i.check.rank > i.check.prev_rank;
const isLowRank = (i) => i.platform === "kin" && i.check?.state === "visible" && i.check.rank > 3;

function filteredResults(byProduct = true, byState = true) {
  return (resultItems || []).filter((i) =>
    (!byProduct || !state.product || i.product === state.product)
    && (!state.rPlatform || i.platform === state.rPlatform)
    && (!byState || !state.rState || (state.rState === "dropped" ? isDropped(i) : state.rState === "low" ? isLowRank(i) : resultBucket(i) === state.rState))
    && (!state.rBy || i.status_by === state.rBy));
}

// 지워진 지식iN 답변 → 새 질문에 다시 넣기 (질문 자체가 삭제된 글은 다시 답변할 수 없어 뺌)
const canRedo = (i) => i.platform === "kin" && i.check?.state === "missing";

function renderRedoBar() {
  const n = filteredResults(true, false).filter(canRedo).length;
  const bar = $("#redo-bar");
  bar.hidden = !n && !meta.redo;
  bar.innerHTML = (n ? `<div><span><b>지워진 지식iN 답변 ${num(n)}개</b>를 다시 답변할 수 있어요. 질문이 삭제된 글은 빠져요.</span>
      <button type="button" class="btn small primary" data-redo-all>새 질문에 다시 넣기</button></div>` : "")
    + (meta.redo ? `<div><span>다시 답변할 질문 <b>${num(meta.redo)}개</b>가 [지식iN 새 질문]에 있어요.</span>
      <button type="button" class="btn small" data-redo-go>보러 가기</button></div>` : "");
}

async function redoAnswers(ids) {
  const { ids: moved } = await api("/api/results/redo", { ids });
  const again = async () => { await loadResults(); await loadMeta(); };
  toast(moved.length ? `${num(moved.length)}개를 [지식iN 새 질문]에 다시 넣었어요` : "다시 넣을 수 있는 글이 없어요", moved.length ? async () => {
    const { ids: back } = await api("/api/results/redo", { ids: moved, undo: true });
    toast(back.length === moved.length ? "되돌렸어요" : `${num(back.length)}개를 되돌렸어요. 나머지는 그사이 누가 열어서 그대로 뒀어요`);
    await again();
  } : null);
  await again();
}

function goRedo() {
  state.redo = true;
  state.product = state.category = "";
  switchView("feed");
  renderRedoToggle();
  if (state.status !== "todo") $('#f-status [data-v="todo"]').click();
}

async function loadResults() {
  const data = await api("/api/results");
  if (state.view !== "results") return;
  resultItems = data.items;
  renderTabs();
  renderGroupCounts();
  renderResultsTools();
  renderResultList();
}

// 채널 버튼: [모든 채널] [지식iN] [카페] … (제품 버튼 위). 숫자는 완료한 글 수
const RESULT_CHANNELS = [["", "모든 채널"], ["kin", "지식iN"], ["cafe", "카페"], ["youtube", "유튜브"], ["threads", "쓰레드"], ["clip", "네이버 클립"]];
function renderChannels() {
  const mine = (resultItems || []).filter((i) => !state.rBy || i.status_by === state.rBy);
  if (!RESULT_CHANNELS.some(([v]) => v === state.rPlatform)) state.rPlatform = "";
  $("#channels").innerHTML = RESULT_CHANNELS.map(([v, label]) => {
    const on = v === state.rPlatform;
    const n = v ? mine.filter((i) => i.platform === v).length : mine.length;
    return `<button type="button" class="ch-btn ${on ? "on" : ""}" data-channel="${v}" aria-pressed="${on}">${label}${resultItems ? ` <span class="n">${num(n)}</span>` : ""}</button>`;
  }).join("");
}

function setChannel(v) {
  if (!resultItems) return;
  state.rPlatform = v;
  // 고른 제품이 이 채널에 하나도 없으면 [전체]로 — 빈 화면만 보이지 않게
  if (state.product && !filteredResults(true, false).length) state.product = state.category = "";
  resultLimit = 200;
  saveFilters();
  renderTabs(); renderResultsTools(); renderResultList();
}

const noTextSaved = (i) => i.check ? i.check.state === "no_text" : (i.platform === "kin" || i.platform === "youtube") && !(i.draft || "").trim();

function renderResultsTools() {
  if (!resultItems || !meta) return;
  renderChannels();
  renderRedoBar();
  const base = filteredResults(true, false);
  const n = { problem: 0, visible: 0, unknown: 0, dropped: 0, low: 0 };
  base.forEach((i) => { n[resultBucket(i)]++; if (isDropped(i)) n.dropped++; if (isLowRank(i)) n.low++; });
  for (const k of ["problem", "dropped", "visible", "unknown"]) $(`#r-state [data-n="${k}"]`).textContent = num(n[k]);
  $("#r-state .kpi.k-bad").classList.toggle("has", n.problem > 0);
  $('#r-state [data-sub="problem"]').textContent = n.problem ? "삭제·숨김 의심 — 먼저 보세요" : "지금은 없어요";
  const noText = base.filter(noTextSaved).length;
  $('#r-state [data-sub="unknown"]').textContent = noText ? `${num(noText)}개는 올린 내용이 없어 못 찾아요` : meta.track.hour < 0 ? "자동 확인 꺼짐" : `다음 확인 ${untilTime(meta.track.next_at) || "-"}`;
  $$("#r-state .kpi").forEach((b) => {
    b.classList.toggle("on", b.dataset.v === state.rState);
    b.setAttribute("aria-pressed", b.dataset.v === state.rState ? "true" : "false");
  });
  const label = { problem: "안 보임", dropped: "순서 밀림", visible: "노출 중", unknown: "확인 전", low: "4번째 이하" }[state.rState];
  $("#results-count").innerHTML = `${num(filteredResults().length)}개 · 최근 완료 순`
    + (label ? ` · <b>${label}</b>만 보는 중 <button type="button" class="linkish" data-v="">모두 보기</button>` : "");
  $("#rank-line").innerHTML = kinRankSummary(base, n.low);
  const sel = $("#r-by");
  $("#r-by-wrap").hidden = !meta.auth;
  if (meta.auth && !sel.options.length) {
    sel.innerHTML = `<option value="">모든 사람</option>` + Object.entries(meta.people || {}).filter(([u]) => u)
      .map(([u, nm]) => `<option value="${esc(u)}">${esc(nm)}</option>`).join("");
    sel.value = state.rBy;
  }
}

function kinRankSummary(list, low) {
  const ranked = list.filter((i) => i.platform === "kin" && i.check?.state === "visible" && i.check.rank);
  if (!ranked.length) return "";
  let first = 0, top3 = 0;
  for (const i of ranked) { if (i.check.rank === 1) first++; else if (i.check.rank <= 3) top3++; }
  return `지식iN 답변 순서: 1번째 <b>${first}</b> · 2~3번째 <b>${top3}</b> · `
    + (low ? `<button type="button" class="linkish" data-v="low" title="4번째 이하로 밀려 있는 답변만 보기">4번째 이하 <b class="bad-txt">${low}</b></button>` : "4번째 이하 <b>0</b>");
}

function renderResultList() {
  const list = $("#list");
  const shown = filteredResults();
  if (!shown.length) {
    list.innerHTML = resultItems.length
      ? `<div class="empty">조건에 맞는 글이 없어요.</div>`
      : `<div class="empty">아직 완료한 답변·댓글이 없어요.<br><span class="muted">[답변 달았어요]를 누른 글이 여기에 모이고, 매일 계속 보이는지 확인해요.</span></div>`;
    return;
  }
  const more = shown.length - resultLimit;
  list.innerHTML = `<div class="res-rows">${shown.slice(0, resultLimit).map(resultCardHtml).join("")}</div>`
    + (more > 0 ? `<p style="text-align:center"><button type="button" class="btn" data-act="more-results">더 보기 (${num(more)}개 남음)</button></p>` : "");
}

function resultState(i) {
  const c = i.check;
  if (!c) {
    if (i.platform === "cafe") return ["st-none", "자동 확인 안 함", "카페 댓글은 회원만 볼 수 있어서요"];
    if (i.platform === "threads") return ["st-none", "자동 확인 안 함", "쓰레드는 아직 확인할 수 없어요"];
    if (i.platform === "clip") return ["st-none", "자동 확인 안 함", "네이버 클립 댓글은 아직 확인할 수 없어요"];
    return ["st-none", "확인 전", `다음 확인 ${untilTime(meta.track.next_at) || "-"}`];
  }
  if (c.state === "visible") {
    const sub = [];
    if (i.platform === "kin" && c.rank) sub.push(`답변 ${c.rank}번째${c.total ? ` / ${c.total}개` : ""}`);
    else if (c.rank) sub.push(`인기 댓글 ${c.rank}위`);
    if (c.visible_days > 1) sub.push(`${c.visible_days}일째`);
    return ["st-ok", c.adopted ? "채택됨 · 노출 중" : "노출 중", sub.join(" · ")];
  }
  if (c.state === "missing") return ["st-bad", "안 보임", i.platform === "kin" ? `${esc(c.note || "질문에 내 답변이 없어요")} · 삭제·숨김 의심` : "공개 댓글에 없어요 · 삭제·숨김 의심"];
  if (c.state === "gone") return ["st-bad", c.note ? "원글 안 열림" : "원글 삭제됨", esc(c.note || "")];
  if (c.state === "comments_off") return ["st-bad", "댓글 막힘", ""];
  if (c.state === "no_text") return ["st-none", "확인 불가", esc(c.note || "올린 내용이 있어야 찾을 수 있어요")];
  return ["st-none", esc(c.state), ""];
}

// 지식iN: 지난 확인보다 밀렸는지 + 좋아요
function resultDetail(i) {
  const c = i.check;
  const out = [];
  if (!c) return out;
  if (c.state === "visible") {
    if (i.platform === "kin") {
      if (c.prev_rank && c.rank > c.prev_rank) out.push(`<b class="bad-txt" title="지난 확인 ${c.prev_rank}번째">▼ ${c.rank - c.prev_rank}칸 밀림</b>`);
      else if (c.prev_rank && c.rank < c.prev_rank) out.push(`<b class="ok-txt" title="지난 확인 ${c.prev_rank}번째">▲ ${c.prev_rank - c.rank}칸 올라감</b>`);
      if (c.likes != null || c.top_likes != null) {
        const behind = c.likes != null && c.top_likes != null && c.top_likes > c.likes;
        out.push(`<span class="${behind ? "bad-txt" : ""}" title="좋아요가 다른 답변 최고보다 적으면 그 답변이 위에 있어요">내 좋아요 ${c.likes ?? "?"}${c.top_likes != null ? ` · 다른 답변 최고 ${c.top_likes}` : ""}</span>`);
      }
    } else {
      if (c.likes != null) out.push(`<span title="내 댓글 좋아요">♥ ${compactNum(c.likes)}</span>`);
    }
    if (c.replies) out.push(`<span title="내 댓글에 달린 답글">답글 ${c.replies}</span>`);
    if (c.note) out.push(`<span>${esc(c.note)}</span>`);
  }
  if (c.state !== "visible" && c.prev_state === "visible") out.push(`<b class="bad-txt">지난 확인까지는 보였음</b>`);
  out.push(`<span>${relTime(c.checked_at)} 확인</span>`);
  return out;
}

function resultCardHtml(i) {
  // 수집을 멈춘 제품의 예전 작업도 제품 이름을 보여줌
  const p = productById(i.product) || (meta.paused_products || []).find((x) => x.id === i.product);
  const ch = { kin: "지식iN", youtube: "유튜브", threads: "쓰레드", cafe: "카페", clip: "네이버 클립" }[i.platform] || i.platform;
  const noun = i.platform === "kin" ? "답변" : "댓글";
  const by = meta.auth && i.status_by ? `<span>${esc(personName(i.status_by))}</span>` : "";
  const [cls, label, sub] = resultState(i);
  const detail = resultDetail(i);
  const hasText = !!(i.draft || "").trim();
  const noText = i.check?.state === "no_text" || (!i.check && !hasText && i.platform !== "threads");
  const exp = i.exposure ? `<span title="[상위노출 글] 검색어 중 가장 높은 순위">검색 '${esc(i.exposure.keyword)}' ${i.exposure.rank}위</span>` : "";
  return `
  <article class="card result ${resultBucket(i)}" data-kind="${i.platform === "kin" ? "question" : "social"}" data-id="${esc(i.item_id)}">
    <div class="res-line">
      <span class="ch">${ch}</span>
      <div class="res-main">
        <a class="title" href="${esc(i.url)}" target="_blank" rel="noopener">${i.is_short ? '<span class="short-tag">숏츠</span>' : ""}${esc(i.title || "(제목 없음)")}</a>
        <div class="meta">${p ? `<span class="pdot" style="--c:${esc(p.color)}">${esc(p.name)}</span>` : ""}${by}<span>${doneTime(i.status_changed_at)} 완료</span>${exp}</div>
        ${detail.length ? `<div class="meta">${detail.join("")}</div>` : ""}
      </div>
      <div class="res-state"><b class="${cls}">${label}</b>${sub ? `<span class="sub">${sub}</span>` : ""}</div>
    </div>
    ${noText || hasText || canRedo(i) ? `<div class="res-more">${canRedo(i) ? '<button type="button" class="linkish" data-act="redo">새 질문에 다시 넣기</button> · ' : ""}<button type="button" class="linkish" data-act="toggle-text">${noText ? "올린 내용 넣기 — 넣으면 더 정확히 찾아요" : "올린 내용 보기·고치기"}</button></div>` : ""}
    <div class="paste" hidden>
      <label>올린 내용을 붙여넣으면 이 내용으로 내 ${noun}을 찾아요
        <textarea spellcheck="false" placeholder="실제로 올린 ${noun}을 붙여넣으세요">${esc(i.draft || "")}</textarea>
      </label>
      <div class="row-btns"><button type="button" class="btn small primary" data-act="save-text">저장</button><button type="button" class="btn small" data-act="toggle-text">접기</button></div>
    </div>
  </article>`;
}

// ---------------------------------------------------------------- 동작
function setRowsStatus(id) {
  // 목록 줄만 다시 그림 (작업 칸은 그대로)
  renderList({ keep: true });
  markSelected();
  if (state.view === "exposure") renderTabs();
}

function markOpened(card) {
  const q = itemById(card.dataset.id);
  if (!q || q.status !== "new") return;
  if (!q.seen) { q.seen = true; api(`/api/questions/${encodeURIComponent(q.doc_id)}/seen`, { seen: true }).catch(() => {}); }
  q.status = "opened";
  q.status_by = myName();
  card.dataset.status = "opened";
  card.querySelector('[data-step="1"]')?.classList.remove("now");
  card.querySelector('[data-step="2"]')?.classList.add("now");
  card.querySelector('[data-act="copy-open"]')?.classList.remove("primary");
  const ans = card.querySelector('[data-act="answered"]');
  if (ans) { ans.classList.remove("outline"); ans.classList.add("primary"); }
  setRowsStatus(q.id);
}

function listStatus() {
  if (state.view === "exposure") return state.expUnanswered ? "todo" : "all";
  return isSocial() ? state.sStatus : state.status;
}

// 다음에 열 글: 목록에서 바로 아래 → 없으면 위쪽
function nextId(id, pred) {
  const ids = rowIds();
  const i = ids.indexOf(id);
  const order = i < 0 ? ids : ids.slice(i + 1).concat(ids.slice(0, i).reverse());
  return order.find((x) => x !== id && pred(itemById(x)));
}

// 칸을 비운 채 [달았어요]를 누르면 올린 글을 물어본다 — [작업 결과]가 이 내용으로 내 글을 찾기 때문.
// → 붙여넣은 글 / "" (그냥 완료) / null (닫음: 완료하지 않음)
function askPosted(noun, brand) {
  const dlg = $("#posted-dialog");
  const box = $("#posted-text");
  const save = dlg.querySelector('[data-posted="save"]');
  $("#posted-title").textContent = `올린 ${noun}을 붙여넣어 주세요`;
  $("#posted-why").textContent = `넣어 두면 ${noun}이 지워지거나 숨겨졌는지 매일 확인해 드려요.`;
  $("#posted-skip-note").textContent = `그냥 완료하면 ${noun}에 '${brand || "제품 이름"}'${brand ? " 말" : ""}이 있을 때만 찾을 수 있어요.`;
  box.value = "";
  box.placeholder = `실제로 올린 ${noun}을 여기에 붙여넣으세요`;
  save.disabled = true;
  box.oninput = () => { save.disabled = !box.value.trim(); };
  dlg.onclick = (ev) => {
    const b = ev.target.closest("[data-posted]");
    if (b) dlg.close(b.dataset.posted);
  };
  dlg.returnValue = "";  // Esc 로 닫으면 지난번 값이 남아 있으므로 비워 둔다
  return new Promise((done) => {
    dlg.onclose = () => done(dlg.returnValue === "save" ? box.value.trim() : dlg.returnValue === "skip" ? "" : null);
    dlg.showModal();
    box.focus();
  });
}

// [작업 결과]가 자동으로 확인하는 채널만 (카페·쓰레드는 내용을 넣어도 확인할 수 없음)
const isTracked = (card) => card.dataset.kind === "question" || card.dataset.id.startsWith("yt:");

// 완료하지 않고 닫으면 false
async function setStatus(card, status) {
  const id = card.dataset.id;
  const path = itemPath(card, "/status");
  const body = { status };
  let text = card.querySelector(".draft textarea")?.value || "";
  if (status === "answered" && !text.trim() && isTracked(card)) {
    const brand = (productById(itemById(id)?.product)?.name || "").split(" ")[0];
    text = await askPosted(card.dataset.kind === "social" ? "댓글" : "답변", brand);
    if (text === null) return false;
  }
  const q = itemById(id);
  if (text.trim()) {
    // 초안 칸에서 고친 최종본을 함께 보냄 → 관리자 [답변 예시]의 후보로 쌓임
    clearTimeout(draftSaveTimers[id]);
    body.draft = text;
  }
  const prev = card.dataset.status === "opened" ? "opened" : "new";
  const nth = myToday() + 1;
  await api(path, body);
  const noun = card.dataset.kind === "social" ? "댓글" : "답변";
  const finishing = status === "answered" || status === "skipped";
  // 완료·건너뛰기는 [되돌리기]로 바로 취소할 수 있게
  const undo = finishing
    ? async () => {
      await api(path, { status: prev });
      toast("되돌렸어요. 다시 할 일에 있어요");
      selectedId = id;
      await loadMeta();
      await loadList();
    }
    : null;
  toast(status === "answered" ? `${noun} 완료 — 오늘 ${nth}개째예요. 계속 보이는지 매일 확인할게요`
    : status === "skipped" ? "건너뛰었어요" : "할 일로 되돌렸어요", undo);

  const ls = listStatus();
  const next = finishing ? nextId(id, isTodo) : nextId(id, () => true);
  if (q) {
    q.status = status;
    q.status_by = myName();
    q.status_changed_at = new Date().toISOString();
    if (body.draft) q.draft = body.draft;
  }
  const leaves = finishing ? ls === "todo" : ls !== "todo" && ls !== "all";
  if (leaves) items = items.filter((i) => i.id !== id);
  renderList({ keep: true });
  if (state.view === "exposure") { renderTabs(); renderGroupCounts(); }
  if (finishing && next) openWork(next, { show: true });
  else if (!leaves) openWork(id);
  else if (next) openWork(next, { show: true });
  else { selectedId = null; $("#work").innerHTML = ""; closeSheet(); }
  loadMeta();
  return true;
}

function myToday() {
  return (meta.answer_stats.find((s) => s.username === myName()) || {}).today || 0;
}

async function draft(card, btn) {
  const id = card.dataset.id;
  const label = btn.textContent;
  btn.disabled = true;
  btn.textContent = "쓰는 중…";
  try {
    // 질문이 여러 제품에 걸려 있으면 지금 보고 있는 제품 탭 기준으로 초안을 쓴다
    const data = await api(itemPath(card, "/draft"), card.dataset.kind === "social" ? {} : {
      product: state.product || "", only_if_empty: btn.dataset.act === "draft",
    });
    const q = itemById(id); // 초안을 기다리는 사이에 목록이 갱신될 수 있어요.
    if (q) { q.draft = data.draft; q.draft_calc = data.calc; }
    if (state.view === "feed" && q?.kind === "question") setRowsStatus(id);
    if (selectedId === id && q) {
      openWork(id);
      $("#work .draft textarea")?.focus();
    }
  } catch (e) {
    toast(e.message);
    btn.disabled = false;
    btn.textContent = label;
  }
}

// 초안 칸에서 고친 내용은 잠시 뒤 서버에 저장 (새로고침해도 남고, 답변 예시의 최종본이 됨)
const draftSaveTimers = {};
function saveDraftSoon(card, delay = 1500) {
  const id = card.dataset.id;
  const ta = card.querySelector(".draft textarea");
  clearTimeout(draftSaveTimers[id]);
  draftSaveTimers[id] = setTimeout(() => {
    delete draftSaveTimers[id];
    if (ta.value.trim()) api(itemPath(card, "/draft/save"), { draft: ta.value }).catch(() => {});
  }, delay);
}

function refreshBytes(card) {
  const box = card.querySelector(".bytes-box");
  const text = card.querySelector(".draft textarea").value;
  if (box) box.innerHTML = bytesHtml(text, Number(box.dataset.limit));
  const open = card.querySelector('[data-act="copy-open"]');
  if (open) open.textContent = text.trim() ? `복사하고 ${open.dataset.what} 열기` : `${open.dataset.what} 열기`;
}

document.addEventListener("input", (ev) => {
  const ta = ev.target.closest(".work-card .draft textarea");
  if (!ta) return;
  ta.dataset.edited = "1";
  const card = ta.closest(".card");
  const q = itemById(card.dataset.id);
  if (q) q.draft = ta.value; // 작업 칸을 다시 그려도 쓴 내용이 남게
  saveDraftSoon(card);
  refreshBytes(card);
});

// 복사할 글을 메모장에서 옮긴 것처럼 깨끗하게: 서식 없는 글자만 + 눈에 안 보이는 글자 제거
// (AI 글이나 다른 곳에서 붙여 온 글에 섞여 있는 폭 0 글자·특수 공백·방향 표시, 마크다운 굵은 글씨 ** 표시)
const INVISIBLE_RE = /[\u00ad\u034f\u061c\u115f\u1160\u180e\u200b-\u200f\u202a-\u202e\u2060-\u206f\u3164\ufe00-\ufe0f\ufeff\uffa0]/g;
const ODD_SPACE_RE = /[\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000]/g;
function cleanText(text) {
  return String(text || "")
    .replace(/\r\n?|[\u2028\u2029\u0085]/g, "\n")
    .replace(INVISIBLE_RE, "")
    .replace(ODD_SPACE_RE, " ")
    .replace(/\t/g, " ")
    .replace(/\*\*(?=\S)([^*\n]+?)\*\*/g, "$1")
    .replace(/[ ]+$/gm, "")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
}

async function copyText(text) {
  text = cleanText(text);
  try {
    await navigator.clipboard.writeText(text);
  } catch (e) {
    const ta = document.createElement("textarea");
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
  }
}

function setResultState(v) {
  state.rState = v === state.rState ? "" : v;
  resultLimit = 200;
  saveFilters();
  renderResultsTools();
  renderResultList();
}

document.addEventListener("click", async (ev) => {
  // 열린 [보기 설정]은 바깥을 누르면 닫힘
  $$("details.more[open]").forEach((d) => { if (!d.contains(ev.target)) d.open = false; });
  if (ev.target.closest("[data-clear-search]")) {
    clearSearch();
    loadList().catch((e) => toast(e.message));
    return;
  }
  const close = ev.target.closest("[data-dismiss]");
  if (close) {
    dismiss(close.dataset.dismiss);
    close.closest(".notice")?.remove();
    return;
  }
  const row = ev.target.closest("#list .row[data-id]");
  if (row) {
    // 직접 누른 글 → 본 글 (먼저 표시해야 작업 칸에 '안 본 글로 되돌리기'가 보임)
    if (state.view === "feed" || state.view === "exposure") markSeen(itemById(row.dataset.id));
    openWork(row.dataset.id, { show: true });
    return;
  }
  const channel = ev.target.closest("#channels .ch-btn");
  if (channel) { setChannel(channel.dataset.channel); return; }
  const tab = ev.target.closest("#tabs .tab");
  if (tab) {
    state.product = tab.dataset.product;
    state.category = "";
    selectedId = null;
    resultLimit = 200;
    saveFilters(); renderTabs(); renderChips();
    if (state.view === "results" && resultItems) { renderResultsTools(); renderResultList(); return; }
    if (state.view === "exposure" && exposureGroups) { renderList(); return; }
    loadList();
    return;
  }
  const chip = ev.target.closest("#chips .chip");
  if (chip) {
    state.category = chip.dataset.category;
    selectedId = null;
    saveFilters(); renderChips(); loadList();
    return;
  }
  const kpi = ev.target.closest("#results-toolbar [data-v]");
  if (kpi) { setResultState(kpi.dataset.v); return; }
  if (ev.target.closest('[data-act="more-results"]')) {
    resultLimit += 200;
    renderResultList();
    return;
  }
  const card = ev.target.closest(".card");
  if (!card) return;
  if (card.classList.contains("result")) {
    const act = ev.target.closest("[data-act]")?.dataset.act;
    if (act === "redo") {
      ev.target.disabled = true;
      redoAnswers([card.dataset.id]).catch((e) => { ev.target.disabled = false; toast(e.message); });
      return;
    }
    if (act === "toggle-text") {
      const box = card.querySelector(".paste");
      box.hidden = !box.hidden;
      if (!box.hidden) box.querySelector("textarea").focus();
    }
    if (act === "save-text") {
      const text = card.querySelector(".paste textarea").value;
      if (!text.trim()) return toast("내용을 붙여넣어 주세요");
      try {
        await api(itemPath(card, "/draft/save"), { draft: text });
        const it = (resultItems || []).find((x) => x.item_id === card.dataset.id);
        if (it) it.draft = text;
        card.querySelector(".paste").hidden = true;
        toast("저장했어요. 다음 확인 때 이 내용으로 찾아요");
      } catch (e) { toast(e.message); }
    }
    return;
  }
  if (ev.target.closest("[data-open]")) {
    const q = itemById(card.dataset.id);
    if (q && q.status === "new") {
      api(itemPath(card, "/status"), { status: "opened" }).then(() => markOpened(card)).catch(() => {});
    }
    return; // 링크는 새 탭으로 열림
  }
  const btn = ev.target.closest("[data-act]");
  if (!btn) return;
  const act = btn.dataset.act;
  try {
    if (act === "close") closeSheet();
    else if (act === "unseen") {
      markSeen(itemById(card.dataset.id), false);
      btn.closest(".w-seen")?.remove();
      toast("안 본 글로 되돌렸어요");
    }
    else if (act === "answered" || act === "skipped" || act === "opened") {
      btn.disabled = true;
      if (await setStatus(card, act) === false) btn.disabled = false;
    } else if (act === "draft" || act === "regen") await draft(card, btn);
    else if (act === "copy" || act === "copy-open") {
      const text = card.querySelector(".draft textarea")?.value || "";
      const noun = card.dataset.kind === "social" ? "댓글" : "답변";
      if (text.trim()) {
        saveDraftSoon(card, 0);
        await copyText(text);
      }
      if (act === "copy") {
        toast(text.trim() ? "글자만 깨끗하게 복사했어요" : "복사할 내용이 없어요");
        return;
      }
      window.open(card.querySelector(".title").href, "_blank", "noopener");
      toast(text.trim() ? `글자만 깨끗하게 복사했어요. 새 창에 붙여넣고 등록한 뒤, 여기서 [${noun} 달았어요]를 눌러 주세요`
        : `새 창에서 ${noun}을 달고, 여기서 [${noun} 달았어요]를 눌러 주세요`);
      const q = itemById(card.dataset.id);
      if (q && q.status === "new") {
        api(itemPath(card, "/status"), { status: "opened" }).then(() => markOpened(card)).catch(() => {});
      }
    }
  } catch (e) {
    btn.disabled = false;
    toast(e.message);
  }
});

document.addEventListener("keydown", (ev) => {
  if (ev.key === "Escape" && document.body.classList.contains("working")) closeSheet();
});

WIDE.addEventListener("change", () => {
  if (isWide()) {
    closeSheet();
    if (!$("#work").innerHTML.trim()) selectFirst(rowIds());
  }
});

// [할 일 | 완료 | 건너뜀] 버튼 묶음
function bindSeg(sel) {
  const el = $(sel);
  const key = el.dataset.key;
  const paint = () => el.querySelectorAll("button").forEach((b) => {
    const on = b.dataset.v === (state[key] || "");
    b.classList.toggle("on", on);
    b.setAttribute("aria-selected", on ? "true" : "false");
  });
  paint();
  el.addEventListener("click", (ev) => {
    const b = ev.target.closest("button");
    if (!b) return;
    state[key] = b.dataset.v;
    selectedId = null;
    paint();
    saveFilters();
    renderTabs();
    loadList();
  });
}

function bindFilter(sel, key, isCheck) {
  const el = $(sel);
  if (isCheck) el.checked = !!state[key]; else el.value = state[key];
  el.addEventListener(isCheck ? "change" : "input", () => {
    state[key] = isCheck ? el.checked : el.value;
    saveFilters();
    $("#page-desc").textContent = pageDesc();
    if (state.view === "results" && resultItems) {
      resultLimit = 200;
      renderTabs(); renderResultsTools(); renderResultList();
      return;
    }
    if (state.view === "exposure" && exposureGroups) {
      renderTabs(); renderList();
      return;
    }
    clearTimeout(listTimer);
    listTimer = setTimeout(() => { selectedId = null; loadList(); }, key === "q" || key === "sQ" ? 250 : 0);
  });
}

// 누르면 켜지고 꺼지는 버튼 (예: 안 본 글만)
function bindToggle(sel, key) {
  const el = $(sel);
  if (!el) return;
  const paint = () => el.setAttribute("aria-pressed", state[key] ? "true" : "false");
  paint();
  el.addEventListener("click", () => {
    state[key] = !state[key];
    paint();
    saveFilters();
    selectedId = null;
    loadList();
  });
}

// ---------------------------------------------------------------- 시작
(async function init() {
  loadFilters();
  if (!["todo", "answered", "skipped"].includes(state.status)) state.status = "todo";
  if (!["todo", "answered", "skipped"].includes(state.sStatus)) state.sStatus = "todo";
  state.view = viewFromHash() || (VIEWS[state.view] ? state.view : "feed");
  history.replaceState(null, "", "#" + state.view);
  bindSeg("#f-status");
  bindFilter("#f-sort", "sort");
  bindFilter("#f-unanswered", "unanswered", true);
  bindFilter("#f-low", "low", true);
  bindFilter("#f-q", "q");
  bindToggle("#f-unseen", "unseen");
  bindToggle("#f-redo", "redo");
  $("#redo-bar").addEventListener("click", (ev) => {
    if (ev.target.closest("[data-redo-go]")) goRedo();
    const all = ev.target.closest("[data-redo-all]");
    if (!all) return;
    all.disabled = true;
    redoAnswers(filteredResults(true, false).filter(canRedo).map((i) => i.item_id)).catch((e) => { all.disabled = false; toast(e.message); });
  });
  bindFilter("#x-unanswered", "expUnanswered", true);
  bindFilter("#x-mode", "expMode");
  bindSeg("#s-status");
  $("#s-sort").addEventListener("input", (ev) => {
    state[sortKey()] = ev.target.value;
    saveFilters();
    $("#page-desc").textContent = pageDesc();
    selectedId = null;
    loadList();
  });
  bindFilter("#s-kind", "ytKind");
  bindFilter("#s-low", "sLow", true);
  bindFilter("#s-q", "sQ");
  bindFilter("#r-by", "rBy");
  renderViews();
  try {
    await loadMeta();
    if (state.product && !productById(state.product)) { state.product = ""; state.category = ""; renderTabs(); renderChips(); }
    await loadList();
  } catch (e) {
    $("#list").innerHTML = `<div class="empty">서버에 연결할 수 없어요: ${esc(e.message)}</div>`;
  }
  // 하는 중이면 3초마다, 아니면 1분마다 새로 받음 (작업 칸에 쓰던 초안은 건드리지 않음)
  (function tick() {
    const delay = meta && meta.running ? 3000 : 60000;
    setTimeout(async () => {
      try {
        const running = meta && meta.running;
        await loadMeta();
        if (!running && document.visibilityState === "visible" && state.view !== "results") await loadList({ keep: true });
      } catch (e) { /* 서버가 잠시 꺼져 있어도 계속 시도 */ }
      tick();
    }, delay);
  })();
})();
