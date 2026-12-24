"""[네이버 클립] 칸: 네이버 클립 검색으로 영상을 모으고, 영상 파일에서 장면을 뽑는다.

- 검색: search.naver.com 의 클립 탭 (관련도순 · 최신순 · 조회수순, 기간). 검색어마다 한 화면(최대 24개).
- 영상 정보: 네이버 클립 보기 화면이 쓰는 카드 정보 (전체 설명, 올린 시각, 댓글 수, 영상 파일 주소).
- 장면: 영상 파일(mp4)을 받아 ffmpeg(imageio-ffmpeg 에 들어 있음)로 일정한 간격의 사진을 뽑는다.

찾은 영상은 유튜브·쓰레드 글과 같은 social_posts 표에 platform='clip' 으로 쌓는다 (상태·초안·작업 결과를 같이 씀).
댓글은 직원이 네이버 계정으로 직접 단다. 자동으로 올리지 않는다.
"""
from __future__ import annotations

import html as html_lib
import json
import os
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Callable

import requests
from bs4 import BeautifulSoup

from .naver import MOBILE_USER_AGENT, USER_AGENT
from .social import SocialPost, social_matcher
from .storage import KST, Store, from_iso, iso, now_kst

SEARCH_URL = "https://search.naver.com/search.naver"
CARD_URL = "https://creatorhub-api.naver.com/api/v9.0/clipviewer/card"
CLIP_URL = "https://clip.naver.com/contents?serviceType=CLIP&seedMediaId={}&seedMediaType=SHORT_FORM"
MOBILE_CLIP_URL = "https://m.naver.com/shorts/?serviceType=CLIP&mediaType=VOD&seedMediaId={}"

SORTS = {"rel": "관련도순", "new": "최신순", "views": "조회수순"}
PERIODS = {1: "1일 안", 7: "7일 안", 30: "한 달 안"}
# 네이버 클립 검색 한 화면이 24개라서, 검색어마다 두 가지 정렬로 두 번 찾는다 (search_sorts)
PER_KEYWORD = {10: "검색 한 번에 10개", 24: "검색 한 번에 24개 (전부)"}
TIMES = {
    "am_pm": ([9, 15], "오전·오후 한 번씩"),
    "am": ([9], "하루 한 번 (오전)"),
    "4x": ([9, 12, 15, 18], "하루 네 번"),
    "off": ([], "자동으로 찾지 않음"),
}
WATCH_MODES = {"open": "직원이 영상을 열 때만", "pre": "새 영상을 미리 보기"}
DEFAULT_SETTINGS = {"sort": "rel", "days": 7, "per_keyword": 24, "times": "am_pm", "watch": "open", "pre_daily": 20}
PRE_DAILY = (10, 20, 30)

MAX_WORDS = 20            # 제품마다 클립 검색어
MAX_EXCLUDE = 20
NEW_INFO_PER_RUN = 200    # 한 번 찾을 때 새 영상의 자세한 정보를 가져오는 최대 수
REQUEST_DELAY = 0.4       # 네이버에 연달아 묻는 사이 쉬는 시간(초)
MAX_VIDEO_BYTES = 80 * 1024 * 1024
FRAME_WIDTH = 360         # 장면 사진 가로 (화면 자막을 읽을 수 있는 크기)
SHORT_FRAMES, LONG_FRAMES = 12, 20  # 1분 안 영상 / 그보다 긴 영상

SCHEMA = """
CREATE TABLE IF NOT EXISTS clip_found (
    post_id   TEXT PRIMARY KEY,       -- clip:<영상 id>
    product   TEXT NOT NULL,
    keyword   TEXT NOT NULL,          -- 처음 찾은 검색어
    rank      INTEGER,                -- 가장 최근 검색에서 몇 번째였는지 (관련도)
    found_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS clip_watch (
    media_id   TEXT PRIMARY KEY,
    status     TEXT NOT NULL,          -- watching / done / failed
    step       INTEGER NOT NULL DEFAULT 0,  -- 1 영상 가져오기 · 2 장면 뽑기 · 3 읽는 중 · 4 댓글 쓰기
    mode       TEXT NOT NULL DEFAULT '',    -- video(영상을 봄) / thumb(제목·대표 사진만)
    frames     INTEGER NOT NULL DEFAULT 0,
    subtitles  TEXT NOT NULL DEFAULT '',    -- many / few / none
    summary    TEXT NOT NULL DEFAULT '[]',
    scenes     TEXT NOT NULL DEFAULT '[]',
    comments   TEXT NOT NULL DEFAULT '{}',  -- {"empathy": "...", "short": "..."} ({{ }} = 영상에서 가져온 말)
    used       TEXT NOT NULL DEFAULT '[]',  -- [{"phrase": "...", "scenes": [7]}]
    heard      TEXT NOT NULL DEFAULT '',    -- 직원이 넣은 '영상에서 들은 말'
    fix        TEXT NOT NULL DEFAULT '',    -- 직원이 넣은 'AI가 잘못 본 곳'
    cost       REAL NOT NULL DEFAULT 0,     -- 이 영상에 쓴 AI 금액(USD, 다시 쓰기 포함)
    rewrites   INTEGER NOT NULL DEFAULT 0,
    error      TEXT NOT NULL DEFAULT '',
    auto       INTEGER NOT NULL DEFAULT 0,  -- 1: 미리 보기로 본 영상
    by         TEXT NOT NULL DEFAULT '',
    started_at TEXT,
    watched_at TEXT
);
CREATE TABLE IF NOT EXISTS clip_frames (
    media_id TEXT NOT NULL,
    idx      INTEGER NOT NULL,
    t        REAL NOT NULL,
    jpeg     BLOB NOT NULL,
    PRIMARY KEY (media_id, idx)
);
"""


class ClipError(Exception):
    pass


@dataclass
class ClipCard:
    """검색 결과 카드 한 개."""
    media_id: str
    text: str = ""            # 카드에 보이는 글 (설명 앞부분)
    author: str = ""
    author_url: str = ""
    thumbnail: str = ""
    duration: int | None = None
    views: int | None = None
    published_at: datetime | None = None


@dataclass
class ClipInfo:
    """영상 카드 정보 (클립 보기 화면과 같은 곳에서 가져옴)."""
    media_id: str
    title: str = ""
    body: str = ""
    author: str = ""
    author_url: str = ""
    published_at: datetime | None = None
    views: int | None = None
    likes: int | None = None
    comments: int | None = None
    duration: float | None = None
    thumbnail: str = ""
    videos: list[tuple[int, str]] = field(default_factory=list)  # (가로, mp4 주소) 작은 것부터
    covers: list[str] = field(default_factory=list)             # 대표 사진들


@dataclass
class ClipSummary:
    searches: int = 0
    found: int = 0
    new: int = 0
    infos: int = 0
    errors: list[str] = field(default_factory=list)

    def text(self) -> str:
        s = f"검색 {self.searches}번 · 영상 {self.found}개 (새 영상 {self.new}개)"
        return s + (f" · 오류 {len(self.errors)}건" if self.errors else "")


def setup(store: Store) -> None:
    if getattr(store, "_clip_ready", False):
        return
    with store._conn() as c:
        c.executescript(SCHEMA)
    store._clip_ready = True


def post_id(media_id: str) -> str:
    return f"clip:{media_id}"


def media_of(post_id_: str) -> str:
    return post_id_.split(":", 1)[1] if post_id_.startswith("clip:") else post_id_


def valid_media_id(media_id: str) -> bool:
    return bool(re.fullmatch(r"[0-9A-Fa-f]{16,64}", media_id or ""))


# ---------------------------------------------------------------- 설정 (kv)

def settings(store: Store) -> dict:
    s = dict(DEFAULT_SETTINGS)
    s.update({k: v for k, v in (store.kv_get("clip_settings") or {}).items() if k in DEFAULT_SETTINGS})
    if s["sort"] not in SORTS:
        s["sort"] = DEFAULT_SETTINGS["sort"]
    if s["days"] not in PERIODS:
        s["days"] = DEFAULT_SETTINGS["days"]
    if s["per_keyword"] not in PER_KEYWORD:
        s["per_keyword"] = DEFAULT_SETTINGS["per_keyword"]
    if s["times"] not in TIMES:
        s["times"] = DEFAULT_SETTINGS["times"]
    if s["watch"] not in WATCH_MODES:
        s["watch"] = DEFAULT_SETTINGS["watch"]
    if s["pre_daily"] not in PRE_DAILY:
        s["pre_daily"] = DEFAULT_SETTINGS["pre_daily"]
    return s


def save_settings(store: Store, data: dict) -> dict:
    cur = settings(store)
    for k in DEFAULT_SETTINGS:
        if k in data:
            v = data[k]
            if k in ("days", "per_keyword", "pre_daily"):
                try:
                    v = int(v)
                except (TypeError, ValueError):
                    continue
            cur[k] = v
    store.kv_set("clip_settings", cur)
    return settings(store)


def _clean_words(values, limit: int, max_len: int = 30) -> list[str]:
    out: list[str] = []
    for v in values or []:
        v = " ".join(str(v).split())[:max_len]
        if v and v not in out:
            out.append(v)
    return out[:limit]


def product_keywords(store: Store, product_id: str) -> dict:
    """{'words': [...], 'use_youtube': bool, 'exclude': [...]} — 처음엔 유튜브 검색어를 같이 쓴다."""
    d = (store.kv_get("clip_keywords") or {}).get(product_id) or {}
    return {
        "words": _clean_words(d.get("words"), MAX_WORDS),
        "use_youtube": bool(d.get("use_youtube", True)),
        "exclude": _clean_words(d.get("exclude"), MAX_EXCLUDE),
    }


def save_product_keywords(store: Store, product_id: str, data: dict) -> dict:
    cur = product_keywords(store, product_id)
    if "words" in data:
        cur["words"] = _clean_words(data["words"], MAX_WORDS)
    if "use_youtube" in data:
        cur["use_youtube"] = bool(data["use_youtube"])
    if "exclude" in data:
        cur["exclude"] = _clean_words(data["exclude"], MAX_EXCLUDE)

    def upd(allk):
        allk = allk or {}
        allk[product_id] = cur
        return allk

    store.kv_update("clip_keywords", upd, {})
    return cur


def youtube_words(cfg, product_id: str) -> list[str]:
    p = cfg.product(product_id)
    return list(p.social.keywords) if p is not None else []


def search_words(cfg, store: Store, product_id: str) -> list[tuple[str, str]]:
    """[(검색어, 'clip'|'youtube')] — 클립 검색어 먼저, 겹치는 유튜브 검색어는 한 번만."""
    k = product_keywords(store, product_id)
    out = [(w, "clip") for w in k["words"]]
    if k["use_youtube"]:
        have = {w for w, _ in out}
        out += [(w, "youtube") for w in youtube_words(cfg, product_id) if w not in have]
    return out


def excluded(text: str, words: list[str]) -> bool:
    low = (text or "").lower()
    return any(w.lower() in low for w in words if w)


# ---------------------------------------------------------------- 검색 결과 읽기

_DUR_RE = re.compile(r"^(?:(\d+):)?(\d{1,2}):(\d{2})$")
_REL_RE = re.compile(r"^(\d+)\s*(초|분|시간|일|주|개월|달|년)\s*전$")
_DATE_RE = re.compile(r"^(\d{4})\.\s*(\d{1,2})\.\s*(\d{1,2})\.?$")


def parse_duration(text: str) -> int | None:
    m = _DUR_RE.match((text or "").strip())
    if not m:
        return None
    h, mi, s = (int(x or 0) for x in m.groups())
    return h * 3600 + mi * 60 + s


def parse_views(text: str) -> int | None:
    """'조회 914' · '조회 6.3천' · '조회 1.2만' → 수."""
    t = (text or "").replace("조회", "").replace("회", "").replace(",", "").strip()
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(천|만|억)?", t)
    if not m:
        return None
    n = float(m.group(1)) * {"천": 1_000, "만": 10_000, "억": 100_000_000}.get(m.group(2) or "", 1)
    return int(round(n))


def parse_when(text: str, now: datetime | None = None) -> datetime | None:
    """'3시간 전' · '어제' · '1주 전' · '2026.12.01.' → 대략의 올린 시각."""
    now = now or now_kst()
    t = (text or "").strip()
    if t in ("방금", "방금 전"):
        return now
    if t == "어제":
        return now - timedelta(days=1)
    m = _REL_RE.match(t)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        delta = {
            "초": timedelta(seconds=n), "분": timedelta(minutes=n), "시간": timedelta(hours=n), "일": timedelta(days=n),
            "주": timedelta(weeks=n), "개월": timedelta(days=30 * n), "달": timedelta(days=30 * n), "년": timedelta(days=365 * n),
        }[unit]
        return now - delta
    m = _DATE_RE.match(t)
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=KST)
        except ValueError:
            return None
    return None


def search_params(query: str, sort: str = "rel", days: int = 7) -> dict:
    nso = {"rel": "so:rel", "new": "so:dd", "views": ""}.get(sort, "so:rel")
    period = {1: "p:1d", 7: "p:1w", 30: "p:1m"}.get(days, "p:1w")
    params = {"ssc": "tab.clip.all", "where": "clip", "query": query, "nso": ",".join(x for x in (nso, period) if x)}
    if sort == "views":
        params["sort"] = "v"
    return params


def parse_search(page: str, now: datetime | None = None) -> list[ClipCard]:
    """클립 탭 검색 결과 → 카드 목록 (화면에 보이는 순서 = 정렬 순서)."""
    soup = BeautifulSoup(page, "html.parser")
    out: list[ClipCard] = []
    seen: set[str] = set()
    for item in soup.select('[data-template-id="clipItem"]'):
        a = item.select_one("a[data-media-id]")
        if a is None:
            continue
        mid = (a.get("data-media-id") or "").strip()
        if not valid_media_id(mid) or mid in seen:
            continue
        seen.add(mid)
        card = ClipCard(media_id=mid.upper())
        title = item.select_one('a[data-nlog-area$=".title"]')
        if title is not None:
            card.text = " ".join(title.get_text("").replace("새 창 열림", " ").split())
        img = item.select_one('img[alt="클립 이미지"]')
        if img is not None:
            card.thumbnail = html_lib.unescape(img.get("src") or "")
        ch = item.select_one('a[data-nlog-area$=".channel"]')
        texts = [t.strip() for t in item.stripped_strings]
        if ch is not None:
            card.author_url = ch.get("href") or ""
            ch_texts = [t.strip() for t in ch.stripped_strings]
            names = [t for t in ch_texts if t != "새 창 열림" and not t.startswith("조회") and parse_when(t, now) is None]
            card.author = names[0] if names else ""
        for t in texts:
            if card.duration is None and _DUR_RE.match(t):
                card.duration = parse_duration(t)
            elif card.views is None and t.startswith("조회"):
                card.views = parse_views(t)
            elif card.published_at is None and (_REL_RE.match(t) or _DATE_RE.match(t) or t == "어제"):
                card.published_at = parse_when(t, now)
        if not card.text:
            card.text = next((t for t in texts if len(t) > 8 and t != card.author and not t.startswith("조회")), "")
        out.append(card)
    return out


def _session(session: requests.Session | None) -> requests.Session:
    return session or requests.Session()


def search_clips(query: str, sort: str = "rel", days: int = 7, session: requests.Session | None = None,
                 now: datetime | None = None) -> list[ClipCard]:
    s = _session(session)
    try:
        r = s.get(SEARCH_URL, params=search_params(query, sort, days),
                  headers={"User-Agent": USER_AGENT, "Accept-Language": "ko-KR,ko;q=0.9"}, timeout=15)
    except requests.RequestException as e:
        raise ClipError(f"네이버 클립 검색에 연결하지 못했어요 ({e.__class__.__name__})") from e
    if r.status_code != 200:
        raise ClipError(f"네이버 클립 검색 오류 ({r.status_code})")
    return parse_search(r.text, now)


# ---------------------------------------------------------------- 영상 정보 (카드)

def _ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=KST)).astimezone(KST)


def _first(v):
    return v[0] if isinstance(v, list) and v else v


def parse_card(data: dict, media_id: str) -> ClipInfo:
    content = ((data.get("body") or {}).get("card") or {}).get("content") or {}
    if (content.get("mediaId") or "").upper() != media_id.upper():
        raise ClipError("영상 정보를 찾지 못했어요 (지워졌거나 비공개일 수 있어요)")
    desc = (content.get("description") or "").strip()
    title = (content.get("title") or "").strip()
    if not title:
        title, _, rest = desc.partition("\n")
        title = title.strip()
    profile = content.get("profile") or {}
    inter = content.get("interaction") or {}
    likes = None
    for r in ((inter.get("like") or {}).get("reactions") or []):
        if r.get("reactionType") == "like":
            likes = r.get("count")
    info = ClipInfo(
        media_id=media_id.upper(),
        title=title[:200],
        body=desc[:3000],
        author=profile.get("nickname") or "",
        author_url=profile.get("endUrl") or "",
        published_at=_ts(content.get("publishedTime")),
        views=content.get("count") if isinstance(content.get("count"), int) else None,
        likes=likes if isinstance(likes, int) else None,
        comments=(inter.get("comment") or {}).get("count"),
        duration=(content.get("videoQuality") or {}).get("duration"),
        thumbnail=content.get("thumbnailImageUrl") or "",
    )
    vod = content.get("vod") or {}
    try:
        period = _first(_first(vod["playback"]["MPD"])["Period"])
        videos = []
        for aset in period.get("AdaptationSet") or []:
            if aset.get("@mimeType") != "video/mp4":
                continue
            for rep in aset.get("Representation") or []:
                url = _first(rep.get("BaseURL"))
                if isinstance(url, str) and url.startswith("http"):
                    videos.append((int(rep.get("@width") or 0), url))
        info.videos = sorted(videos)
        summary = _first(_first(period.get("SupplementalProperty") or [{}]).get("nvod:Summary") or [{}]) or {}
        for cov in summary.get("nvod:Cover") or []:
            if isinstance(cov, dict) and str(cov.get("#text", "")).startswith("http"):
                info.covers.append(cov["#text"])
    except (KeyError, TypeError, ValueError, AttributeError):
        pass
    if info.thumbnail and info.thumbnail not in info.covers:
        info.covers.append(info.thumbnail)
    return info


def fetch_info(media_id: str, session: requests.Session | None = None) -> ClipInfo:
    s = _session(session)
    params = {
        "userInteraction": "true", "seedType": "PERSONAL", "serviceType": "CLIP", "seedMediaId": media_id,
        "mediaType": "SHORT_FORM", "referer": "", "recType": "AIRS", "enableReverse": "false", "adAllowed": "false",
        "recentWatchedHistory": "", "deviceType": "html5_mo",
    }
    try:
        r = s.get(CARD_URL, params=params, timeout=15, headers={
            "User-Agent": MOBILE_USER_AGENT, "Referer": "https://m.naver.com/shorts/", "Origin": "https://m.naver.com",
        })
    except requests.RequestException as e:
        raise ClipError(f"영상 정보에 연결하지 못했어요 ({e.__class__.__name__})") from e
    if r.status_code != 200:
        raise ClipError(f"영상 정보 오류 ({r.status_code})")
    try:
        data = r.json()
    except ValueError as e:
        raise ClipError("영상 정보를 읽지 못했어요") from e
    return parse_card(data, media_id)


# ---------------------------------------------------------------- 영상 → 장면 사진

def ffmpeg_exe() -> str:
    try:
        import imageio_ffmpeg
    except ImportError as e:
        raise ClipError("장면을 뽑는 프로그램(imageio-ffmpeg)이 설치되지 않았어요") from e
    try:
        return imageio_ffmpeg.get_ffmpeg_exe()
    except RuntimeError as e:
        raise ClipError("장면을 뽑는 프로그램(ffmpeg)을 찾지 못했어요") from e


def pick_video(info: ClipInfo) -> str | None:
    """장면 사진은 가로 360 이면 충분하므로 360 이상 중 가장 작은 영상 (없으면 가장 큰 것).
    소리까지 든 보통 mp4(주소에 /pd/)를 먼저 고른다."""
    if not info.videos:
        return None
    vids = sorted(info.videos, key=lambda v: ("/pd/" not in v[1], v[0]))
    plain = [v for v in vids if "/pd/" in v[1]] or vids
    ok = [u for w, u in plain if w >= FRAME_WIDTH]
    return ok[0] if ok else max(plain)[1]


def download(url: str, dest: str, session: requests.Session | None = None, max_bytes: int = MAX_VIDEO_BYTES) -> int:
    s = _session(session)
    size = 0
    try:
        with s.get(url, stream=True, timeout=30, headers={"User-Agent": MOBILE_USER_AGENT}) as r:
            if r.status_code != 200:
                raise ClipError(f"영상 파일을 받지 못했어요 ({r.status_code})")
            with open(dest, "wb") as f:
                for chunk in r.iter_content(256 * 1024):
                    size += len(chunk)
                    if size > max_bytes:
                        raise ClipError("영상 파일이 너무 커요")
                    f.write(chunk)
    except requests.RequestException as e:
        raise ClipError(f"영상 파일을 받지 못했어요 ({e.__class__.__name__})") from e
    if size == 0:
        raise ClipError("영상 파일이 비어 있어요")
    return size


def frame_times(duration: float, n: int | None = None) -> list[float]:
    """영상 길이를 고르게 나눈 가운데 시각들. 1분 안 12장, 그보다 길면 20장."""
    duration = max(1.0, float(duration or 0))
    n = n or (SHORT_FRAMES if duration <= 60.5 else LONG_FRAMES)
    step = duration / n
    return [round(min(duration - 0.1, step * (i + 0.5)), 2) for i in range(n)]


def probe_duration(path: str) -> float | None:
    """ffmpeg 가 알려 주는 영상 길이(초)."""
    try:
        p = subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", path], capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = re.search(rb"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", p.stderr or b"")
    if not m:
        return None
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))


def extract_frames(path: str, times: list[float], width: int = FRAME_WIDTH) -> list[tuple[float, bytes]]:
    exe = ffmpeg_exe()
    out: list[tuple[float, bytes]] = []
    for t in times:
        cmd = [exe, "-hide_banner", "-loglevel", "error", "-ss", f"{t:.2f}", "-i", path, "-frames:v", "1",
               "-vf", f"scale={width}:-2", "-q:v", "5", "-f", "image2", "-c:v", "mjpeg", "pipe:1"]
        try:
            p = subprocess.run(cmd, capture_output=True, timeout=60)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise ClipError("장면을 뽑지 못했어요") from e
        if p.returncode == 0 and p.stdout[:2] == b"\xff\xd8":
            out.append((t, p.stdout))
    if not out:
        raise ClipError("장면을 뽑지 못했어요 (영상 파일을 읽을 수 없음)")
    return out


def video_frames(info: ClipInfo, session: requests.Session | None = None) -> list[tuple[float, bytes]]:
    """영상 파일을 받아 장면 사진들 [(초, jpeg)]. 받은 파일은 바로 지운다."""
    url = pick_video(info)
    if not url:
        raise ClipError("영상 파일 주소가 없어요")
    fd, path = tempfile.mkstemp(suffix=".mp4", prefix="clip-")
    os.close(fd)
    try:
        download(url, path, session=session)
        duration = info.duration or probe_duration(path) or 30
        return extract_frames(path, frame_times(duration))
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def fetch_image(url: str, session: requests.Session | None = None, max_bytes: int = 5 * 1024 * 1024) -> bytes | None:
    if not url.startswith("http"):
        return None
    try:
        r = _session(session).get(url, timeout=15, headers={"User-Agent": USER_AGENT})
    except requests.RequestException:
        return None
    if r.status_code != 200 or len(r.content) > max_bytes or r.content[:2] != b"\xff\xd8":
        return None
    return r.content


# ---------------------------------------------------------------- 저장

def save_frames(store: Store, media_id: str, frames: list[tuple[float, bytes]]) -> None:
    setup(store)
    with store._conn() as c:
        c.execute("DELETE FROM clip_frames WHERE media_id=?", (media_id,))
        c.executemany("INSERT INTO clip_frames (media_id, idx, t, jpeg) VALUES (?,?,?,?)",
                      [(media_id, i + 1, t, j) for i, (t, j) in enumerate(frames)])


def frame_jpeg(store: Store, media_id: str, idx: int) -> bytes | None:
    setup(store)
    with store._conn() as c:
        row = c.execute("SELECT jpeg FROM clip_frames WHERE media_id=? AND idx=?", (media_id, idx)).fetchone()
    return bytes(row["jpeg"]) if row else None


def frame_list(store: Store, media_id: str) -> list[dict]:
    setup(store)
    with store._conn() as c:
        return [{"n": r["idx"], "t": r["t"]} for r in
                c.execute("SELECT idx, t FROM clip_frames WHERE media_id=? ORDER BY idx", (media_id,))]


def update_info(store: Store, info: ClipInfo) -> None:
    """카드 정보로 제목·설명·올린 시각·댓글 수 등을 정확하게 바꾼다."""
    with store._conn() as c:
        c.execute(
            """UPDATE social_posts SET title=CASE WHEN ?<>'' THEN ? ELSE title END,
                      body=CASE WHEN ?<>'' THEN ? ELSE body END,
                      author=CASE WHEN ?<>'' THEN ? ELSE author END,
                      author_url=CASE WHEN ?<>'' THEN ? ELSE author_url END,
                      published_at=COALESCE(?, published_at), views=COALESCE(?, views), likes=COALESCE(?, likes),
                      comments=COALESCE(?, comments), duration=COALESCE(?, duration)
               WHERE post_id=?""",
            (info.title, info.title, info.body, info.body, info.author, info.author,
             info.author_url, info.author_url, iso(info.published_at),
             info.views, info.likes, info.comments, int(info.duration) if info.duration else None, post_id(info.media_id)),
        )


def card_post(card: ClipCard) -> SocialPost:
    title, _, rest = (card.text or "").partition("\n")
    return SocialPost(
        platform="clip", post_id=post_id(card.media_id), url=CLIP_URL.format(card.media_id),
        title=title.strip()[:200], body=card.text[:3000], author=card.author, author_url=card.author_url,
        thumbnail=card.thumbnail, published_at=card.published_at, views=card.views, duration=card.duration,
    )


def _remember(store: Store, pid: str, product: str, keyword: str, rank: int, now_s: str) -> None:
    with store._conn() as c:
        row = c.execute("SELECT keyword, rank FROM clip_found WHERE post_id=?", (pid,)).fetchone()
        if row is None:
            c.execute("INSERT INTO clip_found (post_id, product, keyword, rank, found_at) VALUES (?,?,?,?,?)",
                      (pid, product, keyword, rank, now_s))
        elif row["keyword"] == keyword or rank < (row["rank"] or 999):
            # 검색어와 순위는 같이 바꾼다 ('치질' 검색 3위처럼 보여 주므로). 더 높은 순위로 찾은 검색어가 남음
            c.execute("UPDATE clip_found SET keyword=?, rank=? WHERE post_id=?", (keyword, rank, pid))
        # 처음 찾은 제품으로 묶는다 (재분류해도 유지). 완료한 영상은 그대로.
        c.execute("""UPDATE social_posts SET topic_product=? WHERE post_id=? AND topic_product IS NULL
                     AND status NOT IN ('answered','skipped')""", (product, pid))


def found_info(store: Store, post_ids: list[str]) -> dict[str, dict]:
    setup(store)
    out: dict[str, dict] = {}
    ids = list(dict.fromkeys(post_ids))
    with store._conn() as c:
        for i in range(0, len(ids), 500):
            chunk = ids[i : i + 500]
            for r in c.execute(f"SELECT * FROM clip_found WHERE post_id IN ({','.join('?' * len(chunk))})", chunk):
                out[r["post_id"]] = dict(r)
    return out


# ---------------------------------------------------------------- 모으기

def clip_products(cfg, store: Store) -> list[dict]:
    """클립 칸 제품: 설정 파일 제품(수집 멈춘 것 빼고) + 쓰레드 칸에서 만든 제품."""
    from . import threads_hub
    return threads_hub.all_products(cfg, store)


def search_sorts(sort: str) -> list[str]:
    """검색어마다 찾는 정렬 두 가지: 고른 정렬 + 최신순 (최신순을 골랐으면 + 관련도순)."""
    sort = sort if sort in SORTS else "rel"
    return [sort, "rel" if sort == "new" else "new"]


WORD_STATS_KEY = "clip_word_stats"


def word_stats(store: Store) -> dict:
    """지난번 찾기에서 검색어마다 찾은 영상 수: {"at": 시각, "products": {제품: [{word, found, fresh, error}]}}."""
    return store.kv_get(WORD_STATS_KEY) or {"at": None, "products": {}}


def collect_clips(cfg, store: Store, log: Callable[[str], None] = print, session: requests.Session | None = None,
                  now: datetime | None = None, delay: float | None = None) -> ClipSummary:
    setup(store)
    s = _session(session)
    delay = REQUEST_DELAY if delay is None else delay
    st = settings(store)
    sorts = search_sorts(st["sort"])
    out = ClipSummary()
    touched: list[str] = []
    new_ids: list[str] = []
    stats: dict[str, list[dict]] = {}
    for p in clip_products(cfg, store):
        words = search_words(cfg, store, p["id"])
        if not words:
            continue
        exclude = product_keywords(store, p["id"])["exclude"]
        product_seen: set[str] = set()  # 이 제품의 앞 검색어에서 이미 나온 영상
        stats[p["id"]] = []
        for word, _src in words:
            cards: list[ClipCard] = []
            got: set[str] = set()
            failed: list[str] = []
            for so in sorts:
                try:
                    found = search_clips(word, so, st["days"], session=s, now=now)
                except ClipError as e:
                    failed.append(str(e))
                    out.errors.append(f"{p['name']} '{word}' ({SORTS[so]}): {e}")
                    log(f"  ! 클립 '{word}' ({SORTS[so]}) 검색 실패: {e}")
                    continue
                finally:
                    if delay:
                        time.sleep(delay)
                out.searches += 1
                n = 0
                for card in found:
                    if excluded(card.text, exclude):
                        continue
                    n += 1
                    if n > st["per_keyword"]:
                        break
                    if card.media_id not in got:  # 두 정렬에 같이 나온 영상은 한 번만
                        got.add(card.media_id)
                        cards.append(card)
            now_s = iso(now_kst())
            for rank, card in enumerate(cards, 1):  # 고른 정렬 결과가 앞, 그다음 최신순에서 더 나온 영상
                post = card_post(card)
                out.found += 1
                if store.upsert_social(post, word, now=now):
                    out.new += 1
                    new_ids.append(card.media_id)
                _remember(store, post.post_id, p["id"], word, rank, now_s)
                touched.append(post.post_id)
            fresh = len(got - product_seen)
            product_seen |= got
            stats[p["id"]].append({"word": word, "found": len(cards), "fresh": fresh,
                                   "error": failed[0] if len(failed) == len(sorts) else ""})
    if stats:
        store.kv_set(WORD_STATS_KEY, {"at": iso(now or now_kst()), "products": stats})
    # 새 영상은 카드 정보로 제목·설명·올린 시각·댓글 수를 정확하게
    for mid in list(dict.fromkeys(new_ids))[:NEW_INFO_PER_RUN]:
        try:
            update_info(store, fetch_info(mid, session=s))
            out.infos += 1
        except ClipError:
            pass
        if delay:
            time.sleep(delay)
    if touched:
        store.classify_social(social_matcher(cfg), touched)
    return out


def next_collect_time(store: Store, now: datetime | None = None) -> datetime | None:
    """다음 자동 찾기: 설정한 시각(오전 9시·오후 3시 등) 중 아직 안 한 가장 이른 때. 꺼 두면 None."""
    hours = TIMES[settings(store)["times"]][0]
    if not hours:
        return None
    now = now or now_kst()
    runs = store.recent_runs(1, mode="clip")
    last = from_iso(runs[0]["started_at"]) if runs else None
    slots = [now.replace(hour=h, minute=0, second=0, microsecond=0) for h in sorted(hours)]
    passed = [t for t in slots if t <= now]
    if passed and (last is None or last < passed[-1]):
        return now  # 지난 시각인데 아직 안 찾음
    upcoming = [t for t in slots if t > now]
    if upcoming:
        return upcoming[0]
    return slots[0] + timedelta(days=1)


def purge(store: Store, keep_days: int = 30, now: datetime | None = None) -> int:
    """오래된 장면 사진·기록 정리 (영상은 social_posts 의 정리 규칙을 따름)."""
    setup(store)
    now = now or now_kst()
    old = iso(now - timedelta(days=keep_days))
    with store._conn() as c:
        ids = [r[0] for r in c.execute("SELECT media_id FROM clip_watch WHERE COALESCE(watched_at, started_at) < ?", (old,))]
        for i in range(0, len(ids), 500):
            chunk = ids[i : i + 500]
            marks = ",".join("?" * len(chunk))
            c.execute(f"DELETE FROM clip_frames WHERE media_id IN ({marks})", chunk)
        c.execute("DELETE FROM clip_found WHERE post_id NOT IN (SELECT post_id FROM social_posts)")
        return len(ids)


def watch_row(store: Store, media_id: str) -> dict | None:
    setup(store)
    with store._conn() as c:
        row = c.execute("SELECT * FROM clip_watch WHERE media_id=?", (media_id,)).fetchone()
    if row is None:
        return None
    d = dict(row)
    for k, default in (("summary", []), ("scenes", []), ("comments", {}), ("used", [])):
        try:
            d[k] = json.loads(d[k]) if d[k] else default
        except ValueError:
            d[k] = default
    return d


def watch_rows(store: Store, media_ids: list[str]) -> dict[str, dict]:
    setup(store)
    out: dict[str, dict] = {}
    ids = list(dict.fromkeys(media_ids))
    with store._conn() as c:
        for i in range(0, len(ids), 500):
            chunk = ids[i : i + 500]
            for r in c.execute(
                f"SELECT media_id, status, step, mode, started_at FROM clip_watch WHERE media_id IN ({','.join('?' * len(chunk))})",
                chunk,
            ):
                out[r["media_id"]] = dict(r)
    return out
