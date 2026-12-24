// node --test tests/clip_page.test.cjs (Playwright + Chromium)
// 전부 만든 화면이다. 외부 페이지나 실제 계정에 요청하지 않는다.
const { test, before, after } = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const { chromium } = require("playwright");

const mid = "A".repeat(32);
const job = { media_id: mid, author: "예시 채널", author_url: "https://clip.naver.com/profile/test",
  url: "https://clip.naver.com/contents?serviceType=CLIP&seedMediaId=" + mid + "&seedMediaType=SHORT_FORM",
  text: "예시 채널의 운영자입니다.\n의견 감사합니다." };
const source = fs.readFileSync(require.resolve("../clip_extension/clip_page.js"), "utf8");
let browser;
before(async () => {
  const path = process.env.CHROMIUM_PATH || "/usr/bin/chromium";
  browser = await chromium.launch(fs.existsSync(path) ? {executablePath: path} : {});
});
after(() => browser.close());

async function exercise({extra = "", id = mid, channel = "/profile/test", edit, denied, noReceipt, withdrawn, rich} = {}) {
  const page = await browser.newPage();
  let grants = 0, clicks = 0, closed = false;
  // 모의 댓글 영역은 버튼으로 열고 결과는 별도의 목록에 표시한다.
  const html = `<!doctype html><meta charset=utf-8>
    <main data-media-id="${id}"><video></video>
    <a href="${channel}">예시 채널</a>${extra}
    <button onclick="panel.hidden=false" type="button" aria-label="댓글">3</button>
    <section id="panel" aria-label="댓글" hidden>
      <ul id="comments"></ul>
      <form onsubmit="return false">
        ${rich ? '<div id="box" role="textbox" aria-label="댓글" contenteditable="true" style="white-space:pre-wrap"></div>'
          : '<textarea id="box" placeholder="댓글을 남겨주세요"></textarea>'}
        <button id="send" type="button" disabled>등록</button>
      </form>
    </section></main>
    <script>
    const box = document.getElementById("box");
    box.oninput = () => { send.disabled = false; };
    send.onclick = () => {
      window.n = (window.n || 0) + 1;
      const p = document.createElement("li");
      p.style.whiteSpace = "pre-wrap";
      p.textContent = box.value ?? box.innerText;
      box.value = ""; box.textContent = "";
      if (!${!!noReceipt}) document.getElementById("comments").append(p);
      if (${!!withdrawn}) setTimeout(() => p.remove(), 450);
    };
    </script>`;
  await page.route("**/*", r => r.request().url() === job.url ?
    r.fulfill({contentType: "text/html; charset=UTF-8", body: html}) : r.abort());
  const tab = {id: 7, status: "complete", url: job.url};
  const chrome = {
    tabs: {
      async create({url}) { assert.equal(url, job.url); await page.goto(url); return tab; },
      async get() { return tab; },
      async remove(id) { assert.equal(id, tab.id); closed = true; },
    },
    scripting: {
      async executeScript({target, func, args}) {
        assert.equal(target.tabId, tab.id);
        if (target.documentIds) assert.deepEqual([...target.documentIds], ["sample"]);
        const result = await page.evaluate(`(${func.toString()})(...${JSON.stringify(args)})`);
        return [{result, frameId: 0, documentId: "sample"}];
      },
    },
  };
  const review = vm.runInNewContext(source + "\nreviewClip", {chrome, setTimeout, clearTimeout, URL});
  try {
    const result = await review(job, async () => {
      grants++;
      if (edit) await page.evaluate(edit);
      return !denied;
    });
    clicks = await page.evaluate(() => window.n || 0);
    assert.equal(closed, true);
    return {status: result.status, code: result.code, clicks, grants};
  } finally {
    await page.close();
  }
}

for (const rich of [false, true]) {
  test("승인 직후 한 번만 클릭하고 새 댓글이 보여야 성공 " + (rich ? "편집 영역" : "입력 칸"), async () => {
    assert.deepEqual(await exercise({rich}), {status: "sent", code: "", grants: 1, clicks: 1});
  });
}
test("센터의 등록 직전 허가가 없으면 클릭하지 않는다", async () => {
  assert.equal((await exercise({denied:true})).clicks, 0);
});
test("다른 영상이나 다른 채널, 추가 인증, 같은 글이 이미 있으면 허가를 요청하지 않는다", async () => {
  for (const opts of [{id: "B".repeat(32)}, {channel: "/profile/other"},
      {extra:'<div role="dialog">자동입력 방지문자를 입력하세요</div>'},
      {extra:'<aside class="comment" style="white-space:pre-wrap">' + job.text + '</aside>'}]) {
    const result = await exercise(opts);
    assert.equal(result.status, "failed");
    assert.equal(result.grants + result.clicks, 0);
  }
});
test("등록 직전 문구나 영상이 바뀌면 전송하지 않는다", async () => {
  for (const edit of [() => document.querySelector("textarea").value = "수정",
    () => history.replaceState({}, "", "/contents?seedMediaId=B"),
    () => document.querySelector("main").dataset.mediaId = "B".repeat(32)]) {
    const result = await exercise({edit});
    assert.equal(result.grants, 1);
    assert.equal(result.clicks, 0);
    assert.equal(result.status, "uncertain");
  }
});
test("클릭 후 확인할 수 없으면 다시 누르지 않는다", async () => {
  const result = await exercise({noReceipt:true});
  assert.equal(result.clicks, 1);
  assert.equal(result.status, "uncertain");
});
test("잠깐만 보이고 사라진 글은 등록 성공으로 기록하지 않는다", async () => {
  const result = await exercise({withdrawn:true});
  assert.equal(result.clicks, 1);
  assert.equal(result.status, "uncertain");
});
test("같은 채널이라도 재생 중인 영상 번호를 알 수 없으면 승인 요청도 하지 않는다", async () => {
  const result = await exercise({id: ""});
  assert.equal(result.grants, 0);
  assert.equal(result.clicks, 0);
  assert.equal(result.status, "failed");
});
