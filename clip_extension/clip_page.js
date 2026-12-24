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

  function target() {
    const videos = find("video");
    if (videos.length !== 1) return null;
    const video = videos[0];
    // 주소창에는 첫 영상의 번호가 남아 있을 수 있어 현재 플레이어에서도 번호를 확인한다.
    const marker = video.closest("[data-media-id], [data-mediaid]");
    const identity = marker?.getAttribute("data-media-id") ?? marker?.getAttribute("data-mediaid");
    const expected = job.media_id.toUpperCase();
    if (marker) {
      if (identity?.toUpperCase() !== expected) return null;
    } else {
      const tokens = [video.currentSrc, video.poster].flatMap(src => src.toUpperCase().split(/[^A-Z0-9]+/));
      if (!tokens.includes(expected) && video.closest("a[href]")?.href !== job.url) return null;
    }
    const authors = find("a[href]").filter(el => {
      if (job.author_url && profile(el.href) !== profile(job.author_url)) return false;
      return el.innerText.split("\n").some(line => line.trim() === job.author.trim());
    });
    return authors.length === 1 ? {video, author: authors[0]} : null;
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
    const active = target();
    if (active) {
      const form = composer();
      if (form) {
        const {box} = form;
        if (content(box).trim()) return "page";
        if (matchingComment(box)) return "existing";
        const elements = {...active, ...form, src: active.video.currentSrc};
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
        const toggle = find(buttons).filter(el => /^댓글(?:\s*(?:보기|열기|[\d,.]+개?))?$/.test(label(el)));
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
    for (let i = 0; i < 40; i++) {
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
