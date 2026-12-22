"use strict";
// [쓰레드] 칸: ① 인기 글 ② 댓글 달 글 ③ 내 글 ④ 답글함 + 주제 더하기·바꿔 쓰기 창

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
const TABS = ["popular", "comment", "mine", "replies"];

const S = {
  tab: "popular",
  meta: null,
  product: "",
  sort: "steady",
  days: 7,
  unseen: true,
  popular: [],
  popularTotal: 0,
  firstlines: 0,
  comment: { todo: [], done: [] },
  cFilter: "",
  cSel: "",
  cStyle: {},       // 글마다 고른 초안 종류 (empathy / intro)
  cDrafts: {},      // {post_id: {empathy: "...", intro: "..."}}
  exp: {},          // 경험 한 줄 {post_id: "..."}
  mine: null,
  replies: { buy: [], other: [] },
  rSel: "",
  open: {},         // 펼친 AI 뜯어보기 {post_id: true}
  more: {},         // 본문 '더 보기' {post_id: true}
  busy: {},
  rw: null,         // 바꿔 쓰기 창 {product, post, draft_id, text, ai_text}
};

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function num(n) { return n == null ? "-" : Number(n).toLocaleString("ko-KR"); }
function relTime(iso) {
  if (!iso) return "";
  const t = new Date(iso).getTime();
  const m = Math.round((Date.now() - t) / 60000);
  if (m < 1) return "방금";
  if (m < 60) return `${m}분 전`;
  const h = Math.round(m / 60);
  if (h < 24) return `${h}시간 전`;
  const d = Math.round(h / 24);
  if (d < 30) return `${d}일 전`;
  return iso.slice(0, 10);
}
function whenText(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  const now = new Date();
  const tomorrow = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1);
  const h = d.getHours();
  const part = h < 6 ? "새벽" : h < 12 ? "오전" : h < 18 ? "오후" : "밤";
  const hh = `${part} ${h % 12 || 12}시${d.getMinutes() ? ` ${d.getMinutes()}분` : ""}`;
  if (d.toDateString() === now.toDateString()) return `오늘 ${hh}`;
  if (d.toDateString() === tomorrow.toDateString()) return `내일 ${hh}`;
  return `${d.getMonth() + 1}/${d.getDate()} ${hh}`;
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
  const opts = body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json", "X-Jisikin": "1" }, body: JSON.stringify(body),
  };
  const res = await fetch(path, opts);
  let d = {};
  try { d = await res.json(); } catch (e) { /* 무시 */ }
  if (!res.ok) { const err = new Error(d.error || `요청 실패 (${res.status})`); err.data = d; throw err; }
  return d;
}
function store(key, val) { try { localStorage.setItem(`jisikin.th.${key}`, JSON.stringify(val)); } catch (e) { /* 무시 */ } }
function recall(key, def) {
  try { const v = localStorage.getItem(`jisikin.th.${key}`); return v == null ? def : JSON.parse(v); } catch (e) { return def; }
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
  return text;
}

const product = () => S.meta.products.find((p) => p.id === S.product) || S.meta.products[0];
const productOf = (id) => S.meta.products.find((p) => p.id === id);
const admin = () => S.meta.admin;

// ---------------------------------------------------------------- 공통 머리

async function loadMeta() {
  S.meta = await api("/api/threads/meta");
  if (!S.product || !productOf(S.product)) {
    S.product = recall("product", "") || "";
    if (!productOf(S.product)) S.product = S.meta.account_product || S.meta.products[0]?.id || "";
  }
}

function renderHead() {
  const m = S.meta;
  $("#th-quota").innerHTML = m.token
    ? `<span>오늘 검색 <b>${num(m.quota.used)}</b> / ${num(m.quota.limit)}</span>
       ${m.running ? '<span class="busy-txt">찾는 중…</span>' : `<button class="btn small" id="th-refresh">지금 찾기</button>`}
       <span class="muted">${m.last_run ? `마지막 ${relTime(m.last_run)}` : "아직 안 찾음"}</span>`
    : "";
  const n = m.comment_counts[S.product] || 0;
  $("#cnt-comment").textContent = n ? n : "";
  $("#cnt-replies").textContent = m.replies_new ? m.replies_new : "";
  $$("#th-tabs [data-tab]").forEach((b) => {
    const on = b.dataset.tab === S.tab;
    b.classList.toggle("on", on);
    b.setAttribute("aria-selected", on);
  });
  renderNotice();
}

function renderNotice() {
  const m = S.meta;
  const out = [];
  if (!m.token) {
    out.push(`<div class="notice bad"><b>쓰레드 토큰이 없어요.</b> ${admin() ? '<a href="/settings">[설정] → API 키</a>' : "[설정] → API 키"}에 쓰레드 토큰을 넣으면
      매시간 인기 글·댓글 달 글·내 글 숫자·답글을 가져와요. 지금은 화면만 볼 수 있어요.</div>`);
  }
  const st = m.status || {};
  const lines = [];
  const finding = S.tab === "popular" || S.tab === "comment";
  for (const [k, v] of Object.entries(st)) {
    if (k === "search" && m.check) continue;  // 아래 점검 상자에서 이유까지 보여 줌
    if (k === "search" && S.tab !== "popular" && S.tab !== "comment") continue;
    if ((k === "insights" || k === "basic") && S.tab !== "mine" && S.tab !== "replies") continue;
    if (k === "replies" && S.tab !== "replies") continue;
    if (k === "profile" && S.tab !== "popular") continue;
    lines.push(`<li>${esc(v.error)}</li>`);
  }
  if (lines.length) out.push(`<div class="notice bad"><b>쓰레드에서 못 가져온 것</b><ul>${lines.join("")}</ul></div>`);
  if (m.token && finding) out.push(m.check ? checkHtml(m.check) : `<div class="th-yellow"><b>Meta 앱 검토 전에는 비어 있어요</b> — 검토(threads_keyword_search)를
      통과하기 전에는 Meta 가 내 글만 주는데, 내 글은 이 칸에서 빼요. 통과하면 따로 할 일 없이 남의 글이 쌓이기 시작해요.</div>`);
  $("#th-notice").innerHTML = out.join("");
}

// 쓰레드 연결 점검: 지금 왜 비어 있는지, 토큰에 무슨 권한이 담겼는지, Meta 가 보낸 원래 오류
function checkHtml(c) {
  const parts = [];
  if (c.title) parts.push(`<b>${esc(c.title)}</b>`);
  if (c.todo) parts.push(`<div>${esc(c.todo)}</div>`);
  if (c.state === "scope" && admin()) parts.push('<div><a href="/settings?th=1#threads-connect">[쓰레드 연결하기] 열기</a></div>');
  if (c.state === "review" && admin()) parts.push('<div><a href="/settings/review">앱 검토 준비하기</a></div>');
  if (c.short_token) parts.push(`<div><b>이 토큰은 ${esc(new Date(c.expires_at).toLocaleString("ko-KR"))}에 끝나요.</b> 60일짜리 장기 토큰이 아니에요.</div>`);
  if (!parts.length) return "";
  const chips = c.scopes ? `<ul class="th-scopes">${c.scopes.map((s) =>
    `<li class="${s.ok ? "" : "no"}">${s.ok ? "✓" : "✕"} ${esc(s.use)} <span class="muted">${esc(s.name)}</span></li>`).join("")}</ul>` : "";
  const more = chips || c.raw ? `<details class="th-check" ${c.state === "review" ? "" : "open"}><summary>쓰레드 연결 점검 · ${esc(relTime(c.at))}</summary>
    ${chips ? `<div class="muted">토큰에 담긴 권한</div>${chips}` : ""}
    ${c.raw ? `<div class="muted">Meta 가 보낸 원문</div><code>${esc(c.raw)}</code>` : ""}</details>` : "";
  return `<div class="${c.state === "review" || c.state === "ok" ? "th-yellow" : "notice bad"}">${parts.join("")}${more}</div>`;
}

function pillsHtml(withAdd) {
  return `<nav class="pills th-pills" aria-label="제품">${S.meta.products.map((p) => `
    <button type="button" class="tab ${p.id === S.product ? "active" : ""}" data-product="${esc(p.id)}" style="--c:${esc(p.color)}">
      <span class="dot"></span>${esc(p.name)}</button>`).join("")}
    ${withAdd && admin() ? '<button type="button" class="tab th-add" data-act="product-add">+ 제품 더하기</button>' : ""}
    ${withAdd && admin() && product()?.threads_only ? '<button type="button" class="linkbtn" data-act="product-edit">제품 정보 고치기</button>' : ""}
  </nav>`;
}

async function show(tab) {
  if (!TABS.includes(tab)) tab = "popular";
  S.tab = tab;
  if (location.hash !== `#${tab}`) history.replaceState(null, "", `#${tab}`);
  document.body.classList.remove("working");
  renderHead();
  $("#th-body").innerHTML = '<div class="loading">불러오는 중…</div>';
  try {
    if (tab === "popular") await loadPopular();
    else if (tab === "comment") await loadComment();
    else if (tab === "mine") await loadMine();
    else await loadReplies();
  } catch (e) {
    $("#th-body").innerHTML = `<div class="empty">불러오지 못했어요: ${esc(e.message)}</div>`;
  }
}

// ---------------------------------------------------------------- ① 인기 글

async function loadPopular() {
  const q = new URLSearchParams({ product: S.product, days: S.days, sort: S.sort, unseen: S.unseen ? "1" : "0" });
  const d = await api(`/api/threads/popular?${q}`);
  S.popular = d.items;
  S.popularTotal = d.total;
  S.firstlines = d.firstlines;
  renderPopular();
}

function topicChips() {
  const tps = S.meta.topics.filter((t) => t.product === S.product);
  const chips = tps.map((t) => `<button type="button" class="th-chip ${t.enabled ? "" : "off"}" data-topic="${t.id}"
    title="찾을 말: ${esc(t.keywords.join(", "))}">${esc(t.name)}${t.enabled ? "" : " · 꺼짐"}${t.use_popular ? "" : " · 댓글만"}</button>`).join("");
  const adds = admin()
    ? `<button type="button" class="btn small th-round" data-act="topic-add">+ 주제 더하기</button>
       <button type="button" class="btn small quiet" data-act="topic-suggest">AI 추천 받기</button>`
    : "";
  return `<div class="th-topics">${chips || '<span class="muted">아직 주제가 없어요.</span>'}${adds}</div>`;
}

function badgesHtml(x) {
  const main = [];
  for (const b of x.badges) {
    if (b.kind === "steady" || b.kind === "rank" || b.kind === "days") main.push(b.text);
  }
  const out = [];
  if (main.length) out.push(`<span class="th-bdg ${x.steady ? "good" : ""}">${esc(main.join(" · "))}</span>`);
  for (const b of x.badges) {
    if (b.kind === "rising") out.push(`<span class="th-bdg rise">${esc(b.text)}</span>`);
    if (b.kind === "topics") out.push(`<span class="th-bdg">${esc(b.text)}</span>`);
    if (b.kind === "watch") out.push(`<span class="th-bdg watch">${esc(b.text)}</span>`);
    if (b.kind === "link") out.push(`<span class="th-bdg">${esc(b.text)}</span>`);
  }
  for (const t of x.topics) out.push(`<span class="th-bdg tag">#${esc(t)}</span>`);
  return out.join("");
}

function mediaText(x) {
  return x.local.media === "글만" ? "" : ` · ${esc(x.local.media)}`;
}

function bodyHtml(x) {
  const lines = (x.body || "").split("\n").filter((l) => l.trim());
  const open = S.more[x.post_id] || lines.length <= 4;
  const shown = open ? lines : lines.slice(0, 3);
  return `<p class="th-text">${shown.map(esc).join("<br>")}${open ? "" : ` <button type="button" class="linkish" data-act="more" data-id="${esc(x.post_id)}">더 보기</button>`}</p>`;
}

function analysisHtml(x, first) {
  const a = x.analysis;
  const open = S.open[x.post_id] ?? (first && !!a);
  if (!open) {
    return `<button type="button" class="th-ai-open" data-act="analyze" data-id="${esc(x.post_id)}">
      ${S.busy[`an:${x.post_id}`] ? "AI가 뜯어보는 중…" : "AI 뜯어보기 열기 ▾"}</button>`;
  }
  const rows = [
    ["첫 줄", x.local.first_line ? `“${esc(x.local.first_line)}”` : ""],
    ["길이", esc(x.local.length)],
    ["사진", esc(x.local.media)],
    ["끌린 점", esc(a?.hook || "")],
    ["끝맺음", esc(a?.ending || "")],
    ["빌려 올 틀", esc(a?.frame || "")],
  ].filter((r) => r[1]);
  return `<div class="th-ai">
    <div class="th-ai-head"><b>AI가 뜯어본 이유</b><button type="button" class="linkish" data-act="analyze-close" data-id="${esc(x.post_id)}">접기</button></div>
    <dl>${rows.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join("")}</dl>
    ${a ? "" : `<p class="muted th-small">${S.meta.ai ? "끌린 점·끝맺음은 아직 안 뜯어봤어요." : "Claude API 키를 넣으면 끌린 점·끝맺음도 뜯어봐요."}</p>`}
  </div>`;
}

function popularCard(x, i) {
  const who = x.author ? `@${esc(x.author)}` : "작성자 모름";
  return `<article class="th-card ${x.seen ? "seen" : ""}" data-id="${esc(x.post_id)}">
    <div class="th-badges">${badgesHtml(x)}</div>
    <div class="th-who"><span class="th-av">${esc((x.author || "?").slice(0, 1).toUpperCase())}</span>
      <span><b>${who}</b> · ${esc(relTime(x.published_at || x.first_seen))}${mediaText(x)}</span></div>
    ${bodyHtml(x)}
    ${analysisHtml(x, i === 0)}
    <div class="th-actions">
      <button type="button" class="btn primary" data-act="rewrite" data-id="${esc(x.post_id)}">우리 글로 바꿔 쓰기</button>
      <button type="button" class="btn" data-act="firstline" data-id="${esc(x.post_id)}">첫 줄 모음에 담기</button>
      <a class="btn" href="${esc(x.url)}" target="_blank" rel="noopener" data-act="open" data-id="${esc(x.post_id)}">쓰레드에서 열기</a>
      <button type="button" class="btn quiet" data-act="hide" data-id="${esc(x.post_id)}">안 볼래요</button>
    </div>
  </article>`;
}

function renderPopular() {
  const watch = S.meta.watch.filter((w) => w.product === S.product);
  const watchNew = S.popular.filter((x) => x.badges.some((b) => b.kind === "watch") && !x.seen).length;
  const tps = S.meta.topics.filter((t) => t.product === S.product && t.enabled && t.use_popular);
  let list;
  if (S.popular.length) list = S.popular.map(popularCard).join("");
  else if (!tps.length) list = `<div class="empty"><div class="big">인기 글을 찾을 주제가 없어요</div>위에서 [+ 주제 더하기]로 찾을 말을 넣어 주세요.</div>`;
  else if (S.unseen && S.popularTotal === 0) list = `<div class="empty"><div class="big">아직 모인 인기 글이 없어요</div>오전·오후 한 번씩 인기순으로 찾아요. 여러 날 보이면 '꾸준히 인기'가 붙어요.</div>`;
  else list = `<div class="empty"><div class="big">조건에 맞는 글이 없어요</div>'안 본 글만'을 끄거나 기간을 늘려 보세요.</div>`;
  $("#th-body").innerHTML = `
    <div class="th-panel">
      <div class="th-filters">${pillsHtml(true)}${topicChips()}</div>
      <div class="th-strip">
        <button type="button" class="linkbtn th-watch" data-act="watch"><b>지켜보는 계정 ${watch.length}곳</b>${watch.length ? ` · 새 글 ${watchNew}개` : ""}</button>
        <div class="th-strip-r">
          <label class="sel">정렬 <select id="p-sort"><option value="steady" ${S.sort === "steady" ? "selected" : ""}>꾸준히 인기 순</option>
            <option value="recent" ${S.sort === "recent" ? "selected" : ""}>최신 순</option></select></label>
          <label class="sel"><select id="p-days">${[3, 7, 14, 30].map((d) => `<option value="${d}" ${S.days === d ? "selected" : ""}>최근 ${d}일</option>`).join("")}</select></label>
          <label class="check"><input type="checkbox" id="p-unseen" ${S.unseen ? "checked" : ""}> 안 본 글만</label>
          <button type="button" class="linkbtn" data-act="firstlines">첫 줄 모음 ${S.firstlines}</button>
        </div>
      </div>
      <div class="th-cards">${list}</div>
      <div class="th-import">
        <b>다른 데서 본 터진 글, 주소로 넣기</b>
        <div class="th-import-row"><input id="imp-url" type="url" placeholder="https://www.threads.net/@아이디/post/..." autocomplete="off">
          <button type="button" class="btn" data-act="import">넣고 뜯어보기</button></div>
        <textarea id="imp-text" rows="3" placeholder="글 내용을 못 읽으면 여기에 글을 붙여 넣어 주세요" hidden></textarea>
      </div>
    </div>`;
}

// ---------------------------------------------------------------- ⑦ 우리 글로 바꿔 쓰기 창

function openRewrite(post) {
  S.rw = { product: S.product, post, draft_id: null, text: "", ai_text: "", busy: false };
  renderRewrite();
  $("#th-dialog").showModal();
  runRewrite({});
}

function renderRewrite() {
  const r = S.rw;
  const p = productOf(r.product);
  const post = r.post;
  const a = post?.analysis || {};
  const frame = [
    post?.local?.first_line ? `첫 줄 “${esc(post.local.first_line)}”` : "",
    a.frame ? esc(a.frame) : "",
  ].filter(Boolean).join("<br>");
  const tweaks = [["short", "더 짧게"], ["casual", "더 편한 말투"], ["less_product", "제품 얘기 줄이기"], ["first_line", "첫 줄만 다시"], ["again", "통째로 다시 쓰기"]];
  const len = cleanText(r.text).length;
  $("#th-dialog").innerHTML = `
    <form method="dialog" class="th-dlg th-rw" onsubmit="return false">
      <div class="th-dlg-head"><h2 id="th-dialog-title">우리 글로 바꿔 쓰기 <span class="muted">· ${esc(p?.name || "")}</span></h2>
        <button type="button" class="th-x" data-act="dlg-close" aria-label="닫기">×</button></div>
      ${post ? `<div class="th-ref"><div class="th-ref-k">참고한 글</div><div>@${esc(post.author || "")} · ${esc((post.body || "").split("\n")[0].slice(0, 60))}</div>
        ${frame ? `<div class="th-ref-k">빌려 온 틀</div><div>${frame}</div>` : ""}</div>` : ""}
      <label class="th-lbl" for="rw-text">초안 ${r.busy ? '<span class="busy-txt">AI가 쓰는 중…</span>' : ""}</label>
      <textarea id="rw-text" rows="10" spellcheck="false" ${r.busy ? "disabled" : ""} placeholder="${r.busy ? "AI가 초안을 쓰고 있어요…" : ""}">${esc(r.text)}</textarea>
      <div class="th-count ${len > S.meta.max_text ? "over" : ""}" id="rw-count">${len} / ${S.meta.max_text}자</div>
      <div class="th-lbl">빠른 고치기</div>
      <div class="th-tweaks">${tweaks.map(([k, n]) => `<button type="button" class="btn small" data-tweak="${k}" ${r.busy || !r.text ? "disabled" : ""}>${n}</button>`).join("")}</div>
      <label class="th-lbl" for="rw-note">이번 글만 바꿀 점</label>
      <div class="th-import-row"><input id="rw-note" maxlength="300" placeholder="예) 우리 아이 이야기로, 끝은 물음으로" value="${esc(r.note || "")}">
        <button type="button" class="btn" data-act="rw-again" ${r.busy ? "disabled" : ""}>이대로 다시 쓰기</button></div>
      <div class="th-dlg-foot">
        <button type="button" class="btn primary big" data-act="rw-copy" ${r.busy || !r.text ? "disabled" : ""}>깨끗하게 복사하기</button>
        ${admin() ? `<button type="button" class="btn big" data-act="rw-mine" ${r.busy || !r.text ? "disabled" : ""}>내 글 칸에서 올리기</button>` : ""}
        <label class="check"><input type="checkbox" id="rw-keep" ${recall("keep", true) ? "checked" : ""}> 내가 고친 글을 예시 후보로 남기기</label>
      </div>
      <p class="muted th-small">AI 는 [답변 예시 → 쓰레드 → 새 글]의 지시문을 먼저, 그다음 ⭐ 예시를 따라 써요. 둘이 다르면 지시문이 이겨요.
        ${admin() ? '<a href="/examples#th_post">지시문·예시 고치기</a>' : ""}</p>
    </form>`;
}

async function runRewrite({ tweak = "", note = "" }) {
  const r = S.rw;
  if (!S.meta.ai) {
    r.text = "";
    renderRewrite();
    toast("Claude API 키가 없어 AI 초안을 쓸 수 없어요. [설정] → API 키를 확인해 주세요.");
    return;
  }
  const current = $("#rw-text")?.value || r.text;
  r.busy = true;
  r.note = note;
  renderRewrite();
  try {
    const d = await api("/api/threads/rewrite", {
      product: r.product, post_id: r.post?.post_id || "", draft_id: r.draft_id, current: tweak || note ? current : "", tweak, note,
    });
    if (S.rw !== r) return;
    r.draft_id = d.draft_id;
    r.text = d.text;
    r.ai_text = d.text;
  } catch (e) {
    toast(e.message);
  } finally {
    r.busy = false;
    if (S.rw === r && $("#th-dialog").open) renderRewrite();
  }
}

// ---------------------------------------------------------------- ⑤ 주제 더하기 창

function openTopic(t, preset) {
  const tp = t || { product: S.product, name: preset?.name || "", keywords: preset?.keywords || [], exclude: ["공구", "협찬"], use_popular: true, use_comment: true, enabled: true };
  S.topicDraft = { ...tp, keywords: [...tp.keywords], exclude: [...tp.exclude], suggest: [] };
  renderTopic();
  $("#th-dialog").showModal();
}

function renderTopic() {
  const t = S.topicDraft;
  $("#th-dialog").innerHTML = `
    <form method="dialog" class="th-dlg th-topic" onsubmit="return false">
      <div class="th-dlg-head"><h2 id="th-dialog-title">${t.id ? "주제 고치기" : "주제 더하기"}</h2>
        <button type="button" class="th-x" data-act="dlg-close" aria-label="닫기">×</button></div>
      <label class="th-lbl" for="tp-product">어느 제품에</label>
      <select id="tp-product">${S.meta.products.map((p) => `<option value="${esc(p.id)}" ${p.id === t.product ? "selected" : ""}>${esc(p.name)}</option>`).join("")}</select>
      <label class="th-lbl" for="tp-name">주제 이름</label>
      <input id="tp-name" maxlength="30" value="${esc(t.name)}" placeholder="예) 고기 안 먹는 아이">
      <div class="th-lbl">찾을 말 <span class="muted">— 이 말로 쓰레드를 찾아요 (최대 12개)</span></div>
      <div class="th-kws">${t.keywords.map((k, i) => `<span class="th-kw">${esc(k)}<button type="button" data-kw-del="${i}" aria-label="${esc(k)} 빼기">×</button></span>`).join("")}
        <input id="tp-kw" placeholder="말 넣고 Enter" maxlength="30"></div>
      <div class="th-suggest">
        <button type="button" class="btn small" data-act="kw-suggest" ${S.meta.ai ? "" : "disabled"}>${S.busy.kw ? "AI가 고르는 중…" : "AI 추천"}</button>
        ${t.suggest.map((k) => `<button type="button" class="th-chip ghost" data-kw-add="${esc(k)}">+ ${esc(k)}</button>`).join("")}
      </div>
      <div class="th-lbl">어디에 쓸까요</div>
      <label class="check"><input type="checkbox" id="tp-pop" ${t.use_popular ? "checked" : ""}> 인기 글 (오전·오후 한 번 인기순으로)</label>
      <label class="check"><input type="checkbox" id="tp-com" ${t.use_comment ? "checked" : ""}> 댓글 달 글 (매시간 최신 글)</label>
      <label class="th-lbl" for="tp-ex">빼고 볼 말 <span class="muted">— 쉼표로 나눠요</span></label>
      <input id="tp-ex" value="${esc(t.exclude.join(", "))}" placeholder="공구, 협찬">
      <div class="th-dlg-foot">
        ${t.id ? `<button type="button" class="btn quiet" data-act="tp-toggle">${t.enabled ? "잠깐 끄기" : "다시 켜기"}</button>
          <button type="button" class="btn quiet bad-txt" data-act="tp-del">지우기</button>` : ""}
        <span class="th-grow"></span>
        <button type="button" class="btn" data-act="dlg-close">취소</button>
        <button type="button" class="btn primary" data-act="tp-save">${t.id ? "저장" : "더하기"}</button>
      </div>
    </form>`;
}

function topicFromForm() {
  const t = S.topicDraft;
  t.product = $("#tp-product").value;
  t.name = $("#tp-name").value.trim();
  t.use_popular = $("#tp-pop").checked;
  t.use_comment = $("#tp-com").checked;
  t.exclude = $("#tp-ex").value.split(/[,，]/).map((x) => x.trim()).filter(Boolean);
  const kw = $("#tp-kw").value.trim();
  if (kw && !t.keywords.includes(kw)) t.keywords.push(kw);
  return t;
}

// ---------------------------------------------------------------- 제품 · 지켜보는 계정 · 첫 줄 모음 · AI 주제 추천 창

function openProduct(p) {
  $("#th-dialog").innerHTML = `
    <form method="dialog" class="th-dlg" onsubmit="return false">
      <div class="th-dlg-head"><h2 id="th-dialog-title">${p ? "제품 정보 고치기" : "제품 더하기"}</h2>
        <button type="button" class="th-x" data-act="dlg-close" aria-label="닫기">×</button></div>
      <p class="muted th-small">쓰레드 칸에서만 쓰는 제품이에요. 지식iN·카페 수집에는 들어가지 않아요.</p>
      <label class="th-lbl" for="pd-name">제품 이름</label>
      <input id="pd-name" maxlength="40" value="${esc(p?.name || "")}" placeholder="예) 파파로운 한우칩">
      <label class="th-lbl" for="pd-info">제품 정보 <span class="muted">— AI 가 읽어요. 여기에 없는 사실은 [ ] 칸으로 비워 둬요</span></label>
      <textarea id="pd-info" rows="7" maxlength="3000" placeholder="예) 한우 100%로 만든 아이 간식 칩. 권장 나이, 원재료, 보관 방법, 어디서 파는지…">${esc(p?.info || "")}</textarea>
      <div class="th-dlg-foot">
        ${p ? '<button type="button" class="btn quiet bad-txt" data-act="pd-del">제품 지우기</button>' : ""}
        <span class="th-grow"></span>
        <button type="button" class="btn" data-act="dlg-close">취소</button>
        <button type="button" class="btn primary" data-act="pd-save" data-id="${esc(p?.id || "")}">${p ? "저장" : "더하기"}</button>
      </div>
    </form>`;
  $("#th-dialog").showModal();
}

function openWatch() {
  const list = S.meta.watch.filter((w) => w.product === S.product);
  $("#th-dialog").innerHTML = `
    <form method="dialog" class="th-dlg" onsubmit="return false">
      <div class="th-dlg-head"><h2 id="th-dialog-title">지켜보는 계정 <span class="muted">· ${esc(product()?.name || "")}</span></h2>
        <button type="button" class="th-x" data-act="dlg-close" aria-label="닫기">×</button></div>
      <p class="muted th-small">잘 나가는 계정을 넣어 두면 새 글을 인기 글 칸에 같이 보여 줘요. (Meta 'threads_profile_discovery' 권한이 필요해요)</p>
      <ul class="th-list">${list.map((w) => `<li><b>@${esc(w.username)}</b>
        <span class="muted">${w.error ? esc(w.error) : w.checked_at ? `${relTime(w.checked_at)} 확인` : "아직 확인 전"}</span>
        ${admin() ? `<button type="button" class="linkbtn" data-watch-del="${w.id}">빼기</button>` : ""}</li>`).join("") || '<li class="muted">아직 없어요.</li>'}</ul>
      ${admin() ? `<div class="th-import-row"><input id="wt-name" placeholder="@아이디 또는 프로필 주소">
        <button type="button" class="btn primary" data-act="watch-add">넣기</button></div>` : ""}
    </form>`;
  $("#th-dialog").showModal();
}

async function openFirstlines() {
  const d = await api(`/api/threads/firstlines?product=${encodeURIComponent(S.product)}`);
  $("#th-dialog").innerHTML = `
    <form method="dialog" class="th-dlg" onsubmit="return false">
      <div class="th-dlg-head"><h2 id="th-dialog-title">첫 줄 모음 <span class="muted">· ${esc(product()?.name || "")} ${d.items.length}개</span></h2>
        <button type="button" class="th-x" data-act="dlg-close" aria-label="닫기">×</button></div>
      <p class="muted th-small">눈길 끈 첫 줄을 모아 두는 곳이에요. 누르면 복사돼요.</p>
      <ul class="th-list">${d.items.map((l) => `<li><button type="button" class="th-line" data-copy="${esc(l.line)}">${esc(l.line)}</button>
        <button type="button" class="linkbtn" data-line-del="${l.id}">빼기</button></li>`).join("") || '<li class="muted">아직 없어요. 인기 글 카드의 [첫 줄 모음에 담기]를 눌러 보세요.</li>'}</ul>
    </form>`;
  if (!$("#th-dialog").open) $("#th-dialog").showModal();
}

async function openTopicSuggest() {
  $("#th-dialog").innerHTML = `<form method="dialog" class="th-dlg"><div class="th-dlg-head"><h2 id="th-dialog-title">AI 추천 주제</h2>
    <button type="button" class="th-x" data-act="dlg-close" aria-label="닫기">×</button></div><div class="loading">AI가 고르는 중…</div></form>`;
  $("#th-dialog").showModal();
  try {
    const d = await api("/api/threads/topics/suggest", { product: S.product });
    S.topicSuggest = d.items;
    $("#th-dialog").innerHTML = `<form method="dialog" class="th-dlg" onsubmit="return false"><div class="th-dlg-head"><h2 id="th-dialog-title">AI 추천 주제 <span class="muted">· ${esc(product()?.name || "")}</span></h2>
      <button type="button" class="th-x" data-act="dlg-close" aria-label="닫기">×</button></div>
      <ul class="th-list">${d.items.map((t, i) => `<li><div><b>${esc(t.name)}</b><div class="muted th-small">${esc(t.keywords.join(", "))}</div></div>
        <button type="button" class="btn small" data-suggest="${i}">이 주제로</button></li>`).join("") || '<li class="muted">추천이 없어요.</li>'}</ul></form>`;
  } catch (e) {
    $("#th-dialog").close();
    toast(e.message);
  }
}

// ---------------------------------------------------------------- ② 댓글 달 글

async function loadComment() {
  const q = new URLSearchParams({ product: S.product, filter: S.cFilter });
  S.comment = await api(`/api/threads/comment?${q}`);
  if (!S.comment.todo.find((x) => x.post_id === S.cSel)) S.cSel = window.innerWidth > 1279 ? (S.comment.todo[0]?.post_id || "") : "";
  renderComment();
}

function commentRow(x) {
  const tags = x.tags.map((t) => `<span class="th-tag ${t === "고민 분명" ? "good" : ""}">${esc(t)}</span>`).join("");
  const first = (x.body || "").split("\n").find((l) => l.trim()) || "(내용 없음)";
  return `<button type="button" class="row ${x.post_id === S.cSel ? "sel" : ""}" data-cpost="${esc(x.post_id)}">
    <span class="r-title">${esc(first.slice(0, 90))}</span>
    <span class="r-meta">${tags}<span>@${esc(x.author)}</span><span>${esc(relTime(x.published_at || x.first_seen))}</span>
      <span>${x.has_replies === 0 ? "답글 없음" : x.has_replies === 1 ? "답글 있음" : ""}</span></span>
  </button>`;
}

function renderComment() {
  const p = product();
  const c = S.comment;
  const filters = [["", "전체"], ["worry", "고민이 분명한 글 먼저"], ["day", "24시간 안"], ["few", "댓글 적은 글"]];
  const done = c.done.map((x) => `<div class="row th-done">
      <span class="r-title">${esc((x.body || "").split("\n")[0].slice(0, 80))}</span>
      <span class="r-meta"><span class="ok-txt">댓글 달았어요</span><span>${esc(relTime(x.done_at))}</span>
      ${x.review_ready ? `<a href="${esc(x.url)}" target="_blank" rel="noopener" data-review="${esc(x.post_id)}">반응 보기 ↗</a>` : "<span>3일 뒤 반응 보기</span>"}</span></div>`).join("");
  const tps = S.meta.topics.filter((t) => t.product === S.product && t.enabled && t.use_comment);
  const empty = !tps.length
    ? `<div class="empty small">댓글 달 글을 찾을 주제가 없어요. [인기 글] 칸에서 주제를 더하면서 '댓글 달 글'에 체크해 주세요.</div>`
    : '<div class="empty small">지금 댓글 달 글이 없어요. 매시간 새로 찾아요.</div>';
  $("#th-body").innerHTML = `
    <div class="th-filters th-plain">${pillsHtml(false)}</div>
    <div class="split" id="c-split">
      <div class="list">
        <div class="th-list-head"><b>${esc(p?.name || "")}</b> · 오늘 ${c.todo.length}개</div>
        <div class="th-fchips">${filters.map(([k, n]) => `<button type="button" class="chip ${S.cFilter === k ? "active" : ""}" data-cfilter="${k}">${n}</button>`).join("")}</div>
        <div class="rows">${c.todo.map(commentRow).join("") || empty}${done}</div>
      </div>
      <div class="work" id="c-work"></div>
    </div>`;
  renderCommentWork();
}

function commentText(x) {
  const style = S.cStyle[x.post_id] || "empathy";
  const saved = S.cDrafts[x.post_id] || {};
  return saved[style] ?? (style === "empathy" ? x.draft : "") ?? "";
}

function renderCommentWork() {
  const box = $("#c-work");
  const x = S.comment.todo.find((i) => i.post_id === S.cSel);
  if (!box) return;
  if (!x) { box.innerHTML = ""; document.body.classList.remove("working"); return; }
  const style = S.cStyle[x.post_id] || "empathy";
  const text = commentText(x);
  const busy = S.busy[`c:${x.post_id}:${style}`];
  const slot = S.meta.slot;
  box.innerHTML = `<div class="work-card th-work">
    <div class="w-top"><button type="button" class="back" data-act="work-close">← 목록</button></div>
    <div class="w-meta"><b>@${esc(x.author)}</b><span>${esc(relTime(x.published_at || x.first_seen))}</span>
      <a class="w-right" href="${esc(x.url)}" target="_blank" rel="noopener">쓰레드에서 보기 ↗</a></div>
    <p class="w-body">${esc(x.body)}</p>
    ${x.reason ? `<p class="callout"><b>골라 둔 이유</b> · ${esc(x.reason)}</p>` : ""}
    <div class="draft">
      <div class="d-head"><div class="seg" role="tablist">
        <button type="button" class="${style === "empathy" ? "on" : ""}" data-cstyle="empathy">공감 + 추천</button>
        <button type="button" class="${style === "intro" ? "on" : ""}" data-cstyle="intro">소개</button></div>
        ${text && !busy ? '<button type="button" class="btn small" data-act="c-redo">다시 쓰기</button>' : ""}</div>
      ${busy ? '<div class="loading">AI가 댓글을 쓰는 중…</div>' : text ? `
        <textarea id="c-text" spellcheck="false">${esc(text)}</textarea>
        <label class="th-lbl" for="c-exp">대표님 경험 한 줄 넣기</label>
        <input id="c-exp" class="input" maxlength="120" placeholder="예) 우리 애도 고기 뱉다가 이걸로 처음 먹었어요" value="${esc(S.exp[x.post_id] || "")}">
        <p class="hint">링크는 넣지 않아요 · 복사하면 메모장처럼 깨끗한 글자만 · '${esc(slot)}' 줄은 경험을 안 넣으면 빼고 복사해요</p>`
        : `<div class="d-empty"><button type="button" class="btn primary" data-act="c-draft" ${S.meta.ai ? "" : "disabled"}>AI 댓글 초안 쓰기</button>
          <span class="muted">${S.meta.ai ? "" : "Claude API 키를 넣으면 초안을 써 줘요"}</span></div>`}
    </div>
    <div class="steps">
      <button type="button" class="btn primary big" data-act="c-copy" ${text ? "" : "disabled"}>복사하고 쓰레드 열기</button>
      <div class="th-row-btns">
        <button type="button" class="btn" data-act="c-done">댓글 달았어요</button>
        <button type="button" class="btn" disabled title="자동 등록은 2주 써 보고 정해요">바로 등록 · 2주 뒤 결정</button>
        <button type="button" class="linkbtn" data-act="c-skip">이 글 건너뛰기</button>
      </div>
    </div>
  </div>`;
}

function commentFinal(x) {
  const slot = S.meta.slot;
  let text = $("#c-text")?.value ?? commentText(x);
  const exp = (S.exp[x.post_id] || "").trim();
  if (text.includes(slot)) {
    text = exp ? text.replace(slot, exp) : text.split("\n").filter((l) => l.trim() !== slot).join("\n").replace(slot, "");
  }
  return text;
}

async function commentDraft(x, style) {
  const key = `c:${x.post_id}:${style}`;
  S.busy[key] = true;
  renderCommentWork();
  try {
    const d = await api(`/api/threads/comment/${encodeURIComponent(x.post_id)}/draft`, { style, product: S.product });
    (S.cDrafts[x.post_id] ||= {})[style] = d.draft;
    if (style === "empathy") x.draft = d.draft;
  } catch (e) {
    toast(e.message);
  } finally {
    delete S.busy[key];
    if (S.cSel === x.post_id) renderCommentWork();
  }
}

// ---------------------------------------------------------------- ③ 내 글

async function loadMine() {
  S.mine = await api("/api/threads/mine");
  renderMine();
}

function renderMine() {
  const m = S.mine;
  const ap = productOf(S.meta.account_product);
  const diff = (n, unit = "") => (n == null ? "" : `<span class="${n >= 0 ? "ok-txt" : "bad-txt"}">${n >= 0 ? "+" : ""}${num(n)}${unit}</span>`);
  const maxAvg = Math.max(m.bench.avg || 0, m.direct.avg || 0, 1);
  const bar = (label, v) => `<div class="th-bar"><span class="th-bar-k">${label}</span>
    <span class="th-bar-track"><i style="width:${v.avg ? Math.max(4, Math.round(v.avg * 100 / maxAvg)) : 0}%"></i></span>
    <b>${v.avg == null ? "-" : num(v.avg)}</b><span class="muted">글 ${v.n}개</span></div>`;
  const rows = m.posts.map((p) => `<tr>
      <td class="th-first"><a href="${esc(p.permalink)}" target="_blank" rel="noopener">${esc((p.text || "").split("\n")[0].slice(0, 40) || "(내용 없음)")}</a></td>
      <td class="th-wide">${esc(whenText(p.timestamp))}</td>
      <td class="th-wide"><span class="th-tag ${p.origin === "bench" ? "good" : ""}">${p.origin === "bench" ? "벤치마킹" : "직접"}</span></td>
      <td class="n">${num(p.views)}</td><td class="n th-wide">${num(p.likes)}</td><td class="n">${num(p.replies)}</td></tr>`).join("");
  const sched = m.scheduled.map((s) => `<li><span class="th-tag ${s.status === "fail" ? "bad" : s.status === "done" ? "good" : ""}">
      ${{ wait: "예약", fail: "실패", done: "올림", sending: "올리는 중" }[s.status] || s.status}</span>
      <span>${esc(whenText(s.run_at))}</span><span class="th-sched-text">${esc(s.text.split("\n")[0].slice(0, 40))}</span>
      ${s.error ? `<span class="bad-txt th-small">${esc(s.error)}</span>` : ""}
      ${admin() && (s.status === "wait" || s.status === "fail") ? `<button type="button" class="linkbtn" data-sched-cancel="${s.id}">취소</button>` : ""}</li>`).join("");
  const draft = recall("compose", { text: "", draft_id: null });
  const best = S.meta.best;
  $("#th-body").innerHTML = `
    <div class="th-panel th-mine">
      <div class="th-mine-head"><b>${esc(ap?.name || "")} 계정</b>${S.meta.me ? ` · @${esc(S.meta.me)}` : ""}
        <span class="muted">${m.last_sync ? ` · ${esc(whenText(m.last_sync))}에 숫자 저장` : " · 아직 숫자를 못 가져왔어요"}</span>
        ${admin() ? `<label class="sel th-acc">이 계정이 파는 제품 <select id="acc-product">${S.meta.products.map((p) => `<option value="${esc(p.id)}" ${p.id === S.meta.account_product ? "selected" : ""}>${esc(p.name)}</option>`).join("")}</select></label>` : ""}</div>
      <div class="th-sub">최근 7일</div>
      <div class="kpis th-kpis">
        <div class="kpi"><div class="k-label">팔로워</div><div class="k-num">${num(m.followers)}</div><div class="k-sub">${m.followers_diff == null ? "일주일 전과 비교 전" : `일주일 전보다 ${diff(m.followers_diff)}`}</div></div>
        <div class="kpi"><div class="k-label">조회</div><div class="k-num">${num(m.views)}</div><div class="k-sub">${m.views_pct == null ? `글 ${m.posts_week}개` : `그 전 7일보다 ${diff(m.views_pct, "%")}`}</div></div>
        <div class="kpi"><div class="k-label">답글</div><div class="k-num">${num(m.replies)}</div><div class="k-sub">내 글에 달린 답글</div></div>
        <div class="kpi"><div class="k-label">반응 좋은 시간</div><div class="k-num th-k-small">${best.known ? esc(best.label) : "아직 몰라요"}</div><div class="k-sub">${best.known ? "글 1개당 조회가 가장 많은 때" : "글 5개부터 계산 · 그 전엔 밤 9시"}</div></div>
      </div>
      <div class="th-sub">벤치마킹한 글 vs 그냥 쓴 글 <span class="muted">· 최근 14일, 글 1개당 평균 조회</span></div>
      <div class="th-bars">${bar("벤치마킹한 글", m.bench)}${bar("그냥 쓴 글", m.direct)}</div>
      <div class="th-table-wrap"><table class="th-table">
        <thead><tr><th>첫 줄</th><th class="th-wide">올린 때</th><th class="th-wide">어디서</th><th class="n">조회</th><th class="n th-wide">좋아요</th><th class="n">답글</th></tr></thead>
        <tbody>${rows || '<tr><td colspan="6" class="muted">아직 내 글이 없어요. 토큰을 넣으면 매시간 가져와요.</td></tr>'}</tbody></table></div>
    </div>
    <div class="th-panel">
      <div class="th-sub">새 글 쓰기</div>
      ${admin() ? `
        <textarea id="mine-text" rows="6" spellcheck="false" placeholder="여기에 쓰거나, 인기 글에서 [우리 글로 바꿔 쓰기] → [내 글 칸에서 올리기]로 가져와요">${esc(draft.text || "")}</textarea>
        <div class="th-count" id="mine-count">${cleanText(draft.text).length} / ${S.meta.max_text}자${draft.draft_id ? " · 바꿔 쓰기 초안에서 가져옴" : ""}</div>
        <div class="th-row-btns">
          <button type="button" class="btn primary big" data-act="pub-best">${esc(whenText(S.meta.next_slot))}에 올리기</button>
          <button type="button" class="btn big" data-act="pub-now">지금 바로 올리기</button>
        </div>
        <p class="hint">반응 좋은 시간에 맞춰 예약 · 링크 없이 올려요</p>` : '<p class="muted">글 올리기는 관리자만 할 수 있어요.</p>'}
      ${sched ? `<ul class="th-sched">${sched}</ul>` : ""}
    </div>`;
}

// ---------------------------------------------------------------- ④ 답글함

async function loadReplies() {
  S.replies = await api("/api/threads/replies");
  const all = [...S.replies.buy, ...S.replies.other];
  if (!all.find((r) => r.reply_id === S.rSel)) S.rSel = window.innerWidth > 1279 ? (all[0]?.reply_id || "") : "";
  renderReplies();
}

function replyRow(r) {
  return `<button type="button" class="row ${r.reply_id === S.rSel ? "sel" : ""}" data-reply="${esc(r.reply_id)}">
    <span class="r-title">${r.buy ? '<span class="th-tag good">살래요</span> ' : ""}${esc((r.text || "").slice(0, 80))}</span>
    <span class="r-meta"><span>@${esc(r.username)}</span><span>내 글 '${esc((r.my_post_text || "").split("\n")[0].slice(0, 18))}…'</span>
      <span>${esc(relTime(r.timestamp))}</span>${r.status === "later" ? '<span class="muted">나중에</span>' : ""}</span></button>`;
}

function renderReplies() {
  const { buy, other } = S.replies;
  $("#th-body").innerHTML = `
    <div class="split">
      <div class="list">
        <div class="th-list-head"><b>사려는 질문</b> ${buy.length}</div>
        <div class="rows">${buy.map(replyRow).join("") || '<div class="empty small">사려는 질문이 없어요.</div>'}</div>
        <div class="th-list-head"><b>그 밖</b> ${other.length}</div>
        <div class="rows">${other.map(replyRow).join("") || '<div class="empty small">다른 답글이 없어요.</div>'}</div>
      </div>
      <div class="work" id="r-work"></div>
    </div>`;
  renderReplyWork();
}

function renderReplyWork() {
  const box = $("#r-work");
  const r = [...S.replies.buy, ...S.replies.other].find((x) => x.reply_id === S.rSel);
  if (!box) return;
  if (!r) { box.innerHTML = ""; document.body.classList.remove("working"); return; }
  const busy = S.busy[`r:${r.reply_id}`];
  const hasSlot = /\[[^\]]+\]/.test(r.draft || "");
  box.innerHTML = `<div class="work-card th-work">
    <div class="w-top"><button type="button" class="back" data-act="work-close">← 목록</button></div>
    <div class="th-ref"><div class="th-ref-k">내 글</div><div>${esc((r.my_post_text || "").split("\n")[0].slice(0, 80))}</div></div>
    <div class="w-meta"><b>@${esc(r.username)}</b><span>${esc(relTime(r.timestamp))}</span>
      ${r.permalink ? `<a class="w-right" href="${esc(r.permalink)}" target="_blank" rel="noopener">쓰레드에서 보기 ↗</a>` : ""}</div>
    <p class="w-body">${esc(r.text)}</p>
    <div class="draft">
      <div class="d-head"><b>답 초안</b>${r.draft && !busy ? '<button type="button" class="btn small" data-act="r-redo">다시 쓰기</button>' : ""}</div>
      ${busy ? '<div class="loading">AI가 답을 쓰는 중…</div>' : r.draft ? `<textarea id="r-text" spellcheck="false">${esc(r.draft)}</textarea>
        <p class="notice th-slot" ${hasSlot ? "" : "hidden"} id="r-slot">[ ] 칸은 제품 정보에 아직 없는 내용이에요. 채운 뒤 보내 주세요.</p>`
        : `<div class="d-empty"><button type="button" class="btn primary" data-act="r-draft" ${S.meta.ai ? "" : "disabled"}>AI 답 초안 쓰기</button></div>`}
    </div>
    <div class="steps"><div class="th-row-btns">
      ${admin() ? `<button type="button" class="btn primary big" data-act="r-send" ${r.draft ? "" : "disabled"}>바로 답하기</button>` : ""}
      <button type="button" class="btn big" data-act="r-copy" ${r.draft ? "" : "disabled"}>복사만</button>
      <button type="button" class="btn quiet" data-act="r-later">나중에</button>
    </div></div>
  </div>`;
}

async function replyDraft(r) {
  const key = `r:${r.reply_id}`;
  S.busy[key] = true;
  renderReplyWork();
  try {
    const d = await api(`/api/threads/replies/${encodeURIComponent(r.reply_id)}/draft`, {});
    r.draft = d.draft;
  } catch (e) {
    toast(e.message);
  } finally {
    delete S.busy[key];
    if (S.rSel === r.reply_id) renderReplyWork();
  }
}

// ---------------------------------------------------------------- 누르기

function selectWork(kind, id) {
  if (kind === "c") S.cSel = id; else S.rSel = id;
  $$(kind === "c" ? "[data-cpost]" : "[data-reply]").forEach((b) => b.classList.toggle("sel", b.dataset[kind === "c" ? "cpost" : "reply"] === id));
  if (kind === "c") renderCommentWork(); else renderReplyWork();
  document.body.classList.add("working");
  if (kind === "r") {
    const r = [...S.replies.buy, ...S.replies.other].find((x) => x.reply_id === id);
    if (r && !r.draft && S.meta.ai && !S.busy[`r:${id}`]) replyDraft(r);
  }
}

const popById = (id) => S.popular.find((x) => x.post_id === id);

document.addEventListener("click", async (ev) => {
  const t = ev.target;
  const tabBtn = t.closest("#th-tabs [data-tab]");
  if (tabBtn) { show(tabBtn.dataset.tab); return; }
  const pill = t.closest("[data-product]");
  if (pill) {
    S.product = pill.dataset.product;
    store("product", S.product);
    S.cSel = "";
    show(S.tab);
    return;
  }
  if (t.id === "th-refresh") {
    try { await api("/api/threads/refresh", {}); toast("지금 찾기 시작했어요. 몇 분 뒤 다시 열어 보세요."); S.meta.running = true; renderHead(); } catch (e) { toast(e.message); }
    return;
  }
  const topic = t.closest("[data-topic]");
  if (topic) {
    const tp = S.meta.topics.find((x) => String(x.id) === topic.dataset.topic);
    if (admin()) openTopic(tp); else toast(`찾을 말: ${tp.keywords.join(", ")}`);
    return;
  }
  const cf = t.closest("[data-cfilter]");
  if (cf) { S.cFilter = cf.dataset.cfilter; loadComment(); return; }
  const cp = t.closest("[data-cpost]");
  if (cp) { selectWork("c", cp.dataset.cpost); return; }
  const rp = t.closest("[data-reply]");
  if (rp) { selectWork("r", rp.dataset.reply); return; }
  const cs = t.closest("[data-cstyle]");
  if (cs) {
    const x = S.comment.todo.find((i) => i.post_id === S.cSel);
    S.cStyle[x.post_id] = cs.dataset.cstyle;
    renderCommentWork();
    if (!commentText(x) && S.meta.ai) commentDraft(x, cs.dataset.cstyle);
    return;
  }
  const rv = t.closest("[data-review]");
  if (rv) { api(`/api/threads/comment/${encodeURIComponent(rv.dataset.review)}/reviewed`, {}).catch(() => {}); return; }
  const kwDel = t.closest("[data-kw-del]");
  if (kwDel) { topicFromForm(); S.topicDraft.keywords.splice(Number(kwDel.dataset.kwDel), 1); renderTopic(); return; }
  const kwAdd = t.closest("[data-kw-add]");
  if (kwAdd) {
    topicFromForm();
    const k = kwAdd.dataset.kwAdd;
    if (!S.topicDraft.keywords.includes(k)) S.topicDraft.keywords.push(k);
    S.topicDraft.suggest = S.topicDraft.suggest.filter((x) => x !== k);
    renderTopic();
    return;
  }
  const sug = t.closest("[data-suggest]");
  if (sug) { $("#th-dialog").close(); openTopic(null, S.topicSuggest[Number(sug.dataset.suggest)]); return; }
  const wd = t.closest("[data-watch-del]");
  if (wd) {
    try { await api(`/api/threads/watch/${wd.dataset.watchDel}/delete`, {}); await loadMeta(); openWatch(); } catch (e) { toast(e.message); }
    return;
  }
  const ld = t.closest("[data-line-del]");
  if (ld) { try { await api(`/api/threads/firstlines/${ld.dataset.lineDel}/delete`, {}); S.firstlines -= 1; await openFirstlines(); } catch (e) { toast(e.message); } return; }
  const cp2 = t.closest("[data-copy]");
  if (cp2) { await copyText(cp2.dataset.copy); toast("첫 줄을 복사했어요"); return; }
  const sc = t.closest("[data-sched-cancel]");
  if (sc) {
    if (!confirm("이 예약을 취소할까요?")) return;
    try { await api(`/api/threads/scheduled/${sc.dataset.schedCancel}/cancel`, {}); toast("예약을 취소했어요"); loadMine(); } catch (e) { toast(e.message); }
    return;
  }
  const tw = t.closest("[data-tweak]");
  if (tw) { runRewrite({ tweak: tw.dataset.tweak, note: $("#rw-note")?.value || "" }); return; }

  const btn = t.closest("[data-act]");
  if (!btn) return;
  const act = btn.dataset.act;
  const id = btn.dataset.id;
  try {
    switch (act) {
      case "dlg-close": $("#th-dialog").close(); S.rw = null; return;
      case "more": S.more[id] = true; renderPopular(); return;
      case "analyze-close": S.open[id] = false; renderPopular(); return;
      case "analyze": {
        const x = popById(id);
        if (x.analysis || !S.meta.ai) { S.open[id] = true; renderPopular(); return; }
        S.busy[`an:${id}`] = true;
        renderPopular();
        try {
          const d = await api(`/api/threads/popular/${encodeURIComponent(id)}/analyze`, {});
          x.analysis = d.analysis;
          S.open[id] = true;
        } finally { delete S.busy[`an:${id}`]; renderPopular(); }
        return;
      }
      case "rewrite": {
        const x = popById(id);
        api(`/api/threads/popular/${encodeURIComponent(id)}/seen`, {}).catch(() => {});
        x.seen = true;
        openRewrite(x);
        return;
      }
      case "open": api(`/api/threads/popular/${encodeURIComponent(id)}/seen`, {}).catch(() => {}); return;
      case "firstline": {
        const x = popById(id);
        const r = await api("/api/threads/firstlines", { product: S.product, line: x.local.first_line, post_id: id });
        if (r.added) { S.firstlines += 1; renderPopular(); }
        toast(r.added ? "첫 줄 모음에 담았어요" : "이미 담은 첫 줄이에요");
        return;
      }
      case "hide": {
        await api(`/api/threads/popular/${encodeURIComponent(id)}/hide`, { hidden: true });
        S.popular = S.popular.filter((x) => x.post_id !== id);
        renderPopular();
        toast("이 글은 이제 안 보여요");
        return;
      }
      case "firstlines": await openFirstlines(); return;
      case "watch": openWatch(); return;
      case "watch-add": {
        await api("/api/threads/watch", { product: S.product, username: $("#wt-name").value });
        await loadMeta();
        openWatch();
        toast("넣었어요. 다음 오전·오후 찾을 때 글을 가져와요");
        return;
      }
      case "import": {
        const url = $("#imp-url").value.trim();
        const text = $("#imp-text").hidden ? "" : $("#imp-text").value.trim();
        btn.disabled = true;
        try {
          await api("/api/threads/popular/import", { product: S.product, url, text });
          toast("넣었어요. 맨 위나 '최신 순'에서 볼 수 있어요");
          S.unseen = false;
          S.sort = "recent";
          await loadPopular();
        } catch (e) {
          if (e.data?.need_text) { $("#imp-text").hidden = false; $("#imp-text").focus(); }
          throw e;
        } finally { btn.disabled = false; }
        return;
      }
      case "product-add": openProduct(null); return;
      case "product-edit": openProduct(product()); return;
      case "pd-save": {
        const r = await api("/api/threads/products", { id: btn.dataset.id || "", name: $("#pd-name").value, info: $("#pd-info").value });
        $("#th-dialog").close();
        S.product = r.id;
        store("product", S.product);
        await loadMeta();
        show(S.tab);
        toast("저장했어요");
        return;
      }
      case "pd-del": {
        if (!confirm(`'${product().name}'과 그 주제를 모두 지울까요?`)) return;
        await api(`/api/threads/products/${encodeURIComponent(S.product)}/delete`, {});
        $("#th-dialog").close();
        S.product = "";
        await loadMeta();
        show(S.tab);
        return;
      }
      case "topic-add": openTopic(null); return;
      case "topic-suggest": await openTopicSuggest(); return;
      case "kw-suggest": {
        const tp = topicFromForm();
        if (!tp.name) { toast("주제 이름을 먼저 넣어 주세요"); return; }
        S.busy.kw = true;
        renderTopic();
        try {
          const d = await api("/api/threads/keywords/suggest", { product: tp.product, topic: tp.name, have: tp.keywords });
          tp.suggest = d.items;
        } finally { delete S.busy.kw; renderTopic(); }
        return;
      }
      case "tp-save": {
        const tp = topicFromForm();
        await api("/api/threads/topics", tp);
        $("#th-dialog").close();
        await loadMeta();
        show(S.tab);
        toast(tp.id ? "저장했어요" : "주제를 더했어요. 다음 찾기부터 들어가요");
        return;
      }
      case "tp-toggle": {
        const tp = S.topicDraft;
        await api(`/api/threads/topics/${tp.id}/toggle`, { enabled: !tp.enabled });
        $("#th-dialog").close();
        await loadMeta();
        show(S.tab);
        return;
      }
      case "tp-del": {
        if (!confirm(`'${S.topicDraft.name}' 주제를 지울까요? 모아 둔 순위 기록도 지워져요.`)) return;
        await api(`/api/threads/topics/${S.topicDraft.id}/delete`, {});
        $("#th-dialog").close();
        await loadMeta();
        show(S.tab);
        return;
      }
      // --- 바꿔 쓰기 창
      case "rw-again": runRewrite({ note: $("#rw-note").value || "", tweak: "" }); return;
      case "rw-copy": {
        const r = S.rw;
        const text = await copyText($("#rw-text").value);
        const keep = $("#rw-keep").checked;
        store("keep", keep);
        if (r.draft_id) api(`/api/threads/drafts/${r.draft_id}/copied`, { text, keep_example: keep }).catch(() => {});
        toast(keep ? "복사했어요 · 예시 후보에도 남겼어요" : "복사했어요");
        return;
      }
      case "rw-mine": {
        const r = S.rw;
        const text = cleanText($("#rw-text").value);
        store("compose", { text, draft_id: r.draft_id, product: r.product });
        if (r.draft_id) api(`/api/threads/drafts/${r.draft_id}/copied`, { text, keep_example: $("#rw-keep").checked }).catch(() => {});
        $("#th-dialog").close();
        S.rw = null;
        show("mine");
        return;
      }
      // --- 댓글 달 글
      case "work-close": document.body.classList.remove("working"); return;
      case "c-draft": case "c-redo": {
        const x = S.comment.todo.find((i) => i.post_id === S.cSel);
        commentDraft(x, S.cStyle[x.post_id] || "empathy");
        return;
      }
      case "c-copy": {
        const x = S.comment.todo.find((i) => i.post_id === S.cSel);
        const had = ($("#c-text")?.value || "").includes(S.meta.slot) && !(S.exp[x.post_id] || "").trim();
        await copyText(commentFinal(x));
        toast(had ? "복사했어요 · 경험 한 줄 칸은 비어 있어서 뺐어요" : "복사했어요 · 쓰레드에 붙여 넣으세요");
        window.open(x.url, "_blank", "noopener");
        return;
      }
      case "c-done": {
        const x = S.comment.todo.find((i) => i.post_id === S.cSel);
        await api(`/api/threads/comment/${encodeURIComponent(x.post_id)}/done`, { draft: commentFinal(x) });
        toast("댓글 달았어요 · 3일 뒤 반응을 볼 수 있어요");
        S.cSel = "";
        document.body.classList.remove("working");
        await loadMeta();
        renderHead();
        loadComment();
        return;
      }
      case "c-skip": {
        const x = S.comment.todo.find((i) => i.post_id === S.cSel);
        await api(`/api/threads/comment/${encodeURIComponent(x.post_id)}/skip`, {});
        S.cSel = "";
        document.body.classList.remove("working");
        loadComment();
        return;
      }
      // --- 내 글
      case "pub-best": case "pub-now": {
        const text = cleanText($("#mine-text").value);
        const draft = recall("compose", {});
        if (!text) { toast("올릴 글을 넣어 주세요"); return; }
        if (act === "pub-now" && !confirm("지금 바로 쓰레드에 올릴까요?")) return;
        btn.disabled = true;
        try {
          const r = await api("/api/threads/publish", {
            text, when: act === "pub-now" ? "now" : "best", product: draft.product || S.meta.account_product,
            draft_id: draft.text && cleanText(draft.text) === text ? draft.draft_id : (draft.draft_id || null),
          });
          store("compose", { text: "", draft_id: null });
          toast(act === "pub-now" ? "쓰레드에 올렸어요" : `${whenText(r.run_at)}에 올릴게요`);
          await loadMine();
        } finally { btn.disabled = false; }
        return;
      }
      // --- 답글함
      case "r-draft": case "r-redo": {
        const r = [...S.replies.buy, ...S.replies.other].find((x) => x.reply_id === S.rSel);
        replyDraft(r);
        return;
      }
      case "r-send": {
        const r = [...S.replies.buy, ...S.replies.other].find((x) => x.reply_id === S.rSel);
        const text = cleanText($("#r-text").value);
        if (/\[[^\]]+\]/.test(text)) { toast("[ ] 칸을 먼저 채워 주세요"); return; }
        if (!confirm("이 답을 쓰레드에 바로 올릴까요?")) return;
        btn.disabled = true;
        try {
          await api(`/api/threads/replies/${encodeURIComponent(r.reply_id)}/answer`, { text });
          toast("답을 올렸어요");
          S.rSel = "";
          await loadMeta();
          renderHead();
          loadReplies();
        } finally { btn.disabled = false; }
        return;
      }
      case "r-copy": {
        const r = [...S.replies.buy, ...S.replies.other].find((x) => x.reply_id === S.rSel);
        const text = await copyText($("#r-text").value);
        await api(`/api/threads/replies/${encodeURIComponent(r.reply_id)}/status`, { status: "answered", text });
        toast("복사했어요 · 답한 걸로 표시했어요");
        if (r.permalink) window.open(r.permalink, "_blank", "noopener");
        S.rSel = "";
        await loadMeta();
        renderHead();
        loadReplies();
        return;
      }
      case "r-later": {
        await api(`/api/threads/replies/${encodeURIComponent(S.rSel)}/status`, { status: "later" });
        toast("나중에 볼게요");
        S.rSel = "";
        loadReplies();
        return;
      }
      default:
    }
  } catch (e) {
    toast(e.message);
  }
});

document.addEventListener("change", async (ev) => {
  const t = ev.target;
  if (t.id === "p-sort") { S.sort = t.value; store("sort", S.sort); loadPopular(); }
  else if (t.id === "p-days") { S.days = Number(t.value); store("days", S.days); loadPopular(); }
  else if (t.id === "p-unseen") { S.unseen = t.checked; store("unseen", S.unseen); loadPopular(); }
  else if (t.id === "acc-product") {
    try { await api("/api/threads/account-product", { product: t.value }); S.meta.account_product = t.value; toast("저장했어요"); renderMine(); } catch (e) { toast(e.message); }
  }
});

document.addEventListener("input", (ev) => {
  const t = ev.target;
  if (t.id === "rw-text" && S.rw) {
    S.rw.text = t.value;
    const len = cleanText(t.value).length;
    const c = $("#rw-count");
    c.textContent = `${len} / ${S.meta.max_text}자`;
    c.classList.toggle("over", len > S.meta.max_text);
  } else if (t.id === "c-exp") {
    S.exp[S.cSel] = t.value;
  } else if (t.id === "c-text") {
    const x = S.comment.todo.find((i) => i.post_id === S.cSel);
    (S.cDrafts[x.post_id] ||= {})[S.cStyle[x.post_id] || "empathy"] = t.value;
  } else if (t.id === "mine-text") {
    const d = recall("compose", {});
    store("compose", { ...d, text: t.value });
    $("#mine-count").textContent = `${cleanText(t.value).length} / ${S.meta.max_text}자`;
  } else if (t.id === "r-text") {
    const r = [...S.replies.buy, ...S.replies.other].find((x) => x.reply_id === S.rSel);
    r.draft = t.value;
    $("#r-slot").hidden = !/\[[^\]]+\]/.test(t.value);
  }
});

document.addEventListener("keydown", (ev) => {
  if (ev.target.id === "tp-kw" && ev.key === "Enter") {
    ev.preventDefault();
    topicFromForm();
    renderTopic();
    $("#tp-kw").focus();
  } else if (ev.target.id === "imp-url" && ev.key === "Enter") {
    ev.preventDefault();
    $('[data-act="import"]').click();
  }
});

$("#th-dialog").addEventListener("close", () => { S.rw = null; });
window.addEventListener("hashchange", () => show(location.hash.slice(1)));

(async () => {
  S.sort = recall("sort", "steady");
  S.days = recall("days", 7);
  S.unseen = recall("unseen", true);
  try {
    await loadMeta();
  } catch (e) {
    $("#th-body").innerHTML = `<div class="empty">불러오지 못했어요: ${esc(e.message)}</div>`;
    return;
  }
  show(location.hash.slice(1) || "popular");
})();
