"""관리자가 한 영상씩 승인한 글만 가상 PC에 전달한다.

queued → checking(취소 가능) → sending(클릭 직전 한 번만 허용) → sent
전송 허용 뒤 결과를 모르면 uncertain으로 남긴다. 재시도는 원문 확인과 새 승인 후에만 가능하다.
"""
from __future__ import annotations

import hashlib
import hmac
import io
import json
import os
import re
import secrets
import sqlite3
import zipfile
from datetime import timedelta
from pathlib import Path

from flask import current_app, g, jsonify, render_template, request, send_file

from . import auth, clip, clip_ai
from .storage import iso, now_kst

HOST_PLACEHOLDER = "center.invalid"
EXTENSION_FILES = ("manifest.json", "popup.html", "popup.css", "popup.js", "worker.js", "clip_page.js")
# clip_device.paused = 0 실행, 1 관리자 재개 대기, 2 구버전 확장 업데이트 대기.
UPDATE_REQUIRED = 2
REASONS = {
    "temporary": "네이버에 ‘일시적인 오류’가 떠서 등록 전에 멈췄어요. 가상 PC에서 [클립 원문 열기]로 확인해 주세요.",
    "login": "가상 PC의 크롬에서 네이버 로그인 상태를 확인해 주세요.",
    "blocked": "로그인이나 추가 인증이 필요하거나 댓글을 쓸 수 없어요. 네이버 화면을 확인해 주세요.",
    "mismatch": "승인한 영상과 채널이 맞는지 확인할 수 없어요.",
    "existing": "같은 내용의 댓글이 보여 멈췄어요. 원문을 확인해 주세요.",
    "page": "댓글 작성 화면을 확인하지 못해 등록을 멈췄어요.",
    "unverified": "등록 여부가 불분명해요. 원문에서 댓글을 확인해 주세요.",
    "expired": "등록 전에 PC 연결이 끊겼어요. 다시 승인해 주세요.",
    "changed": "영상이나 초안이 바뀌었어요. 다시 검토해 주세요.",
    "device": "PC 연결이 변경돼 승인을 취소했어요.",
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS clip_device (
    id INTEGER PRIMARY KEY CHECK(id=1),
    digest TEXT NOT NULL DEFAULT '',
    last_seen TEXT,
    paused INTEGER NOT NULL DEFAULT 0
);
INSERT OR IGNORE INTO clip_device(id) VALUES (1);

CREATE TABLE IF NOT EXISTS clip_approvals (
    media_id TEXT PRIMARY KEY,
    state TEXT NOT NULL,
    revision TEXT NOT NULL,
    source TEXT NOT NULL,
    final TEXT NOT NULL,
    approved_by TEXT NOT NULL,
    approved_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    lease TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_clip_approval_queue ON clip_approvals(state, approved_at);
"""

# 기존 개별 편집 화면과 일반 소셜 API가 같은 DB를 쓴다. 확인 뒤 저장 사이의 경쟁도 막는다.
def setup(store):
    with store._conn() as c:
        c.executescript(SCHEMA)
        for table, columns, key, changed in (
            ("clip_watch", "comments,status,rewrites", "OLD.media_id",
             "NEW.comments IS NOT OLD.comments OR NEW.status<>OLD.status OR NEW.rewrites<>OLD.rewrites"),
            ("social_posts", "draft,status", "substr(OLD.post_id,6)",
             "OLD.platform='clip' AND (NEW.draft IS NOT OLD.draft OR NEW.status IN ('answered','skipped') OR OLD.status='answered')"),
        ):
            c.executescript(f"""
                CREATE TRIGGER IF NOT EXISTS guard_review_{table}
                BEFORE UPDATE OF {columns} ON {table} WHEN ({changed}) BEGIN
                    SELECT RAISE(ABORT,'clip_review_locked') WHERE EXISTS (
                        SELECT 1 FROM clip_approvals WHERE media_id={key} AND state IN ('sending','uncertain','sent'));
                    UPDATE clip_approvals SET state='draft', final='', lease='', reason='changed',
                        revision=hex(randomblob(16)), updated_at=strftime('%Y-%m-%dT%H:%M:%S+09:00','now','+9 hours')
                    WHERE media_id={key} AND state IN ('queued','checking','failed');
                END;
            """)
        c.executescript("""
            CREATE TRIGGER IF NOT EXISTS keep_pending_clips BEFORE DELETE ON social_posts
            WHEN OLD.platform='clip' AND EXISTS (SELECT 1 FROM clip_approvals
                WHERE media_id=substr(OLD.post_id,6) AND state IN ('queued','checking','sending','uncertain'))
            BEGIN SELECT RAISE(IGNORE); END;
        """)


def _digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _device(c, now):
    row = c.execute("SELECT * FROM clip_device").fetchone()
    return dict(paired=bool(row["digest"]), paused=bool(row["paused"]), last_seen=row["last_seen"],
                needs_update=row["paused"] == UPDATE_REQUIRED,
                online=bool(row["last_seen"] and row["last_seen"] >= iso(now - timedelta(minutes=3))))


def _expire(c, now):
    # 끊긴 PC가 다시 시작되어도 이미 클릭했을 수 있는 영상은 재전송하지 않는다.
    stale = iso(now - timedelta(minutes=10))
    for old, new, reason in (("checking", "failed", "expired"), ("sending", "uncertain", "unverified")):
        n = c.execute("""UPDATE clip_approvals SET state=?, reason=?, lease='', updated_at=?
                         WHERE state=? AND updated_at<?""", (new, reason, iso(now), old, stale)).rowcount
        if n and new == "uncertain":
            c.execute("UPDATE clip_device SET paused=1")


_SELECT = """
SELECT w.media_id, w.status AS watch, w.mode, w.summary, w.comments, w.rewrites, w.watched_at,
       p.status, p.author, p.author_url, p.thumbnail, p.title, p.body, p.draft,
       COALESCE(p.topic_product,p.product) AS product, p.first_seen, f.keyword,
       a.source, a.final, a.lease, a.approved_by, a.revision, a.updated_at, a.reason,
       (SELECT digest FROM clip_device WHERE id=1) AS device_digest,
       COALESCE(a.state,'draft') AS state
FROM clip_watch w JOIN social_posts p ON p.post_id='clip:'||w.media_id
LEFT JOIN clip_found f ON f.post_id=p.post_id
LEFT JOIN clip_approvals a ON a.media_id=w.media_id
WHERE p.platform='clip'
"""


def _row(c, mid):
    return c.execute(_SELECT + " AND w.media_id=?", (mid,)).fetchone()


def _source(row):
    # 조회 수, 댓글 수, 열어봄 표시는 바뀌어도 같은 초안이다.
    fields = "media_id author author_url title body product watch comments draft mode summary watched_at rewrites"
    return _digest(json.dumps([row[k] for k in fields.split()], ensure_ascii=False))


def _version(row):
    # 승인 대기에서 PC 확인 단계로 넘어가도 같은 승인은 등록 직전까지 취소할 수 있다.
    stage = "queued" if row["state"] == "checking" else row["state"]
    value = json.dumps([_source(row), stage, row["revision"], row["device_digest"]])
    return hmac.digest(current_app.secret_key.encode(), value.encode(), "sha256").hex()


def _eligible(row, products):
    return (row["watch"] == "done" and row["product"] in products
            and row["status"] in ("new", "opened") and clip.valid_media_id(row["media_id"]))


def _item(r, products, frames=()):
    comments = json.loads(r["comments"])
    return {
        "media_id": r["media_id"], "title": r["title"], "author": r["author"], "thumbnail": r["thumbnail"],
        "url": clip.CLIP_URL.format(r["media_id"]), "keyword": r["keyword"] or "",
        "product": products.get(r["product"], ""), "frames": list(frames), "mode": r["mode"],
        "summary": json.loads(r["summary"]), "version": _version(r), "state": r["state"],
        "comments": {k: clip_ai.plain(comments.get(k) or "") for k in clip_ai.STYLES},
        "text": r["final"] or "", "reason": REASONS.get(r["reason"], ""), "updated_at": r["updated_at"],
    }


def _invalid(text):
    return (not isinstance(text, str) or not text.strip() or len(text) > 3000
            or clip_ai.EXPERIENCE_SLOT in text or "{{" in text or "}}" in text
            or re.search(r"https?://|www\.|[\x00-\x08\x0b-\x1f\x7f]", text, re.I))


def _finish(c, row, at):
    """등록 성공이 확인된 한 건의 완료·실적·예시를 같은 트랜잭션에 기록한다."""
    mid, text, by = row["media_id"], row["final"], row["approved_by"]
    pid = clip.post_id(mid)
    # 한 트랜잭션 안에서 이 함수만 완료 처리를 쓸 수 있도록 한다.
    c.execute("UPDATE clip_approvals SET state='finishing' WHERE media_id=?", (mid,))
    c.execute("""UPDATE social_posts SET status='answered', status_by=?, status_changed_at=?,
                 draft=?, draft_at=?, draft_edited=1 WHERE post_id=?""", (by, at, text, at, pid))
    c.execute("UPDATE clip_approvals SET state='sent', updated_at=?, reason='' WHERE media_id=?", (at, mid))
    c.execute("INSERT INTO activity (doc_id,username,status,at) VALUES (?,?,'answered',?)", (pid, by, at))
    c.execute("""INSERT INTO answer_examples
                 (product,channel,doc_id,title,question,answer,source,edited,created_by,created_at)
                 VALUES (?,'clip_comment',?,?,?,?,'final',1,?,?)
                 ON CONFLICT(doc_id) WHERE doc_id IS NOT NULL DO UPDATE SET
                 answer=excluded.answer, edited=1, created_by=excluded.created_by, created_at=excluded.created_at""",
              (row["product"], pid, row["title"], row["body"][:1000], text, by, at))


def _error(message="상태가 바뀌었어요. 새로고침 후 다시 확인해 주세요.", status=409):
    return jsonify(error=message), status


def _body():
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _admin_action(c, mid, data, products, now):
    row = _row(c, mid)
    if not row:
        return _error("영상을 찾을 수 없어요.", 404)
    if data.get("version") != _version(row):
        return _error()
    action, old, at = data.get("action"), row["state"], iso(now)
    if action == "approve" and old in ("draft", "failed"):
        if not _device(c, now)["paired"]:
            return _error("먼저 가상 PC를 연결해 주세요.")
        if not _eligible(row, products) or not row["author"].strip():
            return _error("채널과 영상 또는 초안을 다시 확인해 주세요.")
        text = data.get("text")
        if _invalid(text):
            return _error("빈칸과 링크, 경험 안내, 강조 표시를 지우고 3,000자 이내로 써 주세요.", 400)
        c.execute("""INSERT OR REPLACE INTO clip_approvals
                     (media_id, state, revision, source, final, approved_by, approved_at, updated_at)
                     VALUES (?,'queued',?,?,?,?,?,?)""",
                  (mid, secrets.token_hex(16), _source(row), text.strip(), g.user["username"], at, at))
    elif (action == "cancel" and old in ("queued", "checking")) or (action == "not_sent" and old == "uncertain"):
        c.execute("""UPDATE clip_approvals SET state='draft', lease='', reason='', revision=?, updated_at=?
                     WHERE media_id=?""", (secrets.token_hex(16), at, mid))
    elif action == "confirmed" and old == "uncertain":
        _finish(c, row, at)
    else:
        return _error()
    frames = [r[0] for r in c.execute("SELECT idx FROM clip_frames WHERE media_id=? ORDER BY idx", (mid,))]
    return jsonify(item=_item(_row(c, mid), products, frames))


def _pause(c, now, reason=1):
    c.execute("UPDATE clip_device SET paused=?", (reason,))
    c.execute("UPDATE clip_approvals SET state='queued', lease='', updated_at=? WHERE state='checking'", (iso(now),))


def _configure(c, action, now):
    token = ""
    if action in ("pair", "disconnect"):
        if action == "pair":
            token = secrets.token_urlsafe(32)
        c.execute("UPDATE clip_device SET digest=?, last_seen=NULL, paused=0", (_digest(token) if token else "",))
        c.execute("""UPDATE clip_approvals SET state='draft', lease='', revision=hex(randomblob(16)),
                     updated_at=?, reason='device' WHERE state IN ('queued','checking')""", (iso(now),))
        c.execute("""UPDATE clip_approvals SET state='uncertain', lease='', updated_at=?, reason='unverified'
                     WHERE state='sending'""", (iso(now),))
    elif action in ("pause", "resume"):
        if _device(c, now)["needs_update"]:
            return _error("가상 PC의 확장 프로그램을 업데이트한 뒤 연결을 확인해 주세요.")
        if action == "pause":
            _pause(c, now)
        else:
            c.execute("UPDATE clip_device SET paused=0")
    else:
        return _error("지원하지 않는 요청이에요.", 400)
    return jsonify(device=_device(c, now), **({"token": token} if token else {}))


def _poll(c, products, now):
    if _device(c, now)["paused"]:
        return jsonify(job=None, paused=True)
    if c.execute("SELECT 1 FROM clip_approvals WHERE state IN ('checking','sending')").fetchone():
        return jsonify(job=None, paused=False)
    rows = c.execute(_SELECT + " AND a.state='queued' ORDER BY a.approved_at,a.rowid").fetchall()
    for r in rows:
        mid = r["media_id"]
        if not _eligible(r, products) or r["source"] != _source(r):
            c.execute("""UPDATE clip_approvals SET state='draft', reason='changed', final='', updated_at=?,
                         revision=hex(randomblob(16)) WHERE media_id=?""", (iso(now), mid))
            continue
        lease = secrets.token_urlsafe(24)
        c.execute("UPDATE clip_approvals SET state='checking', lease=?, updated_at=? WHERE media_id=?",
                  (lease, iso(now), mid))
        return jsonify(paused=False, job=dict(media_id=mid, url=clip.CLIP_URL.format(mid), text=r["final"],
                                              lease=lease, author=r["author"], author_url=r["author_url"]))
    return jsonify(job=None, paused=False)


def _report(c, op, data, products, now):
    mid = data.get("media_id")
    if not isinstance(mid, str) or not clip.valid_media_id(mid):
        return _error("영상 번호를 확인해 주세요.", 400)
    r = _row(c, mid)
    if not r or not r["lease"] or data.get("lease") != r["lease"]:
        return _error()
    state, at = r["state"], iso(now)
    if op == "begin":
        if (state != "checking" or _device(c, now)["paused"] or data.get("text") != r["final"]
                or not _eligible(r, products) or _source(r) != r["source"]):
            return _error()
        c.execute("UPDATE clip_approvals SET state='sending', updated_at=? WHERE media_id=?", (at, mid))
        return jsonify(ok=True)

    status, code = data.get("status"), data.get("code")
    if status == "sent" and state == "sent":
        return jsonify(ok=True)  # 결과 통신만 재시도한 경우
    if status == "sent" and state == "sending":
        _finish(c, r, at)
    elif (state == "checking" and status == "failed") or (state == "sending" and status in ("failed", "uncertain")):
        if state == "sending":
            status, code = "uncertain", "unverified"
        elif code not in ("login", "blocked", "page", "existing", "mismatch", "temporary"):
            code = "page"
        c.execute("""UPDATE clip_approvals SET state=?, lease='', reason=?, updated_at=?
                     WHERE media_id=?""", (status, code, at, mid))
        if code in ("login", "blocked", "unverified", "page", "temporary"):
            c.execute("UPDATE clip_device SET paused=1")
    else:
        return _error()
    return jsonify(ok=True)


def register(app, state, require_api_header, admin_required):
    store = state.store
    setup(store)

    def products():
        return {p["id"]: p["name"] for p in clip.clip_products(state.cfg, store)}

    def locked_response():
        return _error("등록 중이거나 결과가 기록된 영상이에요. 관리자 화면의 [댓글 검토 · 등록]에서 확인해 주세요.")

    @app.before_request
    def protect_review():
        if request.endpoint in ("clip_review_list", "clip_review_device", "clip_review_change", "clip_device_request"):
            if not auth.auth_enabled():
                return _error("가상 PC를 사용하려면 센터의 관리자 로그인을 먼저 설정해 주세요.", 403)
            return None
        # 오래 열린 기존 탭에서 재작성 비용이 들거나 완료 내역을 덮어쓰지 않도록 한다.
        args = request.view_args or {}
        if request.endpoint in ("api_clip_watch", "api_clip_rewrite", "api_clip_draft_save", "api_clip_status"):
            mid = args["media_id"]
        elif (request.endpoint in ("api_social_status", "api_social_draft", "api_social_draft_save")
              and args["post_id"].startswith("clip:")):
            mid = clip.media_of(args["post_id"])
        else:
            return None
        with store._conn() as c:
            if c.execute("""SELECT 1 FROM clip_approvals WHERE media_id=?
                            AND state IN ('sending','uncertain','sent')""", (mid,)).fetchone():
                return locked_response()

    @app.errorhandler(sqlite3.IntegrityError)
    def locked(error):
        if str(error) != "clip_review_locked":
            raise error
        return locked_response()

    @app.after_request
    def no_cache_review(response):
        if request.path.startswith(("/api/clip/review", "/api/clip/device", "/clip/review")):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/clip/review")
    @admin_required
    def clip_review_page():
        return render_template("clip_review.html")

    @app.get("/clip/review/extension.zip")
    @admin_required
    def clip_review_extension():
        root = Path(__file__).resolve().parents[1] / "clip_extension"
        # 배포 서버 설정으로만 목적지를 정한다. 요청의 Host나 사용자 입력을 사용하지 않는다.
        center = (os.getenv("RENDER_EXTERNAL_URL") or "https://" + os.getenv("RENDER_EXTERNAL_HOSTNAME", "")).rstrip("/")
        if not re.fullmatch(r"https://[a-z0-9-]+[.]onrender[.]com", center):
            return _error("센터의 Render 주소 설정을 확인해 주세요.", 503)
        host = center.removeprefix("https://")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for filename in EXTENSION_FILES:
                source = (root / filename).read_text(encoding="utf-8")
                z.writestr(filename, source.replace(HOST_PLACEHOLDER, host))
        buf.seek(0)
        return send_file(buf, mimetype="application/zip", as_attachment=True, download_name="clip-review.zip")

    @app.get("/api/clip/review")
    @admin_required
    def clip_review_list():
        active, now = products(), now_kst()
        since = iso(now - timedelta(days=clip.settings(store)["days"]))
        with store._conn() as c:
            _expire(c, now)
            rows = c.execute(_SELECT + """
                AND (a.state IN ('queued','checking','sending','uncertain','failed')
                     OR (a.state='sent' AND a.updated_at>=?)
                     OR (w.status='done' AND p.status IN ('new','opened')
                         AND COALESCE(p.published_at,p.first_seen)>=?))
                ORDER BY COALESCE(a.updated_at,w.watched_at,p.first_seen) DESC""", (since, since)).fetchall()
            device = _device(c, now)
            frames = {}
            for i in range(0, len(rows), 500):
                ids = [row["media_id"] for row in rows[i:i + 500]]
                params = ",".join("?" for _ in ids)
                for r in c.execute(f"""SELECT media_id,idx FROM clip_frames WHERE media_id IN ({params})
                                        ORDER BY media_id,idx""", ids):
                    frames.setdefault(r["media_id"], []).append(r["idx"])
        items = [_item(r, active, frames.get(r["media_id"], ())) for r in rows
                 if _eligible(r, active) or r["state"] in ("uncertain", "sending", "sent", "checking", "queued")]
        return jsonify(items=items, device=device)

    @app.post("/api/clip/review/device")
    @admin_required
    def clip_review_device():
        require_api_header()
        with store._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            now = now_kst()
            _expire(c, now)
            return _configure(c, _body().get("action"), now)

    @app.post("/api/clip/review/<mid>")
    @admin_required
    def clip_review_change(mid):
        require_api_header()
        active = products()
        with store._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            now = now_kst()
            _expire(c, now)
            return _admin_action(c, mid, _body(), active, now)

    @app.post("/api/clip/device/<op>")
    def clip_device_request(op):
        # PC에는 전용 코드만 준다. 관리자 쿠키나 네이버 로그인 정보는 받지 않는다.
        header = request.headers.get("Authorization", "")
        if not re.fullmatch(r"Bearer [A-Za-z0-9_-]{43}", header):
            return _error("가상 PC 연결 코드를 확인해 주세요.", 401)
        token_hash = _digest(header.removeprefix("Bearer "))
        # 인증 전에는 제품 정보를 읽거나 쓰기 잠금을 잡지 않는다.
        def valid(c):
            return secrets.compare_digest(token_hash, c.execute("SELECT digest FROM clip_device").fetchone()[0])

        with store._conn() as c:
            if not valid(c):
                return _error("가상 PC 연결 코드를 확인해 주세요.", 401)
        active = products() if op in ("poll", "begin") else {}
        with store._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            if not valid(c):  # 도중에 PC를 바꾸거나 해제한 경우
                return _error("가상 PC 연결 코드를 확인해 주세요.", 401)
            now = now_kst()
            _expire(c, now)
            c.execute("UPDATE clip_device SET last_seen=?", (iso(now),))
            if op == "ping":
                return jsonify(ok=True, paused=_device(c, now)["paused"])
            data = _body()
            # 구버전은 새 주소를 거부한다. 배포 직전에 받은 작업도 등록 전이라면 대기로 돌린다.
            if op in ("poll", "begin") and data.get("viewer") != "shorts":
                _pause(c, now, UPDATE_REQUIRED)
                if op == "begin":
                    return _error("가상 PC의 확장 프로그램을 업데이트해 주세요.")
                return jsonify(job=None, paused=True)
            if op == "poll":
                # 업데이트 후에도 관리자가 대기 목록을 확인하고 재개할 때까지 정지 상태를 유지한다.
                c.execute("UPDATE clip_device SET paused=1 WHERE paused=?", (UPDATE_REQUIRED,))
                return _poll(c, active, now)
            if op in ("begin", "result"):
                return _report(c, op, data, active, now)
            return _error("알 수 없는 요청이에요.", 404)
