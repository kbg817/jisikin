import pytest

from jisikin.config import Category, ConfigError, Product, parse_config
from jisikin.matcher import Matcher


def make(**kw):
    base = dict(id="p", name="P", keywords=[], categories=[], exclude=[], min_score=2)
    base.update(kw)
    return Product(**base)


def test_keyword_spaces_are_optional_only_where_written():
    m = Matcher([make(keywords=["키 크는 법"])])
    assert m.best(m.classify("키크는법 알려주세요"))
    assert m.best(m.classify("키 크는법 알려주세요"))
    assert m.best(m.classify("키 크는 법 알려주세요"))


def test_short_keyword_does_not_match_across_words():
    m = Matcher([make(keywords=["건선"])])
    assert m.classify("조건 선택 어떻게 하나요") == []
    assert m.best(m.classify("팔에 건선이 생겼어요"))


def test_title_scores_more_than_body():
    m = Matcher([make(keywords=["타로"])])
    title = m.classify("타로 봐주세요")[0]
    body = m.classify("질문 있어요", "타로 결과가 궁금해요")[0]
    assert title.score == 3 and body.score == 2


def test_mask_only_removes_the_phrase():
    m = Matcher([make(keywords=["사주"], exclude=["사주세요", "사주고 싶"])])
    assert m.classify("엄마가 옷 사주세요 라고 했어요") == []
    assert m.classify("여자친구 선물 사주고 싶은데 추천") == []
    assert m.best(m.classify("사주 고민이 있어요"))  # '사주 고' 는 띄어쓰기가 달라서 가리지 않음
    assert m.best(m.classify("사주 봐주세요 (옷은 엄마가 사주세요)"))


def test_block_exclusion_drops_product():
    m = Matcher([make(keywords=["성장기"], exclude=["!주식"])])
    assert m.classify("성장기 기업 주식 추천") == []
    assert m.best(m.classify("성장기 아이 영양제"))


def test_category_only_in_title_is_relevant_but_body_only_is_not():
    p = make(keywords=["사주"], categories=[Category("재회운", ["재회", "전 남친"])])
    m = Matcher([p])
    t = m.classify("전남친이랑 재회할 수 있을까요")[0]
    assert t.relevant and t.categories == ["재회운"] and t.score == 2
    b = m.classify("고민 있어요", "전남친이랑 재회할 수 있을까요")[0]
    assert not b.relevant and b.score == 1


def test_regex_keyword():
    m = Matcher([make(keywords=["re:사주(?!세요)"])])
    assert m.classify("옷 사주세요") == []
    assert m.best(m.classify("사주 풀이"))


def test_best_picks_highest_relevant_product():
    a = make(id="a", name="A", keywords=["타로"])
    b = make(id="b", name="B", keywords=["건선", "두피 건선"])
    m = Matcher([a, b])
    res = m.classify("두피 건선 관리법", "타로는 아니고요")
    assert m.best(res).product_id == "b"
    assert {r.product_id for r in res} == {"a", "b"}


def test_terms_are_actual_text_for_highlighting():
    m = Matcher([make(keywords=["전 남친"])])
    assert m.classify("전남친 연락")[0].terms == ["전남친"]


def test_bad_regex_in_config_is_reported():
    text = """
products:
  - id: x
    name: X
    keywords: ["re:사주(("]
"""
    with pytest.raises(ConfigError):
        parse_config(text)


@pytest.mark.parametrize(
    "title, body, product, category",
    [
        ("헤어진 전남친이랑 다시 만날 수 있을까요? 타로 봤는데", "", "sinui", "재회운"),
        ("사주 봐주실 분 계신가요 96년생", "올해 이직운이 궁금합니다", "myeongyeon", "직장·시험운"),
        ("타로 잘 보는 곳 추천해주세요", "", "sinui", "점집·상담 추천"),
        ("개업 날짜 택일 사주로 봐주세요", "사업운이 궁금해요", "myeongyeon", "재물·사업운"),
        ("치질 수술 후기 궁금해요", "", "chidifit", "병원·수술"),
        ("전남친 연락 올까요?", "", "sinui", "재회운"),
        ("짝사랑 속마음이 궁금해요", "", "sinui", "연애운"),
        ("변 볼 때 휴지에 피가 묻어나요", "항문 출혈이 며칠째", "chidifit", "출혈·통증·가려움"),
        ("초등학생 아들 키가 너무 작아요", "반에서 제일 작은데 성장판 검사 받아야 할까요", "eumpa", "자녀 키 고민"),
        ("키 크는 방법 알려주세요 중2입니다", "", "eumpa", "키 크는 방법"),
        ("성조숙증 검사 받아야 하나요", "초경이 빨라서 걱정", "eumpa", "성조숙증"),
        ("팔에 오돌토돌한 거 모공각화증인가요?", "", "daksaren", "모공각화증"),
        ("두피 건선 샴푸 추천", "", "daksaren", "건선"),
    ],
)
def test_example_config_classifies_typical_questions(example_cfg, title, body, product, category):
    m = Matcher(example_cfg.products)
    best = m.best(m.classify(title, body))
    assert best is not None, title
    assert best.product_id == product
    assert category in best.categories


@pytest.mark.parametrize(
    "title, body",
    [
        ("엄마가 새 핸드폰 사주세요 라고 조르는데", ""),
        ("조건 선택 어떻게 하나요", "엑셀 함수 질문입니다"),
        ("식물 성장 조명 추천", ""),
        ("성장기 기업 주식 추천 부탁드립니다", ""),
        ("노트북 추천해주세요", "게임용으로 쓸 거예요"),
        ("결혼운이 언제쯤 들어올까요", ""),  # 신점·타로·연애·재회·사주 얘기가 없으면 수집 안 함
        ("치열 교정 비용 얼마나 드나요", "교정 치과 추천"),
    ],
)
def test_example_config_ignores_unrelated_questions(example_cfg, title, body):
    m = Matcher(example_cfg.products)
    assert m.best(m.classify(title, body)) is None, title


def test_require_keyword_uses_categories_only_for_sorting(example_cfg):
    m = Matcher(example_cfg.products)
    sinui = next(x for x in m.classify("결혼운 궁금해요", "배우자운도요") if x.product_id == "sinui")
    assert sinui.score >= 2 and not sinui.relevant and "결혼·궁합" in sinui.categories


def test_support_category_counts_only_with_core_words():
    """보조 카테고리(연고·피부과 등)는 혼자 걸리면 0점, 제품 키워드나 핵심 카테고리와 같이 있을 때만 셈."""
    p = make(keywords=["건선"], categories=[
        Category(name="모공각화증", keywords=["팔 닭살"]),
        Category(name="병원·치료", keywords=["연고", "피부과"], support=True),
    ])
    m = Matcher([p])
    assert m.classify("치질 연고 추천해주세요") == []  # 보조 단어만 → 0점
    assert m.classify("피부과 가봐야 할까요", "연고 발라도 안 나아요") == []
    with_cat = m.classify("팔 닭살 연고 뭐 바르세요?")[0]
    assert with_cat.relevant and with_cat.score == 4 and with_cat.categories == ["모공각화증", "병원·치료"]
    assert "연고" in with_cat.terms
    with_kw = m.classify("건선에 바르는 연고", "")[0]
    assert with_kw.score == 5 and "병원·치료" in with_kw.categories


@pytest.mark.parametrize(
    "title, product",
    [
        ("치질 연고를 바르면 튀어나온 치핵이 들어가나요?", "daksaren"),  # '연고' 때문에 닥사렌에 걸리던 질문
        ("치핵에 치질 연고", "daksaren"),
        ("피부과 레이저 가격 얼마예요?", "daksaren"),
        ("두피 건선 긁으면 피가 나요", "chidifit"),  # '피가 나' 때문에 치디핏에 걸리던 닥사렌 질문
        ("모공각화증 여드름 고름", "chidifit"),
        ("건선 연고 바르고 변비", "chidifit"),
    ],
)
def test_example_config_support_words_alone_do_not_leak(example_cfg, title, product):
    m = Matcher(example_cfg.products)
    assert not any(x.product_id == product and x.relevant for x in m.classify(title)), title


def test_example_config_support_words_still_count_with_core(example_cfg):
    m = Matcher(example_cfg.products)
    dak = {x.product_id: x for x in m.classify("건선에 스테로이드 연고 계속 써도 되나요?")}["daksaren"]
    assert dak.relevant and "병원·치료" in dak.categories
    chi = {x.product_id: x for x in m.classify("치질 수술 후기 궁금해요")}["chidifit"]
    assert chi.relevant and "병원·수술" in chi.categories


def test_support_must_be_true_or_false():
    text = "products:\n  - id: p\n    name: P\n    categories:\n      - name: c\n        support: 네\n        keywords: [a]\n"
    with pytest.raises(ConfigError):
        parse_config(text)
    ok = parse_config(text.replace("support: 네", "support: true"))
    assert ok.products[0].categories[0].support is True
