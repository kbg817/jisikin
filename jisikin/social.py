"""유튜브 · 쓰레드에서 제품 관련 영상과 글을 찾는다.

- 유튜브: YouTube Data API v3 (search.list 로 유튜브 검색 결과 순 영상 → videos.list 로 조회수·좋아요·댓글 수)
- 쓰레드: Threads API keyword_search (threads_keyword_search 권한이 있는 토큰 필요)

찾은 글은 지식iN 질문과 같은 규칙(제품 키워드·카테고리 점수)으로 분류하고,
직원이 댓글을 단 뒤 [✓ 댓글완료] 를 누르는 방식으로 관리한다. 댓글을 자동으로 올리지는 않는다.
"""
from __future__ import annotations

import html
import re
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import Callable

import requests

from .config import AppConfig, naver_credentials, threads_token, youtube_key
from .matcher import Matcher
from .storage import Store, iso, now_kst

PLATFORMS = {"youtube": "유튜브", "threads": "쓰레드", "cafe": "네이버 카페"}

YT_SEARCH_URL = "https://www.googleapis.com/youtube/v3/search"
YT_COMMENTS_URL = "https://www.googleapis.com/youtube/v3/commentThreads"
YT_COMMENTS_UNITS = 1      # commentThreads.list 1회 사용량
YT_VIDEOS_URL = "https://www.googleapis.com/youtube/v3/videos"
YT_SEARCH_UNITS = 100      # search.list 1회 사용량
YT_VIDEOS_UNITS = 1        # videos.list 1회 사용량
YT_SHORTS_MAX_SECONDS = 180  # 숏츠는 3분 이하
YT_SHORTS_URL = "https://www.youtube.com/shorts/{}"
# 유튜브 할당량은 태평양 시간 자정에 초기화된다 (서머타임은 무시하고 1시간 일찍 넘어가도 상한 안이면 문제없음)
YT_QUOTA_TZ = timezone(timedelta(hours=-8))

TH_API = "https://graph.threads.net/v1.0"
TH_SEARCH_URL = f"{TH_API}/keyword_search"
TH_REFRESH_URL = "https://graph.threads.net/refresh_access_token"
TH_FIELDS = "id,text,media_type,permalink,timestamp,username"
TH_EXTRA_FIELDS = ",has_replies,is_reply,is_quote_post"   # 안 되는 앱이면 위 기본 필드만으로 다시 검색
TH_DAILY_SEARCHES = 2200   # 키워드 검색 한도 (24시간)
TH_INSIGHT_METRICS = "views,likes,replies,reposts,quotes,shares"
# 쓰레드 기능별로 토큰에 있어야 하는 권한 (없으면 화면에 이 이름을 알려 줌)
TH_PERMISSIONS = {
    "search": "threads_keyword_search",
    "basic": "threads_basic",
    "insights": "threads_manage_insights",
    "replies": "threads_read_replies",
    "publish": "threads_content_publish",
    "reply": "threads_manage_replies",
    "profile": "threads_profile_discovery",
}
TH_REFRESH_DAYS = 7        # 장기 토큰(60일)을 이 주기로 연장해 만료되지 않게 한다

MAX_FAILS = 3              # 한 곳에서 검색이 연속으로 이만큼 실패하면 이번 수집에선 그만


class SocialError(Exception):
    def __init__(self, message: str, fatal: bool = False, reason: str = "", raw: str = ""):
        super().__init__(message)
        self.raw = raw  # 상대 서버가 보낸 원래 오류 (쓰레드: Meta 원문과 번호)
        self.fatal = fatal  # True 면 남은 검색도 같은 이유로 실패할 것 (키 오류, 할당량 소진 등)
        self.reason = reason  # 유튜브 API 오류 이유 (commentsDisabled, videoNotFound 등)


@dataclass
class SocialPost:
    platform: str               # youtube / threads / cafe
    post_id: str                # yt:<영상 id> / th:<글 id> / cafe:<카페>/<글 번호>
    url: str
    title: str = ""
    body: str = ""
    author: str = ""
    author_url: str = ""
    thumbnail: str = ""
    published_at: datetime | None = None
    views: int | None = None
    likes: int | None = None
    comments: int | None = None
    duration: int | None = None     # (유튜브) 영상 길이(초)
    is_short: bool | None = None    # (유튜브) 숏츠 여부
    media_type: str = ""            # (쓰레드) TEXT_POST / IMAGE / VIDEO / CAROUSEL_ALBUM ...
    has_replies: bool | None = None  # (쓰레드) 답글이 달렸는지
    is_reply: bool | None = None    # (쓰레드) 남의 글에 단 답글이면 True


def parse_duration(text: str | None) -> int | None:
    """ISO 8601 길이 (PT1H2M3S) → 초."""
    m = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?", text or "")
    if not m or not text or text == "P":
        return None
    d, h, mi, s = (int(x or 0) for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + s


@dataclass
class SocialSummary:
    queries: int = 0
    fetched: int = 0
    new_total: int = 0
    new_relevant: int = 0
    per_platform: dict[str, int] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    seconds: float = 0.0

    def text(self) -> str:
        per = ", ".join(f"{PLATFORMS[k]} {v}건" for k, v in self.per_platform.items())
        s = (
            f"[유튜브·쓰레드] 검색어 {self.queries}개, 가져온 글 {self.fetched}건 ({per or '-'}), "
            f"새 글 {self.new_total}건 (관련 {self.new_relevant}건), {self.seconds:.0f}초"
        )
        if self.errors:
            s += f", 오류 {len(self.errors)}건"
        return s


def _int(v) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        # 유튜브 2026-09-29T10:00:00Z / 쓰레드 2026-09-29T10:00:00+0000
        v = value.replace("Z", "+00:00")
        if len(v) >= 5 and v[-5] in "+-" and v[-3] != ":":
            v = v[:-2] + ":" + v[-2:]
        return datetime.fromisoformat(v)
    except ValueError:
        return None


def _error_body(res: requests.Response) -> dict:
    try:
        return (res.json() or {}).get("error") or {}
    except ValueError:
        return {}


# ---------------------------------------------------------------- 유튜브

class YouTubeBudget:
    """유튜브 API 하루 사용량(유닛)을 세고, 상한에 닿으면 멈춘다. (무료 10,000 유닛/일)"""

    def __init__(self, store: Store, daily_limit: int):
        self.store = store
        self.daily_limit = daily_limit

    def _key(self) -> str:
        return f"yt_units:{datetime.now(YT_QUOTA_TZ):%Y-%m-%d}"

    def used(self) -> int:
        return int(self.store.kv_get(self._key(), 0) or 0)

    def check(self, units: int) -> None:
        if self.daily_limit > 0 and self.used() + units > self.daily_limit:
            raise SocialError(
                f"오늘 유튜브 API 사용량 상한({self.daily_limit:,})에 도달해 유튜브 검색을 멈췄습니다. "
                "오후 5시(한국 시간)쯤 다시 시작합니다.",
                fatal=True,
            )

    def record(self, units: int) -> None:
        self.store.kv_incr(self._key(), units)


class YouTubeClient:
    def __init__(
        self, api_key: str, budget: YouTubeBudget | None = None, session: requests.Session | None = None,
        order: str = "relevance",
    ):
        self.api_key = api_key
        self.budget = budget
        self.order = order
        self.session = session or requests.Session()

    def _get(self, url: str, params: dict, units: int) -> dict:
        if self.budget:
            self.budget.check(units)
        try:
            res = self.session.get(url, params={**params, "key": self.api_key}, timeout=20)
        except requests.RequestException as e:
            raise SocialError(f"유튜브에 연결할 수 없습니다: {e.__class__.__name__}") from e
        if self.budget:
            self.budget.record(units)  # 실패한 요청도 할당량을 쓴다
        if res.status_code == 200:
            return res.json()
        err = _error_body(res)
        reason = ((err.get("errors") or [{}])[0] or {}).get("reason", "")
        msg = re.sub(r"<[^>]+>", "", str(err.get("message") or res.reason or ""))
        if url == YT_COMMENTS_URL and reason == "forbidden":
            # 이 영상의 댓글만 못 보는 것 — 키 문제가 아니므로 다른 영상은 계속 확인한다
            raise SocialError("유튜브가 이 영상의 댓글을 볼 수 없다고 합니다.", reason=reason)
        if reason in ("quotaExceeded", "dailyLimitExceeded"):
            raise SocialError("유튜브 API 오늘 할당량(10,000)을 모두 썼습니다. 오후 5시(한국 시간)쯤 풀립니다.", fatal=True)
        if reason == "keyInvalid" or (reason == "badRequest" and "api key" in msg.lower()):
            raise SocialError("유튜브 API 키가 올바르지 않습니다. [설정] > API 키를 확인하세요.", fatal=True)
        if reason in ("accessNotConfigured", "forbidden", "ipRefererBlocked", "keyExpired"):
            raise SocialError(
                f"유튜브 API 를 쓸 수 없습니다 ({reason}). Google Cloud 콘솔에서 'YouTube Data API v3' 를 사용 설정했는지, "
                "키에 API 제한을 걸었다면 이 API 가 허용되어 있는지 확인하세요.",
                fatal=True,
            )
        raise SocialError(f"유튜브 API 오류 ({res.status_code}): {msg}", reason=reason or f"http{res.status_code}")

    def search(self, query: str, since: datetime, limit: int) -> list[SocialPost]:
        data = self._get(
            YT_SEARCH_URL,
            {
                "part": "snippet", "q": query, "type": "video", "order": self.order,
                "maxResults": max(1, min(limit, 50)),
                "publishedAfter": since.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "regionCode": "KR", "relevanceLanguage": "ko",
            },
            YT_SEARCH_UNITS,
        )
        posts: list[SocialPost] = []
        for it in data.get("items") or []:
            vid = (it.get("id") or {}).get("videoId")
            if not vid:
                continue
            sn = it.get("snippet") or {}
            thumbs = sn.get("thumbnails") or {}
            posts.append(
                SocialPost(
                    platform="youtube",
                    post_id=f"yt:{vid}",
                    url=f"https://www.youtube.com/watch?v={vid}",
                    title=html.unescape(sn.get("title") or ""),
                    body=html.unescape(sn.get("description") or ""),
                    author=html.unescape(sn.get("channelTitle") or ""),
                    author_url=f"https://www.youtube.com/channel/{sn['channelId']}" if sn.get("channelId") else "",
                    thumbnail=(thumbs.get("medium") or thumbs.get("default") or {}).get("url", ""),
                    published_at=_parse_time(sn.get("publishedAt")),
                )
            )
        if posts:
            self._fill_stats(posts)
        return posts

    def _fill_stats(self, posts: list[SocialPost]) -> None:
        """조회수·좋아요·댓글 수와 전체 설명(검색 결과의 설명은 잘려 있음)."""
        by_id = {p.post_id[3:]: p for p in posts}
        data = self._get(YT_VIDEOS_URL, {"part": "statistics,snippet,contentDetails", "id": ",".join(by_id)}, YT_VIDEOS_UNITS)
        for v in data.get("items") or []:
            p = by_id.get(v.get("id"))
            if not p:
                continue
            st = v.get("statistics") or {}
            p.views, p.likes, p.comments = _int(st.get("viewCount")), _int(st.get("likeCount")), _int(st.get("commentCount"))
            desc = (v.get("snippet") or {}).get("description")
            if desc:
                p.body = desc
            p.duration = parse_duration((v.get("contentDetails") or {}).get("duration"))
            p.is_short = self._is_short(v.get("id"), p.duration)
            if p.is_short:
                p.url = YT_SHORTS_URL.format(v.get("id"))  # 숏츠 화면으로 열어야 댓글 달기 편함

    def top_comments(self, video_id: str, search: str = "") -> list[dict]:
        """영상의 공개 댓글 (인기순 최대 100개). search 가 있으면 그 글자가 들어간 댓글만.
        API 키로는 다른 사람에게 보이는 댓글만 나오므로, 삭제·스팸 처리된 댓글은 여기 없다."""
        return self._comments(video_id, "relevance", search=search)[0]

    def newest_comments(self, video_id: str, page: str = "") -> tuple[list[dict], str]:
        """영상의 공개 댓글 100개 (최신순)와 다음 쪽 열쇠 (마지막 쪽이면 "")."""
        return self._comments(video_id, "time", page=page)

    def _comments(self, video_id: str, order: str, search: str = "", page: str = "") -> tuple[list[dict], str]:
        params = {"part": "snippet", "videoId": video_id, "order": order, "maxResults": 100, "textFormat": "plainText"}
        if search:
            params["searchTerms"] = search
        if page:
            params["pageToken"] = page
        data = self._get(YT_COMMENTS_URL, params, YT_COMMENTS_UNITS)
        out = []
        for it in data.get("items") or []:
            sn = ((it.get("snippet") or {}).get("topLevelComment") or {}).get("snippet") or {}
            out.append({
                "text": html.unescape(sn.get("textOriginal") or sn.get("textDisplay") or ""),
                "author": sn.get("authorDisplayName") or "",
                "likes": _int(sn.get("likeCount")),
                "replies": _int((it.get("snippet") or {}).get("totalReplyCount")),
                "published_at": _parse_time(sn.get("publishedAt")),
            })
        return out, data.get("nextPageToken") or ""

    def comment_count(self, video_id: str) -> tuple[bool, int | None]:
        """(영상이 있나, 댓글 수). 댓글을 막은 영상은 유튜브가 댓글 수를 주지 않아 None."""
        items = self._get(YT_VIDEOS_URL, {"part": "statistics", "id": video_id}, YT_VIDEOS_UNITS).get("items") or []
        return bool(items), _int((items[0].get("statistics") or {}).get("commentCount")) if items else None

    def _is_short(self, vid: str, seconds: int | None) -> bool | None:
        """API 에는 숏츠 표시가 없어서, 3분 이하 영상만 youtube.com/shorts/<id> 로 확인한다.
        숏츠면 그 주소가 그대로 열리고(200), 일반 영상이면 watch 주소로 넘어간다(3xx). 할당량은 쓰지 않는다."""
        if seconds is None:
            return None
        if seconds == 0 or seconds > YT_SHORTS_MAX_SECONDS:
            return False
        try:
            res = self.session.head(YT_SHORTS_URL.format(vid), allow_redirects=False, timeout=10)
            if res.status_code == 200:
                return True
            if 300 <= res.status_code < 400:
                return False
        except (requests.RequestException, AttributeError):
            pass
        return True  # 확인 못 하면 길이로 판단 (3분 이하 = 숏츠)


# ---------------------------------------------------------------- 쓰레드

class ThreadsBudget:
    """쓰레드 키워드 검색 횟수(하루 2,200회)를 세고, 상한에 닿으면 멈춘다. 한국 날짜 기준."""

    def __init__(self, store: Store, daily_limit: int = TH_DAILY_SEARCHES):
        self.store = store
        self.daily_limit = daily_limit

    def _key(self) -> str:
        return f"th_calls:{now_kst():%Y-%m-%d}"

    def used(self) -> int:
        return int(self.store.kv_get(self._key(), 0) or 0)

    def check(self) -> None:
        if self.daily_limit > 0 and self.used() >= self.daily_limit:
            raise SocialError(f"오늘 쓰레드 검색 {self.daily_limit:,}회를 모두 썼습니다. 내일 다시 찾습니다.", fatal=True)

    def record(self, n: int = 1) -> None:
        self.store.kv_incr(self._key(), n)


def _th_post(p: dict) -> SocialPost | None:
    pid = str(p.get("id") or "")
    if not pid:
        return None
    user = p.get("username") or ""
    return SocialPost(
        platform="threads",
        post_id=f"th:{pid}",
        url=p.get("permalink") or (f"https://www.threads.net/@{user}" if user else "https://www.threads.net/"),
        body=p.get("text") or "",
        author=user,
        author_url=f"https://www.threads.net/@{user}" if user else "",
        published_at=_parse_time(p.get("timestamp")),
        media_type=p.get("media_type") or "",
        has_replies=p.get("has_replies") if isinstance(p.get("has_replies"), bool) else None,
        is_reply=p.get("is_reply") if isinstance(p.get("is_reply"), bool) else None,
    )


class ThreadsClient:
    def __init__(self, token: str, session: requests.Session | None = None, budget: ThreadsBudget | None = None):
        self.token = token
        self.session = session or requests.Session()
        self.budget = budget
        self._extra_fields = True

    def _call(self, method: str, url: str, params: dict, need: str = "basic") -> dict:
        params = {**params, "access_token": self.token}
        try:
            if method == "POST":
                res = self.session.post(url, data=params, timeout=30)
            else:
                res = self.session.get(url, params=params, timeout=20)
        except requests.RequestException as e:
            raise SocialError(f"쓰레드에 연결할 수 없습니다: {e.__class__.__name__}") from e
        if res.status_code == 200:
            try:
                return res.json() or {}
            except ValueError:
                return {}
        err = _error_body(res)
        code, msg = err.get("code"), err.get("message") or res.reason
        nums = "/".join(str(x) for x in (code, err.get("error_subcode")) if x)
        raw = f"{msg} ({nums or res.status_code})".replace(self.token or "\0", "•••")[:300]
        if code == 190 or res.status_code == 401:
            raise SocialError("쓰레드 토큰이 만료되었거나 올바르지 않습니다. [설정] > API 키에 새 토큰을 넣어 주세요.",
                              fatal=True, reason="token", raw=raw)
        if code in (10, 200) or "permission" in str(msg).lower():
            perm = TH_PERMISSIONS.get(need, "threads_basic")
            what = {
                "search": "키워드 검색", "insights": "내 글 숫자 보기", "replies": "답글 읽기", "publish": "글 올리기",
                "reply": "답글 달기", "profile": "다른 계정 글 보기",
            }.get(need, "쓰레드 사용")
            raise SocialError(
                f"쓰레드 토큰에 {what} 권한({perm})이 없습니다. Meta 개발자 앱에서 권한을 추가한 뒤 토큰을 다시 발급해 주세요.",
                fatal=True, reason="permission", raw=raw,
            )
        if code in (4, 17, 32, 613) or res.status_code == 429:
            raise SocialError("쓰레드 검색 한도(24시간에 2,200회)에 걸렸습니다. 잠시 후 다시 시도합니다.", fatal=True)
        raise SocialError(f"쓰레드 API 오류 ({res.status_code}): {msg}", reason=str(code or ""), raw=raw)

    # --- 키워드 검색 (남의 글: Meta 앱 검토를 받기 전에는 내 글만 나옴)
    def search(self, query: str, since: datetime, limit: int, search_type: str = "RECENT") -> list[SocialPost]:
        if self.budget:
            self.budget.check()
        params = {
            "q": query, "search_type": search_type if search_type in ("TOP", "RECENT") else "RECENT",
            "fields": TH_FIELDS + (TH_EXTRA_FIELDS if self._extra_fields else ""),
            "since": int(since.timestamp()), "limit": max(1, min(limit, 100)),
        }
        try:
            data = self._call("GET", TH_SEARCH_URL, params, need="search")
        except SocialError as e:
            if not (self._extra_fields and e.reason == "100"):
                raise
            self._extra_fields = False  # 추가 필드를 못 쓰는 앱: 기본 필드로 다시
            data = self._call("GET", TH_SEARCH_URL, {**params, "fields": TH_FIELDS}, need="search")
        finally:
            if self.budget:
                self.budget.record()
        return [p for p in (_th_post(d) for d in data.get("data") or []) if p]

    def token_info(self) -> dict:
        """이 토큰에 실제로 담긴 권한(scopes)과 만료 시각 (debug_token)."""
        data = self._call("GET", f"{TH_API}/debug_token", {"input_token": self.token})
        return data.get("data") or {}

    # --- 내 계정
    def me(self) -> dict:
        return self._call("GET", f"{TH_API}/me", {"fields": "id,username"})

    def my_threads(self, limit: int = 25) -> list[dict]:
        data = self._call(
            "GET", f"{TH_API}/me/threads",
            {"fields": "id,text,permalink,timestamp,media_type,username", "limit": max(1, min(limit, 100))},
        )
        return [d for d in data.get("data") or [] if d.get("id")]

    def media_insights(self, media_id: str) -> dict[str, int]:
        data = self._call("GET", f"{TH_API}/{media_id}/insights", {"metric": TH_INSIGHT_METRICS}, need="insights")
        out: dict[str, int] = {}
        for m in data.get("data") or []:
            values = m.get("values") or []
            v = (m.get("total_value") or {}).get("value")
            if v is None and values:
                v = values[-1].get("value")
            if m.get("name") and _int(v) is not None:
                out[m["name"]] = _int(v)
        return out

    def followers(self) -> int | None:
        data = self._call("GET", f"{TH_API}/me/threads_insights", {"metric": "followers_count"}, need="insights")
        for m in data.get("data") or []:
            if m.get("name") == "followers_count":
                return _int((m.get("total_value") or {}).get("value"))
        return None

    def replies(self, media_id: str) -> list[dict]:
        data = self._call(
            "GET", f"{TH_API}/{media_id}/replies",
            {"fields": "id,text,username,timestamp,permalink", "reverse": "false"}, need="replies",
        )
        return [d for d in data.get("data") or [] if d.get("id")]

    def publish_text(self, text: str, reply_to_id: str | None = None) -> str:
        """글(또는 답글)을 올리고 새 글 id 를 돌려준다. 컨테이너를 만든 뒤 올리는 2단계."""
        params = {"media_type": "TEXT", "text": text}
        if reply_to_id:
            params["reply_to_id"] = reply_to_id
        need = "reply" if reply_to_id else "publish"
        created = self._call("POST", f"{TH_API}/me/threads", params, need=need)
        cid = created.get("id")
        if not cid:
            raise SocialError("쓰레드 글을 만들지 못했습니다.")
        done = self._call("POST", f"{TH_API}/me/threads_publish", {"creation_id": cid}, need=need)
        if not done.get("id"):
            raise SocialError("쓰레드에 올리지 못했습니다.")
        return str(done["id"])

    # --- 다른 계정 (지켜보는 계정, 주소로 넣은 글)
    def profile_posts(self, username: str, limit: int = 25) -> list[SocialPost]:
        data = self._call(
            "GET", f"{TH_API}/profile_posts",
            {"username": username.lstrip("@"), "fields": TH_FIELDS, "limit": max(1, min(limit, 100))}, need="profile",
        )
        return [p for p in (_th_post(d) for d in data.get("data") or []) if p]

    def profile_lookup(self, username: str) -> dict:
        """공개 계정 소개: username, name, biography, follower_count, is_verified ..."""
        return self._call("GET", f"{TH_API}/profile_lookup", {"username": username.lstrip("@")}, need="profile")

    def oembed(self, url: str) -> dict:
        """공개 글 주소 → {html, author_name ...}. 본문 글자는 html 안 blockquote 에서 꺼낸다."""
        return self._call("GET", f"{TH_API}/oembed", {"url": url})

    def refresh(self) -> str | None:
        """장기 토큰 연장 (60일 → 새 60일). 실패하면 None."""
        try:
            res = self.session.get(
                TH_REFRESH_URL, params={"grant_type": "th_refresh_token", "access_token": self.token}, timeout=20
            )
            if res.status_code == 200:
                return (res.json() or {}).get("access_token") or None
        except (requests.RequestException, ValueError):
            pass
        return None


def oembed_text(html_text: str) -> str:
    """oEmbed html 에서 글 본문만 꺼낸다 (태그·주소 제거)."""
    m = re.search(r"<blockquote[^>]*>(.*?)</blockquote>", html_text or "", re.S)
    body = m.group(1) if m else (html_text or "")
    body = re.sub(r"<br\s*/?>", "\n", body)
    body = re.sub(r"<a [^>]*>.*?</a>", "", body, flags=re.S)
    body = re.sub(r"<[^>]+>", "", body)
    lines = [html.unescape(x).strip() for x in body.split("\n")]
    return "\n".join(x for x in lines if x).strip()


# ---------------------------------------------------------------- 분류 · 수집

def social_matcher(cfg: AppConfig) -> Matcher:
    """지식iN 분류 규칙 + 제품별 social.keywords(브랜드명 등)도 제품 키워드로 친다."""
    products = []
    for p in cfg.products:
        extra = [k for k in p.social_queries() + p.cafe_queries() if k not in p.keywords]
        products.append(replace(p, keywords=list(p.keywords) + extra))
    return Matcher(products)


def social_status() -> dict[str, bool]:
    return {"youtube": youtube_key() is not None, "threads": threads_token() is not None, "cafe": naver_credentials() is not None}


def make_clients(cfg: AppConfig, store: Store) -> dict[str, object]:
    clients: dict[str, object] = {}
    key, token = youtube_key(), threads_token()
    if key:
        clients["youtube"] = YouTubeClient(key, YouTubeBudget(store, cfg.settings.youtube_daily_units), order=cfg.settings.youtube_order)
    if token:
        clients["threads"] = ThreadsClient(token, budget=ThreadsBudget(store))
    return clients


def maybe_refresh_threads_token(
    client: ThreadsClient, store: Store, save_token: Callable[[str], None] | None, log: Callable[[str], None]
) -> None:
    last = store.kv_get("threads_token_refreshed_at")
    if last and (now_kst() - datetime.fromisoformat(last)) < timedelta(days=TH_REFRESH_DAYS):
        return
    new = client.refresh()
    store.kv_set("threads_token_refreshed_at", iso(now_kst()))  # 실패해도 매번 다시 시도하지 않게
    if new and new != client.token:
        client.token = new
        if save_token:
            save_token(new)
        log("쓰레드 토큰을 연장했습니다 (앞으로 60일)")


def collect_social(
    cfg: AppConfig,
    store: Store,
    clients: dict[str, object] | None = None,
    log: Callable[[str], None] = print,
    save_threads_token: Callable[[str], None] | None = None,
) -> SocialSummary:
    from .threads_hub import drop_forgotten  # threads_hub 가 이 파일을 쓰므로 여기서 부름

    started = time.monotonic()
    s = cfg.settings
    summary = SocialSummary()
    if clients is None:
        clients = make_clients(cfg, store)
    run_id = store.start_run("social")
    touched: list[str] = []
    new_ids: set[str] = set()
    try:
        queries = cfg.social_queries()
        summary.queries = len(queries)
        if not clients:
            summary.errors.append("유튜브 API 키나 쓰레드 토큰이 없습니다. [설정] > API 키에 넣어 주세요.")
        if isinstance(clients.get("threads"), ThreadsClient):
            maybe_refresh_threads_token(clients["threads"], store, save_threads_token, log)
        for platform, client in clients.items():
            limit = s.youtube_results if platform == "youtube" else s.threads_results
            since = now_kst() - timedelta(days=s.social_age_days(platform))
            fails = 0
            for q in queries:
                try:
                    posts = client.search(q, since, limit)
                except SocialError as e:
                    summary.errors.append(f"{PLATFORMS[platform]} '{q}': {e}")
                    log(f"  ! {PLATFORMS[platform]} '{q}' 검색 실패: {e}")
                    fails += 1
                    if e.fatal or fails >= MAX_FAILS:
                        break
                    continue
                fails = 0
                if platform == "threads":
                    posts = drop_forgotten(store, posts)
                for post in posts:
                    summary.fetched += 1
                    summary.per_platform[platform] = summary.per_platform.get(platform, 0) + 1
                    touched.append(post.post_id)
                    if store.upsert_social(post, q):
                        new_ids.add(post.post_id)
        store.classify_social(social_matcher(cfg), touched)
        summary.new_total = len(new_ids)
        summary.new_relevant = sum(1 for pid in new_ids if (store.get_social(pid) or {}).get("product"))
        store.purge_social(s.keep_days)
    except Exception as e:
        summary.errors.append(f"내부 오류: {e!r}")
        raise
    finally:
        summary.seconds = time.monotonic() - started
        store.finish_run(
            run_id, queries=summary.queries, fetched=summary.fetched, new_total=summary.new_total,
            new_relevant=summary.new_relevant, errors=summary.errors[:50],
        )
    return summary
