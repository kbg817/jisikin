"""로그인 — 서버에 올려 여러 명이 쓸 때만 켜진다.

JISIKIN_ADMIN_PASSWORD 환경변수가 있으면 로그인이 필요해진다. (PC 에서 혼자 쓸 때는 필요 없음)
- 관리자: 아이디 JISIKIN_ADMIN_USER (기본 admin) / 비밀번호 JISIKIN_ADMIN_PASSWORD
- 직원: 관리자가 [설정] → 직원 계정에서 만든다 (DB 에 비밀번호 해시로 저장)
"""
from __future__ import annotations

import os
import re
import secrets
import threading
import time
from pathlib import Path

from werkzeug.security import check_password_hash, generate_password_hash

LOCAL_USER = {"username": "", "name": "", "role": "admin"}
USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{1,19}$")
MIN_PASSWORD = 6
REVIEWER_KEY = "meta_reviewer"
REVIEWER_NAME = "meta-review"


def auth_enabled() -> bool:
    return bool(os.environ.get("JISIKIN_ADMIN_PASSWORD", "").strip())


def admin_username() -> str:
    return os.environ.get("JISIKIN_ADMIN_USER", "").strip().lower() or "admin"


def hash_password(password: str) -> str:
    return generate_password_hash(password)


def normalize_username(username: str | None) -> str:
    return (username or "").strip().lower()


def authenticate(store, username: str, password: str) -> dict | None:
    username = normalize_username(username)
    password = password or ""
    if not username or not password:
        return None
    if username == admin_username():
        expected = os.environ.get("JISIKIN_ADMIN_PASSWORD", "").strip()
        if expected and secrets.compare_digest(password.encode(), expected.encode()):
            return {"username": username, "name": "관리자", "role": "admin"}
        return None
    user = store.get_user(username)
    if user and user["active"] and check_password_hash(user["password_hash"], password):
        return {"username": user["username"], "name": user["name"], "role": "staff"}
    reviewer = store.kv_get(REVIEWER_KEY)
    if reviewer and username == reviewer["username"] and check_password_hash(reviewer["password_hash"], password):
        return {"username": username, "name": "Meta reviewer", "role": "reviewer", "key": reviewer["key"]}
    return None


def reset_reviewer(store) -> str:
    """Meta 앱 검토 담당자 계정을 새로 만들고 비밀번호를 돌려준다 (저장은 해시만). 쓰레드 [직접 찾기] 화면만 볼 수 있다."""
    password = secrets.token_urlsafe(9)
    store.kv_set(REVIEWER_KEY, {"username": REVIEWER_NAME, "password_hash": hash_password(password), "key": secrets.token_hex(8)})
    return password


def reviewer_valid(store, user: dict) -> bool:
    """비밀번호를 새로 만들거나 계정을 끄면, 이미 로그인한 심사 계정도 바로 끊긴다."""
    reviewer = store.kv_get(REVIEWER_KEY)
    return bool(reviewer) and reviewer["key"] == user.get("key")


def secret_key(data_dir: Path) -> str:
    """세션 쿠키 서명 키. 환경변수가 없으면 데이터 폴더에 한 번 만들어 계속 쓴다."""
    env = os.environ.get("JISIKIN_SECRET_KEY", "").strip()
    if env:
        return env
    path = Path(data_dir) / "secret_key"
    try:
        if path.exists():
            return path.read_text(encoding="utf-8").strip()
        path.parent.mkdir(parents=True, exist_ok=True)
        key = secrets.token_urlsafe(32)
        path.write_text(key, encoding="utf-8")
        return key
    except OSError:
        return secrets.token_urlsafe(32)


def login_key(ip: str | None, username: str | None) -> tuple[str, str]:
    """로그인 실패를 세는 기준: 주소 + 아이디.

    클라우드(Render)에서는 모든 접속자가 앞단 주소 하나로 보인다 (waitress 가 X-Forwarded-For 를 지움).
    주소로만 세면 한 사람이 틀려도 모두 막히고, 그 헤더를 믿으면 접속자가 꾸며서 제한을 피할 수 있어서 아이디를 함께 센다.
    아이디는 로그인할 때와 똑같이 다듬는다 (대소문자·공백만 바꿔 제한을 피하지 못하게).
    """
    return ip or "?", normalize_username(username)[:64]


class LoginLimiter:
    """같은 기준(login_key)으로 비밀번호를 여러 번 틀리면 잠시 막는다."""

    def __init__(self, max_failures: int = 8, window_seconds: int = 900):
        self.max_failures = max_failures
        self.window = window_seconds
        self._fails: dict[tuple[str, str], list[float]] = {}
        self._swept = time.monotonic()
        self._lock = threading.Lock()

    def _recent(self, key: tuple[str, str]) -> list[float]:
        now = time.monotonic()
        return [t for t in self._fails.get(key, []) if now - t < self.window]

    def _sweep(self) -> None:
        """아이디는 아무 글자나 보낼 수 있으니, 시간이 지난 기록은 1분에 한 번 지워 쌓이지 않게 한다."""
        now = time.monotonic()
        if now - self._swept >= 60:
            self._swept = now
            self._fails = {k: v for k, v in self._fails.items() if now - v[-1] < self.window}

    def blocked(self, key: tuple[str, str]) -> bool:
        with self._lock:
            return len(self._recent(key)) >= self.max_failures

    def fail(self, key: tuple[str, str]) -> None:
        with self._lock:
            self._sweep()
            self._fails[key] = [*self._recent(key), time.monotonic()]

    def reset(self, key: tuple[str, str]) -> None:
        with self._lock:
            self._fails.pop(key, None)
