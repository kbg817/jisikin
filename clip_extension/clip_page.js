"use strict";

// Chrome의 격리된 실행 환경에서만 두 단계 사이의 화면 요소를 기억한다.
// 다른 문서로 이동하거나 클립·입력칸이 바뀌면 기존 허가를 쓸 수 없다.
async function onClipPage(job, submit) {
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  const visible = el => {
    if (!el || !el.isConnected || el.closest('[hidden],[inert],[aria-hidden="true"]')) return false;
    const box = el.getBoundingClientRect(), css = getComputedStyle(el);
    return css.visibility === "visible" && css.opacity !== "0" && box.width > 0 && box.height > 0
      && box.bottom > 0 && box.top < innerHeight && box.left < innerWidth && box.right > 0;
  };
  const find = (selector, root = document) => [...root.querySelectorAll(selector)].filter(visible);
  const label = el => (el.getAttribute("aria-label") || el.getAttribute("title") ||
    el.innerText || el.value || "").trim();
  const disabled = el => el.disabled || el.getAttribute("aria-disabled") === "true";
  const buttons = 'button, [role="button"], input[type="submit"]';
  const editorSelector = 'textarea, [contenteditable="true"], [contenteditable="plaintext-only"]';
  const content = el => el instanceof HTMLTextAreaElement ? el.value : el.innerText;
  const key = "clipReviewElements";

  function blocked() {
    if (location.href !== job.url) return "mismatch";
    if (find('input[type="password"],a[href*="nidlogin.login"]').length ||
        find(buttons + ",a").some(el => /^로그인(하기)?$/.test(label(el)))) return "login";
    const notice = document.body.innerText;
    if (/일시적(?:인)?\s*오류가\s*발생했(?:어요|습니다)/.test(notice)) return "temporary";
    if (/Comments (?:aren['’]t|are not) allowed on this video|댓글(?:이|을)?\s*(?:허용되지 않|허용하지 않|차단|제한|사용 중지)/i.test(notice)) return "blocked";
    if (/자동\s*입력\s*방지|캡차|보안\s*문자|추가\s*인증|비정상적인 접근|로봇이 아닙니다|댓글을 (?:쓸|작성할|등록할) 수 없/.test(notice)
        || find('iframe[src*="captcha" i],[id*="captcha" i],[class*="captcha" i]').length) return "blocked";
    if (/로그인(이 필요|해 주세요| 후 (?:이용|작성|댓글))/.test(notice)) return "login";
    return "";
  }

  function profile(href) {
    const url = new URL(href, location.href);
    url.hash = "";
    return url.href;
  }

  // shorts 화면은 플레이어에 번호가 없는 경우가 있다. 이때 같은 영상의 공유 창에서
  // 화면에 표시된 퍼가기 주소를 읽고 닫는다. 복사, 외부 공유, HTML 실행은 하지 않는다.
  let proof = submit ? globalThis[key]?.proof : null;
  async function verifyViewer({video, author}) {
    const src = video.currentSrc;
    const share = find("button").filter(el => /^(공유하기|공유|Share)$/.test(label(el)));
    if (!src || share.length !== 1 || disabled(share[0]) || find(".spi_card").length) return "mismatch";
    share[0].click();
    for (let i = 0; i < 24; i++) {
      await sleep(150);
      const stop = blocked();
      if (stop) return stop;
      const cards = find(".spi_card");
      if (cards.length !== 1) continue;
      const close = find("button.spi_close", cards[0]);
      const links = find("p._spi_copy_iframe_url", cards[0]);
      if (close.length !== 1 || links.length !== 1) continue;
      const text = links[0].innerText.trim();
      const url = /^<iframe\b[^<>]*\ssrc="([^"]+)"[^<>]*>\s*<\/iframe>$/.exec(text)?.[1];
      close[0].click();
      if (url !== "https://clip-viewer.naver.com/oembed/?seedMediaId=" + job.media_id +
          "&mediaType=SHORT_FORM&serviceType=CLIP") return "mismatch";
      proof = {video, author, src};
      return "";
    }
    return "mismatch";
  }

  function target(allowUnverified = false) {
    const videos = find("video");
    if (videos.length !== 1) return null;
    const video = videos[0];
    // 주소창에는 첫 영상의 번호가 남아 있을 수 있어 현재 플레이어에서도 번호를 확인한다.
    const marker = video.closest("[data-media-id], [data-mediaid]");
    const identity = marker?.getAttribute("data-media-id") ?? marker?.getAttribute("data-mediaid");
    if (marker && identity?.toUpperCase() !== job.media_id.toUpperCase()) return null;
    // 다른 영상으로 넘어간 직후에도 포스터와 링크는 이전 것일 수 있다.
    const needsProof = !marker && !proof;
    if (needsProof && !allowUnverified) return null;
    const authors = find("a[href]").filter(el => {
      if (job.author_url && profile(el.href) !== profile(job.author_url)) return false;
      return el.innerText.split("\n").some(line => line.trim() === job.author.trim());
    });
    if (authors.length !== 1) return null;
    const [author] = authors;
    if (proof && (video !== proof.video || author !== proof.author || video.currentSrc !== proof.src)) return null;
    return {video, author, needsProof};
  }

  function composer() {
    const editors = find(editorSelector);
    if (editors.length !== 1) return null;
    const box = editors[0];
    if (disabled(box) || box.readOnly || box.closest('[role="search"]')) return null;
    const desc = ["aria-label", "placeholder", "data-placeholder", "title"]
      .map(attr => box.getAttribute(attr) || "").join(" ");
    const panel = box.closest('[aria-label*="댓글"],[class*="comment" i],[id*="comment" i]');
    if ((!/댓글/.test(desc) && !panel) || /답글|대댓글/.test(desc)) return null;
    // 입력칸에 가장 가까운 등록 버튼만 허용한다. 다른 폼으로 범위를 넓히지 않는다.
    for (let root = box.parentElement; root && !root.matches("body,main,article"); root = root.parentElement) {
      const matches = find(buttons, root).filter(el => /^(?:댓글\s*)?등록(?:하기)?$/.test(label(el)));
      if (matches.length === 1) return {box, send: matches[0]};
      if (matches.length || root.matches("form,section,[role=dialog]")) return null;
    }
    return null;
  }

  function matchingComment(box) {
    return find('li, [role="listitem"], [class*="comment" i], [aria-label*="댓글"], [id*="comment" i]')
      .some(el => !el.contains(box) && !box.contains(el) && [el, ...el.querySelectorAll("p,span,div")]
        .some(node => visible(node) && node.innerText.trim() === job.text));
  }

  function same(elements) {
    const active = target(), form = composer();
    return active?.video === elements.video && active?.author === elements.author
      && elements.video.currentSrc === elements.src && form?.box === elements.box
      && form.send === elements.send && !disabled(form.send) && content(form.box) === job.text
      && !matchingComment(form.box);
  }

  if (submit) {
    const elements = globalThis[key];
    delete globalThis[key];
    if (!elements || blocked() || !same(elements)) return "unverified";
    elements.send.click();
    // 화면에 잠깐 뜬 뒤 실패로 사라지는 글은 성공으로 처리하지 않는다.
    let consecutive = 0;
    for (let i = 0; i < 20; i++) {
      await sleep(250);
      if (blocked() || target()?.video !== elements.video || elements.video.currentSrc !== elements.src) break;
      const shown = visible(elements.box) && !content(elements.box).trim() && matchingComment(elements.box);
      consecutive = shown ? consecutive + 1 : 0;
      if (consecutive >= 5) return "sent";
    }
    return "unverified";
  }

  let opened = false;
  for (let i = 0; i < 32; i++) {
    const stop = blocked();
    if (stop) return stop;
    const active = target(true);
    if (active?.needsProof) {
      if (!active.video.currentSrc) {
        await sleep(200);
        continue;
      }
      const error = await verifyViewer(active);
      if (error) return error;
      continue;  // 닫힌 뒤에도 주소, 재생 요소와 채널이 같은지 다시 확인한다.
    }
    if (active && !find(".spi_card").length) {
      const form = composer();
      if (form) {
        const {box} = form;
        if (content(box).trim()) return "page";
        if (matchingComment(box)) return "existing";
        const elements = {...active, ...form, proof, src: active.video.currentSrc};
        box.focus();
        if (box instanceof HTMLTextAreaElement) {
          Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value").set.call(box, job.text);
        } else {
          box.innerText = job.text;
        }
        box.dispatchEvent(new InputEvent("input", {bubbles: true, inputType: "insertText", data: job.text}));
        await sleep(350);
        if (blocked() || !same(elements)) return blocked() || "page";
        globalThis[key] = elements;
        return "ready";
      }
      if (!opened && !find(editorSelector).length) {
        const toggle = find(buttons).filter(el => /^(?:댓글(?:\s*(?:보기|열기|[\d,.]+개?))?|Comments)$/.test(label(el)));
        if (toggle.length === 1 && !disabled(toggle[0])) {
          opened = true;
          toggle[0].click();
        }
      }
    }
    await sleep(200);
  }
  return target() ? "page" : "mismatch";
}

async function reviewClip(job, begin) {
  const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
  const fail = code => ({status: "failed", code});
  const unsure = {status: "uncertain", code: "unverified"};
  const tab = await chrome.tabs.create({url: job.url, active: true});
  let granted = false;
  try {
    let loaded = false;
    for (let i = 0; i < 80; i++) {
      const current = await chrome.tabs.get(tab.id);
      if (current.status === "complete" && current.url !== "about:blank" && (current.url || i > 3)) {
        if (current.url !== job.url) return fail(current.url ? "mismatch" : "login");
        loaded = true;
        break;
      }
      await wait(250);
    }
    if (!loaded) return fail("page");
    const run = async documentId => {
      const target = {tabId: tab.id};
      if (documentId) target.documentIds = [documentId];
      const [out] = await chrome.scripting.executeScript({
        target, world: "ISOLATED", func: onClipPage, args: [job, !!documentId],
      });
      return out;
    };
    const prepared = await run();
    if (prepared?.result !== "ready" || !prepared.documentId) return fail(prepared?.result || "page");
    if (await begin() !== true) return fail("mismatch");
    granted = true;
    const result = await run(prepared.documentId);
    return result?.result === "sent" ? {status: "sent", code: ""} : unsure;
  } catch {
    return granted ? unsure : fail("page");
  } finally {
    try {
      if ((await chrome.tabs.get(tab.id)).url === job.url) await chrome.tabs.remove(tab.id);
    } catch { /* 사용자가 닫은 탭 */ }
  }
}
