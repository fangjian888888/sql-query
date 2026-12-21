"""未注册名词覆盖检测：治理链路只回答它能完整解释的问题。

机制（纯规则+词表，零 LLM）：
1. 注册词表 = 指标/维度的 display_name + aliases + name + 术语 keywords；
2. 扫描问题，标记所有已解释 span（注册词、时间表达、数字）；
3. 剩余连续中文段剥离虚词/修饰词后若仍是 >=2 字名词段 → 未注册名词；
4. 治理路径检测到未注册名词必须旁路，绝不静默忽略（否则答非所问）。
"""
import pytest

from src.term_coverage import find_unregistered_nouns, build_registry

MODEL = {
    "metrics": [
        {"name": "sales_amount", "display_name": "销售额", "aliases": ["销售金额"]},
        {"name": "order_count", "display_name": "订单数量", "aliases": ["订单数"]},
    ],
    "dimensions": [
        {"name": "store", "display_name": "门店", "aliases": ["店铺"]},
        {"name": "region", "display_name": "大区", "aliases": ["区域", "地区"]},
    ],
}

TERMS = {"store_region": ["大区", "区域", "地区"]}


@pytest.fixture
def registry():
    return build_registry(MODEL, TERMS)


def test_registered_words_explain_the_question(registry):
    assert find_unregistered_nouns("各门店销售额", registry) == []
    assert find_unregistered_nouns("各区域销售额对比", registry) == []
    assert find_unregistered_nouns("2025年6月各门店销售额", registry) == []


def test_unregistered_dimension_noun_is_detected(registry):
    # "供应商" 不是 practice 的注册维度 → 治理不能假装没看见
    assert find_unregistered_nouns("供应商销售额", registry) == ["供应商"]


def test_unregistered_metric_in_conjunction_is_detected(registry):
    # "支付金额" 不是注册指标；"门店"已注册
    assert find_unregistered_nouns("销售额和支付金额按门店", registry) == ["支付金额"]


def test_time_expressions_and_numbers_are_not_nouns(registry):
    assert find_unregistered_nouns("上个月各门店销售额", registry) == []
    assert find_unregistered_nouns("近30天各门店销售额", registry) == []
    assert find_unregistered_nouns("2024年全年销售额是多少", registry) == []


def test_quantifier_words_are_stripped_not_reported(registry):
    # 修饰词/虚词不能被当成未注册名词误报
    assert find_unregistered_nouns("总销售额", registry) == []
    assert find_unregistered_nouns("每月销售额", registry) == []


def test_multi_char_leftover_is_reported(registry):
    # "员工平均工资"：员工+平均+工资都未注册
    leftover = find_unregistered_nouns("各门店员工平均工资", registry)
    assert leftover == ["员工平均工资"]


def test_registered_terms_keywords_count(registry):
    # terms.yaml 的 keywords（区域/地区）也算已注册
    assert find_unregistered_nouns("各地区销售额", registry) == []


def test_english_leftover_is_reported(registry):
    assert find_unregistered_nouns("各门店sales", registry) == ["sales"]


def test_group_anchor_resolving_to_no_dimension_is_flagged():
    from src.term_coverage import find_unresolved_group_anchors
    # supplier 场景: 维度解析为空, 但问题带"按品类/各品类"锚点 → 必须标记
    assert find_unresolved_group_anchors("各供应商采购额和付款金额按品类", []) == ["供应商采购额", "品类"]
    assert find_unresolved_group_anchors("按品类汇总采购额", []) == ["品类"]


def test_group_anchor_resolved_dimensions_pass():
    from src.term_coverage import find_unresolved_group_anchors
    dims = [{"name": "supplier", "display_name": "供应商"}]
    assert find_unresolved_group_anchors("各供应商采购额和付款记录金额", dims) == []
    assert find_unresolved_group_anchors("按供应商汇总采购额", dims) == []


def test_time_grain_anchors_are_flagged_too():
    from src.term_coverage import find_unresolved_group_anchors
    dims = [{"name": "store", "display_name": "门店"}]
    assert find_unresolved_group_anchors("按月统计各门店销售额", dims) != []
