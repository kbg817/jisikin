"""[설정] > [쓰레드 연결하기]: 권한 7개를 이름으로 직접 요청해 토큰을 받고 바로 저장한다.

토큰 생성기로 받은 토큰에 일부 권한이 빠지는 일이 있어서, 쓰레드 로그인 연결(OAuth)로 필요한 권한을 하나씩 지정한다.
순서: 쓰레드 허용 화면 → 돌아온 코드 → 1시간 토큰 → 60일 토큰 → 실제로 담긴 권한 확인 → 저장.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from urllib.parse import urlencode

import requests
from flask import jsonify, redirect, request, session, url_for

from . import config as config_mod
from .social import SocialError, ThreadsClient
from .storage import from_iso, iso, now_kst
from .threads_hub import SCOPE_USES

AUTHORIZE_URL = "https://www.threads.com/oauth/authorize"
CODE_URL = "https://graph.threads.com/oauth/access_token"
LONG_URL = "https://graph.threads.com/access_token"
STATE_MINUTES = 15
RESULT_KEY = "th_connect"


def app_keys() -> tuple[str, str]:
    return os.environ.get("THREADS_APP_ID", "").strip(), os.environ.get("THREADS_APP_SECRET", "").strip()


def authorize_url(app_id: str, redirect_uri: str, state: str) -> str:
    return f"{AUTHORIZE_URL}?" + urlencode({
        "client_id": app_id, "redirect_uri": redirect_uri, "scope": ",".join(SCOPE_USES),
        "response_type": "code", "state": state,
    })


def _token_from(send, what: str, hide: tuple[str, ...]) -> str:
    """토큰을 돌려주는 요청 하나. 실패하면 Meta 가 보낸 말을 그대로 (비밀 값은 가리고) 남긴다."""
    try:
        res = send()
    except requests.RequestException as e:
        raise SocialError(f"{what}: 쓰레드에 연결할 수 없어요 ({e.__class__.__name__}). 잠시 뒤 다시 눌러 주세요.") from e
    try:
        data = res.json()
    except ValueError:
        data = {}
    data = data if isinstance(data, dict) else {}
    token = data.get("access_token")
    if res.status_code == 200 and isinstance(token, str) and token:
        return token
    err = data.get("error") if isinstance(data.get("error"), dict) else {}
    raw = f"{data.get('error_message') or err.get('message') or res.reason} ({err.get('code') or data.get('code') or res.status_code})"
    for h in hide:
        if h:
            raw = raw.replace(h, "•••")
    raise SocialError(f"{what}: Meta 가 거절했어요.", raw=raw[:300])


def get_token(app_id: str, secret: str, redirect_uri: str, code: str, http=None) -> str:
    """허용 화면에서 받은 코드 → 60일 토큰. 60일로 못 바꾸면 1시간짜리는 쓰지 않는다 (잘 되던 토큰을 덮지 않게)."""
    http = http or requests.Session()
    short = _token_from(
        lambda: http.post(CODE_URL, data={
            "client_id": app_id, "client_secret": secret, "grant_type": "authorization_code",
            "redirect_uri": redirect_uri, "code": code,
        }, timeout=30),
        "토큰 받기", (secret, code),
    )
    return _token_from(
        lambda: http.get(LONG_URL, params={
            "grant_type": "th_exchange_token", "client_secret": secret, "access_token": short,
        }, timeout=30),
        "60일 토큰으로 바꾸기", (secret, short),
    )


def inspect(client) -> dict:
    """받은 토큰이 어느 계정 것이고 무슨 권한이 담겼는지. 확인에 실패해도 연결은 유지한다."""
    out = {"username": "", "scopes": None, "raw": ""}
    try:
        out["username"] = client.me().get("username") or ""
    except SocialError as e:
        out["raw"] = e.raw or str(e)
    try:
        scopes = client.token_info().get("scopes")
        out["scopes"] = scopes if isinstance(scopes, list) else None
    except SocialError as e:
        out["raw"] = e.raw or str(e)
    return out


def result_view(store) -> dict | None:
    """[설정] 화면에 보여 줄 마지막 연결 결과."""
    r = store.kv_get(RESULT_KEY)
    if not r:
        return None
    scopes = r.get("scopes")
    items = None if scopes is None else [{"name": k, "use": v, "ok": k in scopes} for k, v in SCOPE_USES.items()]
    return {**r, "items": items, "missing": [i for i in items or [] if not i["ok"]]}


def external_url(app, endpoint: str, **values) -> str:
    """바깥(Meta)에 알려 주는 주소. 클라우드에서는 앞단이 https 를 풀고 넘겨서 서버에는 http 로 보이므로,
    https 로 운영하는 서버(JISIKIN_SECURE_COOKIE=1)면 https 로 적는다 (Meta 는 https 만 받음)."""
    scheme = "https" if app.config["SESSION_COOKIE_SECURE"] else None
    return url_for(endpoint, _external=True, _scheme=scheme, **values)


def read_signed_request(raw: str, secret: str) -> dict | None:
    """Meta 가 보낸 signed_request 확인 (앱 시크릿 코드로 서명). 서명이 다르면 None."""
    try:
        sig, payload = raw.split(".", 1)
        given = base64.urlsafe_b64decode(sig + "=" * (-len(sig) % 4))
        want = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest()
        if not secret or not hmac.compare_digest(given, want):
            return None
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return data if isinstance(data, dict) else None
    except (ValueError, UnicodeError):
        return None


def register(app, state, check_csrf, admin_required) -> None:
    store = state.store

    def back(to: str = "", **result):
        if result:
            store.kv_set(RESULT_KEY, {"at": iso(now_kst()), "ok": False, "error": "", "raw": "", "username": "", "scopes": None, **result})
        if to == "explore":  # 앱 검토용 영어 화면에서 시작한 연결은 그 화면으로
            return redirect(url_for("threads_explore", lang="en"))
        return redirect(url_for("settings", th=1) + "#threads-connect")

    def callback_url() -> str:
        return external_url(app, "threads_connect_callback")

    @app.context_processor
    def inject_connect():
        return {"th_callback": callback_url}

    @app.post("/settings/threads/connect")
    @admin_required
    def threads_connect():
        check_csrf()
        to = "explore" if request.form.get("from") == "explore" else ""
        values = {k: v for k in ("THREADS_APP_ID", "THREADS_APP_SECRET") if (v := (request.form.get(k) or "").strip())}
        if "THREADS_APP_ID" in values and not re.fullmatch(r"\d{5,25}", values["THREADS_APP_ID"]):
            return back(to, error="앱 ID는 숫자만 있어요. 'Threads 앱 ID' 칸의 숫자를 넣어 주세요.")
        if values:
            try:
                config_mod.save_env_values(values, state.env_path)
            except config_mod.ConfigError as e:
                return back(to, error=str(e))
        app_id, secret = app_keys()
        if not (app_id and secret):
            return back(to, error="Threads 앱 ID와 Threads 앱 시크릿 코드를 둘 다 넣어 주세요.")
        redirect_uri = callback_url()
        token = secrets.token_urlsafe(24)
        session["th_connect"] = {"state": token, "redirect": redirect_uri, "until": time.time() + STATE_MINUTES * 60, "to": to}
        return redirect(authorize_url(app_id, redirect_uri, token))

    @app.get("/settings/threads/callback")
    @admin_required
    def threads_connect_callback():
        started = session.pop("th_connect", None) or {}
        to = started.get("to", "")
        given = request.args.get("state") or ""
        if not started.get("state") or not secrets.compare_digest(given.encode(), started["state"].encode()) or time.time() > started["until"]:
            return back(to, error="연결을 시작한 기록과 맞지 않아요. [쓰레드 연결하기]를 다시 눌러 주세요.")
        if request.args.get("error"):
            raw = request.args.get("error_description") or request.args.get("error_reason") or request.args["error"]
            return back(to, error="쓰레드에서 허용하지 않고 돌아왔어요.", raw=raw[:300])
        code = (request.args.get("code") or "").removesuffix("#_")
        if not code:
            return back(to, error="쓰레드가 연결 코드를 주지 않았어요. 다시 눌러 주세요.")
        app_id, secret = app_keys()
        try:
            token = get_token(app_id, secret, started["redirect"], code)
            config_mod.save_env_values({"THREADS_ACCESS_TOKEN": token}, state.env_path)
        except SocialError as e:
            return back(to, error=str(e), raw=e.raw)
        except config_mod.ConfigError as e:
            return back(to, error=str(e))
        store.kv_set("threads_token_refreshed_at", iso(now_kst()))  # 막 받은 토큰은 바로 연장할 필요 없음
        state.log("쓰레드 연결: 새 토큰을 저장했습니다")
        info = inspect(ThreadsClient(token))
        state.trigger("threads")
        return back(to, ok=True, **info)

    @app.post("/settings/threads/callback")
    def threads_disconnected():
        """쓰레드에서 우리 앱을 지우거나 데이터 삭제를 요청하면 Meta 가 부르는 주소 (제거·삭제 콜백 URL).

        로그인 대신 Meta 서명으로 확인한다. 지금 연결된 계정이고 마지막 연결 뒤에 온 것이면 토큰을 없앤다."""
        data = read_signed_request(request.form.get("signed_request", ""), app_keys()[1])
        if data is None:
            return jsonify(error="bad signature"), 400
        user_id = str(data.get("user_id") or "")
        connected = from_iso((store.kv_get(RESULT_KEY) or {}).get("at") or "")
        issued = data.get("issued_at")
        late = connected and isinstance(issued, (int, float)) and issued < connected.timestamp()  # 다시 연결한 뒤 늦게 도착
        if user_id and user_id == str((store.kv_get("th_me") or {}).get("id") or "") and not late:
            config_mod.save_env_values({"THREADS_ACCESS_TOKEN": ""}, state.env_path)
            store.kv_set(RESULT_KEY, {"at": iso(now_kst()), "ok": False, "raw": "", "username": "", "scopes": None,
                                      "error": "쓰레드에서 우리 앱 연결을 지워서 토큰을 없앴어요. 다시 쓰려면 [쓰레드 연결하기]를 눌러 주세요."})
            state.log("쓰레드에서 앱 연결을 지워 토큰을 없앴습니다")
        code = hashlib.sha256(f"{user_id}:{issued}".encode()).hexdigest()[:12]
        return jsonify(url=external_url(app, "privacy") + "#delete", confirmation_code=code)
