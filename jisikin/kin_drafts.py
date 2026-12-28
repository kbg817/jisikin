"""[지식iN] 수집을 마친 뒤 검토용 초안만 준비한다. 완료 여부와 실적은 바꾸지 않는다."""
from __future__ import annotations

import json
import threading
from contextlib import contextmanager
from datetime import timedelta

from .drafter import DraftError, ai_status, generate_draft_with_calc
from .storage import iso, now_kst, priority


# 본문을 읽은 새 질문만 대상으로 삼는다. 날짜가 없는 글은 최초 수집 시각을 쓴다.
_ELIGIBLE = """
    in_feed=1 AND status='new' AND product IS NOT NULL AND draft_edited=0
    AND COALESCE(draft,'')='' AND detail_fetched_at IS NOT NULL AND detail_error IS NULL
    AND trim(body)<>'' AND first_seen>=:since AND (asked_at IS NULL OR asked_at>=:since)
    AND NOT EXISTS (SELECT 1 FROM kin_draft_attempts a WHERE a.doc_id=questions.doc_id)
"""


def _today(now):
    return iso(now.replace(hour=0, minute=0, second=0, microsecond=0))


class KinDrafts:
    def __init__(self, state):
        self.state = state
        self.store = state.store
        self._worker = threading.Lock()
        self._lock = threading.Lock()
        self._writing = set()

    @contextmanager
    def writing(self, doc_id):
        """직접 누른 [AI 초안 쓰기]와 미리 쓰기가 같은 질문으로 동시에 과금되지 않도록 한다."""
        with self._lock:
            available = doc_id not in self._writing
            if available:
                self._writing.add(doc_id)
        try:
            yield available
        finally:
            if available:
                with self._lock:
                    self._writing.remove(doc_id)

    def stats(self) -> dict[str, int]:
        now = now_kst()
        counts = dict(daily=self.store.kv_get("kin_drafts_daily", 0), attempts=0,
                      pending=0, ready=0, failed=0, skipped=0)
        with self.store._conn() as c:
            rows = c.execute("SELECT state, started_at FROM kin_draft_attempts WHERE started_at>=?",
                             (_today(now),)).fetchall()
        for row in rows:
            status = row["state"]
            # 서버 재시작 등으로 결과가 남지 않아도 시도 건수는 유지한다.
            if status == "pending" and row["started_at"] < iso(now - timedelta(hours=1)):
                status = "failed"
            counts[status] += 1
            counts["attempts"] += 1
        return counts

    def start(self, wait: bool = False) -> None:
        if not self.store.kv_get("kin_drafts_daily", 0) or not ai_status()[0]:
            return

        def run():
            if not self._worker.acquire(blocking=False):
                return
            try:
                self._prepare()
            except Exception as exc:
                if wait:
                    raise
                self.state.log(f"지식iN 초안 미리 쓰기 중단 ({type(exc).__name__})")
            finally:
                self._worker.release()

        if wait:
            run()
        else:
            threading.Thread(target=run, daemon=True, name="kin-drafts").start()

    def _prepare(self) -> None:
        now = now_kst()
        with self.store._conn() as c:
            c.execute("DELETE FROM kin_draft_attempts WHERE started_at<?", (iso(now - timedelta(days=2)),))
        with self.store._conn() as c:
            rows = c.execute(
                f"""SELECT doc_id, first_seen, asked_at, score, reward, answer_count FROM questions
                    WHERE {_ELIGIBLE}""", {"since": iso(now - timedelta(days=1))}
            ).fetchall()
        ranked = sorted(rows, key=lambda r: (priority(dict(r), now), int(r["doc_id"])), reverse=True)
        for row in ranked:
            if self.state._stop.is_set() or not ai_status()[0]:
                break
            doc_id = row["doc_id"]
            with self.writing(doc_id) as available:
                if not available:
                    continue
                cfg = self.state.cfg
                q = self.store.get(doc_id)
                product = cfg.product(q["product"]) if q else None
                if product is None or not q["body"].strip():
                    continue
                claimed = self._claim(q)
                if claimed is None:  # 꺼졌거나 오늘 한도에 도달
                    break
                if not claimed:
                    continue
                try:
                    text, calc = generate_draft_with_calc(cfg, product, q, store=self.store)
                    if not text.strip():
                        raise DraftError("빈 초안")
                except Exception as exc:
                    self._finish(q, "", None)
                    self.state.log(f"지식iN 초안 미리 쓰기 실패 ({type(exc).__name__})")
                    continue
                self._finish(q, text, calc)

    def _claim(self, q: dict) -> bool | None:
        """유료 호출 전에 한도 확인과 질문 선점을 한 트랜잭션으로 끝낸다."""
        with self.store._conn() as c:
            c.execute("BEGIN IMMEDIATE")
            now = now_kst()
            cap = c.execute("SELECT value FROM kv WHERE key='kin_drafts_daily'").fetchone()
            used = c.execute("SELECT COUNT(*) FROM kin_draft_attempts WHERE started_at>=?", (_today(now),)).fetchone()[0]
            if not cap or used >= int(cap[0]):
                return None
            return c.execute(
                f"""INSERT INTO kin_draft_attempts(doc_id, started_at, state)
                    SELECT doc_id, :started, 'pending' FROM questions
                    WHERE doc_id=:doc_id AND product=:product AND title=:title AND body=:body AND {_ELIGIBLE}""",
                {**q, "started": iso(now), "since": iso(now - timedelta(days=1))},
            ).rowcount == 1

    def _finish(self, q: dict, text: str, calc: dict | None) -> None:
        """직원이 먼저 수정·처리했거나 원문 또는 제품이 바뀌었다면 건드리지 않는다."""
        with self.store._conn() as c:
            status = "failed"
            if text:
                saved = c.execute(
                    """UPDATE questions SET draft=:text, draft_at=:at, draft_calc=:calc
                       WHERE doc_id=:doc_id AND product=:product AND title=:title AND body=:body
                         AND status='new' AND COALESCE(draft,'')='' AND draft_edited=0 AND detail_error IS NULL""",
                    {**q, "text": text, "at": iso(now_kst()), "calc": json.dumps(calc, ensure_ascii=False) if calc else None},
                ).rowcount
                status = "ready" if saved else "skipped"
            c.execute("UPDATE kin_draft_attempts SET state=? WHERE doc_id=?", (status, q["doc_id"]))
