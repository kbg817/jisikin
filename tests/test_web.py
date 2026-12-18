import shutil

import pytest

from jisikin.config import EXAMPLE_CONFIG_PATH
from jisikin.naver import RawQuestion
from jisikin.web import AppState, create_app

H = {"X-Jisikin": "1"}


@pytest.fixture
def app_state(tmp_path):
    cfg_path = tmp_path / "config.yaml"
    shutil.copyfile(EXAMPLE_CONFIG_PATH, cfg_path)
    state = AppState(cfg_path, tmp_path / "db.sqlite")
    for doc_id, title in [("101", "타로 재회운 봐주세요"), ("102", "두피 건선 크림 추천"), ("103", "노트북 추천")]:
        state.store.upsert_raw(RawQuestion(doc_id=doc_id, url=f"https://kin.naver.com/qna/detail.naver?docId={doc_id}", title=title), "검색:test")
    from jisikin.matcher import Matcher

    state.store.classify(Matcher(state.cfg.products))
    return state


@pytest.fixture
def client(app_state):
    return create_app(app_state).test_client()


def test_pages_render(client):
    assert "답변·댓글 센터" in client.get("/").get_data(as_text=True)
    page = client.get("/settings").get_data(as_text=True)
    assert "config.yaml" in page and "신의소리" in page


def test_meta_and_questions(client):
    meta = client.get("/api/meta").get_json()
    assert [p["name"] for p in meta["products"]] == ["신의소리", "명연당", "명운연구소", "닥사렌 모각크림", "음파쑥쑥", "치디핏", "세이프맘 탄소매트"]
    assert meta["counts"]["products"]["sinui"]["total"] == 1
    assert meta["mode"] == "web" and meta["ai"]["enabled"] is False
    items = client.get("/api/questions").get_json()["items"]
    assert {i["doc_id"] for i in items} == {"101", "102"}
    low = client.get("/api/questions?include_low=1").get_json()["items"]
    assert {i["doc_id"] for i in low} == {"101", "102"}  # 노트북은 어떤 제품과도 점수 0
    only = client.get("/api/questions?product=sinui&category=재회운").get_json()["items"]
    assert [i["doc_id"] for i in only] == ["101"]


def test_status_requires_header(client, app_state):
    assert client.post("/api/questions/101/status", json={"status": "answered"}).status_code == 403
    r = client.post("/api/questions/101/status", json={"status": "answered"}, headers=H)
    assert r.get_json() == {"ok": True}
    assert app_state.store.get("101")["status"] == "answered"
    assert client.post("/api/questions/101/status", json={"status": "bogus"}, headers=H).status_code == 400
    assert client.post("/api/questions/999/status", json={"status": "answered"}, headers=H).status_code == 404


def test_draft_without_key_explains(client):
    r = client.post("/api/questions/101/draft", json={}, headers=H)
    assert r.status_code == 400
    assert "ANTHROPIC_API_KEY" in r.get_json()["error"]


def test_classify_test_endpoint(client):
    r = client.post("/api/classify-test", json={"title": "팔 오돌토돌 모공각화증"}, headers=H).get_json()
    assert r["matches"][0]["product_name"] == "닥사렌 모각크림"


def _csrf(client):
    page = client.get("/settings").get_data(as_text=True)
    return page.split('name="csrf" value="')[1].split('"')[0]


def test_settings_save_rejects_invalid_and_keeps_file(client, app_state):
    before = app_state.config_path.read_text(encoding="utf-8")
    r = client.post("/settings", data={"csrf": _csrf(client), "config": "products: [\n  - name"})
    assert "저장하지 못했습니다" in r.get_data(as_text=True)
    assert app_state.config_path.read_text(encoding="utf-8") == before


def test_settings_save_reclassifies(client, app_state):
    text = app_state.config_path.read_text(encoding="utf-8").replace(
        "keywords: [신점, 타로, ", "keywords: [신점, 타로, 노트북, "
    )
    r = client.post("/settings", data={"csrf": _csrf(client), "config": text})
    assert r.status_code == 302
    assert app_state.store.get("103")["product"] == "sinui"


def test_settings_requires_csrf(client):
    assert client.post("/settings", data={"config": "x"}).status_code == 403


def test_collect_trigger(client, app_state, monkeypatch):
    calls = []
    monkeypatch.setattr(app_state, "run_collection", lambda: calls.append(1))
    r = client.post("/api/collect", json={}, headers=H).get_json()
    assert r["started"] is True


def test_save_keys_from_browser(client, app_state, tmp_path, monkeypatch):
    env_path = tmp_path / ".env"
    app_state.env_path = env_path
    monkeypatch.setattr(app_state, "trigger", lambda: True)
    r = client.post(
        "/settings/keys",
        data={"csrf": _csrf(client), "NAVER_CLIENT_ID": " abcID123 ", "NAVER_CLIENT_SECRET": "sec9876", "ANTHROPIC_API_KEY": ""},
    )
    assert r.status_code == 302 and "keys_saved=1" in r.headers["Location"]
    text = env_path.read_text(encoding="utf-8")
    assert "NAVER_CLIENT_ID=abcID123" in text and "NAVER_CLIENT_SECRET=sec9876" in text
    assert "# 네이버 검색 API" in text  # .env.example 의 안내 주석 유지
    import os

    assert os.environ["NAVER_CLIENT_ID"] == "abcID123"
    page = client.get("/settings").get_data(as_text=True)
    assert "abcID123" not in page and "저장됨 ••••D123" in page
    assert client.get("/api/meta").get_json()["mode"] == "api"  # 재시작 없이 바로 API 모드

    # 빈 칸은 유지, '삭제' 는 지움
    client.post("/settings/keys", data={"csrf": _csrf(client), "NAVER_CLIENT_SECRET": "삭제"})
    text = env_path.read_text(encoding="utf-8")
    assert "NAVER_CLIENT_ID=abcID123" in text and "NAVER_CLIENT_SECRET=\n" in text
    assert "NAVER_CLIENT_SECRET" not in os.environ


def test_save_keys_rejects_spaces_and_csrf(client, app_state, tmp_path):
    app_state.env_path = tmp_path / ".env"
    assert client.post("/settings/keys", data={"NAVER_CLIENT_ID": "x"}).status_code == 403
    r = client.post("/settings/keys", data={"csrf": _csrf(client), "NAVER_CLIENT_ID": "abc def"})
    assert "key_error" in r.headers["Location"]
    assert not (tmp_path / ".env").exists()


def test_diagnose_endpoint(client, monkeypatch):
    import jisikin.web as web

    monkeypatch.setattr(web, "run_diagnostics", lambda cfg, **kw: (False, ["[오류] 검색 실패: 테스트"]))
    assert client.post("/api/diagnose", json={}).status_code == 403
    r = client.post("/api/diagnose", json={}, headers=H).get_json()
    assert r == {"ok": False, "lines": ["[오류] 검색 실패: 테스트"]}


def test_exposure_check_runs_right_after_new_keywords(tmp_path, monkeypatch):
    import shutil
    from datetime import timedelta

    from jisikin.config import EXAMPLE_CONFIG_PATH
    from jisikin.keywords import Candidate, ExpandResult
    from jisikin.storage import now_kst
    from jisikin.web import AppState

    path = tmp_path / "config.yaml"
    shutil.copyfile(EXAMPLE_CONFIG_PATH, path)
    state = AppState(path, tmp_path / "db.sqlite", data_dir=tmp_path)
    ran = []
    monkeypatch.setattr(state, "run_collection", lambda: ran.append("collect"))
    monkeypatch.setattr(state, "run_exposure", lambda: ran.append("exposure"))
    monkeypatch.setattr(
        state, "run_keywords",
        lambda pid: ran.append(f"keywords:{pid}") or ExpandResult(product=pid, candidates=[Candidate("건선", "건선", ["seed"], 1)]),
    )
    state.next_exposure_at = now_kst() + timedelta(hours=5)  # 원래라면 5시간 뒤
    state._tick()
    assert ran == ["collect", "keywords:sinui", "keywords:myeongyeon", "keywords:myeongun", "keywords:daksaren", "keywords:eumpa",
                   "keywords:chidifit", "keywords:safemom", "exposure"]


def test_secondary_product_questions_show_in_that_tab(tmp_path, monkeypatch):
    """사주+이름 질문: 1순위는 명연당이어도 명운연구소 탭·개수에 나오고, 그 탭에서 쓴 초안은 명운연구소 기준."""
    import shutil

    from jisikin import web
    from jisikin.config import EXAMPLE_CONFIG_PATH
    from jisikin.matcher import Matcher
    from jisikin.naver import RawQuestion
    from jisikin.web import AppState, create_app

    cfg_path = tmp_path / "config.yaml"
    shutil.copyfile(EXAMPLE_CONFIG_PATH, cfg_path)
    state = AppState(cfg_path, tmp_path / "db.sqlite", env_path=tmp_path / ".env")
    state.store.upsert_raw(RawQuestion(doc_id="9", url="https://kin.naver.com/qna/detail.naver?docId=9",
                                       title="사주풀이 운세 궁합 대운 봐주세요 작명도 궁금"), "검색:t")
    state.store.classify(Matcher(state.cfg.products))
    q = state.store.get("9")
    assert q["product"] == "myeongyeon"
    assert any(m["product_id"] == "myeongun" and m["relevant"] for m in q["matches"])
    client = create_app(state).test_client()
    ids = lambda pid: [i["doc_id"] for i in client.get(f"/api/questions?product={pid}&status=todo").get_json()["items"]]
    assert ids("myeongun") == ["9"] and ids("myeongyeon") == ["9"]
    counts = client.get("/api/meta").get_json()["counts"]
    assert counts["products"]["myeongun"]["total"] == 1 and counts["products"]["myeongyeon"]["total"] == 1
    assert counts["all"]["total"] == 1  # 전체에는 한 번만

    used = []
    monkeypatch.setattr(web, "generate_draft_with_calc", lambda cfg, product, q, store=None: used.append(product.id) or ("초안", None))
    H = {"X-Jisikin": "1"}
    client.post("/api/questions/9/draft", json={"product": "myeongun"}, headers=H)
    client.post("/api/questions/9/draft", json={}, headers=H)
    client.post("/api/questions/9/draft", json={"product": "daksaren"}, headers=H)  # 관련 없는 제품이면 무시
    assert used == ["myeongun", "myeongyeon", "myeongyeon"]


def test_refresh_detail_fills_unknown_answer_count(client, app_state, monkeypatch):
    """글을 열었는데 답변 수를 모르면 질문 화면을 바로 한 번 읽어 채운다 (같은 글은 10분에 한 번)."""
    from jisikin.naver import NaverClient, QuestionDetail

    calls = []

    def fake_fetch(self, url):
        calls.append(url)
        return QuestionDetail(title="두피 건선 크림 추천", body="두피에 건선이 있어요", answer_count=0)

    monkeypatch.setattr(NaverClient, "fetch_detail", fake_fetch)
    assert app_state.store.get("102")["answer_count"] is None
    assert client.post("/api/questions/102/refresh", json={}).status_code == 403
    r = client.post("/api/questions/102/refresh", json={}, headers=H).get_json()
    assert r["ok"] and r["item"]["answer_count"] == 0 and r["item"]["body"] == "두피에 건선이 있어요"
    assert app_state.store.get("102")["answer_count"] == 0 and len(calls) == 1
    client.post("/api/questions/102/refresh", json={}, headers=H)  # 이미 알면 다시 안 읽음
    assert len(calls) == 1
    assert client.post("/api/questions/999/refresh", json={}, headers=H).status_code == 404


def test_refresh_detail_once_per_ten_minutes_and_errors(client, app_state, monkeypatch):
    from jisikin.naver import NaverClient, NaverError

    calls = []

    def failing(self, url):
        calls.append(url)
        raise NaverError("네이버 응답 없음")

    monkeypatch.setattr(NaverClient, "fetch_detail", failing)
    r = client.post("/api/questions/101/refresh", json={}, headers=H).get_json()
    assert r["ok"] is False and "질문 화면" in r["error"]
    r = client.post("/api/questions/101/refresh", json={}, headers=H).get_json()
    assert r["ok"] and r["item"]["answer_count"] is None and len(calls) == 1  # 10분 안엔 다시 안 읽음


def test_stored_titles_lose_question_label_on_start(tmp_path):
    cfg_path = tmp_path / "config.yaml"
    shutil.copyfile(EXAMPLE_CONFIG_PATH, cfg_path)
    first = AppState(cfg_path, tmp_path / "db.sqlite")
    first.store.upsert_raw(RawQuestion(doc_id="7", url="https://kin.naver.com/qna/detail.naver?docId=7", title="질문 건선 크림"), "t")
    with first.store._conn() as c:  # 아직 정리 안 한 서버처럼
        c.execute("DELETE FROM kv WHERE key='migration:2026-12-title-label'")
    again = AppState(cfg_path, tmp_path / "db.sqlite")
    assert again.store.get("7")["title"] == "건선 크림"
    assert any("질문 제목 정리" in line for line in again.logs)
