"""검토·승인 절차만 시험한다. PC 역할도 Flask 테스트 클라이언트가 맡는다."""
import json
import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from types import SimpleNamespace

import pytest

from jisikin import clip, clip_ai
from jisikin.social import SocialPost, social_matcher
from jisikin.storage import iso, now_kst
from jisikin.web import AppState, create_app

REVIEW = "/api/clip/review"
DEVICE = "/api/clip/device"
MID, OTHER = "A" * 32, "B" * 32
ITEM = f"/api/clip/item/{MID}"
PID = clip.post_id(MID)
TEXT = "설명해 주신 두 가지 차이가 잘 보이네요."


@pytest.fixture
def review(tmp_path, monkeypatch):
    monkeypatch.setenv("JISIKIN_ADMIN_PASSWORD", secrets.token_urlsafe())
    monkeypatch.setenv("JISIKIN_ADMIN_USER", "admin")
    state = AppState(tmp_path / "config.yaml", ":memory:", env_path=tmp_path / ".env", data_dir=tmp_path)
    store = state.store
    for mid in (MID, OTHER):
        post = SocialPost("clip", clip.post_id(mid), clip.CLIP_URL.format(mid),
                          title="치질 연고의 차이", author="김직원", published_at=now_kst())
        store.upsert_social(post, "치질")
        clip._remember(store, post.post_id, "chidifit", "치질", 1, iso(now_kst()))
    store.classify_social(social_matcher(state.cfg))
    with store._conn() as c:
        c.execute("""INSERT INTO clip_watch(media_id, status, mode, comments, watched_at)
                     VALUES (?, 'done', 'video', ?, ?)""",
                  (MID, json.dumps({"short": "원래 초안", "empathy": clip_ai.EXPERIENCE_SLOT}), iso(now_kst())))
    app = create_app(state)
    admin = app.test_client()
    with admin.session_transaction() as session:
        session["user"] = {"username": "admin", "name": "관리자", "role": "admin"}
    admin.environ_base["HTTP_X_JISIKIN"] = "1"
    return SimpleNamespace(admin=admin, pc=app.test_client(), store=store, state=state)


def item(r):
    return next(i for i in r.admin.get(REVIEW).get_json()["items"] if i["media_id"] == MID)


def action(r, name, **fields):
    data = {"action": name, "text": TEXT, "version": item(r)["version"], **fields}
    return r.admin.post(f"{REVIEW}/{MID}", json=data)


def device(r, name):
    resp = r.admin.post(f"{REVIEW}/device", json={"action": name})
    assert resp.status_code == 200
    return resp.get_json()


def poll(r):
    resp = r.pc.post(f"{DEVICE}/poll", json={"viewer": "shorts"})
    assert resp.status_code == 200
    return resp.get_json()["job"]


@pytest.fixture
def paired(review):
    token = device(review, "pair")["token"]
    review.pc.environ_base["HTTP_AUTHORIZATION"] = f"Bearer {token}"
    assert poll(review) is None
    assert token not in review.admin.get(REVIEW).get_data(as_text=True)
    return review


def claim(r):
    assert action(r, "approve").get_json()["item"]["state"] == "queued"
    job = poll(r)
    assert (job["media_id"], job["text"], job["url"], job["author"]) == (MID, TEXT, clip.CLIP_URL.format(MID), "김직원")
    return {"media_id": MID, "lease": job["lease"]}


def begin(r, job, **updates):
    return r.pc.post(f"{DEVICE}/begin", json={**job, "text": TEXT, "viewer": "shorts", **updates})


def result(r, job, status, code=""):
    return r.pc.post(f"{DEVICE}/result", json={**job, "status": status, "code": code})


def not_done(r):
    assert r.store.get_social(PID)["status"] != "answered"
    assert not r.store.list_examples() and not r.store.answer_stats()


def staff_client(r):
    r.store.save_user("kim", "김직원", "unused")
    staff = r.admin.application.test_client()
    with staff.session_transaction() as session:
        session["user"] = {"username": "kim", "name": "김직원", "role": "staff"}
    staff.environ_base["HTTP_X_JISIKIN"] = "1"
    return staff


def test_only_admin_can_pair_and_approve(review):
    r = review
    assert r.admin.get("/clip/review").status_code == 200
    assert r.admin.post(f"{DEVICE}/poll", json={"viewer": "shorts"}).status_code in (401, 403)
    assert 400 <= action(r, "approve").status_code < 500  # 연결 전
    assert r.admin.post(f"{REVIEW}/device", json={"action": "pair"}, headers={"X-Jisikin": ""}).status_code == 403
    staff = staff_client(r)
    assert staff.get(REVIEW).status_code == 403
    assert staff.get("/clip/review").status_code == 403
    assert staff.post(f"{REVIEW}/device", json={"action": "pair"}).status_code == 403
    assert staff.post(f"{REVIEW}/{MID}", json={"action": "approve", "text": TEXT}).status_code == 403


def test_staff_can_see_review_state_on_list_and_item(paired):
    r = paired
    staff = staff_client(r)

    def check(expected):
        items = staff.get("/api/clip/list").get_json()["items"]
        assert next(i for i in items if i["media_id"] == MID)["review_state"] == expected
        detail = staff.get(ITEM).get_json()["item"]
        assert detail["review_state"] == expected
        assert TEXT not in detail.values()

    assert action(r, "approve").status_code == 200
    check("queued")
    job = {"media_id": MID, "lease": poll(r)["lease"]}
    check("checking")
    assert begin(r, job).status_code == 200
    check("sending")
    assert result(r, job, "uncertain", "unverified").status_code == 200
    check("uncertain")


def test_stale_staff_tab_cannot_replace_confirmed_comment(paired, monkeypatch):
    r = paired
    staff = staff_client(r)
    job = claim(r)
    assert begin(r, job).status_code == 200
    assert result(r, job, "sent").status_code == 200
    saved = r.store.get_social(PID)
    before = clip.watch_row(r.store, MID)
    examples = r.store.list_examples()
    monkeypatch.setattr(clip_ai, "rewrite", lambda *a, **kw: pytest.fail("완료 후 AI 요청"))
    for path, data in [
        (f"{ITEM}/status", {"status": "answered", "final": "예전 탭의 글"}),
        (f"{ITEM}/status", {"status": "skipped"}),
        (f"{ITEM}/draft", {"style": "short", "text": "수정"}),
        (f"{ITEM}/rewrite", {"fix": "수정"}),
        (f"/api/social/{PID}/status", {"status": "new"}),
        (f"/api/social/{PID}/draft/save", {"draft": "수정"}),
    ]:
        assert staff.post(path, json=data).status_code == 409, path
    assert r.store.get_social(PID) == saved and saved["draft"] == TEXT
    assert clip.watch_row(r.store, MID) == before
    assert r.store.list_examples() == examples and examples[0]["answer"] == TEXT
    assert item(r)["state"] == "sent"
    assert staff.get("/api/clip/list").get_json()["done"][0]["review_state"] == "sent"
    with r.store._conn() as c:
        assert [tuple(row) for row in c.execute("SELECT username,status FROM activity")] == [("admin", "answered")]


def test_approval_requires_current_reviewable_text(paired):
    r = paired
    assert [i["media_id"] for i in r.admin.get(REVIEW).get_json()["items"]] == [MID]
    for text in (" ", clip_ai.EXPERIENCE_SLOT, "{{강조}}", "https://example.org"):
        assert 400 <= action(r, "approve", text=text).status_code < 500
    assert 400 <= action(r, "approve", version="old").status_code < 500
    assert poll(r) is None
    not_done(r)


def test_two_simultaneous_checks_only_receive_one_job(paired):
    r = paired
    assert action(r, "approve").status_code == 200
    barrier = Barrier(2)

    def check():
        client = r.pc.application.test_client()
        client.environ_base["HTTP_AUTHORIZATION"] = r.pc.environ_base["HTTP_AUTHORIZATION"]
        barrier.wait(timeout=5)
        return client.post(f"{DEVICE}/poll", json={"viewer": "shorts"}).get_json()["job"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        checks = [pool.submit(check) for _ in range(2)]
        assert [job["media_id"] for result in checks if (job := result.result())] == [MID]
    not_done(r)


def test_approval_is_single_use_and_only_result_counts(paired):
    r = paired
    job = claim(r)
    assert poll(r) is None
    assert action(r, "approve").status_code == 409
    assert 400 <= result(r, job, "sent").status_code < 500
    assert begin(r, job).get_json()["ok"]
    assert begin(r, job).status_code == 409
    assert action(r, "cancel").status_code == 409
    not_done(r)
    assert result(r, job, "sent").get_json()["ok"]
    assert poll(r) is None
    assert r.store.get_social(PID)["status"] == "answered"
    assert [e["answer"] for e in r.store.list_examples()] == [TEXT]
    assert r.store.answer_stats()["admin"]["today"] == 1
    assert result(r, job, "sent").status_code == 200  # 응답 유실 뒤 같은 결과를 재전달해도 실적은 한 건
    assert result(r, {**job, "lease": "old"}, "sent").status_code == 409
    with r.store._conn() as c:
        assert c.execute("SELECT COUNT(*) FROM activity WHERE status='answered'").fetchone()[0] == 1


def test_wrong_video_or_text_cannot_begin(paired):
    r = paired
    job = claim(r)
    for change in ({"media_id": OTHER}, {"lease": "old"}, {"text": TEXT + " 바뀐 문장"}):
        assert 400 <= begin(r, job, **change).status_code < 500
    assert poll(r) is None
    not_done(r)


def test_cancel_pause_and_disconnect_stop_work(paired):
    r = paired
    job = claim(r)
    assert action(r, "cancel").status_code == 200
    assert 400 <= begin(r, job).status_code < 500
    job = claim(r)
    assert device(r, "pause")["device"]["paused"]
    assert poll(r) is None and item(r)["state"] == "queued"
    assert 400 <= begin(r, job).status_code < 500
    assert not device(r, "resume")["device"]["paused"]
    resumed = poll(r)
    assert resumed["text"] == TEXT and resumed["lease"] != job["lease"]
    assert begin(r, job).status_code == 409
    job["lease"] = resumed["lease"]
    assert not device(r, "disconnect")["device"]["paired"]
    assert r.pc.post(f"{DEVICE}/poll", json={"viewer": "shorts"}).status_code in (401, 403)
    assert begin(r, job).status_code in (401, 403)
    not_done(r)


def test_repairing_does_not_transfer_approvals(paired):
    r = paired
    assert action(r, "approve").status_code == 200
    token = device(r, "pair")["token"]
    assert r.pc.post(f"{DEVICE}/poll", json={"viewer": "shorts"}).status_code in (401, 403)
    r.pc.environ_base["HTTP_AUTHORIZATION"] = f"Bearer {token}"
    assert poll(r) is None
    not_done(r)


def test_pausing_product_before_begin_preserves_its_draft(paired):
    r = paired
    job = claim(r)
    r.state.set_paused("chidifit", True)
    assert 400 <= begin(r, job).status_code < 500
    assert poll(r) is None
    assert clip.watch_row(r.store, MID)["comments"]["short"] == "원래 초안"
    not_done(r)


def test_changed_owner_requires_new_approval(paired):
    r = paired
    job = claim(r)
    with r.store._conn() as c:
        c.execute("UPDATE social_posts SET author=? WHERE post_id=?", ("이직원", PID))
    assert begin(r, job).status_code == 409
    assert poll(r) is None
    not_done(r)


def test_edit_invalidates_approval_and_old_version(paired):
    r = paired
    version = item(r)["version"]
    job = claim(r)
    assert r.admin.post(f"{ITEM}/draft", json={"style": "short", "text": "수정된 글"}).status_code == 200
    assert 400 <= begin(r, job).status_code < 500
    assert 400 <= action(r, "approve", version=version).status_code < 500
    assert item(r)["comments"]["short"] == "수정된 글"
    assert poll(r) is None
    not_done(r)


def test_manual_completion_supersedes_pending_job(paired):
    r = paired
    job = claim(r)
    manual = "직원이 직접 올린 댓글"
    assert r.admin.post(f"{ITEM}/status", json={"status": "answered", "final": manual}).status_code == 200
    assert 400 <= begin(r, job).status_code < 500
    assert poll(r) is None
    assert [e["answer"] for e in r.store.list_examples()] == [manual]


def test_expiry_before_begin_does_not_requeue(paired, monkeypatch):
    r = paired
    job = claim(r)
    future = now_kst() + timedelta(minutes=11)
    monkeypatch.setattr("jisikin.clip_review.now_kst", lambda: future)
    assert begin(r, job).status_code == 409
    assert poll(r) is None and item(r)["state"] == "failed"
    assert action(r, "confirmed").status_code == 409
    not_done(r)


def test_expired_request_cannot_be_replayed(paired, monkeypatch):
    r = paired
    job = claim(r)
    assert begin(r, job).status_code == 200
    future = now_kst() + timedelta(minutes=11)
    monkeypatch.setattr("jisikin.clip_review.now_kst", lambda: future)
    assert poll(r) is None
    assert item(r)["state"] == "uncertain"
    assert r.admin.get(REVIEW).get_json()["device"]["paused"]
    assert action(r, "approve").status_code == 409
    assert 400 <= result(r, job, "sent").status_code < 500
    not_done(r)
    assert action(r, "not_sent").status_code == 200
    assert poll(r) is None
    not_done(r)


@pytest.mark.parametrize("report", ["failed", "uncertain"])
def test_uncertain_requires_explicit_resolution(paired, report):
    r = paired
    job = claim(r)
    assert begin(r, job).status_code == 200
    for status in ("sending", "uncertain"):
        if status == "uncertain":
            assert result(r, job, report, "unverified").status_code == 200
        assert item(r)["state"] == status
        assert r.admin.post(f"{ITEM}/draft", json={"style": "short", "text": "수정"}).status_code == 409
        assert r.admin.post(f"{ITEM}/status", json={"status": "answered", "final": "수정"}).status_code == 409
        assert 400 <= r.admin.post(f"/api/social/{PID}/status", json={"status": "answered"}).status_code < 500
        assert 400 <= r.admin.post(f"/api/social/{PID}/draft/save", json={"draft": "수정"}).status_code < 500
        assert poll(r) is None
        not_done(r)
    assert action(r, "confirmed", text="다른 글").status_code == 200
    assert [e["answer"] for e in r.store.list_examples()] == [TEXT]


def test_preflight_failure_does_not_retry_without_approval(paired):
    r = paired
    job = claim(r)
    assert result(r, job, "failed", "login").status_code == 200
    assert item(r)["state"] == "failed" and poll(r) is None
    assert r.admin.get(REVIEW).get_json()["device"]["paused"]
    not_done(r)
    device(r, "resume")
    assert claim(r)["lease"] != job["lease"]
    assert 400 <= begin(r, job).status_code < 500


def test_device_package_uses_only_configured_center(review, monkeypatch):
    import io
    from zipfile import ZipFile

    monkeypatch.setenv("RENDER_EXTERNAL_URL", "https://example-center.onrender.com")
    path = "/clip/review/extension.zip"
    assert review.pc.get(path).status_code in (302, 401)
    response = review.admin.get(path)
    assert response.status_code == 200
    with ZipFile(io.BytesIO(response.data)) as bundle:
        assert set(bundle.namelist()) == {"manifest.json", "popup.html", "popup.js", "popup.css", "worker.js", "clip_page.js"}
        manifest = json.loads(bundle.read("manifest.json"))
        assert manifest["version"] == "1.1.0"
        assert set(manifest["host_permissions"]) == {
            "https://example-center.onrender.com/*", "https://m.naver.com/*"}
        assert b"https://example-center.onrender.com/api/clip/device/" in bundle.read("worker.js")


def test_old_screen_does_not_approve_for_a_replacement_pc(paired):
    r = paired
    version = item(r)["version"]
    token = device(r, "pair")["token"]
    r.pc.environ_base["HTTP_AUTHORIZATION"] = "Bearer " + token
    assert action(r, "approve", version=version).status_code == 409
    assert poll(r) is None
    assert action(r, "approve").status_code == 200


def test_device_requires_login_protected_center(paired, monkeypatch):
    r = paired
    assert action(r, "approve").status_code == 200
    monkeypatch.delenv("JISIKIN_ADMIN_PASSWORD")
    assert r.pc.post(f"{DEVICE}/poll", json={"viewer": "shorts"}).status_code == 403
    assert r.admin.post(f"{REVIEW}/device", json={"action": "pair"}).status_code == 403


def test_cancel_queued_screen_while_pc_checks_video(paired):
    r = paired
    queued = action(r, "approve").get_json()["item"]
    job = poll(r)
    assert action(r, "cancel", version=queued["version"]).status_code == 200
    assert begin(r, job).status_code == 409
    assert poll(r) is None


def test_device_package_never_guesses_an_unconfigured_domain(review, monkeypatch):
    monkeypatch.delenv("RENDER_EXTERNAL_URL", raising=False)
    monkeypatch.delenv("RENDER_EXTERNAL_HOSTNAME", raising=False)
    assert review.admin.get("/clip/review/extension.zip").status_code == 503


def test_old_extension_keeps_queue_until_update_and_resume(paired):
    r = paired
    assert action(r, "approve").status_code == 200
    old = r.pc.post(f"{DEVICE}/poll", json={}).get_json()
    assert old["paused"] and old["job"] is None
    assert r.admin.get(REVIEW).get_json()["device"]["needs_update"]
    assert item(r)["state"] == "queued"
    assert r.admin.post(f"{REVIEW}/device", json={"action": "resume"}).status_code == 409
    assert poll(r) is None
    info = r.admin.get(REVIEW).get_json()["device"]
    assert info["paused"] and not info["needs_update"]
    device(r, "resume")
    expected = f"https://m.naver.com/shorts/?seedMediaId={MID}&serviceType=CLIP"
    assert poll(r)["url"] == item(r)["url"] == expected
    not_done(r)


def test_clip_temporary_error_pauses_and_preserves_failed_item(paired):
    r = paired
    job = claim(r)
    assert result(r, job, "failed", "temporary").status_code == 200
    assert r.admin.get(REVIEW).get_json()["device"]["paused"]
    assert "일시적인 오류" in item(r)["reason"]
    assert item(r)["state"] == "failed" and item(r)["text"] == TEXT
    device(r, "resume")
    assert poll(r) is None
    assert begin(r, job).status_code == 409
    not_done(r)


def test_old_extension_cannot_use_a_job_it_received_before_update(paired):
    r = paired
    job = claim(r)
    assert r.pc.post(f"{DEVICE}/begin", json={**job, "text": TEXT}).status_code == 409
    assert item(r)["state"] == "queued"
    assert r.admin.get(REVIEW).get_json()["device"]["needs_update"]
    assert poll(r) is None
    device(r, "resume")
    assert begin(r, job).status_code == 409
    assert poll(r)["lease"] != job["lease"]
    not_done(r)
