"""새 질문의 검토용 초안 준비. 수집과 AI 응답은 모두 가짜로 대체한다."""
import shutil
import threading
from datetime import timedelta

import pytest

from jisikin import web
from jisikin.collector import RunSummary
from jisikin.config import EXAMPLE_CONFIG_PATH
from jisikin.drafter import DraftError
from jisikin.matcher import Matcher
from jisikin.naver import QuestionDetail, RawQuestion
from jisikin.storage import now_kst


def make_state(path):
    cfg = path / "config.yaml"
    if not cfg.exists():
        shutil.copyfile(EXAMPLE_CONFIG_PATH, cfg)
    return web.AppState(cfg, path / "db.sqlite", env_path=path / ".env", data_dir=path)


@pytest.fixture
def state(tmp_path, monkeypatch):
    from jisikin import kin_drafts

    monkeypatch.setattr(kin_drafts, "ai_status", lambda: (True, ""))
    return make_state(tmp_path)


def add(state, doc, *, age=0, seen=0, body="어떻게 하면 좋을까요?", feed=True, now=None):
    now = now or now_kst()
    q = RawQuestion(doc, f"https://example.org/{doc}", "타로 재회운이 궁금해요")
    state.store.upsert_raw(q, "검색:타로", now=now - timedelta(hours=seen), feed=feed)
    detail = QuestionDetail(body=body, answer_count=0, asked_at=now - timedelta(hours=age))
    state.store.update_detail(doc, detail)
    state.store.classify(Matcher(state.cfg.products), [doc])


def test_default_off_and_missing_key_do_not_spend_quota(state, monkeypatch):
    add(state, "1")
    monkeypatch.setattr("jisikin.kin_drafts.generate_draft_with_calc", lambda *a, **kw: pytest.fail("AI 호출"))
    assert state.kin_drafts.stats()["daily"] == 0
    state.kin_drafts.start(wait=True)
    state.store.kv_set("kin_drafts_daily", 2)
    monkeypatch.setattr("jisikin.kin_drafts.ai_status", lambda: (False, "키 없음"))
    state.kin_drafts.start(wait=True)
    assert state.kin_drafts.stats()["attempts"] == 0


def test_priority_eligibility_and_no_completion(state, monkeypatch):
    add(state, "1")
    add(state, "2", age=2)
    add(state, "3", age=26)
    add(state, "4", seen=26)
    add(state, "5", feed=False)
    add(state, "6", body="")
    add(state, "7")
    state.store.set_draft("7", "먼저 저장한 글", edited=True)
    for doc, status in [("8", "answered"), ("9", "skipped"), ("10", "opened")]:
        add(state, doc)
        state.store.set_status(doc, status)
    calls = []
    calc = {"rows": [], "warning": "확인 필요"}

    def generate(cfg, product, q, store):
        calls.append((q["doc_id"], product.id))
        return "검토용 초안", calc

    monkeypatch.setattr("jisikin.kin_drafts.generate_draft_with_calc", generate)
    state.store.kv_set("kin_drafts_daily", 10)
    state.kin_drafts.start(wait=True)
    state.kin_drafts.start(wait=True)
    assert calls == [("1", "sinui"), ("2", "sinui")]
    assert state.kin_drafts.stats()["ready"] == 2
    assert state.store.get("7")["draft"] == "먼저 저장한 글"
    q = state.store.get("2")
    assert (q["draft"], q["draft_calc"], q["status"]) == ("검토용 초안", calc, "new")
    assert state.store.list_examples("sinui") == []
    state.set_paused("sinui", True)
    add(state, "11")
    state.kin_drafts.start(wait=True)
    assert len(calls) == 2 and state.store.get("11")["draft"] is None


def test_failed_attempt_counts_even_after_restart(state, tmp_path, monkeypatch):
    add(state, "1")
    add(state, "2", age=2)
    calls = []

    def generate(cfg, product, q, store):
        calls.append(q["doc_id"])
        raise DraftError("테스트 실패")

    monkeypatch.setattr("jisikin.kin_drafts.generate_draft_with_calc", generate)
    state.store.kv_set("kin_drafts_daily", 1)
    state.kin_drafts.start(wait=True)
    again = make_state(tmp_path)
    again.kin_drafts.start(wait=True)
    assert calls == ["1"]
    assert again.kin_drafts.stats()["failed"] == 1
    again.store.kv_set("kin_drafts_daily", 2)
    again.kin_drafts.start(wait=True)
    assert calls == ["1", "2"]
    assert again.kin_drafts.stats()["attempts"] == 2


def test_daily_limit_resets_at_korean_midnight(state, monkeypatch):
    now = now_kst().replace(hour=23, minute=59, second=59, microsecond=0)
    monkeypatch.setattr("jisikin.kin_drafts.now_kst", lambda: now)
    monkeypatch.setattr("jisikin.kin_drafts.generate_draft_with_calc", lambda *a, **kw: ("초안", None))
    state.store.kv_set("kin_drafts_daily", 1)
    add(state, "1", now=now)
    state.kin_drafts.start(wait=True)
    assert state.kin_drafts.stats()["ready"] == 1
    now += timedelta(seconds=1)
    assert state.kin_drafts.stats()["attempts"] == 0
    add(state, "2", now=now)
    state.kin_drafts.start(wait=True)
    assert state.store.get("2")["draft"] == "초안"


def test_another_worker_and_manual_request_cannot_duplicate_work(state, tmp_path, monkeypatch):
    add(state, "1")
    state.store.kv_set("kin_drafts_daily", 2)
    other = make_state(tmp_path)
    client = web.create_app(state).test_client()
    calls, responses = [], []

    def generate(cfg, product, q, store):
        calls.append(q["doc_id"])
        if len(calls) == 1:  # 첫 AI 요청이 끝나기 전에 다른 서버에서 같은 질문을 처리
            other.kin_drafts.start(wait=True)
            result = client.post("/api/questions/1/draft", json={}, headers={"X-Jisikin": "1"})
            responses.append(result.status_code)
        return "초안", None

    monkeypatch.setattr("jisikin.kin_drafts.generate_draft_with_calc", generate)
    monkeypatch.setattr(web, "generate_draft_with_calc", generate)
    state.kin_drafts.start(wait=True)
    assert calls == ["1"] and responses == [409]
    assert other.kin_drafts.stats()["ready"] == 1


def test_changes_during_generation_take_precedence(state, monkeypatch):
    add(state, "1")
    add(state, "2")

    def generate(cfg, product, q, store):
        if q["doc_id"] == "1":
            store.save_draft_edit("1", "직원이 쓴 글")
        else:
            store.set_status("2", "answered")
        return "늦게 도착한 초안", None

    monkeypatch.setattr("jisikin.kin_drafts.generate_draft_with_calc", generate)
    state.store.kv_set("kin_drafts_daily", 2)
    state.kin_drafts.start(wait=True)
    assert state.store.get("1")["draft"] == "직원이 쓴 글"
    assert state.store.get("2")["status"] == "answered" and not state.store.get("2")["draft"]
    assert state.kin_drafts.stats()["skipped"] == 2


def test_request_from_stale_page_reuses_saved_draft(state, monkeypatch):
    add(state, "1")
    state.store.set_draft("1", "먼저 저장한 초안", calc={"rows": []})
    client = web.create_app(state).test_client()
    headers = {"X-Jisikin": "1"}
    calls = []

    def generate(*args, **kw):
        calls.append(1)
        return "다시 쓴 초안", None

    monkeypatch.setattr(web, "generate_draft_with_calc", generate)
    path = "/api/questions/1/draft"
    cached = client.post(path, json={"only_if_empty": True}, headers=headers).get_json()
    assert cached == {"draft": "먼저 저장한 초안", "calc": {"rows": []}}
    assert not calls
    assert client.post(path, json={"only_if_empty": False}, headers=headers).get_json()["draft"] == "다시 쓴 초안"
    assert len(calls) == 1


def test_turning_off_while_writing_stops_next_call(state, monkeypatch):
    add(state, "1")
    add(state, "2")
    state.store.kv_set("kin_drafts_daily", 2)

    def generate(cfg, product, q, store):
        store.kv_set("kin_drafts_daily", 0)
        return "검토할 초안", None

    monkeypatch.setattr("jisikin.kin_drafts.generate_draft_with_calc", generate)
    state.kin_drafts.start(wait=True)
    assert state.kin_drafts.stats()["ready"] == 1


def test_collection_starts_preparation_after_success(state, monkeypatch):
    state.store.kv_set("kin_drafts_daily", 1)
    finished = threading.Event()
    prepare = state.kin_drafts._prepare

    def run():
        prepare()
        finished.set()

    def collect(*a, **kw):
        add(state, "1")
        return RunSummary("api", new_relevant=1)

    monkeypatch.setattr(state.kin_drafts, "_prepare", run)
    monkeypatch.setattr(web, "collect", collect)
    monkeypatch.setattr("jisikin.kin_drafts.generate_draft_with_calc", lambda *a, **kw: ("검토용", None))
    state.run_collection()
    assert finished.wait(timeout=5)
    assert state.store.get("1")["draft"] == "검토용"


def test_admin_settings_check_csrf_and_limit(state, monkeypatch):
    client = web.create_app(state).test_client()
    path = "/settings/kin-drafts"
    page = client.get("/settings").get_data(as_text=True)
    token = page.split('name="csrf" value="')[1].split('"')[0]
    assert path in page
    assert client.post(path, data={"daily": "1"}).status_code == 403
    for daily in ("", "-1", "1.5", "하루"):
        assert client.post(path, data={"csrf": token, "daily": daily}).status_code == 400
    for daily in (31, 0):
        assert client.post(path, data={"csrf": token, "daily": daily}).status_code == 302
        assert state.kin_drafts.stats()["daily"] == daily
    monkeypatch.setenv("JISIKIN_ADMIN_PASSWORD", "테스트용")
    state.store.save_user("kim", "김직원", "unused")
    with client.session_transaction() as session:
        session["user"] = {"role": "staff", "username": "kim", "name": "김직원"}
    assert client.post(path, data={"csrf": token, "daily": 1}).status_code == 403
    assert state.kin_drafts.stats()["daily"] == 0
