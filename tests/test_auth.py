import shutil

import pytest

from jisikin.auth import LoginLimiter, login_key
from jisikin.config import EXAMPLE_CONFIG_PATH
from jisikin.naver import RawQuestion

H = {"X-Jisikin": "1"}


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setenv("JISIKIN_ADMIN_PASSWORD", "보스비번!123")
    monkeypatch.setenv("JISIKIN_ADMIN_USER", "boss")
    from jisikin.matcher import Matcher
    from jisikin.web import AppState, create_app

    cfg_path = tmp_path / "config.yaml"
    shutil.copyfile(EXAMPLE_CONFIG_PATH, cfg_path)
    state = AppState(cfg_path, tmp_path / "db.sqlite", env_path=tmp_path / ".env", data_dir=tmp_path)
    for doc_id, title in [("1", "타로 재회운 봐주세요"), ("2", "두피 건선 크림 추천")]:
        state.store.upsert_raw(RawQuestion(doc_id=doc_id, url=f"https://kin.naver.com/qna/detail.naver?docId={doc_id}", title=title), "검색:t")
    state.store.classify(Matcher(state.cfg.products))
    app = create_app(state, behind_proxy=True)
    return state, app


def csrf_of(client, path="/login"):
    page = client.get(path).get_data(as_text=True)
    return page.split('name="csrf" value="')[1].split('"')[0]


def login(client, username, password):
    return client.post("/login", data={"csrf": csrf_of(client), "username": username, "password": password})


def test_requires_login(server):
    _, app = server
    c = app.test_client()
    r = c.get("/")
    assert r.status_code == 302 and "/login" in r.headers["Location"]
    assert c.get("/api/meta").status_code == 401
    assert c.get("/healthz").get_json() == {"ok": True}
    assert "로그인" in c.get("/login").get_data(as_text=True)


def test_admin_login_and_staff_management(server):
    state, app = server
    admin = app.test_client()
    assert login(admin, "boss", "틀린비번").status_code == 200
    r = login(admin, "BOSS", "보스비번!123")  # 아이디 대소문자 무시, 한글 비밀번호도 됨
    assert r.status_code == 302
    meta = admin.get("/api/meta").get_json()
    assert meta["user"]["role"] == "admin" and meta["auth"] is True
    assert "검색어 관리" in admin.get("/").get_data(as_text=True)

    tok = csrf_of(admin, "/settings")
    r = admin.post("/settings/users", data={"csrf": tok, "action": "add", "username": "kim", "name": "김직원", "password": "pw1234"})
    assert "users_saved" in r.headers["Location"]
    r = admin.post("/settings/users", data={"csrf": tok, "action": "add", "username": "kim", "name": "중복", "password": "pw1234"})
    assert "user_error" in r.headers["Location"]
    r = admin.post("/settings/users", data={"csrf": tok, "action": "add", "username": "lee", "name": "이", "password": "123"})
    assert "user_error" in r.headers["Location"]  # 비밀번호 너무 짧음
    assert [u["username"] for u in state.store.list_users()] == ["kim"]

    # 직원 로그인 → 대시보드는 되지만 설정/검색어 관리는 안 됨
    staff = app.test_client()
    assert login(staff, "kim", "pw1234").status_code == 302
    assert staff.get("/").status_code == 200
    assert "검색어 관리" not in staff.get("/").get_data(as_text=True)
    assert staff.get("/settings").status_code == 403
    assert staff.get("/keywords").status_code == 403
    assert staff.get("/api/keywords").status_code == 403
    assert staff.post("/api/diagnose", json={}, headers=H).status_code == 403
    assert staff.get("/examples").status_code == 403
    assert staff.get("/api/examples").status_code == 403
    assert staff.post("/api/examples/add", json={"product": "sinui", "answer": "x" * 30}, headers=H).status_code == 403
    assert staff.post("/api/prompts", json={"product": "sinui", "channel": "kin", "text": "x"}, headers=H).status_code == 403
    assert "답변 예시" not in staff.get("/").get_data(as_text=True)

    # 직원이 초안을 고쳐서 답변완료 → 누가 했는지 기록 + 실적 + 답변 예시 후보
    state.store.set_draft("1", "AI 가 쓴 초안입니다.")
    final = "직원이 다듬은 최종 답변입니다. 재회운은 서로의 마음이 중요해요."
    assert staff.post("/api/questions/1/draft/save", json={"draft": final}, headers=H).get_json() == {"ok": True}
    assert staff.post("/api/questions/1/status", json={"status": "answered"}, headers=H).get_json() == {"ok": True}
    assert state.store.get("1")["status_by"] == "kim"
    ex = state.store.list_examples("sinui")
    assert [(e["answer"], e["edited"], e["created_by"], e["starred"]) for e in ex] == [(final, 1, "kim", 0)]
    admin_items = admin.get("/api/examples").get_json()["items"]
    assert admin_items[0]["created_by_name"] == "김직원" and admin_items[0]["url"].endswith("docId=1")
    meta = staff.get("/api/meta").get_json()
    assert meta["people"]["kim"] == "김직원"
    assert meta["answer_stats"] == [{"username": "kim", "name": "김직원", "today": 1, "week": 1, "total": 1}]
    items = admin.get("/api/questions?status=answered").get_json()["items"]
    assert items[0]["status_by"] == "kim"

    # 직원 정지 → 바로 로그아웃됨
    admin.post("/settings/users", data={"csrf": tok, "action": "toggle", "username": "kim"})
    assert staff.get("/api/meta").status_code == 401
    assert login(app.test_client(), "kim", "pw1234").status_code == 200  # 로그인 실패 (폼 다시 보여줌)

    # 비밀번호 변경 후 다시 사용
    admin.post("/settings/users", data={"csrf": tok, "action": "toggle", "username": "kim"})
    admin.post("/settings/users", data={"csrf": tok, "action": "password", "username": "kim", "password": "newpw99"})
    assert login(app.test_client(), "kim", "newpw99").status_code == 302

    admin.post("/settings/users", data={"csrf": tok, "action": "delete", "username": "kim"})
    assert state.store.list_users() == []
    # 삭제(퇴사)한 직원도 [작업 결과]의 '작업한 사람'에는 이름이 남음
    assert admin.get("/api/meta").get_json()["people"]["kim"] == "김직원"


def test_answer_counted_once_even_if_clicked_twice(server):
    state, _ = server
    state.store.set_status("2", "answered", by="kim")
    state.store.set_status("2", "opened", by="kim")
    state.store.set_status("2", "answered", by="lee")
    stats = state.store.answer_stats()
    assert stats == {"lee": {"today": 1, "week": 1, "total": 1}}


def test_logout_and_open_redirect(server):
    _, app = server
    c = app.test_client()
    tok = csrf_of(c)
    r = c.post("/login?next=//evil.example.com", data={"csrf": tok, "username": "boss", "password": "보스비번!123"})
    assert r.headers["Location"] == "/"
    tok = csrf_of(c, "/settings")
    assert c.post("/logout", data={"csrf": tok}).status_code == 302
    assert c.get("/api/meta").status_code == 401


def test_login_limiter():
    lim = LoginLimiter(max_failures=3, window_seconds=60)
    kim, lee = login_key("10.0.0.1", "kim"), login_key("10.0.0.1", "lee")
    for _ in range(3):
        assert not lim.blocked(kim)
        lim.fail(kim)
    assert lim.blocked(kim) and not lim.blocked(lee)
    assert lim.blocked(login_key("10.0.0.1", " KIM "))  # 로그인할 때처럼 대소문자·공백은 무시
    lim.reset(lee)
    assert lim.blocked(kim)
    lim.reset(kim)
    assert not lim.blocked(kim)


def test_login_limiter_expires_and_forgets(monkeypatch):
    """15분이 지나면 풀리고, 아무 아이디나 넣어 본 기록도 남지 않는다."""
    from jisikin import auth

    now = [1000.0]
    monkeypatch.setattr(auth.time, "monotonic", lambda: now[0])
    lim = LoginLimiter()
    for _ in range(8):
        lim.fail(login_key("ip", "kim"))
    for i in range(50):
        lim.fail(login_key("ip", f"random{i}"))
    now[0] += 899
    assert lim.blocked(login_key("ip", "kim"))
    now[0] += 1
    assert not lim.blocked(login_key("ip", "kim"))
    lim.fail(login_key("ip", "lee"))
    assert list(lim._fails) == [login_key("ip", "lee")]


def test_login_requires_csrf(server):
    _, app = server
    c = app.test_client()
    assert c.post("/login", data={"username": "boss", "password": "보스비번!123"}).status_code == 403


def test_local_mode_has_no_login(tmp_path, monkeypatch):
    monkeypatch.delenv("JISIKIN_ADMIN_PASSWORD", raising=False)
    from jisikin.web import AppState, create_app

    cfg_path = tmp_path / "config.yaml"
    shutil.copyfile(EXAMPLE_CONFIG_PATH, cfg_path)
    app = create_app(AppState(cfg_path, tmp_path / "db.sqlite", data_dir=tmp_path))
    c = app.test_client()
    assert c.get("/").status_code == 200
    assert c.get("/settings").status_code == 200
    assert c.get("/login").status_code == 302
    assert c.get("/api/meta").get_json()["auth"] is False


def test_public_serve_requires_password(monkeypatch, capsys):
    monkeypatch.delenv("JISIKIN_ADMIN_PASSWORD", raising=False)
    from jisikin.__main__ import main

    assert main(["serve", "--host", "0.0.0.0", "--no-browser"]) == 1
    assert "JISIKIN_ADMIN_PASSWORD" in capsys.readouterr().err


def test_daily_goal_per_staff(server):
    """상단에 직원마다 '이름 오늘완료/목표' (0건이어도, 꺼진 계정은 빼고)."""
    from jisikin.auth import hash_password

    state, app = server
    state.store.save_user("kim", "김직원", hash_password("pw1234"))
    state.store.save_user("lee", "이직원", hash_password("pw1234"))
    state.store.save_user("old", "퇴사자", hash_password("pw1234"), active=False)
    staff = app.test_client()
    login(staff, "kim", "pw1234")
    assert staff.post("/api/questions/1/status", json={"status": "answered"}, headers=H).get_json() == {"ok": True}
    from jisikin.social import SocialPost

    state.store.upsert_social(SocialPost(platform="cafe", post_id="cafe:a/1", url="https://cafe.naver.com/a/1", title="작명 문의"), "작명")
    assert staff.post("/api/social/cafe:a%2F1/status", json={"status": "answered"}, headers=H).get_json() == {"ok": True}
    # 직원은 자기 것만
    meta = staff.get("/api/meta").get_json()
    assert [g["name"] for g in meta["goals"]] == ["김직원"]
    kim = {it["channel"]: (it["done"], it["goal"]) for it in meta["goals"][0]["items"]}
    assert kim == {"kin": (1, 30), "cafe": (1, 7), "youtube": (0, 3)}
    other = app.test_client()
    login(other, "lee", "pw1234")
    meta_lee = other.get("/api/meta").get_json()
    assert [g["name"] for g in meta_lee["goals"]] == ["이직원"] and meta_lee["answer_stats"] == []
    # 관리자는 모두
    admin = app.test_client()
    login(admin, "boss", "보스비번!123")
    meta_admin = admin.get("/api/meta").get_json()
    assert [g["name"] for g in meta_admin["goals"]] == ["김직원", "이직원"]
    assert [s["username"] for s in meta_admin["answer_stats"]] == ["kim"]


def test_seen_is_per_staff(server):
    """본 글 표시는 직원마다 따로: 김직원이 본 글이 이직원 목록에선 안 본 글."""
    state, app = server
    from jisikin.auth import hash_password

    for u, n in (("kim", "김직원"), ("lee", "이직원")):
        state.store.save_user(u, n, hash_password("pw1234"))
    kim, lee = app.test_client(), app.test_client()
    assert login(kim, "kim", "pw1234").status_code == 302 and login(lee, "lee", "pw1234").status_code == 302

    def seen(c, **q):
        items = c.get("/api/questions", query_string=q).get_json()["items"]
        return {i["doc_id"]: i["seen"] for i in items}

    assert seen(kim) == {"1": False, "2": False}
    assert kim.post("/api/questions/1/seen", json={}, headers=H).get_json() == {"ok": True, "seen": True}
    assert seen(kim) == {"1": True, "2": False} and seen(lee) == {"1": False, "2": False}
    assert list(seen(kim, unseen="1")) == ["2"]
    # [질문 열기]로 내가 연 글은 본 글, 되돌리면 다시 안 본 글
    lee.post("/api/questions/2/status", json={"status": "opened"}, headers=H)
    assert seen(lee) == {"1": False, "2": True} and seen(kim)["2"] is False
    lee.post("/api/questions/2/seen", json={"seen": False}, headers=H)
    assert seen(lee)["2"] is False and state.store.get("2")["status"] == "opened"
    assert kim.post("/api/questions/999/seen", json={}, headers=H).status_code == 404
    assert kim.post("/api/questions/1/seen", json={}).status_code == 403  # 다른 사이트에서 보낸 요청 막기
