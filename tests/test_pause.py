import shutil

from jisikin.config import EXAMPLE_CONFIG_PATH, with_paused
from jisikin.matcher import Matcher
from jisikin.naver import RawQuestion
from jisikin.storage import Store

H = {"X-Jisikin": "1"}


def rq(doc_id, title):
    return RawQuestion(doc_id=str(doc_id), url=f"https://kin.naver.com/qna/detail.naver?docId={doc_id}", title=title)


def make_state(tmp_path, existing: bool):
    from jisikin.web import AppState

    cfg_path = tmp_path / "config.yaml"
    if not cfg_path.exists():
        shutil.copyfile(EXAMPLE_CONFIG_PATH, cfg_path)
    db = tmp_path / "db.sqlite"
    if existing and not db.exists():
        Store(db)  # 이미 쓰고 있던 서버 DB
    return AppState(cfg_path, db, env_path=tmp_path / ".env", data_dir=tmp_path)


def test_with_paused_moves_products_out(example_cfg):
    cfg = with_paused(example_cfg, ["myeongun", "safemom"])
    ids = [p.id for p in cfg.products]
    assert "myeongun" not in ids and "safemom" not in ids and "sinui" in ids
    assert [p.id for p in cfg.paused] == ["myeongun", "safemom"]
    assert not any("출산택일" in q for q in cfg.all_search_queries())  # 명운연구소 검색어로 찾지 않음
    assert all(p.id not in ("myeongun", "safemom") for p, _ in cfg.exposure_targets())
    again = with_paused(cfg, ["safemom"])  # 다시 켜기
    assert "myeongun" in [p.id for p in again.products] and [p.id for p in again.paused] == ["safemom"]


def test_running_server_pauses_myeongun_and_safemom_once(tmp_path):
    state = make_state(tmp_path, existing=True)
    assert state.store.paused_products() == ["myeongun", "safemom"]
    assert [p.id for p in state.cfg.paused] == ["myeongun", "safemom"]
    assert "myeongun" not in state.active_ids()
    before = (tmp_path / "config.yaml").read_text(encoding="utf-8")
    assert "명운연구소" in before  # 설정 파일(키워드·지침)은 그대로

    state.set_paused("myeongun", False)  # 다시 켠 것은 다시 시작해도 유지
    state = make_state(tmp_path, existing=True)
    assert state.store.paused_products() == ["safemom"] and "myeongun" in state.active_ids()


def test_new_install_collects_everything(tmp_path):
    state = make_state(tmp_path, existing=False)
    assert state.store.paused_products() == [] and not state.cfg.paused


def test_finished_work_keeps_its_product(tmp_path):
    state = make_state(tmp_path, existing=False)
    store = state.store
    store.upsert_raw(rq(1, "아기 이름 작명 신생아 작명 부탁드려요"), "검색:작명")
    store.upsert_raw(rq(2, "신생아 작명 출산택일 문의"), "검색:작명")
    store.classify(Matcher(state.cfg.products))
    assert store.get("1")["product"] == "myeongun" and store.get("2")["product"] == "myeongun"
    store.set_status("1", "answered", by="kim")

    state.set_paused("myeongun", True)
    assert store.get("1")["product"] == "myeongun"  # 완료한 답변은 [작업 결과]에 명운연구소로 남음
    assert store.get("2")["product"] != "myeongun"  # 할 일은 다른 제품으로 다시 분류되거나 빠짐
    assert [r["doc_id"] for r in store.answered_items()] == ["1"]


def test_paused_hanja_keywords_are_not_checked(tmp_path):
    store = Store(":memory:")
    store.add_hanja_keywords("myeongun", [{"keyword": "밝을 현", "eum": "현"}])
    store.add_hanja_keywords("other", [{"keyword": "상서 서", "eum": "서"}])
    assert [r["keyword"] for r in store.hanja_due(10, ["other"])] == ["상서 서"]
    assert store.hanja_due(10, []) == []
    assert store.hanja_count(["other"]) == 1 and store.hanja_count() == 2


def test_settings_pause_and_resume(tmp_path, monkeypatch):
    monkeypatch.setenv("JISIKIN_ADMIN_PASSWORD", "보스비번!123")
    monkeypatch.setenv("JISIKIN_ADMIN_USER", "boss")
    from jisikin.web import create_app

    state = make_state(tmp_path, existing=False)
    client = create_app(state).test_client()
    page = client.get("/login").get_data(as_text=True)
    tok = page.split('name="csrf" value="')[1].split('"')[0]
    client.post("/login", data={"csrf": tok, "username": "boss", "password": "보스비번!123"})
    page = client.get("/settings").get_data(as_text=True)
    assert "제품 수집" in page and "세이프맘 탄소매트" in page
    tok = page.split('name="csrf" value="')[1].split('"')[0]

    r = client.post("/settings/products", data={"csrf": tok, "product": "safemom", "action": "pause"})
    assert r.status_code == 302 and "safemom" not in state.active_ids()
    meta = client.get("/api/meta").get_json()
    assert "safemom" not in [p["id"] for p in meta["products"]]
    assert [p["id"] for p in meta["paused_products"]] == ["safemom"]
    assert "다시 수집" in client.get("/settings").get_data(as_text=True)

    client.post("/settings/products", data={"csrf": tok, "product": "safemom", "action": "resume"})
    assert "safemom" in state.active_ids()
    assert client.post("/settings/products", data={"csrf": tok, "product": "nope", "action": "pause"}).status_code == 400
