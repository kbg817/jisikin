// node --test tests/clip_page.test.cjs (Playwright + Chromium)
// 전부 만든 화면이다. 외부 페이지나 실제 계정에 요청하지 않는다.
const { test, before, after } = require("node:test");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
const { chromium } = require("playwright");

const mid = "A".repeat(32);
const job = { media_id: mid, author: "예시 채널", author_url: "https://clip.naver.com/profile/test",
  url: "https://m.naver.com/shorts/?seedMediaId=" + mid + "&serviceType=CLIP",
  text: "예시 채널의 운영자입니다.\n의견 감사합니다." };
const source = fs.readFileSync(require.resolve("../clip_extension/clip_page.js"), "utf8");
let browser;
before(async () => {
  const path = process.env.CHROMIUM_PATH || "/usr/bin/chromium";
  browser = await chromium.launch(fs.existsSync(path) ? {executablePath: path} : {});
});
after(() => browser.close());

async function exercise({extra = "", id = mid, channel = job.author_url, shareId, edit, denied, noReceipt, withdrawn, rich} = {}) {
  const page = await browser.newPage({serviceWorkers: "block"});
  let grants = 0, clicks = 0, closed = false;
  // 공유창 안의 iframe 코드는 글자로만 보여 주며 영상·공유 서비스를 호출하지 않는다.
  const share = shareId === undefined ? "" : `
    <button type="button" aria-label="Share" onclick="window.shared=true; document.querySelector('.spi_card').hidden=false">Share</button>
    <div class="spi_card" hidden>
      <p class="_spi_copy_iframe_url">&lt;iframe width="393" height="699" title="NAVER Clip" src="https://clip-viewer.naver.com/oembed/?seedMediaId=${shareId}&amp;mediaType=SHORT_FORM&amp;serviceType=CLIP" frameborder="0" allowfullscreen&gt;&lt;/iframe&gt;</p>
      <button type="button" class="spi_close" onclick="this.closest('.spi_card').hidden=true">닫기</button>
    </div>`;
  // 모의 댓글 영역은 버튼으로 열고 결과는 별도의 목록에 표시한다.
  const html = `<!doctype html><meta charset=utf-8>
    <main${id === null ? "" : ` data-media-id="${id}"`}><video></video>
    <a href="${channel}">예시 채널</a>${extra}${share}
    <button onclick="panel.hidden=false" type="button" aria-label="${share ? "Comments" : "댓글"}">3</button>
    <section id="panel" aria-label="댓글" hidden>
      <ul id="comments"></ul>
      <form onsubmit="return false">
        ${rich ? '<div id="box" role="textbox" aria-label="댓글" contenteditable="true" style="white-space:pre-wrap"></div>'
          : '<textarea id="box" placeholder="댓글을 남겨주세요"></textarea>'}
        <button id="send" type="button" disabled>등록</button>
      </form>
    </section></main>
    <script>
    // 실제 파일을 요청하지 않고 같은 재생 요소에서 영상이 교체되는 상황을 재현한다.
    Object.defineProperty(document.querySelector("video"), "currentSrc", {value:"blob:mock-video", writable:true});
    if (${id === null}) document.querySelector("video").poster = "https://example.invalid/${mid}.jpg";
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
    if (share) {
      assert.equal(await page.evaluate(() => !!window.shared), id === null, "번호 속성이 없을 때만 공유창을 열어야 해요");
      assert.ok(await page.locator(".spi_card").isHidden(), "공유창을 닫아야 해요");
    }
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
  for (const opts of [{id: "B".repeat(32)}, {channel: "https://clip.naver.com/profile/other"},
      {extra:'<div role="dialog">자동입력 방지문자를 입력하세요</div>'},
      {extra:'<aside class="comment" style="white-space:pre-wrap">' + job.text + '</aside>'}]) {
    const result = await exercise(opts);
    assert.equal(result.status, "failed");
    assert.equal(result.grants + result.clicks, 0);
  }
});
test("등록 직전 문구나 영상이 바뀌면 전송하지 않는다", async () => {
  for (const edit of [() => document.querySelector("textarea").value = "수정",
    () => history.replaceState({}, "", "/shorts/?seedMediaId=B&serviceType=CLIP"),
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
  const result = await exercise({id: "", shareId: mid});
  assert.equal(result.grants, 0);
  assert.equal(result.clicks, 0);
  assert.equal(result.status, "failed");
});
for (const [message, code] of [["일시적인 오류가 발생했어요.", "temporary"],
    ["Comments aren't allowed on this video.", "blocked"]]) {
  test(`${code} 안내가 보이면 허가 요청이나 등록을 하지 않는다`, async () => {
    const result = await exercise({extra: `<p>${message}</p>`});
    assert.deepEqual(result, {status: "failed", code, grants: 0, clicks: 0});
  });
}
test("영상 번호 속성이 없으면 현재 영상의 공유창에서 같은 번호를 확인하고 닫는다", async () => {
  const result = await exercise({id: null, shareId: mid});
  assert.deepEqual(result, {status: "sent", code: "", grants: 1, clicks: 1});
});
test("이전 영상의 포스터가 남아 있어도 공유창의 영상 번호가 다르면 허가를 요청하지 않는다", async () => {
  const result = await exercise({id: null, shareId: "B".repeat(32)});
  assert.deepEqual(result, {status: "failed", code: "mismatch", grants: 0, clicks: 0});
});
test("공유창 확인 후 같은 영상 요소의 재생 주소가 바뀌면 클릭하지 않는다", async () => {
  const result = await exercise({id: null, shareId: mid, edit: () => {
    document.querySelector("video").currentSrc = "blob:changed-video";
  }});
  assert.deepEqual(result, {status: "uncertain", code: "unverified", grants: 1, clicks: 0});
});
