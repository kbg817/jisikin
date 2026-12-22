"""[쓰레드] 칸 화면과 /api/threads/* (web.create_app 안에서 register 로 붙인다)."""
from __future__ import annotations

from datetime import datetime, timedelta

from flask import g, jsonify, render_template, request

from . import threads_ai, threads_hub as hub
from .drafter import DraftError, ai_status
from .social import SocialError, ThreadsBudget
from .storage import KST, from_iso, iso, now_kst

MAX_TEXT = 5000


def register(app, state, require_api_header, admin_required, people) -> None:
    store = state.store

    def body() -> dict:
        return request.get_json(silent=True) or {}

    def product_or_404(pid):
        p = hub.find_product(state.cfg, store, str(pid or ""))
        if p is None:
            return None, (jsonify(error="제품을 찾을 수 없습니다"), 404)
        return p, None

    def client_or_error():
        client = state.threads_client()
        if client is None:
            return None, (jsonify(error="쓰레드 토큰이 없습니다. [설정] > API 키에 넣어 주세요"), 400)
        return client, None

    def is_admin() -> bool:
        return g.user["role"] == "admin"

    @app.get("/threads")
    def threads_page():
        return render_template("threads.html")

    # ------------------------------------------------------------ 공통 정보

    @app.get("/api/threads/meta")
    def api_threads_meta():
        cfg = state.cfg
        products = hub.all_products(cfg, store)
        comment_counts = {}
        for p in products:
            rows = store.list_social("threads", product=p["id"], status="todo",
                                     max_age_days=cfg.settings.social_age_days("threads"), limit=1000)
            comment_counts[p["id"]] = len(rows)
        st = store.kv_get("th_status") or {}
        runs = store.recent_runs(1, mode="threads")
        return jsonify(
            products=[{k: p[k] for k in ("id", "name", "color", "info", "threads_only")} for p in products],
            topics=hub.topics(store),
            watch=hub.watch_list(store),
            account_product=hub.account_product(store),
            quota={"used": ThreadsBudget(store).used(), "limit": ThreadsBudget(store).daily_limit},
            status={k: v for k, v in st.items() if v.get("error")},
            token=state.threads_client() is not None,
            check=hub.check_view(store),
            ai=ai_status()[0],
            admin=is_admin(),
            best=hub.best_hour(store),
            next_slot=iso(hub.next_slot_time(store)),
            replies_new=hub.open_reply_count(store),
            comment_counts=comment_counts,
            me=(store.kv_get("th_me") or {}).get("username") or "",
            running=state.running and state.running_kind == "threads",
            last_run=runs[0]["started_at"] if runs else None,
            max_text=hub.MAX_TEXT,
            slot=threads_ai.EXPERIENCE_SLOT,
        )

    @app.post("/api/threads/refresh")
    def api_threads_refresh():
        require_api_header()
        if state.threads_client() is None:
            return jsonify(error="쓰레드 토큰이 없습니다. [설정] > API 키에 넣어 주세요"), 400
        return jsonify(started=state.trigger("threads"))

    # ------------------------------------------------------------ 제품 · 주제 · 지켜보는 계정 (관리자)

    @app.post("/api/threads/products")
    @admin_required
    def api_threads_product_save():
        require_api_header()
        d = body()
        if d.get("id") and not any(p["id"] == d["id"] for p in hub.threads_products(store)):
            return jsonify(error="설정 파일의 제품은 [설정]에서 고쳐 주세요"), 400
        try:
            pid = hub.save_product(store, d.get("name", ""), d.get("info", ""), d.get("color", ""), d.get("id") or None)
        except (ValueError, LookupError) as e:
            return jsonify(error=str(e)), 400
        return jsonify(ok=True, id=pid)

    @app.post("/api/threads/products/<pid>/delete")
    @admin_required
    def api_threads_product_delete(pid: str):
        require_api_header()
        if not hub.delete_product(store, pid):
            return jsonify(error="쓰레드 칸에서 만든 제품만 지울 수 있어요"), 404
        return jsonify(ok=True)

    @app.post("/api/threads/account-product")
    @admin_required
    def api_threads_account_product():
        require_api_header()
        p, err = product_or_404(body().get("product"))
        if err:
            return err
        store.kv_set("th_account_product", p["id"])
        return jsonify(ok=True)

    @app.post("/api/threads/topics")
    @admin_required
    def api_threads_topic_save():
        require_api_header()
        d = body()
        _, err = product_or_404(d.get("product"))
        if err:
            return err
        try:
            tid = hub.save_topic(store, d, by=g.user["username"], topic_id=int(d["id"]) if d.get("id") else None)
        except (ValueError, LookupError) as e:
            return jsonify(error=str(e)), 400
        state.log(f"쓰레드 주제 저장: {d.get('name')}")
        return jsonify(ok=True, id=tid, topic=hub.get_topic(store, tid))

    @app.post("/api/threads/topics/<int:tid>/toggle")
    @admin_required
    def api_threads_topic_toggle(tid: int):
        require_api_header()
        if not hub.set_topic_enabled(store, tid, bool(body().get("enabled"))):
            return jsonify(error="주제를 찾을 수 없습니다"), 404
        return jsonify(ok=True)

    @app.post("/api/threads/topics/<int:tid>/delete")
    @admin_required
    def api_threads_topic_delete(tid: int):
        require_api_header()
        if not hub.delete_topic(store, tid):
            return jsonify(error="주제를 찾을 수 없습니다"), 404
        return jsonify(ok=True)

    @app.post("/api/threads/topics/suggest")
    def api_threads_topic_suggest():
        require_api_header()
        p, err = product_or_404(body().get("product"))
        if err:
            return err
        existing = [t["name"] for t in hub.topics(store, product=p["id"])]
        try:
            items = threads_ai.suggest_topics(state.cfg, p, existing, store=store)
        except DraftError as e:
            return jsonify(error=str(e)), 400
        return jsonify(items=items)

    @app.post("/api/threads/keywords/suggest")
    def api_threads_keyword_suggest():
        require_api_header()
        d = body()
        p, err = product_or_404(d.get("product"))
        if err:
            return err
        topic = str(d.get("topic") or "").strip()[:30]
        if not topic:
            return jsonify(error="주제 이름을 먼저 넣어 주세요"), 400
        have = [str(x) for x in (d.get("have") or [])][:20]
        try:
            items = threads_ai.suggest_keywords(state.cfg, p, topic, have, store=store)
        except DraftError as e:
            return jsonify(error=str(e)), 400
        return jsonify(items=items)

    @app.post("/api/threads/watch")
    @admin_required
    def api_threads_watch_add():
        require_api_header()
        d = body()
        p, err = product_or_404(d.get("product"))
        if err:
            return err
        try:
            wid = hub.add_watch(store, p["id"], d.get("username", ""), g.user["username"])
        except ValueError as e:
            return jsonify(error=str(e)), 400
        return jsonify(ok=True, id=wid)

    @app.post("/api/threads/watch/<int:wid>/delete")
    @admin_required
    def api_threads_watch_delete(wid: int):
        require_api_header()
        if not hub.delete_watch(store, wid):
            return jsonify(error="계정을 찾을 수 없습니다"), 404
        return jsonify(ok=True)

    # ------------------------------------------------------------ ① 인기 글

    @app.get("/api/threads/popular")
    def api_threads_popular():
        a = request.args
        p, err = product_or_404(a.get("product"))
        if err:
            return err
        try:
            days = max(0, min(int(a.get("days", 7)), 60))
        except ValueError:
            days = 7
        items = hub.list_popular(
            store, p["id"], username=g.user["username"], days=days, sort=a.get("sort", "steady"),
            unseen_only=a.get("unseen") == "1",
        )
        return jsonify(items=items[:100], total=len(items), firstlines=len(hub.firstlines(store, p["id"])))

    @app.post("/api/threads/popular/<path:post_id>/analyze")
    def api_threads_analyze(post_id: str):
        require_api_header()
        post = hub.popular_post(store, post_id)
        if not post:
            return jsonify(error="글을 찾을 수 없습니다"), 404
        try:
            analysis = threads_ai.analyze_post(state.cfg, post["body"], store=store)
        except DraftError as e:
            return jsonify(error=str(e)), 400
        hub.save_analysis(store, post_id, analysis)
        return jsonify(analysis=analysis)

    @app.post("/api/threads/popular/<path:post_id>/hide")
    def api_threads_hide(post_id: str):
        require_api_header()
        if not hub.hide_popular(store, post_id, bool(body().get("hidden", True))):
            return jsonify(error="글을 찾을 수 없습니다"), 404
        return jsonify(ok=True)

    @app.post("/api/threads/popular/<path:post_id>/seen")
    def api_threads_seen(post_id: str):
        require_api_header()
        hub.mark_seen(store, g.user["username"], post_id)
        return jsonify(ok=True)

    @app.post("/api/threads/popular/import")
    def api_threads_import():
        require_api_header()
        d = body()
        p, err = product_or_404(d.get("product"))
        if err:
            return err
        try:
            post = hub.import_link(store, state.threads_client(), d.get("url", ""), p["id"], str(d.get("text") or "")[:3000])
        except ValueError as e:
            return jsonify(error=str(e)), 400
        except LookupError as e:
            return jsonify(error=str(e), need_text=True), 400
        if ai_status()[0] and not post.get("analysis"):
            try:
                hub.save_analysis(store, post["post_id"], threads_ai.analyze_post(state.cfg, post["body"], store=store))
            except DraftError:
                pass
        return jsonify(ok=True, post_id=post["post_id"])

    @app.get("/api/threads/firstlines")
    def api_threads_firstlines():
        p, err = product_or_404(request.args.get("product"))
        if err:
            return err
        return jsonify(items=hub.firstlines(store, p["id"]))

    @app.post("/api/threads/firstlines")
    def api_threads_firstline_add():
        require_api_header()
        d = body()
        p, err = product_or_404(d.get("product"))
        if err:
            return err
        lid = hub.add_firstline(store, p["id"], d.get("line", ""), d.get("post_id"), g.user["username"])
        return jsonify(ok=True, added=lid is not None)

    @app.post("/api/threads/firstlines/<int:lid>/delete")
    def api_threads_firstline_delete(lid: int):
        require_api_header()
        return jsonify(ok=hub.delete_firstline(store, lid))

    # --- ⑦ 우리 글로 바꿔 쓰기

    @app.post("/api/threads/rewrite")
    def api_threads_rewrite():
        require_api_header()
        d = body()
        p, err = product_or_404(d.get("product"))
        if err:
            return err
        source = hub.popular_post(store, d["post_id"]) if d.get("post_id") else None
        current = str(d.get("current") or "")[:MAX_TEXT]
        tweak, note = str(d.get("tweak") or ""), str(d.get("note") or "")[:300]
        try:
            text = threads_ai.rewrite_post(state.cfg, p, source, store=store, current=current, tweak=tweak, note=note)
        except DraftError as e:
            return jsonify(error=str(e)), 400
        draft_id = hub.save_draft(store, p["id"], d.get("post_id"), text, g.user["username"],
                                  int(d["draft_id"]) if d.get("draft_id") else None)
        return jsonify(draft_id=draft_id, text=text)

    @app.post("/api/threads/drafts/<int:did>/copied")
    def api_threads_draft_copied(did: int):
        require_api_header()
        d = body()
        text = str(d.get("text") or "").strip()[:MAX_TEXT]
        draft = hub.mark_copied(store, did, text)
        if not draft:
            return jsonify(error="초안을 찾을 수 없습니다"), 404
        kept = None
        if d.get("keep_example") and text:
            src = hub.popular_post(store, draft["post_id"]) if draft.get("post_id") else None
            kept = hub.add_candidate(
                store, draft["product"], "th_post", f"thd:{did}", text,
                title=(src or {}).get("local", {}).get("first_line", "") if src else "",
                question=(src or {}).get("body", "")[:1000] if src else "",
                edited=text != (draft.get("text") or "").strip(), by=g.user["username"],
            )
        return jsonify(ok=True, example=kept)

    # ------------------------------------------------------------ ② 댓글 달 글

    @app.get("/api/threads/comment")
    def api_threads_comment():
        p, err = product_or_404(request.args.get("product"))
        if err:
            return err
        data = hub.list_comment_posts(state.cfg, store, p["id"], filt=request.args.get("filter", ""),
                                      reviewed=store.kv_get("th_reviewed", []) or [])
        return jsonify(**data)

    def threads_post_or_404(post_id: str):
        post = store.get_social(post_id)
        if not post or post.get("platform") != "threads":
            return None, (jsonify(error="글을 찾을 수 없습니다"), 404)
        return post, None

    @app.post("/api/threads/comment/<path:post_id>/draft")
    def api_threads_comment_draft(post_id: str):
        require_api_header()
        post, err = threads_post_or_404(post_id)
        if err:
            return err
        p, err = product_or_404(body().get("product") or post.get("product"))
        if err:
            return err
        style = body().get("style") if body().get("style") in threads_ai.COMMENT_STYLES else "empathy"
        try:
            draft = threads_ai.comment_draft(state.cfg, p, post, style=style, store=store)
        except DraftError as e:
            return jsonify(error=str(e)), 400
        store.set_social_draft(post_id, draft)
        return jsonify(draft=draft)

    @app.post("/api/threads/comment/<path:post_id>/done")
    def api_threads_comment_done(post_id: str):
        require_api_header()
        post, err = threads_post_or_404(post_id)
        if err:
            return err
        d = body()
        if isinstance(d.get("draft"), str) and d["draft"].strip():
            store.save_social_draft_edit(post_id, d["draft"][:MAX_TEXT])
        by = g.user["username"]
        store.set_social_status(post_id, "answered", by=by)
        if post.get("product"):
            store.capture_final_comment(post_id, post["product"], by=by)
        return jsonify(ok=True)

    @app.post("/api/threads/comment/<path:post_id>/skip")
    def api_threads_comment_skip(post_id: str):
        require_api_header()
        _, err = threads_post_or_404(post_id)
        if err:
            return err
        store.set_social_status(post_id, "skipped", by=g.user["username"])
        return jsonify(ok=True)

    @app.post("/api/threads/comment/<path:post_id>/reviewed")
    def api_threads_comment_reviewed(post_id: str):
        require_api_header()
        store.kv_update("th_reviewed", lambda cur: (list(cur or []) + [post_id])[-500:], [])
        return jsonify(ok=True)

    # ------------------------------------------------------------ ③ 내 글

    @app.get("/api/threads/mine")
    def api_threads_mine():
        data = hub.mine_summary(store)
        names = people()
        for s in data["scheduled"]:
            s["by_name"] = names.get(s.get("created_by") or "", s.get("created_by") or "")
        return jsonify(**data)

    @app.get("/api/threads/mine/top")
    def api_threads_mine_top():
        return jsonify(items=hub.top_my_posts(store))

    def parse_when(value: str) -> datetime | None:
        if value == "best":
            return hub.next_slot_time(store)
        t = from_iso(value) if value else None
        if t and t.tzinfo is None:
            t = t.replace(tzinfo=KST)
        return t

    @app.post("/api/threads/publish")
    @admin_required
    def api_threads_publish():
        require_api_header()
        d = body()
        text = str(d.get("text") or "").strip()
        product = d.get("product") or hub.account_product(store)
        draft_id = int(d["draft_id"]) if d.get("draft_id") else None
        when = str(d.get("when") or "now")
        if when == "now":
            client, err = client_or_error()
            if err:
                return err
            try:
                media_id = hub.publish_now(store, client, text, product, draft_id)
            except (ValueError, SocialError) as e:
                return jsonify(error=str(e)), 400
            state.log(f"쓰레드에 글을 올렸습니다 ({text[:20]}…)")
            return jsonify(ok=True, media_id=media_id)
        run_at = parse_when(when)
        if run_at is None or run_at < now_kst() - timedelta(minutes=1):
            return jsonify(error="예약 시각을 확인해 주세요"), 400
        try:
            sid = hub.schedule_post(store, text, run_at, g.user["username"], product, draft_id)
        except ValueError as e:
            return jsonify(error=str(e)), 400
        state.wake_publisher()
        return jsonify(ok=True, id=sid, run_at=iso(run_at))

    @app.post("/api/threads/scheduled/<int:sid>/cancel")
    @admin_required
    def api_threads_cancel(sid: int):
        require_api_header()
        if not hub.cancel_scheduled(store, sid):
            return jsonify(error="취소할 예약이 없습니다"), 404
        return jsonify(ok=True)

    # ------------------------------------------------------------ ④ 답글함

    @app.get("/api/threads/replies")
    def api_threads_replies():
        return jsonify(**hub.list_replies(store, request.args.get("status", "open")))

    def reply_or_404(rid: str):
        r = hub.get_reply(store, rid)
        if not r:
            return None, (jsonify(error="답글을 찾을 수 없습니다"), 404)
        return r, None

    @app.post("/api/threads/replies/<rid>/draft")
    def api_threads_reply_draft(rid: str):
        require_api_header()
        r, err = reply_or_404(rid)
        if err:
            return err
        p, err = product_or_404(hub.account_product(store))
        if err:
            return err
        try:
            draft = threads_ai.reply_draft(state.cfg, p, r, store=store)
        except DraftError as e:
            return jsonify(error=str(e)), 400
        hub.save_reply_draft(store, rid, draft)
        return jsonify(draft=draft)

    def keep_reply_example(r: dict, text: str) -> None:
        hub.add_candidate(
            store, hub.account_product(store), "th_reply", f"thr:{r['reply_id']}", text,
            title=f"@{r['username']}", question=r["text"], edited=text.strip() != (r.get("draft") or "").strip(),
            by=g.user["username"],
        )

    @app.post("/api/threads/replies/<rid>/answer")
    @admin_required
    def api_threads_reply_answer(rid: str):
        require_api_header()
        r, err = reply_or_404(rid)
        if err:
            return err
        text = str(body().get("text") or "").strip()
        if not text:
            return jsonify(error="답을 넣어 주세요"), 400
        if "[" in text and "]" in text:
            return jsonify(error="[ ] 칸을 먼저 채워 주세요"), 400
        client, err = client_or_error()
        if err:
            return err
        try:
            answer_id = client.publish_text(text[: hub.MAX_TEXT], reply_to_id=rid)
        except SocialError as e:
            return jsonify(error=str(e)), 400
        keep_reply_example(r, text)
        hub.save_reply_draft(store, rid, text)
        hub.set_reply_status(store, rid, "answered", by=g.user["username"], answer_id=answer_id)
        return jsonify(ok=True)

    @app.post("/api/threads/replies/<rid>/status")
    def api_threads_reply_status(rid: str):
        require_api_header()
        r, err = reply_or_404(rid)
        if err:
            return err
        d = body()
        status = d.get("status")
        if status not in ("new", "answered", "later"):
            return jsonify(error="잘못된 상태"), 400
        text = str(d.get("text") or "").strip()
        if status == "answered" and text:
            keep_reply_example(r, text)
            hub.save_reply_draft(store, rid, text)
        hub.set_reply_status(store, rid, status, by=g.user["username"])
        return jsonify(ok=True)
