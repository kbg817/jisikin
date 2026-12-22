"""[쓰레드] 칸: 쓰레드 API 연결 · 인기 글 순위 · 댓글 달 글 · 내 글 숫자 · 답글함 · 예약 · AI 초안 · 화면 API."""
import shutil
from datetime import timedelta

import pytest

from jisikin import threads_ai, threads_hub as hub
from jisikin.config import EXAMPLE_CONFIG_PATH
from jisikin.social import SocialError, SocialPost, ThreadsBudget, ThreadsClient
from jisikin.storage import Store, iso, now_kst

H = {"X-Jisikin": "1"}


class Resp:
    def __init__(self, status, data):
        self.status_code = status
        self._data = data
        self.reason = "ERR"

    def json(self):
        return self._data


class Session:
    def __init__(self, gets=(), posts=()):
        self.gets, self.posts, self.calls = list(gets), list(posts), []

    def get(self, url, params=None, timeout=None):
        self.calls.append(("GET", url, params))
        return self.gets.pop(0)

    def post(self, url, data=None, timeout=None):
        self.calls.append(("POST", url, data))
        return self.posts.pop(0)


def post(pid, body, author="mom_a", hours=2, **kw):
    return SocialPost(platform="threads", post_id=f"th:{pid}", url=f"https://www.threads.net/@{author}/post/{pid}",
                      body=body, author=author, published_at=now_kst() - timedelta(hours=hours), **kw)


class FakeTh:
    """가짜 쓰레드 API: 검색어마다 돌려줄 글, 내 글·숫자·답글, 올린 글 기록."""

    def __init__(self, top=None, recent=None):
        self.top, self.recent = top or {}, recent or {}
        self.searches, self.published = [], []
        self.my = []
        self.insights = {}
        self.reply_map = {}
        self.follower_count = 120

    def search(self, q, since, limit, search_type="RECENT"):
        self.searches.append((q, search_type))
        return list((self.top if search_type == "TOP" else self.recent).get(q, []))

    def me(self):
        return {"id": "1", "username": "paparoun_official"}

    def my_threads(self, limit=25):
        return self.my

    def media_insights(self, mid):
        return self.insights.get(mid, {})

    def followers(self):
        return self.follower_count

    def replies(self, mid):
        return self.reply_map.get(mid, [])

    def publish_text(self, text, reply_to_id=None):
        self.published.append((text, reply_to_id))
        return f"m{len(self.published)}"

    def profile_posts(self, username, limit=25):
        return []

    def oembed(self, url):
        return {"html": '<blockquote class="text-post-media"><a href="x">@who</a>고기 안 먹던 애가<br>이걸 먹어요</blockquote>'}


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "db.sqlite")
    hub.setup(s)
    return s


# ---------------------------------------------------------------- 쓰레드 API

def test_client_top_search_extra_fields_and_budget(tmp_path):
    s = Store(tmp_path / "db.sqlite")
    sess = Session(gets=[Resp(200, {"data": [
        {"id": "9", "text": "편식 고민", "username": "a", "timestamp": "2026-12-18T01:00:00+0000",
         "media_type": "CAROUSEL_ALBUM", "has_replies": False, "is_reply": False},
    ]})])
    c = ThreadsClient("T", session=sess, budget=ThreadsBudget(s))
    posts = c.search("편식", now_kst() - timedelta(days=7), 25, search_type="TOP")
    params = sess.calls[0][2]
    assert params["search_type"] == "TOP" and "has_replies" in params["fields"]
    assert posts[0].media_type == "CAROUSEL_ALBUM" and posts[0].has_replies is False and posts[0].is_reply is False
    assert ThreadsBudget(s).used() == 1


def test_client_falls_back_when_extra_fields_rejected():
    sess = Session(gets=[
        Resp(400, {"error": {"code": 100, "message": "Tried accessing nonexisting field (has_replies)"}}),
        Resp(200, {"data": [{"id": "1", "text": "글", "username": "a"}]}),
    ])
    c = ThreadsClient("T", session=sess)
    assert [p.post_id for p in c.search("q", now_kst(), 10)] == ["th:1"]
    assert "has_replies" not in sess.calls[1][2]["fields"]
    assert c._extra_fields is False


def test_client_budget_stops_at_limit(tmp_path):
    s = Store(tmp_path / "db.sqlite")
    b = ThreadsBudget(s, daily_limit=1)
    b.record()
    with pytest.raises(SocialError) as e:
        ThreadsClient("T", session=Session(), budget=b).search("q", now_kst(), 10)
    assert e.value.fatal and "2,200" not in str(e.value) and "1회" in str(e.value)


def test_client_publish_insights_followers_and_permission_message():
    sess = Session(
        gets=[
            Resp(200, {"data": [{"name": "views", "values": [{"value": 321}]}, {"name": "likes", "total_value": {"value": 12}}]}),
            Resp(200, {"data": [{"name": "followers_count", "total_value": {"value": 845}}]}),
            Resp(403, {"error": {"code": 10, "message": "Application does not have permission"}}),
        ],
        posts=[Resp(200, {"id": "c1"}), Resp(200, {"id": "m9"})],
    )
    c = ThreadsClient("T", session=sess)
    assert c.media_insights("m1") == {"views": 321, "likes": 12}
    assert c.followers() == 845
    with pytest.raises(SocialError) as e:
        c.replies("m1")
    assert "threads_read_replies" in str(e.value)
    assert c.publish_text("안녕하세요", reply_to_id="r1") == "m9"
    assert sess.calls[3][2]["reply_to_id"] == "r1" and sess.calls[4][2]["creation_id"] == "c1"


# ---------------------------------------------------------------- 기본값 · 주제

def test_setup_seeds_once(store):
    assert [p["name"] for p in hub.threads_products(store)] == ["파파로운 한우칩"]
    tps = hub.topics(store)
    assert len(tps) == 1 and "고기 안 먹는 아이" in tps[0]["keywords"] and tps[0]["use_popular"] and tps[0]["use_comment"]
    store._th_ready = False
    hub.setup(store)  # 다시 해도 늘지 않음
    assert len(hub.topics(store)) == 1 and hub.account_product(store) == "paparoun"
    hub.delete_topic(store, tps[0]["id"])
    store._th_ready = False
    hub.setup(store)  # 지운 기본 주제가 다시 생기지 않음
    assert hub.topics(store) == []


def test_save_topic_validates(store):
    with pytest.raises(ValueError):
        hub.save_topic(store, {"product": "paparoun", "name": "x", "keywords": []})
    tid = hub.save_topic(store, {"product": "paparoun", "name": "아이 간식", "keywords": ["아이 간식", " 아이 간식 ", "간식 추천"],
                                 "exclude": ["공구"], "use_popular": True, "use_comment": False})
    t = hub.get_topic(store, tid)
    assert t["keywords"] == ["아이 간식", "간식 추천"] and not t["use_comment"]


# ---------------------------------------------------------------- ① 인기 글

def test_popular_ranks_badges_and_slot(store):
    t = hub.topics(store)[0]
    hub.save_topic(store, {**t, "keywords": ["편식"], "exclude": ["공구"]}, topic_id=t["id"])
    fake = FakeTh(top={"편식": [
        post("1", "고기만 보면 뱉던 우리 애가\n요즘 먹는 게 생겼어요"),
        post("2", "편식 공구 열어요"),                       # 빼고 볼 말
        post("3", "답글", is_reply=True),                     # 답글은 뺌
        post("4", "내 글", author="paparoun_official"),       # 내 글은 뺌
        post("5", "아이 반찬 고민\n어떻게 하세요?"),
    ]})
    base = now_kst().replace(hour=9)
    for d in range(3):  # 3일 동안 보임 → 꾸준히 인기
        hub.collect_popular(store, fake, print, now=base - timedelta(days=2 - d), my_username="paparoun_official")
    n = len(fake.searches)
    hub.collect_popular(store, fake, print, now=base, my_username="paparoun_official")
    assert len(fake.searches) == n  # 같은 칸(오전)에는 다시 찾지 않음
    items = hub.list_popular(store, "paparoun", username="kim", now=base)
    assert [x["post_id"] for x in items] == ["th:1", "th:5"]
    top = items[0]
    assert top["steady"] and top["days"] == 3 and top["rank_now"] == 1
    assert any(b["text"] == "꾸준히 인기" for b in top["badges"]) and top["local"]["first_line"] == "고기만 보면 뱉던 우리 애가"

    # 새로 나타나 위에 있으면 급상승
    fake.top["편식"] = [post("7", "어제 처음 보인 글")] + fake.top["편식"]
    hub.collect_popular(store, fake, print, now=base.replace(hour=15), my_username="paparoun_official")
    new = next(x for x in hub.list_popular(store, "paparoun", now=base.replace(hour=15)) if x["post_id"] == "th:7")
    assert new["rising"] and new["badges"][0]["kind"] == "rising"

    # 안 볼래요 · 본 글
    hub.hide_popular(store, "th:5")
    hub.mark_seen(store, "kim", "th:1")
    left = hub.list_popular(store, "paparoun", username="kim", unseen_only=True, now=base.replace(hour=15))
    assert [x["post_id"] for x in left] == ["th:7"]


def test_import_link_uses_oembed_or_pasted_text(store):
    with pytest.raises(ValueError):
        hub.import_link(store, FakeTh(), "https://example.com/x", "paparoun")
    p = hub.import_link(store, FakeTh(), "https://www.threads.net/@who/post/ABC?x=1", "paparoun")
    assert p["post_id"] == "link:ABC" and p["body"] == "고기 안 먹던 애가\n이걸 먹어요" and p["author"] == "who"
    with pytest.raises(LookupError):
        hub.import_link(store, None, "https://www.threads.com/@who/post/DEF", "paparoun")
    p = hub.import_link(store, None, "https://www.threads.com/@who/post/DEF", "paparoun", text="붙여 넣은 글")
    assert p["body"] == "붙여 넣은 글"
    ids = [x["post_id"] for x in hub.list_popular(store, "paparoun")]
    assert set(ids) == {"link:ABC", "link:DEF"}


# ---------------------------------------------------------------- ② 댓글 달 글

def test_comment_posts_go_to_topic_product(store, example_cfg):
    fake = FakeTh(recent={
        "편식": [post("21", "편식이 너무 심해서 스트레스예요 ㅠ 어떻게 하세요?", has_replies=False)],
        "아기 고기": [post("22", "아기 고기 이유식 공구합니다"), post("23", "아기 고기 뭐가 좋을까요?")],
    })
    t = hub.topics(store)[0]
    hub.save_topic(store, {**t, "keywords": ["편식", "아기 고기"], "exclude": ["공구"]}, topic_id=t["id"])
    out = hub.collect_comment_posts(example_cfg, store, fake, print)
    assert out["new"] == 2 and all(st == "RECENT" for _, st in fake.searches)
    assert store.get_social("th:21")["product"] == "paparoun"
    assert store.get_social("th:22") is None
    # 재분류해도 주제의 제품 유지
    from jisikin.social import social_matcher
    store.classify_social(social_matcher(example_cfg))
    assert store.get_social("th:23")["product"] == "paparoun"
    data = hub.list_comment_posts(example_cfg, store, "paparoun", filt="worry")
    assert data["todo"][0]["post_id"] == "th:21"
    first = data["todo"][0]
    assert first["tags"] == ["고민 분명", "물어보는 글"] and "아이 고기 고민" in first["reason"] and "답글이 없어" in first["reason"]

    # 댓글 달았어요 → 쓰레드 댓글 예시 후보, 3일 지나면 반응 보기
    store.set_social_draft("th:21", "저희 애도 그랬어요\n파파로운 한우칩 한번 드셔 보세요 · 프로필에 있어요")
    store.set_social_status("th:21", "answered", by="kim", now=now_kst() - timedelta(days=4))
    assert store.capture_final_comment("th:21", "paparoun", by="kim")
    ex = store.list_examples("paparoun")
    assert ex[0]["channel"] == "th_comment"
    done = hub.list_comment_posts(example_cfg, store, "paparoun")["done"]
    assert done[0]["post_id"] == "th:21" and done[0]["review_ready"]


# ---------------------------------------------------------------- ③ 내 글 · ④ 답글함

def test_sync_mine_insights_followers_replies_and_bench(store):
    did = hub.save_draft(store, "paparoun", "th:1", "고기 뱉던 우리 애가 요즘 먹는 게 생겼어요. 씹는 느낌이 문제였어요.", "kim")
    ts = (now_kst() - timedelta(days=1)).replace(hour=21)
    fake = FakeTh()
    fake.my = [
        {"id": "m1", "text": "고기 뱉던 우리 애가 요즘 먹는 게 생겼어요. 씹는 느낌이 문제였어요!", "permalink": "https://t/1",
         "timestamp": ts.strftime("%Y-%m-%dT%H:%M:%S+0900")},
        {"id": "m2", "text": "오늘 날씨 좋네요", "permalink": "https://t/2", "timestamp": ts.strftime("%Y-%m-%dT%H:%M:%S+0900")},
    ]
    fake.insights = {"m1": {"views": 900, "likes": 30, "replies": 4}, "m2": {"views": 100, "likes": 2, "replies": 0}}
    fake.reply_map = {"m1": [
        {"id": "r1", "text": "어디서 사요? 몇 개월부터 먹여도 되나요?", "username": "mom_b", "timestamp": ts.isoformat()},
        {"id": "r2", "text": "우리 애도 그래요 ㅠ", "username": "mom_c", "timestamp": ts.isoformat()},
        {"id": "r3", "text": "감사합니다", "username": "paparoun_official", "timestamp": ts.isoformat()},
    ]}
    out = hub.sync_mine(store, fake, print)
    assert out["posts"] == 2 and out["insights"] == 2 and out["new_replies"] == 2 and not out["errors"]
    m = hub.mine_summary(store)
    assert m["followers"] == 120 and m["views"] == 1000 and m["replies"] == 4
    assert m["bench"] == {"avg": 900, "n": 1} and m["direct"] == {"avg": 100, "n": 1}
    origin = {p["media_id"]: p["origin"] for p in m["posts"]}
    assert origin == {"m1": "bench", "m2": "direct"} and did
    r = hub.list_replies(store)
    assert [x["reply_id"] for x in r["buy"]] == ["r1"] and [x["reply_id"] for x in r["other"]] == ["r2"]
    # 두 번째 동기화: 숫자는 3시간 안이면 다시 안 가져옴, 답글은 중복 안 됨
    out = hub.sync_mine(store, fake, print)
    assert out["insights"] == 0 and out["new_replies"] == 0


def test_best_hour_and_schedule_publish(store):
    assert hub.best_hour(store)["known"] is False and hub.best_hour(store)["label"] == "밤 9~10시"
    base = now_kst() - timedelta(days=2)
    for i, (h, v) in enumerate([(9, 50), (9, 60), (14, 80), (21, 400), (22, 500), (21, 450)]):
        hub.record_my_post(store, f"x{i}", f"글 {i}", timestamp=iso(base.replace(hour=h)))
        with store._conn() as c:
            c.execute("UPDATE th_my_posts SET views=? WHERE media_id=?", (v, f"x{i}"))
    assert hub.best_hour(store)["hour"] == 21 and hub.best_hour(store)["known"]

    fake = FakeTh()
    sid = hub.schedule_post(store, "예약 글입니다", now_kst() - timedelta(minutes=1), "kim", "paparoun", draft_id=None)
    hub.schedule_post(store, "나중 글", now_kst() + timedelta(hours=3), "kim")
    with pytest.raises(ValueError):
        hub.schedule_post(store, "가" * 501, now_kst(), "kim")
    assert hub.publish_due(store, fake, print) == 1 and fake.published == [("예약 글입니다", None)]
    assert hub.publish_due(store, fake, print) == 0  # 두 번 올리지 않음
    sched = {s["id"]: s for s in hub.mine_summary(store)["scheduled"]}
    assert sched[sid]["status"] == "done" and sched[sid]["media_id"] == "m1"


# ---------------------------------------------------------------- AI 초안

def test_comment_draft_keeps_experience_slot_and_strips_links(monkeypatch, store):
    seen = {}

    def fake_ask(cfg, system, user, **kw):
        seen["system"], seen["user"] = system, user
        return "얼마나 속상하셨어요\n파파로운 한우칩 한번 드셔 보세요 · 프로필에 있어요 https://x.y"

    monkeypatch.setattr(threads_ai, "ask_claude", fake_ask)
    store.set_prompt("th_comment", "paparoun", "반말 금지, 3문장", by="kim", prev="")
    p = {"id": "paparoun", "name": "파파로운 한우칩", "info": "한우 100% 칩", "youtube_guide": ""}
    text = threads_ai.comment_draft(None, p, {"author": "a", "body": "편식 고민"}, style="intro", store=store)
    assert text.split("\n") == ["얼마나 속상하셨어요", "[대표님 경험 한 줄]", "파파로운 한우칩 한번 드셔 보세요 · 프로필에 있어요"]
    assert "반말 금지, 3문장" in seen["system"] and "가장 우선" in seen["system"] and "소개:" in seen["system"]
    assert "한우 100% 칩" in seen["system"]


def test_rewrite_uses_frame_tweak_and_examples(monkeypatch, store):
    calls = []
    monkeypatch.setattr(threads_ai, "ask_claude", lambda cfg, system, user, **kw: calls.append((system, user)) or "새 글")
    store.add_example("paparoun", "우리 애가 처음으로 고기를 먹었어요 정말로요", channel="th_post", by="kim")
    p = {"id": "paparoun", "name": "파파로운 한우칩", "info": ""}
    src = {"body": "원글", "local": {"first_line": "원글"}, "analysis": {"hook": "공감", "ending": "물음", "frame": "고민→해결"}}
    assert threads_ai.rewrite_post(None, p, src, store=store) == "새 글"
    assert "빌려 올 틀" in calls[0][1] and "고민→해결" in calls[0][1] and "처음으로 고기를" in calls[0][0]
    threads_ai.rewrite_post(None, p, src, store=store, current="지금 초안", tweak="short", note="끝은 물음으로")
    assert "더 짧게" in calls[1][1] and "끝은 물음으로" in calls[1][1] and "지금 초안" in calls[1][1]


def test_analyze_parses_json(monkeypatch):
    monkeypatch.setattr(threads_ai, "ask_claude", lambda *a, **k: '설명\n{"hook": "원인을 짚어 줌", "ending": "물음", "frame": "틀"}')
    assert threads_ai.analyze_post(None, "글") == {"hook": "원인을 짚어 줌", "ending": "물음", "frame": "틀"}


# ---------------------------------------------------------------- 화면 · API

@pytest.fixture
def web(tmp_path, monkeypatch):
    from jisikin.web import AppState, create_app

    cfg_path = tmp_path / "config.yaml"
    shutil.copyfile(EXAMPLE_CONFIG_PATH, cfg_path)
    state = AppState(cfg_path, tmp_path / "db.sqlite", env_path=tmp_path / ".env", data_dir=tmp_path)
    fake = FakeTh()
    state.threads_client = lambda: fake
    return state, create_app(state).test_client(), fake


def test_threads_page_meta_and_sidebar(web):
    state, client, _ = web
    page = client.get("/threads").get_data(as_text=True)
    assert 'href="/threads"' in page and "threads.js" in page
    meta = client.get("/api/threads/meta").get_json()
    names = [p["name"] for p in meta["products"]]
    assert names[0] == "파파로운 한우칩" and "닥사렌 모각크림" in names
    assert meta["token"] and meta["admin"] and meta["quota"]["limit"] == 2200 and meta["slot"] == "[대표님 경험 한 줄]"


def test_topic_popular_rewrite_and_example_flow(web, monkeypatch):
    state, client, fake = web
    r = client.post("/api/threads/topics", json={"product": "paparoun", "name": "아이 간식", "keywords": ["아이 간식"]}, headers=H)
    assert r.status_code == 200
    fake.top = {"아이 간식": [post("31", "아이 간식 고민 끝\n이거 하나로 해결")]}
    hub.collect_popular(state.store, fake, print)
    items = client.get("/api/threads/popular?product=paparoun&unseen=1").get_json()["items"]
    assert items[0]["post_id"] == "th:31" and "아이 간식" in items[0]["topics"]

    monkeypatch.setattr(threads_ai, "ask_claude", lambda cfg, system, user, **kw: "우리 애 간식 고민 끝났어요\n한우칩이요")
    d = client.post("/api/threads/rewrite", json={"product": "paparoun", "post_id": "th:31"}, headers=H).get_json()
    assert d["text"].startswith("우리 애") and d["draft_id"]
    r = client.post(f"/api/threads/drafts/{d['draft_id']}/copied", json={"text": "제가 고친 글이에요 한우칩 최고", "keep_example": True}, headers=H)
    assert r.get_json()["example"]
    ex = client.get("/api/examples").get_json()
    th_prod = next(p for p in ex["products"] if p["id"] == "paparoun")
    assert th_prod["threads_only"] and set(th_prod["prompts"]) == {"th_post", "th_comment", "th_reply", "clip_comment"}
    cand = [x for x in ex["items"] if x["channel"] == "th_post"]
    assert cand[0]["answer"] == "제가 고친 글이에요 한우칩 최고" and cand[0]["edited"] and not cand[0]["starred"]

    # 쓰레드 전용 제품에도 지시문 저장 (쓰레드 채널만)
    ok = client.post("/api/prompts", json={"product": "paparoun", "channel": "th_post", "text": "첫 줄은 짧게"}, headers=H)
    assert ok.get_json()["prompts"]["th_post"]["text"] == "첫 줄은 짧게"
    bad = client.post("/api/prompts", json={"product": "paparoun", "channel": "kin", "text": "x"}, headers=H)
    assert bad.status_code == 400
    # 첫 줄 모음 · 안 볼래요
    assert client.post("/api/threads/firstlines", json={"product": "paparoun", "line": "아이 간식 고민 끝"}, headers=H).get_json()["added"]
    assert client.get("/api/threads/firstlines?product=paparoun").get_json()["items"][0]["line"] == "아이 간식 고민 끝"
    client.post("/api/threads/popular/th:31/hide", json={"hidden": True}, headers=H)
    assert client.get("/api/threads/popular?product=paparoun&unseen=0").get_json()["items"] == []


def test_comment_reply_and_publish_api(web, monkeypatch):
    state, client, fake = web
    state.store.upsert_social(post("41", "고기 안 먹는 아이 어떻게 하죠?"), "편식")
    state.store.set_topic_product(["th:41"], "paparoun")
    from jisikin.social import social_matcher
    state.store.classify_social(social_matcher(state.cfg), ["th:41"])
    lst = client.get("/api/threads/comment?product=paparoun").get_json()
    assert lst["todo"][0]["post_id"] == "th:41"
    monkeypatch.setattr(threads_ai, "ask_claude", lambda cfg, system, user, **kw: "공감해요\n파파로운 한우칩 한번 드셔 보세요 · 프로필에 있어요")
    d = client.post("/api/threads/comment/th:41/draft", json={"style": "empathy"}, headers=H).get_json()
    assert "[대표님 경험 한 줄]" in d["draft"]
    client.post("/api/threads/comment/th:41/done", json={"draft": "공감해요\n저희 애도요\n파파로운 한우칩 한번 드셔 보세요 · 프로필에 있어요"}, headers=H)
    assert state.store.get_social("th:41")["status"] == "answered"
    assert state.store.list_examples("paparoun")[0]["channel"] == "th_comment"

    # 답글함: 초안 → [ ] 칸 있으면 못 보냄 → 채워서 보냄
    hub.record_my_post(state.store, "m1", "내 글", timestamp=iso(now_kst()))
    with state.store._conn() as c:
        c.execute("INSERT INTO th_replies (reply_id, media_id, my_post_text, username, text, buy, first_seen) VALUES ('r1','m1','내 글','mom','어디서 사요?',1,?)", (iso(now_kst()),))
    monkeypatch.setattr(threads_ai, "ask_claude", lambda cfg, system, user, **kw: "프로필에 있어요! [권장 나이]부터 먹여요")
    assert "[권장 나이]" in client.post("/api/threads/replies/r1/draft", json={}, headers=H).get_json()["draft"]
    assert client.post("/api/threads/replies/r1/answer", json={"text": "[권장 나이]부터요"}, headers=H).status_code == 400
    assert client.post("/api/threads/replies/r1/answer", json={"text": "돌 지나서부터 먹여요"}, headers=H).status_code == 200
    assert fake.published[-1] == ("돌 지나서부터 먹여요", "r1")
    assert hub.get_reply(state.store, "r1")["status"] == "answered"

    # 새 글: 지금 올리기 · 반응 좋은 시간에 예약
    assert client.post("/api/threads/publish", json={"text": "지금 글", "when": "now"}, headers=H).get_json()["ok"]
    r = client.post("/api/threads/publish", json={"text": "예약 글", "when": "best"}, headers=H).get_json()
    assert r["run_at"] and "T21:00:00" in r["run_at"]
    mine = client.get("/api/threads/mine").get_json()
    assert any(s["text"] == "예약 글" and s["status"] == "wait" for s in mine["scheduled"])


# ---------------------------------------------------------------- 연결 점검 (왜 비어 있는지)

class CheckTh(FakeTh):
    """검색을 막거나(deny) 정해 둔 글을 주고, 토큰에 담긴 권한(scopes)을 알려 주는 가짜 쓰레드."""

    def __init__(self, scopes=None, deny=False, found=(), expires=None):
        super().__init__()
        self.scopes, self.deny, self.found, self.expires = scopes, deny, list(found), expires

    def search(self, q, since, limit, search_type="RECENT"):
        if self.deny:
            raise SocialError("권한이 없습니다", fatal=True, reason="permission", raw="Application does not have permission (10/99)")
        return self.found

    def token_info(self):
        if self.scopes is None:
            raise SocialError("쓰레드 API 오류", raw="Unknown path (2500)")
        return {"scopes": self.scopes, "expires_at": self.expires}


def _check(store, cfg, client):
    hub.run_threads(cfg, store, client=client, log=lambda m: None)
    return hub.check_view(store)


def test_check_tells_why_search_is_empty(store):
    from jisikin.config import parse_config
    cfg = parse_config(EXAMPLE_CONFIG_PATH.read_text(encoding="utf-8"))
    assert hub.check_view(store) is None
    # 토큰에 권한이 안 담김 / 담겼는데 막힘 / 확인 못 함
    v = _check(store, cfg, CheckTh(scopes=["threads_basic"], deny=True))
    assert v["state"] == "scope" and "10/99" in v["raw"]
    assert [s["name"] for s in v["scopes"] if s["ok"]] == ["threads_basic"]
    v = _check(store, cfg, CheckTh(scopes=["threads_basic", "threads_keyword_search"], deny=True))
    assert v["state"] == "blocked"
    assert _check(store, cfg, CheckTh(deny=True))["state"] == "denied"
    # 검색은 됐지만 내 글만 옴 = 앱 검토 전. 두 칸 모두 비어 있음
    own = [post("1", "고기 안 먹는 아이", author="paparoun_official")]
    soon = int((now_kst() + timedelta(hours=1)).timestamp())
    v = _check(store, cfg, CheckTh(scopes=["threads_keyword_search"], found=own, expires=soon))
    assert v["state"] == "review" and v["short_token"] and not hub.list_popular(store, "paparoun")
    # 남의 글이 오면 안내가 사라지고, 다음에 0개여도 다시 '검토 전'이라고 하지 않음
    v = _check(store, cfg, CheckTh(scopes=["threads_keyword_search"], found=[post("2", "고기 안 먹는 아이")]))
    assert v["state"] == "ok" and not v["title"]
    assert _check(store, cfg, CheckTh(scopes=["threads_keyword_search"]))["state"] == "ok"


def test_client_token_info_and_raw_error_hide_token():
    sess = Session(gets=[
        Resp(200, {"data": {"is_valid": True, "scopes": ["threads_basic"], "expires_at": 1}}),
        Resp(400, {"error": {"code": 10, "error_subcode": 42, "message": "no permission for SECRET"}}),
    ])
    c = ThreadsClient("SECRET", session=sess)
    assert c.token_info()["scopes"] == ["threads_basic"] and sess.calls[0][1].endswith("/debug_token")
    with pytest.raises(SocialError) as e:
        c.search("q", now_kst(), 10)
    assert "(10/42)" in e.value.raw and "SECRET" not in e.value.raw
