// [직접 찾기]: 검색어·계정으로 쓰레드 공개 글 찾기. 심사·녹화용은 영어(EX_LANG === "en")
const EN = window.EX_LANG === "en";
const T = (ko, en) => (EN ? en : ko);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const link = (u) => (/^https:\/\//.test(u || "") ? u : "https://www.threads.com/");
const when = (s) => (s ? new Date(s).toLocaleDateString(EN ? "en-US" : "ko-KR", { year: "numeric", month: "short", day: "numeric" }) : "");

function postHtml(p) {
  return `<article class="fx-post">
    <div class="fx-meta"><b>@${esc(p.author)}</b> <span class="muted">${esc(when(p.at))}</span>
      ${p.own ? `<span class="fx-own">${T("내 글", "Our post")}</span>` : ""}
      <a href="${esc(link(p.url))}" target="_blank" rel="noopener">${T("쓰레드에서 열기", "Open on Threads")} ↗</a></div>
    <p>${esc(p.text) || `<span class="muted">${T("글자 없는 글", "Post without text")}</span>`}</p></article>`;
}

function searchHtml(d) {
  if (!d.items.length) return `<p class="muted">${T(`'${esc(d.q)}'이(가) 들어간 글이 없어요.`, `No posts found for "${esc(d.q)}".`)}</p>`;
  const onlyOwn = d.items.every((p) => p.own);
  return `<p><b>${T(`글 ${d.items.length}개`, `${d.items.length} post${d.items.length > 1 ? "s" : ""}`)}</b>
    ${onlyOwn ? `<span class="muted">${T("Meta 앱 검토 전이라 내 글만 와요.", "Threads returns only our own posts until this permission is approved.")}</span>` : ""}</p>
    ${d.items.map(postHtml).join("")}`;
}

function profileHtml(d) {
  const p = d.profile;
  const followers = p.followers == null ? "" : `${Number(p.followers).toLocaleString()} ${T("팔로워", "followers")}`;
  return `<div class="fx-profile"><b>${esc(p.name || p.username)}</b> <span class="muted">@${esc(p.username)}${p.verified ? " ✓" : ""} ${followers ? "· " + followers : ""}</span>
    ${p.bio ? `<p>${esc(p.bio)}</p>` : ""}</div>
    <p><b>${T("최근 글", "Recent posts")}</b></p>${d.items.map(postHtml).join("") || `<p class="muted">${T("보여 줄 글이 없어요.", "No recent posts.")}</p>`}`;
}

function wire(id, url, render) {
  const form = document.getElementById(id);
  const out = form.parentElement.querySelector(".fx-out");
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const btn = form.querySelector("button");
    btn.disabled = true;
    out.innerHTML = `<p class="muted">${T("찾는 중…", "Searching…")}</p>`;
    try {
      const res = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json", "X-Jisikin": "1" }, body: JSON.stringify(Object.fromEntries(new FormData(form))) });
      const d = await res.json();
      out.innerHTML = res.ok ? render(d)
        : `<p class="error">${EN ? "Threads could not complete this request." : esc(d.error)}${d.raw ? ` <span>${esc(d.raw)}</span>` : ""}</p>`;
    } catch (e) {
      out.innerHTML = `<p class="error">${T("연결하지 못했어요. 다시 눌러 주세요.", "Connection failed. Please try again.")}</p>`;
    }
    btn.disabled = false;
  });
}

wire("fx-search", "/api/threads/explore/search", searchHtml);
wire("fx-profile", "/api/threads/explore/profile", profileHtml);
document.querySelectorAll("[data-fill]").forEach((b) => b.addEventListener("click", () => {
  const form = document.getElementById(b.dataset.fill);
  form.querySelector("input").value = b.textContent;
  form.requestSubmit();
}));
