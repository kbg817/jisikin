"""대시보드(Flask) + 자동 수집 스케줄러.

PC 에서 혼자 쓸 때는 로그인 없이, 서버에 올려 여러 명이 쓸 때는(JISIKIN_ADMIN_PASSWORD 설정) 로그인 후 사용.
"""
from __future__ import annotations

import json
import os
import secrets
import threading
import traceback
from collections import deque
from datetime import datetime, timedelta
from functools import wraps
from pathlib import Path

from flask import Flask, abort, g, jsonify, redirect, render_template, request, session, url_for
from werkzeug.middleware.proxy_fix import ProxyFix

from . import auth, clip_review, link
from . import config as config_mod
from .collector import collect, effective_interval, estimate_api_calls_per_day, make_client, resolve_mode
from .config import AppConfig, ConfigError
from .diagnose import run_diagnostics
from .calc import CalcUnavailable, calc_status
from .drafter import MAX_EXAMPLES, USAGE_KINDS, DraftError, ai_status, generate_draft_with_calc, generate_social_draft, monthly_usage
from . import clip, clip_ai, clip_web, threads_ai, threads_connect, threads_hub, threads_review, threads_web
from .exposure import all_targets, check_exposure
from . import hanja as hanja_mod
from .keywords import SOURCE_LABELS, due_products, ensure_default_seeds, generate_for_product, save_seed_settings, seed_settings
from .kin_drafts import KinDrafts
from .matcher import Matcher
from .naver import NaverError
from .migrations import migrate_config
from .searchad import compact
from .cafe import collect_cafe
from .social import PLATFORMS, YouTubeBudget, collect_social, social_matcher, social_status
from .tracker import check_answers
from .storage import STATUSES, TODO_STATUSES, ApiBudget, Store, from_iso, iso, now_kst, priority

API_DAILY_LIMIT = 25000
EXAMPLE_CHANNELS = {"kin": "지식iN 답변", "youtube": "유튜브 댓글", "cafe": "카페 댓글", **threads_ai.TH_CHANNELS,
                    clip_ai.CHANNEL: clip_ai.CHANNEL_LABEL}  # AI 초안 예시는 채널별로 따로
THREADS_INTERVAL_MINUTES = 60  # [쓰레드] 칸: 내 글·답글·인기 글·댓글 달 글을 매시간
MAX_PROMPT_CHARS = 5000  # [답변 예시] AI 지시문 최대 길이
KRW_PER_USD = 1400  # 화면에 원화로 대략 보여줄 때만 쓰는 환율


class AppState:
    def __init__(self, config_path: Path, db_path: Path | str, env_path: Path | None = None, data_dir: Path | None = None):
        self.config_path = Path(config_path)
        self.env_path = Path(env_path) if env_path else config_mod.ENV_PATH
        self.data_dir = Path(data_dir) if data_dir else Path(db_path).parent if str(db_path) != ":memory:" else config_mod.DATA_DIR
        self.logs: deque[str] = deque(maxlen=300)
        existing = str(db_path) != ":memory:" and Path(db_path).exists()
        self.store = Store(db_path)
        migrate_config(self.config_path, self.store, log=self.log)  # 예전에 복사한 config.yaml 에 새 제품 등 반영 (한 번만)
        self._pause_once(existing)
        self._fix_titles_once()
        self.cfg: AppConfig = self.load_cfg()
        self._default_seeds()
        self.running = False
        self.running_kind = ""  # collect / exposure / keywords / social
        self.next_run_at: datetime | None = None
        self.next_exposure_at: datetime | None = None
        self.next_social_at: datetime | None = None
        self.next_cafe_at: datetime | None = None
        self.next_track_at: datetime | None = None
        self.next_threads_at: datetime | None = None
        self._force_threads = False
        self.next_clip_at: datetime | None = None
        self._force_clip = False
        self.krw_per_usd = KRW_PER_USD
        clip.setup(self.store)
        self.clip_watcher = clip_web.Watcher(self)
        self._publish_wake = threading.Event()
        threads_hub.setup(self.store)
        self._run_lock = threading.Lock()
        self._wake = threading.Event()
        self._force = False
        self._force_exposure = False
        self._force_social = False
        self._force_cafe = False
        self._force_track = False
        self._pending_keywords: list[str] = []
        self._detail_tries: dict[str, datetime] = {}  # 글을 열 때 질문 화면을 바로 읽은 시각 (같은 글은 10분에 한 번)
        self._stop = threading.Event()
        self.kin_drafts = KinDrafts(self)
        self._thread: threading.Thread | None = None
        # 오래된 카페 글을 먼저 정리 (쌓여 있으면 아래 재분류·화면이 느려짐)
        purged = self.store.purge_cafe(self.cfg.settings.cafe_keep_days())
        if purged:
            self.log(f"오래된 카페 글 {purged:,}개 정리 ({self.cfg.settings.cafe_keep_days()}일 전에 찾은 미완료 글)")
        # 설정이 바뀌었을 수 있으니 시작할 때 한 번 전체 재분류
        self.store.classify(Matcher(self.cfg.products))
        self.store.classify_social(social_matcher(self.cfg))

    def log(self, msg: str) -> None:
        line = f"{now_kst():%H:%M:%S} {msg}"
        self.logs.append(line)
        print(line, flush=True)

    def load_cfg(self, cfg: AppConfig | None = None) -> AppConfig:
        """설정 파일 + [설정] > 제품 수집에서 멈춘 제품 (멈춘 제품은 수집·분류·탭에서 빠짐)."""
        cfg = cfg or config_mod.load_config(self.config_path)
        # + [답변 예시]에서 저장한 AI 지시문 (저장한 칸은 설정 파일의 지침보다 우선)
        return config_mod.with_prompts(config_mod.with_paused(cfg, self.store.paused_products()), self.store.prompts())

    def _pause_once(self, existing: bool) -> None:
        """운영 중인 서버에서 한 번: 명운연구소·세이프맘 탄소매트 수집 멈춤 (2026-12 요청). 새로 설치하면 건너뜀."""
        mark = "migration:2026-12-pause-myeongun-safemom"
        if self.store.kv_get(mark):
            return
        if existing:
            for pid in ("myeongun", "safemom"):
                self.store.set_product_paused(pid, True)
            self.log("제품 수집 멈춤: 명운연구소, 세이프맘 탄소매트 ([설정] > 제품 수집에서 다시 켤 수 있음)")
        self.store.kv_set(mark, iso(now_kst()))

    def _fix_titles_once(self) -> None:
        """한 번: 저장된 질문 제목 앞의 '질문 ' 표시 떼기 (네이버 질문 화면이 바뀌면서 같이 저장됐던 것)."""
        mark = "migration:2026-12-title-label"
        if self.store.kv_get(mark):
            return
        n = self.store.strip_title_labels()
        if n:
            self.log(f"질문 제목 정리: 앞에 붙은 '질문' 글자 {n:,}개 뗌")
        self.store.kv_set(mark, iso(now_kst()))

    def allow_detail_refresh(self, doc_id: str) -> bool:
        now = now_kst()
        last = self._detail_tries.get(doc_id)
        if last and now - last < timedelta(minutes=10):
            return False
        if len(self._detail_tries) > 2000:
            self._detail_tries.clear()
        self._detail_tries[doc_id] = now
        return True

    def set_paused(self, product_id: str, paused: bool) -> None:
        self.store.set_product_paused(product_id, paused)
        self.cfg = self.load_cfg()
        self._default_seeds()
        n = self.store.classify(Matcher(self.cfg.products))
        m = self.store.classify_social(social_matcher(self.cfg))
        self.log(f"제품 수집 {'멈춤' if paused else '다시 시작'}: {product_id} — 재분류 (관련 질문 {n}건, 유튜브·카페 {m}건)")
        self._wake.set()

    def active_ids(self) -> list[str]:
        return [p.id for p in self.cfg.products]

    def _default_seeds(self) -> None:
        added = ensure_default_seeds(self.cfg, self.store)
        if added:
            self.log(f"메인 키워드 기본값 등록: {', '.join(added)} — 세부 검색어를 자동으로 만듭니다")

    # --- 설정
    def save_config(self, text: str) -> AppConfig:
        cfg = self.load_cfg(config_mod.save_config_text(text, self.config_path))
        self.cfg = cfg
        self._default_seeds()  # 새로 넣은 제품의 exposure.seeds
        n = self.store.classify(Matcher(cfg.products))
        m = self.store.classify_social(social_matcher(cfg))
        self.log(f"설정 저장 — 전체 재분류 완료 (관련 질문 {n}건, 유튜브·쓰레드 {m}건)")
        self._wake.set()  # 수집 주기 변경 반영
        return cfg

    # --- 작업 실행 (수집 / 상위노출 확인 / 검색어 생성 — 동시에 하나만)
    def _run(self, kind: str, label: str, job):
        if not self._run_lock.acquire(blocking=False):
            return None
        self.running, self.running_kind = True, kind
        try:
            self.log(f"{label} 시작")
            summary = job()
            self.log(f"{label} 완료 — " + summary.text())
            return summary
        except Exception:
            self.log(f"{label} 중 오류:\n" + traceback.format_exc())
            return None
        finally:
            self.running, self.running_kind = False, ""
            self._run_lock.release()

    def run_collection(self):
        result = self._run("collect", "수집", lambda: collect(self.cfg, self.store, log=self.log))
        if result is not None:
            self.kin_drafts.start()
        return result

    def run_exposure(self):
        return self._run("exposure", "상위노출 확인", lambda: check_exposure(self.cfg, self.store, log=self.log))

    def run_keywords(self, product_id: str):
        return self._run(
            "keywords", "검색어 자동 생성", lambda: generate_for_product(self.cfg, self.store, product_id, log=self.log)
        )

    def run_social(self):
        return self._run(
            "social", "유튜브·쓰레드 수집",
            lambda: collect_social(self.cfg, self.store, log=self.log, save_threads_token=self._save_threads_token),
        )

    def run_track(self):
        return self._run("track", "작업 결과 확인", lambda: check_answers(self.cfg, self.store, log=self.log))

    # --- [쓰레드] 칸
    def threads_client(self):
        """쓰레드 API (토큰이 없으면 None). 테스트에서 가짜로 바꿔 끼운다."""
        return threads_hub.make_client(self.store)

    def _auto_analyze(self, post: dict) -> None:
        if ai_status()[0]:
            threads_hub.save_analysis(self.store, post["post_id"], threads_ai.analyze_post(self.cfg, post["body"], store=self.store))

    def run_threads(self):
        def job():
            from .social import maybe_refresh_threads_token
            client = self.threads_client()
            if client is not None and hasattr(client, "refresh"):
                maybe_refresh_threads_token(client, self.store, self._save_threads_token, self.log)
            run_id = self.store.start_run("threads")
            summary = threads_hub.run_threads(self.cfg, self.store, client=client, log=self.log, analyze=self._auto_analyze)
            self.store.finish_run(run_id, queries=summary.popular.get("searches", 0) + summary.comment.get("searches", 0),
                                  fetched=summary.popular.get("posts", 0) + summary.comment.get("posts", 0),
                                  new_total=summary.popular.get("new", 0) + summary.comment.get("new", 0),
                                  new_relevant=summary.comment.get("new", 0), errors=[])
            return summary
        return self._run("threads", "쓰레드 칸", job)

    # --- [네이버 클립] 칸
    def clip_has_words(self) -> bool:
        return any(clip.search_words(self.cfg, self.store, p["id"]) for p in clip.clip_products(self.cfg, self.store))

    def run_clip(self):
        def job():
            run_id = self.store.start_run("clip")
            summary = clip.collect_clips(self.cfg, self.store, log=self.log)
            self.store.finish_run(run_id, queries=summary.searches, fetched=summary.found, new_total=summary.new,
                                  new_relevant=summary.new, errors=summary.errors[:20])
            clip.purge(self.store)
            return summary
        res = self._run("clip", "네이버 클립 찾기", job)
        if res is not None:
            self.clip_watcher.prewatch()  # [새 영상을 미리 보기] 설정이면 뒤에서 AI 가 봐 둔다
        return res

    def wake(self) -> None:
        self._wake.set()

    def wake_publisher(self) -> None:
        self._publish_wake.set()

    def _publisher_loop(self) -> None:
        """예약한 쓰레드 글을 시간에 맞춰 올린다 (30초마다 확인, 다른 작업과 따로)."""
        while not self._stop.is_set():
            try:
                client = self.threads_client()
                if client is not None:
                    threads_hub.publish_due(self.store, client, self.log)
            except Exception:
                self.log("쓰레드 예약 글 오류:\n" + traceback.format_exc())
            self._publish_wake.wait(timeout=30)
            self._publish_wake.clear()

    def next_track_time(self, now: datetime | None = None) -> datetime | None:
        """다음 확인 시각: 매일 track_check_hour 시. 오늘 그 시각이 지났는데 아직 안 했으면 지금."""
        hour = self.cfg.settings.track_check_hour
        if hour < 0:
            return None
        now = now or now_kst()
        today = now.replace(hour=hour, minute=0, second=0, microsecond=0)
        runs = self.store.recent_runs(1, mode="track")
        last = from_iso(runs[0]["started_at"]) if runs else None
        if now < today:
            return today
        if last is None or last < today:
            return now
        return today + timedelta(days=1)

    def _save_threads_token(self, token: str) -> None:
        config_mod.save_env_values({"THREADS_ACCESS_TOKEN": token}, self.env_path)

    def social_interval_hours(self) -> int:
        h = self.cfg.settings.social_interval_hours
        st = social_status()
        return h if h > 0 and (st["youtube"] or st["threads"]) else 0

    def run_cafe(self):
        return self._run("cafe", "카페 글 수집", lambda: collect_cafe(self.cfg, self.store, log=self.log))

    def cafe_interval_minutes(self) -> int:
        m = self.cfg.settings.cafe_interval_minutes
        return m if m > 0 and social_status()["cafe"] and self.cfg.cafe_queries() else 0

    def exposure_targets(self):
        return all_targets(self.cfg, self.store)

    def exposure_interval_hours(self) -> int:
        h = self.cfg.settings.exposure_interval_hours
        has_hanja = self.cfg.settings.hanja_per_run > 0 and self.store.hanja_count(self.active_ids()) > 0
        return h if h > 0 and (self.exposure_targets() or has_hanja) else 0

    def trigger(self, kind: str = "collect", product: str | None = None, then_exposure: bool = False) -> bool:
        """지금 실행. 다른 작업이 진행 중이면 끝난 뒤 이어서 실행한다."""
        if kind != "keywords" and self.running and self.running_kind == kind:
            return False
        if self._thread and self._thread.is_alive():
            if kind == "keywords":
                if product and product not in self._pending_keywords:
                    self._pending_keywords.append(product)
                if then_exposure:
                    self._force_exposure = True
            elif kind == "exposure":
                self._force_exposure = True
            elif kind == "social":
                self._force_social = True
            elif kind == "cafe":
                self._force_cafe = True
            elif kind == "track":
                self._force_track = True
            elif kind == "threads":
                self._force_threads = True
            elif kind == "clip":
                self._force_clip = True
            else:
                self._force = True
            self._wake.set()
            return True
        if self.running:
            return False
        if kind == "keywords":
            target, args = self.run_keywords, (product,)
        else:
            runners = {"exposure": self.run_exposure, "social": self.run_social, "track": self.run_track, "cafe": self.run_cafe,
                       "threads": self.run_threads, "clip": self.run_clip}
            target, args = runners.get(kind, self.run_collection), ()
        threading.Thread(target=target, args=args, daemon=True).start()
        return True

    def start_scheduler(self) -> None:
        self._thread = threading.Thread(target=self._loop, daemon=True, name="scheduler")
        self._thread.start()
        threading.Thread(target=self._publisher_loop, daemon=True, name="threads-publisher").start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        self._publish_wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._tick()
            except Exception:
                self.log("스케줄러 오류:\n" + traceback.format_exc())
            wait = 60.0
            for t in (self.next_run_at, self.next_exposure_at, self.next_social_at, self.next_track_at, self.next_cafe_at,
                      self.next_threads_at, self.next_clip_at):
                if t:
                    wait = min(wait, (t - now_kst()).total_seconds())
            self._wake.wait(timeout=max(1.0, wait))
            self._wake.clear()

    def _tick(self) -> None:
        # 1) 새 질문 수집
        interval = effective_interval(self.cfg)
        now = now_kst()
        due = interval > 0 and (self.next_run_at is None or now >= self.next_run_at)
        if self._force or due:
            self._force = False
            self.run_collection()
            self.next_run_at = now_kst() + timedelta(minutes=interval) if interval > 0 else None
        elif interval <= 0:
            self.next_run_at = None
        elif self.next_run_at and self.next_run_at > now + timedelta(minutes=interval):
            self.next_run_at = now + timedelta(minutes=interval)  # 주기를 줄인 경우

        # 2) 메인 키워드 → 세부 검색어 (요청받은 것 + 일주일 지난 것)
        for pid in due_products(self.cfg, self.store):
            if pid not in self._pending_keywords:
                self._pending_keywords.append(pid)
        while self._pending_keywords and not self._stop.is_set():
            res = self.run_keywords(self._pending_keywords.pop(0))
            if res is not None and res.candidates:
                self._force_exposure = True  # 새 검색어로 바로 상위노출 확인

        # 3) 상위노출 확인
        hours = self.exposure_interval_hours()
        now = now_kst()
        if hours > 0 and self.next_exposure_at is None:
            last = self.store.last_exposure_time()  # 재시작해도 주기를 이어서
            self.next_exposure_at = last + timedelta(hours=hours) if last else now
        if self._force_exposure or (hours > 0 and now >= self.next_exposure_at):
            self._force_exposure = False
            self.run_exposure()
            self.next_exposure_at = now_kst() + timedelta(hours=hours) if hours > 0 else None
        elif hours <= 0:
            self.next_exposure_at = None
        elif self.next_exposure_at > now + timedelta(hours=hours):
            self.next_exposure_at = now + timedelta(hours=hours)

        # 4) 유튜브 · 쓰레드
        hours = self.social_interval_hours()
        now = now_kst()
        if hours > 0 and self.next_social_at is None:
            runs = self.store.recent_runs(1, mode="social")  # 재시작해도 주기를 이어서
            last = from_iso(runs[0]["started_at"]) if runs else None
            self.next_social_at = last + timedelta(hours=hours) if last else now
        if self._force_social or (hours > 0 and now >= self.next_social_at):
            self._force_social = False
            self.run_social()
            self.next_social_at = now_kst() + timedelta(hours=hours) if hours > 0 else None
        elif hours <= 0:
            self.next_social_at = None
        elif self.next_social_at > now + timedelta(hours=hours):
            self.next_social_at = now + timedelta(hours=hours)

        # 5) 네이버 카페 글
        minutes = self.cafe_interval_minutes()
        now = now_kst()
        if minutes > 0 and self.next_cafe_at is None:
            runs = self.store.recent_runs(1, mode="cafe")  # 재시작해도 주기를 이어서
            last = from_iso(runs[0]["started_at"]) if runs else None
            self.next_cafe_at = last + timedelta(minutes=minutes) if last else now
        if self._force_cafe or (minutes > 0 and now >= self.next_cafe_at):
            self._force_cafe = False
            self.run_cafe()
            self.next_cafe_at = now_kst() + timedelta(minutes=minutes) if minutes > 0 else None
        elif minutes <= 0:
            self.next_cafe_at = None
        elif self.next_cafe_at > now + timedelta(minutes=minutes):
            self.next_cafe_at = now + timedelta(minutes=minutes)

        # 6) 작업 결과 (매일 한 번)
        self.next_track_at = self.next_track_time()
        if self._force_track or (self.next_track_at and now_kst() >= self.next_track_at):
            self._force_track = False
            self.run_track()
            self.next_track_at = self.next_track_time()

        # 7) [쓰레드] 칸 (매시간, 쓰레드 토큰이 있을 때)
        now = now_kst()
        has_token = social_status()["threads"]
        if has_token and self.next_threads_at is None:
            runs = self.store.recent_runs(1, mode="threads")  # 재시작해도 주기를 이어서
            last = from_iso(runs[0]["started_at"]) if runs else None
            self.next_threads_at = last + timedelta(minutes=THREADS_INTERVAL_MINUTES) if last else now
        if self._force_threads or (has_token and now >= self.next_threads_at):
            self._force_threads = False
            self.run_threads()
            self.next_threads_at = now_kst() + timedelta(minutes=THREADS_INTERVAL_MINUTES) if has_token else None
        elif not has_token:
            self.next_threads_at = None

        # 8) [네이버 클립] 칸 (설정한 시각에, 클립 검색어가 있을 때)
        has_words = self.clip_has_words()
        self.next_clip_at = clip.next_collect_time(self.store) if has_words else None
        if self._force_clip or (self.next_clip_at and now_kst() >= self.next_clip_at):
            self._force_clip = False
            if has_words:
                self.run_clip()
            self.next_clip_at = clip.next_collect_time(self.store) if has_words else None


def create_app(state: AppState, behind_proxy: bool = False) -> Flask:
    app = Flask(__name__)
    app.json.ensure_ascii = False
    app.secret_key = auth.secret_key(state.data_dir)
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("JISIKIN_SECURE_COOKIE") == "1",
        PERMANENT_SESSION_LIFETIME=timedelta(days=30),
    )
    if behind_proxy:
        # 클라우드(Render 등)는 HTTPS 를 앞단에서 처리하고 요청을 넘겨준다.
        # 단, waitress 로 켜면 X-Forwarded-* 가 여기 오기 전에 지워져서 remote_addr 는 앞단 주소다 (auth.login_key 참고)
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
    limiter = auth.LoginLimiter()
    tickets = link.TicketBook()

    # ------------------------------------------------------------ 공통

    def csrf_token() -> str:
        tok = session.get("csrf")
        if not tok:
            tok = session["csrf"] = secrets.token_urlsafe(16)
        return tok

    def check_csrf() -> None:
        sent = request.form.get("csrf", "").encode()
        expected = (session.get("csrf") or "-").encode()
        if not secrets.compare_digest(sent, expected):
            abort(403)

    def require_api_header() -> None:
        # 다른 웹사이트가 이 서버로 요청을 보내지 못하게 (사용자 정의 헤더는 교차 출처에서 보낼 수 없음)
        if request.headers.get("X-Jisikin") != "1":
            abort(403)

    def goal_payload(cfg, only: str | None = None) -> list[dict]:
        """only: 이 직원 것만 (직원 화면). None 이면 모두 (관리자 화면)."""
        targets = [(k, n, g) for k, n, g in (
            ("kin", "지식iN", cfg.settings.goal_kin), ("cafe", "카페", cfg.settings.goal_cafe), ("youtube", "유튜브", cfg.settings.goal_youtube),
        ) if g > 0]
        if not targets or not auth.auth_enabled():
            return []
        done = state.store.today_by_channel()
        return [
            {"username": u["username"], "name": u["name"],
             "items": [{"channel": k, "label": n, "done": done.get(u["username"], {}).get(k, 0), "goal": g} for k, n, g in targets]}
            for u in state.store.list_users() if u["active"] and (only is None or u["username"] == only)
        ]

    def people() -> dict[str, str]:
        names = {"": "", auth.admin_username(): "관리자"}
        names.update(state.store.kv_get("former_users", {}) or {})  # 삭제한(퇴사한) 직원도 예전 기록에 이름이 나오게
        names.update({u["username"]: u["name"] for u in state.store.list_users()})
        return names

    def admin_required(view):
        @wraps(view)
        def wrapper(*a, **kw):
            if g.user["role"] != "admin":
                if request.path.startswith("/api/"):
                    return jsonify(error="관리자만 사용할 수 있습니다"), 403
                abort(403)
            return view(*a, **kw)

        return wrapper

    @app.before_request
    def load_user():
        if not auth.auth_enabled():
            g.user = auth.LOCAL_USER
            return None
        user = session.get("user")
        if user and user.get("role") == "staff":
            row = state.store.get_user(user["username"])
            if not row or not row["active"]:
                session.clear()
                user = None
        elif user and user.get("role") == "reviewer" and not auth.reviewer_valid(state.store, user):
            session.clear()
            user = None
        g.user = user
        if user and user.get("role") == "reviewer" and request.endpoint not in threads_review.REVIEWER_ENDPOINTS:
            # Meta 심사 담당자는 [직접 찾기] 화면만: 다른 주소는 그 화면으로 보내고, 나머지 요청은 막는다
            if request.method == "GET" and not request.path.startswith("/api/"):
                return redirect(url_for("threads_explore"))
            abort(403)
        if user or request.endpoint in ("login", "static", "healthz", "sso", "link_summary", "link_deactivate",
                                        "clip_device_request") + threads_review.PUBLIC_ENDPOINTS:
            return None
        if request.path.startswith("/api/"):
            return jsonify(error="로그인이 필요합니다"), 401
        return redirect(url_for("login", next=request.path))

    @app.context_processor
    def inject():
        return {"user": g.get("user") or auth.LOCAL_USER, "auth_on": auth.auth_enabled(), "csrf": csrf_token()}

    @app.errorhandler(403)
    def forbidden(_e):
        if request.path.startswith("/api/"):
            return jsonify(error="권한이 없습니다"), 403
        return render_template("message.html", title="권한이 없습니다", message="관리자만 볼 수 있는 화면입니다."), 403

    def product_payload(cfg: AppConfig) -> list[dict]:
        return [
            {
                "id": p.id, "name": p.name, "color": p.color, "url": p.url,
                "categories": [c.name for c in p.categories], "social_queries": p.social_queries(),
                "max_bytes": p.max_bytes,
            }
            for p in cfg.products
        ]

    threads_web.register(app, state, require_api_header, admin_required, people)  # [쓰레드] 칸
    clip_web.register(app, state, require_api_header, admin_required, people)  # [네이버 클립] 칸
    clip_review.register(app, state, require_api_header, admin_required)
    threads_connect.register(app, state, check_csrf, admin_required)  # [설정] > [쓰레드 연결하기]
    threads_review.register(app, state, check_csrf, require_api_header, admin_required)  # [직접 찾기] · Meta 앱 검토 준비

    # ------------------------------------------------------------ 로그인

    @app.get("/healthz")
    def healthz():
        return jsonify(ok=True)

    # ------------------------------------------------------------ 업무 데스크 연동 (link.py)

    @app.get("/api/link/summary")
    def link_summary():
        """업무 데스크 홈에 보여줄 숫자. 업무 데스크만 알고 있는 비밀값으로 확인한다."""
        if not link.bearer_ok(request.headers.get("Authorization")):
            abort(404)
        cfg = state.cfg
        todo = state.store.todo_counts(cfg.settings.max_age_days)
        kin_all = todo.get("all") or {"total": 0, "new": 0}  # 여러 제품에 걸린 질문을 두 번 세지 않게
        social = state.store.social_counts({pf: cfg.settings.social_age_days(pf) for pf in ("youtube", "threads", "cafe")})
        stats = state.store.answer_stats()
        names = people()
        total = lambda d: sum(p["total"] for p in d.values())  # noqa: E731
        return jsonify(
            title="답변·댓글 센터",
            counts=[
                {"label": "답변할 지식iN 질문", "value": kin_all["total"]},
                {"label": "아직 안 연 질문", "value": kin_all["new"]},
                {"label": "유튜브 댓글 거리", "value": total(social.get("youtube", {}))},
                {"label": "쓰레드 댓글 거리", "value": total(social.get("threads", {}))},
                {"label": "카페 댓글 거리", "value": total(social.get("cafe", {}))},
                {"label": "오늘 답변·댓글 완료", "value": sum(s["today"] for s in stats.values())},
            ],
            staff=[
                {
                    "login": u, "name": names.get(u, u), "today": s["today"], "week": s["week"],
                    "role": "admin" if u == auth.admin_username() else "staff",
                }
                for u, s in stats.items()
                if u
            ],
            updated_at=iso(now_kst()),
        )

    @app.get("/sso")
    def sso():
        """업무 데스크에서 [열기]를 누르면 1회용 입장권을 들고 온다. 확인되면 바로 로그인."""
        nxt = request.args.get("next") or "/"
        nxt = nxt if nxt.startswith("/") and not nxt.startswith("//") else "/"
        if not auth.auth_enabled():
            return redirect(nxt)
        try:
            claims = link.verify_ticket(request.args.get("ticket", ""), tickets)
        except link.TicketError as e:
            return render_template("message.html", title="업무 데스크에서 다시 열어 주세요", message=str(e)), 403
        if claims["role"] == "admin":
            user = {"username": auth.admin_username(), "name": "관리자", "role": "admin"}
        else:
            username = str(claims["sub"]).strip().lower()
            if not auth.USERNAME_RE.match(username) or username == auth.admin_username():
                return render_template(
                    "message.html", title="아이디를 확인해 주세요",
                    message="업무 데스크 아이디를 답변 센터에서 쓸 수 없습니다. 영문 소문자·숫자 2~20자로 바꿔 주세요.",
                ), 403
            name = str(claims.get("name") or username)[:40]
            # 직원 계정은 업무 데스크가 기준: 없으면 만들고 꺼져 있으면 다시 켠다. 기존 비밀번호는 그대로 둔다.
            exists = state.store.get_user(username) is not None
            state.store.save_user(username, name, None if exists else auth.hash_password(secrets.token_urlsafe(24)), active=True)
            user = {"username": username, "name": name, "role": "staff"}
        session.clear()
        session.permanent = True
        session["user"] = user
        return redirect(nxt)

    @app.post("/api/link/deactivate")
    def link_deactivate():
        """업무 데스크에서 직원을 사용 중지하면 여기서도 끈다."""
        if not link.bearer_ok(request.headers.get("Authorization")):
            abort(404)
        username = str((request.get_json(silent=True) or {}).get("login", "")).strip().lower()
        row = state.store.get_user(username) if username else None
        if row and row["active"]:
            state.store.save_user(username, row["name"], None, active=False)
            state.log(f"업무 데스크에서 {row['name']} 계정 사용 중지")
        return jsonify(ok=True, found=bool(row))

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if not auth.auth_enabled():
            return redirect(url_for("index"))
        error = None
        if request.method == "POST":
            check_csrf()
            username = request.form.get("username", "")
            key = auth.login_key(request.remote_addr, username)
            if limiter.blocked(key):
                error = "로그인 시도가 너무 많습니다. 15분 뒤에 다시 시도하세요."
            else:
                user = auth.authenticate(state.store, username, request.form.get("password", ""))
                if user:
                    limiter.reset(key)
                    session.clear()
                    session.permanent = True
                    session["user"] = user
                    nxt = request.args.get("next") or "/"
                    return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else "/")
                limiter.fail(key)
                error = "아이디 또는 비밀번호가 맞지 않습니다."
        return render_template("login.html", error=error)

    @app.post("/logout")
    def logout():
        check_csrf()
        session.clear()
        return redirect(url_for("login") if auth.auth_enabled() else url_for("index"))

    # ------------------------------------------------------------ 대시보드

    @app.get("/")
    def index():
        return render_template("index.html")

    @app.get("/api/meta")
    def api_meta():
        cfg = state.cfg
        ok, reason = ai_status()
        runs = state.store.recent_runs(1, exclude_mode=("exposure", "social", "track", "cafe", "threads", "clip"))
        social_runs = state.store.recent_runs(1, mode="social")
        exp_runs = state.store.recent_runs(1, mode="exposure")
        cafe_runs = state.store.recent_runs(1, mode="cafe")
        track_runs = state.store.recent_runs(1, mode="track")
        names = people()
        stats = state.store.answer_stats()
        is_admin = g.user["role"] == "admin"
        if not is_admin:  # 직원은 자기 실적만 (다른 직원 현황은 관리자만)
            stats = {u: s for u, s in stats.items() if u == g.user["username"]}
        return jsonify(
            products=product_payload(cfg),
            # 수집을 멈춘 제품: 탭에는 없고, 예전 작업 기록에 제품 이름을 보여줄 때만 씀
            paused_products=[{"id": p.id, "name": p.name, "color": p.color} for p in cfg.paused],
            counts=state.store.todo_counts(cfg.settings.max_age_days),
            redo=state.store.redo_count(),  # 답변이 지워져 다시 답변할 질문
            running=state.running,
            running_kind=state.running_kind,
            last_run=runs[0] if runs else None,
            next_run_at=iso(state.next_run_at),
            interval=effective_interval(cfg),
            mode=resolve_mode(cfg),
            ai={"enabled": ok, "reason": reason},
            user=g.user,
            auth=auth.auth_enabled(),
            people=names,
            answer_stats=[
                {"username": u, "name": names.get(u, u), **s} for u, s in sorted(stats.items(), key=lambda kv: -kv[1]["today"])
            ],
            # 직원별 오늘 목표: 지식iN·카페·유튜브 따로 (사용 중인 직원 계정 모두, 0건이어도 보임)
            goals=goal_payload(cfg, None if is_admin else g.user["username"]),
            track={
                "hour": cfg.settings.track_check_hour,
                "next_at": iso(state.next_track_at or state.next_track_time()),
                "last_run": track_runs[0] if track_runs else None,
                "youtube": bool(social_status().get("youtube")),
                "problems": state.store.problem_count(),
            },
            exposure={
                "keywords": len(state.exposure_targets()),
                "hanja": state.store.hanja_count(state.active_ids()) if cfg.settings.hanja_per_run > 0 else 0,
                "hanja_per_run": cfg.settings.hanja_per_run,
                "interval_hours": state.exposure_interval_hours(),
                "next_at": iso(state.next_exposure_at),
                "last_run": exp_runs[0] if exp_runs else None,
                "sources": [{"id": s, "name": config_mod.EXPOSURE_SOURCES[s]} for s in cfg.settings.exposure_sources],
            },
            social={
                "platforms": social_status(),
                "counts": state.store.social_counts({**{pf: cfg.settings.social_age_days(pf) for pf in ("youtube", "threads", "cafe")},
                                                     "clip": clip.settings(state.store)["days"]}),
                "interval_hours": state.social_interval_hours(),
                "next_at": iso(state.next_social_at),
                "last_run": social_runs[0] if social_runs else None,
                "queries": len(cfg.social_queries()),
            },
            cafe={
                "enabled": social_status()["cafe"],
                "queries": len(cfg.cafe_queries()),
                "interval_minutes": state.cafe_interval_minutes(),
                "next_at": iso(state.next_cafe_at),
                "last_run": cafe_runs[0] if cafe_runs else None,
            },
        )

    QUESTION_KEYS = (
        "doc_id url title snippet body answer_count reward asked_at first_seen product score "
        "categories matches status status_by status_changed_at draft draft_calc priority detail_fetched_at seen"
    ).split()

    def question_item(r: dict) -> dict:
        item = {k: r.get(k) for k in QUESTION_KEYS}
        item["body"] = (r.get("body") or "")[:600]
        item["redo"] = bool(r.get("redo_at")) and r.get("status") in TODO_STATUSES
        if item["redo"]:
            item["old_answer"] = json.loads(r["redo_prev"]).get("draft") or ""  # 전에 올린 답변 (참고용)
        return item

    @app.get("/api/questions")
    def api_questions():
        a = request.args
        rows = state.store.list_questions(
            product=a.get("product") or None,
            category=a.get("category") or None,
            status=a.get("status", "todo"),
            unanswered=a.get("unanswered") == "1",
            include_low=a.get("include_low") == "1",
            max_age_days=state.cfg.settings.max_age_days,
            query=(a.get("q") or "").strip(),
            sort=a.get("sort", "priority"),
            seen_by=g.user["username"],
            unseen=a.get("unseen") == "1",
            redo=a.get("redo") == "1",
        )
        return jsonify(items=[question_item(r) for r in rows])

    @app.post("/api/questions/<doc_id>/seen")
    def api_seen(doc_id: str):
        """목록에서 누른 질문을 '본 글'로 (직원마다 따로). seen: false 면 안 본 글로 되돌림."""
        require_api_header()
        seen = (request.get_json(silent=True) or {}).get("seen", True) is not False
        if not state.store.set_seen(g.user["username"], doc_id, seen):
            return jsonify(error="질문을 찾을 수 없습니다"), 404
        return jsonify(ok=True, seen=seen)

    @app.post("/api/questions/<doc_id>/refresh")
    def api_refresh_detail(doc_id: str):
        """글을 열었는데 답변 수를 아직 모를 때: 그 질문 화면을 바로 한 번 읽어 답변 수·본문을 채운다."""
        require_api_header()
        q = state.store.get(doc_id)
        if not q:
            return jsonify(error="질문을 찾을 수 없습니다"), 404
        if q.get("answer_count") is None and state.cfg.settings.fetch_details and state.allow_detail_refresh(doc_id):
            try:
                detail = make_client(state.cfg, state.store).fetch_detail(q["url"])
            except NaverError as e:
                return jsonify(ok=False, error=f"질문 화면을 읽지 못했어요: {e}")
            state.store.update_detail(doc_id, detail)
            state.store.classify(Matcher(state.cfg.products), [doc_id])
            q = state.store.get(doc_id) or q
        q["priority"] = priority(q, now_kst())
        item = question_item(q)
        item.pop("seen", None)  # 본 글 여부는 목록에 있는 값 그대로
        return jsonify(ok=True, item=item)

    def question_product(q: dict):
        cfg = state.cfg
        product = cfg.product(q.get("product")) or cfg.product(state.store.exposure_product(q["doc_id"]))
        if product is None and q.get("matches"):
            product = cfg.product(q["matches"][0].get("product_id"))
        return product

    @app.post("/api/questions/<doc_id>/status")
    def api_set_status(doc_id: str):
        require_api_header()
        data = request.get_json(silent=True) or {}
        status = data.get("status")
        if status not in STATUSES:
            return jsonify(error="잘못된 상태"), 400
        if isinstance(data.get("draft"), str):
            state.store.save_draft_edit(doc_id, data["draft"])  # 초안 칸에서 마지막으로 고친 내용
        by = g.user["username"]
        if not state.store.set_status(doc_id, status, by=by):
            return jsonify(error="질문을 찾을 수 없습니다"), 404
        if status == "answered":
            # 올린 답변(초안을 고친 최종본)을 [답변 예시]의 후보로 남긴다
            q = state.store.get(doc_id)
            product = question_product(q) if q else None
            if product:
                state.store.capture_final_answer(doc_id, product.id, by=by)
        else:
            state.store.drop_final_answer(doc_id)
        return jsonify(ok=True)

    @app.post("/api/questions/<doc_id>/draft")
    def api_draft(doc_id: str):
        require_api_header()
        data = request.get_json(silent=True) or {}
        with state.kin_drafts.writing(doc_id) as available:
            if not available:
                return jsonify(error="이미 초안을 쓰고 있어요. 잠시 뒤 다시 확인해 주세요."), 409
            return draft_question(doc_id, data)

    def draft_question(doc_id, data):
        q = state.store.get(doc_id)
        if not q:
            return jsonify(error="질문을 찾을 수 없습니다"), 404
        # 빈 칸을 보고 누른 사이 미리 쓴 초안이나 직원의 수정본이 도착할 수 있다.
        if data.get("only_if_empty") and (q["draft"] or "").strip():
            return jsonify(draft=q["draft"], calc=q["draft_calc"])
        product = question_product(q)
        wanted = state.cfg.product(str(data.get("product") or ""))
        if wanted and (
            any(m.get("product_id") == wanted.id and m.get("relevant") for m in q.get("matches") or [])
            or state.store.exposure_product(doc_id) == wanted.id  # 그 제품 검색어(예: 한자 검색어)로 찾은 상위노출 글
        ):
            product = wanted  # 제품 탭에서 연 질문이면 그 제품 기준으로 (예: 명연당 1순위 질문을 명운연구소 탭에서)
        if product is None:
            return jsonify(error="어느 제품과 관련된 질문인지 알 수 없습니다"), 400
        try:
            draft, calc_info = generate_draft_with_calc(state.cfg, product, q, store=state.store)
        except DraftError as e:
            return jsonify(error=str(e)), 400
        state.store.set_draft(doc_id, draft, calc=calc_info)
        return jsonify(draft=draft, calc=calc_info)

    @app.post("/api/questions/<doc_id>/draft/save")
    def api_draft_save(doc_id: str):
        require_api_header()
        text = (request.get_json(silent=True) or {}).get("draft")
        if not isinstance(text, str) or len(text) > 10000:
            return jsonify(error="잘못된 요청"), 400
        if not state.store.save_draft_edit(doc_id, text):
            return jsonify(error="질문을 찾을 수 없습니다"), 404
        return jsonify(ok=True)

    @app.post("/api/collect")
    def api_collect():
        require_api_header()
        return jsonify(started=state.trigger(), running=True)

    # ------------------------------------------------------------ 상위노출

    @app.get("/api/exposure")
    def api_exposure():
        a = request.args
        groups = state.store.latest_exposures(product=a.get("product") or None)
        order = {(p.id, compact(kw)): i for i, (p, kw) in enumerate(state.exposure_targets())}
        active = set(state.active_ids())
        hanja = {(r["product"], compact(r["keyword"])) for r in state.store.hanja_keywords() if r["product"] in active}
        for key in hanja:
            order.setdefault(key, len(order))  # 한자 검색어는 일반 검색어 뒤에
        keep = (
            "doc_id url title snippet body answer_count reward asked_at views views_per_day views_per_day_kind "
            "status status_by draft ranks prev_ranks best_rank categories matches detail_fetched_at first_seen"
        ).split()
        out = []
        for g_ in groups:
            key = (g_["product"], compact(g_["keyword"]))
            if key not in order:
                continue  # 설정/검색어 관리에서 지우거나 끈 검색어
            posts = g_["posts"]
            if key in hanja and not posts:
                continue  # 한자 검색어는 수백 개라 노출 글이 있는 것만
            if a.get("unanswered") == "1":
                posts = [p for p in posts if p["status"] in TODO_STATUSES]
            items = []
            for p in posts:
                item = {k: p.get(k) for k in keep}
                item["body"] = (p.get("body") or "")[:300]
                item["product"] = g_["product"]
                items.append(item)
            out.append({
                **{k: g_[k] for k in ("product", "keyword", "checked_at", "sources")},
                "posts": items, "hanja": key in hanja, "_order": order[key],
            })
        # 노출 글이 있는 검색어 먼저 (설정 순서 유지), 노출 글이 없는 검색어는 아래로
        out.sort(key=lambda x: (not x["posts"], x.pop("_order")))
        return jsonify(groups=out)

    @app.post("/api/exposure/check")
    def api_exposure_check():
        require_api_header()
        if not state.exposure_targets() and not state.store.hanja_count(state.active_ids()):
            return jsonify(error="확인할 검색어가 없습니다. [검색어 관리]에서 메인 키워드를 넣어주세요"), 400
        return jsonify(started=state.trigger("exposure"))

    # ------------------------------------------------------------ 유튜브 · 쓰레드

    SOCIAL_KEEP = (
        "post_id platform url title body author author_url thumbnail published_at views likes comments duration is_short queries "
        "product score categories matches status status_by status_changed_at draft priority first_seen"
    ).split()

    @app.get("/api/social")
    def api_social():
        a = request.args
        platform = a.get("platform", "youtube")
        if platform not in PLATFORMS:
            return jsonify(error="잘못된 요청"), 400
        rows = state.store.list_social(
            platform,
            product=a.get("product") or None,
            category=a.get("category") or None,
            status=a.get("status", "todo"),
            include_low=a.get("include_low") == "1",
            max_age_days=state.cfg.settings.social_age_days(platform),
            query=(a.get("q") or "").strip(),
            # 유튜브는 조회수 많은 영상 = 사람들이 많이 보는 영상이 먼저
            sort=a.get("sort") or ("views" if platform == "youtube" else "priority"),
            shorts=a.get("shorts", ""),
        )
        items = []
        for r in rows:
            item = {k: r.get(k) for k in SOCIAL_KEEP}
            item["body"] = (r.get("body") or "")[:600]
            items.append(item)
        return jsonify(items=items)

    def social_product(post: dict):
        cfg = state.cfg
        product = cfg.product(post.get("product"))
        if product is None and post.get("matches"):
            product = cfg.product(post["matches"][0].get("product_id"))
        return product

    @app.post("/api/social/<path:post_id>/status")
    def api_social_status(post_id: str):
        require_api_header()
        data = request.get_json(silent=True) or {}
        status = data.get("status")
        if status not in STATUSES:
            return jsonify(error="잘못된 상태"), 400
        if isinstance(data.get("draft"), str):
            state.store.save_social_draft_edit(post_id, data["draft"])
        by = g.user["username"]
        if not state.store.set_social_status(post_id, status, by=by):
            return jsonify(error="글을 찾을 수 없습니다"), 404
        if status == "answered":
            # 올린 유튜브 댓글을 [답변 예시 > 유튜브 댓글]의 후보로 남긴다
            post = state.store.get_social(post_id)
            product = social_product(post) if post else None
            if product:
                state.store.capture_final_comment(post_id, product.id, by=by)
        else:
            state.store.drop_final_answer(post_id)
        return jsonify(ok=True)

    @app.post("/api/social/<path:post_id>/draft")
    def api_social_draft(post_id: str):
        require_api_header()
        post = state.store.get_social(post_id)
        if not post:
            return jsonify(error="글을 찾을 수 없습니다"), 404
        product = social_product(post)
        if product is None:
            return jsonify(error="어느 제품과 관련된 글인지 알 수 없습니다"), 400
        try:
            draft = generate_social_draft(state.cfg, product, post, store=state.store)
        except DraftError as e:
            return jsonify(error=str(e)), 400
        state.store.set_social_draft(post_id, draft)
        return jsonify(draft=draft)

    @app.post("/api/social/<path:post_id>/draft/save")
    def api_social_draft_save(post_id: str):
        require_api_header()
        text = (request.get_json(silent=True) or {}).get("draft")
        if not isinstance(text, str) or len(text) > 10000:
            return jsonify(error="잘못된 요청"), 400
        if not state.store.save_social_draft_edit(post_id, text):
            return jsonify(error="글을 찾을 수 없습니다"), 404
        return jsonify(ok=True)

    @app.get("/api/results")
    def api_results():
        """작업 결과: 완료한 글 + 마지막 확인 결과 (+ 지식iN 은 지금 상위노출 순위)."""
        checks = state.store.latest_answer_checks()
        exposed: dict[str, dict] = {}
        for grp in state.store.latest_exposures():
            for p in grp["posts"]:
                cur = exposed.get(p["doc_id"])
                if p.get("best_rank") is not None and (cur is None or p["best_rank"] < cur["rank"]):
                    exposed[p["doc_id"]] = {"keyword": grp["keyword"], "rank": p["best_rank"]}
        items = []
        for r in state.store.answered_items():
            if r["platform"] == "threads":
                body = (r.get("body") or "").strip()
                r["title"] = body.split("\n", 1)[0][:90] or "(내용 없음)"
            item = {k: r.get(k) for k in (
                "item_id platform url title product draft status_by status_changed_at thumbnail is_short views comments"
            ).split()}
            chk = checks.get(r["item_id"])
            if chk and r["platform"] == "kin" and chk["checked_at"] < (r.get("status_changed_at") or ""):
                chk = None  # 다시 답변하기 전의 결과 — 새 답변은 아직 확인 전
            item["check"] = chk
            item["exposure"] = exposed.get(r["item_id"])
            items.append(item)
        return jsonify(items=items)

    @app.post("/api/results/redo")
    def api_results_redo():
        """지워진 지식iN 답변의 질문을 새 질문에 다시 넣기 (undo: true 면 방금 한 것을 취소)."""
        require_api_header()
        data = request.get_json(silent=True) or {}
        ids = data.get("ids")
        if not isinstance(ids, list) or not ids or len(ids) > 5000 or not all(isinstance(i, str) for i in ids):
            return jsonify(error="잘못된 요청"), 400
        if data.get("undo") is True:
            return jsonify(ids=state.store.undo_redo(ids))
        return jsonify(ids=state.store.redo_questions(ids, by=g.user["username"]))

    @app.post("/api/results/check")
    def api_results_check():
        require_api_header()
        if state.cfg.settings.track_check_hour < 0:
            return jsonify(error="작업 결과 확인이 꺼져 있습니다 (설정의 track_check_hour)"), 400
        return jsonify(started=state.trigger("track"))

    @app.post("/api/social/collect")
    def api_social_collect():
        require_api_header()
        st = social_status()
        if not (st["youtube"] or st["threads"]):
            return jsonify(error="유튜브 API 키나 쓰레드 토큰이 없습니다. [설정] > API 키에 넣어 주세요"), 400
        return jsonify(started=state.trigger("social"))

    @app.post("/api/cafe/collect")
    def api_cafe_collect():
        require_api_header()
        if not social_status()["cafe"]:
            return jsonify(error="네이버 API 키가 없습니다. [설정] > API 키에 넣어 주세요"), 400
        if not state.cfg.cafe_queries():
            return jsonify(error="카페 검색어가 없습니다. [설정]에서 제품의 cafe: keywords 를 넣어 주세요"), 400
        return jsonify(started=state.trigger("cafe"))

    # ------------------------------------------------------------ 검색어 관리 (메인 키워드 → 세부 검색어)

    @app.get("/keywords")
    @admin_required
    def keywords_page():
        return render_template("keywords.html")

    def hanja_summary(product_id: str) -> list[dict]:
        """음별로 묶은 한자 검색어: [{eum, total, checked, live: [{keyword, hanja, found}]}]."""
        by_eum: dict[str, dict] = {}
        for r in state.store.hanja_keywords(product_id):
            e = by_eum.setdefault(r["eum"], {"eum": r["eum"], "total": 0, "checked": 0, "live": []})
            e["total"] += 1
            e["checked"] += r["checked_at"] is not None
            if r["found"]:
                e["live"].append({"keyword": r["keyword"], "hanja": r["hanja"], "found": r["found"]})
        return list(by_eum.values())

    @app.get("/api/keywords")
    @admin_required
    def api_keywords():
        cfg = state.cfg
        exposure = state.store.exposure_counts()
        products = []
        for p in cfg.products:
            s = seed_settings(state.store, p.id)
            auto = state.store.auto_keywords(p.id)
            products.append(
                {
                    "id": p.id,
                    "name": p.name,
                    "color": p.color,
                    "seeds": s["seeds"],
                    "max": s["max"],
                    "min_volume": s["min_volume"],
                    "generated_at": s["generated_at"],
                    "last_error": s["last_error"],
                    "used": [SOURCE_LABELS.get(x, x) for x in s["used"]],
                    "hanja_enabled": "hanja" in p.calc_tools,
                    "hanja": hanja_summary(p.id),
                    "config_keywords": [
                        {"keyword": kw, "exposure": exposure.get((p.id, kw))} for kw in p.exposure.queries()
                    ],
                    "auto": [
                        {
                            "keyword": r["keyword"], "seed": r["seed"],
                            "sources": [SOURCE_LABELS.get(x, x) for x in r["sources"]],
                            "pc": r["pc"], "mobile": r["mobile"], "score": r["score"],
                            "enabled": bool(r["enabled"]), "user_set": bool(r["user_set"]),
                            "exposure": exposure.get((p.id, r["keyword"])),
                        }
                        for r in auto
                    ],
                }
            )
        return jsonify(
            products=products,
            running=state.running and state.running_kind == "keywords",
            pending=list(state._pending_keywords),
            sources={
                "autocomplete": True,
                "searchad": config_mod.searchad_credentials() is not None,
                "ai": ai_status()[0],
            },
            total_enabled=len(state.exposure_targets()),
            exposure_hours=state.cfg.settings.exposure_interval_hours,
            hanja_per_run=state.cfg.settings.hanja_per_run,
        )

    @app.post("/api/keywords/seeds")
    @admin_required
    def api_keywords_seeds():
        require_api_header()
        data = request.get_json(silent=True) or {}
        pid = data.get("product")
        if not state.cfg.product(pid):
            return jsonify(error="제품을 찾을 수 없습니다"), 404
        seeds = data.get("seeds") or []
        if isinstance(seeds, str):
            seeds = seeds.replace("\n", ",").split(",")
        try:
            max_n = int(data.get("max") or 20)
            min_volume = None if data.get("min_volume") in (None, "") else int(data["min_volume"])
        except (TypeError, ValueError):
            return jsonify(error="개수·검색수는 숫자로 넣어주세요"), 400
        s = save_seed_settings(state.store, pid, [str(x) for x in seeds], max_n, min_volume)
        started = bool(s["seeds"]) and state.trigger("keywords", pid, then_exposure=True)
        return jsonify(ok=True, seeds=s["seeds"], max=s["max"], min_volume=s["min_volume"], started=started)

    @app.post("/api/keywords/generate")
    @admin_required
    def api_keywords_generate():
        require_api_header()
        pid = (request.get_json(silent=True) or {}).get("product")
        if not seed_settings(state.store, pid)["seeds"]:
            return jsonify(error="먼저 메인 키워드를 넣어주세요"), 400
        return jsonify(started=state.trigger("keywords", pid, then_exposure=True))

    @app.post("/api/keywords/toggle")
    @admin_required
    def api_keywords_toggle():
        require_api_header()
        data = request.get_json(silent=True) or {}
        pid, kw = data.get("product"), (data.get("keyword") or "").strip()
        if not state.cfg.product(pid) or not kw:
            return jsonify(error="잘못된 요청"), 400
        state.store.set_auto_keyword(pid, kw, bool(data.get("enabled")))
        return jsonify(ok=True)

    @app.post("/api/keywords/add")
    @admin_required
    def api_keywords_add():
        require_api_header()
        data = request.get_json(silent=True) or {}
        pid = data.get("product")
        kw = " ".join((data.get("keyword") or "").split())
        if not state.cfg.product(pid) or not kw or len(kw) > 40:
            return jsonify(error="검색어를 확인해 주세요 (40자 이내)"), 400
        state.store.set_auto_keyword(pid, kw, True, sources=["manual"])
        return jsonify(ok=True)

    @app.post("/api/keywords/hanja/add")
    @admin_required
    def api_hanja_add():
        """'현, 서' 처럼 음을 넣으면 인명용 한자 뜻을 붙여 '이슬 빛날 현' … 검색어로. '이슬 빛날 현' 처럼 직접 넣어도 됨."""
        require_api_header()
        data = request.get_json(silent=True) or {}
        product = state.cfg.product(data.get("product"))
        if product is None:
            return jsonify(error="제품을 찾을 수 없습니다"), 404
        eums, phrases, bad = hanja_mod.parse_input(str(data.get("text") or ""))
        if not eums and not phrases:
            return jsonify(error="음(예: 현, 서) 이나 '이슬 빛날 현' 처럼 넣어주세요"), 400
        if len(eums) > hanja_mod.MAX_EUM_PER_REQUEST:
            return jsonify(error=f"한 번에 음 {hanja_mod.MAX_EUM_PER_REQUEST}개까지 넣을 수 있어요"), 400
        try:
            rows, errors = hanja_mod.expand(eums)
        except CalcUnavailable as e:
            return jsonify(error=f"한자 사전(명연당 계산 서버)에 연결하지 못했어요: {e}"), 400
        added = state.store.add_hanja_keywords(product.id, rows + phrases)
        errors += [f"'{b}': 음 한 글자(현) 또는 '뜻 음'(이슬 빛날 현)으로 넣어주세요" for b in bad]
        return jsonify(ok=True, added=added, total=len(rows) + len(phrases), errors=errors)

    @app.post("/api/keywords/hanja/delete")
    @admin_required
    def api_hanja_delete():
        require_api_header()
        data = request.get_json(silent=True) or {}
        product = state.cfg.product(data.get("product"))
        if product is None:
            return jsonify(error="제품을 찾을 수 없습니다"), 404
        removed = state.store.delete_hanja_keywords(product.id, str(data.get("eum") or "") or None)
        return jsonify(ok=True, removed=removed)

    # ------------------------------------------------------------ 답변 예시 (관리자)

    def example_payload(ex: dict) -> dict:
        keep = "id product channel doc_id url title question answer source edited starred created_by created_at starred_at".split()
        out = {k: ex.get(k) for k in keep}
        out["starred"], out["edited"] = bool(ex["starred"]), bool(ex["edited"])
        out["created_by_name"] = people().get(ex.get("created_by") or "", ex.get("created_by") or "")
        return out

    @app.get("/examples")
    @admin_required
    def examples_page():
        return render_template("examples.html")

    def prompt_payload(p, threads_only: bool = False) -> dict:
        """제품의 채널별 AI 지시문: 지금 쓰는 글, 어디서 온 글인지(saved/config/none), 마지막 저장, 되돌릴 글이 있는지.
        쓰레드 칸 채널(th_*)은 설정 파일에 칸이 없어 [답변 예시]에서 저장한 것만 쓴다."""
        out = {}
        fields = {} if threads_only else config_mod.PROMPT_FIELDS
        for ch in [*fields, *threads_ai.TH_CHANNELS, clip_ai.CHANNEL]:
            saved = state.store.get_prompt(ch, p["id"] if threads_only else p.id)
            text = getattr(p, fields[ch]) if ch in fields else (saved or {}).get("text", "")
            out[ch] = {
                "text": text,
                "source": "saved" if saved else ("config" if text else "none"),
                "by_name": people().get(saved["by"], saved["by"]) if saved else "",
                "at": saved["at"] if saved else "",
                "prev": saved.get("prev", "") if saved else "",
            }
        return out

    def example_product(pid) -> bool:
        """예시를 둘 수 있는 제품: 설정 파일 제품 + 쓰레드 칸에서 만든 제품."""
        return bool(state.cfg.product(str(pid or "")) or threads_hub.find_product(state.cfg, state.store, str(pid or "")))

    @app.post("/api/prompts")
    @admin_required
    def api_prompts_save():
        require_api_header()
        data = request.get_json(silent=True) or {}
        pid, channel = str(data.get("product") or ""), data.get("channel")
        product = state.cfg.product(pid)
        th_product = None if product else next((p for p in threads_hub.threads_products(state.store) if p["id"] == pid), None)
        if not product and not th_product:
            return jsonify(error="제품을 찾을 수 없습니다"), 404
        saved_only = (*threads_ai.TH_CHANNELS, clip_ai.CHANNEL)  # 설정 파일에 칸이 없어 화면에서 저장한 것만 쓰는 채널
        if channel not in config_mod.PROMPT_FIELDS and channel not in saved_only:
            return jsonify(error="잘못된 요청"), 400
        if th_product and channel not in saved_only:
            return jsonify(error="잘못된 요청"), 400
        text = str(data.get("text") or "").replace("\r\n", "\n").strip()
        if len(text) > MAX_PROMPT_CHARS:
            return jsonify(error=f"지시문은 {MAX_PROMPT_CHARS:,}자까지 넣을 수 있어요"), 400
        if channel in saved_only:
            prev = (state.store.get_prompt(channel, pid) or {}).get("text", "")
        else:
            prev = getattr(product, config_mod.PROMPT_FIELDS[channel])
        state.store.set_prompt(channel, pid, text, by=g.user["username"], prev=prev)
        state.cfg = state.load_cfg()
        name = product.name if product else th_product["name"]
        state.log(f"AI 지시문 저장: {name} {EXAMPLE_CHANNELS[channel]} ({len(text)}자)")
        payload = prompt_payload(state.cfg.product(pid)) if product else prompt_payload(th_product, threads_only=True)
        return jsonify(ok=True, prompts=payload)

    @app.get("/api/examples")
    @admin_required
    def api_examples():
        cfg = state.cfg
        items = state.store.list_examples()
        return jsonify(
            max=MAX_EXAMPLES,
            ai=ai_status()[0],
            model=cfg.ai.model,
            channels=[{"id": k, "name": v} for k, v in EXAMPLE_CHANNELS.items()],
            products=[
                {"id": p["id"], "name": p["name"], "color": p["color"], "threads_only": True,
                 "starred": {ch: state.store.starred_count(p["id"], ch) for ch in EXAMPLE_CHANNELS},
                 "prompts": prompt_payload(p, threads_only=True), "guide": p["info"]}
                for p in threads_hub.threads_products(state.store)
            ] + [
                {"id": p.id, "name": p.name, "color": p.color, "threads_only": False,
                 "starred": {ch: state.store.starred_count(p.id, ch) for ch in EXAMPLE_CHANNELS},
                 "prompts": prompt_payload(p), "guide": p.answer_guide}
                for p in cfg.products
            ],
            items=[example_payload(ex) for ex in items if example_product(ex["product"])],
        )

    def star_room(product_id: str, channel: str) -> bool:
        return state.store.starred_count(product_id, channel) < MAX_EXAMPLES

    @app.post("/api/examples/add")
    @admin_required
    def api_examples_add():
        require_api_header()
        data = request.get_json(silent=True) or {}
        pid, answer = data.get("product"), (data.get("answer") or "").strip()
        channel = data.get("channel") or "kin"
        if not example_product(pid):
            return jsonify(error="제품을 찾을 수 없습니다"), 404
        if channel not in EXAMPLE_CHANNELS:
            return jsonify(error="잘못된 요청"), 400
        if len(answer) < 20 or len(answer) > 5000:
            return jsonify(error="답변을 20~5000자로 넣어주세요"), 400
        starred = star_room(pid, channel)
        ex_id = state.store.add_example(
            pid, answer, title=str(data.get("title") or "")[:200], question=str(data.get("question") or "")[:1000],
            by=g.user["username"], starred=starred, channel=channel,
        )
        return jsonify(ok=True, id=ex_id, starred=starred)

    @app.post("/api/examples/<int:ex_id>/star")
    @admin_required
    def api_examples_star(ex_id: int):
        require_api_header()
        ex = state.store.get_example(ex_id)
        if not ex:
            return jsonify(error="예시를 찾을 수 없습니다"), 404
        on = bool((request.get_json(silent=True) or {}).get("starred"))
        if on and not ex["starred"] and not star_room(ex["product"], ex["channel"]):
            return jsonify(error=f"⭐ 예시는 제품마다 {EXAMPLE_CHANNELS[ex['channel']]} {MAX_EXAMPLES}개까지입니다. 다른 예시의 ⭐를 먼저 빼 주세요"), 400
        state.store.set_example_star(ex_id, on)
        return jsonify(ok=True)

    @app.post("/api/examples/<int:ex_id>/update")
    @admin_required
    def api_examples_update(ex_id: int):
        require_api_header()
        data = request.get_json(silent=True) or {}
        answer = (data.get("answer") or "").strip()
        if len(answer) < 20 or len(answer) > 5000:
            return jsonify(error="답변을 20~5000자로 넣어주세요"), 400
        if not state.store.update_example(ex_id, answer):
            return jsonify(error="예시를 찾을 수 없습니다"), 404
        return jsonify(ok=True)

    @app.post("/api/examples/<int:ex_id>/delete")
    @admin_required
    def api_examples_delete(ex_id: int):
        require_api_header()
        if not state.store.delete_example(ex_id):
            return jsonify(error="예시를 찾을 수 없습니다"), 404
        return jsonify(ok=True)

    # ------------------------------------------------------------ 설정 (관리자)

    @app.post("/api/classify-test")
    @admin_required
    def api_classify_test():
        require_api_header()
        data = request.get_json(silent=True) or {}
        matches = Matcher(state.cfg.products).classify(data.get("title", ""), data.get("body", ""))
        names = {p.id: p.name for p in state.cfg.products}
        return jsonify(matches=[{**m.to_dict(), "product_name": names.get(m.product_id)} for m in matches])

    @app.post("/api/diagnose")
    @admin_required
    def api_diagnose():
        require_api_header()
        ok, lines = run_diagnostics(state.cfg, store=state.store)
        return jsonify(ok=ok, lines=lines)

    @app.post("/settings/keys")
    @admin_required
    def settings_keys():
        check_csrf()
        # 비워둔 칸은 기존 값 유지, '삭제' 를 입력하면 지움
        values = {}
        for key in config_mod.ENV_KEYS:
            v = (request.form.get(key) or "").strip()
            if v == "삭제":
                values[key] = ""
            elif v:
                values[key] = v
        if values:
            try:
                config_mod.save_env_values(values, state.env_path)
            except ConfigError as e:
                return redirect(url_for("settings", key_error=str(e)))
            state.log("API 키 저장 — 새 설정으로 수집을 시작합니다")
            state.trigger()
            if values.get("THREADS_ACCESS_TOKEN"):
                state.store.kv_set("threads_token_refreshed_at", iso(now_kst()))  # 막 받은 토큰은 바로 연장할 필요 없음
            if values.get("YOUTUBE_API_KEY") or values.get("THREADS_ACCESS_TOKEN"):
                state.trigger("social")
            if any(k.startswith("NAVER_AD_") and v for k, v in values.items()):
                # 검색광고 키가 생기면 월간 검색수로 검색어를 다시 골라야 하므로 바로 다시 생성
                for p in state.cfg.products:
                    if seed_settings(state.store, p.id)["seeds"]:
                        state.trigger("keywords", p.id, then_exposure=True)
        return redirect(url_for("settings", keys_saved="1"))

    @app.post("/settings/users")
    @admin_required
    def settings_users():
        check_csrf()
        f = request.form
        action = f.get("action")
        username = (f.get("username") or "").strip().lower()
        name = (f.get("name") or "").strip()
        password = f.get("password") or ""
        msg = None
        if action == "add":
            if not auth.USERNAME_RE.match(username) or username == auth.admin_username():
                msg = "아이디는 영문 소문자·숫자·_.- 로 2~20자이며 관리자 아이디와 달라야 합니다."
            elif state.store.get_user(username):
                msg = f"'{username}' 아이디가 이미 있습니다."
            elif not name:
                msg = "이름을 넣어주세요."
            elif len(password) < auth.MIN_PASSWORD:
                msg = f"비밀번호는 {auth.MIN_PASSWORD}자 이상으로 해주세요."
            else:
                state.store.save_user(username, name, auth.hash_password(password))
        else:
            user = state.store.get_user(username)
            if not user:
                msg = "직원을 찾을 수 없습니다."
            elif action == "password":
                if len(password) < auth.MIN_PASSWORD:
                    msg = f"비밀번호는 {auth.MIN_PASSWORD}자 이상으로 해주세요."
                else:
                    state.store.save_user(username, user["name"], auth.hash_password(password), bool(user["active"]))
            elif action == "toggle":
                state.store.save_user(username, user["name"], active=not user["active"])
            elif action == "delete":
                state.store.kv_update("former_users", lambda d: {**(d or {}), username: user["name"]}, {})
                state.store.delete_user(username)
            else:
                abort(400)
        if msg:
            return redirect(url_for("settings", user_error=msg) + "#users")
        return redirect(url_for("settings", users_saved="1") + "#users")

    @app.post("/settings/products")
    @admin_required
    def settings_products():
        """제품 수집 멈춤 / 다시 시작 (설정 파일은 그대로, 멈춘 제품은 수집·분류·탭에서 빠짐)."""
        check_csrf()
        pid = request.form.get("product") or ""
        action = request.form.get("action")
        if action not in ("pause", "resume") or not any(p.id == pid for p in state.cfg.products + state.cfg.paused):
            abort(400)
        state.set_paused(pid, action == "pause")
        return redirect(url_for("settings", products_saved="1") + "#products")

    @app.post("/settings/kin-drafts")
    @admin_required
    def settings_kin_drafts():
        check_csrf()
        daily = request.form.get("daily", type=int)
        if daily is None or daily < 0:
            abort(400)
        state.store.kv_set("kin_drafts_daily", daily)
        return redirect(url_for("settings", kin_drafts_saved="1") + "#kin-drafts")

    @app.get("/api/logs")
    @admin_required
    def api_logs():
        return jsonify(lines=list(state.logs))

    @app.route("/settings", methods=["GET", "POST"])
    @admin_required
    def settings():
        error = None
        saved = request.args.get("saved") == "1"
        text = config_mod.read_config_text(state.config_path)
        if request.method == "POST":
            check_csrf()
            text = request.form.get("config", "").replace("\r\n", "\n")
            try:
                state.save_config(text)
                return redirect(url_for("settings", saved="1"))
            except ConfigError as e:
                error = str(e)
        cfg = state.cfg
        ai_ok, ai_reason = ai_status()
        calc_ok, calc_reason = calc_status()
        stats = state.store.answer_stats()
        users = []
        for u in state.store.list_users():
            users.append({**u, **stats.get(u["username"], {"today": 0, "week": 0, "total": 0})})
        admin_stats = stats.get(auth.admin_username() if auth.auth_enabled() else "", {"today": 0, "week": 0, "total": 0})
        now = now_kst()
        this_month = monthly_usage(state.store, f"{now:%Y-%m}")
        last_month = monthly_usage(state.store, f"{(now.replace(day=1) - timedelta(days=1)):%Y-%m}")
        return render_template(
            "settings.html",
            config_text=text,
            error=error,
            saved=saved,
            mode=resolve_mode(cfg),
            source=cfg.settings.source,
            has_naver_keys=config_mod.naver_credentials() is not None,
            has_ad_keys=config_mod.searchad_credentials() is not None,
            interval=effective_interval(cfg),
            query_count=len(cfg.all_search_queries()),
            exposure_count=len(state.exposure_targets()),
            exposure_hours=state.exposure_interval_hours(),
            social_keys=social_status(),
            social_hours=state.social_interval_hours(),
            social_setting_hours=cfg.settings.social_interval_hours,
            social_query_count=len(cfg.social_queries()),
            yt_used=YouTubeBudget(state.store, cfg.settings.youtube_daily_units).used(),
            yt_cap=cfg.settings.youtube_daily_units,
            api_calls=estimate_api_calls_per_day(cfg),
            api_limit=API_DAILY_LIMIT,
            api_cap=cfg.settings.api_daily_limit,
            api_used=ApiBudget(state.store, cfg.settings.api_daily_limit).used(),
            interval_setting=cfg.settings.interval_minutes,
            ai_ok=ai_ok,
            ai_reason=ai_reason,
            kin_drafts=state.kin_drafts.stats(),
            kin_drafts_saved=request.args.get("kin_drafts_saved") == "1",
            calc_ok=calc_ok,
            calc_reason=calc_reason,
            calc_products=[p.name for p in cfg.products if p.calc_tools],
            ai_model=cfg.ai.model,
            ai_effort=cfg.ai.effort,
            ai_usage=this_month,
            ai_usage_last=last_month,
            usage_kinds=USAGE_KINDS,
            krw_per_usd=KRW_PER_USD,
            masked=config_mod.masked_env(),
            keys_saved=request.args.get("keys_saved") == "1",
            key_error=request.args.get("key_error"),
            th_connect=threads_connect.result_view(state.store),
            th_open=request.args.get("th") == "1",
            users=users,
            products=[{"id": p.id, "name": p.name, "color": p.color, "paused": False} for p in cfg.products]
            + [{"id": p.id, "name": p.name, "color": p.color, "paused": True} for p in cfg.paused],
            products_saved=request.args.get("products_saved") == "1",
            goals={"지식iN": cfg.settings.goal_kin, "카페": cfg.settings.goal_cafe, "유튜브": cfg.settings.goal_youtube},
            admin_name=auth.admin_username(),
            admin_stats=admin_stats,
            users_saved=request.args.get("users_saved") == "1",
            user_error=request.args.get("user_error"),
            runs=state.store.recent_runs(15),
        )

    return app
