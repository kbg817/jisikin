import shutil
from datetime import timedelta

import pytest

from jisikin.config import EXAMPLE_CONFIG_PATH
from jisikin.naver import NaverError
from jisikin.social import YT_COMMENTS_URL, SocialError, SocialPost, YouTubeClient
from jisikin.storage import Store, iso, now_kst
from jisikin.tracker import (
    ERROR,
    GONE,
    MISSING,
    NO_TEXT,
    NOT_OPEN,
    VISIBLE,
    UnreadableKin,
    check_answers,
    check_kin_page,
    check_youtube,
    explain_unreadable,
    same_text,
    search_phrase,
    text_found,
)
from jisikin.web import AppState, create_app

MINE = "모공각화증은 보습이 가장 중요해요. 샤워 후 3분 안에 보습제를 발라 주세요!\n저는 닥사렌 판매자인데, 요소 성분 크림도 도움이 됩니다."
H = {"X-Jisikin": "1"}


def test_text_matching_tolerates_small_edits():
    edited = "모공각화증은 보습이 제일 중요해요 ㅎㅎ 샤워 후 3분 안에 보습제를 발라 주세요~ 저는 닥사렌 판매자인데 요소 성분 크림도 도움이 됩니다"
    assert same_text(MINE, edited)
    assert text_found(MINE, "<div>" + MINE.replace("\n", " ") + "</div>")
    assert not same_text(MINE, "건선에는 햇빛이 좋아요. 병원 가보세요.")
    assert not text_found("", "아무 글")
    assert search_phrase(MINE).startswith("저는 닥사렌 판매자인데")


def kin_page(answers, extra=""):
    items = "".join(
        f'<div class="answer-content__item">{"<span>질문자 채택</span>" if adopted else ""}<div>{text}</div></div>'
        for text, adopted in answers
    )
    return f"<html><body><div class='c-heading'>질문</div>{extra}<div>{items}</div></body></html>"


def test_check_kin_page():
    assert check_kin_page(kin_page([("다른 답변입니다 병원에 가보세요", False), (MINE, True)]), MINE) == (VISIBLE, True)
    assert check_kin_page(kin_page([(MINE, False)]), MINE) == (VISIBLE, False)
    assert check_kin_page(kin_page([("다른 사람 답변만 남았어요 병원에 가보세요", False)]), MINE) == (MISSING, None)
    assert check_kin_page("<html><body>삭제되었거나 존재하지 않는 질문입니다.</body></html>", MINE)[0] == GONE
    # 답변 칸도 답변 수도 못 읽으면 '안 보임'으로 단정하지 않음
    assert check_kin_page("<html><body><div id='app'></div></body></html>", MINE)[0] == ERROR


class FakeNaver:
    def __init__(self, pages):
        self.pages = pages

    def _get_html(self, url):
        page = self.pages[url]
        if isinstance(page, Exception):
            raise page
        return page


class FakeYouTube:
    def __init__(self, comments, search=None, error=None):
        self.comments, self.search, self.error = comments, search or [], error
        self.calls = []

    def top_comments(self, vid, search=""):
        self.calls.append((vid, search))
        if self.error:
            raise self.error
        return self.search if search else self.comments.get(vid, [])


def _cm(text, likes=0):
    return {"text": text, "author": "누군가", "likes": likes, "replies": 0}


@pytest.fixture
def store_with_work(tmp_path):
    from jisikin.naver import RawQuestion

    store = Store(tmp_path / "db.sqlite")
    for doc in ("1", "2", "3"):
        store.upsert_raw(RawQuestion(doc_id=doc, url=f"https://kin/{doc}", title=f"질문 {doc}"), "모공각화증")
    for pid in ("yt:a", "yt:b", "yt:c", "th:x"):
        store.upsert_social(SocialPost(platform=pid[:2] == "yt" and "youtube" or "threads", post_id=pid,
                                       url=f"https://y/{pid}", title=pid), "q")
    for doc in ("1", "2", "3"):
        store.set_status(doc, "answered", by="kim")
    for pid in ("yt:a", "yt:b", "yt:c", "th:x"):
        store.set_social_status(pid, "answered", by="lee")
    for item in ("1", "2"):
        store.save_draft_edit(item, MINE)
    for item in ("yt:a", "yt:b", "yt:c", "th:x"):
        store.save_social_draft_edit(item, MINE)
    return store


def test_check_answers(store_with_work, tmp_path):
    store = store_with_work
    shutil.copyfile(EXAMPLE_CONFIG_PATH, tmp_path / "config.yaml")
    from jisikin.config import load_config

    cfg = load_config(tmp_path / "config.yaml")
    naver = FakeNaver({"https://kin/1": kin_page([(MINE, True)]), "https://kin/2": kin_page([("다른 답변 병원에 가보세요", False)])})
    yt = FakeYouTube(
        {"a": [_cm("첫 댓글 좋아요 영상"), _cm(MINE, likes=7)], "b": [_cm("다른 댓글이에요 반가워요")] * 100},
        search=[_cm(MINE, likes=1)],
    )
    yt.comments["c"] = []  # 영상 c: 검색으로도 없음 → 아래에서 오류로 바꿔 봄
    s = check_answers(cfg, store, naver=naver, youtube=yt, log=lambda m: None)
    checks = store.latest_answer_checks()
    assert checks["1"]["state"] == VISIBLE and checks["1"]["adopted"] == 1
    assert checks["2"]["state"] == MISSING
    assert checks["3"]["state"] == NO_TEXT  # 저장된 답변 내용이 없음
    assert (checks["yt:a"]["state"], checks["yt:a"]["rank"], checks["yt:a"]["likes"]) == (VISIBLE, 2, 7)
    assert checks["yt:b"]["state"] == VISIBLE and checks["yt:b"]["rank"] is None and "100위 밖" in checks["yt:b"]["note"]
    assert "th:x" not in checks  # 쓰레드는 확인하지 않음
    assert s.checked == 5 and s.visible == 4 and s.missing == 1

    # 다음 날: 영상이 지워지고 댓글이 막히면
    yt2 = FakeYouTube({}, error=SocialError("x", reason="commentsDisabled"))
    naver2 = FakeNaver({"https://kin/1": NaverError("응답 오류 404"), "https://kin/2": NaverError("연결 실패")})
    s2 = check_answers(cfg, store, naver=naver2, youtube=yt2, log=lambda m: None)
    checks = store.latest_answer_checks()
    assert checks["1"]["state"] == GONE and checks["1"]["prev_state"] == VISIBLE
    assert checks["2"]["state"] == MISSING  # 확인 실패는 기록하지 않고 이전 결과 유지
    assert checks["yt:a"]["state"] == "comments_off"
    assert checks["yt:a"]["visible_days"] == 1
    assert len(s2.errors) == 1


def test_youtube_quota_stops_remaining(store_with_work, example_cfg):
    yt = FakeYouTube({}, error=SocialError("할당량", fatal=True))
    s = check_answers(example_cfg, store_with_work, naver=FakeNaver({"https://kin/1": kin_page([(MINE, False)]),
                                                                       "https://kin/2": kin_page([(MINE, False)])}),
                      youtube=yt, log=lambda m: None)
    assert len(yt.calls) == 1 and s.skipped >= 2
    assert store_with_work.recent_runs(1, mode="track")[0]["fetched"] == s.checked


QUESTION = "<title>아기 이름 봐주세요 : 지식iN</title><div class='c-heading'>아기 이름 봐주세요</div>"


def test_explain_unreadable_kin_page():
    """답변을 못 읽은 페이지: 삭제·답변 없음·로그인·차단을 가려낸다."""
    title = "아기 이름 봐주세요"
    # 경고창만 뜨는 삭제 화면, 신고로 가려진 화면 → 확실히 삭제
    assert explain_unreadable("<script>alert('삭제되었거나 존재하지 않는 질문입니다.');history.back();</script>", title) == {"state": GONE}
    assert explain_unreadable("<body>신고에 의해 게시가 중단된 글입니다.</body>", title) == {"state": GONE}

    def why(html, title=title):
        with pytest.raises(UnreadableKin) as e:
            explain_unreadable(html, title)
        return e.value

    assert why(f"<body>{QUESTION}</body>").guess["state"] == MISSING  # 질문은 있는데 답변이 하나도 없음
    assert why(f"<body>{QUESTION}<p>지난번 질문은 삭제된 것 같아요</p></body>").guess["state"] == MISSING  # 본문의 '삭제된' 에 속지 않음
    assert why("<title>지식iN</title><body>홈</body>").guess == {"state": GONE, "note": NOT_OPEN}
    # 짐작하지 않는 경우: 로그인·차단·제목을 모름
    assert "로그인" in str(why("<body>로그인이 필요한 서비스입니다</body>")) and why("<body>성인 인증이 필요합니다</body>").guess is None
    assert "막아" in str(why("<body>비정상적인 접근이 감지되었습니다</body>")) and why("<body>자동입력 방지 문자</body>").guess is None
    assert why("<title>지식iN</title>", "(제목 확인 중)").guess is None


def _kin_store(tmp_path, n):
    from jisikin.naver import RawQuestion

    store = Store(tmp_path / "kin.sqlite")
    for i in range(n):
        store.upsert_raw(RawQuestion(doc_id=str(i), url=f"https://kin/{i}", title="아기 이름 봐주세요"), "작명")
        store.set_status(str(i), "answered", by="kim")
        store.save_draft_edit(str(i), MINE)
    return store


def test_unreadable_questions_settled_when_others_are_fine(tmp_path, example_cfg):
    store = _kin_store(tmp_path, 12)
    pages = {f"https://kin/{i}": kin_page([(MINE, False)]) for i in range(12)}
    pages["https://kin/0"] = f"<body>{QUESTION}</body>"
    pages["https://kin/1"] = "<title>지식iN</title>"
    s = check_answers(example_cfg, store, naver=FakeNaver(pages), log=lambda m: None)
    checks = store.latest_answer_checks()
    assert checks["0"]["state"] == MISSING and checks["1"]["state"] == GONE and checks["1"]["note"] == NOT_OPEN
    assert not s.errors and s.visible == 10 and s.checked == 12

    # 두 번째에는 제대로 열리면 그 결과를 쓴다
    class Flaky(FakeNaver):
        def _get_html(self, url):
            page = super()._get_html(url)
            if url == "https://kin/0":
                self.pages[url] = kin_page([(MINE, False)])
            return page

    check_answers(example_cfg, store, naver=Flaky(pages), log=lambda m: None)
    assert store.latest_answer_checks()["0"]["state"] == VISIBLE


def test_many_unreadable_questions_mean_page_changed(tmp_path, example_cfg):
    """못 읽은 질문이 많으면 네이버 화면이 바뀐 것일 수 있으니 '안 보임'으로 적지 않는다."""
    store = _kin_store(tmp_path, 6)
    pages = {f"https://kin/{i}": f"<body>{QUESTION}</body>" if i < 3 else kin_page([(MINE, False)]) for i in range(6)}
    s = check_answers(example_cfg, store, naver=FakeNaver(pages), log=lambda m: None)
    checks = store.latest_answer_checks()
    assert set(checks) == {"3", "4", "5"} and len(s.errors) == 3 and "받은 화면" in s.errors[0]


class FakeYouTubeApi:
    """유튜브 서버 흉내: 인기순·검색·최신순 요청마다 다른 답(댓글 목록 또는 오류 이유)을 준다."""

    def __init__(self, relevance=None, search=None, newest=None, stats=None):
        self.answers = {"relevance": relevance, "search": search}
        self.newest, self.stats, self.asked = newest or [[]], stats, []

    def get(self, url, params=None, timeout=0):
        if url != YT_COMMENTS_URL:
            self.asked.append("stats")
            return _Res(200, {"items": [] if self.stats is None else [{"id": "v", "statistics": self.stats}]})
        kind = "newest" if params["order"] == "time" else "search" if params.get("searchTerms") else "relevance"
        self.asked.append(kind)
        page = int(params.get("pageToken") or 0)
        answer = self.newest if isinstance(self.newest, str) else self.newest[page] if kind == "newest" else self.answers[kind]
        if isinstance(answer, str) or answer is None:
            code = 403 if answer in ("forbidden", "commentsDisabled") else 400
            return _Res(code, {"error": {"code": code, "message": "failed <code>commentThread</code>", "errors": [{"reason": answer or "processingFailure"}]}})
        body = {"items": [{"snippet": {"topLevelComment": {"snippet": {"textOriginal": t, "publishedAt": iso(at), "likeCount": 2}}}} for t, at in answer]}
        if kind == "newest" and page + 1 < len(self.newest):
            body["nextPageToken"] = str(page + 1)
        return _Res(200, body)


class _Res:
    def __init__(self, status, data):
        self.status_code, self._data, self.reason = status, data, "ERR"

    def json(self):
        return self._data


def _check(api, done_days=3):
    item = {"item_id": "yt:v", "draft": MINE, "status_changed_at": iso(now_kst() - timedelta(days=done_days))}
    return check_youtube(YouTubeClient("k", session=api), item)


def _others(days, n=100):
    return [("다른 사람 댓글이에요 반가워요", now_kst() - timedelta(days=days))] * n


def test_youtube_falls_back_to_newest_comments():
    """유튜브가 인기순·검색 요청에 오류를 보내는 영상도 최신순으로 훑어 확인한다."""
    mine = [(MINE, now_kst() - timedelta(days=3))]
    # 인기순이 오류 → 최신순 둘째 쪽에서 찾음
    api = FakeYouTubeApi(newest=[_others(1), _others(2) + mine])
    res = _check(api)
    assert res["state"] == VISIBLE and "rank" not in res and res["likes"] == 2 and "순위" in res["note"]
    assert api.asked == ["relevance", "newest", "newest"]
    # 인기순은 되는데 검색이 오류 → 100위 밖
    api = FakeYouTubeApi(relevance=_others(1), newest=[mine])
    assert _check(api) == {"state": VISIBLE, "likes": 2, "replies": None, "note": "인기 댓글 100위 밖"}
    # 끝까지 봤는데 없음 / 내가 단 무렵보다 옛날까지 봤는데 없음 (뒤쪽은 더 안 봄)
    assert _check(FakeYouTubeApi(newest=[_others(1)]))["state"] == MISSING
    api = FakeYouTubeApi(newest=[_others(1), _others(30), _others(40)])
    assert _check(api)["state"] == MISSING and api.asked.count("newest") == 2


def test_youtube_check_does_not_guess():
    """다 못 봤거나 유튜브가 댓글을 안 주면 '안 보임'이라고 하지 않는다."""
    api = FakeYouTubeApi(newest=[_others(1)] * 30)
    with pytest.raises(SocialError, match="1,000개") as e:
        _check(api)
    assert not e.value.fatal and api.asked.count("newest") == 10
    # 최신순도 오류: 영상이 없으면 삭제, 댓글 수가 없으면 댓글 막힘, 아니면 확인 실패
    assert _check(FakeYouTubeApi(newest="processingFailure"))["state"] == GONE
    assert _check(FakeYouTubeApi(newest="processingFailure", stats={"viewCount": "5"}))["state"] == "comments_off"
    with pytest.raises(SocialError, match="보내주지 않아") as e:
        _check(FakeYouTubeApi(newest="processingFailure", stats={"commentCount": "7"}))
    assert not e.value.fatal and "<" not in str(e.value)
    # 이미 답이 나온 오류는 더 묻지 않는다
    api = FakeYouTubeApi(relevance="commentsDisabled")
    assert _check(api)["state"] == "comments_off" and api.asked == ["relevance"]


def test_one_hidden_video_does_not_stop_the_rest():
    """영상 하나의 댓글을 못 보는 것(forbidden)은 키 문제가 아니라서, 나머지 영상 확인을 멈추지 않는다."""
    with pytest.raises(SocialError) as e:
        _check(FakeYouTubeApi(relevance="forbidden", newest="forbidden", stats={"commentCount": "7"}))
    assert not e.value.fatal
    # 키·할당량 문제는 바로 멈춘다
    api = FakeYouTubeApi(relevance="quotaExceeded")
    with pytest.raises(SocialError) as e:
        _check(api)
    assert e.value.fatal and api.asked == ["relevance"]


def _brand_store(tmp_path, done):
    store = Store(tmp_path / "brand.sqlite")
    store.upsert_social(SocialPost(platform="youtube", post_id="yt:v", url="https://y/v", title="재회 타로"), "q")
    with store._conn() as c:
        c.execute("UPDATE social_posts SET product='sinui' WHERE post_id='yt:v'")
    store.set_social_status("yt:v", "answered", by="kim")
    with store._conn() as c:
        c.execute("UPDATE social_posts SET status_changed_at=? WHERE post_id='yt:v'", (iso(done),))
    return store


def test_comment_without_saved_text_is_found_by_brand(tmp_path, example_cfg):
    """내용을 저장하지 않은 유튜브 댓글: 제품 이름 + 올린 시각으로 찾고, 찾은 내용으로 다음부터 확인한다."""
    done = now_kst() - timedelta(days=10)
    ours = "저도 비슷했는데 신의소리에서 상담받고 마음이 편해졌어요"
    comments = [("신의 소리 같은 리딩이네요 소름", done - timedelta(days=30)), ("신의소리 최고라는 다른 사람 댓글", done + timedelta(hours=20)),
                (ours, done - timedelta(minutes=4)), ("영상 잘 봤어요 감사합니다", done)]
    store = _brand_store(tmp_path, done)
    run = lambda api: check_answers(example_cfg, store, naver=FakeNaver({}), youtube=YouTubeClient("k", session=api), log=lambda m: None)  # noqa: E731
    run(FakeYouTubeApi(search=comments, relevance=comments))
    got = store.latest_answer_checks()["yt:v"]
    assert (got["state"], got["rank"]) == (VISIBLE, 3) and "신의소리" in got["note"]
    assert store.get_social("yt:v")["draft"] == ours
    # 다음 확인에서 그 댓글이 사라지면 이제는 '안 보임'
    run(FakeYouTubeApi(relevance=comments[:1] + comments[3:]))
    assert store.latest_answer_checks()["yt:v"]["state"] == MISSING


def test_brand_search_falls_back_and_does_not_guess(tmp_path, example_cfg):
    done = now_kst() - timedelta(days=10)
    store = _brand_store(tmp_path, done)
    run = lambda api: check_answers(example_cfg, store, naver=FakeNaver({}), youtube=YouTubeClient("k", session=api), log=lambda m: None)  # noqa: E731
    # 그 말이 없거나 다른 때 쓴 댓글뿐이면 '안 보임'이 아니라 '확인 불가'
    others = [("신의 소리 같아요 소름", done - timedelta(days=9)), ("영상 잘 봤어요", done)]
    s = run(FakeYouTubeApi(search=others, newest=[others]))
    got = store.latest_answer_checks()["yt:v"]
    assert got["state"] == NO_TEXT and "못 찾았어요" in got["note"] and not s.missing and not store.get_social("yt:v")["draft"]
    # 일주일 안에는 다시 묻지 않는다
    api = FakeYouTubeApi()
    run(api)
    assert api.asked == []
    # 일주일 뒤: 검색이 오류여도 최신 댓글을 훑어서 찾는다
    with store._conn() as c:
        c.execute("UPDATE answer_checks SET checked_at=?", (iso(now_kst() - timedelta(days=8)),))
    run(FakeYouTubeApi(newest=[_others(1), [("신의 소리에서 상담받았어요", done)]]))
    got = store.latest_answer_checks()["yt:v"]
    assert got["state"] == VISIBLE and store.get_social("yt:v")["draft"] == "신의 소리에서 상담받았어요"


def _answer(text, date="", up="", comment="", nick="답변자"):
    """2026-12 지식iN 답변 칸 모양 (본문 · 작성일 · UP 버튼 · 아래 댓글)."""
    return (f'<div class="answer-content__item"><div class="c-userinfo">{nick}님의 답변</div><div class="_endContentsText">{text}</div>'
            f'<span class="c-userinfo-answer__date">{date}</span><div><button class="endButton endButton--up _vote">UP {up}</button></div>'
            f'<div class="c-opinion _commentListArea">{comment}</div></div>')


def _kin_brand_store(tmp_path, n, done):
    from jisikin.naver import RawQuestion

    store = Store(tmp_path / "kb.sqlite")
    for i in range(n):
        store.upsert_raw(RawQuestion(doc_id=str(i), url=f"https://kin/{i}", title="재회 타로 봐주세요"), "재회")
        store.set_status(str(i), "answered", by="kim")
    with store._conn() as c:
        c.execute("UPDATE questions SET product='sinui', status_changed_at=?", (iso(done),))
    return store


def test_kin_answer_without_saved_text_is_found_by_brand(tmp_path, example_cfg):
    """내용을 저장하지 않은 지식iN 답변: 제품 이름이 든 답변 칸을 찾아 본문만 저장하고, 다음부터 그 내용으로 확인한다."""
    done = now_kst() - timedelta(days=10)
    day = lambda d: f"{d.year}.{d.month:02d}.{d.day:02d}."  # noqa: E731
    page = lambda *a: "<html><body><div class='c-heading'>신의소리 어떤가요 재회 타로 봐주세요</div>" + "".join(a) + "</body></html>"  # noqa: E731
    other = _answer("다른 업체 답변이에요. 저희 상담소로 오세요.", up="5", comment="저는 신의소리가 낫던데요")
    ours = _answer("<p>많이 힘드셨겠어요.</p><p>저는 <b>신의소리</b>에서 상담받고<br>마음이 편해졌어요.</p>", day(done), up="2")
    pages = {
        "https://kin/0": page(other, ours),                                                    # 찾음 (2번째)
        "https://kin/1": page(other),                                                          # 질문·댓글에만 있음 → 확인 불가
        "https://kin/2": page(_answer("신의 소리를 들으려면 기도하세요", day(done - timedelta(days=200)))),  # 남이 띄어 쓴 말
        "https://kin/3": page(_answer("신의 소리에서 상담받았어요", day(done))),                  # 띄어 썼지만 날짜가 맞음
        "https://kin/4": page(_answer("신의소리 예전 답변입니다 참고하세요", day(done - timedelta(days=300))), ours),  # 둘 중 가까운 것
        "https://kin/5": page(_answer("마음 정리에 도움이 되실 거예요", nick="신의소리")),            # 계정 이름이 신의소리
        "https://kin/6": "<html><body>삭제되었거나 존재하지 않는 질문입니다.</body></html>",
        "https://kin/7": page("<div class='answerCount'>0</div>"),
    }
    store = _kin_brand_store(tmp_path, 8, done)
    s = check_answers(example_cfg, store, naver=FakeNaver(pages), log=lambda m: None)
    c = store.latest_answer_checks()
    assert [c[str(i)]["state"] for i in range(8)] == [VISIBLE, NO_TEXT, NO_TEXT, VISIBLE, VISIBLE, VISIBLE, GONE, MISSING]
    assert (c["0"]["rank"], c["0"]["total"], c["0"]["likes"], c["0"]["top_likes"]) == (2, 2, 2, 5) and "신의소리" in c["0"]["note"]
    assert store.get("0")["draft"] == "많이 힘드셨겠어요.\n저는 신의소리에서 상담받고\n마음이 편해졌어요."
    assert c["4"]["rank"] == 2 and "2개" in c["4"]["note"]
    assert "못 찾았어요" in c["1"]["note"] and not store.get("1")["draft"] and not s.errors

    # 다음 확인: 찾은 답변이 지워지면 '안 보임', 못 찾은 질문은 일주일 안에는 다시 열지 않음
    asked = []

    class Counting(FakeNaver):
        def _get_html(self, url):
            asked.append(url)
            return super()._get_html(url)

    check_answers(example_cfg, store, naver=Counting({**pages, "https://kin/0": page(other)}), log=lambda m: None)
    assert store.latest_answer_checks()["0"]["state"] == MISSING
    assert "https://kin/1" not in asked and "https://kin/2" not in asked


def test_unreadable_kin_page_without_text_is_not_called_missing(tmp_path, example_cfg):
    """내용 없는 질문을 처음에 못 읽었다가 다시 열려도, 제품 이름으로 찾는 규칙을 그대로 쓴다."""
    store = _kin_brand_store(tmp_path, 7, now_kst() - timedelta(days=10))
    good = "<html><body>" + _answer("신의소리에서 상담받아 보세요 도움이 됐어요") + "</body></html>"
    other = "<html><body>" + _answer("다른 업체 답변이에요 상담소로 오세요") + "</body></html>"

    class Flaky(FakeNaver):
        def _get_html(self, url):
            page = super()._get_html(url)
            if url == "https://kin/0":
                self.pages[url] = other
            return page

    pages = {f"https://kin/{i}": good for i in range(7)} | {"https://kin/0": "<title>지식iN</title>"}
    s = check_answers(example_cfg, store, naver=Flaky(pages), log=lambda m: None)
    assert store.latest_answer_checks()["0"]["state"] == NO_TEXT and s.visible == 6 and not s.errors


def test_next_track_time(tmp_path):
    shutil.copyfile(EXAMPLE_CONFIG_PATH, tmp_path / "config.yaml")
    state = AppState(tmp_path / "config.yaml", tmp_path / "db.sqlite", env_path=tmp_path / ".env")
    now = now_kst().replace(hour=5, minute=0, second=0, microsecond=0)
    assert state.next_track_time(now) == now.replace(hour=6)
    later = now.replace(hour=9)
    assert state.next_track_time(later) == later  # 6시가 지났는데 오늘 아직 안 함 → 지금
    run = state.store.start_run("track")
    with state.store._conn() as c:  # 오늘 7시에 확인했다고 치면 다음은 내일 6시
        c.execute("UPDATE runs SET started_at=? WHERE id=?", (iso(now.replace(hour=7)), run))
    assert state.next_track_time(later) == now.replace(hour=6) + timedelta(days=1)
    state.cfg.settings.track_check_hour = -1
    assert state.next_track_time(later) is None


def test_results_api(store_with_work, tmp_path):
    shutil.copyfile(EXAMPLE_CONFIG_PATH, tmp_path / "config.yaml")
    state = AppState(tmp_path / "config.yaml", tmp_path / "db.sqlite", env_path=tmp_path / ".env")
    state.store.add_answer_check("yt:a", VISIBLE, rank=3, likes=5)
    state.run_track = lambda: None  # 테스트에서 실제 확인(네트워크)은 하지 않음
    client = create_app(state).test_client()
    items = {i["item_id"]: i for i in client.get("/api/results").get_json()["items"]}
    assert set(items) == {"1", "2", "3", "yt:a", "yt:b", "yt:c", "th:x"}
    assert items["yt:a"]["check"]["rank"] == 3 and items["1"]["check"] is None
    assert items["1"]["platform"] == "kin" and items["th:x"]["platform"] == "threads"
    meta = client.get("/api/meta").get_json()
    assert meta["track"]["hour"] == 6 and meta["track"]["next_at"]
    assert client.post("/api/results/check", json={}).status_code == 403
    assert client.post("/api/results/check", json={}, headers=H).get_json()["started"] is True


def test_kin_answer_position_and_likes():
    from jisikin.tracker import kin_answer_position

    def item(text, likes):
        return (f'<div class="answer-content__item"><div>{text}</div>'
                f'<button class="_recommendBtn"><span class="_recommendCount">{likes}</span></button></div>')

    other = "다른 업체 답변입니다. 저희 철학관으로 오세요. 이름은 수리가 중요합니다."
    html = ("<html><body><div class='c-heading'>질문</div><div>"
            + item(other, 12) + item(other + " 두번째", 3) + item(MINE, 2) + "</div></body></html>")
    assert kin_answer_position(html, MINE) == {"rank": 3, "total": 3, "likes": 2, "top_likes": 12}
    # 좋아요를 '좋아요 5' 글자로만 보여주는 화면
    html2 = f"<html><body><div class='answer-content__item'><div>{MINE}</div><span>좋아요 5</span></div></body></html>"
    assert kin_answer_position(html2, MINE) == {"rank": 1, "total": 1, "likes": 5}
    assert kin_answer_position("<html><body><div>없음</div></body></html>", MINE) == {}


def test_prev_rank_shows_drop(tmp_path):
    from jisikin.storage import Store

    store = Store(tmp_path / "db.sqlite")
    store.add_answer_check("1", "visible", rank=1, likes=3, total=4, top_likes=2)
    store.add_answer_check("1", "visible", rank=3, likes=3, total=5, top_likes=9)
    c = store.latest_answer_checks()["1"]
    assert (c["rank"], c["prev_rank"], c["total"], c["top_likes"]) == (3, 1, 5, 9)


def test_like_counts_from_like_module():
    """좋아요 숫자가 HTML 에 없고 좋아요 모듈(data-sid/data-cid)만 있을 때 좋아요 주소에서 불러온다."""
    import json

    from jisikin.tracker import kin_answer_position

    def item(text, cid):
        return f'<div class="answer-content__item"><div>{text}</div><div class="u_likeit_list_module" data-sid="KIN" data-cid="{cid}"></div></div>'

    other = "다른 업체 답변입니다. 저희 철학관으로 오세요. 이름은 수리가 중요합니다."
    html = f"<html><body><div>{item(other, 'a1')}{item(MINE, 'a2')}</div></body></html>"

    class FakeClient:
        def __init__(self):
            self.calls = []

        def _get_html(self, url, params=None, headers=None, site=""):
            self.calls.append((url, params))
            data = {"contents": [
                {"serviceId": "KIN", "contentsId": "a1", "reactions": [{"reactionType": "like", "count": 9}]},
                {"serviceId": "KIN", "contentsId": "a2", "reactions": [{"reactionType": "like", "count": 4}]},
            ]}
            return "jQuery123(" + json.dumps(data) + ");"

    client = FakeClient()
    assert kin_answer_position(html, MINE, client) == {"rank": 2, "total": 2, "likes": 4, "top_likes": 9}
    assert client.calls[0][1]["q"] == "KIN[a1]|KIN[a2]"
    assert kin_answer_position(html, MINE) == {"rank": 2, "total": 2}  # 클라이언트 없으면 순위만


def test_problem_count_uses_latest_check_of_done_items(store_with_work):
    """왼쪽 메뉴 [작업 결과] 옆 '안 보임 N': 마지막 확인이 안 보임·삭제·댓글 막힘인 완료 글 수."""
    store = store_with_work
    assert store.problem_count() == 0
    store.add_answer_check("1", "missing")
    store.add_answer_check("2", "visible")
    store.add_answer_check("2", "gone")          # 마지막 확인 기준
    store.add_answer_check("3", "missing")
    store.add_answer_check("3", "visible")       # 다시 보이면 빠짐
    store.add_answer_check("yt:a", "comments_off")
    assert store.problem_count() == 3
    store.set_status("1", "new")                 # 할 일로 되돌린 글은 세지 않음
    assert store.problem_count() == 2


def test_kin_likes_from_up_vote_buttons():
    """2026-12 지식iN 화면: 좋아요 대신 UP / DOWN 버튼. UP 숫자를 좋아요 수로 읽는다 (숫자 없으면 0)."""
    from jisikin.tracker import kin_answer_position

    def item(text, up, down=""):
        up_text = f'<span class="blind">UP</span><span class="_count">{up}</span>' if up != "" else '<span class="blind">UP</span>'
        return (f'<div class="answer-content__item"><div class="_endContentsText">{text}</div>'
                f'<div class="_voteContainer"><button class="endButton endButton--up _vote">{up_text}</button>'
                f'<button class="endButton endButton--down _vote">DOWN {down}</button>'
                '<button class="endButton endButton--comment _commentBtn">댓글 7</button></div>'
                '<div class="c-opinion _commentListArea" style="display:none;"></div></div>')

    other = "다른 업체 답변입니다. 저희 철학관으로 오세요. 이름은 수리가 중요합니다."
    html = ("<html><body><div>" + item(other, "1,204", "3") + item(other + " 두번째", "") + item(MINE, "2") + "</div></body></html>")
    assert kin_answer_position(html, MINE) == {"rank": 3, "total": 3, "likes": 2, "top_likes": 1204}
    html0 = "<html><body>" + item(MINE, "") + "</body></html>"
    assert kin_answer_position(html0, MINE) == {"rank": 1, "total": 1, "likes": 0}
