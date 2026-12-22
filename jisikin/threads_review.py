"""Meta 앱 검토 준비: [직접 찾기] 화면 · 개인정보처리방침 · 심사용 계정 · 신청서에 붙일 영문 글.

- /threads/explore : 검색어나 계정 아이디로 바로 찾아 보는 화면. 결과를 거르지 않고 그대로 보여 준다
  (검토 전에는 Meta 가 내 글과 공식 계정만 주므로, 내 글도 '내 글' 표시를 달아 보여 줌).
  심사 담당자와 녹화용은 영어(?lang=en), 직원은 한국어.
- /privacy : 로그인 없이 볼 수 있는 개인정보처리방침. 회사 이름과 연락처는 관리자가 넣은 값만 쓴다.
- /settings/review : 신청 순서와 복사해 붙일 글.
"""
from __future__ import annotations

import re
from collections import Counter
from datetime import timedelta

from flask import abort, g, jsonify, redirect, render_template, request, url_for

from . import auth, threads_connect as connect, threads_hub as hub
from .social import SocialError
from .storage import Store, iso, now_kst

INFO_KEY = "review_info"        # {"company", "email", "at"}
TRIED_KEY = "review_tried"      # {"search": 때, "profile": 때}: 권한마다 성공한 마지막 때 (30일 안에 한 번 필요)
TRIED_DAYS = 30
PUBLIC_ENDPOINTS = ("privacy", "threads_disconnected")
REVIEWER_ENDPOINTS = ("threads_explore", "api_explore_search", "api_explore_profile", "logout", "login", "static", "healthz") + PUBLIC_ENDPOINTS
SEARCH_DAYS = 365
OFFICIAL = ("threads", "instagram", "meta")  # 검토 전에도 볼 수 있는 공식 계정
EMAIL_RE = re.compile(r"[^@\s<>\"']+@[^@\s<>\"']+\.[A-Za-z]{2,}")


def sample_words(store: Store, limit: int = 6) -> list[str]:
    """눌러서 바로 찾아볼 말: 내 글에 실제로 들어 있는 주제 검색어, 모자라면 내 글에 자주 나온 낱말."""
    hub.setup(store)
    with store._conn() as c:
        texts = [r["text"] for r in c.execute("SELECT text FROM th_my_posts WHERE text<>'' ORDER BY timestamp DESC LIMIT 60")]
    joined = "\n".join(texts)
    out = [kw for t in hub.topics(store) for kw in t["keywords"] if kw in joined]
    count = Counter(w for t in texts for w in set(re.findall(r"[가-힣]{2,8}", t)))
    out += [w for w, _ in count.most_common(limit)]
    return list(dict.fromkeys(out))[:limit]


def tried_view(store: Store) -> dict:
    tried = store.kv_get(TRIED_KEY) or {}
    limit = iso(now_kst() - timedelta(days=TRIED_DAYS))
    return {k: {"at": tried.get(k), "ok": bool(tried.get(k) and tried[k] >= limit)} for k in ("search", "profile")}


def review_texts(company: str, login_url: str, password: str, word: str) -> dict[str, str]:
    """신청서에 붙일 영문. 실제로 하는 일만 적는다 (기능이 바뀌면 여기도 고칠 것)."""
    data_use = (
        "Data handling\n"
        "We store the post ID, username, text, date and link so our staff can work from one list. Only our own staff can sign in. "
        "We do not sell this data or use it for ad targeting, and we delete a person's posts from our system on request."
    )
    return {
        "search": f"""{company} runs its own Threads account to talk with customers about our products and services. This web app is an internal tool that only our staff use to manage that account.

How we use threads_keyword_search
1. A staff member opens "Find on Threads" and enters a topic related to our products, for example "{word}".
2. The app calls GET /keyword_search and shows the matching public posts: username, text, date and a link to the original post on Threads.
3. The app also repeats the search for our saved topics during the day, so staff see new posts in one list.
4. Staff read the posts to understand what people are asking, choose conversations where our brand can give a useful reply, and plan our own posts. An AI assistant (Claude by Anthropic) summarizes popular posts and can suggest a draft, which a staff member reviews and edits.
5. Staff open the original post on Threads and write the reply there themselves. The app never replies to search results automatically.

Why we need it
Without this permission the search only returns posts from our own account, so our staff cannot find the public conversations that matter to our brand.

{data_use}""",
        "profile": f"""{company} runs its own Threads account. This web app is an internal tool that only our staff use to manage that account.

How we use threads_profile_discovery
1. A staff member opens "Find on Threads" and enters the username of a public account in our field.
2. The app calls GET /profile_lookup and GET /profile_posts and shows the public profile (name, bio, follower count) and its recent public posts.
3. Staff can add the account to a watch list. The app checks the accounts on that list twice a day and shows their new public posts.
4. Staff use this to see what similar brands and creators publish, compare it with our own posts (competitive analysis) and plan our content.

Why we need it
Without this permission only a few official accounts can be looked up, so we cannot follow the accounts that are relevant to our business.

{data_use}""",
        "basic": f"""{company} uses threads_basic to identify our own connected Threads account (ID and username) and to list its posts. The app needs this to mark which results are our own posts and to show our staff the posts of our account. Only our own staff can sign in to the app.""",
        "guide": f"""1. Open {login_url}
2. Sign in with
   Username: {auth.REVIEWER_NAME}
   Password: {password or "(paste the password here)"}
3. You will see the "Find on Threads" screen in English. Our company's Threads account is already connected, so you do not need to sign in with a Threads account.

Test threads_keyword_search
4. Under "Search public posts", enter "{word}" and click Search.
5. The matching posts appear below with username, date, text and a link to Threads. Until this permission is approved, Threads returns only posts from our own account. They are marked "Our post".

Test threads_profile_discovery
6. Under "Look up a public account", enter "threads" and click Look up.
7. The public profile and its recent posts appear below. Until this permission is approved, only official accounts such as @threads and @instagram can be looked up.

The screen recordings also show how our administrator connects our Threads account through the Threads authorization window. The rest of the app is in Korean and is used only by our staff, so the reviewer account opens this English screen only.""",
    }


def register(app, state, check_csrf, require_api_header, admin_required) -> None:
    store = state.store

    def tried(kind: str) -> None:
        store.kv_update(TRIED_KEY, lambda cur: {**(cur or {}), kind: iso(now_kst())}, {})

    def my_name() -> str:
        return (store.kv_get("th_me") or {}).get("username") or ""

    def post_json(p, mine: str) -> dict:
        return {"author": p.author, "text": p.body, "url": p.url, "at": iso(p.published_at), "own": bool(mine) and p.author == mine}

    def call(job):
        """쓰레드에 물어 JSON 으로. 실패하면 우리말 이유와 Meta 원문(raw)을 같이."""
        require_api_header()
        client = state.threads_client()
        if client is None:
            return jsonify(error="쓰레드가 아직 연결되지 않았어요.", raw="Threads account is not connected"), 400
        try:
            return jsonify(**job(client, request.get_json(silent=True) or {}))
        except SocialError as e:
            return jsonify(error=str(e), raw=e.raw), 400
        except ValueError as e:
            return jsonify(error=str(e), raw="Enter a valid value"), 400

    # ------------------------------------------------------------ 직접 찾기

    @app.get("/threads/explore")
    def threads_explore():
        lang = "en" if g.user["role"] == "reviewer" or request.args.get("lang") == "en" else "ko"
        r = connect.result_view(store) or {}
        return render_template(
            "threads_explore.html", lang=lang, me=my_name() or r.get("username") or "", connect=r or None,
            connected=state.threads_client() is not None, words=sample_words(store), official=OFFICIAL,
            can_connect=g.user["role"] == "admin" and all(connect.app_keys()),
        )

    @app.post("/api/threads/explore/search")
    def api_explore_search():
        def job(client, d):
            q = " ".join(str(d.get("q") or "").split())[:60]
            if not q:
                raise ValueError("찾을 말을 넣어 주세요.")
            kind = "TOP" if d.get("sort") == "top" else "RECENT"
            posts = client.search(q, now_kst() - timedelta(days=SEARCH_DAYS), 25, search_type=kind)
            tried("search")
            mine = my_name()
            return {"q": q, "items": [post_json(p, mine) for p in posts]}
        return call(job)

    @app.post("/api/threads/explore/profile")
    def api_explore_profile():
        def job(client, d):
            name = hub.clean_username(str(d.get("username") or ""))
            p = client.profile_lookup(name)
            posts = client.profile_posts(name, 10)
            tried("profile")
            mine = my_name()
            return {
                "profile": {"username": p.get("username") or name, "name": p.get("name") or "", "bio": p.get("biography") or "",
                            "followers": p.get("follower_count"), "verified": bool(p.get("is_verified"))},
                "items": [post_json(x, mine) for x in posts],
            }
        return call(job)

    # ------------------------------------------------------------ 개인정보처리방침 (로그인 없이)

    @app.get("/privacy")
    def privacy():
        info = store.kv_get(INFO_KEY)
        if not info:
            abort(404)
        return render_template("privacy.html", info=info)

    # ------------------------------------------------------------ 신청 준비 (관리자)

    def kit(password: str = "", error: str = "", done: str = ""):
        info = store.kv_get(INFO_KEY) or {}
        words = sample_words(store, 1)
        login_url = connect.external_url(app, "login", lang="en", next="/threads/explore?lang=en")
        privacy_url = connect.external_url(app, "privacy")
        return render_template(
            "review_kit.html", info=info, error=error, done=done, password=password, reviewer=bool(store.kv_get(auth.REVIEWER_KEY)),
            reviewer_name=auth.REVIEWER_NAME, login_url=login_url, privacy_url=privacy_url, delete_url=privacy_url + "#delete", terms_url=privacy_url + "#terms",
            tried=tried_view(store), word=words[0] if words else "",
            connect=connect.result_view(store), has_app_keys=all(connect.app_keys()),
            texts=review_texts(info.get("company") or "(회사 이름)", login_url, password, words[0] if words else "(내 글에 있는 낱말)"),
        )

    @app.get("/settings/review")
    @admin_required
    def review_kit():
        return kit(done=request.args.get("done", ""))

    @app.post("/settings/review/info")
    @admin_required
    def review_info():
        check_csrf()
        company = " ".join((request.form.get("company") or "").split())[:80]
        email = (request.form.get("email") or "").strip()[:120]
        if not company or not EMAIL_RE.fullmatch(email):
            return kit(error="회사 이름과 연락받을 이메일을 바르게 넣어 주세요."), 400
        old = store.kv_get(INFO_KEY) or {}
        store.kv_set(INFO_KEY, {"company": company, "email": email, "at": old.get("at") or iso(now_kst())})
        return redirect(url_for("review_kit", done="info"))

    @app.post("/settings/review/account")
    @admin_required
    def review_account():
        check_csrf()
        if request.form.get("act") == "off":
            store.kv_set(auth.REVIEWER_KEY, None)
            return redirect(url_for("review_kit", done="off"))
        return kit(password=auth.reset_reviewer(store))  # 비밀번호는 지금 이 화면에서만 보임

    @app.post("/settings/review/forget")
    @admin_required
    def review_forget():
        check_csrf()
        try:
            n = hub.forget_user(store, request.form.get("username") or "")
        except ValueError as e:
            return kit(error=str(e)), 400
        return kit(done=f"forget:{n}")
