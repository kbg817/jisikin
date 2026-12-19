"use strict";
// [검색어 관리] > 네이버 클립: 제품별 클립 검색어 · 찾는 방법 · AI가 영상을 보는 때 · 이번 달 비용
// (keywords.js 와 같은 화면에 붙으므로 이름이 겹치지 않게 안에 가둔다)
(() => {
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  let data = null;
  let mode = "exposure";
  const LEAD = {
    exposure: $("#kw-lead").innerHTML,
    clip: "네이버 클립에서 영상을 찾을 말이에요. 찾은 영상은 <a href=\"/clip\">[네이버 클립]</a> 칸에 모이고, 직원이 열면 AI가 영상을 보고 댓글 초안을 써요.",
  };

  function esc(s) {
    return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }
  const num = (n) => Number(n || 0).toLocaleString("ko-KR");
  function won(usd) {
    const v = (usd || 0) * (data?.krw || 1400);
    return num(v >= 1000 ? Math.round(v / 100) * 100 : Math.round(v / 10) * 10);
  }
  function whenText(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    const h = d.getHours();
    const part = h < 6 ? "새벽" : h < 12 ? "오전" : h < 18 ? "오후" : "밤";
    const today = new Date().toDateString() === d.toDateString();
    return `${today ? "오늘" : `${d.getMonth() + 1}/${d.getDate()}`} ${part} ${h % 12 || 12}시${d.getMinutes() ? ` ${d.getMinutes()}분` : ""}`;
  }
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

  function setMode(m) {
    mode = m === "clip" ? "clip" : "exposure";
    $$("#kw-mode [data-mode]").forEach((b) => {
      const on = b.dataset.mode === mode;
      b.classList.toggle("on", on);
      b.setAttribute("aria-selected", on);
    });
    $("#kw-exposure").hidden = mode !== "exposure";
    $("#kw-clip").hidden = mode !== "clip";
    $("#kw-lead").innerHTML = LEAD[mode];
    if (mode === "clip" && !data) load();
  }

  async function load() {
    $("#kw-clip").innerHTML = '<div class="loading">불러오는 중…</div>';
    try {
      data = await api("/api/clip/settings");
      render();
    } catch (e) {
      $("#kw-clip").innerHTML = `<div class="empty">불러오지 못했어요: ${esc(e.message)}</div>`;
    }
  }

  function productHtml(p) {
    const yt = p.use_youtube ? p.youtube.filter((w) => !p.words.includes(w)) : [];
    return `<div class="cl-prow" data-pid="${esc(p.id)}">
      <div class="cl-phead"><span class="pdot" style="--c:${esc(p.color)}">${esc(p.name)}</span>
        <label class="check"><input type="checkbox" data-yt ${p.use_youtube ? "checked" : ""} ${p.youtube.length ? "" : "disabled"}>
          유튜브 검색어 같이 쓰기${p.youtube.length ? "" : ' <span class="muted">(유튜브 검색어 없음)</span>'}</label></div>
      <div class="th-kws">${p.words.map((w, i) => `<span class="th-kw">${esc(w)}<button type="button" data-del="words" data-i="${i}" aria-label="${esc(w)} 빼기">×</button></span>`).join("")}
        ${yt.map((w) => `<span class="th-kw cl-yt" title="유튜브 칸의 검색어 · 끄려면 위 체크를 빼세요">${esc(w)} · 유튜브</span>`).join("")}
        <input data-add="words" maxlength="30" placeholder="말 넣고 Enter" aria-label="${esc(p.name)} 클립 검색어 더하기"></div>
      <div class="cl-excl"><span class="muted">빼고 볼 말:</span>
        ${p.exclude.map((w, i) => `<span class="th-kw cl-ex">${esc(w)}<button type="button" data-del="exclude" data-i="${i}" aria-label="${esc(w)} 빼기">×</button></span>`).join("")}
        <input data-add="exclude" maxlength="30" placeholder="${p.exclude.length ? "더 넣기" : "예) 협찬, 공구"}" aria-label="${esc(p.name)} 빼고 볼 말 더하기"></div>
      ${statsHtml(p)}
    </div>`;
  }

  // 지난번 찾기에서 검색어마다 찾은 영상 수 (어느 검색어가 일을 안 하는지 보이게)
  function statsHtml(p) {
    const rows = data.word_stats?.products?.[p.id] || [];
    if (!rows.length) return "";
    const items = rows.map((r) => {
      const w = `<b>${esc(r.word)}</b>`;
      if (r.error) return `<span class="cl-ws bad" title="${esc(r.error)}">${w} 검색 실패</span>`;
      if (!r.found) return `<span class="cl-ws warn">${w} 0개</span>`;
      const fresh = r.fresh >= r.found ? "" : r.fresh ? ` (안 겹치는 영상 ${num(r.fresh)}개)` : " (모두 앞 검색어와 겹침)";
      return `<span class="cl-ws ${r.fresh ? "" : "warn"}">${w} ${num(r.found)}개${fresh}</span>`;
    });
    return `<div class="cl-wstats"><span class="muted">지난번 찾은 영상 · ${esc(whenText(data.word_stats.at))}</span>
      <div class="cl-wlist">${items.join("")}</div></div>`;
  }

  function selectHtml(key, options, label) {
    const cur = String(data.settings[key]);
    return `<label class="sel">${label}<select data-set="${key}">${Object.entries(options).map(([k, n]) =>
      `<option value="${esc(k)}" ${k === cur ? "selected" : ""}>${esc(n)}</option>`).join("")}</select></label>`;
  }

  function render() {
    const o = data.options;
    const st = data.settings;
    const m = data.month;
    const per = Object.fromEntries(Object.entries(o.per_keyword).map(([k, n]) => [k, n.replace("검색 한 번에 ", "")]));
    const [s1, s2] = data.search_sorts || ["관련도순", "최신순"];
    const daily = st.pre_daily;
    $("#kw-clip").innerHTML = `
      <section class="panel">
        <h2>제품별 클립 검색어</h2>
        <p class="lead">처음엔 유튜브 칸의 검색어를 같이 써요. 클립에 맞는 말을 더 넣거나, 상관없는 영상이 섞이면 '빼고 볼 말'에 넣어 주세요.</p>
        ${data.products.map(productHtml).join("") || '<div class="empty small">제품이 없어요.</div>'}
      </section>
      <section class="panel">
        <h2>찾는 방법 <span class="muted">· 모든 제품 같이</span></h2>
        <div class="cl-sels">
          ${selectHtml("sort", o.sort, "정렬")}
          ${selectHtml("days", o.days, "기간")}
          ${selectHtml("per_keyword", per, "검색 한 번에")}
          ${selectHtml("times", o.times, "찾는 때")}
        </div>
        <p class="hint">네이버 클립은 검색 한 번에 24개까지만 보여 줘서, 검색어마다 <b>${esc(s1)}</b>과 <b>${esc(s2)}</b>으로 두 번 찾아요 (검색어마다 최대 48개).
          좁은 검색어는 '한 달 안'으로 넓히면 더 많이 나와요.${data.next_at ? ` 다음 자동 찾기: ${esc(whenText(data.next_at))}` : ""}</p>
      </section>
      <div class="cl-setgrid">
        <section class="panel">
          <h2>AI가 영상을 보는 때</h2>
          <label class="cl-opt"><input type="radio" name="cl-watch" value="open" ${st.watch === "open" ? "checked" : ""}>
            <span><b>직원이 영상을 열 때만</b> · 추천<br><span class="muted">안 여는 영상엔 돈이 안 들어요. 열고 10~20초 기다려요.</span></span></label>
          <label class="cl-opt"><input type="radio" name="cl-watch" value="pre" ${st.watch === "pre" ? "checked" : ""}>
            <span><b>새 영상을 미리 보기</b><br><span class="muted">관련도 높은 것부터 하루
              <select data-set="pre_daily" aria-label="하루 미리 볼 영상 수">${o.pre_daily.map((n) => `<option value="${n}" ${n === daily ? "selected" : ""}>${n}</option>`).join("")}</select>개까지.
              열자마자 초안이 있어요. 하루 약 ${num(daily * 30)}~${num(daily * 60)}원.</span></span></label>
          <p class="hint">장면 수: 1분 안 영상 12장 · 그보다 긴 영상 20장</p>
        </section>
        <section class="panel">
          <h2>이번 달 네이버 클립 AI 비용</h2>
          <div class="cl-costs">
            <div><span>AI가 본 영상 ${num(m.watched)}개</span><b>약 ${won(m.watch_cost)}원</b></div>
            <div><span>댓글 다시 쓰기 ${num(m.rewrites)}번</span><b>약 ${won(m.rewrite_cost)}원</b></div>
            <div class="sum"><span>합계</span><b>약 ${won(m.cost)}원</b></div>
          </div>
          <p class="hint">영상 1개 확인 + 댓글 약 30~60원 · 다시 쓰기 약 15~30원. [설정]의 AI 사용량에도 '네이버 클립'으로 따로 보여요.</p>
        </section>
      </div>
      <p class="hint cl-tone">댓글 말투는 <a href="/examples#clip_comment">[답변 예시] → 네이버 클립 댓글</a> 탭의 지시문과 ⭐ 예시를 따라요. 비어 있으면 유튜브 댓글 예시를 참고해요.</p>`;
  }

  const productOf = (el) => data.products.find((p) => p.id === el.closest("[data-pid]")?.dataset.pid);

  async function saveWords(p, patch, focusKey) {
    try {
      data = await api("/api/clip/keywords", { product: p.id, ...patch });
      render();
      if (focusKey) $(`[data-pid="${CSS.escape(p.id)}"] [data-add="${focusKey}"]`)?.focus();
    } catch (e) {
      toast(e.message);
    }
  }

  async function saveSetting(key, value) {
    try {
      data = await api("/api/clip/settings", { [key]: value });
      render();
      toast("저장했어요");
    } catch (e) {
      toast(e.message);
    }
  }

  document.addEventListener("click", (ev) => {
    const mb = ev.target.closest("#kw-mode [data-mode]");
    if (mb) {
      setMode(mb.dataset.mode);
      history.replaceState(null, "", mb.dataset.mode === "clip" ? "#clip" : location.pathname);
      return;
    }
    const del = ev.target.closest("#kw-clip [data-del]");
    if (del) {
      const p = productOf(del);
      const key = del.dataset.del;
      const list = p[key].filter((_, i) => i !== Number(del.dataset.i));
      saveWords(p, { [key]: list });
    }
  });

  document.addEventListener("keydown", (ev) => {
    const inp = ev.target.closest?.("#kw-clip [data-add]");
    if (!inp || ev.key !== "Enter" || ev.isComposing) return;
    ev.preventDefault();
    const p = productOf(inp);
    const key = inp.dataset.add;
    const add = inp.value.split(",").map((w) => w.trim()).filter(Boolean);
    if (!add.length) return;
    saveWords(p, { [key]: [...p[key], ...add] }, key);
  });

  document.addEventListener("change", (ev) => {
    const t = ev.target;
    if (!t.closest?.("#kw-clip")) return;
    if (t.matches("[data-yt]")) { saveWords(productOf(t), { use_youtube: t.checked }); return; }
    if (t.matches("[data-set]")) { saveSetting(t.dataset.set, t.value); return; }
    if (t.name === "cl-watch") saveSetting("watch", t.value);
  });

  setMode(location.hash === "#clip" ? "clip" : "exposure");
})();
