"""작업 결과: 답변완료·댓글완료 한 글에 내 답변/댓글이 아직 보이는지 하루 한 번 확인한다.

어떤 답변/댓글이 '내 것'인지는 [완료]를 누를 때 저장된 최종 글(초안 칸 내용)로 찾는다.
계정 이름이 바뀌어도 상관없고, 올리면서 조금 고친 정도는 비슷한 글로 인정한다.
저장된 내용이 없으면 제품 이름(예: 신의소리)이 들어 있는 답변·댓글을 찾아 그 내용을 저장한다.

- 지식iN: 질문 페이지를 열어 내 답변 문장이 페이지에 있는지 + 채택 여부 + 답변 중 몇 번째인지·좋아요 수
          (좋아요 많은 답변이 위로 가므로, 다른 업체 답변에 밀렸는지 매일 본다)
- 유튜브: 공개 댓글(인기순 100개) 중 내 댓글이 있는지 + 몇 위인지·좋아요 수.
          API 키로는 남에게 보이는 댓글만 나오므로, 없으면 삭제·스팸 처리로 숨겨진 것.
          유튜브가 인기순 요청에 오류를 보내는 영상은 최신순으로 훑어서 확인한다.
- 쓰레드: Meta 검수 전에는 남의 글 답글을 볼 수 없어 확인하지 않음
"""
from __future__ import annotations

import copy
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from typing import Callable

from bs4 import BeautifulSoup

from .collector import make_client
from .config import AppConfig, youtube_key
from .naver import UNKNOWN_TITLE, NaverClient, NaverError, _parse_answer_count, parse_korean_datetime
from .social import SocialError, YouTubeBudget, YouTubeClient
from .storage import Store, from_iso, now_kst

# 확인 결과
VISIBLE = "visible"            # 보임
MISSING = "missing"            # 안 보임 (삭제·숨김 의심)
GONE = "gone"                  # 질문·영상 자체가 삭제됨
COMMENTS_OFF = "comments_off"  # 영상 댓글이 막힘
NO_TEXT = "no_text"            # 저장된 답변/댓글 내용이 없어 확인 불가
ERROR = "error"                # 이번에는 확인 실패 (다음에 다시)

_GONE_RE = re.compile(r"삭제되었거나\s*존재하지\s*않|존재하지\s*않는\s*(질문|게시물|페이지)|삭제된\s*(질문|게시물)|비공개\s*처리된")
_ADOPTED_RE = re.compile(r"질문자\s*채택|질문자가\s*채택|채택된\s*답변|지식인\s*채택|채택\s*답변")
_ANSWER_ITEM_SELECTORS = ["[class*='answer-content__item']", "._answer", "._answerComponent", "[class*='answerDetail']"]


@dataclass
class TrackSummary:
    items: int = 0
    checked: int = 0
    visible: int = 0
    missing: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)
    seconds: float = 0.0

    def text(self) -> str:
        s = f"{self.checked}건 확인 — 보임 {self.visible} · 안 보임 {self.missing}"
        if self.skipped:
            s += f" · 건너뜀 {self.skipped}"
        if self.errors:
            s += f" · 오류 {len(self.errors)}"
        return s + f" ({self.seconds:.0f}초)"


# ---------------------------------------------------------------- 글 비교

def normalize(text: str) -> str:
    """띄어쓰기·문장부호·이모지를 빼고 비교 (올리면서 줄바꿈이 바뀌어도 같은 글로 보게)."""
    return re.sub(r"[^0-9a-z가-힣]", "", (text or "").lower())


def _pieces(text: str) -> list[str]:
    parts = [normalize(p) for p in re.split(r"[.!?。\n~…]+", text or "")]
    parts = [p for p in parts if len(p) >= 8]
    if not parts:
        whole = normalize(text)
        return [whole] if len(whole) >= 4 else []
    return parts


def text_found(mine: str, haystack: str, haystack_normalized: bool = False) -> bool:
    """내 글의 문장 절반 이상이 haystack 에 그대로 들어 있으면 True."""
    pieces = _pieces(mine)
    if not pieces:
        return False
    hay = haystack if haystack_normalized else normalize(haystack)
    hits = sum(1 for p in pieces if p in hay)
    return hits * 2 >= len(pieces)


def same_text(mine: str, other: str) -> bool:
    """댓글 하나와 비교: 문장 절반 이상이 같거나, 전체가 60% 이상 비슷하면 같은 글."""
    a, b = normalize(mine), normalize(other)
    if not a or not b:
        return False
    if text_found(mine, b, haystack_normalized=True):
        return True
    return SequenceMatcher(None, a, b, autojunk=False).ratio() >= 0.6


def search_phrase(mine: str) -> str:
    """유튜브 댓글 검색어: 내 글에서 가장 긴 문장 앞부분 (띄어쓰기는 유지)."""
    parts = [p.strip() for p in re.split(r"[.!?。\n~…]+", mine or "") if p.strip()]
    best = max(parts, key=len) if parts else (mine or "").strip()
    return best[:40]


# ---------------------------------------------------------------- 지식iN

def check_kin_page(html: str, mine: str) -> tuple[str, bool | None]:
    """질문 페이지 HTML → (결과, 채택 여부)."""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    page = soup.get_text(" ", strip=True)
    if _GONE_RE.search(page) and not text_found(mine, page):
        return GONE, None
    if not text_found(mine, page):
        # 답변 칸도, 답변 수도 못 읽었다면 화면 구조가 바뀐 것일 수 있음 → '안 보임'으로 단정하지 않음
        if not any(_safe_select(soup, sel) for sel in _ANSWER_ITEM_SELECTORS) and _parse_answer_count(soup) is None:
            return ERROR, None
        return MISSING, None
    # 내 답변이 들어 있는 답변 칸에서 채택 표시 찾기
    for sel in _ANSWER_ITEM_SELECTORS:
        for el in _safe_select(soup, sel):
            text = el.get_text(" ", strip=True)
            if text_found(mine, text):
                return VISIBLE, bool(_ADOPTED_RE.search(text))
    return VISIBLE, None  # 답변 칸을 못 찾았지만 페이지에는 있음


_LIKE_CLASS_RE = re.compile(r"like|recommend|sympathy|empathy|good|thumb", re.I)
_LIKE_TEXT_RE = re.compile(r"(?:좋아요|추천|공감)\s*([\d,]+)")


def _answer_items(soup: BeautifulSoup) -> list:
    """화면에 보이는 순서대로 답변 칸들 (안쪽에 겹친 칸은 뺌)."""
    for sel in _ANSWER_ITEM_SELECTORS:
        items = _safe_select(soup, sel)
        if items:
            ids = {id(e) for e in items}
            return [e for e in items if not any(id(p) in ids for p in e.parents)]
    return []


# 2026-12 지식iN 화면: 좋아요 대신 답변마다 UP / DOWN 투표 버튼 (<button class="endButton endButton--up _vote">UP 2</button>)
_UP_CLASS_RE = re.compile(r"(?:^|[\s_-])(?:endButton--up|vote_?up|up_?vote)(?:$|[\s_-])", re.I)


def _up_votes(el) -> int | None:
    """답변 칸의 UP 버튼 숫자. 버튼은 있는데 숫자가 없으면 0 (아무도 안 누름). 버튼이 없으면 None."""
    for tag in el.find_all(["button", "a", "span"]):
        cls = " ".join(tag.get("class") or [])
        if not _UP_CLASS_RE.search(cls):
            continue
        if tag.find_parent(class_=re.compile(r"c-opinion|_commentListArea")):
            continue  # 답변 아래 댓글의 버튼은 빼기
        m = re.search(r"(\d[\d,]*)", tag.get_text(" ", strip=True))
        return int(m.group(1).replace(",", "")) if m else 0
    return None


def _likes(el) -> int | None:
    """답변 칸 하나의 좋아요(UP·추천·공감) 수. 못 읽으면 None."""
    up = _up_votes(el)
    if up is not None:
        return up
    for tag in el.find_all(class_=_LIKE_CLASS_RE):
        t = tag.get_text(" ", strip=True)
        if len(t) <= 20:
            m = re.search(r"(\d[\d,]*)", t)
            if m:
                return int(m.group(1).replace(",", ""))
    m = _LIKE_TEXT_RE.search(el.get_text(" ", strip=True))
    return int(m.group(1).replace(",", "")) if m else None


# 네이버 '좋아요' 모듈: 숫자는 화면을 연 뒤 별도 주소에서 불러와 HTML 에 없다 (data-sid · data-cid 로 찾음)
LIKE_API_URLS = (
    "https://kin.like.naver.com/v1/search/contents",
    "https://common.like.naver.com/v1/search/contents",
)


def like_keys(el) -> list[str]:
    """답변 칸 안의 좋아요 모듈 열쇠들 ('KIN[...]' 꼴)."""
    keys = []
    for tag in el.find_all(attrs={"data-cid": True}):
        sid, cid = (tag.get("data-sid") or "").strip(), (tag.get("data-cid") or "").strip()
        if sid and cid:
            key = f"{sid}[{cid}]"
            if key not in keys:
                keys.append(key)
    return keys


def fetch_like_counts(client, keys: list[str]) -> tuple[dict[str, int], str]:
    """좋아요 수 불러오기 → ({열쇠: 수}, 진단 메모). 실패해도 예외 없이 빈 결과."""
    import json as _json

    if not keys or client is None:
        return {}, "열쇠 없음"
    notes = []
    for url in LIKE_API_URLS:
        try:
            text = client._get_html(url, params={"suppress_response_codes": "true", "q": "|".join(keys)}, site="좋아요")
        except NaverError as e:
            notes.append(f"{url.split('/')[2]}: {e}")
            continue
        body = text.strip()
        m = re.search(r"\{.*\}", body, re.S)  # JSONP 로 와도 괄호 안 JSON 만
        try:
            data = _json.loads(m.group(0) if m else body)
        except ValueError:
            notes.append(f"{url.split('/')[2]}: JSON 아님 {body[:80]!r}")
            continue
        out: dict[str, int] = {}
        for c in data.get("contents") or []:
            key = f"{c.get('serviceId', '')}[{c.get('contentsId', '')}]"
            out[key] = sum(int(r.get("count") or 0) for r in c.get("reactions") or [])
        if out:
            return out, f"{url.split('/')[2]} 성공"
        notes.append(f"{url.split('/')[2]}: 결과 없음 {body[:120]!r}")
    return {}, " / ".join(notes)


def kin_answer_position(html: str, mine: str, client=None) -> dict:
    """내 답변이 답변 중 몇 번째인지 + 좋아요 수 + 다른 답변 중 가장 많은 좋아요.
    {rank, total, likes, top_likes} — 못 읽은 값은 빠진다 (네이버 화면 구조에 따라)."""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    items = _answer_items(soup)
    if not items:
        return {}
    idx = next((i for i, e in enumerate(items) if text_found(mine, e.get_text(" ", strip=True))), None)
    if idx is None:
        return {}
    likes = [_likes(e) for e in items]
    if all(n is None for n in likes) and client is not None:
        keys = [like_keys(e) for e in items]
        counts, _ = fetch_like_counts(client, [k for ks in keys for k in ks])
        if counts:
            likes = [max((counts[k] for k in ks if k in counts), default=None) for ks in keys]
    others = [n for i, n in enumerate(likes) if i != idx and n is not None]
    out = {"rank": idx + 1, "total": max(len(items), _parse_answer_count(soup) or 0)}
    if likes[idx] is not None:
        out["likes"] = likes[idx]
    if others:
        out["top_likes"] = max(others)
    return out


def _safe_select(soup: BeautifulSoup, sel: str) -> list:
    try:
        return soup.select(sel)
    except Exception:
        return []


# 답변을 못 읽은 화면에서만 쓰는 넓은 판정 (질문 본문에 우연히 나올 수 있는 말이라 평소에는 안 씀)
_GONE_WIDE_RE = re.compile(
    r"삭제\s*(?:된|한|되었|됐|하였|했)|존재하지\s*않|없는\s*(?:질문|페이지|게시물)|비공개|블라인드|게시(?:가)?\s*중단|이용(?:이)?\s*제한"
)
_LOGIN_RE = re.compile(r"로그인\s*(?:이\s*필요|후\s*이용|해\s*주)|(?:성인|연령|본인)\s*(?:인증|확인)")
_BLOCKED_RE = re.compile(r"자동입력\s*방지|비정상적인\s*접근|보안\s*절차|접근이\s*제한|일시적으로\s*제한")
_ALERT_RE = re.compile(r"alert\(\s*([\"'])(.*?)\1", re.S)
NOT_OPEN = "질문이 열리지 않아요 · 삭제·비공개로 보여요"


class UnreadableKin(NaverError):
    """질문 페이지에서 답변을 못 읽음. guess: 다른 질문들은 잘 읽혔을 때만 믿을 수 있는 짐작 (없으면 None)."""

    def __init__(self, message: str, guess: dict | None = None):
        super().__init__(message)
        self.guess = guess


def explain_unreadable(html: str, title: str) -> dict:
    """답변 칸도 답변 수도 없는 페이지 → 확실하면 {state, note}, 아니면 UnreadableKin."""
    soup = BeautifulSoup(html, "html.parser")
    alerts = " ".join(m.group(2) for m in _ALERT_RE.finditer(html))  # 삭제된 질문은 경고창만 뜨기도 한다
    head = " ".join([soup.title.get_text(" ", strip=True) if soup.title else ""]
                    + [m.get("content") or "" for m in soup.find_all("meta", attrs={"property": "og:title"})])
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    page = soup.get_text(" ", strip=True)
    name = normalize(title) if title != UNKNOWN_TITLE else ""
    has_question = len(name) >= 4 and name[:20] in normalize(f"{head} {page}")
    seen = " · ".join(x for x in (alerts.strip()[:60], head.strip()[:40]) if x) or f"글자 {len(page)}개"
    if _BLOCKED_RE.search(f"{alerts} {page}"):
        raise UnreadableKin("네이버가 자동 접속을 막아 확인하지 못했습니다")
    if not has_question:
        if _GONE_WIDE_RE.search(f"{alerts} {head} {page}"):
            return {"state": GONE}
        if _LOGIN_RE.search(f"{alerts} {page}"):
            raise UnreadableKin("로그인해야 볼 수 있는 질문이라 확인하지 못했습니다")
    message = f"질문 페이지에서 답변을 읽지 못했습니다 (받은 화면: {seen})"
    if len(name) < 4:
        raise UnreadableKin(message)
    # 질문은 보이는데 답변이 하나도 없음 = 내 답변도 없음 / 질문 제목조차 없음 = 질문이 안 열림
    raise UnreadableKin(message, {"state": MISSING, "note": NO_ANSWERS} if has_question else {"state": GONE, "note": NOT_OPEN})


# --- 올린 내용이 저장되지 않은 답변: 제품 이름(예: 신의소리)이 들어 있는 답변 칸 찾기
_KIN_COMMENTS = "[class*='c-opinion'], ._commentListArea"   # 답변 아래에 다른 사람이 단 댓글
_KIN_BODY = "._endContentsText"                             # 답변 본문
NO_ANSWERS = "질문에 답변이 하나도 없어요"


def _plain(el) -> str:
    """답변 본문 글자 (문단은 줄바꿈으로)."""
    el = copy.copy(el)
    for br in el.find_all("br"):
        br.replace_with("\n")
    for block in el.find_all(["p", "div", "li"]):
        block.append("\n")
    text = re.sub(r"[ \t\r\xa0\u200b\ufeff]+", " ", el.get_text(""))
    return re.sub(r" ?\n[ \n]*\n ?", "\n\n", re.sub(r" ?\n ?", "\n", text)).strip()[:10000]


def find_kin_by_brand(items: list, brand: str, done: datetime | None) -> tuple[object, str, int] | None:
    """brand 가 들어 있는 답변 → (답변 칸, 본문, 그런 답변 수). 여러 개면 [완료]를 누른 때와 가장 가까운 것.
    '신의 소리 같아요'처럼 띄어 쓴 말은 남이 쓴 것일 수 있어, 올린 날짜가 [완료] 무렵일 때만 내 것으로 본다."""
    key = normalize(brand)
    if not key:
        return None
    hits = []
    for el in items:
        part = copy.copy(el)
        for tag in part.select(_KIN_COMMENTS):
            tag.decompose()
        whole = part.get_text(" ", strip=True)
        if key not in normalize(whole):
            continue
        body = part.select_one(_KIN_BODY)
        if body is not None:
            text = _plain(body.extract())
        else:  # 본문 칸을 못 알아보면 버튼만 빼고
            for tag in part.find_all("button"):
                tag.decompose()
            text = _plain(part)
        when = parse_korean_datetime(part.get_text(" ", strip=True))
        if brand not in whole and not (when and done and done - DONE_MARGIN <= when <= done + timedelta(days=1)):
            continue
        hits.append((abs(when - done) if when and done else timedelta.max, el, text))
    if not hits:
        return None
    _, el, text = min(hits, key=lambda h: h[0])
    return el, text, len(hits)


def check_kin_by_brand(html: str, item: dict, client=None) -> dict:
    """저장된 내용 없이 [완료]한 질문. 찾으면 found 에 답변 내용을 담는다.
    못 찾아도 '안 보임'이 아니라 '확인 불가' — 그 말이 없는 답변일 수 있다."""
    brand = item["brand"]
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    items = _answer_items(soup)
    if not items:
        if _GONE_RE.search(soup.get_text(" ", strip=True)):
            return {"state": GONE}
        count = _parse_answer_count(soup)
        if count == 0:
            return {"state": MISSING, "note": NO_ANSWERS}
        if count is None:
            return explain_unreadable(html, item.get("title") or "")
    hit = find_kin_by_brand(items, brand, from_iso(item.get("status_changed_at")))
    if hit is None:
        return {"state": NO_TEXT, "note": f"'{brand}' 말이 있는 내 답변을 못 찾았어요"}
    el, text, count = hit
    note = f"'{brand}' 말로 찾은 답변" + (f" (같은 말이 있는 답변 {count}개)" if count > 1 else "")
    res = {"state": VISIBLE, "adopted": bool(_ADOPTED_RE.search(el.get_text(" ", strip=True))), "note": note}
    if _pieces(text):
        res["found"] = text
        res.update(kin_answer_position(html, text, client))
    return res


def check_kin(client: NaverClient, item: dict) -> dict:
    try:
        html = client._get_html(item["url"])
    except NaverError as e:
        if "404" in str(e):
            return {"state": GONE}
        raise
    if not (item.get("draft") or "").strip() and item.get("brand"):
        return check_kin_by_brand(html, item, client)
    state, adopted = check_kin_page(html, item["draft"])
    if state == ERROR:
        return explain_unreadable(html, item.get("title") or "")
    res = {"state": state, "adopted": adopted}
    if state == VISIBLE:
        res.update(kin_answer_position(html, item["draft"], client))  # 몇 번째 답변인지·좋아요
    return res


def recheck_unreadable(client: NaverClient, item: dict, first: UnreadableKin) -> dict:
    """한 번 더 열어 봐서 또 똑같이 못 읽을 때만 짐작을 결과로 쓴다 (잠깐 이상했던 것일 수 있어서)."""
    try:
        return check_kin(client, item)
    except UnreadableKin as again:
        if first.guess and again.guess == first.guess:
            return again.guess
        raise


# ---------------------------------------------------------------- 유튜브

MAX_NEWEST_PAGES = 10          # 최신순으로 훑을 때 최대 쪽수 (한 쪽 100개, 사용량 1)
DONE_MARGIN = timedelta(days=7)  # 댓글을 단 날과 [완료]를 누른 날이 이만큼까지는 다를 수 있다


def _refused(e: SocialError) -> bool:
    """유튜브가 이 요청만 거절했나 (다른 방법으로 물어볼 만한 오류).
    연결 실패·키·할당량 문제와, 댓글 막힘·영상 삭제처럼 이미 답이 나온 것은 아니다."""
    return bool(e.reason) and not e.fatal and e.reason not in ("commentsDisabled", "videoNotFound", "notFound")


def check_youtube(client: YouTubeClient, item: dict) -> dict:
    vid = item["item_id"][3:]
    mine = item["draft"]
    note = "인기 순위는 확인 못 함"
    try:
        try:
            comments = client.top_comments(vid)
            for i, cm in enumerate(comments, 1):
                if same_text(mine, cm["text"]):
                    return {"state": VISIBLE, "rank": i, "likes": cm["likes"], "replies": cm["replies"]}
            if len(comments) >= 100 or not comments:
                # 인기 댓글 100개 밖일 수 있으니 내 글로 한 번 더 찾아본다
                if comments:
                    note = "인기 댓글 100위 밖"
                for cm in client.top_comments(vid, search=search_phrase(mine)):
                    if same_text(mine, cm["text"]):
                        return {"state": VISIBLE, "likes": cm["likes"], "replies": cm["replies"], "note": "인기 댓글 100위 밖"}
        except SocialError as e:
            if not _refused(e):
                raise
            # 어떤 영상은 인기순·검색으로 물으면 유튜브가 오류(processingFailure)를 보낸다 → 최신순으로 훑는다
            return _check_newest(client, item, note)
    except SocialError as e:
        if e.reason == "commentsDisabled":
            return {"state": COMMENTS_OFF}
        if e.reason in ("videoNotFound", "notFound"):
            return {"state": GONE}
        raise
    return {"state": MISSING}


def _newest_comments(client: YouTubeClient, vid: str, since: datetime | None, max_pages: int):
    """최신 댓글부터 since 무렵까지 한 쪽씩. 다 못 봤거나 유튜브가 안 주면 SocialError."""
    page = ""
    for _ in range(max_pages):
        try:
            comments, page = client.newest_comments(vid, page)
        except SocialError as e:
            if not _refused(e):
                raise
            exists, count = client.comment_count(vid)
            if exists and count is not None:
                raise SocialError("유튜브가 이 영상의 댓글을 보내주지 않아 확인하지 못했습니다", reason=e.reason) from e
            raise SocialError("댓글을 볼 수 없는 영상입니다", reason="commentsDisabled" if exists else "videoNotFound") from e
        yield comments
        oldest = min((cm["published_at"] for cm in comments if cm.get("published_at")), default=None)
        if not page or (since and oldest and oldest < since):
            return
    raise SocialError(f"최근 댓글 {max_pages * 100:,}개 안에서 내 댓글을 찾지 못해 보이는지 알 수 없습니다", reason="tooMany")


def _check_newest(client: YouTubeClient, item: dict, note: str) -> dict:
    """최신 댓글부터 내 댓글을 단 무렵까지 훑는다. 거기까지 봤는데 없을 때만 '안 보임'."""
    done = from_iso(item.get("status_changed_at"))
    for comments in _newest_comments(client, item["item_id"][3:], done and done - DONE_MARGIN, MAX_NEWEST_PAGES):
        for cm in comments:
            if same_text(item["draft"], cm["text"]):
                return {"state": VISIBLE, "likes": cm["likes"], "replies": cm["replies"], "note": note}
    return {"state": MISSING}


# --- 올린 내용이 저장되지 않은 글: 제품 이름(예: 신의소리)으로 찾기
BRAND_BEFORE = timedelta(days=3)   # [완료]를 누르기 전 이만큼 ~
BRAND_AFTER = timedelta(days=1)    # 누른 뒤 이만큼 사이에 올라온 댓글만 내 것으로 본다
BRAND_PAGES = 5
BRAND_RETRY = timedelta(days=7)    # 못 찾은 글은 일주일에 한 번만 다시 찾는다 (유튜브 사용량 아끼기)
MAX_BRAND_LOOKUPS = {"youtube": 200, "kin": 1000}  # 한 번 확인할 때 최대 몇 개까지 (나머지는 다음 확인 때)


def brand_word(cfg: AppConfig, product_id: str | None) -> str:
    """답변·댓글에서 찾을 말 = 제품 이름의 첫 낱말 ('닥사렌 모각크림' → '닥사렌')."""
    p = next((p for p in cfg.products + cfg.paused if p.id == product_id), None)
    return p.name.split()[0] if p and p.name.split() else ""


def find_by_brand(client: YouTubeClient, item: dict, brand: str) -> dict | None:
    """brand 가 들어 있고 [완료]를 누른 무렵에 올라온 댓글. 여러 개면 누른 시각에 가장 가까운 것.
    남이 쓴 '신의 소리' 같은 말을 내 댓글로 잘못 보지 않게 시각이 맞는 것만 고른다."""
    vid, key = item["item_id"][3:], normalize(brand)
    done = from_iso(item.get("status_changed_at"))
    if done is None or not key:
        return None

    def pick(comments: list[dict]) -> dict | None:
        near = [cm for cm in comments if cm.get("published_at") and key in normalize(cm["text"])
                and done - BRAND_BEFORE <= cm["published_at"] <= done + BRAND_AFTER]
        return min(near, key=lambda cm: abs(cm["published_at"] - done), default=None)

    try:
        found = pick(client.top_comments(vid, search=brand))
    except SocialError as e:
        if not _refused(e):
            raise
        found = None
    if found:
        return found
    seen: list[dict] = []
    try:
        for comments in _newest_comments(client, vid, done - BRAND_BEFORE, BRAND_PAGES):
            seen += comments
    except SocialError as e:
        if e.reason != "tooMany":
            raise
    return pick(seen)


def check_youtube_by_brand(client: YouTubeClient, item: dict) -> dict:
    """찾으면 found 에 댓글 내용을 담는다. 못 찾아도 '안 보임'이 아니라 '확인 불가' — 그 말이 없는 댓글일 수 있다."""
    brand = item["brand"]
    try:
        found = find_by_brand(client, item, brand)
    except SocialError as e:
        if e.reason == "commentsDisabled":
            return {"state": COMMENTS_OFF}
        if e.reason in ("videoNotFound", "notFound"):
            return {"state": GONE}
        raise
    if found is None:
        return {"state": NO_TEXT, "note": f"'{brand}' 말이 있는 내 댓글을 못 찾았어요"}
    note = f"'{brand}' 말로 찾은 댓글"
    res = {"state": VISIBLE, "likes": found["likes"], "replies": found["replies"], "note": note, "found": found["text"]}
    try:
        full = check_youtube(client, {**item, "draft": found["text"]})  # 인기 순위까지
        if full["state"] == VISIBLE and full.get("rank"):
            res["rank"] = full["rank"]
    except SocialError:
        pass  # 댓글은 이미 찾았으니 순위만 다음에
    return res


# ---------------------------------------------------------------- 실행

def _brand_due(item: dict, before: dict) -> bool:
    now, done, checked = now_kst(), from_iso(item.get("status_changed_at")), from_iso(before.get("checked_at"))
    return checked is None or now - checked >= BRAND_RETRY or bool(done and now - done < BRAND_AFTER * 2)


def check_answers(
    cfg: AppConfig,
    store: Store,
    naver: NaverClient | None = None,
    youtube: YouTubeClient | None = None,
    log: Callable[[str], None] = print,
) -> TrackSummary:
    started = time.monotonic()
    summary = TrackSummary()
    run_id = store.start_run("track")
    if naver is None:
        naver = make_client(cfg, store)
    if youtube is None and youtube_key():
        youtube = YouTubeClient(youtube_key(), YouTubeBudget(store, cfg.settings.youtube_daily_units))
    try:
        items = [i for i in store.answered_items() if i["platform"] in ("kin", "youtube")]
        summary.items = len(items)
        last = store.latest_answer_checks()
        # 오래 확인 못 한 글부터 (할당량이 모자라면 나머지는 다음 날)
        items.sort(key=lambda i: (last.get(i["item_id"]) or {}).get("checked_at") or "")
        stop = {"kin": False, "youtube": youtube is None}
        unreadable: list[tuple[dict, UnreadableKin]] = []
        lookups = {"kin": 0, "youtube": 0}  # 제품 이름으로 찾아본 글 수
        kin_read = 0  # 이번에 답변까지 제대로 읽은 지식iN 질문 수

        def failed(item: dict, e: Exception) -> None:
            name = "지식iN" if item["platform"] == "kin" else "유튜브"
            summary.errors.append(f"{name} '{item['title'][:30]}': {e}")
            log(f"  ! {name} 확인 실패: {e}")
            if getattr(e, "fatal", False):
                stop[item["platform"]] = True  # 할당량 소진·차단 등 — 남은 글은 다음 확인 때

        def record(item: dict, res: dict) -> None:
            if item["platform"] == "kin":
                cur = store.get(item["item_id"])
                if not cur or cur["status"] != "answered" or cur["status_changed_at"] != item["status_changed_at"]:
                    return  # 확인하는 사이 새 질문에 다시 넣었거나 새로 답변함 — 옛 답변의 결과를 남기지 않는다
            found = res.pop("found", "")
            if found:  # 다음부터는 이 내용으로 확인 (지워지면 '안 보임')
                save = store.save_draft_edit if item["platform"] == "kin" else store.save_social_draft_edit
                save(item["item_id"], found)
            store.add_answer_check(item["item_id"], **res)
            summary.checked += 1
            summary.visible += res["state"] == VISIBLE
            summary.missing += res["state"] == MISSING

        for item in items:
            platform = item["platform"]
            if stop[platform]:
                summary.skipped += 1
                continue
            check = check_kin if platform == "kin" else check_youtube
            if not (item.get("draft") or "").strip():
                brand = brand_word(cfg, item.get("product"))
                before = last.get(item["item_id"]) or {}
                if brand and before.get("state") == NO_TEXT and before.get("note") and not _brand_due(item, before):
                    summary.skipped += 1  # 얼마 전에 찾아봤는데 없었음 — 지난 결과를 그대로 둔다
                    continue
                if not brand or lookups[platform] >= MAX_BRAND_LOOKUPS[platform]:
                    store.add_answer_check(item["item_id"], NO_TEXT)
                    summary.skipped += 1
                    continue
                lookups[platform] += 1
                item = {**item, "brand": brand}
                check = check_kin if platform == "kin" else check_youtube_by_brand
            try:
                res = check(naver if platform == "kin" else youtube, item)
            except UnreadableKin as e:
                unreadable.append((item, e))
                continue
            except (NaverError, SocialError) as e:
                failed(item, e)
                continue
            kin_read += platform == "kin" and res["state"] in (VISIBLE, MISSING, NO_TEXT)
            record(item, res)
        # 못 읽은 질문: 다른 질문은 대부분 잘 읽혔을 때만 '그 질문만의 문제'로 보고 다시 열어 본다.
        # 못 읽은 것이 많으면 네이버 화면이 바뀐 것일 수 있으므로 오류로 남긴다.
        trust = len(unreadable) * 5 <= kin_read
        for item, e in unreadable:
            if not trust or stop["kin"]:
                failed(item, e)
                continue
            try:
                record(item, recheck_unreadable(naver, item, e))
            except NaverError as again:
                failed(item, again)
        store.purge_answer_checks()
    finally:
        summary.seconds = time.monotonic() - started
        store.finish_run(
            run_id, queries=summary.items, fetched=summary.checked, new_total=summary.visible,
            new_relevant=summary.missing, errors=summary.errors[:50],
        )
    return summary
