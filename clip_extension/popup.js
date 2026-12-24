"use strict";

const el = (id) => document.getElementById(id);
const issues = {
  auth: "연결 코드가 올바르지 않거나 만료됐어요. 센터에서 코드를 확인하세요.",
  offline: "센터에 연결하지 못했어요. 인터넷과 센터 상태를 확인하세요.",
  unavailable: "확장 프로그램을 열 수 없어요. 창을 닫고 다시 열어 주세요.",
  busy: "처리 중인 한 건이 끝나면 다시 시도해 주세요.",
};
const notes = {
  waiting: "승인한 댓글을 기다리고 있어요.",
  paused: "센터에서 멈췄어요. [댓글 검토 · 등록]을 확인하세요.",
  running: "승인한 댓글 한 건을 확인하고 있어요.",
  sent: "최근 한 건의 등록을 확인했어요.",
  failed: "처리하지 못했어요. 센터에서 해당 댓글을 확인하세요.",
  uncertain: "등록 여부를 알 수 없어요. 센터에서 직접 확인해 주세요.",
  result: "결과를 센터에 전달하지 못했어요. 직접 확인해 주세요.",
  login: "가상 PC의 로그인 상태를 직접 확인하세요.",
  blocked: "확인이 필요해요. 가상 PC와 센터를 확인하세요.",
  existing: "이미 있는 댓글인지 확인해 주세요.",
  temporary: "네이버에 일시적인 오류가 떠서 댓글을 등록하기 전에 멈췄어요.",
  page: "클립 화면을 확인할 수 없어요.",
  mismatch: "승인한 영상과 일치하지 않아 멈췄어요.",
  unverified: "등록 여부를 직접 확인해 주세요.",
  offline: issues.offline,
};

function showError(reason) {
  el("error").textContent = issues[reason] || "";
  el("error").hidden = !issues[reason];
}

function render(info) {
  const { connected, state, checked } = info;
  el("pair").hidden = connected;
  el("device").hidden = !connected;
  const problem = !["waiting", "sent", "running", "paused", "off"].includes(state);
  const status = el("status");
  status.textContent = !connected ? "연결 안 됨" : problem ? "확인 필요" :
    state === "paused" ? "일시정지" : state === "running" ? "처리 중" : "연결됨";
  status.className = problem ? "bad" : connected && state !== "paused" ? "on" : "";
  el("message").textContent = notes[state] || "";
  el("checked").textContent = checked ? "마지막 점검  " + new Date(checked).toLocaleString("ko-KR") : "";
  el("disconnect").disabled = state === "running";
  if (info.error || !connected && state === "auth") showError(info.error || "auth");
}

let updating = false;
async function update(type, code) {
  if (updating && type === "status") return;
  const turn = ++revision;
  updating = true;
  if (type !== "status") showError();
  try {
    const info = await chrome.runtime.sendMessage({ type, code });
    if (revision === turn) render(info);
  } catch {
    if (revision === turn) showError("unavailable");
  } finally {
    if (revision === turn) updating = false;
  }
}

let revision = 0;
el("pair").addEventListener("submit", async (event) => {
  event.preventDefault();
  const code = el("code").value.trim();
  el("code").value = "";
  el("connect").disabled = true;
  el("connect").textContent = "연결 확인 중…";
  await update("connect", code);
  el("connect").disabled = false;
  el("connect").textContent = "연결";
});
el("disconnect").addEventListener("click", async () => {
  el("disconnect").disabled = true;
  await update("disconnect");
  el("disconnect").disabled = false;
});
update("status");
setInterval(() => update("status"), 3000);
