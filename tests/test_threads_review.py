"""Meta 앱 검토 준비: [직접 찾기], 심사용 계정, 개인정보처리방침, 앱 제거 알림, 삭제 요청."""
import base64
import hashlib
import hmac
import json
import os
import shutil
import time
from datetime import timedelta

import pytest

from jisikin import auth, threads_connect as tc, threads_hub as hub, threads_review as tr
from jisikin.config import EXAMPLE_CONFIG_PATH
from jisikin.social import SocialError, SocialPost
from jisikin.storage import now_kst

H = {"X-Jisikin": "1"}
OK = ("threads_explore", "api_explore_search", "api_explore_profile")


def post(pid, author, body="토마토 키우기"):
    return SocialPost(platform="threads", post_id=f"th:{pid}", url=f"https://www.threads.com/@{author}/post/{pid}",
                      body=body, author=author, published_at=now_kst())


class FakeThreads:
    def __init__(self):
        self.asked = []

    def search(self, q, since, limit=25, search_type="RECENT"):
        self.asked.append((q, search_type))
        return [post("1", "brand"), post("2", "someone")]

    def profile_lookup(self, name):
        if name != "threads":
            raise SocialError("권한이 없어요", raw="Application does not have permission (10)")
        return {"username": "threads", "name": "Threads", "biography": "Say more", "follower_count": 1234, "is_verified": True}

    def profile_posts(self, name, limit=25):
        return [post("9", name)]


@pytest.fixture
def web(tmp_path, monkeypatch):
    from jisikin.web import AppState, create_app

    monkeypatch.setenv("JISIKIN_ADMIN_PASSWORD", "boss-pass-1")
    monkeypatch.setenv("JISIKIN_ADMIN_USER", "boss")
    for k in ("THREADS_ACCESS_TOKEN", "THREADS_APP_ID", "THREADS_APP_SECRET"):
        monkeypatch.setenv(k, "")
    cfg_path = tmp_path / "config.yaml"
    shutil.copyfile(EXAMPLE_CONFIG_PATH, cfg_path)
    state = AppState(cfg_path, tmp_path / "db.sqlite", env_path=tmp_path / ".env", data_dir=tmp_path)
    fake = FakeThreads()
    monkeypatch.setattr(state, "threads_client", lambda: fake)
    state.store.kv_set("th_me", {"id": "77", "username": "brand"})
    state.store.save_user("kim", "김직원", auth.hash_password("kim-pass-1"))
    return state, create_app(state), fake


def csrf(client, path):
    return client.get(path).get_data(as_text=True).split('name="csrf" value="')[1].split('"')[0]


def login(app, name, password, query=""):
    c = app.test_client()
    r = c.post("/login" + query, data={"csrf": csrf(c, "/login"), "username": name, "password": password})
    return c, r


def test_reviewer_sees_only_the_explore_screen(web):
    state, app, _ = web
    pw = auth.reset_reviewer(state.store)
    assert pw not in json.dumps(state.store.kv_get(auth.REVIEWER_KEY))
    c, r = login(app, auth.REVIEWER_NAME, pw, "?lang=en&next=/threads/explore?lang%3Den")
    assert r.headers["Location"].startswith("/threads/explore")
    page = c.get("/threads/explore").get_data(as_text=True)
    assert "Find on Threads" in page and "@brand" in page
    assert "검색어 관리" not in page and "settings/threads/connect" not in page and "/keywords" not in page

    # 서버의 모든 주소를 하나씩: 허용한 것 말고는 열리지 않는다
    checked = 0
    for rule in app.url_map.iter_rules():
        if rule.endpoint in tr.REVIEWER_ENDPOINTS:
            continue
        path = rule.build({a: 1 for a in rule.arguments}, append_unknown=False)
        for method in rule.methods & {"GET", "POST"}:
            res = c.open(path[1] if path else rule.rule, method=method, headers=H, json={} if method == "POST" else None)
            blocked = res.status_code == 403 or (res.status_code == 302 and res.headers["Location"] == "/threads/explore")
            assert blocked, (method, rule.rule, res.status_code)
            checked += 1
    assert checked > 60

    r = c.post("/api/threads/explore/search", json={"q": "토마토"}, headers=H)
    assert [(i["author"], i["own"]) for i in r.get_json()["items"]] == [("brand", True), ("someone", False)]


def test_reviewer_is_cut_off_when_reset_or_turned_off(web):
    state, app, _ = web
    first, _ = login(app, auth.REVIEWER_NAME, auth.reset_reviewer(state.store))
    pw = auth.reset_reviewer(state.store)
    assert first.post("/api/threads/explore/search", json={"q": "a"}, headers=H).status_code == 401
    second, _ = login(app, auth.REVIEWER_NAME, pw)
    assert second.get("/threads/explore").status_code == 200
    admin, _ = login(app, "boss", "boss-pass-1")
    admin.post("/settings/review/account", data={"csrf": csrf(admin, "/settings/review"), "act": "off"})
    assert second.get("/threads/explore").status_code == 302
    c, r = login(app, auth.REVIEWER_NAME, pw)
    assert r.status_code == 200 and "맞지 않습니다" in r.get_data(as_text=True)


def test_explore_for_staff_and_errors(web):
    state, app, fake = web
    c, _ = login(app, "kim", "kim-pass-1")
    assert "직접 찾기" in c.get("/threads/explore").get_data(as_text=True)
    assert c.post("/api/threads/explore/search", json={"q": "a"}).status_code == 403  # 다른 사이트에서 부른 요청
    assert c.post("/api/threads/explore/search", json={"q": "  "}, headers=H).status_code == 400
    c.post("/api/threads/explore/search", json={"q": "토마토", "sort": "top"}, headers=H)
    assert fake.asked == [("토마토", "TOP")]
    d = c.post("/api/threads/explore/profile", json={"username": "https://www.threads.com/@threads"}, headers=H).get_json()
    assert d["profile"]["followers"] == 1234 and len(d["items"]) == 1
    assert all(v["ok"] for v in tr.tried_view(state.store).values())
    r = c.post("/api/threads/explore/profile", json={"username": "nobody"}, headers=H)
    assert r.status_code == 400 and "permission" in r.get_json()["raw"]
    assert c.get("/settings/review").status_code == 403


def test_tried_expires_after_30_days(web):
    state, _, _ = web
    state.store.kv_set(tr.TRIED_KEY, {"search": (now_kst() - timedelta(days=31)).isoformat()})
    assert tr.tried_view(state.store)["search"]["ok"] is False


def test_privacy_is_public_after_admin_fills_it(web):
    _, app, _ = web
    guest = app.test_client()
    assert guest.get("/privacy").status_code == 404
    admin, _ = login(app, "boss", "boss-pass-1")
    tok = csrf(admin, "/settings/review")
    assert admin.post("/settings/review/info", data={"csrf": tok, "company": "가나다", "email": "잘못"}).status_code == 400
    assert admin.post("/settings/review/info", data={"csrf": tok, "company": "가나다 <b>", "email": "help@example.com"}).status_code == 302
    page = guest.get("/privacy").get_data(as_text=True)
    assert "가나다 &lt;b&gt;" in page and "mailto:help@example.com" in page and 'id="delete"' in page and 'id="terms"' in page
    kit = admin.get("/settings/review").get_data(as_text=True)
    assert "threads_profile_discovery" in kit and "/privacy#delete" in kit


def test_password_is_shown_once_inside_the_guide(web):
    _, app, _ = web
    admin, _ = login(app, "boss", "boss-pass-1")
    tok = csrf(admin, "/settings/review")
    admin.post("/settings/review/info", data={"csrf": tok, "company": "가나다", "email": "help@example.com"})
    page = admin.post("/settings/review/account", data={"csrf": tok, "act": "new"}).get_data(as_text=True)
    pw = page.split("Password: ")[1].split("\n")[0]
    assert login(app, auth.REVIEWER_NAME, pw)[1].status_code == 302
    assert pw not in admin.get("/settings/review").get_data(as_text=True)


def signed(secret, **data):
    payload = base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()
    sig = base64.urlsafe_b64encode(hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest()).rstrip(b"=").decode()
    return f"{sig}.{payload}"


def test_removing_the_app_on_threads_drops_the_token(web, monkeypatch):
    state, app, _ = web
    guest = app.test_client()
    url = "/settings/threads/callback"
    monkeypatch.setenv("THREADS_ACCESS_TOKEN", "TOKEN")
    now = int(time.time())
    assert guest.post(url, data={"signed_request": signed("", user_id="77", issued_at=now)}).status_code == 400  # 시크릿이 없을 때
    monkeypatch.setenv("THREADS_APP_SECRET", "s3cret")
    for bad in ("", "x.y", "é.é", signed("other", user_id="77", issued_at=now)):
        assert guest.post(url, data={"signed_request": bad}).status_code == 400
    # 다른 계정이거나, 다시 연결하기 전에 보낸 알림이면 토큰을 그대로 둔다
    state.store.kv_set(tc.RESULT_KEY, {"at": now_kst().isoformat(), "ok": True})
    guest.post(url, data={"signed_request": signed("s3cret", user_id="88", issued_at=now + 60)})
    guest.post(url, data={"signed_request": signed("s3cret", user_id="77", issued_at=now - 600)})
    assert os.environ["THREADS_ACCESS_TOKEN"] == "TOKEN"
    r = guest.post(url, data={"signed_request": signed("s3cret", user_id="77", issued_at=now + 60)})
    assert r.get_json()["confirmation_code"] and r.get_json()["url"].endswith("/privacy#delete")
    assert not os.environ.get("THREADS_ACCESS_TOKEN")


def test_forget_user_deletes_and_stays_deleted(web):
    state, app, fake = web
    store = state.store
    hub.setup(store)
    fake.oembed = lambda url: {}
    hub.import_link(store, fake, "https://www.threads.com/@Someone/post/abc", "tarot", "지울 글")
    store.upsert_social(post("5", "someone"), "토마토")
    store.upsert_social(post("6", "other"), "토마토")
    admin, _ = login(app, "boss", "boss-pass-1")
    r = admin.post("/settings/review/forget", data={"csrf": csrf(admin, "/settings/review"), "username": "@someone"})
    assert "2개를 지웠어요" in r.get_data(as_text=True)
    assert store.get_social("th:5") is None and store.get_social("th:6")
    left = hub.drop_forgotten(store, [post("5", "Someone"), post("6", "other"), {"username": "someone"}, {"username": None}])
    assert len(left) == 2
    with pytest.raises(ValueError):
        hub.import_link(store, fake, "https://www.threads.com/@someone/post/abc", "tarot", "지울 글")


def test_connect_from_english_screen_returns_there(web, monkeypatch):
    state, app, _ = web
    monkeypatch.setattr(state, "trigger", lambda *a, **k: True)
    admin, _ = login(app, "boss", "boss-pass-1")
    tok = csrf(admin, "/settings")
    r = admin.post("/settings/threads/connect", data={"csrf": tok, "from": "explore"})
    assert r.headers["Location"] == "/threads/explore?lang=en"
    monkeypatch.setenv("THREADS_APP_ID", "123456789")
    monkeypatch.setenv("THREADS_APP_SECRET", "s3cret")
    assert "Reconnect with Threads" in admin.get("/threads/explore?lang=en").get_data(as_text=True)
    r = admin.post("/settings/threads/connect", data={"csrf": tok, "from": "explore"})
    assert "oauth/authorize" in r.headers["Location"]
    assert admin.get("/settings/threads/callback?error=access_denied").headers["Location"] == "/threads/explore?lang=en"


def test_one_person_failing_login_does_not_lock_others(web):
    _, app, _ = web
    for _ in range(9):
        _, r = login(app, "kim", "wrong-pass")
    assert "너무 많" in r.get_data(as_text=True)
    assert login(app, "boss", "boss-pass-1")[1].status_code == 302
