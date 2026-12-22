"""외부 공개 모드를 실제 서버 프로그램(waitress)으로 켜서 확인한다.

Flask 테스트 클라이언트는 waitress 를 거치지 않아, waitress 가 X-Forwarded-* 를 지워서 생기는 일이 드러나지 않는다.
여기서는 모든 요청이 127.0.0.1 에서 오므로, 직원 모두가 Render 앞단 주소 하나로 보이는 실제 서버와 같은 상황이 된다.
"""
import http.client
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import pytest

from jisikin.auth import hash_password
from jisikin.storage import Store

pytest.importorskip("waitress")

ROOT = Path(__file__).resolve().parent.parent
HOST = "center.example"
ADMIN = ("boss", "admin-pw-123")
MAX_FAILURES = 8
BLOCKED = "로그인 시도가 너무 많습니다"
WRONG = "아이디 또는 비밀번호가 맞지 않습니다"


class Browser:
    """쿠키를 기억하는 접속자 한 명. ip 는 앞단이 X-Forwarded-For 로 알려 주는 접속자 주소."""

    def __init__(self, port: int, ip: str = "203.0.113.10"):
        self.port, self.ip, self.cookie = port, ip, ""

    def request(self, method, path, data=None, headers=None):
        h = {"Host": HOST, "X-Forwarded-For": self.ip, "X-Forwarded-Proto": "https", **(headers or {})}
        if self.cookie:
            h["Cookie"] = self.cookie
        if data is not None:
            h["Content-Type"] = "application/x-www-form-urlencoded"
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        try:
            conn.request(method, path, urlencode(data) if data is not None else None, h)
            r = conn.getresponse()
            body = r.read().decode("utf-8")
        finally:
            conn.close()
        for value in r.headers.get_all("Set-Cookie") or []:
            self.cookie = value.split(";")[0]
        return r.status, r.headers, body

    def csrf(self, path="/login"):
        return self.request("GET", path)[2].split('name="csrf" value="')[1].split('"')[0]

    def login(self, username, password, headers=None):
        """'ok' / 'wrong' / 'blocked'"""
        status, _, body = self.request(
            "POST", "/login", {"csrf": self.csrf(), "username": username, "password": password}, headers)
        if status == 302:
            return "ok"
        assert status == 200
        return "blocked" if BLOCKED in body else "wrong" if WRONG in body else body


@pytest.fixture
def port(tmp_path):
    """Dockerfile 과 같은 방법으로 켠 서버 (python -m jisikin serve --no-browser, JISIKIN_HOST=0.0.0.0)."""
    store = Store(tmp_path / "jisikin.db")
    for username, name in (("kim", "김직원"), ("lee", "이직원")):
        store.save_user(username, name, hash_password(f"{username}-pw-123"))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        free = s.getsockname()[1]
    env = {
        **os.environ, "JISIKIN_DATA_DIR": str(tmp_path), "JISIKIN_HOST": "0.0.0.0", "PORT": str(free),
        "JISIKIN_SECURE_COOKIE": "1", "JISIKIN_ADMIN_USER": ADMIN[0], "JISIKIN_ADMIN_PASSWORD": ADMIN[1],
        "PYTHONIOENCODING": "utf-8",
    }
    log = tmp_path / "server.log"
    with log.open("wb") as out:
        proc = subprocess.Popen([sys.executable, "-m", "jisikin", "serve", "--no-browser", "--no-collect"],
                                cwd=ROOT, env=env, stdout=out, stderr=subprocess.STDOUT)
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                status, headers, _ = Browser(free).request("GET", "/healthz")
                break
            except OSError:
                if proc.poll() is not None or time.monotonic() > deadline:
                    pytest.fail("서버가 켜지지 않았습니다:\n" + log.read_text(encoding="utf-8", errors="replace"))
                time.sleep(0.1)
        assert status == 200 and headers["Server"] == "waitress"  # Flask 기본 서버로 켜졌으면 확인하는 뜻이 없음
        yield free
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def test_one_person_blocked_does_not_block_others(port):
    kim, lee = Browser(port, "203.0.113.10"), Browser(port, "203.0.113.20")
    assert [kim.login("kim", "틀림") for _ in range(MAX_FAILURES)] == ["wrong"] * MAX_FAILURES
    assert kim.login("kim", "kim-pw-123") == "blocked"  # 제한은 살아 있음: 맞는 비밀번호도 15분은 안 됨
    assert lee.login("lee", "lee-pw-123") == "ok"
    assert Browser(port, "203.0.113.30").login(*ADMIN) == "ok"
    assert kim.login("kim", "kim-pw-123") == "blocked"  # 다른 사람이 로그인해도 풀리지 않음


def test_limit_cannot_be_dodged(port):
    """주소를 꾸민 헤더를 매번 바꾸거나 아이디를 다르게 적어도 같은 사람으로 센다."""
    names = ["boss", "BOSS", " boss", "Boss "]
    for i in range(MAX_FAILURES):
        fake = f"198.51.100.{i}"
        headers = {"X-Forwarded-For": f"{fake}, 10.0.0.{i}", "Forwarded": f"for={fake}", "X-Real-IP": fake,
                   "CF-Connecting-IP": fake, "True-Client-IP": fake}
        assert Browser(port).login(names[i % len(names)], f"guess{i}", headers) == "wrong"
    assert Browser(port, "192.0.2.77").login(*ADMIN, {"X-Forwarded-For": "192.0.2.78", "Forwarded": "for=192.0.2.79"}) == "blocked"


@pytest.mark.parametrize("extra", [{}, {"X-Forwarded-Host": "evil.example", "X-Forwarded-Port": "8443", "Forwarded": "host=evil.example"}])
def test_threads_callback_address_is_unchanged(port, extra):
    """Meta 에 등록해 둔 쓰레드 콜백 주소: 접속 주소 그대로여야 하고, 꾸민 헤더로 바뀌면 안 된다."""
    want = f"https://{HOST}/settings/threads/callback"
    boss = Browser(port)
    assert boss.login(*ADMIN) == "ok"
    page = boss.request("GET", "/settings", headers=extra)[2]
    assert f'id="th-callback">{want}<' in page
    status, headers, _ = boss.request(
        "POST", "/settings/threads/connect",
        {"csrf": boss.csrf("/settings"), "THREADS_APP_ID": "123456789", "THREADS_APP_SECRET": "x1"}, extra)
    assert status == 302
    assert parse_qs(urlparse(headers["Location"]).query)["redirect_uri"] == [want]
