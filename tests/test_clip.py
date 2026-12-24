"""[네이버 클립] 칸: 검색 결과·영상 정보 읽기 · 모으기 · 찾는 때 · AI 영상 보기 · 화면 API."""
import json
import shutil
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from jisikin import clip, clip_ai, clip_web, drafter
from jisikin.config import EXAMPLE_CONFIG_PATH, parse_config
from jisikin.storage import KST, Store, iso, now_kst

FAKE_MODEL = next(iter(drafter.PRICES))  # 값이 있는 모델이면 아무거나 (비용 계산용)

H = {"X-Jisikin": "1"}
MID1 = "0A1B2C3D4E5F60718293A4B5C6D7E8F9"
MID2 = "FFEEDDCCBBAA99887766554433221100"
MID3 = "1234567890ABCDEF1234567890ABCDEF"
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 32 + b"\xff\xd9"


def card_html(mid, title, channel="김원장TV", when="3시간 전", views="조회 6.3천", dur="0:41"):
    return f"""
    <div data-template-id="clipItem">
      <a href="https://clip.naver.com/x" data-media-id="{mid.lower()}">
        <img alt="클립 이미지" src="https://search.pstatic.net/{mid[:4]}.jpg?type=f&amp;w=1"><span>{dur}</span></a>
      <a data-nlog-area="clip.title" href="#">{title}<span class="blind">새 창 열림</span></a>
      <a data-nlog-area="clip.channel" href="https://clip.naver.com/@kimdoc"><span>{channel}</span><span>{when}</span></a>
      <span>{views}</span>
    </div>"""


SEARCH_PAGE = "<div>" + card_html(MID1, "치질 <mark>연고</mark> 바르는 법") + card_html(
    MID2, "좌욕 제대로 하는 법 협찬", channel="건강숏", when="1주 전", views="조회 914", dur="1:18"
) + card_html(MID1, "같은 영상이 또 나옴") + card_html("xyz", "잘못된 번호") + "</div>"


def card_json(mid, desc="치질 연고 바르는 법\n#치질 #좌욕", duration=41):
    return {"body": {"card": {"content": {
        "mediaId": mid, "title": "", "description": desc, "publishedTime": "2026-12-18T05:00:00Z",
        "profile": {"nickname": "김원장TV", "endUrl": "https://clip.naver.com/@kimdoc"},
        "interaction": {"like": {"reactions": [{"reactionType": "like", "count": 12}]}, "comment": {"count": 3}},
        "count": 6321, "videoQuality": {"duration": duration}, "thumbnailImageUrl": "https://phinf.example/t.jpg",
        "vod": {"playback": {"MPD": [{"Period": [{
            "AdaptationSet": [
                {"@mimeType": "video/mp4", "Representation": [{"@width": 480, "BaseURL": ["https://v.example/cmaf/480.m4v"]}]},
                {"@mimeType": "video/mp4", "Representation": [
                    {"@width": 270, "BaseURL": ["https://v.example/pd/270.mp4"]},
                    {"@width": 480, "BaseURL": ["https://v.example/pd/480.mp4"]},
                    {"@width": 720, "BaseURL": ["https://v.example/pd/720.mp4"]}]},
                {"@mimeType": "audio/mp4", "Representation": [{"BaseURL": ["https://v.example/a.m4a"]}]},
            ],
            "SupplementalProperty": [{"nvod:Summary": [{"nvod:Cover": [{"#text": "https://phinf.example/c1.jpg"}]}]}],
        }]}]}},
    }}}}


class Resp:
    def __init__(self, status=200, text="", data=None):
        self.status_code, self.text, self._data = status, text, data

    def json(self):
        return self._data


class FakeNaver:
    """가짜 네이버: 클립 검색은 SEARCH_PAGE, 영상 정보는 card_json."""

    def __init__(self, page=SEARCH_PAGE):
        self.page = page
        self.searches, self.cards = [], []

    def get(self, url, params=None, headers=None, timeout=None, **kw):
        if url == clip.SEARCH_URL:
            self.searches.append(params)
            return Resp(text=self.page)
        if url == clip.CARD_URL:
            self.cards.append(params["seedMediaId"])
            return Resp(data=card_json(params["seedMediaId"]))
        return Resp(404)


# ---------------------------------------------------------------- 읽기

def test_parse_small_helpers():
    now = datetime(2026, 12, 19, 14, 0, tzinfo=KST)
    assert clip.parse_duration("0:41") == 41 and clip.parse_duration("1:02:03") == 3723 and clip.parse_duration("x") is None
    assert clip.parse_views("조회 914") == 914 and clip.parse_views("조회 6.3천") == 6300 and clip.parse_views("조회 1.2만") == 12000
    assert clip.parse_when("3시간 전", now) == now - timedelta(hours=3)
    assert clip.parse_when("어제", now) == now - timedelta(days=1)
    assert clip.parse_when("1주 전", now) == now - timedelta(weeks=1)
    assert clip.parse_when("2026.12.01.", now) == datetime(2026, 12, 1, tzinfo=KST)
    assert clip.parse_when("김원장TV", now) is None
    p = clip.search_params("치질", "views", 30)
    assert p["sort"] == "v" and p["nso"] == "p:1m" and p["where"] == "clip"
    assert clip.search_params("치질", "new", 7)["nso"] == "so:dd,p:1w"
    assert clip.valid_media_id(MID1) and not clip.valid_media_id("../etc") and not clip.valid_media_id("abc")
    assert clip.media_of(clip.post_id(MID1)) == MID1


def test_parse_search_page():
    now = datetime(2026, 12, 19, 14, 0, tzinfo=KST)
    cards = clip.parse_search(SEARCH_PAGE, now)
    assert [c.media_id for c in cards] == [MID1, MID2]  # 같은 영상·잘못된 번호는 빠짐
    a, b = cards
    assert a.text == "치질 연고 바르는 법" and a.author == "김원장TV" and a.author_url.endswith("@kimdoc")
    assert a.duration == 41 and a.views == 6300 and a.published_at == now - timedelta(hours=3)
    assert a.thumbnail == f"https://search.pstatic.net/{MID1[:4]}.jpg?type=f&w=1"
    assert b.duration == 78 and b.views == 914 and b.author == "건강숏"


def test_parse_card_and_pick_video():
    info = clip.parse_card(card_json(MID1), MID1)
    assert info.title == "치질 연고 바르는 법" and "#좌욕" in info.body and info.author == "김원장TV"
    assert info.views == 6321 and info.likes == 12 and info.comments == 3 and info.duration == 41
    assert info.published_at == datetime(2026, 12, 18, 14, 0, tzinfo=KST)
    assert info.covers == ["https://phinf.example/c1.jpg", "https://phinf.example/t.jpg"]
    assert clip.pick_video(info) == "https://v.example/pd/480.mp4"  # 소리 든 보통 mp4 중 360 이상 가장 작은 것
    with pytest.raises(clip.ClipError):
        clip.parse_card(card_json(MID2), MID1)  # 다른 영상 정보


def test_frame_times():
    short = clip.frame_times(41)
    assert len(short) == 12 and short[0] == pytest.approx(41 / 24, abs=0.01) and max(short) < 41
    assert len(clip.frame_times(90)) == 20
    assert len(clip.frame_times(0)) == 12  # 길이를 모르면 1초로 보고 12장


# ---------------------------------------------------------------- 모으기 · 찾는 때

@pytest.fixture
def cfg():
    return parse_config(EXAMPLE_CONFIG_PATH.read_text(encoding="utf-8"))


def only_chidifit(store, cfg, **k):
    for p in clip.clip_products(cfg, store):
        clip.save_product_keywords(store, p["id"], {"use_youtube": False})
    clip.save_product_keywords(store, "chidifit", {"words": ["치질 연고"], **k})


def test_keywords_and_settings_defaults(tmp_path, cfg):
    store = Store(tmp_path / "db.sqlite")
    clip.setup(store)
    assert clip.settings(store) == clip.DEFAULT_SETTINGS
    assert clip.search_words(cfg, store, "chidifit") == [("치디핏", "youtube"), ("치질", "youtube")]  # 처음엔 유튜브 검색어
    clip.save_product_keywords(store, "chidifit", {"words": [" 치질  연고 ", "치질", "치질 연고"], "exclude": ["협찬"]})
    assert clip.search_words(cfg, store, "chidifit") == [("치질 연고", "clip"), ("치질", "clip"), ("치디핏", "youtube")]
    clip.save_product_keywords(store, "chidifit", {"use_youtube": False})
    assert clip.search_words(cfg, store, "chidifit") == [("치질 연고", "clip"), ("치질", "clip")]
    st = clip.save_settings(store, {"days": "30", "sort": "nope", "per_keyword": 10, "watch": "pre"})
    assert st["days"] == 30 and st["sort"] == "rel" and st["per_keyword"] == 10 and st["watch"] == "pre"


def test_collect_clips_saves_cards_and_details(tmp_path, cfg):
    store = Store(tmp_path / "db.sqlite")
    only_chidifit(store, cfg, exclude=["협찬"])
    fake = FakeNaver()
    summary = clip.collect_clips(cfg, store, log=lambda m: None, session=fake, delay=0)
    # 관련도순 + 최신순 두 번 찾고, 두 번 다 나온 영상은 한 번만
    assert summary.searches == 2 and summary.new == 1 and summary.infos == 1 and not summary.errors
    assert [(q["query"], q["nso"]) for q in fake.searches] == [("치질 연고", "so:rel,p:1w"), ("치질 연고", "so:dd,p:1w")]
    assert fake.cards == [MID1]  # '협찬' 영상은 빠짐
    assert clip.word_stats(store)["products"]["chidifit"] == [{"word": "치질 연고", "found": 1, "fresh": 1, "error": ""}]
    post = store.get_social(clip.post_id(MID1))
    assert post["platform"] == "clip" and post["product"] == "chidifit" and post["topic_product"] == "chidifit"
    assert post["url"] == clip.CLIP_URL.format(MID1) and post["comments"] == 3 and post["views"] == 6321
    found = clip.found_info(store, [post["post_id"]])[post["post_id"]]
    assert found["keyword"] == "치질 연고" and found["rank"] == 1
    # 다시 찾으면 새 영상이 아니고 영상 정보도 다시 묻지 않음
    again = clip.collect_clips(cfg, store, log=lambda m: None, session=fake, delay=0)
    assert again.new == 0 and fake.cards == [MID1]


def test_collect_reports_search_errors(tmp_path, cfg):
    store = Store(tmp_path / "db.sqlite")
    only_chidifit(store, cfg)
    summary = clip.collect_clips(cfg, store, log=lambda m: None, delay=0)  # 테스트에서는 네트워크가 막혀 있음
    assert summary.searches == 0 and len(summary.errors) == 2 and "치질 연고" in summary.errors[0]
    stat = clip.word_stats(store)["products"]["chidifit"][0]
    assert stat["found"] == 0 and stat["error"]


class PagedNaver(FakeNaver):
    """검색어·정렬마다 다른 결과를 주는 가짜 네이버: pages[(검색어, 'so:rel'|'so:dd')] = [영상 번호…]."""

    def __init__(self, pages, fail=()):
        super().__init__()
        self.pages, self.fail = pages, set(fail)

    def get(self, url, params=None, **kw):
        if url != clip.SEARCH_URL:
            return super().get(url, params=params, **kw)
        self.searches.append(params)
        key = (params["query"], params["nso"].split(",")[0])
        if key in self.fail:
            return Resp(500)
        return Resp(text="<div>" + "".join(card_html(m, f"영상 {m[-3:]}") for m in self.pages.get(key, [])) + "</div>")


def mid(i):
    return f"{i:032X}"


def test_collect_two_sorts_word_stats_and_best_rank(tmp_path, cfg):
    store = Store(tmp_path / "db.sqlite")
    only_chidifit(store, cfg)
    clip.save_product_keywords(store, "chidifit", {"words": ["치질", "외치핵", "내치핵"]})
    fake = PagedNaver({
        ("치질", "so:rel"): [mid(1), mid(2), mid(3)], ("치질", "so:dd"): [mid(3), mid(4)],  # 최신순에서 1개 더
        ("외치핵", "so:rel"): [mid(2), mid(5)], ("외치핵", "so:dd"): [mid(1)],               # 새 영상은 5번뿐
        ("내치핵", "so:rel"): [mid(1)], ("내치핵", "so:dd"): [mid(2)],                       # 모두 겹침
    })
    summary = clip.collect_clips(cfg, store, log=lambda m: None, session=fake, delay=0)
    assert [(q["query"], q["nso"].split(",")[0]) for q in fake.searches] == [
        ("치질", "so:rel"), ("치질", "so:dd"), ("외치핵", "so:rel"), ("외치핵", "so:dd"), ("내치핵", "so:rel"), ("내치핵", "so:dd")]
    assert summary.searches == 6 and summary.new == 5
    stats = clip.word_stats(store)
    assert stats["at"] and [(r["word"], r["found"], r["fresh"], r["error"]) for r in stats["products"]["chidifit"]] == [
        ("치질", 4, 4, ""), ("외치핵", 3, 1, ""), ("내치핵", 2, 0, "")]
    f = clip.found_info(store, [clip.post_id(mid(i)) for i in range(1, 6)])
    at = lambda i: (f[clip.post_id(mid(i))]["keyword"], f[clip.post_id(mid(i))]["rank"])
    assert at(4) == ("치질", 4)    # 관련도순 결과 뒤에 최신순에서 더 나온 영상
    assert at(2) == ("외치핵", 1)  # 더 높은 순위로 찾은 검색어로 바뀜
    assert at(1) == ("치질", 1) and at(5) == ("외치핵", 2)
    assert clip.search_sorts("new") == ["new", "rel"] and clip.search_sorts("views") == ["views", "new"]


def test_collect_caps_each_search_and_marks_failed_words(tmp_path, cfg):
    store = Store(tmp_path / "db.sqlite")
    only_chidifit(store, cfg)
    clip.save_product_keywords(store, "chidifit", {"words": ["치질", "외치핵", "내치핵"]})
    clip.save_settings(store, {"per_keyword": 10, "sort": "new"})
    fake = PagedNaver({("치질", "so:dd"): [mid(100 + i) for i in range(12)]},
                      fail={("치질", "so:rel"), ("외치핵", "so:dd"), ("외치핵", "so:rel")})
    summary = clip.collect_clips(cfg, store, log=lambda m: None, session=fake, delay=0)
    assert fake.searches[0]["nso"].startswith("so:dd")  # 최신순을 고르면 최신순 먼저, 그다음 관련도순
    assert summary.searches == 3 and len(summary.errors) == 3
    rows = {r["word"]: r for r in clip.word_stats(store)["products"]["chidifit"]}
    assert rows["치질"]["found"] == 10 and not rows["치질"]["error"]  # 한 번에 10개 · 한쪽만 실패하면 실패 아님
    assert rows["외치핵"]["found"] == 0 and "500" in rows["외치핵"]["error"]
    assert rows["내치핵"]["found"] == 0 and not rows["내치핵"]["error"]


def test_next_collect_time(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    clip.setup(store)
    day = datetime(2026, 12, 19, tzinfo=KST)
    assert clip.next_collect_time(store, day.replace(hour=8)) == day.replace(hour=9)
    at10 = day.replace(hour=10)
    assert clip.next_collect_time(store, at10) == at10  # 9시가 지났는데 아직 안 찾음
    run = store.start_run("clip")
    with store._conn() as c:
        c.execute("UPDATE runs SET started_at=? WHERE id=?", (iso(at10), run))
    assert clip.next_collect_time(store, day.replace(hour=11)) == day.replace(hour=15)
    assert clip.next_collect_time(store, day.replace(hour=16)) == day.replace(hour=16)
    clip.save_settings(store, {"times": "am"})
    assert clip.next_collect_time(store, day.replace(hour=16)) == day.replace(hour=9) + timedelta(days=1)
    clip.save_settings(store, {"times": "off"})
    assert clip.next_collect_time(store, day.replace(hour=16)) is None


def test_purge_drops_old_frames(tmp_path):
    store = Store(tmp_path / "db.sqlite")
    clip.setup(store)
    clip.save_frames(store, MID1, [(1.0, JPEG), (3.0, JPEG)])
    with store._conn() as c:
        c.execute("INSERT INTO clip_watch (media_id, status, started_at, watched_at) VALUES (?, 'done', ?, ?)",
                  (MID1, iso(now_kst() - timedelta(days=40)), iso(now_kst() - timedelta(days=40))))
    assert clip.frame_list(store, MID1) == [{"n": 1, "t": 1.0}, {"n": 2, "t": 3.0}]
    assert clip.purge(store) == 1 and clip.frame_list(store, MID1) == []


# ---------------------------------------------------------------- AI 글 다듬기

def test_clean_comment_and_plain():
    slot = clip_ai.EXPERIENCE_SLOT
    text = clip_ai.clean_comment("영상에서 {{세 번째 신호}} 보고 뜨끔했어요. 저도 그랬거든요. https://x.example/a 진료 먼저 받아 보세요!", "empathy")
    lines = text.split("\n")
    assert "http" not in text and lines[-2] == slot and lines[-1] == "진료 먼저 받아 보세요!"
    assert clip_ai.plain(text).startswith("영상에서 세 번째 신호 보고")
    short = clip_ai.clean_comment(f"{{{{좌욕}}}} 꿀팁이네요\n{slot}", "short")
    assert short == "{{좌욕}} 꿀팁이네요"


# ---------------------------------------------------------------- 화면 · AI 영상 보기

WATCH_JSON = {
    "summary": ["원장이 연고만으로 안 낫는 신호를 설명해요", "피가 멈추지 않을 때 등 다섯 가지", "하나라도 있으면 진료를 받으라고 해요"],
    "subtitles": "many",
    "scenes": [{"n": 1, "text": "연고로 안 끝나는 치질 신호", "note": "원장 정면"}, {"n": 2, "text": "③ 통증이 3일 넘게", "note": "자막 화면"},
               {"n": 9, "text": "없는 장면", "note": ""}],
    "empathy": "영상에서 {{세 번째 신호}} 보고 뜨끔했어요.\n[대표님 경험 한 줄]\n피가 계속 나면 진료 먼저 받아 보세요!",
    "short": "{{통증이 3일 넘게}} 가면 병원 가야겠네요",
    "used": [{"phrase": "세 번째 신호", "scenes": [2, 7]}],
}


def _ai_response(data, inp=3000, out=500):
    usage = SimpleNamespace(input_tokens=inp, output_tokens=out, cache_creation_input_tokens=0, cache_read_input_tokens=0)
    return SimpleNamespace(model=FAKE_MODEL, stop_reason="end_turn", usage=usage,
                           content=[SimpleNamespace(type="text", text="결과입니다\n" + json.dumps(data, ensure_ascii=False))])


class FakeMessages:
    def __init__(self):
        self.response = _ai_response(WATCH_JSON)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.response


@pytest.fixture
def web(tmp_path, monkeypatch):
    import anthropic

    from jisikin.social import SocialPost, social_matcher
    from jisikin.web import AppState, create_app

    msgs = FakeMessages()
    monkeypatch.setattr(anthropic, "Anthropic", lambda *a, **k: SimpleNamespace(beta=SimpleNamespace(messages=msgs)))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    cfg_path = tmp_path / "config.yaml"
    shutil.copyfile(EXAMPLE_CONFIG_PATH, cfg_path)
    state = AppState(cfg_path, tmp_path / "db.sqlite", env_path=tmp_path / ".env", data_dir=tmp_path)
    store = state.store
    for i, mid in enumerate((MID1, MID2, MID3), start=1):
        post = SocialPost(platform="clip", post_id=clip.post_id(mid), url=clip.CLIP_URL.format(mid), title=f"치질 영상 {i}",
                          body=f"치질 영상 {i}\n#치질", author="김원장TV", published_at=now_kst() - timedelta(hours=i),
                          views=100 * i, duration=41, thumbnail="https://phinf.example/t.jpg")
        store.upsert_social(post, "치질")
        clip._remember(store, post.post_id, "chidifit", "치질", i, iso(now_kst()))
    store.classify_social(social_matcher(state.cfg), [clip.post_id(m) for m in (MID1, MID2, MID3)])
    monkeypatch.setattr(clip, "fetch_info", lambda mid, session=None: clip.parse_card(card_json(mid), mid))
    monkeypatch.setattr(clip, "video_frames", lambda info, session=None: [(1.7, JPEG), (5.1, JPEG)])
    return state, create_app(state).test_client(), msgs


def _wait_done(store, mid, secs=5.0):
    end = time.time() + secs
    while time.time() < end:
        row = clip.watch_row(store, mid)
        if row and row["status"] != "watching":
            return row
        time.sleep(0.02)
    raise AssertionError("AI 영상 보기가 끝나지 않았어요")


def test_clip_page_list_and_meta(web):
    state, client, _ = web
    page = client.get("/clip").get_data(as_text=True)
    assert 'href="/clip"' in page and "clip.js" in page
    meta = client.get("/api/clip/meta").get_json()
    chidi = next(p for p in meta["products"] if p["id"] == "chidifit")
    assert chidi["count"] == 3 and chidi["words"] == ["치디핏", "치질"] and meta["ai"] and meta["slot"] == "[대표님 경험 한 줄]"
    assert meta["styles"] == {"empathy": "공감 + 경험", "short": "짧게"} and meta["settings"]["days"] == 7
    items = client.get("/api/clip/list?product=chidifit&sort=rel").get_json()["items"]
    assert [x["media_id"] for x in items] == [MID1, MID2, MID3] and items[0]["watch"] is None
    assert "'치질' 검색 " in items[0]["reason"] and "위" in items[0]["reason"]
    by_views = client.get("/api/clip/list?product=chidifit&sort=views").get_json()["items"]
    assert by_views[0]["media_id"] == MID3
    # 왼쪽 메뉴 숫자 (/api/meta)
    assert sum(p["total"] for p in client.get("/api/meta").get_json()["social"]["counts"]["clip"].values()) == 3
    assert client.get("/api/clip/item/not-an-id").status_code == 404


def test_clip_links_for_new_and_previously_saved_videos(web):
    state, client, _ = web
    expected = "https://m.naver.com/shorts/?seedMediaId={}&serviceType=CLIP"
    old = "https://clip.naver.com/contents?serviceType=CLIP&seedMediaId={}&seedMediaType=SHORT_FORM"
    # 배포 전 저장된 할 일과 완료 영상은 다시 수집하지 않아도 새 주소로 열려야 한다.
    with state.store._conn() as c:
        for mid in (MID1, MID2):
            c.execute("UPDATE social_posts SET url=? WHERE post_id=?", (old.format(mid), clip.post_id(mid)))
    state.store.set_social_status(clip.post_id(MID2), "answered", by="kim")
    data = client.get("/api/clip/list?product=chidifit").get_json()
    assert {row["media_id"]: row["url"] for row in data["items"]} == {
        MID1: expected.format(MID1), MID3: expected.format(MID3),
    }
    assert data["done"][0]["url"] == expected.format(MID2)
    assert client.get(f"/api/clip/item/{MID1}").get_json()["item"]["url"] == expected.format(MID1)
    assert state.store.get_social(clip.post_id(MID3))["url"] == expected.format(MID3)


def test_watch_rewrite_and_done_flow(web):
    state, client, msgs = web
    store = state.store
    r = client.post(f"/api/clip/item/{MID1}/watch", json={}, headers=H).get_json()
    assert r["started"]
    row = _wait_done(store, MID1)
    assert row["status"] == "done" and row["mode"] == "video" and row["frames"] == 2 and row["cost"] > 0
    # Claude 에게 장면 사진 2장을 시간과 함께 보냄
    content = msgs.calls[-1]["messages"][0]["content"]
    assert [b["type"] for b in content].count("image") == 2 and any(b.get("text") == "장면 2 (0:05)" for b in content)
    item = client.get(f"/api/clip/item/{MID1}").get_json()
    w = item["watch"]
    assert w["summary"][0].startswith("원장이") and w["frame_list"] == [{"n": 1, "t": 1.7}, {"n": 2, "t": 5.1}]
    assert [s["n"] for s in w["scenes"]] == [1, 2] and w["used"] == [{"phrase": "세 번째 신호", "scenes": [2]}]
    assert "[대표님 경험 한 줄]" in w["comments"]["empathy"] and item["item"]["title"] == "치질 연고 바르는 법"
    assert store.get_social(clip.post_id(MID1))["draft"].startswith("영상에서 세 번째 신호")  # 파란 표시 뺀 글
    # 한 번 본 영상은 다시 안 봄 (다시 보기를 눌러야)
    assert not client.post(f"/api/clip/item/{MID1}/watch", json={}, headers=H).get_json()["started"]
    frame = client.get(f"/api/clip/item/{MID1}/frame/2.jpg")
    assert frame.status_code == 200 and frame.mimetype == "image/jpeg" and frame.data == JPEG
    assert client.get(f"/api/clip/item/{MID1}/frame/9.jpg").status_code == 404
    # 들은 말로 다시 쓰기 (영상은 다시 안 봄 → 사진 없이 글만)
    msgs.response = _ai_response({"summary": ["바뀐 정리"], "empathy": "{{물이 뜨거우면}} 붓는다니 몰랐어요\n좌욕 조심해야겠어요",
                                  "short": "{{물 온도}} 꿀팁", "used": [{"phrase": "물이 뜨거우면", "scenes": [1]}]}, 800, 200)
    w2 = client.post(f"/api/clip/item/{MID1}/rewrite", json={"heard": "물이 너무 뜨거우면 붓는대요", "current": "지금 글"},
                     headers=H).get_json()["watch"]
    sent = msgs.calls[-1]["messages"][0]["content"]
    assert isinstance(sent, str) and "물이 너무 뜨거우면 붓는대요" in sent and "지금 글" in sent
    assert w2["heard"] == "물이 너무 뜨거우면 붓는대요" and w2["rewrites"] == 1
    assert w2["summary"][0].startswith("원장이")  # 고칠 내용이 없으면 정리는 그대로
    assert w2["comments"]["empathy"].split("\n")[1] == "[대표님 경험 한 줄]"
    # 직원이 고친 초안 저장
    assert client.post(f"/api/clip/item/{MID1}/draft", json={"style": "short", "text": "{{물 온도}} 고친 글"}, headers=H).status_code == 200
    assert clip.watch_row(store, MID1)["comments"]["short"] == "{{물 온도}} 고친 글"
    assert client.post(f"/api/clip/item/{MID1}/draft", json={"style": "x", "text": "a"}, headers=H).status_code == 400
    # 댓글 달았어요 → [답변 예시] 네이버 클립 댓글 후보
    client.post(f"/api/clip/item/{MID1}/status", json={"status": "answered", "final": "물 온도 조심해야겠네요 저도 좌욕해요"}, headers=H)
    assert store.get_social(clip.post_id(MID1))["status"] == "answered"
    ex = store.list_examples("chidifit")
    assert ex[0]["channel"] == "clip_comment" and ex[0]["answer"] == "물 온도 조심해야겠네요 저도 좌욕해요"
    lst = client.get("/api/clip/list?product=chidifit").get_json()
    assert MID1 not in [x["media_id"] for x in lst["items"]] and lst["done"][0]["media_id"] == MID1
    # 이번 달 비용: 영상 보기 1번 + 다시 쓰기 1번
    month = client.get("/api/clip/meta").get_json()["month"]
    assert month["watched"] == 1 and month["rewrites"] == 1 and month["cost"] > month["watch_cost"] > 0


def test_watch_without_video_uses_cover_image(web, monkeypatch):
    state, client, msgs = web

    def no_video(info, session=None):
        raise clip.ClipError("영상 파일을 받지 못했어요 (403)")

    monkeypatch.setattr(clip, "video_frames", no_video)
    monkeypatch.setattr(clip, "fetch_image", lambda url, session=None: JPEG)
    msgs.response = _ai_response({"summary": ["제목으로 본 내용"], "subtitles": "many", "scenes": [{"n": 1, "text": "x"}],
                                  "empathy": "{{좌욕}} 이야기 좋네요\n도움 됐어요", "short": "좋아요", "used": []})
    assert state.clip_watcher.start(MID2, by="kim", wait=True)
    row = clip.watch_row(state.store, MID2)
    assert row["mode"] == "thumb" and row["frames"] == 0 and row["subtitles"] == "none" and row["scenes"] == []
    assert "403" in row["error"] and msgs.calls[-1]["system"][0]["text"].count("영상 파일을 못 가져와서") == 1
    assert client.get(f"/api/clip/item/{MID2}").get_json()["watch"]["frame_list"] == []


def test_watch_failure_and_no_key(web, monkeypatch):
    state, client, msgs = web
    msgs.response = SimpleNamespace(model=FAKE_MODEL, stop_reason="end_turn", usage=None,
                                    content=[SimpleNamespace(type="text", text="JSON 이 아님")])
    state.clip_watcher.start(MID3, wait=True)
    w = client.get(f"/api/clip/item/{MID3}/watch").get_json()["watch"]
    assert w["status"] == "failed" and "AI 답을 읽지 못했어요" in w["error"]
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    r = client.post(f"/api/clip/item/{MID3}/watch", json={"force": True}, headers=H)
    assert r.status_code == 400 and "API 키" in r.get_json()["error"]


def test_prewatch_watches_top_clips(web):
    state, client, msgs = web
    clip.save_settings(state.store, {"watch": "open"})
    assert state.clip_watcher.prewatch(wait=True) == 0  # 열 때만 보기
    clip.save_settings(state.store, {"watch": "pre", "pre_daily": 10})
    assert state.clip_watcher.prewatch(wait=True) == 3
    rows = clip.watch_rows(state.store, [MID1, MID2, MID3])
    assert all(r["status"] == "done" for r in rows.values()) and len(msgs.calls) == 3
    assert state.clip_watcher.prewatch(wait=True) == 0  # 다 봤음


def test_settings_and_keywords_api(web):
    state, client, _ = web
    d = client.get("/api/clip/settings").get_json()
    chidi = next(p for p in d["products"] if p["id"] == "chidifit")
    assert chidi["use_youtube"] and chidi["youtube"] == ["치디핏", "치질"] and d["options"]["pre_daily"] == [10, 20, 30]
    assert d["search_sorts"] == ["관련도순", "최신순"] and d["word_stats"] == {"at": None, "products": {}}
    store = state.store
    store.kv_set(clip.WORD_STATS_KEY, {"at": "2026-12-19T15:00:00+09:00",
                                       "products": {"chidifit": [{"word": "치질", "found": 30, "fresh": 30, "error": ""}]}})
    assert client.get("/api/clip/settings").get_json()["word_stats"]["products"]["chidifit"][0]["found"] == 30
    # [설정] 수집 기록에 '네이버 클립'으로 보임 ('새 질문'이 아니라)
    run = store.start_run("clip")
    store.finish_run(run, queries=2, fetched=3, new_total=3, new_relevant=3, errors=[])
    assert "<td>네이버 클립</td>" in client.get("/settings").get_data(as_text=True)
    d = client.post("/api/clip/keywords", json={"product": "chidifit", "words": ["치질 연고", "좌욕"], "exclude": ["협찬"]}, headers=H).get_json()
    chidi = next(p for p in d["products"] if p["id"] == "chidifit")
    assert chidi["words"] == ["치질 연고", "좌욕"] and chidi["exclude"] == ["협찬"]
    assert client.post("/api/clip/keywords", json={"product": "nope", "words": []}, headers=H).status_code == 404
    assert client.post("/api/clip/keywords", json={"product": "chidifit", "words": "치질"}, headers=H).status_code == 400
    d = client.post("/api/clip/settings", json={"times": "4x", "watch": "pre", "pre_daily": 30}, headers=H).get_json()
    assert d["settings"]["times"] == "4x" and d["settings"]["pre_daily"] == 30
    assert client.post("/api/clip/settings", json={"times": "4x"}).status_code in (400, 403)  # X-Jisikin 머리 없음
    # 클립 댓글 지시문은 [답변 예시]에서 저장 (설정 파일 제품에도)
    ok = client.post("/api/prompts", json={"product": "chidifit", "channel": "clip_comment", "text": "자막 한 줄을 짚기"}, headers=H)
    assert ok.status_code == 200 and ok.get_json()["prompts"]["clip_comment"]["text"] == "자막 한 줄을 짚기"
    system = clip_ai.system_prompt(state.cfg, state.store, clip_web._find(state, "chidifit"), clip_ai.WATCH_OUT)
    assert "자막 한 줄을 짚기" in system and "치디핏" in system


def test_collect_api_needs_words(web, monkeypatch):
    state, client, _ = web
    started = []
    monkeypatch.setattr(state, "trigger", lambda kind: started.append(kind) or True)
    assert client.post("/api/clip/collect", json={}, headers=H).get_json()["started"] and started == ["clip"]
    monkeypatch.setattr(state, "clip_has_words", lambda: False)
    assert client.post("/api/clip/collect", json={}, headers=H).status_code == 400
