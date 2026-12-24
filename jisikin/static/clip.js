"use strict";
// [네이버 클립] 칸: 영상 목록 → 열면 AI가 영상을 봄(뒤에서 10~20초) → 댓글 초안 고치기 → 깨끗하게 복사하고 클립 열기

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const S = {
  meta: null,
  product: "",
  sort: "rel",
  items: [],
  done: [],
  sel: "",
  cur: null,      // 열어 둔 영상 {item, watch, loaded}
  style: {},      // 영상마다 고른 초안 종류 {media_id: "empathy" | "short"}
  edits: {},      // 직원이 고친 초안 ({{ }} 표시 그대로) {media_id: {style: "..."}}
  exp: {},        // 경험 한 줄 {media_id: "..."}
  plainOk: {},    // 자막 없음 안내에서 [그냥 쓰기]를 누름
  busy: {},       // 다시 쓰는 중 {media_id: true}
  pollTimer: null,
  runTimer: null,
  saveTimer: null,
};

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function num(n) { return n == null ? "-" : Number(n).toLocaleString("ko-KR"); }
// 네이버처럼 짧게: 6.3천, 1.2만
function shortNum(n) {
  if (n == null) return "-";
  const fix = (v) => (Math.round(v * 10) / 10).toString().replace(/\.0$/, "");
  if (n >= 100000000) return `${fix(n / 100000000)}억`;
  if (n >= 10000) return `${fix(n / 10000)}만`;
  if (n >= 1000) return `${fix(n / 1000)}천`;
  return String(n);
}
function mmss(sec) {
  if (sec == null) return "";
  const s = Math.round(Number(sec));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}
function relTime(iso) {
  if (!iso) return "";
  const m = Math.round((Date.now() - new Date(iso).getTime()) / 60000);
  if (m < 1) return "방금";
  if (m < 60) return `${m}분 전`;
  const h = Math.round(m / 60);
  if (h < 24) return `${h}시간 전`;
  const d = Math.round(h / 24);
  if (d === 1) return "어제";
  if (d < 30) return `${d}일 전`;
  return iso.slice(0, 10);
}
function hourText(d) {
  const h = d.getHours();
  const part = h < 6 ? "새벽" : h < 12 ? "오전" : h < 18 ? "오후" : "밤";
  return `${part} ${h % 12 || 12}시${d.getMinutes() ? ` ${d.getMinutes()}분` : ""}`;
}
function whenText(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  const now = new Date();
  const tomorrow = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1);
  if (d.toDateString() === now.toDateString()) return `오늘 ${hourText(d)}`;
  if (d.toDateString() === tomorrow.toDateString()) return `내일 ${hourText(d)}`;
  return `${d.getMonth() + 1}/${d.getDate()} ${hourText(d)}`;
}
function dateText(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return `${d.getMonth() + 1}월 ${d.getDate()}일 ${hourText(d)}`;
}
function won(usd) {
  const v = (usd || 0) * (S.meta?.krw || 1400);
  return num(v >= 1000 ? Math.round(v / 100) * 100 : Math.round(v / 10) * 10);
}
let toastTimer = null;
function toast(msg) {
  const el = $("#toast");
  el.textContent = msg;
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), 3000);
}
async function api(path, body) {
  const opts = body === undefined ? {cache: "no-store"} : {
    method: "POST", headers: { "Content-Type": "application/json", "X-Jisikin": "1" }, body: JSON.stringify(body),
  };
  const res = await fetch(path, opts);
  let d = {};
  try { d = await res.json(); } catch (e) { /* 무시 */ }
  if (!res.ok) throw new Error(d.error || `요청 실패 (${res.status})`);
  return d;
}
function store(key, val) { try { localStorage.setItem(`jisikin.clip.${key}`, JSON.stringify(val)); } catch (e) { /* 무시 */ } }
function recall(key, def) {
  try { const v = localStorage.getItem(`jisikin.clip.${key}`); return v == null ? def : JSON.parse(v); } catch (e) { return def; }
}

// 메모장에 붙여넣은 것처럼 깨끗한 글자만 복사 (보이지 않는 글자·굵게 표시 제거)
const INVISIBLE_RE = /[\u00ad\u034f\u061c\u115f\u1160\u180e\u200b-\u200f\u202a-\u202e\u2060-\u206f\u3164\ufe00-\ufe0f\ufeff\uffa0]/g;
const ODD_SPACE_RE = /[\u00a0\u1680\u2000-\u200a\u202f\u205f\u3000]/g;
function cleanText(text) {
  return String(text || "")
    .replace(/\r\n?|[\u2028\u2029\u0085]/g, "\n")
    .replace(INVISIBLE_RE, "")
    .replace(ODD_SPACE_RE, " ")
    .replace(/\t/g, " ")
    .replace(/\*\*(?=\S)([^*\n]+?)\*\*/g, "$1")
    .replace(/ {2,}/g, " ")
    .replace(/[ ]+$/gm, "")
    .replace(/\n{3,}/g, "\n\n")
    .trim();
}
async function copyText(text) {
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

const productOf = (id) => S.meta.products.find((p) => p.id === id);
const product = () => productOf(S.product) || S.meta.products[0];
const wide = () => window.innerWidth > 1279;
const phone = () => window.matchMedia("(max-width: 860px)").matches;
const clipUrl = (it) => (phone() ? `https://m.naver.com/shorts/?serviceType=CLIP&mediaType=VOD&seedMediaId=${encodeURIComponent(it.media_id)}` : it.url);
const frameUrl = (mid, n) => `/api/clip/item/${encodeURIComponent(mid)}/frame/${n}.jpg`;

// ---------------------------------------------------------------- 머리 · 제품 알약

async function loadMeta() {
  S.meta = await api("/api/clip/meta");
  // 처음 열면 댓글 달 영상이 있는 제품부터 보여 줘요
  if (!productOf(S.product)) S.product = (S.meta.products.find((p) => p.count) || S.meta.products[0])?.id || "";
}

function renderHead() {
  const m = S.meta;
  const total = m.products.reduce((a, p) => a + (p.count || 0), 0);
  const cnt = $("#cnt-clip");
  if (cnt) cnt.textContent = total ? num(total) : "";
  const run = m.running
    ? '<span class="busy-txt">찾는 중…</span>'
    : '<button type="button" class="btn small" data-act="collect">지금 찾기</button>';
  const when = [m.last_run ? `마지막 ${relTime(m.last_run)}` : "아직 안 찾음", m.next_at ? `다음 ${whenText(m.next_at)}` : ""].filter(Boolean).join(" · ");
  $("#cl-stats").innerHTML = `
    <span>오늘 찾은 영상 <b>${num(m.found_today)}</b> · 이번 달 AI가 본 영상 <b>${num(m.month.watched)}</b>개 · 약 ${won(m.month.cost)}원</span>
    ${run}<span class="muted">${esc(when)}</span>`;
  $("#cl-notice").innerHTML = m.ai ? "" :
    `<div class="notice">Claude API 키가 없어 AI가 영상을 못 봐요. 댓글은 직접 써서 달 수 있어요.${m.admin ? ' <a href="/settings">[설정] → API 키</a>에서 넣으면 열 때마다 AI가 영상을 보고 초안을 써 줘요.' : ""}</div>`;
}

function renderPills() {
  $("#cl-pills").innerHTML = S.meta.products.map((p) => `
    <button type="button" class="tab ${p.id === S.product ? "active" : ""}" data-product="${esc(p.id)}" style="--c:${esc(p.color)}">
      <span class="dot"></span>${esc(p.name)} <span class="n">· ${num(p.count)}</span></button>`).join("");
}

// ---------------------------------------------------------------- 목록

async function loadList() {
  if (!S.product) {
    $("#cl-list").innerHTML = '<div class="empty">제품이 없어요. [설정]에서 제품을 먼저 넣어 주세요.</div>';
    return;
  }
  const q = new URLSearchParams({ product: S.product, sort: S.sort });
  const d = await api(`/api/clip/list?${q}`);
  S.items = d.items;
  S.done = d.done;
  const selected = S.items.find(x => x.media_id === S.sel);
  if (S.sel && !selected) { S.sel = ""; S.cur = null; }
  if (selected && S.cur?.item) S.cur.item.review_state = selected.review_state;
  renderList();
  if (!S.sel && wide() && S.items[0]) openItem(S.items[0].media_id, true);
  else renderWork();
}

const reviewLabels = {
  queued: "가상 PC 등록 대기", checking: "가상 PC 영상 확인 중", sending: "가상 PC 등록 중",
  uncertain: "등록 여부 확인 필요", sent: "승인한 댓글 등록 완료",
};

function watchTag(x) {
  const label = reviewLabels[x.review_state];
  if (label) return `<span class="th-tag ${x.review_state === "uncertain" ? "bad" : "good"}">${label}</span>`;
  if (x.watch === "done") return x.watch_mode === "thumb" ? '<span class="th-tag">AI가 사진만 봤어요</span>' : '<span class="th-tag good">AI가 봤어요</span>';
  if (x.watch === "watching") return '<span class="th-tag cl-tag-watch">AI가 보는 중…</span>';
  if (x.watch === "failed") return '<span class="th-tag bad">AI가 못 봤어요</span>';
  return '<span class="th-tag">아직 안 봄</span>';
}

function thumbHtml(x) {
  return `<span class="cl-thumb">${x.thumbnail ? `<img src="${esc(x.thumbnail)}" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="this.remove()">` : ""}
    ${x.duration ? `<span class="dur">${mmss(x.duration)}</span>` : ""}</span>`;
}

function rowHtml(x) {
  return `<button type="button" class="row has-thumb cl-row ${x.media_id === S.sel ? "sel" : ""} ${x.status === "opened" ? "cl-opened" : ""}" data-clip="${esc(x.media_id)}">
    ${thumbHtml(x)}
    <span class="r-main"><span class="r-title">${esc(x.title || "(제목 없음)")}</span>
      <span class="r-meta">${x.author ? `<span>${esc(x.author)}</span>` : ""}<span>${esc(relTime(x.published_at || x.first_seen))}</span>${x.views != null ? `<span>조회 ${shortNum(x.views)}</span>` : ""}</span>
      <span class="r-meta cl-tags">${watchTag(x)}${x.comments != null ? `<span class="th-tag">댓글 ${num(x.comments)}</span>` : ""}</span>
    </span>
  </button>`;
}

function doneHtml(x) {
  return `<div class="row has-thumb cl-row cl-done">
    ${thumbHtml(x)}
    <span class="r-main"><span class="r-title">${esc(x.title || "(제목 없음)")}</span>
      <span class="r-meta"><span class="ok-txt">${reviewLabels[x.review_state] || "댓글 달았어요"}</span><span>${esc(relTime(x.done_at))}</span>
        <a href="${esc(x.url)}" target="_blank" rel="noopener">클립에서 보기 ↗</a></span></span>
  </div>`;
}

function renderList() {
  const p = product();
  const words = p?.words || [];
  const days = S.meta.settings.days;
  const sorts = ["rel", "new", "views"].filter((k) => S.meta.labels.sort[k]).map((k) => [k, S.meta.labels.sort[k]]);
  const head = `
    <div class="cl-lhead">
      <div class="cl-words"><b>검색어</b> ${words.length ? words.map((w) => `'${esc(w)}'`).join(" · ") : '<span class="muted">없음</span>'}
        ${S.meta.admin ? '<a class="cl-edit" href="/keywords#clip">바꾸기</a>' : ""}</div>
      <div class="th-fchips">${sorts.map(([k, n]) => `<button type="button" class="chip ${S.sort === k ? "active" : ""}" data-sort="${k}">${esc(n)}</button>`).join("")}
        <span class="chip cl-days">${esc(S.meta.labels.days[String(days)] || `${days}일 안`)}</span></div>
    </div>`;
  let empty = "";
  if (!words.length) {
    empty = `<div class="empty small">이 제품은 클립 검색어가 없어요. ${S.meta.admin
      ? '<a href="/keywords#clip">[검색어 관리] → 네이버 클립</a>에서 넣어 주세요.' : "관리자에게 검색어를 넣어 달라고 해 주세요."}</div>`;
  } else if (!S.items.length) {
    empty = `<div class="empty small">지금 댓글 달 영상이 없어요.${S.meta.next_at ? ` ${esc(whenText(S.meta.next_at))}에 다시 찾아요.` : ""}</div>`;
  }
  const done = S.done.length ? `<div class="th-list-head cl-done-head"><b>댓글 단 영상</b> <span class="muted">최근 ${S.done.length}개</span></div>
    <div class="rows">${S.done.map(doneHtml).join("")}</div>` : "";
  $("#cl-list").innerHTML = `${head}<div class="rows">${S.items.map(rowHtml).join("") || empty}</div>${done}`;
}

function markRows() {
  $$("[data-clip]").forEach((b) => b.classList.toggle("sel", b.dataset.clip === S.sel));
}

function setListWatch(mid, w) {
  const x = S.items.find((i) => i.media_id === mid);
  if (!x) return;
  x.watch = w ? w.status : null;
  x.watch_mode = w ? w.mode || "" : "";
  const row = $(`[data-clip="${CSS.escape(mid)}"] .cl-tags`);
  if (row) row.innerHTML = watchTag(x) + (x.comments != null ? `<span class="th-tag">댓글 ${num(x.comments)}</span>` : "");
}

// ---------------------------------------------------------------- 영상 열기 · AI 보기

async function openItem(mid, auto = false) {
  S.sel = mid;
  markRows();
  if (!auto) document.body.classList.add("working");
  const x = S.items.find((i) => i.media_id === mid);
  S.cur = { item: x, watch: null, loaded: false };
  renderWork();
  let d;
  try {
    d = await api(`/api/clip/item/${encodeURIComponent(mid)}`);
  } catch (e) {
    toast(e.message);
    return;
  }
  if (S.sel !== mid) return;
  S.cur = { item: d.item, watch: d.watch, loaded: true };
  if (x) x.review_state = d.item.review_state;
  setListWatch(mid, d.watch);
  if (d.item.status === "new" && !reviewLabels[d.item.review_state]) {
    api(`/api/clip/item/${encodeURIComponent(mid)}/status`, { status: "opened" }).catch(() => {});
    if (x) x.status = "opened";
    $(`[data-clip="${CSS.escape(mid)}"]`)?.classList.add("cl-opened");
  }
  renderWork();
  if (!d.watch && S.meta.ai && !reviewLabels[d.item.review_state]) startWatch(mid, false);
  else schedulePoll();
}

// 관리자가 다른 화면에서 승인했을 수 있다. 복사·편집 바로 전에 다시 확인한다.
async function canWork(mid) {
  try {
    const {item, watch} = await api(`/api/clip/item/${encodeURIComponent(mid)}`);
    if (item?.media_id !== mid || !item.review_state) throw new Error("영상 상태를 확인하지 못했어요.");
    if (!reviewLabels[item.review_state]) return true;
    const row = S.items.find(x => x.media_id === mid);
    if (row) row.review_state = item.review_state;
    setListWatch(mid, watch);
    if (S.sel === mid) {
      S.cur = {item, watch, loaded: true};
      $("#cl-dialog").close();
      renderWork();
    }
    toast(reviewLabels[item.review_state] + " · 수동 작업을 멈췄어요.");
  } catch (e) {
    toast(e.message);
  }
  return false;
}

async function startWatch(mid, force) {
  try {
    const r = await api(`/api/clip/item/${encodeURIComponent(mid)}/watch`, { force });
    if (force) { delete S.edits[mid]; delete S.plainOk[mid]; }
    if (S.cur?.item?.media_id === mid) S.cur.watch = r.watch;
    setListWatch(mid, r.watch);
  } catch (e) {
    toast(e.message);
  }
  if (S.sel === mid) renderWork();
  schedulePoll();
}

function schedulePoll() {
  clearTimeout(S.pollTimer);
  if (S.cur?.watch?.status === "watching") S.pollTimer = setTimeout(pollWatch, 2000);
}

async function pollWatch() {
  const mid = S.cur?.item?.media_id;
  if (!mid) return;
  try {
    const r = await api(`/api/clip/item/${encodeURIComponent(mid)}/watch`);
    if (S.cur?.item?.media_id !== mid) return;
    const before = S.cur.watch || {};
    S.cur.watch = r.watch;
    if (!r.watch || r.watch.status !== before.status || r.watch.step !== before.step) {
      setListWatch(mid, r.watch);
      renderWork();
      if (r.watch?.status === "done") refreshMeta();
    }
  } catch (e) { /* 다음에 다시 */ }
  schedulePoll();
}

async function refreshMeta() {
  try { await loadMeta(); renderHead(); } catch (e) { /* 무시 */ }
}

// ---------------------------------------------------------------- 작업 칸

function styleOf(mid) { return S.style[mid] || "empathy"; }

function savedText(mid) {
  const w = S.cur?.watch;
  const style = styleOf(mid);
  const mine = (S.edits[mid] || {})[style];
  if (mine != null) return mine;
  if (w?.status === "done") return (w.comments || {})[style] || "";
  return "";
}

// 화면에 보이는 초안 ({{ }} = 파란 글자)
function currentText(mid) {
  const el = $("#cl-text");
  return el ? domToMarked(el) : savedText(mid);
}

function markedHtml(text) {
  const slot = S.meta.slot;
  const plain = (s) => esc(s).split(esc(slot)).join(`<span class="cl-slot">${esc(slot)}</span>`);
  const re = /\{\{([\s\S]+?)\}\}/g;
  let html = "";
  let last = 0;
  let m;
  while ((m = re.exec(text))) {
    html += plain(text.slice(last, m.index)) + `<span class="mk">${esc(m[1])}</span>`;
    last = re.lastIndex;
  }
  return html + plain(text.slice(last));
}

function domToMarked(root) {
  let out = "";
  const walk = (node) => {
    for (const n of node.childNodes) {
      if (n.nodeType === Node.TEXT_NODE) out += n.nodeValue;
      else if (n.nodeName === "BR") out += "\n";
      else if (n.classList?.contains("mk")) { const t = n.textContent; out += t.trim() ? `{{${t}}}` : t; }
      else if (n.nodeName === "DIV" || n.nodeName === "P") { if (out && !out.endsWith("\n")) out += "\n"; walk(n); }
      else walk(n);
    }
  };
  walk(root);
  return out.replace(/\u00a0/g, " ").replace(/\n+$/, "");
}

// 복사할 글: 파란 표시를 빼고, 경험 한 줄 칸은 넣은 말로 바꾸거나 (비었으면) 그 줄을 뺀다
function finalText(mid) {
  const slot = S.meta.slot;
  let text = currentText(mid).replace(/\{\{([\s\S]+?)\}\}/g, "$1");
  const exp = (S.exp[mid] || "").trim();
  if (text.includes(slot)) {
    text = exp ? text.split(slot).join(exp) : text.split("\n").filter((l) => l.trim() !== slot).join("\n").split(slot).join("");
  }
  return cleanText(text);
}

function subtitleLabel(w) {
  return { many: "화면 자막으로 읽음", few: "화면 자막이 적어 장면도 같이 봄", none: "자막 없이 장면만 봄" }[w.subtitles] || "장면으로 읽음";
}

function framePicks(w) {
  const frames = w.frame_list || [];
  if (frames.length <= 4) return frames;
  const used = [...new Set((w.used || []).flatMap((u) => u.scenes || []))].filter((n) => frames.find((f) => f.n === n));
  const picks = used.slice(0, 4);
  for (let i = 0; picks.length < 4 && i < 4; i++) {
    const n = frames[Math.min(frames.length - 1, Math.round((i * (frames.length - 1)) / 3))].n;
    if (!picks.includes(n)) picks.push(n);
  }
  for (const f of frames) { if (picks.length >= 4) break; if (!picks.includes(f.n)) picks.push(f.n); }
  return picks.sort((a, b) => a - b).map((n) => frames.find((f) => f.n === n));
}

function sceneOf(w, n) { return (w.scenes || []).find((s) => s.n === n) || {}; }

function summaryHtml(w) {
  return (w.summary || []).length ? `<ul class="cl-sum">${w.summary.map((l) => `<li>${esc(l)}</li>`).join("")}</ul>` : "";
}

function watchingHtml(it, w) {
  const step = w?.step || 1;
  const n = it.duration && it.duration > 60.5 ? 20 : 12;
  const steps = ["영상 가져오기", `장면 ${n}장 뽑기`, step >= 3 ? "화면 자막·장면 읽는 중…" : "화면 자막·장면 읽기", "댓글 초안 쓰기"];
  return `<div class="cl-ai cl-watching" aria-live="polite">
    <div class="cl-ai-h">AI가 영상을 보고 있어요 <span class="muted">· 약 15초</span></div>
    <ol class="cl-steps">${steps.map((s, i) => {
      const k = i + 1;
      const cls = k < step ? "done" : k === step || (step >= 3 && k === 3) ? "now" : "";
      return `<li class="${cls}"><span class="dot">${k < step ? "✓" : k}</span>${esc(s)}</li>`;
    }).join("")}</ol>
    <div class="cl-bar"><i style="width:${Math.min(95, step * 24)}%"></i></div>
    <p class="hint">기다리는 동안 다른 영상을 열어도 돼요. 다 보면 목록에 'AI가 봤어요'가 붙어요.</p>
  </div>`;
}

function aiHtml(it, w) {
  const mid = it.media_id;
  if (!S.cur.loaded) return '<div class="cl-ai"><div class="loading">불러오는 중…</div></div>';
  if (!w) {
    if (!S.meta.ai) {
      return `<div class="cl-ai"><div class="cl-ai-h">영상 설명</div>
        <p class="cl-desc">${esc(it.body || "(설명 없음)")}</p>
        <p class="hint">Claude API 키를 넣으면 AI가 영상을 보고 내용을 정리해 줘요.</p></div>`;
    }
    return watchingHtml(it, null);
  }
  if (w.status === "watching") return watchingHtml(it, w);
  if (w.status === "failed") {
    return `<div class="cl-ai"><p class="cl-warn bad"><b>AI가 영상을 못 봤어요.</b> ${esc(w.error || "")}</p>
      <div class="th-row-btns"><button type="button" class="btn" data-act="rewatch" ${S.meta.ai ? "" : "disabled"}>AI 다시 보기</button></div></div>`;
  }
  if (w.mode === "thumb") {
    return `<div class="cl-ai">
      <p class="cl-warn"><b>영상은 못 봤어요.</b> 제목·해시태그·대표 사진으로만 썼어요. 영상을 한 번 보고 내용이 맞는지 확인해 주세요.</p>
      <div class="cl-ai-h">제목·설명으로 짐작한 내용</div>${summaryHtml(w)}
      <div class="th-row-btns"><button type="button" class="btn small" data-act="rewatch">AI 다시 보기</button></div></div>`;
  }
  const picks = framePicks(w);
  return `<div class="cl-ai">
    <div class="cl-ai-h">AI가 본 영상 내용 <span class="muted">장면 ${num(w.frames)}장 · ${esc(subtitleLabel(w))}</span></div>
    ${summaryHtml(w)}
    ${picks.length ? `<div class="cl-frames">${picks.map((f) => {
      const sc = sceneOf(w, f.n);
      return `<button type="button" class="cl-fr" data-act="scenes" aria-label="장면 ${f.n} 크게 보기">
        <img src="${frameUrl(mid, f.n)}" alt="" loading="lazy"><span class="ts">${mmss(f.t)}</span>
        ${sc.text ? `<span class="cap">${esc(sc.text)}</span>` : ""}</button>`;
    }).join("")}</div>` : ""}
    <button type="button" class="linkbtn cl-all" data-act="scenes">장면 ${num(w.frames)}장 모두 보기 →</button>
  </div>`;
}

// 화면 자막이 거의 없을 때: 들은 말을 넣고 다시 쓰거나 그냥 쓰기
function needsHeard(w, mid) {
  return w?.status === "done" && w.mode === "video" && ["few", "none"].includes(w.subtitles) && !w.heard && !S.plainOk[mid];
}

function heardHtml(mid) {
  const busy = S.busy[mid];
  return `<div class="cl-heard">
    <p class="cl-warn"><b>화면 자막이 거의 없어요.</b> AI는 말소리를 못 들어서 장면만 보고 썼어요. 영상에서 들은 말 한 줄을 넣어 주면 다시 써요.</p>
    <label class="th-lbl" for="cl-heard">영상에서 들은 말</label>
    <input id="cl-heard" class="input" maxlength="300" placeholder="예) 물이 너무 뜨거우면 오히려 붓는대요">
    ${busy ? '<div class="loading">AI가 댓글을 다시 쓰는 중…</div>' : `<div class="th-row-btns">
      <button type="button" class="btn primary" data-act="heard">이 말 넣고 다시 쓰기</button>
      <button type="button" class="btn" data-act="plain">그냥 쓰기</button></div>`}
    <p class="hint cl-small">말소리까지 듣게 하려면 음성을 글자로 바꾸는 서비스를 따로 붙여야 해요 (별도 키·비용). 써 보고 필요하면 그때 정해요.</p>
  </div>`;
}

function draftHtml(it, w) {
  const mid = it.media_id;
  if (!S.cur.loaded || w?.status === "watching" || (!w && S.meta.ai)) return "";
  if (needsHeard(w, mid)) return heardHtml(mid);
  const done = w?.status === "done";
  const style = styleOf(mid);
  const text = savedText(mid);
  const slot = S.meta.slot;
  const busy = S.busy[mid];
  const seg = done ? `<div class="seg" role="tablist" aria-label="댓글 초안 종류">${Object.entries(S.meta.styles).map(([k, n]) =>
    `<button type="button" role="tab" class="${k === style ? "on" : ""}" aria-selected="${k === style}" data-style="${k}">${esc(n)}</button>`).join("")}</div>` : "";
  const editor = busy ? '<div class="loading">AI가 댓글을 다시 쓰는 중…</div>'
    : `<div class="cl-draft" id="cl-text" contenteditable="plaintext-only" spellcheck="false" role="textbox" aria-multiline="true"
        aria-label="댓글 초안" data-ph="${done ? "댓글 초안이 비었어요. 직접 쓰거나 [다시 쓰기]를 눌러 주세요." : "댓글을 직접 써 주세요."}">${markedHtml(text)}</div>`;
  const showExp = !busy && (text.includes(slot) || (S.exp[mid] || "").trim());
  return `<div class="draft cl-draft-box">
    <div class="d-head"><b>${done ? "댓글 초안" : "댓글"}</b>${seg}
      ${done && S.meta.ai && !busy ? '<button type="button" class="btn small" data-act="rewrite">다시 쓰기</button>' : ""}</div>
    ${editor}
    ${done && !busy ? '<p class="hint cl-small"><span class="mk">파란 글자</span>는 영상에서 가져온 내용이에요 · 링크는 넣지 않아요</p>' : ""}
    ${showExp ? `<label class="th-lbl" for="cl-exp">대표님 경험 한 줄 넣기</label>
      <input id="cl-exp" class="input" maxlength="120" placeholder="예) 저도 한 달째 쓰는 중인데 확실히 편해졌어요" value="${esc(S.exp[mid] || "")}">
      <p class="hint cl-small">비워 두면 그 줄은 빼고 복사돼요.</p>` : ""}
  </div>`;
}

function stepsHtml(it, w) {
  const gate = needsHeard(w, it.media_id);
  const ready = S.cur.loaded && w?.status !== "watching" && !(!w && S.meta.ai) && !gate;
  return `<div class="steps cl-actions">
    ${ready ? '<button type="button" class="btn primary big" data-act="copy">깨끗하게 복사하고 클립 열기</button>' : ""}
    <div class="th-row-btns">
      ${ready ? '<button type="button" class="btn" data-act="done">댓글 달았어요</button>' : ""}
      <button type="button" class="linkbtn" data-act="skip">건너뛰기</button>
    </div>
  </div>`;
}

function renderWork() {
  const box = $("#cl-work");
  if (!box) return;
  if (!S.sel || !S.cur?.item) { box.innerHTML = ""; document.body.classList.remove("working"); return; }
  const it = S.cur.item;
  const w = S.cur.watch;
  const lock = reviewLabels[it.review_state];
  const notice = lock ? `<div class="cl-warn"><b>${lock}</b><br>
    같은 영상에 댓글이 두 번 올라가지 않도록 수동 작업을 멈췄어요.
    ${S.meta.admin ? '<a href="/clip/review">댓글 검토 · 등록에서 확인하기</a>' : "관리자에게 문의해 주세요."}
    </div><button type="button" class="btn" data-act="check-review">상태 다시 확인</button>` : "";
  const facts = [it.author ? `<b>${esc(it.author)}</b>` : "", esc(relTime(it.published_at || it.first_seen)),
    it.views != null ? `조회 ${shortNum(it.views)}` : "", it.duration ? mmss(it.duration) : ""].filter(Boolean);
  box.innerHTML = `<div class="work-card cl-work">
    <div class="w-top"><button type="button" class="back" data-act="close">← 목록</button></div>
    <div class="w-meta">${facts.map((f) => `<span>${f}</span>`).join("")}
      <a class="w-right" href="${esc(clipUrl(it))}" target="_blank" rel="noopener">클립에서 보기 ↗</a></div>
    <h2 class="w-title">${esc(it.title || "(제목 없음)")}</h2>
    ${lock ? notice : aiHtml(it, w)}
    ${it.reason ? `<p class="callout">골라 둔 이유: ${esc(it.reason)}</p>` : ""}
    ${lock ? "" : draftHtml(it, w) + stepsHtml(it, w)}
  </div>`;
  const ed = $("#cl-text");
  if (ed && ed.contentEditable !== "plaintext-only") ed.contentEditable = "true";  // plaintext-only 를 모르는 브라우저
}

// 고친 초안은 잠깐 뒤 서버에도 저장 (다른 영상을 열었다 와도 남게)
function queueSave(mid) {
  const style = styleOf(mid);
  const text = (S.edits[mid] || {})[style];
  clearTimeout(S.saveTimer);
  if (S.cur?.watch?.status !== "done" || text == null) return;
  S.saveTimer = setTimeout(async () => {
    if (!await canWork(mid) || S.edits[mid]?.[style] !== text) return;
    api(`/api/clip/item/${encodeURIComponent(mid)}/draft`, { style, text }).then(() => {
      const w = S.cur?.item?.media_id === mid ? S.cur.watch : null;
      if (w) w.comments = { ...(w.comments || {}), [style]: text };
    }).catch(() => {});
  }, 800);
}

async function rewrite(mid, { heard = "", fix = "" } = {}) {
  const current = currentText(mid);
  S.busy[mid] = true;
  renderWork();
  if ($("#cl-dialog").open) renderScenes();
  try {
    const r = await api(`/api/clip/item/${encodeURIComponent(mid)}/rewrite`, { heard, fix, current });
    if (S.cur?.item?.media_id === mid) S.cur.watch = r.watch;
    delete S.edits[mid];
    if (heard) S.plainOk[mid] = true;
    toast(fix ? "고친 내용으로 다시 썼어요" : "다시 썼어요");
  } catch (e) {
    toast(e.message);
  } finally {
    delete S.busy[mid];
    if (S.sel === mid) renderWork();
    if ($("#cl-dialog").open) renderScenes();
  }
}

async function finish(mid, status) {
  const it = S.cur?.item;
  const body = { status };
  if (status === "answered") body.final = finalText(mid);
  try {
    await api(`/api/clip/item/${encodeURIComponent(mid)}/status`, body);
  } catch (e) {
    toast(e.message);
    return;
  }
  const i = S.items.findIndex((x) => x.media_id === mid);
  const next = S.items[i + 1] || S.items[i - 1];
  if (i >= 0) S.items.splice(i, 1);
  if (status === "answered" && it) S.done.unshift({ ...it, done_at: new Date().toISOString() });
  S.done = S.done.slice(0, 10);
  const p = product();
  if (p) p.count = Math.max(0, (p.count || 0) - 1);
  S.sel = "";
  S.cur = null;
  renderPills();
  renderHead();
  renderList();
  toast(status === "answered" ? "'댓글 달았어요'로 옮겼어요" : "건너뛰었어요");
  if (next && wide()) openItem(next.media_id, true);
  else renderWork();
}

// ---------------------------------------------------------------- 장면 모두 보기

function openScenes() {
  renderScenes();
  const dlg = $("#cl-dialog");
  if (!dlg.open) dlg.showModal();
}

function renderScenes() {
  const it = S.cur?.item;
  const w = S.cur?.watch;
  const dlg = $("#cl-dialog");
  if (!it || !w) { dlg.close(); return; }
  const mid = it.media_id;
  const frames = w.frame_list || [];
  const usedN = new Set((w.used || []).flatMap((u) => u.scenes || []));
  const tOf = (n) => (frames.find((f) => f.n === n) || {}).t;
  const busy = S.busy[mid];
  dlg.innerHTML = `<div class="th-dlg cl-scenes">
    <div class="th-dlg-head">
      <button type="button" class="linkbtn cl-back" data-act="scenes-close">← 댓글 쓰기로</button>
      <h2 id="cl-dialog-title">AI가 본 장면 ${num(frames.length)}장</h2>
      <button type="button" class="th-x" data-act="scenes-close" aria-label="닫기">×</button>
    </div>
    <p class="muted cl-small">${esc(it.title || "")}</p>
    <div class="cl-grid">${frames.map((f) => {
      const sc = sceneOf(w, f.n);
      const used = usedN.has(f.n);
      return `<figure class="cl-scene ${used ? "used" : ""}">
        <div class="cl-img"><img src="${frameUrl(mid, f.n)}" alt="장면 ${f.n}" loading="lazy"><span class="ts">${mmss(f.t)}</span>
          ${used ? '<span class="cl-usedtag">댓글에 씀</span>' : ""}</div>
        <figcaption><b>${esc(sc.text || "(자막 없음)")}</b>${sc.note ? `<span class="muted">${esc(sc.note)}</span>` : ""}</figcaption>
      </figure>`;
    }).join("")}</div>
    <div class="cl-cols">
      <section><h3>AI가 정리한 내용</h3>${summaryHtml(w) || '<p class="muted">없음</p>'}</section>
      <section><h3>댓글에 쓴 곳</h3>${(w.used || []).length ? `<ul class="cl-usedlist">${w.used.map((u) =>
        `<li><span class="mk">${esc(u.phrase)}</span> ← ${(u.scenes || []).length ? u.scenes.map((n) => `${mmss(tOf(n))} 장면`).join(", ") : "제목·설명"}</li>`).join("")}</ul>` : '<p class="muted">없음</p>'}</section>
    </div>
    <section class="cl-fix">
      <h3>AI가 잘못 봤다면</h3>
      <label class="th-lbl" for="cl-fix">고칠 내용</label>
      <input id="cl-fix" class="input" maxlength="300" placeholder="예) 3번 장면은 사용 전이 아니라 사용 후 모습이에요" value="${esc(w.fix || "")}">
      ${busy ? '<div class="loading">AI가 댓글을 다시 쓰는 중…</div>' : `<div class="th-row-btns">
        <button type="button" class="btn primary" data-act="fix" ${S.meta.ai ? "" : "disabled"}>고친 내용으로 댓글 다시 쓰기</button></div>`}
      <p class="hint cl-small">다시 쓸 때는 영상을 다시 보지 않아서 약 15~30원만 들어요.</p>
    </section>
    <p class="muted cl-small cl-cost">이 영상 확인: 장면 ${num(frames.length)}장 · 약 ${won(w.cost)}원${w.rewrites ? ` (다시 쓰기 ${num(w.rewrites)}번 포함)` : ""} · ${esc(dateText(w.watched_at))}</p>
  </div>`;
}

// ---------------------------------------------------------------- 지금 찾기

async function collect() {
  try {
    await api("/api/clip/collect", {});
    S.meta.running = true;
    renderHead();
    toast("지금 찾기 시작했어요. 1~2분 뒤 목록이 바뀌어요.");
    watchRun();
  } catch (e) {
    toast(e.message);
  }
}

function watchRun() {
  clearTimeout(S.runTimer);
  S.runTimer = setTimeout(async () => {
    try {
      await loadMeta();
      renderHead();
      renderPills();
      if (S.meta.running) watchRun();
      else { await loadList(); toast("다 찾았어요"); }
    } catch (e) { watchRun(); }
  }, 5000);
}

// ---------------------------------------------------------------- 이벤트

document.addEventListener("click", async (ev) => {
  const t = ev.target;
  const pill = t.closest("[data-product]");
  if (pill) {
    S.product = pill.dataset.product;
    store("product", S.product);
    S.sel = "";
    S.cur = null;
    renderPills();
    loadList().catch((e) => toast(e.message));
    return;
  }
  const sort = t.closest("[data-sort]");
  if (sort) {
    S.sort = sort.dataset.sort;
    store("sort", S.sort);
    loadList().catch((e) => toast(e.message));
    return;
  }
  const row = t.closest("[data-clip]");
  if (row) { openItem(row.dataset.clip); return; }
  const st = t.closest("[data-style]");
  if (st && S.sel) {
    S.style[S.sel] = st.dataset.style;
    renderWork();
    return;
  }
  const act = t.closest("[data-act]")?.dataset.act;
  if (!act) return;
  const mid = S.sel;
  if (["rewatch", "rewrite", "heard", "plain", "fix", "copy", "done", "skip"].includes(act)) {
    if (!mid || !await canWork(mid) || S.sel !== mid || !t.isConnected) return;
  }
  switch (act) {
    case "collect": collect(); break;
    case "check-review": if (mid) openItem(mid); break;
    case "close":
      S.sel = "";
      S.cur = null;
      clearTimeout(S.pollTimer);
      markRows();
      renderWork();
      break;
    case "rewatch": if (mid) startWatch(mid, true); break;
    case "rewrite": if (mid) rewrite(mid); break;
    case "heard": {
      const heard = ($("#cl-heard")?.value || "").trim();
      if (!heard) { toast("영상에서 들은 말을 한 줄 넣어 주세요"); $("#cl-heard")?.focus(); break; }
      rewrite(mid, { heard });
      break;
    }
    case "plain": S.plainOk[mid] = true; renderWork(); break;
    case "scenes": openScenes(); break;
    case "scenes-close": $("#cl-dialog").close(); break;
    case "fix": {
      const fix = ($("#cl-fix")?.value || "").trim();
      if (!fix) { toast("AI가 잘못 본 내용을 적어 주세요"); $("#cl-fix")?.focus(); break; }
      rewrite(mid, { fix });
      break;
    }
    case "copy": {
      const text = finalText(mid);
      if (!text) { toast("댓글이 비어 있어요"); break; }
      const url = clipUrl(S.cur.item);
      await copyText(text);
      window.open(url, "_blank", "noopener");
      toast("복사했어요. 클립 댓글 칸에 붙여넣으세요");
      break;
    }
    case "done": {
      if (!finalText(mid)) { toast("단 댓글을 칸에 넣어 주세요"); break; }
      finish(mid, "answered");
      break;
    }
    case "skip": if (mid) finish(mid, "skipped"); break;
    default: break;
  }
});

document.addEventListener("input", (ev) => {
  const mid = S.sel;
  if (!mid) return;
  if (ev.target.id === "cl-text") {
    (S.edits[mid] ||= {})[styleOf(mid)] = domToMarked(ev.target);
    queueSave(mid);
  } else if (ev.target.id === "cl-exp") {
    S.exp[mid] = ev.target.value;
  }
});

// 붙여넣기는 글자만 (서식 없이)
document.addEventListener("paste", (ev) => {
  if (ev.target.closest?.("#cl-text") && $("#cl-text").contentEditable === "true") {
    ev.preventDefault();
    document.execCommand("insertText", false, ev.clipboardData.getData("text/plain"));
  }
});

$("#cl-dialog").addEventListener("click", (ev) => {
  if (ev.target === ev.currentTarget) ev.currentTarget.close();  // 바깥을 누르면 닫힘
});

(async () => {
  S.product = recall("product", "");
  S.sort = recall("sort", "rel");
  try {
    await loadMeta();
    if (!S.meta.labels.sort[S.sort]) S.sort = "rel";
    renderHead();
    renderPills();
    await loadList();
    if (S.meta.running) watchRun();
  } catch (e) {
    $("#cl-list").innerHTML = `<div class="empty">서버에 연결할 수 없어요: ${esc(e.message)}</div>`;
  }
})();
