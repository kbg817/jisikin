"""[네이버 클립] 칸 화면과 /api/clip/* (web.create_app 안에서 register 로 붙인다).

AI 가 영상을 보는 일(10~20초)은 뒤에서 하고, 화면은 몇 초마다 진행 상황을 물어본다.
"""
from __future__ import annotations

import json
import threading
import traceback
from datetime import datetime, timedelta

from flask import Response, g, jsonify, render_template, request

from . import clip, clip_ai
from .drafter import DraftError, ai_status, monthly_usage
from .storage import Store, from_iso, iso, now_kst

MAX_TEXT = 3000
WATCH_STALE = timedelta(minutes=5)   # 이보다 오래 '보는 중'이면 멈춘 것 (서버가 다시 시작됨 등)
MAX_WATCHERS = 2                     # 동시에 영상을 보는 수


class Watcher:
    """AI 영상 보기: 직원이 열 때 / 미리 보기 (동시에 2개까지)."""

    def __init__(self, state):
        self.state = state
        self._sem = threading.Semaphore(MAX_WATCHERS)
        self._lock = threading.Lock()
        self._pre_running = False

    @property
    def store(self) -> Store:
        return self.state.store

    def busy(self, media_id: str) -> bool:
        row = clip.watch_row(self.store, media_id)
        if not row or row["status"] != "watching":
            return False
        started = from_iso(row.get("started_at"))
        return bool(started and now_kst() - started < WATCH_STALE)

    def _claim(self, media_id: str, by: str, auto: bool, force: bool) -> bool:
        """보는 중으로 표시. 이미 보는 중이거나(다시 보기가 아니면) 다 본 영상이면 False."""
        with self._lock:
            row = clip.watch_row(self.store, media_id)
            if row and (self.busy(media_id) or (row["status"] == "done" and not force)):
                return False
            with self.store._conn() as c:
                c.execute(
                    """INSERT INTO clip_watch (media_id, status, step, by, auto, started_at, error)
                       VALUES (?, 'watching', 1, ?, ?, ?, '')
                       ON CONFLICT(media_id) DO UPDATE SET status='watching', step=1, error='', by=excluded.by,
                           auto=excluded.auto, started_at=excluded.started_at""",
                    (media_id, by, int(auto), iso(now_kst())),
                )
            return True

    def start(self, media_id: str, by: str = "", auto: bool = False, force: bool = False, wait: bool = False) -> bool:
        if not self._claim(media_id, by, auto, force):
            return False
        if wait:
            self.run(media_id)
        else:
            threading.Thread(target=self.run, args=(media_id,), daemon=True, name=f"clip-watch-{media_id[:8]}").start()
        return True

    def _step(self, media_id: str, step: int) -> None:
        with self.store._conn() as c:
            c.execute("UPDATE clip_watch SET step=? WHERE media_id=?", (step, media_id))

    def _fail(self, media_id: str, msg: str) -> None:
        with self.store._conn() as c:
            c.execute("UPDATE clip_watch SET status='failed', error=? WHERE media_id=?", (msg[:300], media_id))

    def run(self, media_id: str) -> None:
        with self._sem:
            try:
                self._watch(media_id)
            except DraftError as e:
                self._fail(media_id, str(e))
            except Exception:
                self.state.log("클립 영상 보기 오류:\n" + traceback.format_exc())
                self._fail(media_id, "영상을 보다가 문제가 생겼어요. [AI 다시 보기]를 눌러 주세요.")

    def _watch(self, media_id: str) -> None:
        store, cfg = self.store, self.state.cfg
        post = store.get_social(clip.post_id(media_id))
        if not post:
            self._fail(media_id, "영상을 찾을 수 없어요")
            return
        product = product_of(self.state, post)
        if product is None:
            self._fail(media_id, "어느 제품 영상인지 알 수 없어요")
            return
        ok, reason = ai_status()
        if not ok:
            self._fail(media_id, reason)
            return
        frames: list = []
        covers: list[bytes] = []
        why = ""
        info = None
        try:
            info = clip.fetch_info(media_id)
            clip.update_info(store, info)
            post = store.get_social(clip.post_id(media_id)) or post
            self._step(media_id, 2)
            frames = clip.video_frames(info)
        except clip.ClipError as e:
            why = str(e)
        if frames:
            clip.save_frames(store, media_id, frames)
        else:
            for url in ((info.covers if info else []) + [post.get("thumbnail") or ""])[:3]:
                img = clip.fetch_image(url) if url else None
                if img:
                    covers.append(img)
                    break
        self._step(media_id, 3)
        res = clip_ai.watch(cfg, store, product, post, frames or None, covers)
        self._save(media_id, res, mode="video" if frames else "thumb", frames=len(frames), note=why)

    def _save(self, media_id: str, res: dict, mode: str, frames: int, note: str = "") -> None:
        with self.store._conn() as c:
            c.execute(
                """UPDATE clip_watch SET status='done', step=4, mode=?, frames=?, subtitles=?, summary=?, scenes=?,
                          comments=?, used=?, cost=cost+?, watched_at=?, error=? WHERE media_id=?""",
                (mode, frames, res.get("subtitles") or "", json.dumps(res["summary"], ensure_ascii=False),
                 json.dumps(res["scenes"], ensure_ascii=False), json.dumps(res["comments"], ensure_ascii=False),
                 json.dumps(res["used"], ensure_ascii=False), res.get("cost") or 0, iso(now_kst()), note[:300], media_id),
            )
        self.store.set_social_draft(clip.post_id(media_id), clip_ai.plain(res["comments"].get("empathy") or ""))

    # ------------------------------------------------------------ 미리 보기

    def prewatch(self, wait: bool = False) -> int:
        """[새 영상을 미리 보기] 설정일 때: 관련도 높은 새 영상부터 하루 정한 수까지."""
        st = clip.settings(self.store)
        if st["watch"] != "pre" or not ai_status()[0]:
            return 0
        today = iso(now_kst().replace(hour=0, minute=0, second=0, microsecond=0))
        with self.store._conn() as c:
            done_today = c.execute("SELECT COUNT(*) FROM clip_watch WHERE auto=1 AND started_at >= ?", (today,)).fetchone()[0]
        room = st["pre_daily"] - done_today
        if room <= 0:
            return 0
        rows = self.store.list_social("clip", status="todo", max_age_days=st["days"], sort="priority", limit=500)
        seen = clip.watch_rows(self.store, [clip.media_of(r["post_id"]) for r in rows])
        found = clip.found_info(self.store, [r["post_id"] for r in rows])
        todo = [r for r in rows if clip.media_of(r["post_id"]) not in seen]
        todo.sort(key=lambda r: ((found.get(r["post_id"]) or {}).get("rank") or 99, -(r.get("priority") or 0)))
        picks = [clip.media_of(r["post_id"]) for r in todo[:room]]
        if not picks:
            return 0

        def go():
            for mid in picks:
                if self.state._stop.is_set():
                    break
                if self._claim(mid, "", auto=True, force=False):
                    self.run(mid)

        with self._lock:
            if self._pre_running:
                return 0
            self._pre_running = True

        def wrapped():
            try:
                go()
            finally:
                self._pre_running = False

        if wait:
            wrapped()
        else:
            threading.Thread(target=wrapped, daemon=True, name="clip-prewatch").start()
        return len(picks)


def product_of(state, post: dict) -> dict | None:
    """영상을 찾은 제품 (클립 검색어로 찾은 제품이 먼저)."""
    return _find(state, post.get("topic_product") or post.get("product"))


def _find(state, pid) -> dict | None:
    if not pid:
        return None
    return next((p for p in clip.clip_products(state.cfg, state.store) if p["id"] == pid), None)


def _reason(post: dict, found: dict | None, now: datetime) -> str:
    parts = []
    if found and found.get("keyword"):
        rank = found.get("rank")
        parts.append(f"'{found['keyword']}' 검색 {rank}위" if rank else f"'{found['keyword']}' 검색에 나옴")
    when = from_iso(post.get("published_at"))
    if when:
        days = (now - when).days
        parts.append("오늘 올라옴" if days <= 0 else f"{days}일 전")
    if post.get("comments") is not None and post["comments"] <= 5:
        parts.append(f"댓글 {post['comments']}개뿐" if post["comments"] else "아직 댓글 없음")
    return " · ".join(parts)


def month_stats(store: Store, now: datetime | None = None) -> dict:
    now = now or now_kst()
    kinds = monthly_usage(store, f"{now:%Y-%m}")["kinds"]
    w, r = kinds.get(clip_ai.KIND_WATCH) or {}, kinds.get(clip_ai.KIND_REWRITE) or {}
    return {
        "watched": w.get("calls", 0), "watch_cost": round(w.get("cost", 0.0), 4),
        "rewrites": r.get("calls", 0), "rewrite_cost": round(r.get("cost", 0.0), 4),
        "cost": round(w.get("cost", 0.0) + r.get("cost", 0.0), 4),
    }


ITEM_KEYS = "post_id title body author author_url thumbnail published_at views likes comments duration status first_seen".split()


def _item(post: dict) -> dict:
    """예전에 저장된 영상도 영상 번호로 현재 원문 주소를 만든다."""
    mid = clip.media_of(post["post_id"])
    item = {k: post.get(k) for k in ITEM_KEYS}
    item.update(media_id=mid, url=clip.CLIP_URL.format(mid))
    return item


def register(app, state, require_api_header, admin_required, people) -> None:
    store = state.store
    clip.setup(store)
    watcher = state.clip_watcher

    def body() -> dict:
        return request.get_json(silent=True) or {}

    def is_admin() -> bool:
        return g.user["role"] == "admin"

    def review_states(media_ids: list[str]) -> dict[str, str]:
        """직원 화면에는 승인 문구나 기기 정보 없이 상태만 알려 준다."""
        if not media_ids:
            return {}
        marks = ",".join("?" for _ in media_ids)
        with store._conn() as c:
            return dict(c.execute(f"SELECT media_id, state FROM clip_approvals WHERE media_id IN ({marks})", media_ids))

    def post_or_404(media_id: str):
        if not clip.valid_media_id(media_id):
            return None, (jsonify(error="잘못된 요청"), 404)
        post = store.get_social(clip.post_id(media_id))
        if not post or post.get("platform") != "clip":
            return None, (jsonify(error="영상을 찾을 수 없어요"), 404)
        return post, None

    def watch_payload(media_id: str) -> dict | None:
        row = clip.watch_row(store, media_id)
        if not row:
            return None
        if row["status"] == "watching" and not watcher.busy(media_id):
            row["status"], row["error"] = "failed", "보다가 멈췄어요. [AI 다시 보기]를 눌러 주세요."
        keep = "status step mode frames subtitles summary scenes comments used heard fix cost rewrites error watched_at".split()
        out = {k: row.get(k) for k in keep}
        out["frame_list"] = clip.frame_list(store, media_id) if row.get("mode") == "video" else []
        return out

    @app.get("/clip")
    def clip_page():
        return render_template("clip.html")

    @app.get("/api/clip/meta")
    def api_clip_meta():
        cfg = state.cfg
        st = clip.settings(store)
        products = clip.clip_products(cfg, store)
        counts = store.social_counts({"clip": st["days"]}).get("clip", {})
        today = iso(now_kst().replace(hour=0, minute=0, second=0, microsecond=0))
        with store._conn() as c:
            found_today = c.execute(
                "SELECT COUNT(*) FROM social_posts WHERE platform='clip' AND first_seen >= ?", (today,)
            ).fetchone()[0]
        runs = store.recent_runs(1, mode="clip")
        return jsonify(
            products=[{"id": p["id"], "name": p["name"], "color": p["color"],
                       "count": (counts.get(p["id"]) or {}).get("total", 0),
                       "words": [w for w, _ in clip.search_words(cfg, store, p["id"])]} for p in products],
            settings=st,
            labels={"sort": clip.SORTS, "days": {str(k): v for k, v in clip.PERIODS.items()}},
            ai=ai_status()[0],
            admin=is_admin(),
            found_today=found_today,
            month=month_stats(store),
            running=state.running and state.running_kind == "clip",
            last_run=runs[0]["started_at"] if runs else None,
            next_at=iso(state.next_clip_at),
            slot=clip_ai.EXPERIENCE_SLOT,
            styles=clip_ai.STYLES,
            krw=state.krw_per_usd,
        )

    @app.get("/api/clip/list")
    def api_clip_list():
        cfg = state.cfg
        st = clip.settings(store)
        pid = request.args.get("product") or ""
        sort = request.args.get("sort") if request.args.get("sort") in clip.SORTS else "rel"
        rows = store.list_social("clip", product=pid or None, status="todo", max_age_days=st["days"],
                                 sort="views" if sort == "views" else "priority", limit=300)
        found = clip.found_info(store, [r["post_id"] for r in rows])
        if sort == "rel":
            rows.sort(key=lambda r: ((found.get(r["post_id"]) or {}).get("rank") or 99, -(r.get("priority") or 0)))
        elif sort == "new":
            rows.sort(key=lambda r: r.get("published_at") or r.get("first_seen") or "", reverse=True)
        done = store.list_social("clip", product=pid or None, status="answered", sort="status", limit=10)
        mids = [clip.media_of(r["post_id"]) for r in rows]
        seen = clip.watch_rows(store, mids)
        done_mids = [clip.media_of(r["post_id"]) for r in done]
        states = review_states(mids + done_mids)
        now = now_kst()
        items = []
        for r in rows:
            it = _item(r)
            mid = it["media_id"]
            it["review_state"] = states.get(mid, "draft")
            it["body"] = (r.get("body") or "")[:300]
            w = seen.get(mid)
            stale = w and w["status"] == "watching" and not (
                from_iso(w.get("started_at")) and now - from_iso(w["started_at"]) < WATCH_STALE)
            it["watch"] = None if not w else ("failed" if stale else w["status"])
            it["watch_mode"] = (w or {}).get("mode") or ""
            f = found.get(r["post_id"]) or {}
            it["keyword"] = f.get("keyword") or ""
            it["reason"] = _reason(r, f, now)
            items.append(it)
        return jsonify(
            items=items,
            done=[{"media_id": mid, "title": d.get("title") or "", "thumbnail": d.get("thumbnail") or "",
                   "review_state": states.get(mid, "draft"), "duration": d.get("duration"),
                   "done_at": d.get("status_changed_at"), "url": clip.CLIP_URL.format(mid)} for mid, d in zip(done_mids, done)],
        )

    @app.get("/api/clip/item/<media_id>")
    def api_clip_item(media_id: str):
        post, err = post_or_404(media_id)
        if err:
            return err
        it = _item(post)
        it["body"] = (post.get("body") or "")[:2000]
        f = clip.found_info(store, [post["post_id"]]).get(post["post_id"]) or {}
        p = product_of(state, post)
        it["product"] = p["id"] if p else post.get("product")
        it["keyword"] = f.get("keyword") or ""
        it["reason"] = _reason(post, f, now_kst())
        it["draft"] = post.get("draft") or ""
        it["review_state"] = review_states([media_id]).get(media_id, "draft")
        return jsonify(item=it, watch=watch_payload(media_id))

    @app.get("/api/clip/item/<media_id>/watch")
    def api_clip_watch_state(media_id: str):
        _, err = post_or_404(media_id)
        if err:
            return err
        return jsonify(watch=watch_payload(media_id))

    @app.post("/api/clip/item/<media_id>/watch")
    def api_clip_watch(media_id: str):
        require_api_header()
        post, err = post_or_404(media_id)
        if err:
            return err
        ok, reason = ai_status()
        if not ok:
            return jsonify(error=reason), 400
        if product_of(state, post) is None:
            return jsonify(error="어느 제품 영상인지 알 수 없어요"), 400
        started = watcher.start(media_id, by=g.user["username"], force=bool(body().get("force")))
        return jsonify(started=started, watch=watch_payload(media_id))

    @app.get("/api/clip/item/<media_id>/frame/<int:n>.jpg")
    def api_clip_frame(media_id: str, n: int):
        if not clip.valid_media_id(media_id):
            return jsonify(error="잘못된 요청"), 404
        jpeg = clip.frame_jpeg(store, media_id, n)
        if jpeg is None:
            return jsonify(error="장면이 없어요"), 404
        return Response(jpeg, mimetype="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})

    @app.post("/api/clip/item/<media_id>/rewrite")
    def api_clip_rewrite(media_id: str):
        require_api_header()
        post, err = post_or_404(media_id)
        if err:
            return err
        row = clip.watch_row(store, media_id)
        if not row or row["status"] != "done":
            return jsonify(error="AI가 영상을 먼저 봐야 해요"), 400
        p = product_of(state, post)
        if p is None:
            return jsonify(error="어느 제품 영상인지 알 수 없어요"), 400
        d = body()
        heard, fix = str(d.get("heard") or "")[:500], str(d.get("fix") or "")[:500]
        current = str(d.get("current") or "")[:MAX_TEXT]
        try:
            res = clip_ai.rewrite(state.cfg, store, p, post, row, heard=heard, fix=fix, current=current)
        except DraftError as e:
            return jsonify(error=str(e)), 400
        with store._conn() as c:
            c.execute(
                """UPDATE clip_watch SET summary=?, comments=?, used=?, cost=cost+?, rewrites=rewrites+1,
                          heard=CASE WHEN ?<>'' THEN ? ELSE heard END, fix=CASE WHEN ?<>'' THEN ? ELSE fix END
                   WHERE media_id=?""",
                (json.dumps(res["summary"], ensure_ascii=False), json.dumps(res["comments"], ensure_ascii=False),
                 json.dumps(res["used"], ensure_ascii=False), res.get("cost") or 0, heard, heard, fix, fix, media_id),
            )
        store.set_social_draft(post["post_id"], clip_ai.plain(res["comments"].get("empathy") or ""))
        return jsonify(watch=watch_payload(media_id))

    @app.post("/api/clip/item/<media_id>/draft")
    def api_clip_draft_save(media_id: str):
        """직원이 고친 초안 ({{ }} 표시 그대로) 저장."""
        require_api_header()
        _, err = post_or_404(media_id)
        if err:
            return err
        d = body()
        style = d.get("style") if d.get("style") in clip_ai.STYLES else None
        text = d.get("text")
        if style is None or not isinstance(text, str) or len(text) > MAX_TEXT:
            return jsonify(error="잘못된 요청"), 400
        row = clip.watch_row(store, media_id)
        if not row:
            return jsonify(error="초안이 없어요"), 404
        comments = dict(row.get("comments") or {})
        comments[style] = text.strip()
        with store._conn() as c:
            c.execute("UPDATE clip_watch SET comments=? WHERE media_id=?", (json.dumps(comments, ensure_ascii=False), media_id))
        return jsonify(ok=True)

    @app.post("/api/clip/item/<media_id>/status")
    def api_clip_status(media_id: str):
        require_api_header()
        post, err = post_or_404(media_id)
        if err:
            return err
        d = body()
        status = d.get("status")
        if status not in ("answered", "skipped", "opened", "new"):
            return jsonify(error="잘못된 상태"), 400
        by = g.user["username"]
        final = d.get("final")
        if isinstance(final, str) and final.strip():
            store.save_social_draft_edit(post["post_id"], final[:MAX_TEXT])
        if status == "opened" and post.get("status") != "new":
            return jsonify(ok=True)  # 이미 열어 본 영상
        store.set_social_status(post["post_id"], status, by=by)
        if status == "answered":
            p = product_of(state, post)
            if p:
                store.capture_final_comment(post["post_id"], p["id"], by=by)
        elif status in ("skipped", "new"):
            store.drop_final_answer(post["post_id"])
        return jsonify(ok=True)

    @app.post("/api/clip/collect")
    def api_clip_collect():
        require_api_header()
        if not state.clip_has_words():
            return jsonify(error="클립 검색어가 없어요. [검색어 관리] > 네이버 클립에서 넣어 주세요"), 400
        return jsonify(started=state.trigger("clip"))

    # ------------------------------------------------------------ 검색어 · 설정 (관리자, [검색어 관리] 화면)

    def settings_payload() -> dict:
        cfg = state.cfg
        out = []
        for p in clip.clip_products(cfg, store):
            k = clip.product_keywords(store, p["id"])
            out.append({"id": p["id"], "name": p["name"], "color": p["color"], **k,
                        "youtube": clip.youtube_words(cfg, p["id"])})
        return {
            "products": out,
            "settings": clip.settings(store),
            "options": {
                "sort": clip.SORTS, "days": {str(k): v for k, v in clip.PERIODS.items()},
                "per_keyword": {str(k): v for k, v in clip.PER_KEYWORD.items()},
                "times": {k: v[1] for k, v in clip.TIMES.items()}, "watch": clip.WATCH_MODES,
                "pre_daily": list(clip.PRE_DAILY),
            },
            "month": month_stats(store),
            "krw": state.krw_per_usd,
            "next_at": iso(state.next_clip_at),
            "search_sorts": [clip.SORTS[k] for k in clip.search_sorts(clip.settings(store)["sort"])],
            "word_stats": clip.word_stats(store),
        }

    @app.get("/api/clip/settings")
    @admin_required
    def api_clip_settings():
        return jsonify(**settings_payload())

    @app.post("/api/clip/settings")
    @admin_required
    def api_clip_settings_save():
        require_api_header()
        clip.save_settings(store, body())
        state.next_clip_at = None  # 찾는 때를 바꿨을 수 있으니 다시 계산
        state.wake()
        return jsonify(**settings_payload())

    @app.post("/api/clip/keywords")
    @admin_required
    def api_clip_keywords_save():
        require_api_header()
        d = body()
        if _find(state, d.get("product")) is None:
            return jsonify(error="제품을 찾을 수 없습니다"), 404
        data = {k: d[k] for k in ("words", "use_youtube", "exclude") if k in d}
        for k in ("words", "exclude"):
            if k in data and not isinstance(data[k], list):
                return jsonify(error="잘못된 요청"), 400
        clip.save_product_keywords(store, d["product"], data)
        return jsonify(**settings_payload())
