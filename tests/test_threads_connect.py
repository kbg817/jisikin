"""[설정] > [쓰레드 연결하기]: 권한 7개 요청 → 토큰 저장 → 받은 권한 표시."""
import os
import shutil
from urllib.parse import parse_qs, urlparse

import pytest

from jisikin import config as config_mod, threads_connect as tc
from jisikin.config import EXAMPLE_CONFIG_PATH
from jisikin.threads_hub import SCOPE_USES

BASE = "https://center.example"


class Resp:
    def __init__(self, status, data):
        self.status_code, self._data, self.reason = status, data, "ERR"

    def json(self):
        return self._data


class Meta:
    """가짜 Meta: 코드 → 1시간 토큰 → 60일 토큰 → 권한 조회."""

    def __init__(self, scopes=None, code=None, long=None):
        self.scopes = list(SCOPE_USES) if scopes is None else scopes
        self.code = code or Resp(200, {"access_token": "SHORT", "user_id": 1})
        self.long = long or Resp(200, {"access_token": "LONG", "expires_in": 5184000})
        self.calls = []

    def post(self, url, data=None, timeout=None):
        self.calls.append((url, data))
        return self.code

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, params))
        if url == tc.LONG_URL:
            return self.long
        if url.endswith("/debug_token"):
            return Resp(200, {"data": {"scopes": self.scopes}})
        return Resp(200, {"id": "1", "username": "brand"})


@pytest.fixture
def web(tmp_path, monkeypatch):
    from jisikin.web import AppState, create_app

    cfg_path = tmp_path / "config.yaml"
    shutil.copyfile(EXAMPLE_CONFIG_PATH, cfg_path)
    state = AppState(cfg_path, tmp_path / "db.sqlite", env_path=tmp_path / ".env", data_dir=tmp_path)
    ran = []
    monkeypatch.setattr(state, "trigger", lambda kind="collect", *a, **k: ran.append(kind) or True)
    # 저장한 키가 다른 테스트로 새지 않게
    for k in ("THREADS_ACCESS_TOKEN", "THREADS_APP_ID", "THREADS_APP_SECRET"):
        monkeypatch.setenv(k, "")
    return state, create_app(state).test_client(), ran


def _csrf(client):
    return client.get("/settings", base_url=BASE).get_data(as_text=True).split('name="csrf" value="')[1].split('"')[0]


def _start(client, app_id="123456789", secret="s3cret"):
    r = client.post("/settings/threads/connect", base_url=BASE,
                    data={"csrf": _csrf(client), "THREADS_APP_ID": app_id, "THREADS_APP_SECRET": secret})
    return r.headers["Location"]


def _finish(client, monkeypatch, meta, **args):
    monkeypatch.setattr(tc.requests, "Session", lambda: meta)
    r = client.get("/settings/threads/callback", base_url=BASE, query_string=args)
    assert r.status_code == 302 and "th=1" in r.headers["Location"]
    return client.get("/settings?th=1", base_url=BASE).get_data(as_text=True)


def test_connect_requests_all_scopes_and_saves_long_token(web, monkeypatch):
    state, client, ran = web
    url = urlparse(_start(client))
    q = {k: v[0] for k, v in parse_qs(url.query).items()}
    assert f"{url.scheme}://{url.netloc}{url.path}" == tc.AUTHORIZE_URL
    assert q["scope"].split(",") == list(SCOPE_USES) and len(SCOPE_USES) == 7
    assert q["client_id"] == "123456789" and q["redirect_uri"] == f"{BASE}/settings/threads/callback"

    meta = Meta()
    page = _finish(client, monkeypatch, meta, code="CODE", state=q["state"])
    assert meta.calls[0][1]["redirect_uri"] == q["redirect_uri"] and meta.calls[0][1]["code"] == "CODE"
    assert os.environ["THREADS_ACCESS_TOKEN"] == "LONG" and "THREADS_ACCESS_TOKEN=LONG" in state.env_path.read_text(encoding="utf-8")
    assert "@brand 계정에 연결했어요. 권한 7개를 모두 받았어요." in page and ran == ["threads"]
    assert "s3cret" not in page and "LONG" not in page and "SHORT" not in page
    # 같은 주소로 다시 들어오면 (새로고침) 한 번 쓴 기록이라 받지 않음
    assert "연결을 시작한 기록과 맞지 않아요" in _finish(client, monkeypatch, meta, code="CODE", state=q["state"])


def test_connect_shows_missing_scopes(web, monkeypatch):
    _, client, _ = web
    st = parse_qs(urlparse(_start(client)).query)["state"][0]
    got = [s for s in SCOPE_USES if s not in ("threads_keyword_search", "threads_profile_discovery")]
    page = _finish(client, monkeypatch, Meta(scopes=got), code="C", state=st)
    assert "권한 2개를 못 받았어요" in page and "✕ 남의 글 찾기" in page and "✓ 답글 보기" in page


@pytest.mark.parametrize("meta, args, says", [
    (Meta(), {"code": "C", "state": "WRONG"}, "연결을 시작한 기록과 맞지 않아요"),
    (Meta(), {"error": "access_denied", "error_description": "The user denied"}, "The user denied"),
    (Meta(code=Resp(400, {"error_message": "Invalid client_secret s3cret", "code": 400})), {"code": "C"}, "Invalid client_secret ••• (400)"),
    (Meta(long=Resp(400, {"error": {"message": "cannot exchange SHORT", "code": 100}})), {"code": "C"}, "cannot exchange ••• (100)"),
])
def test_connect_failure_keeps_old_token(web, monkeypatch, meta, args, says):
    state, client, ran = web
    config_mod.save_env_values({"THREADS_ACCESS_TOKEN": "OLD"}, state.env_path)
    st = parse_qs(urlparse(_start(client)).query)["state"][0]
    page = _finish(client, monkeypatch, meta, **{"state": st, **args})
    assert "연결하지 못했어요" in page and says in page
    assert os.environ["THREADS_ACCESS_TOKEN"] == "OLD" and ran == []


def test_connect_checks_input_and_csrf(web):
    _, client, _ = web
    assert client.post("/settings/threads/connect", data={}).status_code == 403
    assert "/settings?th=1" in _start(client, app_id="내 앱")
    assert "앱 ID는 숫자만 있어요" in client.get("/settings?th=1").get_data(as_text=True)
    assert "/settings?th=1" in _start(client, secret="")
    assert "둘 다 넣어 주세요" in client.get("/settings?th=1").get_data(as_text=True)


def test_connect_is_admin_only(tmp_path, monkeypatch):
    from jisikin.web import AppState, create_app

    monkeypatch.setenv("JISIKIN_ADMIN_PASSWORD", "pw-for-test")
    cfg_path = tmp_path / "config.yaml"
    shutil.copyfile(EXAMPLE_CONFIG_PATH, cfg_path)
    client = create_app(AppState(cfg_path, tmp_path / "db.sqlite", env_path=tmp_path / ".env", data_dir=tmp_path)).test_client()
    for r in (client.post("/settings/threads/connect"), client.get("/settings/threads/callback?code=C&state=S")):
        assert r.status_code == 302 and "/login" in r.headers["Location"]


def test_saved_threads_token_wins_over_server_env(tmp_path, monkeypatch):
    """Render 환경변수에 예전 토큰이 있어도, 서버가 다시 켜질 때 [설정]에서 저장한 토큰을 쓴다."""
    path = tmp_path / ".env"
    path.write_text("THREADS_ACCESS_TOKEN=NEW\nYOUTUBE_API_KEY=SAVED\n", encoding="utf-8")
    monkeypatch.setenv("THREADS_ACCESS_TOKEN", "OLD")
    monkeypatch.setenv("YOUTUBE_API_KEY", "SERVER")
    config_mod.load_env(path)
    assert os.environ["THREADS_ACCESS_TOKEN"] == "NEW" and os.environ["YOUTUBE_API_KEY"] == "SERVER"


def test_callback_is_https_behind_cloud_proxy(tmp_path, monkeypatch):
    """Render 처럼 앞단이 https 를 풀어 http 로 넘겨도, 보여 주는 주소와 Meta 에 보내는 주소가 모두 https."""
    from jisikin.web import AppState, create_app

    monkeypatch.setenv("JISIKIN_SECURE_COOKIE", "1")
    for k in ("THREADS_APP_ID", "THREADS_APP_SECRET"):
        monkeypatch.setenv(k, "")
    cfg_path = tmp_path / "config.yaml"
    shutil.copyfile(EXAMPLE_CONFIG_PATH, cfg_path)
    client = create_app(AppState(cfg_path, tmp_path / "db.sqlite", env_path=tmp_path / ".env", data_dir=tmp_path), behind_proxy=True).test_client()
    want = f"{BASE}/settings/threads/callback"
    plain = BASE.replace("https://", "http://")
    page = client.get("/settings", base_url=plain).get_data(as_text=True)
    assert f'id="th-callback">{want}<' in page
    tok = page.split('name="csrf" value="')[1].split('"')[0]
    r = client.post("/settings/threads/connect", base_url=plain, data={"csrf": tok, "THREADS_APP_ID": "123456789", "THREADS_APP_SECRET": "x1"})
    assert parse_qs(urlparse(r.headers["Location"]).query)["redirect_uri"] == [want]
