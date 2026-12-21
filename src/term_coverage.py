"""Registered-term coverage detection for the governed path.

The governed path may only answer questions it can *fully* explain in terms of
registered model vocabulary. Any leftover business noun (not a metric, not a
dimension, not a time expression) must trigger a bypass instead of being
silently ignored — a silently-dropped constraint produces a wrong answer.

Mechanism: longest-match span marking over the question (registered words,
temporal expressions, digits), then residue scanning for noun-like chunks of
length >= 2 after stripping function words. Pure rules + registry, no LLM.
"""
from __future__ import annotations

import re
from typing import Any

from src.temporal_parse import _matches as temporal_matches

# Function / quantifier words that may attach to nouns but carry no business
# semantics themselves. Linguistic vocabulary, not question-specific keywords.
_STRIP_WORDS = {
    "的", "了", "和", "与", "按", "各", "每", "个", "家", "是", "多少", "多",
    "总", "全部", "所有", "整体", "累计", "合计", "对比", "分别", "统计", "汇总",
    "情况", "明细", "列表", "排名", "排行", "趋势", "每天", "每月", "每年", "每周",
    "今年", "去年", "前天", "昨天", "今天", "明天", "上周", "本周", "本季度", "上季度",
    "近", "最近", "以内", "之内", "全年", "全月", "季度", "月度", "年度",
    "前", "后", "里", "中", "内", "为", "从", "到", "至", "以及", "还有", "时", "时点",
}

# Grapheme classes treated as already-explained content.
_DIGIT_RUN = re.compile(r"[\d]+[年月日天周季度时分秒]?")

def build_registry(model: dict[str, Any], terms: dict[str, Any] | list | None = None) -> list[str]:
    """Collect all registered vocabulary, longest first for span marking."""
    words: set[str] = set()
    for metric in model.get("metrics", []):
        for field in ("display_name", "name", "aliases", "synonyms"):
            value = metric.get(field)
            if isinstance(value, str) and value:
                words.add(value)
            elif isinstance(value, list):
                words.update(w for w in value if isinstance(w, str) and w)
    for dimension in model.get("dimensions", []):
        for field in ("display_name", "name", "aliases", "synonyms"):
            value = dimension.get(field)
            if isinstance(value, str) and value:
                words.add(value)
            elif isinstance(value, list):
                words.update(w for w in value if isinstance(w, str) and w)
    if isinstance(terms, dict):
        term_list = terms.get("terms", [])
    elif isinstance(terms, list):
        term_list = terms
    else:
        term_list = []
    for term in term_list:
        keywords = term.get("keywords") if isinstance(term, dict) else None
        if isinstance(keywords, list):
            words.update(w for w in keywords if isinstance(w, str) and w)
    return sorted(words, key=len, reverse=True)


def _mark_registered_spans(question: str, registry: list[str], covered: list[bool]) -> None:
    for word in registry:
        start = 0
        while True:
            index = question.find(word, start)
            if index < 0:
                break
            end = index + len(word)
            if not any(covered[index:end]):
                for i in range(index, end):
                    covered[i] = True
            start = index + 1


def _strip_function_words(text: str) -> str:
    changed = True
    while changed and text:
        changed = False
        for word in _STRIP_WORDS:
            if text.startswith(word):
                text = text[len(word):]
                changed = True
            if text.endswith(word):
                text = text[: -len(word)]
                changed = True
    return text


def _uncovered_runs(question: str, covered: list[bool]) -> list[str]:
    """Contiguous character runs that no registered word explained."""
    runs = []
    start = None
    for i, is_covered in enumerate(covered + [True]):
        if not is_covered and start is None:
            start = i
        elif is_covered and start is not None:
            runs.append(question[start:i])
            start = None
    return runs


def find_unregistered_nouns(question: str, registry: list[str]) -> list[str]:
    """Return leftover business nouns the model registry cannot explain."""
    covered = [False] * len(question)
    _mark_registered_spans(question, registry, covered)
    # Temporal expressions are explained content (handled by the governed path).
    for _, match in temporal_matches(question):
        for i in range(match.start(), match.end()):
            covered[i] = True
    # Digits and digit-suffixed units.
    for match in _DIGIT_RUN.finditer(question):
        for i in range(match.start(), match.end()):
            covered[i] = True

    leftovers: list[str] = []
    for run in _uncovered_runs(question, covered):
        stripped = _strip_function_words(run)
        if len(stripped) >= 2:
            leftovers.append(stripped)
    return leftovers


# Grouping anchors ("按X" / "各X" / "每个X") promise a grouping the plan must
# actually resolve; an anchor that resolves to no model dimension means the
# governed path would silently drop the requested grouping.
_ANCHOR = re.compile(r"按([\u4e00-\u9fffA-Za-z]{1,6})|各([\u4e00-\u9fffA-Za-z]{1,6})|每(?:[个家只]{1,2})?([\u4e00-\u9fffA-Za-z]{1,6})")


# Aggregation verbs that terminate an anchor noun when they appear inside it.
_AGG_VERBS = ("汇总", "统计", "对比", "排名", "排行", "分析", "查看", "查询", "列出", "显示", "计算")


def find_unresolved_group_anchors(question: str, resolved_dimensions: list[dict[str, Any]]) -> list[str]:
    """Return anchor nouns from 按/各/每 phrasing that resolved to no dimension."""
    dim_names: set[str] = set()
    for dim in resolved_dimensions or []:
        for field in ("name", "display_name", "aliases", "synonyms", "matched_terms"):
            value = dim.get(field)
            if isinstance(value, str) and value:
                dim_names.add(value)
            elif isinstance(value, list):
                dim_names.update(w for w in value if isinstance(w, str) and w)

    unresolved: list[str] = []
    for match in _ANCHOR.finditer(question):
        noun = next(g for g in match.groups() if g)
        # Truncate at the next anchor marker / possessive: "按月统计各门店"
        # anchors "月", not "月统计各门店".
        cut = re.search(r"[按各每的]", noun)
        if cut:
            noun = noun[:cut.start()]
        for verb in _AGG_VERBS:
            pos = noun.find(verb)
            if pos > 0:
                noun = noun[:pos]
                break
        noun = _strip_function_words(noun)
        if not noun:
            continue
        # The anchor's head (increasing prefixes) must hit a resolved
        # dimension: "各供应商..." -> prefix "供应商". A full-span match against
        # a longer unrelated noun would be too lenient.
        hit = False
        for width in range(2, len(noun) + 1):
            prefix = noun[:width]
            if any(name and (prefix == name or name in prefix) for name in dim_names):
                hit = True
                break
        if not hit:
            unresolved.append(noun)
    return unresolved
