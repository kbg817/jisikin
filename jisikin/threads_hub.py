"""[쓰레드] 칸: 인기 글 모아 보기(벤치마킹) · 댓글 달 글 · 내 글 숫자 · 답글함 · 예약 올리기.

- 인기 글: 주제(찾을 말 묶음)마다 쓰레드 '인기순(TOP)' 검색을 하루 두 번(오전·오후) 해서 순위를 쌓는다.
  여러 날 계속 보이면 '꾸준히 인기', 새로 나타나 위에 있으면 '급상승'.
  다른 사람 글의 좋아요·조회수는 API 가 주지 않으므로, 인기순 검색에 몇 번·며칠 나왔는지로 인기를 본다.
- 댓글 달 글: 주제의 찾을 말로 '최신순(RECENT)' 검색 → social_posts(기존 쓰레드 글 표)에 쌓고 그 제품으로 묶는다.
- 내 글: 내 계정 글·숫자(조회·좋아요·답글)·팔로워를 매시간 저장, 예약 글을 시간에 맞춰 올린다.
- 답글함: 내 글에 달린 답글을 모아 '사려는 질문'을 먼저 보여 준다.

쓰레드 제품: 설정 파일의 제품 + 이 화면에서만 쓰는 제품(th_products, 예: 파파로운 한우칩).
"""
from __future__ import annotations

import difflib
import json
import re
import secrets
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Callable

from .config import AppConfig, threads_token
from .social import SocialError, SocialPost, ThreadsBudget, ThreadsClient, oembed_text, social_matcher
from .storage import KST, Store, from_iso, iso, now_kst

TH_SCHEMA = """
-- 쓰레드 칸에서만 쓰는 제품 (설정 파일에 없는 제품)
CREATE TABLE IF NOT EXISTS th_products (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    info        TEXT NOT NULL DEFAULT '',       -- AI 가 읽는 제품 정보 (여기에 없는 사실은 [ ] 칸으로 비움)
    color       TEXT NOT NULL DEFAULT '#b45309',
    created_at  TEXT NOT NULL
);
-- 주제: 제품마다 '찾을 말' 묶음. 인기 글·댓글 달 글을 이 말로 찾는다
CREATE TABLE IF NOT EXISTS th_topics (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    product     TEXT NOT NULL,
    name        TEXT NOT NULL,
    keywords    TEXT NOT NULL DEFAULT '[]',
    exclude     TEXT NOT NULL DEFAULT '[]',     -- 이 말이 들어간 글은 빼고 봄 (공구, 협찬 등)
    use_popular INTEGER NOT NULL DEFAULT 1,
    use_comment INTEGER NOT NULL DEFAULT 1,
    enabled     INTEGER NOT NULL DEFAULT 1,
    created_by  TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL
);
-- 인기 글 (남의 글). 검색으로 찾은 글 + 주소로 넣은 글 + 지켜보는 계정 글
CREATE TABLE IF NOT EXISTS th_popular (
    post_id      TEXT PRIMARY KEY,               -- th:<글 id> / link:<글 코드>
    url          TEXT NOT NULL,
    body         TEXT NOT NULL DEFAULT '',
    author       TEXT NOT NULL DEFAULT '',
    media_type   TEXT NOT NULL DEFAULT '',
    published_at TEXT,
    has_replies  INTEGER,
    source       TEXT NOT NULL DEFAULT 'search', -- search / link / watch
    product      TEXT,                           -- 주소로 넣은 글·지켜보는 계정 글의 제품 (검색 글은 주제로 앎)
    hidden       INTEGER NOT NULL DEFAULT 0,     -- [안 볼래요]
    analysis     TEXT,                           -- AI 가 뜯어본 이유 (JSON)
    analysis_at  TEXT,
    first_seen   TEXT NOT NULL,
    last_seen    TEXT NOT NULL
);
-- 인기순 검색에서 몇 위였는지 (하루 두 번: 'YYYY-MM-DD AM' / 'YYYY-MM-DD PM')
CREATE TABLE IF NOT EXISTS th_ranks (
    post_id   TEXT NOT NULL,
    topic_id  INTEGER NOT NULL,
    keyword   TEXT NOT NULL,
    slot      TEXT NOT NULL,
    rank      INTEGER NOT NULL,
    PRIMARY KEY (post_id, topic_id, keyword, slot)
);
CREATE INDEX IF NOT EXISTS idx_th_ranks_topic ON th_ranks(topic_id, slot);
CREATE TABLE IF NOT EXISTS th_seen (
    username TEXT NOT NULL,
    post_id  TEXT NOT NULL,
    at       TEXT NOT NULL,
    PRIMARY KEY (username, post_id)
);
CREATE TABLE IF NOT EXISTS th_firstlines (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    product    TEXT NOT NULL,
    line       TEXT NOT NULL,
    post_id    TEXT,
    created_by TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS th_watch (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    product    TEXT NOT NULL,
    username   TEXT NOT NULL,
    created_by TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    checked_at TEXT,
    error      TEXT NOT NULL DEFAULT '',
    UNIQUE (product, username)
);
-- [우리 글로 바꿔 쓰기] 초안
CREATE TABLE IF NOT EXISTS th_drafts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    product     TEXT NOT NULL,
    post_id     TEXT,                            -- 참고한 인기 글
    text        TEXT NOT NULL DEFAULT '',        -- AI 가 마지막으로 쓴 글
    final_text  TEXT NOT NULL DEFAULT '',        -- 복사·올릴 때의 글 (직접 고친 글)
    created_by  TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    copied_at   TEXT
);
-- 내 쓰레드 글과 숫자 (매시간 저장)
CREATE TABLE IF NOT EXISTS th_my_posts (
    media_id    TEXT PRIMARY KEY,
    text        TEXT NOT NULL DEFAULT '',
    permalink   TEXT NOT NULL DEFAULT '',
    timestamp   TEXT,
    views       INTEGER,
    likes       INTEGER,
    replies     INTEGER,
    reposts     INTEGER,
    quotes      INTEGER,
    shares      INTEGER,
    insights_at TEXT,
    origin      TEXT NOT NULL DEFAULT 'direct',  -- bench: 벤치마킹(바꿔 쓰기)한 글 / direct: 그냥 쓴 글
    draft_id    INTEGER,
    product     TEXT
);
CREATE TABLE IF NOT EXISTS th_followers (
    date  TEXT PRIMARY KEY,
    count INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS th_scheduled (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    product     TEXT,
    text        TEXT NOT NULL,
    run_at      TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'wait',    -- wait / done / fail / cancel
    media_id    TEXT,
    error       TEXT NOT NULL DEFAULT '',
    draft_id    INTEGER,
    created_by  TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL
);
-- 내 글에 달린 답글
CREATE TABLE IF NOT EXISTS th_replies (
    reply_id     TEXT PRIMARY KEY,
    media_id     TEXT NOT NULL,
    my_post_text TEXT NOT NULL DEFAULT '',
    username     TEXT NOT NULL DEFAULT '',
    text         TEXT NOT NULL DEFAULT '',
    timestamp    TEXT,
    permalink    TEXT NOT NULL DEFAULT '',
    buy          INTEGER NOT NULL DEFAULT 0,     -- 1: 사려는 질문 (어디서 사요, 가격, 몇 살부터 등)
    status       TEXT NOT NULL DEFAULT 'new',    -- new / answered / later
    draft        TEXT,
    answered_at  TEXT,
    answered_by  TEXT,
    answer_id    TEXT,
    first_seen   TEXT NOT NULL
);
"""

SEED_MARK = "migration:2026-12-threads-hub-seed"
SEED_PRODUCT = {"id": "paparoun", "name": "파파로운 한우칩", "color": "#b45309"}
SEED_TOPIC = {
    "name": "아이 고기 고민",
    "keywords": ["고기 안 먹는 아이", "아기 고기", "편식", "아이 반찬 고민", "아이 간식 추천", "고기 씹기 싫어해요"],
}

POPULAR_RESULTS = 25          # 인기순 검색 한 번에 볼 글 수
POPULAR_DAYS = 7              # 인기순 검색 범위 (최근 며칠 글)
STEADY_DAYS = 3               # 이만큼 다른 날에 보이면 '꾸준히 인기'
RISING_DAYS = 2               # 처음 본 지 이 안이고
RISING_RANK = 5               # 지금 이 순위 안이면 '급상승'
AUTO_ANALYZE = 3              # 제품마다 위쪽 인기 글 몇 개는 AI 가 미리 뜯어봄
INSIGHTS_HOURS = 3            # 내 글 숫자를 다시 가져오는 간격
MY_POSTS_DAYS = 30            # 이보다 오래된 내 글은 숫자를 더 가져오지 않음
FORGOTTEN_KEY = "th_forgotten"  # 삭제를 요청한 사람들의 쓰레드 아이디
REPLY_POSTS_DAYS = 14         # 이 안에 올린 내 글의 답글만 가져옴
BENCH_SIMILARITY = 0.6        # 바꿔 쓰기 초안과 이만큼 비슷하면 '벤치마킹한 글'
DEFAULT_HOUR = 21             # 반응 좋은 시간을 아직 모를 때 예약 시각 (밤 9시)
MIN_POSTS_FOR_HOUR = 5        # 반응 좋은 시간은 내 글이 이만큼은 있어야 계산
MAX_KEYWORDS = 12
MAX_TEXT = 500                # 쓰레드 글자 수 한도

_WORRY_RE = re.compile(r"고민|스트레스|걱정|속상|힘들|안\s?먹|편식|어떡|어쩌|미치겠|답답|ㅠ|ㅜ")
_ASK_RE = re.compile(r"\?|있을까요|있나요|어떻게|뭐가 좋|추천|하나요|인가요|할까요|알려|될까요|괜찮을까")
_BUY_RE = re.compile(
    r"어디서\s?(사|구매|구입|팔)|살\s?수|사고\s?싶|구매|구입|주문|가격|얼마|파나요|판매|링크|어디\s?제품|"
    r"몇\s?(살|개월)|개월부터|살부터|먹여도|먹어도\s?되|성분|알레르기|배송|택배"
)
_THREADS_URL_RE = re.compile(r"^https?://(?:www\.)?threads\.(?:net|com)/@([\w.]+)/post/([\w-]+)")


# ---------------------------------------------------------------- 준비 · 기본값

def setup(store: Store) -> None:
    """표 만들기 + 처음 한 번 기본 제품·주제 (파파로운 한우칩 / 아이 고기 고민)."""
    if getattr(store, "_th_ready", False):
        return
    with store._conn() as c:
        c.executescript(TH_SCHEMA)
    store._th_ready = True
    if store.kv_get(SEED_MARK):
        return
    now_s = iso(now_kst())
    with store._conn() as c:
        if not c.execute("SELECT 1 FROM th_products WHERE id=?", (SEED_PRODUCT["id"],)).fetchone():
            c.execute(
                "INSERT INTO th_products (id, name, info, color, created_at) VALUES (?,?,?,?,?)",
                (SEED_PRODUCT["id"], SEED_PRODUCT["name"], "", SEED_PRODUCT["color"], now_s),
            )
        c.execute(
            """INSERT INTO th_topics (product, name, keywords, exclude, use_popular, use_comment, enabled, created_at)
               VALUES (?,?,?,?,1,1,1,?)""",
            (SEED_PRODUCT["id"], SEED_TOPIC["name"], json.dumps(SEED_TOPIC["keywords"], ensure_ascii=False), "[]", now_s),
        )
    store.kv_set(SEED_MARK, now_s)
    if not store.kv_get("th_account_product"):
        store.kv_set("th_account_product", SEED_PRODUCT["id"])


def make_client(store: Store) -> ThreadsClient | None:
    token = threads_token()
    return ThreadsClient(token, budget=ThreadsBudget(store)) if token else None


def _clean_list(values, limit: int = MAX_KEYWORDS, max_len: int = 30) -> list[str]:
    out: list[str] = []
    for v in values or []:
        v = " ".join(str(v).split())[:max_len]
        if v and v not in out:
            out.append(v)
    return out[:limit]


def _json(value, default):
    try:
        return json.loads(value) if value else default
    except ValueError:
        return default


# ---------------------------------------------------------------- 제품

def threads_products(store: Store) -> list[dict]:
    setup(store)
    with store._conn() as c:
        return [dict(r) for r in c.execute("SELECT * FROM th_products ORDER BY created_at, id")]


def all_products(cfg: AppConfig, store: Store) -> list[dict]:
    """쓰레드 칸 제품: 쓰레드 전용 제품 먼저, 그다음 설정 파일 제품."""
    out = [
        {"id": p["id"], "name": p["name"], "color": p["color"], "info": p["info"], "threads_only": True, "youtube_guide": ""}
        for p in threads_products(store)
    ]
    ids = {p["id"] for p in out}
    out += [
        {"id": p.id, "name": p.name, "color": p.color, "info": p.answer_guide, "threads_only": False,
         "youtube_guide": p.youtube_guide}
        for p in cfg.products if p.id not in ids
    ]
    return out


def find_product(cfg: AppConfig, store: Store, product_id: str | None) -> dict | None:
    return next((p for p in all_products(cfg, store) if p["id"] == product_id), None)


def save_product(store: Store, name: str, info: str = "", color: str = "", product_id: str | None = None) -> str:
    setup(store)
    name = " ".join((name or "").split())[:40]
    if not name:
        raise ValueError("제품 이름을 넣어 주세요")
    info = (info or "").strip()[:3000]
    color = color if re.fullmatch(r"#[0-9a-fA-F]{6}", color or "") else "#b45309"
    with store._conn() as c:
        if product_id:
            if not c.execute("UPDATE th_products SET name=?, info=?, color=? WHERE id=?", (name, info, color, product_id)).rowcount:
                raise LookupError("제품을 찾을 수 없습니다")
            return product_id
        pid = "th" + secrets.token_hex(3)
        c.execute(
            "INSERT INTO th_products (id, name, info, color, created_at) VALUES (?,?,?,?,?)",
            (pid, name, info, color, iso(now_kst())),
        )
        return pid


def delete_product(store: Store, product_id: str) -> bool:
    setup(store)
    with store._conn() as c:
        gone = c.execute("DELETE FROM th_products WHERE id=?", (product_id,)).rowcount > 0
        if gone:
            ids = [r[0] for r in c.execute("SELECT id FROM th_topics WHERE product=?", (product_id,))]
            c.execute("DELETE FROM th_topics WHERE product=?", (product_id,))
            for tid in ids:
                c.execute("DELETE FROM th_ranks WHERE topic_id=?", (tid,))
            c.execute("DELETE FROM th_watch WHERE product=?", (product_id,))
        return gone


def account_product(store: Store) -> str:
    """내 쓰레드 계정이 파는 제품 (내 글·답글함의 AI 초안에 씀)."""
    return store.kv_get("th_account_product") or SEED_PRODUCT["id"]


# ---------------------------------------------------------------- 주제

def _topic_row(r) -> dict:
    d = dict(r)
    d["keywords"] = _json(d.get("keywords"), [])
    d["exclude"] = _json(d.get("exclude"), [])
    for k in ("use_popular", "use_comment", "enabled"):
        d[k] = bool(d[k])
    return d


def topics(store: Store, product: str | None = None, enabled_only: bool = False) -> list[dict]:
    setup(store)
    sql, args = "SELECT * FROM th_topics", []
    where = []
    if product:
        where.append("product=?")
        args.append(product)
    if enabled_only:
        where.append("enabled=1")
    if where:
        sql += " WHERE " + " AND ".join(where)
    with store._conn() as c:
        return [_topic_row(r) for r in c.execute(sql + " ORDER BY id", args)]


def get_topic(store: Store, topic_id: int) -> dict | None:
    setup(store)
    with store._conn() as c:
        r = c.execute("SELECT * FROM th_topics WHERE id=?", (topic_id,)).fetchone()
    return _topic_row(r) if r else None


def save_topic(store: Store, data: dict, by: str = "", topic_id: int | None = None) -> int:
    setup(store)
    name = " ".join(str(data.get("name") or "").split())[:30]
    keywords = _clean_list(data.get("keywords"))
    exclude = _clean_list(data.get("exclude"), limit=20)
    product = str(data.get("product") or "")
    if not name:
        raise ValueError("주제 이름을 넣어 주세요")
    if not keywords:
        raise ValueError("찾을 말을 한 개 이상 넣어 주세요")
    if not product:
        raise ValueError("제품을 골라 주세요")
    use_popular, use_comment = bool(data.get("use_popular", True)), bool(data.get("use_comment", True))
    if not (use_popular or use_comment):
        raise ValueError("인기 글이나 댓글 달 글 중 하나는 골라 주세요")
    vals = (product, name, json.dumps(keywords, ensure_ascii=False), json.dumps(exclude, ensure_ascii=False),
            int(use_popular), int(use_comment))
    with store._conn() as c:
        if topic_id:
            if not c.execute(
                "UPDATE th_topics SET product=?, name=?, keywords=?, exclude=?, use_popular=?, use_comment=? WHERE id=?",
                (*vals, topic_id),
            ).rowcount:
                raise LookupError("주제를 찾을 수 없습니다")
            return topic_id
        return c.execute(
            """INSERT INTO th_topics (product, name, keywords, exclude, use_popular, use_comment, enabled, created_by, created_at)
               VALUES (?,?,?,?,?,?,1,?,?)""",
            (*vals, by, iso(now_kst())),
        ).lastrowid


def set_topic_enabled(store: Store, topic_id: int, enabled: bool) -> bool:
    setup(store)
    with store._conn() as c:
        return c.execute("UPDATE th_topics SET enabled=? WHERE id=?", (int(enabled), topic_id)).rowcount > 0


def delete_topic(store: Store, topic_id: int) -> bool:
    setup(store)
    with store._conn() as c:
        c.execute("DELETE FROM th_ranks WHERE topic_id=?", (topic_id,))
        return c.execute("DELETE FROM th_topics WHERE id=?", (topic_id,)).rowcount > 0


def _excluded(text: str, words: list[str]) -> bool:
    low = (text or "").lower()
    return any(w.lower() in low for w in words if w)


# ---------------------------------------------------------------- 인기 글

def slot_of(now: datetime) -> str:
    return f"{now:%Y-%m-%d} {'AM' if now.hour < 12 else 'PM'}"


def _count_owner(out: dict, posts: list, my_username: str) -> None:
    """검색이 돌려준 글이 내 글뿐인지 남의 글도 있는지 센다 (앱 검토 전에는 Meta 가 내 글만 줌)."""
    out["received"] += len(posts)
    out["own"] += sum(1 for p in posts if my_username and p.author == my_username)


def _upsert_popular(c, post: SocialPost, now_s: str, source: str = "search", product: str | None = None) -> bool:
    row = c.execute("SELECT post_id FROM th_popular WHERE post_id=?", (post.post_id,)).fetchone()
    if row is None:
        c.execute(
            """INSERT INTO th_popular (post_id, url, body, author, media_type, published_at, has_replies, source, product,
                                       first_seen, last_seen)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (post.post_id, post.url, post.body, post.author, post.media_type or "", iso(post.published_at),
             None if post.has_replies is None else int(post.has_replies), source, product, now_s, now_s),
        )
        return True
    c.execute(
        """UPDATE th_popular SET last_seen=?, body=CASE WHEN length(?) > length(body) THEN ? ELSE body END,
                  has_replies=COALESCE(?, has_replies), media_type=CASE WHEN ?='' THEN media_type ELSE ? END
           WHERE post_id=?""",
        (now_s, post.body, post.body, None if post.has_replies is None else int(post.has_replies),
         post.media_type or "", post.media_type or "", post.post_id),
    )
    return False


def collect_popular(store: Store, client, log: Callable[[str], None], now: datetime | None = None,
                    my_username: str = "") -> dict:
    """인기순 검색: 주제의 찾을 말마다 오전·오후 한 번씩. 이번 칸(slot)에 이미 찾은 말은 건너뜀."""
    setup(store)
    now = now or now_kst()
    slot = slot_of(now)
    state = store.kv_get("th_popular_slot") or {}
    done = set(state.get("done") or []) if state.get("slot") == slot else set()
    out = {"searches": 0, "posts": 0, "new": 0, "error": "", "raw": "", "reason": "", "received": 0, "own": 0}
    since = now - timedelta(days=POPULAR_DAYS)
    for t in topics(store, enabled_only=True):
        if not t["use_popular"]:
            continue
        for kw in t["keywords"]:
            key = f"{t['id']}|{kw}"
            if key in done:
                continue
            try:
                posts = drop_forgotten(store, client.search(kw, since, POPULAR_RESULTS, search_type="TOP"))
            except SocialError as e:
                out.update(error=str(e), raw=e.raw, reason=e.reason)
                log(f"  ! 쓰레드 인기 글 '{kw}' 검색 실패: {e}" + (f" / Meta: {e.raw}" if e.raw else ""))
                if e.fatal:
                    store.kv_set("th_popular_slot", {"slot": slot, "done": sorted(done)})
                    return out
                continue
            out["searches"] += 1
            _count_owner(out, posts, my_username)
            done.add(key)
            now_s = iso(now_kst())
            rank = 0
            with store._conn() as c:
                for p in posts:
                    if p.is_reply or _excluded(p.body, t["exclude"]):
                        continue
                    if my_username and p.author == my_username:
                        continue  # 내 글은 인기 글에서 뺌
                    rank += 1
                    out["posts"] += 1
                    if _upsert_popular(c, p, now_s):
                        out["new"] += 1
                    c.execute(
                        "INSERT OR REPLACE INTO th_ranks (post_id, topic_id, keyword, slot, rank) VALUES (?,?,?,?,?)",
                        (p.post_id, t["id"], kw, slot, rank),
                    )
    store.kv_set("th_popular_slot", {"slot": slot, "done": sorted(done)})
    return out


def local_analysis(body: str, media_type: str) -> dict:
    """AI 없이 바로 알 수 있는 것: 첫 줄, 길이, 사진."""
    text = (body or "").strip()
    lines = [x for x in text.split("\n") if x.strip()]
    n = len(text)
    size = "짧음" if n < 150 else "보통" if n < 350 else "긺"
    media = {
        "IMAGE": "사진 1장", "CAROUSEL_ALBUM": "사진 여러 장", "VIDEO": "영상", "TEXT_POST": "글만",
        "AUDIO": "음성", "REPOST_FACADE": "퍼온 글",
    }.get(media_type or "", "글만" if not media_type else media_type)
    return {"first_line": lines[0][:120] if lines else "", "length": f"{size} · {len(lines)}줄 · {n}자", "media": media}


def list_popular(
    store: Store, product: str, username: str = "", days: int = 7, sort: str = "steady", unseen_only: bool = False,
    now: datetime | None = None,
) -> list[dict]:
    setup(store)
    now = now or now_kst()
    tps = {t["id"]: t for t in topics(store, product=product, enabled_only=True)}
    agg: dict[str, dict] = {}
    latest_slot = ""
    with store._conn() as c:
        if tps:
            ids = list(tps)
            rows = c.execute(
                f"SELECT * FROM th_ranks WHERE topic_id IN ({','.join('?' * len(ids))})", ids
            ).fetchall()
            for r in rows:
                latest_slot = max(latest_slot, r["slot"])
                a = agg.setdefault(r["post_id"], {"days": set(), "topics": set(), "keywords": set(), "slots": {}, "best": 999})
                a["days"].add(r["slot"][:10])
                a["topics"].add(r["topic_id"])
                a["keywords"].add(r["keyword"])
                a["slots"][r["slot"]] = min(a["slots"].get(r["slot"], 999), r["rank"])
                a["best"] = min(a["best"], r["rank"])
        own = c.execute("SELECT post_id FROM th_popular WHERE product=?", (product,)).fetchall()
        for r in own:
            agg.setdefault(r["post_id"], {"days": set(), "topics": set(), "keywords": set(), "slots": {}, "best": 999})
        if not agg:
            return []
        ids = list(agg)
        posts = {}
        for i in range(0, len(ids), 500):
            chunk = ids[i : i + 500]
            for r in c.execute(
                f"SELECT * FROM th_popular WHERE hidden=0 AND post_id IN ({','.join('?' * len(chunk))})", chunk
            ):
                posts[r["post_id"]] = dict(r)
        seen = {r[0] for r in c.execute("SELECT post_id FROM th_seen WHERE username=?", (username,))} if username else set()
        watch = {r[0].lower() for r in c.execute("SELECT username FROM th_watch WHERE product=?", (product,))}
    cutoff = now - timedelta(days=days) if days else None
    out = []
    for pid, p in posts.items():
        a = agg[pid]
        published = from_iso(p.get("published_at")) or from_iso(p.get("first_seen"))
        if cutoff and published and published < cutoff:
            continue
        if unseen_only and pid in seen:
            continue
        rank_now = a["slots"].get(latest_slot) if latest_slot else None
        first = from_iso(p["first_seen"])
        steady = len(a["days"]) >= STEADY_DAYS
        rising = (
            not steady and rank_now is not None and rank_now <= RISING_RANK and first is not None
            and now - first <= timedelta(days=RISING_DAYS)
        )
        first_slot = min(a["slots"]) if a["slots"] else ""
        badges = []
        if steady:
            badges.append({"kind": "steady", "text": "꾸준히 인기"})
        if rising:
            when = "어제" if first and first.date() < now.date() else "오늘"
            badges.append({"kind": "rising", "text": f"급상승 · {when} 처음 보임 → 지금 인기순 {rank_now}위"})
        if rank_now and not rising:
            badges.append({"kind": "rank", "text": f"인기순 {rank_now}위"})
        if len(a["days"]) >= 2:
            badges.append({"kind": "days", "text": f"{len(a['days'])}일째"})
        if len(a["topics"]) >= 2:
            badges.append({"kind": "topics", "text": f"주제 {len(a['topics'])}개에서 함께 보임"})
        if (p.get("author") or "").lower() in watch:
            badges.append({"kind": "watch", "text": "지켜보는 계정"})
        if p["source"] == "link":
            badges.append({"kind": "link", "text": "주소로 넣은 글"})
        analysis = _json(p.get("analysis"), None)
        out.append({
            "post_id": pid, "url": p["url"], "body": p["body"], "author": p["author"], "media_type": p["media_type"],
            "published_at": p["published_at"], "first_seen": p["first_seen"], "has_replies": p["has_replies"],
            "source": p["source"], "badges": badges, "steady": steady, "rising": rising,
            "days": len(a["days"]), "rank_now": rank_now, "best_rank": a["best"] if a["best"] < 999 else None,
            "topics": sorted(tps[t]["name"] for t in a["topics"] if t in tps), "keywords": sorted(a["keywords"]),
            "seen": pid in seen, "local": local_analysis(p["body"], p["media_type"]), "analysis": analysis,
            "_first_slot": first_slot,
        })
    if sort == "recent":
        out.sort(key=lambda x: x["published_at"] or x["first_seen"] or "", reverse=True)
    else:
        # 꾸준히 인기 순: 여러 날 보인 글 → 지금 순위가 높은 글 → 여러 주제에서 보인 글
        out.sort(key=lambda x: (x["days"], -(x["rank_now"] or 99), len(x["topics"]), x["first_seen"] or ""), reverse=True)
    for x in out:
        x.pop("_first_slot", None)
    return out


def popular_post(store: Store, post_id: str) -> dict | None:
    setup(store)
    with store._conn() as c:
        r = c.execute("SELECT * FROM th_popular WHERE post_id=?", (post_id,)).fetchone()
    if not r:
        return None
    d = dict(r)
    d["analysis"] = _json(d.get("analysis"), None)
    d["local"] = local_analysis(d["body"], d["media_type"])
    return d


def save_analysis(store: Store, post_id: str, analysis: dict) -> None:
    with store._conn() as c:
        c.execute(
            "UPDATE th_popular SET analysis=?, analysis_at=? WHERE post_id=?",
            (json.dumps(analysis, ensure_ascii=False), iso(now_kst()), post_id),
        )


def hide_popular(store: Store, post_id: str, hidden: bool = True) -> bool:
    setup(store)
    with store._conn() as c:
        return c.execute("UPDATE th_popular SET hidden=? WHERE post_id=?", (int(hidden), post_id)).rowcount > 0


def mark_seen(store: Store, username: str, post_id: str) -> None:
    setup(store)
    with store._conn() as c:
        c.execute(
            "INSERT OR REPLACE INTO th_seen (username, post_id, at) VALUES (?,?,?)", (username, post_id, iso(now_kst()))
        )


def import_link(store: Store, client, url: str, product: str, text: str = "") -> dict:
    """다른 데서 본 터진 글을 주소로 넣는다. 본문은 oEmbed 로 읽고, 안 되면 붙여 넣은 글을 쓴다."""
    setup(store)
    url = (url or "").strip()
    m = _THREADS_URL_RE.match(url)
    if not m:
        raise ValueError("쓰레드 글 주소를 넣어 주세요 (threads.net/@아이디/post/...)")
    author, code = m.group(1), m.group(2)
    if author.lstrip("@").lower() in (store.kv_get(FORGOTTEN_KEY) or []):
        raise ValueError("삭제를 요청한 분의 글이라 저장하지 않아요.")
    body = (text or "").strip()
    if not body and client is not None:
        try:
            body = oembed_text((client.oembed(url) or {}).get("html") or "")
        except SocialError:
            body = ""
    if not body:
        raise LookupError("글 내용을 읽지 못했어요. 글 내용을 복사해서 아래 칸에 붙여 넣어 주세요.")
    post = SocialPost(platform="threads", post_id=f"link:{code}", url=url.split("?")[0], body=body[:3000], author=author)
    with store._conn() as c:
        _upsert_popular(c, post, iso(now_kst()), source="link", product=product)
        c.execute("UPDATE th_popular SET hidden=0, product=COALESCE(product, ?) WHERE post_id=?", (product, post.post_id))
    return popular_post(store, post.post_id)


# --- 첫 줄 모음

def firstlines(store: Store, product: str) -> list[dict]:
    setup(store)
    with store._conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT * FROM th_firstlines WHERE product=? ORDER BY id DESC LIMIT 200", (product,)
        )]


def add_firstline(store: Store, product: str, line: str, post_id: str | None, by: str) -> int | None:
    setup(store)
    line = " ".join((line or "").split())[:200]
    if not line:
        return None
    with store._conn() as c:
        if c.execute("SELECT 1 FROM th_firstlines WHERE product=? AND line=?", (product, line)).fetchone():
            return None
        return c.execute(
            "INSERT INTO th_firstlines (product, line, post_id, created_by, created_at) VALUES (?,?,?,?,?)",
            (product, line, post_id, by, iso(now_kst())),
        ).lastrowid


def delete_firstline(store: Store, line_id: int) -> bool:
    setup(store)
    with store._conn() as c:
        return c.execute("DELETE FROM th_firstlines WHERE id=?", (line_id,)).rowcount > 0


# --- 지켜보는 계정

def watch_list(store: Store, product: str | None = None) -> list[dict]:
    setup(store)
    sql, args = "SELECT * FROM th_watch", ()
    if product:
        sql, args = sql + " WHERE product=?", (product,)
    with store._conn() as c:
        return [dict(r) for r in c.execute(sql + " ORDER BY id", args)]


def clean_username(text: str) -> str:
    """'@아이디', '아이디', 프로필 주소 → 아이디. 아니면 ValueError."""
    text = (text or "").strip()
    m = re.search(r"threads\.(?:net|com)/@([\w.]+)", text)
    name = (m.group(1) if m else text).lstrip("@")
    if not re.fullmatch(r"[\w.]{1,40}", name):
        raise ValueError("쓰레드 아이디를 넣어 주세요 (예: @아이디)")
    return name


def add_watch(store: Store, product: str, username: str, by: str) -> int:
    setup(store)
    username = clean_username(username)
    with store._conn() as c:
        row = c.execute("SELECT id FROM th_watch WHERE product=? AND username=?", (product, username)).fetchone()
        if row:
            return row["id"]
        return c.execute(
            "INSERT INTO th_watch (product, username, created_by, created_at) VALUES (?,?,?,?)",
            (product, username, by, iso(now_kst())),
        ).lastrowid


def drop_forgotten(store: Store, posts: list) -> list:
    """삭제를 요청한 사람의 글·답글은 다시 저장하지 않는다."""
    gone = set(store.kv_get(FORGOTTEN_KEY) or [])
    if not gone:
        return posts
    return [p for p in posts if ((p.get("username") if isinstance(p, dict) else p.author) or "").lower() not in gone]


def forget_user(store: Store, username: str) -> int:
    """그 사람의 글·답글을 저장소에서 지우고 앞으로도 저장하지 않는다 (개인정보 삭제 요청). 지운 글 수를 돌려준다."""
    setup(store)
    name = clean_username(username).lower()
    store.kv_update(FORGOTTEN_KEY, lambda cur: sorted({*(cur or []), name}), [])
    with store._conn() as c:
        ids = [r["post_id"] for r in c.execute("SELECT post_id FROM th_popular WHERE lower(author)=?", (name,))]
        for pid in ids:
            for table in ("th_ranks", "th_seen", "th_firstlines"):
                c.execute(f"DELETE FROM {table} WHERE post_id=?", (pid,))
        n = c.execute("DELETE FROM th_popular WHERE lower(author)=?", (name,)).rowcount
        n += c.execute("DELETE FROM th_replies WHERE lower(username)=?", (name,)).rowcount
        n += c.execute("DELETE FROM social_posts WHERE platform='threads' AND lower(author)=?", (name,)).rowcount
        c.execute("DELETE FROM th_watch WHERE lower(username)=?", (name,))
    return n


def delete_watch(store: Store, watch_id: int) -> bool:
    setup(store)
    with store._conn() as c:
        return c.execute("DELETE FROM th_watch WHERE id=?", (watch_id,)).rowcount > 0


def scan_watch(store: Store, client, log: Callable[[str], None], now: datetime | None = None) -> dict:
    """지켜보는 계정의 최근 글 (오전·오후 한 번). 권한(threads_profile_discovery)이 없으면 이유만 남김."""
    setup(store)
    now = now or now_kst()
    slot = slot_of(now)
    out = {"posts": 0, "new": 0, "error": ""}
    if store.kv_get("th_watch_slot") == slot:
        return out
    since = now - timedelta(days=POPULAR_DAYS)
    for w in watch_list(store):
        try:
            posts = drop_forgotten(store, client.profile_posts(w["username"], 10))
            err = ""
        except SocialError as e:
            posts, err = [], str(e)
            out["error"] = err
        now_s = iso(now_kst())
        with store._conn() as c:
            c.execute("UPDATE th_watch SET checked_at=?, error=? WHERE id=?", (now_s, err, w["id"]))
            for p in posts:
                if p.is_reply or (p.published_at and p.published_at < since):
                    continue
                out["posts"] += 1
                if _upsert_popular(c, p, now_s, source="watch", product=w["product"]):
                    out["new"] += 1
        if err and "권한" in err:
            break  # 권한이 없으면 다른 계정도 같은 이유로 실패
    store.kv_set("th_watch_slot", slot)
    return out


# ---------------------------------------------------------------- 댓글 달 글

def collect_comment_posts(cfg: AppConfig, store: Store, client, log: Callable[[str], None],
                          now: datetime | None = None, my_username: str = "") -> dict:
    """주제의 찾을 말로 최신 글을 찾아 social_posts 에 쌓고 그 주제의 제품으로 묶는다."""
    setup(store)
    now = now or now_kst()
    out = {"searches": 0, "posts": 0, "new": 0, "error": "", "raw": "", "reason": "", "received": 0, "own": 0}
    since = now - timedelta(days=cfg.settings.social_age_days("threads"))
    touched: list[str] = []
    for t in topics(store, enabled_only=True):
        if not t["use_comment"]:
            continue
        mine: list[str] = []
        for kw in t["keywords"]:
            try:
                posts = drop_forgotten(store, client.search(kw, since, cfg.settings.threads_results, search_type="RECENT"))
            except SocialError as e:
                out.update(error=str(e), raw=e.raw, reason=e.reason)
                log(f"  ! 쓰레드 댓글 달 글 '{kw}' 검색 실패: {e}" + (f" / Meta: {e.raw}" if e.raw else ""))
                if e.fatal:
                    break
                continue
            out["searches"] += 1
            _count_owner(out, posts, my_username)
            for p in posts:
                if p.is_reply or _excluded(p.body, t["exclude"]) or (my_username and p.author == my_username):
                    continue
                out["posts"] += 1
                if store.upsert_social(p, kw):
                    out["new"] += 1
                mine.append(p.post_id)
        if mine:
            store.set_topic_product(mine, t["product"])
            touched += mine
        if out["error"] and "권한" in out["error"]:
            break
    if touched:
        store.classify_social(social_matcher(cfg), touched)
    return out


def comment_tags(post: dict) -> list[str]:
    text = post.get("body") or ""
    tags = []
    if _WORRY_RE.search(text):
        tags.append("고민 분명")
    if _ASK_RE.search(text):
        tags.append("물어보는 글")
    return tags


def comment_reason(post: dict, topic_names: dict[str, str]) -> str:
    kws = post.get("queries") or []
    parts = []
    topic = next((topic_names[k] for k in kws if k in topic_names), "")
    if topic:
        parts.append(f"'{topic}' 주제")
    if kws:
        parts.append(f"'{kws[0]}'(으)로 찾음")
    tags = comment_tags(post)
    if "고민 분명" in tags:
        parts.append("고민이 분명한 글")
    elif "물어보는 글" in tags:
        parts.append("물어보는 글")
    if post.get("has_replies") == 0:
        parts.append("아직 답글이 없어 우리 댓글이 위에 보여요")
    return " · ".join(parts)


def list_comment_posts(
    cfg: AppConfig, store: Store, product: str, filt: str = "", reviewed: list[str] | None = None,
    now: datetime | None = None,
) -> dict:
    """{todo: [...], done: [...]} — filt: worry(고민 분명 먼저) / day(24시간 안) / few(댓글 적은 글)."""
    setup(store)
    now = now or now_kst()
    rows = store.list_social("threads", product=product, status="todo",
                             max_age_days=cfg.settings.social_age_days("threads"), sort="priority", limit=300, now=now)
    topic_names = {kw: t["name"] for t in topics(store, product=product) for kw in t["keywords"]}
    items = []
    for r in rows:
        tags = comment_tags(r)
        published = from_iso(r.get("published_at"))
        if filt == "day" and (not published or now - published > timedelta(hours=24)):
            continue
        if filt == "few" and r.get("has_replies") == 1:
            continue
        items.append({
            "post_id": r["post_id"], "url": r["url"], "body": r["body"], "author": r["author"],
            "published_at": r["published_at"], "first_seen": r["first_seen"], "has_replies": r.get("has_replies"),
            "tags": tags, "reason": comment_reason(r, topic_names), "draft": r.get("draft") or "",
            "status": r["status"], "_score": len(tags),
        })
    if filt == "worry":
        items.sort(key=lambda x: x["_score"], reverse=True)  # 같은 점수 안에서는 추천순 그대로 (sort 는 안정 정렬)
    for x in items:
        x.pop("_score", None)
    done_rows = store.list_social("threads", product=product, status="answered", sort="status", limit=50, now=now)
    reviewed = set(reviewed or [])
    done = []
    for r in done_rows:
        at = from_iso(r.get("status_changed_at"))
        if not at or now - at > timedelta(days=10) or r["post_id"] in reviewed:
            continue
        done.append({
            "post_id": r["post_id"], "url": r["url"], "body": (r["body"] or "")[:200], "author": r["author"],
            "done_at": r["status_changed_at"], "review_ready": now - at >= timedelta(days=3),
        })
    return {"todo": items, "done": done}


# ---------------------------------------------------------------- 내 글 · 팔로워 · 답글

def buy_intent(text: str) -> bool:
    return bool(_BUY_RE.search(text or ""))


def _match_draft(c, text: str) -> tuple[int | None, str | None]:
    """바꿔 쓰기 초안과 비슷하면 (초안 id, 제품)."""
    text = (text or "").strip()
    if not text:
        return None, None
    since = iso(now_kst() - timedelta(days=30))
    best, best_ratio = None, 0.0
    for d in c.execute(
        "SELECT id, product, text, final_text FROM th_drafts WHERE updated_at >= ? ORDER BY id DESC LIMIT 200", (since,)
    ):
        for cand in (d["final_text"], d["text"]):
            if not cand:
                continue
            ratio = difflib.SequenceMatcher(None, text, cand).ratio()
            if ratio > best_ratio:
                best, best_ratio = d, ratio
    if best is not None and best_ratio >= BENCH_SIMILARITY:
        return best["id"], best["product"]
    return None, None


def record_my_post(store: Store, media_id: str, text: str, permalink: str = "", timestamp: str | None = None,
                   draft_id: int | None = None, product: str | None = None) -> None:
    setup(store)
    with store._conn() as c:
        if c.execute("SELECT 1 FROM th_my_posts WHERE media_id=?", (media_id,)).fetchone():
            return
        if draft_id is None:
            draft_id, matched = _match_draft(c, text)
            product = product or matched
        c.execute(
            """INSERT INTO th_my_posts (media_id, text, permalink, timestamp, origin, draft_id, product)
               VALUES (?,?,?,?,?,?,?)""",
            (media_id, text, permalink, timestamp or iso(now_kst()), "bench" if draft_id else "direct", draft_id,
             product or account_product(store)),
        )


def sync_mine(store: Store, client, log: Callable[[str], None], now: datetime | None = None) -> dict:
    """내 글 목록·숫자·팔로워·답글. 기능마다 따로 실패해도 나머지는 계속."""
    setup(store)
    now = now or now_kst()
    out = {"posts": 0, "insights": 0, "replies": 0, "new_replies": 0, "errors": {}}
    try:
        me = client.me()
        if me.get("username"):
            store.kv_set("th_me", {"id": me.get("id"), "username": me["username"]})
    except SocialError as e:
        out["errors"]["basic"] = str(e)
        return out
    my_name = (store.kv_get("th_me") or {}).get("username") or ""
    try:
        posts = client.my_threads(50)
    except SocialError as e:
        out["errors"]["basic"] = str(e)
        posts = []
    for p in posts:
        if p.get("media_type") == "REPOST_FACADE":
            continue
        record_my_post(store, str(p["id"]), p.get("text") or "", p.get("permalink") or "",
                       iso(_ts(p.get("timestamp"))) if p.get("timestamp") else None)
        with store._conn() as c:
            c.execute(
                "UPDATE th_my_posts SET text=CASE WHEN ?<>'' THEN ? ELSE text END, permalink=CASE WHEN ?<>'' THEN ? ELSE permalink END WHERE media_id=?",
                (p.get("text") or "", p.get("text") or "", p.get("permalink") or "", p.get("permalink") or "", str(p["id"])),
            )
        out["posts"] += 1
    # 숫자: 최근 30일 글, 3시간마다
    with store._conn() as c:
        due = c.execute(
            "SELECT media_id, insights_at FROM th_my_posts WHERE timestamp >= ? ORDER BY timestamp DESC",
            (iso(now - timedelta(days=MY_POSTS_DAYS)),),
        ).fetchall()
    for r in due:
        last = from_iso(r["insights_at"])
        if last and now - last < timedelta(hours=INSIGHTS_HOURS):
            continue
        try:
            m = client.media_insights(r["media_id"])
        except SocialError as e:
            out["errors"]["insights"] = str(e)
            if e.fatal:
                break
            continue
        with store._conn() as c:
            c.execute(
                """UPDATE th_my_posts SET views=?, likes=?, replies=?, reposts=?, quotes=?, shares=?, insights_at=?
                   WHERE media_id=?""",
                (m.get("views"), m.get("likes"), m.get("replies"), m.get("reposts"), m.get("quotes"), m.get("shares"),
                 iso(now_kst()), r["media_id"]),
            )
        out["insights"] += 1
    # 팔로워: 하루 한 번
    today = f"{now:%Y-%m-%d}"
    with store._conn() as c:
        has_today = c.execute("SELECT 1 FROM th_followers WHERE date=?", (today,)).fetchone()
    if not has_today:
        try:
            n = client.followers()
            if n is not None:
                with store._conn() as c:
                    c.execute("INSERT OR REPLACE INTO th_followers (date, count) VALUES (?,?)", (today, n))
        except SocialError as e:
            out["errors"]["insights"] = str(e)
    # 답글: 최근 14일 글
    with store._conn() as c:
        recent = c.execute(
            "SELECT media_id, text FROM th_my_posts WHERE timestamp >= ?", (iso(now - timedelta(days=REPLY_POSTS_DAYS)),)
        ).fetchall()
    for r in recent:
        try:
            replies = drop_forgotten(store, client.replies(r["media_id"]))
        except SocialError as e:
            out["errors"]["replies"] = str(e)
            if e.fatal:
                break
            continue
        now_s = iso(now_kst())
        with store._conn() as c:
            for rp in replies:
                if my_name and rp.get("username") == my_name:
                    continue  # 내가 단 답
                out["replies"] += 1
                cur = c.execute("SELECT 1 FROM th_replies WHERE reply_id=?", (str(rp["id"]),)).fetchone()
                if cur:
                    continue
                c.execute(
                    """INSERT INTO th_replies (reply_id, media_id, my_post_text, username, text, timestamp, permalink, buy, first_seen)
                       VALUES (?,?,?,?,?,?,?,?,?)""",
                    (str(rp["id"]), r["media_id"], r["text"], rp.get("username") or "", rp.get("text") or "",
                     iso(_ts(rp.get("timestamp"))) if rp.get("timestamp") else now_s, rp.get("permalink") or "",
                     int(buy_intent(rp.get("text") or "")), now_s),
                )
                out["new_replies"] += 1
    return out


def _ts(value: str | None) -> datetime | None:
    from .social import _parse_time
    return _parse_time(value)


def _hour_label(h: int) -> str:
    part = "새벽" if h < 6 else "오전" if h < 12 else "오후" if h < 18 else "밤"
    h12 = h % 12 or 12
    h2 = (h + 1) % 12 or 12
    return f"{part} {h12}~{h2}시"


def best_hour(store: Store, now: datetime | None = None) -> dict:
    """반응 좋은 시간: 최근 60일 내 글을 올린 시각(2시간 묶음)별 평균 조회. 글이 적으면 기본 밤 9시."""
    setup(store)
    now = now or now_kst()
    with store._conn() as c:
        rows = c.execute(
            "SELECT timestamp, views FROM th_my_posts WHERE views IS NOT NULL AND timestamp >= ?",
            (iso(now - timedelta(days=60)),),
        ).fetchall()
    by_hour: dict[int, list[int]] = {}
    for r in rows:
        t = from_iso(r["timestamp"])
        if t:
            by_hour.setdefault(t.hour, []).append(r["views"])
    if len(rows) < MIN_POSTS_FOR_HOUR:
        return {"hour": DEFAULT_HOUR, "label": _hour_label(DEFAULT_HOUR), "known": False}
    windows = {h: by_hour.get(h, []) + by_hour.get((h + 1) % 24, []) for h in range(24)}
    # 글 1개짜리 시간대는 우연일 수 있어서, 2개 이상 있는 시간대가 있으면 그중에서 고름
    pool = {h: v for h, v in windows.items() if len(v) >= 2} or {h: v for h, v in windows.items() if v}
    best = max(pool, key=lambda h: (sum(pool[h]) / len(pool[h]), len(pool[h])))
    return {"hour": best, "label": _hour_label(best), "known": True}


def next_slot_time(store: Store, now: datetime | None = None) -> datetime:
    now = now or now_kst()
    h = best_hour(store, now)["hour"]
    t = now.replace(hour=h, minute=0, second=0, microsecond=0)
    return t if t > now + timedelta(minutes=5) else t + timedelta(days=1)


def mine_summary(store: Store, now: datetime | None = None) -> dict:
    setup(store)
    now = now or now_kst()
    d7, d14 = iso(now - timedelta(days=7)), iso(now - timedelta(days=14))
    with store._conn() as c:
        posts = [dict(r) for r in c.execute("SELECT * FROM th_my_posts ORDER BY timestamp DESC LIMIT 60")]
        fol = [dict(r) for r in c.execute("SELECT * FROM th_followers ORDER BY date DESC LIMIT 30")]
        sched = [dict(r) for r in c.execute(
            "SELECT * FROM th_scheduled WHERE status IN ('wait','fail') OR (status='done' AND run_at >= ?) ORDER BY run_at",
            (d7,),
        )]
        last_sync = max((p["insights_at"] or "" for p in posts), default="")
    week = [p for p in posts if (p["timestamp"] or "") >= d7]
    prev = [p for p in posts if d14 <= (p["timestamp"] or "") < d7]
    views = sum(p["views"] or 0 for p in week)
    prev_views = sum(p["views"] or 0 for p in prev)
    followers = fol[0]["count"] if fol else None
    old = next((f["count"] for f in fol if f["date"] <= f"{now - timedelta(days=7):%Y-%m-%d}"), fol[-1]["count"] if fol else None)
    two = [p for p in posts if (p["timestamp"] or "") >= d14 and p["views"] is not None]

    def avg(origin):
        xs = [p["views"] for p in two if p["origin"] == origin]
        return {"avg": round(sum(xs) / len(xs)) if xs else None, "n": len(xs)}

    return {
        "followers": followers, "followers_diff": (followers - old) if followers is not None and old is not None else None,
        "views": views, "views_pct": round((views - prev_views) * 100 / prev_views) if prev_views else None,
        "replies": sum(p["replies"] or 0 for p in week), "posts_week": len(week),
        "best": best_hour(store, now), "bench": avg("bench"), "direct": avg("direct"),
        "posts": [{k: p[k] for k in ("media_id", "text", "permalink", "timestamp", "views", "likes", "replies", "origin")}
                  for p in posts[:30]],
        "scheduled": sched, "last_sync": last_sync,
    }


# --- 예약 · 올리기

def schedule_post(store: Store, text: str, run_at: datetime, by: str, product: str | None = None,
                  draft_id: int | None = None) -> int:
    setup(store)
    text = (text or "").strip()
    if not text:
        raise ValueError("올릴 글을 넣어 주세요")
    if len(text) > MAX_TEXT:
        raise ValueError(f"쓰레드 글은 {MAX_TEXT}자까지예요 (지금 {len(text)}자)")
    with store._conn() as c:
        return c.execute(
            """INSERT INTO th_scheduled (product, text, run_at, status, draft_id, created_by, created_at)
               VALUES (?,?,?,'wait',?,?,?)""",
            (product, text, iso(run_at), draft_id, by, iso(now_kst())),
        ).lastrowid


def cancel_scheduled(store: Store, sched_id: int) -> bool:
    setup(store)
    with store._conn() as c:
        return c.execute("UPDATE th_scheduled SET status='cancel' WHERE id=? AND status IN ('wait','fail')", (sched_id,)).rowcount > 0


def publish_now(store: Store, client, text: str, product: str | None = None, draft_id: int | None = None) -> str:
    text = (text or "").strip()
    if not text:
        raise ValueError("올릴 글을 넣어 주세요")
    if len(text) > MAX_TEXT:
        raise ValueError(f"쓰레드 글은 {MAX_TEXT}자까지예요 (지금 {len(text)}자)")
    media_id = client.publish_text(text)
    record_my_post(store, media_id, text, draft_id=draft_id, product=product)
    return media_id


def publish_due(store: Store, client, log: Callable[[str], None], now: datetime | None = None) -> int:
    """예약 시각이 된 글을 올린다. 올린 개수."""
    setup(store)
    now = now or now_kst()
    with store._conn() as c:
        due = [dict(r) for r in c.execute(
            "SELECT * FROM th_scheduled WHERE status='wait' AND run_at <= ? ORDER BY run_at", (iso(now),)
        )]
    n = 0
    for s in due:
        with store._conn() as c:  # 두 번 올리지 않게 먼저 표시
            if not c.execute("UPDATE th_scheduled SET status='sending' WHERE id=? AND status='wait'", (s["id"],)).rowcount:
                continue
        try:
            media_id = publish_now(store, client, s["text"], s["product"], s["draft_id"])
        except (SocialError, ValueError) as e:
            with store._conn() as c:
                c.execute("UPDATE th_scheduled SET status='fail', error=? WHERE id=?", (str(e), s["id"]))
            log(f"쓰레드 예약 글 올리기 실패: {e}")
            continue
        with store._conn() as c:
            c.execute("UPDATE th_scheduled SET status='done', media_id=?, error='' WHERE id=?", (media_id, s["id"]))
        log(f"쓰레드 예약 글을 올렸습니다 ({s['text'][:20]}…)")
        n += 1
    return n


# --- 답글함

def list_replies(store: Store, status: str = "open") -> dict:
    setup(store)
    sql = "SELECT * FROM th_replies"
    if status == "open":
        sql += " WHERE status IN ('new','later')"
    elif status in ("new", "answered", "later"):
        sql += f" WHERE status='{status}'"
    with store._conn() as c:
        rows = [dict(r) for r in c.execute(sql + " ORDER BY timestamp DESC LIMIT 300")]
    for r in rows:
        r["buy"] = bool(r["buy"])
    return {"buy": [r for r in rows if r["buy"]], "other": [r for r in rows if not r["buy"]]}


def get_reply(store: Store, reply_id: str) -> dict | None:
    setup(store)
    with store._conn() as c:
        r = c.execute("SELECT * FROM th_replies WHERE reply_id=?", (reply_id,)).fetchone()
    return dict(r) if r else None


def save_reply_draft(store: Store, reply_id: str, draft: str) -> None:
    with store._conn() as c:
        c.execute("UPDATE th_replies SET draft=? WHERE reply_id=?", (draft, reply_id))


def set_reply_status(store: Store, reply_id: str, status: str, by: str = "", answer_id: str | None = None) -> bool:
    if status not in ("new", "answered", "later"):
        raise ValueError(status)
    setup(store)
    with store._conn() as c:
        return c.execute(
            "UPDATE th_replies SET status=?, answered_at=?, answered_by=?, answer_id=COALESCE(?, answer_id) WHERE reply_id=?",
            (status, iso(now_kst()) if status == "answered" else None, by if status == "answered" else None, answer_id,
             reply_id),
        ).rowcount > 0


def open_reply_count(store: Store) -> int:
    setup(store)
    with store._conn() as c:
        return c.execute("SELECT COUNT(*) FROM th_replies WHERE status='new'").fetchone()[0]


# --- 바꿔 쓰기 초안 · 예시 후보

def save_draft(store: Store, product: str, post_id: str | None, text: str, by: str, draft_id: int | None = None) -> int:
    setup(store)
    now_s = iso(now_kst())
    with store._conn() as c:
        if draft_id and c.execute(
            "UPDATE th_drafts SET text=?, updated_at=? WHERE id=?", (text, now_s, draft_id)
        ).rowcount:
            return draft_id
        return c.execute(
            "INSERT INTO th_drafts (product, post_id, text, created_by, created_at, updated_at) VALUES (?,?,?,?,?,?)",
            (product, post_id, text, by, now_s, now_s),
        ).lastrowid


def get_draft(store: Store, draft_id: int) -> dict | None:
    setup(store)
    with store._conn() as c:
        r = c.execute("SELECT * FROM th_drafts WHERE id=?", (draft_id,)).fetchone()
    return dict(r) if r else None


def mark_copied(store: Store, draft_id: int, final_text: str) -> dict | None:
    setup(store)
    with store._conn() as c:
        c.execute(
            "UPDATE th_drafts SET final_text=?, copied_at=?, updated_at=? WHERE id=?",
            (final_text, iso(now_kst()), iso(now_kst()), draft_id),
        )
    return get_draft(store, draft_id)


def add_candidate(store: Store, product: str, channel: str, doc_id: str, answer: str, title: str = "",
                  question: str = "", edited: bool = False, by: str = "") -> int | None:
    """예시 후보 (⭐ 없이) — 같은 글은 한 번만, 다시 오면 고친 글로 바꿈."""
    answer = (answer or "").strip()
    if len(answer) < 10:
        return None
    now_s = iso(now_kst())
    with store._conn() as c:
        row = c.execute("SELECT id FROM answer_examples WHERE doc_id=?", (doc_id,)).fetchone()
        if row:
            c.execute(
                "UPDATE answer_examples SET answer=?, edited=?, created_by=?, created_at=? WHERE id=?",
                (answer, int(edited), by, now_s, row["id"]),
            )
            return row["id"]
        return c.execute(
            """INSERT INTO answer_examples (product, channel, doc_id, title, question, answer, source, edited, created_by, created_at)
               VALUES (?,?,?,?,?,?,'final',?,?,?)""",
            (product, channel, doc_id, title[:200], question[:1000], answer, int(edited), by, now_s),
        ).lastrowid


def top_my_posts(store: Store, limit: int = 20) -> list[dict]:
    """[답변 예시] '잘 된 내 글에서 고르기': 조회 많은 순."""
    setup(store)
    with store._conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT media_id, text, permalink, timestamp, views, likes, replies, origin FROM th_my_posts "
            "WHERE text <> '' ORDER BY COALESCE(views, -1) DESC, timestamp DESC LIMIT ?", (limit,)
        )]


# ---------------------------------------------------------------- 상태 · 한 번에 돌리기

def set_status(store: Store, **parts) -> None:
    def upd(cur):
        cur = dict(cur or {})
        for k, v in parts.items():
            cur[k] = {"error": v, "at": iso(now_kst())} if v else {"error": "", "at": iso(now_kst())}
        return cur

    store.kv_update("th_status", upd, {})


CHECK_KEY = "th_check"
SCOPE_USES = {
    "threads_basic": "기본", "threads_keyword_search": "남의 글 찾기", "threads_manage_insights": "내 글 숫자",
    "threads_read_replies": "답글 보기", "threads_manage_replies": "답글 달기", "threads_content_publish": "글 올리기",
    "threads_profile_discovery": "지켜보는 계정",
}


def save_check(store: Store, client, popular: dict, comment: dict) -> None:
    """인기 글·댓글 달 글이 왜 비어 있는지 가리기 위해, 토큰에 담긴 권한과 검색 결과를 남긴다."""
    info, info_error = {}, ""
    if hasattr(client, "token_info"):
        try:
            info = client.token_info()
        except SocialError as e:
            info_error = e.raw or str(e)
    failed = popular if popular.get("error") else comment
    scopes = info.get("scopes")
    prev = store.kv_get(CHECK_KEY) or {}
    received = popular.get("received", 0) + comment.get("received", 0)
    own = popular.get("own", 0) + comment.get("own", 0)
    store.kv_set(CHECK_KEY, {
        "at": iso(now_kst()),
        "scopes": scopes if isinstance(scopes, list) else None,
        "expires_at": info.get("expires_at") or None,
        "info_error": info_error,
        "searches": popular.get("searches", 0) + comment.get("searches", 0),
        "received": received, "own": own,
        "others_ever": bool(prev.get("others_ever")) or received > own,  # 남의 글이 한 번이라도 왔으면 검토 통과
        "error": failed.get("error", ""), "reason": failed.get("reason", ""), "raw": failed.get("raw", ""),
    })


def check_view(store: Store, now: datetime | None = None) -> dict | None:
    """화면에 보여 줄 점검 결과: 지금 막힌 이유 하나와 할 일."""
    c = store.kv_get(CHECK_KEY)
    if not c:
        return None
    now = now or now_kst()
    scopes = c.get("scopes")
    has = None if scopes is None else "threads_keyword_search" in scopes
    state, title, todo = "ok", "", ""
    if c["reason"] == "permission":
        if has is False:
            state, title = "scope", "지금 넣은 토큰에 '남의 글 찾기' 권한(threads_keyword_search)이 안 담겨 있어요."
            todo = "[설정] → 쓰레드의 [쓰레드 연결하기]를 누르면 필요한 권한 7개를 직접 요청해서 새로 받아요."
        elif has:
            state, title = "blocked", "토큰에는 권한이 있는데 Meta 가 검색을 막고 있어요."
            todo = "토큰을 다시 받아도 그대로예요. 아래 Meta 원문을 보고 앱 설정이나 앱 검토를 확인해야 해요."
        else:
            state, title = "denied", "Meta 가 키워드 검색을 거절했어요. 토큰에 어떤 권한이 담겼는지는 확인하지 못했어요."
            todo = "아래 Meta 원문을 확인해 주세요."
    elif c["error"]:
        state, title = "error", c["error"]
    elif not c.get("others_ever") and c["searches"]:
        state = "review"
        title = ("검색은 되는데, Meta 가 내 글만 보내 줘요. 앱 검토 전이라 그래요." if c["received"]
                 else "검색은 되는데, 온 글이 하나도 없어요.")
        todo = ((f"온 글 {c['received']}개가 모두 내 글이라 이 칸에서는 뺐어요. " if c["received"] else "") +
                "Meta 앱 검토(threads_keyword_search)를 통과하기 전에는 남의 글이 오지 않아서 인기 글과 댓글 달 글이 비어 있어요.")
    exp = c.get("expires_at")
    exp_at = datetime.fromtimestamp(exp, KST) if isinstance(exp, (int, float)) and exp > 0 else None
    return {
        "at": c["at"], "state": state, "title": title, "todo": todo,
        "raw": c.get("raw") or c.get("info_error") or "",
        "scopes": None if scopes is None else [{"name": k, "use": v, "ok": k in scopes} for k, v in SCOPE_USES.items()],
        "expires_at": iso(exp_at),
        "short_token": bool(exp_at and exp_at - now < timedelta(days=3)),
    }


@dataclass
class ThreadsSummary:
    popular: dict = field(default_factory=dict)
    comment: dict = field(default_factory=dict)
    mine: dict = field(default_factory=dict)
    watch: dict = field(default_factory=dict)
    seconds: float = 0.0

    def text(self) -> str:
        p, c, m = self.popular, self.comment, self.mine
        s = (f"[쓰레드] 인기 글 검색 {p.get('searches', 0)}번 (새 글 {p.get('new', 0)}), "
             f"댓글 달 글 검색 {c.get('searches', 0)}번 (새 글 {c.get('new', 0)}), "
             f"내 글 {m.get('posts', 0)}개 · 새 답글 {m.get('new_replies', 0)}개, {self.seconds:.0f}초")
        errs = [x for x in (p.get("error"), c.get("error"), *(m.get("errors") or {}).values(), self.watch.get("error")) if x]
        if errs:
            s += f", 오류 {len(errs)}건"
        return s


def run_threads(cfg: AppConfig, store: Store, client: ThreadsClient | None = None, log: Callable[[str], None] = print,
                now: datetime | None = None, analyze: Callable[[dict], None] | None = None) -> ThreadsSummary:
    """매시간: 내 글·답글 → 인기 글(오전·오후 한 번) → 지켜보는 계정 → 댓글 달 글."""
    started = time.monotonic()
    setup(store)
    out = ThreadsSummary()
    client = client or make_client(store)
    if client is None:
        set_status(store, basic="쓰레드 토큰이 없습니다. [설정] > API 키에 넣어 주세요.")
        out.seconds = time.monotonic() - started
        return out
    out.mine = sync_mine(store, client, log, now)
    errs = out.mine.get("errors") or {}
    set_status(store, basic=errs.get("basic", ""), insights=errs.get("insights", ""), replies=errs.get("replies", ""))
    my_name = (store.kv_get("th_me") or {}).get("username") or ""
    out.popular = collect_popular(store, client, log, now, my_username=my_name)
    out.watch = scan_watch(store, client, log, now) if watch_list(store) else {}
    out.comment = collect_comment_posts(cfg, store, client, log, now, my_username=my_name)
    set_status(store, search=out.popular.get("error") or out.comment.get("error") or "",
               profile=(out.watch or {}).get("error", ""))
    save_check(store, client, out.popular, out.comment)
    if analyze:
        for p in all_products(cfg, store):
            todo = [x for x in list_popular(store, p["id"], now=now)[:AUTO_ANALYZE] if not x["analysis"]]
            for x in todo:
                try:
                    analyze(x)
                except Exception as e:  # AI 가 안 되면 화면에서 눌러서 다시
                    log(f"  ! 인기 글 뜯어보기 실패: {e}")
                    break
    out.seconds = time.monotonic() - started
    return out
