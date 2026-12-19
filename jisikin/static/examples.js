"use strict";

const $ = (sel) => document.querySelector(sel);
let data = null;
let current = "";
let channel = "kin"; // kin: 지식iN 답변 / youtube: 유튜브 댓글
// 채널마다 화면에 쓰는 말
const WORDS = {
  kin: { q: "질문", a: "답변", done: "✓ 답변 달았어요", where: "지식iN" },
  youtube: { q: "영상", a: "댓글", done: "✓ 댓글 달았어요", where: "유튜브" },
  cafe: { q: "카페 글", a: "댓글", done: "✓ 댓글 달았어요", where: "카페" },
  th_post: { q: "참고한 글", a: "새 글", done: "깨끗하게 복사하기", where: "쓰레드" },
  th_comment: { q: "남의 글", a: "댓글", done: "댓글 달았어요", where: "쓰레드" },
  th_reply: { q: "받은 답글", a: "답글", done: "바로 답하기 / 복사만", where: "쓰레드" },
  clip_comment: { q: "클립 영상", a: "댓글", done: "댓글 달았어요", where: "네이버 클립" },
};
// 쓰레드는 한 탭 안에서 새 글 · 남의 글 댓글 · 내 글 답글로 나눔
const TH = [["th_post", "새 글 (바꿔 쓰기)"], ["th_comment", "남의 글 댓글"], ["th_reply", "내 글 답글"]];
const isTh = (c) => c.startsWith("th_");
const visibleProducts = () => data.products.filter((p) => isTh(channel) || channel === "clip_comment" || !p.threads_only);
const W = () => WORDS[channel];
// AI 지시문: 저장 안 한 글 (제품·채널을 바꿔도 남아 있게) {"kin:sinui": "..."}
const unsaved = {};
const PROMPT_MAX = 5000;
const PROMPT_EXAMPLE = {
  kin: "예)\n- 질문자의 상황에 먼저 공감하고, 물어본 것에 바로 답한다.\n- 제품은 마지막에 한 번만, 지인에게 말하듯 짧게 꺼낸다.\n- '추천드려요', '도움이 되실 거예요' 같은 광고 말투는 쓰지 않는다.\n- 3문단 이내, 존댓말.",
  youtube: "예)\n- 영상 내용 중 한 가지를 콕 집어 반응한다.\n- 제품 이야기는 꼭 필요할 때만 한 문장으로.\n- 2~3문장, 이모지는 1개까지.",
  cafe: "예)\n- 글쓴이 고민에 먼저 답하고, 내 경험처럼 자연스럽게 쓴다.\n- 제품 이름은 한 번만, 광고처럼 보이지 않게.\n- 2~4문장, 존댓말.",
  th_post: "예)\n- 첫 줄은 엄마들이 '우리 애도?' 할 상황 한 줄로.\n- 제품 이야기는 끝에서 한 문장만, 광고 말투 없이.\n- 짧은 문단 4~6줄, 물음으로 끝내기.",
  th_comment: "예)\n- 글쓴이 고민에 먼저 공감 한두 문장.\n- 우리 집도 그랬다는 식으로 제품을 자연스럽게.\n- 끝 줄은 '파파로운 한우칩 한번 드셔 보세요 · 프로필에 있어요'.",
  th_reply: "예)\n- 물어본 것에 바로 답하기.\n- 모르는 건 지어내지 말고 [ ] 칸으로 비워 두기.\n- 사려는 질문이면 '프로필에 있어요'로 안내.",
  clip_comment: "예)\n- 영상에서 본 장면이나 자막 한 가지를 콕 집어 반응한다.\n- 내 경험처럼 한 문장, 제품 이름은 꼭 필요할 때만.\n- 2~3문장, 링크·가격은 쓰지 않는다.\n(비워 두면 유튜브 댓글 지시문을 따라요)",
};
const promptKey = () => `${channel}:${current}`;

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function day(iso) { return iso ? iso.slice(0, 10) : ""; }
let toastTimer = null;
function toast(msg) {
  const el = $("#toast");
  el.textContent = msg;
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), 2500);
}
async function api(path, body) {
  const opts = body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json", "X-Jisikin": "1" }, body: JSON.stringify(body),
  };
  const res = await fetch(path, opts);
  let d = {};
  try { d = await res.json(); } catch (e) { /* 무시 */ }
  if (!res.ok) throw new Error(d.error || `요청 실패 (${res.status})`);
  return d;
}

async function load() {
  data = await api("/api/examples");
  const fromHash = location.hash.slice(1);
  if (data.channels.find((c) => c.id === fromHash)) channel = fromHash;  // 쓰레드 칸의 [지시문·예시 고치기]에서 옴
  else { try { channel = localStorage.getItem("jisikin.exChannel") || channel; } catch (e) { /* 무시 */ } }
  if (!data.channels.find((c) => c.id === channel)) channel = "kin";
  if (!current || !visibleProducts().find((p) => p.id === current)) {
    try { current = localStorage.getItem("jisikin.exProduct") || ""; } catch (e) { /* 무시 */ }
    if (!visibleProducts().find((p) => p.id === current)) current = visibleProducts()[0]?.id || "";
  }
  render();
}

function fixProduct() {
  if (!visibleProducts().find((p) => p.id === current)) current = visibleProducts()[0]?.id || "";
}

// 쓰레드 새 글: 조회가 많았던 내 글을 골라 예시로
async function showPicker() {
  const box = $("#ex-pick");
  box.innerHTML = '<div class="loading">불러오는 중…</div>';
  try {
    const d = await api("/api/threads/mine/top");
    box.innerHTML = d.items.length ? `<ul class="th-list">${d.items.map((x, i) => `<li><div>${esc((x.text || "").slice(0, 140))}
      <div class="muted" style="font-size:12px">조회 ${x.views == null ? "-" : x.views.toLocaleString("ko-KR")} · 좋아요 ${x.likes ?? "-"} · ${day(x.timestamp)}${x.origin === "bench" ? " · 벤치마킹한 글" : ""}</div></div>
      <button class="btn small" data-pick="${i}">예시로 넣기</button></li>`).join("")}</ul>`
      : '<div class="empty small">아직 가져온 내 글이 없어요. 쓰레드 토큰을 넣으면 매시간 가져와요.</div>';
    box.dataset.items = JSON.stringify(d.items);
  } catch (e) { box.innerHTML = `<div class="empty small">${esc(e.message)}</div>`; }
}

function cardHtml(ex) {
  const src = ex.source === "manual"
    ? '<span class="badge">직접 추가</span>'
    : ex.edited ? '<span class="badge">직원이 고쳐서 올림</span>' : '<span class="badge">AI 초안 그대로</span>';
  const who = ex.created_by_name ? ` · ${esc(ex.created_by_name)}` : "";
  const title = ex.title
    ? (ex.url ? `<a href="${esc(ex.url)}" target="_blank" rel="noopener">${esc(ex.title)}</a>` : esc(ex.title))
    : `<span class="muted">(${W().q} 없이 ${W().a}만)</span>`;
  return `
  <article class="card ex-card ${ex.starred ? "starred" : ""}" data-id="${ex.id}">
    <div class="card-main">
      <div class="ex-title">${title}</div>
      ${ex.question ? `<p class="snippet">${esc(ex.question)}</p>` : ""}
      <textarea class="ex-answer" spellcheck="false">${esc(ex.answer)}</textarea>
      <div class="meta">${src}<span>${day(ex.created_at)}${who}</span><span>${ex.answer.length.toLocaleString("ko-KR")}자</span></div>
    </div>
    <div class="actions">
      <button class="btn small ${ex.starred ? "primary" : ""}" data-act="star">${ex.starred ? "⭐ 사용 중" : "☆ 예시로 사용"}</button>
      <button class="btn small" data-act="save" hidden>저장</button>
      <button class="btn small" data-act="delete">삭제</button>
    </div>
  </article>`;
}

function promptState(pr, dirty) {
  if (dirty) return { cls: "dirty", text: "저장 안 됨" };
  if (pr.source === "saved") return { cls: "", text: `저장됨 · ${esc(pr.by_name)} · ${esc(day(pr.at).slice(5).replace("-", "/"))}` };
  if (pr.source === "config") return { cls: "", text: "설정 파일에 있던 지침이에요" };
  return { cls: "", text: "아직 없어요" };
}

function promptHtml(p) {
  const w = W();
  const pr = p.prompts[channel];
  const key = promptKey();
  const text = key in unsaved ? unsaved[key] : pr.text;
  const dirty = key in unsaved;
  const st = promptState(pr, dirty);
  const canUndo = !dirty && pr.source === "saved" && pr.prev !== pr.text;
  return `
    <section class="panel prompt-panel" id="prompt">
      <div class="panel-head">
        <h2>AI 지시문 <span class="muted">${esc(p.name)} · ${w.where} ${w.a}</span></h2>
        <span class="pr-state ${st.cls}" id="pr-state">${st.text}</span>
      </div>
      <p class="lead">AI 가 ${w.where} ${w.a} 초안을 쓸 때 <b>가장 먼저 지키는 규칙</b>이에요. 아래 ⭐ 예시보다 우선해요.
        말투, 꼭 넣을 내용, 쓰면 안 되는 표현, 제품을 꺼내는 방식을 적어 주세요. 저장하면 다음 초안부터 바로 적용돼요.</p>
      <textarea id="pr-text" maxlength="${PROMPT_MAX}" spellcheck="false" placeholder="${esc(PROMPT_EXAMPLE[channel])}">${esc(text)}</textarea>
      <div class="pr-foot">
        <button class="btn primary" id="pr-save" ${dirty ? "" : "disabled"}>지시문 저장</button>
        <button class="linkbtn" id="pr-cancel" ${dirty ? "" : "hidden"}>고친 것 취소</button>
        ${canUndo ? '<button class="linkbtn" id="pr-undo">저장 전 내용으로 되돌리기</button>' : ""}
        <span class="muted pr-count" id="pr-count">${text.length.toLocaleString("ko-KR")} / ${PROMPT_MAX.toLocaleString("ko-KR")}자</span>
      </div>
      ${p.guide ? `<details class="pr-guide"><summary>AI 가 함께 읽는 제품 설명 보기 (설정 파일)</summary><pre>${esc(p.guide)}</pre></details>` : ""}
    </section>`;
}

// 지시문 칸은 글 길이에 맞춰 늘어남 (너무 길면 560px 에서 스크롤)
function fitPrompt() {
  const el = $("#pr-text");
  if (!el) return;
  el.style.height = "auto";
  el.style.height = `${Math.min(560, Math.max(200, el.scrollHeight + 2))}px`;
}

function refreshPromptBits() {
  fitPrompt();
  const p = data.products.find((x) => x.id === current);
  const pr = p.prompts[channel];
  const key = promptKey();
  const text = $("#pr-text").value;
  if (text === pr.text) delete unsaved[key]; else unsaved[key] = text;
  const dirty = key in unsaved;
  const st = promptState(pr, dirty);
  $("#pr-state").className = `pr-state ${st.cls}`;
  $("#pr-state").innerHTML = st.text;
  $("#pr-save").disabled = !dirty;
  $("#pr-cancel").hidden = !dirty;
  const undo = $("#pr-undo");
  if (undo) undo.hidden = dirty;
  $("#pr-count").textContent = `${text.length.toLocaleString("ko-KR")} / ${PROMPT_MAX.toLocaleString("ko-KR")}자`;
}

async function savePrompt(text, msg) {
  const p = data.products.find((x) => x.id === current);
  const r = await api("/api/prompts", { product: p.id, channel, text });
  p.prompts = r.prompts;
  delete unsaved[promptKey()];
  render();
  toast(msg);
}

function render() {
  $("#ex-note").innerHTML = data.ai ? "" :
    '<p class="err" style="font-size:13px;margin:8px 0 0">Claude API 키가 없어 AI 초안이 꺼져 있습니다. [설정] → API 키에서 넣으면 여기의 ⭐ 예시가 초안에 쓰입니다.</p>';

  const w = W();
  $("#ex-channels").innerHTML = data.channels.filter((c) => !isTh(c.id)).map((c) => {
    const n = data.items.filter((x) => x.channel === c.id && x.starred).length;
    return `<button type="button" data-channel="${esc(c.id)}" class="${c.id === channel ? "on" : ""}" aria-selected="${c.id === channel}">
      <span class="pf ${({ kin: "kin", cafe: "cf", clip_comment: "cl" })[c.id] || "yt"} mini">${({ kin: "N", cafe: "C", clip_comment: "▶" })[c.id] || "▶"}</span>${esc(c.name)} <span class="muted">⭐ ${n}</span></button>`;
  }).join("") + (() => {
    const n = data.items.filter((x) => isTh(x.channel) && x.starred).length;
    const on = isTh(channel);
    return `<button type="button" data-channel="${on ? esc(channel) : "th_post"}" class="${on ? "on" : ""}" aria-selected="${on}">
      <span class="pf th mini">@</span>쓰레드 <span class="muted">⭐ ${n}</span></button>`;
  })();

  $("#ex-tabs").innerHTML = visibleProducts().map((p) => `
    <button class="tab ${p.id === current ? "active" : ""}" data-product="${esc(p.id)}" style="--c:${esc(p.color)}">
      <span class="dot"></span>${esc(p.name)} <span class="n">⭐ ${p.starred[channel] || 0}/${data.max}</span></button>`).join("");

  const p = data.products.find((x) => x.id === current);
  if (!p) { $("#ex-body").innerHTML = ""; return; }
  const thSeg = isTh(channel) ? `<div class="seg ex-th-seg" role="tablist" aria-label="쓰레드 어디에 쓸 예시">${TH.map(([id, name]) =>
    `<button type="button" data-channel="${id}" class="${id === channel ? "on" : ""}">${name}</button>`).join("")}</div>` : "";
  const mine = data.items.filter((x) => x.product === p.id && x.channel === channel);
  const starred = mine.filter((x) => x.starred);
  const rest = mine.filter((x) => !x.starred);
  const full = (p.starred[channel] || 0) >= data.max;
  const hint = {
    kin: "예전에 채택된 답변 등을 붙여넣으세요",
    cafe: "반응이 좋았던 우리 카페 댓글(글쓴이가 고맙다고 한 것 등)을 붙여넣으세요",
    th_post: "반응 좋았던 우리 쓰레드 글을 붙여넣으세요",
    th_comment: "반응 좋았던 우리 쓰레드 댓글을 붙여넣으세요",
    th_reply: "손님이 좋아했던 우리 답을 붙여넣으세요",
    clip_comment: "반응 좋았던 우리 클립 댓글을 붙여넣으세요",
  }[channel] || "반응이 좋았던 우리 댓글(좋아요·답글이 많이 달린 것 등)을 붙여넣으세요";
  const restTitle = isTh(channel)
    ? { th_post: "고쳐서 복사한 글", th_comment: "단 댓글", th_reply: "보낸 답" }[channel]
    : `직원이 올린 ${w.a}`;
  const restEmpty = isTh(channel)
    ? { th_post: "[우리 글로 바꿔 쓰기]에서 고친 글을 복사하면 여기 쌓여요.", th_comment: "[댓글 달 글]에서 [댓글 달았어요]를 누르면 여기 쌓여요.", th_reply: "[답글함]에서 답을 보내면 여기 쌓여요." }[channel]
    : `직원이 AI 초안으로 ${w.a}을 달고 [${w.done}]를 누르면 여기에 쌓입니다.`;
  const restBlock = isTh(channel)
    ? `<details class="panel"><summary><b>후보 ${rest.length}개 보기</b> <span class="muted">— ${restTitle} · 잘 된 것에 ⭐를 달아 주세요</span></summary>
        ${rest.length ? rest.map(cardHtml).join("") : `<div class="empty small">${restEmpty}</div>`}</details>`
    : `<div class="panel">
      <h2>${restTitle} <span class="muted">${rest.length}개 · 최근 순</span></h2>
      ${rest.length ? rest.map(cardHtml).join("") : `<div class="empty small">${restEmpty}</div>`}
    </div>`;
  const picker = channel === "th_post"
    ? `<div class="panel"><div class="panel-head"><h2>잘 된 내 글에서 고르기</h2><button class="btn small" id="ex-pick-btn">내 글 불러오기</button></div>
        <p class="lead" style="margin:0">조회가 많았던 내 쓰레드 글을 골라 바로 ⭐ 예시로 넣어요.</p><div id="ex-pick"></div></div>`
    : "";

  $("#ex-body").innerHTML = thSeg + promptHtml(p) + `
    <div class="panel" style="--c:${esc(p.color)}">
      <h2>⭐ ${w.where} ${w.a} 초안이 참고하는 예시 <span class="muted">${starred.length} / ${data.max}</span></h2>
      ${starred.length ? starred.map(cardHtml).join("") :
        `<div class="empty small">아직 없습니다. 아래 '직원이 올린 ${w.a}'에서 ⭐를 달거나, 잘 쓴 ${w.a}을 직접 추가하세요.
          <br>예시가 없어도 초안은 위 AI 지시문과 제품 설명대로 만들어져요.</div>`}
    </div>

    <details class="panel" ${starred.length ? "" : "open"}>
      <summary><b>잘 쓴 ${w.a} 직접 추가</b> <span class="muted">— ${hint}</span></summary>
      <div class="ex-form">
        <input id="ex-title" placeholder="${w.q} 제목 (선택)" maxlength="200">
        <textarea id="ex-question" rows="2" placeholder="${w.q} 내용 (선택)" maxlength="1000"></textarea>
        <textarea id="ex-new" rows="${channel === "kin" ? 8 : 4}" placeholder="${w.a} (필수, 20자 이상)" maxlength="5000"></textarea>
        <div><button class="btn primary small" id="ex-add">추가</button>
          <span class="muted" style="font-size:12px">${full ? `⭐가 ${data.max}개라 후보로만 추가됩니다.` : "추가하면 바로 ⭐ 예시로 쓰입니다."}</span></div>
      </div>
    </details>

    ${picker}${restBlock}`;
  fitPrompt();
}

document.addEventListener("click", async (ev) => {
  const ch = ev.target.closest("[data-channel]");
  if (ch) {
    channel = ch.dataset.channel;
    try { localStorage.setItem("jisikin.exChannel", channel); } catch (e) { /* 무시 */ }
    fixProduct();
    history.replaceState(null, "", isTh(channel) ? `#${channel}` : location.pathname);
    render();
    return;
  }
  const tab = ev.target.closest(".tab");
  if (tab) {
    current = tab.dataset.product;
    try { localStorage.setItem("jisikin.exProduct", current); } catch (e) { /* 무시 */ }
    render();
    return;
  }
  if (ev.target.id === "pr-save") {
    try { await savePrompt($("#pr-text").value, "지시문을 저장했어요 — 다음 초안부터 적용돼요"); } catch (e) { toast(e.message); }
    return;
  }
  if (ev.target.id === "pr-cancel") {
    delete unsaved[promptKey()];
    render();
    return;
  }
  if (ev.target.id === "pr-undo") {
    const p = data.products.find((x) => x.id === current);
    try { await savePrompt(p.prompts[channel].prev, "저장 전 내용으로 되돌렸어요"); } catch (e) { toast(e.message); }
    return;
  }
  if (ev.target.id === "ex-pick-btn") { showPicker(); return; }
  const pick = ev.target.closest("[data-pick]");
  if (pick) {
    const x = JSON.parse($("#ex-pick").dataset.items || "[]")[Number(pick.dataset.pick)];
    try {
      const r = await api("/api/examples/add", {
        product: current, channel, title: `내 글 · 조회 ${x.views ?? "-"}`, question: "", answer: x.text || "",
      });
      toast(r.starred ? "⭐ 예시로 넣었어요" : "⭐가 꽉 차서 후보로 넣었어요");
      await load();
    } catch (e) { toast(e.message); }
    return;
  }
  if (ev.target.id === "ex-add") {
    try {
      const r = await api("/api/examples/add", {
        product: current, channel, title: $("#ex-title").value, question: $("#ex-question").value, answer: $("#ex-new").value,
      });
      toast(r.starred ? "추가했습니다 (⭐ 예시로 사용)" : "후보로 추가했습니다");
      await load();
    } catch (e) { toast(e.message); }
    return;
  }
  const btn = ev.target.closest("[data-act]");
  const card = ev.target.closest(".ex-card");
  if (!btn || !card) return;
  const id = card.dataset.id;
  const ex = data.items.find((x) => String(x.id) === id);
  try {
    if (btn.dataset.act === "star") {
      await api(`/api/examples/${id}/star`, { starred: !ex.starred });
      toast(ex.starred ? "⭐를 뺐습니다" : "⭐ 예시로 사용합니다");
      await load();
    } else if (btn.dataset.act === "save") {
      await api(`/api/examples/${id}/update`, { answer: card.querySelector(".ex-answer").value });
      toast("저장했습니다");
      await load();
    } else if (btn.dataset.act === "delete") {
      if (!confirm(`이 ${W().a}을 지울까요?`)) return;
      await api(`/api/examples/${id}/delete`, {});
      toast("지웠습니다");
      await load();
    }
  } catch (e) { toast(e.message); }
});

document.addEventListener("input", (ev) => {
  if (ev.target.id === "pr-text") { refreshPromptBits(); return; }
  if (!ev.target.classList.contains("ex-answer")) return;
  const card = ev.target.closest(".ex-card");
  const ex = data.items.find((x) => String(x.id) === card.dataset.id);
  card.querySelector('[data-act="save"]').hidden = ev.target.value === ex.answer;
});

// 저장 안 한 지시문이 있으면 페이지를 떠나기 전에 브라우저가 한 번 물어봄
window.addEventListener("beforeunload", (ev) => {
  if (Object.keys(unsaved).length) { ev.preventDefault(); ev.returnValue = ""; }
});

load().catch((e) => { $("#ex-body").innerHTML = `<div class="empty">불러오지 못했습니다: ${esc(e.message)}</div>`; });
