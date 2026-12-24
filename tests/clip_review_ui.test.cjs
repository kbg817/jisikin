// 실제 사용자의 체크만 승인으로 전송하는지, 여러 카드에서 다른 글과 섞이지 않는지 확인한다.
const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {chromium} = require("playwright");

test("장면 확대와 문구 검토 후 체크한 한 건만 승인하고 취소할 수 있다", async () => {
  const exe = process.env.CHROMIUM_PATH || "/usr/bin/chromium";
  const browser = await chromium.launch(fs.existsSync(exe) ? {executablePath: exe} : {});
  try {
    const page = await browser.newPage();
    // 외부 연결 없이 템플릿의 검토 영역과 실제 화면 코드를 사용한다.
    const read = file => fs.readFileSync(path.join(__dirname, "../jisikin", file), "utf8");
    const html = read("templates/clip_review.html").split("{% block body %}")[1].split("{% endblock %}")[0];
    const css = read("static/style.css") + read("static/clip_review.css");
    const items = ["A", "B"].map(id => ({
      media_id: id.repeat(32), version: id, state: "draft", mode: "video", frames: [1, 2],
      title: "예시 <b>영상</b> " + id, author: "예시 채널", summary: ["요약"],
      comments: {short: "짧은 글 " + id, empathy: "[대표님 경험 한 줄]"},
    }));
    const device = {paired: true, online: true}, actions = [];
    await page.route("**/*", async route => {
      const req = route.request(), url = new URL(req.url());
      if (url.href === "https://center.invalid/clip/review") {
        return route.fulfill({contentType: "text/html; charset=utf-8",
          body: '<style>' + css + '</style><body class="review-page"><div class="main">' + html + '</div></body>'});
      }
      if (url.href === "https://center.invalid/api/clip/review") return route.fulfill({json: {items, device}});
      if (url.href === "https://center.invalid/api/clip/review/" + items[0].media_id && req.method() === "POST") {
        const action = req.postDataJSON();
        actions.push(action);
        const item = items[0];
        item.version += "1";
        item.state = action.action === "approve" ? "queued" : "draft";
        item.text = action.text;
        return route.fulfill({json: {item}});
      }
      return route.abort();
    });
    await page.goto("https://center.invalid/clip/review");
    await page.addScriptTag({content: read("static/clip_review.js")});
    const cards = page.locator(".rv-card"), card = cards.first();
    await cards.nth(1).waitFor();
    assert.equal(await card.locator("h2 b").count(), 0);
    assert.equal(await card.locator(".rv-open").getAttribute("href"),
      "https://m.naver.com/shorts/?seedMediaId=" + items[0].media_id + "&serviceType=CLIP");
    device.paused = device.needs_update = true;
    await page.locator("#rv-refresh").click();
    await page.locator("#rv-refresh:enabled").waitFor();
    assert.match(await page.locator("#rv-device-note").innerText(), /업데이트/);
    assert(await page.locator('[data-device="resume"]').isDisabled());
    await page.locator(".rv-guide summary").click();
    assert.equal(await page.locator(".rv-guide a[download]:visible").count(), 1);
    assert.match(await page.locator(".rv-guide").innerText(), /1\.1\.0/);
    assert.doesNotMatch(await page.locator(".rv-guide").innerText(), /처음 연결할 때/);
    await page.locator(".rv-guide summary").click();
    device.paused = device.needs_update = false;
    await page.locator("#rv-refresh").click();
    await page.locator("#rv-refresh:enabled").waitFor();
    for (const width of [320, 390, 1440]) {
      await page.setViewportSize({width, height: 900});
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    }
    await card.locator(".rv-pictures a").first().click();
    await page.keyboard.press("ArrowRight");
    assert.equal(await page.locator("#rv-index").innerText(), "2 / 2");
    await page.keyboard.press("Escape");
    const box = card.locator(".rv-approve input"), editor = card.locator("textarea");
    await card.locator('[data-style="empathy"]').click();
    assert(await box.isDisabled());
    await editor.fill("채널 운영자입니다. 확인했습니다.");
    await page.locator("#rv-refresh").click();
    await page.locator("#rv-refresh:enabled").waitFor();
    assert.equal(await editor.inputValue(), "채널 운영자입니다. 확인했습니다.");
    await box.evaluate(el => {
      el.checked = true;
      el.dispatchEvent(new Event("change", {bubbles: true}));
    });
    assert.equal(await box.isChecked(), false);
    await box.click();
    await card.locator('[data-action="cancel"]').click();
    await editor.waitFor();
    assert.deepEqual(actions.map(x => x.action), ["approve", "cancel"]);
    assert.equal(actions[0].text, "채널 운영자입니다. 확인했습니다.");
    assert.equal(await cards.nth(1).locator("textarea").inputValue(), "짧은 글 B");
  } finally {
    await browser.close();
  }
});
