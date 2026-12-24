"use strict";
// 검토 화면에서 고친 두 초안은 이 탭에만 보관하고, 개별 승인 때 최종 문구 하나만 전달한다.
const $ = (selector, root = document) => root.querySelector(selector);
const cards = new Map();
const labels = {
  draft: "검토 전", queued: "등록 대기", checking: "영상 확인 중", sending: "등록 중",
  uncertain: "등록 확인 필요", failed: "등록 실패", sent: "등록 완료",
};
const groups = {
  draft: "draft", queued: "waiting", checking: "waiting", sending: "waiting",
  uncertain: "attention", failed: "attention", sent: "sent",
};
let device = {}, filter = "all", revision = 0, refreshing = false, changingDevice = false;
let toastTimer;

function esc(text) {
  return String(text ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function showError(text = "") {
  $("#rv-error").textContent = text;
  $("#rv-error").hidden = !text;
}

function toast(text) {
  $("#toast").textContent = text;
  $("#toast").classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $("#toast").classList.remove("show"), 4000);
}

async function api(path = "", body) {
  const opts = { headers: { "X-Jisikin": "1" }, cache: "no-store" };
  if (body) {
    opts.method = "POST";
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const res = await fetch("/api/clip/review" + path, opts).catch(() => {
    throw new Error("센터에 연결하지 못했어요. 새로고침해서 결과를 먼저 확인하세요.");
  });
  if (res.redirected || res.status === 401) throw new Error("관리자로 다시 로그인해 주세요.");
  const data = await res.json().catch(() => null);
  if (!res.ok || !data) throw new Error(data?.error || "센터 응답을 확인할 수 없어요. 목록을 새로고침해 주세요.");
  return data;
}

function when(iso) {
  if (!iso) return "";
  return new Date(iso).toLocaleString("ko-KR", {
    month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", timeZone: "Asia/Seoul",
  });
}

function hideCode() {
  $("#rv-code").textContent = "";
  $("#rv-code-box").hidden = true;
}
$("#rv-hide").onclick = hideCode;
window.addEventListener("pagehide", hideCode);
$("#rv-copy").onclick = async () => {
  try {
    await navigator.clipboard.writeText($("#rv-code").textContent);
    toast("연결 코드를 복사했어요.");
  } catch {
    toast("코드를 선택한 뒤 직접 복사해 주세요.");
  }
};

function renderDevice(info) {
  device = info;
  const {paired, online, paused, last_seen, needs_update} = info;
  $("#rv-upgrade").hidden = !paired || !paused;
  $("#rv-setup").hidden = !!needs_update;
  const status = $("#rv-status");
  status.className = "th-tag" + (online && !paused ? " good" : "");
  status.textContent = !paired ? "연결 안 됨" : needs_update ? "업데이트 필요" : paused ? "일시정지" : online ? "연결됨" : "오프라인";
  $("#rv-seen").textContent = last_seen && paired ? "마지막 연결 " + when(last_seen) : "";
  $("#rv-device-note").textContent = !paired ? "가상 PC를 연결하면 영상별로 등록을 승인할 수 있어요."
    : needs_update ? "구버전 확장이 연결돼 등록을 멈췄어요. 아래 [가상 PC 연결 방법]에서 업데이트 순서를 확인하세요."
    : paused ? "승인한 댓글은 다시 시작할 때까지 대기해요."
    : !online ? "승인한 댓글은 가상 PC의 크롬 확장이 연결될 때까지 대기해요."
    : "약 1분마다 승인된 댓글을 한 건씩 확인해요. 댓글 등록 전 네이버 계정을 확인하세요.";
  for (const btn of document.querySelectorAll("[data-device]")) {
    const action = btn.dataset.device;
    btn.hidden = action !== "pair" && (!paired || (action === "pause" && paused) || (action === "resume" && !paused));
    if (action === "pair") btn.textContent = paired ? "연결 코드 재발급" : "연결 코드 발급";
    btn.disabled = changingDevice || (action === "resume" && !!needs_update);
  }
  if (online || !paired) hideCode();
  for (const card of cards.values()) validate(card);
}

async function changeDevice(action) {
  if (changingDevice) return;
  if (device.paired && ["pair", "disconnect"].includes(action)) {
    const verb = action === "pair" ? "코드를 다시 발급할까요?" : "가상 PC 연결을 해제할까요?";
    if (!confirm(verb + "\n기존 연결이 끊기고 대기 중인 승인이 취소돼요.")) return;
  }
  if (action === "resume" && !confirm("다시 시작할까요? 대기 중인 댓글부터 등록해요.")) return;
  revision++;
  changingDevice = true;
  renderDevice(device);
  try {
    const result = await api("/device", {action});
    device = result.device;
    if (action === "pair" && result.token) {
      $("#rv-code").textContent = result.token;
      $("#rv-code-box").hidden = false;
    }
  } catch (e) {
    toast(e.message);
  } finally {
    changingDevice = false;
    renderDevice(device);
    refresh();
  }
}
document.querySelectorAll("[data-device]").forEach(btn => btn.onclick = () => changeDevice(btn.dataset.device));

function visual(item) {
  const url = "https://m.naver.com/shorts/?seedMediaId=" + encodeURIComponent(item.media_id) + "&amp;serviceType=CLIP";
  const images = (item.mode === "video" ? item.frames || [] : []).map(n => {
    const src = "/api/clip/item/" + encodeURIComponent(item.media_id) + "/frame/" + encodeURIComponent(n) + ".jpg";
    return `<a href="${src}" target="_blank" rel="noopener" title="장면 크게 보기"><img src="${src}" alt="장면 ${esc(n)}" loading="lazy"></a>`;
  });
  const summary = (item.summary || []).map(s => `<li>${esc(s)}</li>`).join("");
  const thumb = /^https:\/\//i.test(item.thumbnail) || /^\/[^/]/.test(item.thumbnail)
    ? `<img src="${esc(item.thumbnail)}" alt="" loading="lazy" referrerpolicy="no-referrer">` : "";
  return `<div class="rv-head">
      <a class="cl-thumb" href="${url}" target="_blank" rel="noopener noreferrer" aria-label="클립 원문 열기">${thumb}</a>
      <div>
        <div class="rv-line rv-detail">${esc([item.product, item.keyword].filter(Boolean).join(" · "))}</div>
        <h2><a class="rv-title" href="${url}" target="_blank" rel="noopener noreferrer">${esc(item.title || "제목 없음")}</a></h2>
        <p>${esc(item.author || "채널 정보 없음")}</p>
        <a class="rv-open" href="${url}" target="_blank" rel="noopener noreferrer">클립 원문 열기 ↗</a>
      </div>
    </div>
    ${images.length ? `<div class="rv-pictures">${images.join("")}</div>` : ""}
    <div class="rv-summary">
      <b>${item.mode === "thumb" ? "AI가 대표 사진만 봤어요" : "AI 영상 요약"}</b>
      ${summary ? `<ul class="cl-sum">${summary}</ul>` : " · 원문에서 내용을 확인하세요."}
    </div>`;
}

// 다른 탭으로 나가지 않고 같은 영상의 장면을 차례대로 본다.
const scenes = $("#rv-scenes");
$("#rv-list").addEventListener("click", ev => {
  const link = ev.target.closest(".rv-pictures a");
  if (!link || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
  ev.preventDefault();
  const card = link.closest(".rv-card");
  const pictures = [...card.querySelectorAll(".rv-pictures a")];
  let index = pictures.indexOf(link);
  function step(by) {
    index = Math.max(0, Math.min(index + by, pictures.length - 1));
    $("img", scenes).src = pictures[index].href;
    $("img", scenes).alt = "장면 " + (index + 1);
    $("#rv-index").textContent = (index + 1) + " / " + pictures.length;
    $("#rv-prev").disabled = index === 0;
    $("#rv-next").disabled = index === pictures.length - 1;
  }
  $("#rv-scene-title").textContent = $(".rv-title", card).textContent;
  $("#rv-prev").onclick = () => step(-1);
  $("#rv-next").onclick = () => step(1);
  $("#rv-close").onclick = () => scenes.close();
  scenes.onkeydown = event => {
    if (event.key === "ArrowLeft") step(-1);
    if (event.key === "ArrowRight") step(1);
  };
  step(0);
  scenes.showModal();
});

function validate(card) {
  const input = $("textarea", card.el);
  if (!input) return;
  const text = input.value.trim();
  const count = Array.from(text).length;
  const issue = !card.item.author?.trim() ? "채널을 확인할 수 없어 승인할 수 없어요."
    : !count ? "최종 문구를 입력해 주세요."
    : count > 3000 ? "3,000자 이내로 줄여 주세요."
    : /\[대표님 경험 한 줄\]|\{\{|\}\}/.test(text) ? "빈칸 표시를 지우고 실제 경험을 직접 적어 주세요."
    : /https?:\/\/|www\./i.test(text) ? "문구에서 링크를 지워 주세요."
    : /[\x00-\x08\x0b-\x1f\x7f]/.test(text) ? "제어 문자를 지운 후 다시 확인하세요."
    : !device.paired ? "먼저 가상 PC를 연결해 주세요." : "";
  $(".rv-length", card.el).textContent = count.toLocaleString("ko-KR") + "자";
  $(".rv-issue", card.el).textContent = issue;
  $(".rv-approve input", card.el).disabled = Boolean(issue || card.busy || changingDevice);
  $(".rv-time", card.el).textContent = device.paused ? "다시 시작하면" : device.paired && !device.online ? "PC가 연결되면" : "바로";
}

function editor(card) {
  const {el} = card;
  $(".rv-edit", el).innerHTML = `
    <div class="rv-line">
      <b>최종 문구</b>
      <div class="seg" role="group" aria-label="초안 종류">
        ${card.values.previous ? '<button type="button" data-style="previous">이전 문구</button>' : ""}
        <button type="button" data-style="short">짧게</button>
        <button type="button" data-style="empathy">공감 + 경험</button>
      </div>
    </div>
    <textarea rows="4" aria-label="최종 문구" placeholder="직접 댓글을 작성해도 돼요."></textarea>
    <div class="rv-issue" role="status"></div>
    <div class="rv-line"><p class="rv-detail">운영자·제휴 관계를 밝히고 내용을 확인하세요.</p><span class="rv-length"></span></div>
    <label class="check rv-approve">
      <input type="checkbox" autocomplete="off" disabled>
      <span>자사 영상이거나 댓글 등록에 동의를 받았습니다. <b>이 문구를 <span class="rv-time"></span> 등록하도록 승인합니다.</b></span>
    </label>`;
  const input = $("textarea", el);
  function choose(style) {
    card.style = style;
    for (const btn of el.querySelectorAll("[data-style]")) {
      btn.classList.toggle("on", btn.dataset.style === style);
      btn.setAttribute("aria-pressed", String(btn.dataset.style === style));
    }
    input.value = card.values[style];
    validate(card);
  }
  input.oninput = () => {
    card.values[card.style] = input.value;
    card.edited.add(card.style);
    validate(card);
  };
  el.querySelectorAll("[data-style]").forEach(btn => btn.onclick = () => choose(btn.dataset.style));
  $(".rv-approve input", el).onchange = ev => {
    validate(card);
    if (ev.isTrusted && ev.target.checked && !ev.target.disabled) act(card, "approve", input.value.trim());
    else ev.target.checked = false;
  };
  choose(card.style);
}

function result(item) {
  let actions = "";
  if (["queued", "checking"].includes(item.state)) {
    actions = '<button type="button" class="btn" data-action="cancel">승인 취소</button>';
  } else if (item.state === "uncertain") {
    actions = `<p class="rv-outcome">등록 여부를 확인하지 못했어요. 중복 등록을 막기 위해 멈췄어요. 원문에서 이 댓글을 직접 확인하세요.</p>
      <div class="rv-line">
        <button type="button" class="btn" data-action="confirmed">원문에서 등록 확인</button>
        <button type="button" class="btn" data-action="not_sent">미등록 확인</button>
      </div>`;
  }
  return `<div class="rv-result"><b>승인한 문구</b><blockquote>${esc(item.text)}</blockquote>${actions}</div>`;
}

function updateCard(item, keepEdits = false) {
  const id = item.media_id;
  const prev = cards.get(id);
  if (keepEdits && prev && (prev.busy || (prev.item.version === item.version && prev.item.state === item.state))) return;
  const el = prev?.el || document.createElement("article");
  const values = {short: item.comments?.short || "", empathy: item.comments?.empathy || ""};
  const editable = ["draft", "failed"].includes(item.state);
  if (editable && item.text) values.previous = item.text;
  const card = {el, item, values, style: values.previous ? "previous" : "short", edited: new Set(), busy: false};
  // 다른 화면에서 초안이 갱신됐을 때도 작성 중이던 문구는 유지한다.
  if (keepEdits && prev && editable && $("textarea", el)) {
    if (prev.style in values) card.style = prev.style;
    card.edited = prev.edited;
    for (const key of card.edited) values[key] = prev.values[key];
  }
  cards.set(id, card);
  el.className = "panel rv-card";
  el.dataset.mediaId = id;
  el.dataset.state = item.state;
  const color = item.state === "sent" ? "good" : groups[item.state] === "attention" ? "bad" : "";
  el.innerHTML = `<div class="rv-status">
      <span class="th-tag ${color}">${esc(labels[item.state] || "상태 미확인")}</span>
      <span class="rv-detail">${esc(when(item.updated_at))}</span></div>
    ${visual(item)}
    ${item.reason ? `<p class="rv-outcome ${color === "bad" ? "bad-txt" : ""}">${esc(item.reason)}</p>` : ""}
    ${editable ? '<div class="rv-edit"></div>' : result(item)}`;
  if (editable) editor(card);
  el.querySelectorAll("[data-action]").forEach(btn => btn.onclick = () => act(card, btn.dataset.action));
  if (!prev) $("#rv-list").append(el);
}

function applyFilter() {
  const count = {all: cards.size, draft: 0, waiting: 0, attention: 0, sent: 0};
  for (const {el, item} of cards.values()) {
    const group = groups[item.state];
    count[group]++;
    el.hidden = filter !== "all" && group !== filter;
  }
  for (const btn of document.querySelectorAll("[data-filter]")) {
    const key = btn.dataset.filter;
    btn.classList.toggle("on", key === filter);
    btn.setAttribute("aria-pressed", String(key === filter));
    $("span", btn).textContent = count[key];
  }
  $("#rv-empty").hidden = count[filter] > 0;
  $("#rv-empty").innerHTML = cards.size ? "이 상태의 영상이 없어요."
    : '아직 준비된 댓글이 없어요.<br><a href="/keywords">검색어 관리</a> → 네이버 클립 → 새 영상을 미리 보기에서 AI 초안을 준비하세요.';
}

document.querySelectorAll("[data-filter]").forEach(btn => btn.onclick = () => {
  filter = btn.dataset.filter;
  applyFilter();
});

async function act(card, action, text = card.item.text || "") {
  if (card.busy || cards.get(card.item.media_id) !== card) return;
  if (action === "confirmed" && !confirm("원문에서 이 댓글이 등록된 것을 확인하셨나요? 등록 완료로 기록해요.")) return;
  if (action === "not_sent" && !confirm("원문에 이 댓글이 없는 것을 확인하셨나요? 다시 승인하기 전까지 등록하지 않아요.")) return;
  card.busy = true;
  revision++;
  card.el.querySelectorAll("button, input, textarea").forEach(control => control.disabled = true);
  try {
    const data = await api("/" + encodeURIComponent(card.item.media_id), {action, version: card.item.version, text});
    revision++; // 요청 처리 중 시작한 새로고침이 예전 상태로 되돌리지 않게 한다.
    updateCard(data.item);
    applyFilter();
    toast(labels[data.item.state] || "처리했어요.");
  } catch (e) {
    toast(e.message);
    card.el.querySelectorAll("button, input, textarea").forEach(control => {
      control.disabled = false;
      if (control.type === "checkbox") control.checked = false;
    });
    card.busy = false;
    validate(card);
    refresh();
  }
}

async function refresh() {
  if (refreshing || changingDevice) return;
  const current = revision;
  refreshing = true;
  $("#rv-refresh").disabled = true;
  try {
    const data = await api();
    if (current !== revision) return;
    renderDevice(data.device);
    const found = new Set();
    for (const item of data.items) {
      found.add(item.media_id);
      updateCard(item, true);
    }
    for (const [id, card] of cards) {
      if (!found.has(id) && !card.busy) {
        card.el.remove();
        cards.delete(id);
      }
    }
    applyFilter();
    showError();
  } catch (e) {
    showError(e.message);
    if (!cards.size) $("#rv-empty").hidden = true;
  } finally {
    refreshing = false;
    $("#rv-refresh").disabled = false;
    if (current !== revision) refresh();
  }
}

$("#rv-refresh").onclick = refresh;
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
setInterval(() => { if (!document.hidden) refresh(); }, 15000);
refresh();
