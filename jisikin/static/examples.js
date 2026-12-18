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
};
const W = () => WORDS[channel];
// AI 지시문: 저장 안 한 글 (제품·채널을 바꿔도 남아 있게) {"kin:sinui": "..."}
const unsaved = {};
const PROMPT_MAX = 5000;
const PROMPT_EXAMPLE = {
  kin: "예)\n- 질문자의 상황에 먼저 공감하고, 물어본 것에 바로 답한다.\n- 제품은 마지막에 한 번만, 지인에게 말하듯 짧게 꺼낸다.\n- '추천드려요', '도움이 되실 거예요' 같은 광고 말투는 쓰지 않는다.\n- 3문단 이내, 존댓말.",
  youtube: "예)\n- 영상 내용 중 한 가지를 콕 집어 반응한다.\n- 제품 이야기는 꼭 필요할 때만 한 문장으로.\n- 2~3문장, 이모지는 1개까지.",
  cafe: "예)\n- 글쓴이 고민에 먼저 답하고, 내 경험처럼 자연스럽게 쓴다.\n- 제품 이름은 한 번만, 광고처럼 보이지 않게.\n- 2~4문장, 존댓말.",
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
  try { channel = localStorage.getItem("jisikin.exChannel") || channel; } catch (e) { /* 무시 */ }
  if (!data.channels.find((c) => c.id === channel)) channel = "kin";
  if (!current || !data.products.find((p) => p.id === current)) {
    try { current = localStorage.getItem("jisikin.exProduct") || ""; } catch (e) { /* 무시 */ }
    if (!data.products.find((p) => p.id === current)) current = data.products[0]?.id || "";
  }
  render();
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
  $("#ex-channels").innerHTML = data.channels.map((c) => {
    const n = data.items.filter((x) => x.channel === c.id && x.starred).length;
    return `<button type="button" data-channel="${esc(c.id)}" class="${c.id === channel ? "on" : ""}" aria-selected="${c.id === channel}">
      <span class="pf ${({ kin: "kin", cafe: "cf" })[c.id] || "yt"} mini">${({ kin: "N", cafe: "C" })[c.id] || "▶"}</span>${esc(c.name)} <span class="muted">⭐ ${n}</span></button>`;
  }).join("");

  $("#ex-tabs").innerHTML = data.products.map((p) => `
    <button class="tab ${p.id === current ? "active" : ""}" data-product="${esc(p.id)}" style="--c:${esc(p.color)}">
      <span class="dot"></span>${esc(p.name)} <span class="n">⭐ ${p.starred[channel] || 0}/${data.max}</span></button>`).join("");

  const p = data.products.find((x) => x.id === current);
  if (!p) { $("#ex-body").innerHTML = ""; return; }
  const mine = data.items.filter((x) => x.product === p.id && x.channel === channel);
  const starred = mine.filter((x) => x.starred);
  const rest = mine.filter((x) => !x.starred);
  const full = (p.starred[channel] || 0) >= data.max;
  const hint = channel === "kin"
    ? "예전에 채택된 답변 등을 붙여넣으세요"
    : channel === "cafe"
      ? "반응이 좋았던 우리 카페 댓글(글쓴이가 고맙다고 한 것 등)을 붙여넣으세요"
      : "반응이 좋았던 우리 댓글(좋아요·답글이 많이 달린 것 등)을 붙여넣으세요";

  $("#ex-body").innerHTML = promptHtml(p) + `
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

    <div class="panel">
      <h2>직원이 올린 ${w.a} <span class="muted">${rest.length}개 · 최근 순</span></h2>
      ${rest.length ? rest.map(cardHtml).join("") :
        `<div class="empty small">직원이 AI 초안으로 ${w.a}을 달고 [${w.done}]를 누르면 여기에 쌓입니다.</div>`}
    </div>`;
  fitPrompt();
}

document.addEventListener("click", async (ev) => {
  const ch = ev.target.closest("[data-channel]");
  if (ch) {
    channel = ch.dataset.channel;
    try { localStorage.setItem("jisikin.exChannel", channel); } catch (e) { /* 무시 */ }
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
