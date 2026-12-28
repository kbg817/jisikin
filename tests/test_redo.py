"""지워진 지식iN 답변의 질문을 새 질문에 다시 넣기."""
import shutil
from datetime import timedelta

import pytest

from jisikin.config import EXAMPLE_CONFIG_PATH
from jisikin.naver import RawQuestion
from jisikin.storage import Store, now_kst
from jisikin.web import AppState, create_app

H = {"X-Jisikin": "1"}
NOW = now_kst().replace(microsecond=0)
DAY = timedelta(days=1)


@pytest.fixture
def store(tmp_path):
    """1·2: 답변이 지워짐 / 3: 질문이 삭제됨 / 4: 잘 보임 / 5: 확인 전 / 9: 방금 올라온 새 질문, 8: 이틀 전 새 질문. 1~5 는 50일 전 질문."""
    s = Store(tmp_path / "db.sqlite")
    for i in (1, 2, 3, 4, 5, 8, 9):
        asked = NOW - (50 * DAY if i < 6 else 2 * DAY if i == 8 else timedelta(minutes=10))
        s.upsert_raw(RawQuestion(doc_id=str(i), url=f"https://kin/{i}", title=f"재회 질문 {i}", asked_at=asked), "재회", now=asked)
    with s._conn() as c:
        c.execute("UPDATE questions SET product='sinui', score=20")
    for i in range(1, 6):
        s.save_draft_edit(str(i), f"예전 답변 {i}번입니다")
        s.set_status(str(i), "answered", by="kim" if i < 4 else "lee", now=NOW - 10 * DAY)
        s.set_seen("kim", str(i))
    for i, st in ((1, "missing"), (2, "missing"), (3, "gone"), (4, "visible")):
        s.add_answer_check(str(i), st, now=NOW - DAY)
    return s


def test_only_deleted_answers_go_back_and_are_shown(store):
    assert store.problem_count() == 3
    before = store.answer_stats(NOW)
    assert store.redo_questions(["1", "2", "3", "4", "5", "9", "없음"], by="boss", now=NOW) == ["1", "2"]
    assert store.redo_count() == 2 and store.problem_count() == 1

    # 50일 된 질문이지만 30일 제한에 걸리지 않고, 방금 올라온 질문 다음 · 이틀 된 질문 앞에 나온다
    rows = store.list_questions(max_age_days=30, seen_by="kim")
    assert [r["doc_id"] for r in rows] == ["9", "2", "1", "8"]
    assert not any(r["seen"] for r in rows) and store.todo_counts(30)["all"]["total"] == 4
    assert [r["doc_id"] for r in store.list_questions(max_age_days=30, redo=True)] == ["2", "1"]
    assert not store.get("1")["draft"] and store.get("1")["answer_count"] is None

    # 자동 정리에도 남고, 다시 넣은 지 오래되면 정리된다
    store.purge(60, now=NOW + 20 * DAY)
    assert store.redo_count() == 2
    # 지워진 답변도 직원이 한 일이므로 실적은 그대로
    assert store.answer_stats(NOW) == before == {"kim": {"today": 0, "week": before["kim"]["week"], "total": 3}, "lee": before["lee"]}


def test_answering_again_counts_and_waits_for_a_new_check(store):
    store.redo_questions(["1"], now=NOW)
    store.save_draft_edit("1", "새로 쓴 답변입니다")
    store.set_status("1", "answered", by="lee", now=NOW + timedelta(hours=1))
    stats = store.answer_stats(NOW + timedelta(hours=1))
    assert stats["kim"]["total"] == 3 and stats["lee"]["total"] == 3  # 처음 답변(kim) + 다시 답변(lee)
    assert store.today_by_channel(NOW + timedelta(hours=1))["lee"]["kin"] == 1
    # 예전 '안 보임'은 새 답변의 결과가 아니다
    assert store.problem_count() == 2 and store.redo_count() == 0
    assert store.redo_questions(["1"], now=NOW + timedelta(hours=2)) == []
    # 새 답변도 지워지면 또 넣을 수 있다
    store.add_answer_check("1", "missing", now=NOW + 2 * DAY)
    assert store.redo_questions(["1"], now=NOW + 3 * DAY) == ["1"]
    assert store.answer_stats(NOW + 3 * DAY)["lee"]["total"] == 3


def test_undo_restores_everything_unless_someone_started(store):
    keys = ("draft", "draft_edited", "status", "status_by", "status_changed_at", "in_feed", "answer_count", "redo_at")
    before, stats = {k: store.get("1")[k] for k in keys}, store.answer_stats(NOW)
    store.redo_questions(["1", "2"], by="boss", now=NOW)
    store.set_status("2", "opened", by="lee", now=NOW)
    assert store.undo_redo(["1", "2", "4"]) == ["1"]
    assert {k: store.get("1")[k] for k in keys} == before
    assert store.redo_count() == 1 and store.answer_stats(NOW) == stats


def test_redo_api(tmp_path):
    shutil.copyfile(EXAMPLE_CONFIG_PATH, tmp_path / "config.yaml")
    state = AppState(tmp_path / "config.yaml", tmp_path / "db.sqlite")
    s = state.store
    s.upsert_raw(RawQuestion(doc_id="1", url="https://kin/1", title="재회 질문", asked_at=NOW - 50 * DAY), "재회")
    with s._conn() as c:
        c.execute("UPDATE questions SET product='sinui'")
    s.save_draft_edit("1", "예전 답변입니다")
    s.set_status("1", "answered", now=NOW - DAY)
    s.add_answer_check("1", "missing", now=NOW - timedelta(hours=1))
    client = create_app(state).test_client()
    assert client.post("/api/results/redo", json={"ids": ["1"]}).status_code == 403
    for bad in ({}, {"ids": []}, {"ids": "1"}, {"ids": [1]}):
        assert client.post("/api/results/redo", json=bad, headers=H).status_code == 400
    assert client.post("/api/results/redo", json={"ids": ["1"]}, headers=H).get_json() == {"ids": ["1"]}
    assert client.get("/api/meta").get_json()["redo"] == 1
    item = client.get("/api/questions?redo=1").get_json()["items"][0]
    assert item["redo"] is True and item["old_answer"] == "예전 답변입니다" and not item["draft"] and "redo_prev" not in item
    # 다시 답변완료하면 작업 결과에는 '확인 전'으로
    client.post("/api/questions/1/status", json={"status": "answered", "draft": "새 답변입니다"}, headers=H)
    res = client.get("/api/results").get_json()["items"][0]
    assert res["check"] is None and res["draft"] == "새 답변입니다"


def test_running_check_does_not_mark_the_new_answer(store, example_cfg):
    """확인이 도는 사이 다시 답변하면, 옛 답변으로 확인한 '안 보임'을 새 답변에 남기지 않는다."""
    class Naver:
        def _get_html(self, url):
            if url.endswith("/1"):
                store.redo_questions(["1"], now=NOW)
                store.save_draft_edit("1", "새로 쓴 답변입니다")
                store.set_status("1", "answered", by="lee", now=NOW + timedelta(minutes=1))
            return "<html><body><div class='c-heading'>질문</div><div class='answer-content__item'><div>다른 사람이 쓴 답변</div></div></body></html>"

    from jisikin.tracker import check_answers
    n = len(checks_of(store, "1"))
    check_answers(example_cfg, store, naver=Naver(), log=lambda m: None)
    assert len(checks_of(store, "1")) == n and len(checks_of(store, "2")) == n + 1


def checks_of(store, item_id):
    with store._conn() as c:
        return c.execute("SELECT * FROM answer_checks WHERE item_id=?", (item_id,)).fetchall()
