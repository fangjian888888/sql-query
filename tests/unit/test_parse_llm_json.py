"""parse_llm_json 单元测试：LLM 混合输出（文字+围栏+裸 JSON）的健壮解析。

背景（2026-12-22 实测故障）：本地 oMLX 模型不遵守"只返回 JSON"指令，
输出"分析文字 + ```json 块 + 补充说明"混合体；旧逻辑只剥一层围栏就
json.loads → 解析失败 → 意图判定 fail-closed → "问题暂时无法回答"。
"""
import pytest

from src.sql_generation import parse_llm_json


def test_pure_json():
    assert parse_llm_json('{"a": 1}') == {"a": 1}


def test_fenced_json():
    assert parse_llm_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_llm_json('```\n{"a": 1}\n```') == {"a": 1}


def test_text_around_fence():
    """本次故障形态：分析文字 + 围栏块 + 补充说明。"""
    raw = ('Looking at the question...\n'
           '```json\n{"intent_type": "query", "answerable": true}\n```\n'
           'Done.')
    assert parse_llm_json(raw) == {"intent_type": "query", "answerable": True}


def test_bare_json_embedded_in_text():
    assert parse_llm_json('前置说明 {"a": 1} 后置说明') == {"a": 1}


def test_braces_inside_strings():
    """字符串内的括号/引号转义不能干扰深度计数。"""
    raw = '前缀\n{"a": "含{括号}的字符串"}\n后缀'
    assert parse_llm_json(raw) == {"a": "含{括号}的字符串"}
    raw2 = '{"nested": {"deep": [1, {"x": "}"}]}}'
    assert parse_llm_json(raw2) == {"nested": {"deep": [1, {"x": "}"}]}}


def test_multiple_blocks_takes_last():
    """多个围栏块取最后一个（模型习惯先分析后给结论）。"""
    raw = '```json\n{"first": 1}\n```\n```json\n{"second": 2}\n```'
    assert parse_llm_json(raw) == {"second": 2}


def test_array_response():
    assert parse_llm_json('说明文字\n[{"step": 1}, {"step": 2}]\n结束') == [{"step": 1}, {"step": 2}]


def test_empty_and_no_json_raise():
    with pytest.raises(ValueError):
        parse_llm_json("")
    with pytest.raises(ValueError):
        parse_llm_json("完全没有 JSON 的纯文本")
