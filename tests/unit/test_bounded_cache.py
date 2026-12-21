"""web_main 缓存有界化：防长跑内存泄漏（FIFO 逐出最旧）。"""
from __future__ import annotations

from src.web_main import _bounded_put


def test_bounded_put_evicts_oldest():
    cache: dict = {}
    for i in range(5):
        _bounded_put(cache, f"k{i}", i, max_size=4)
    assert list(cache.keys()) == ["k1", "k2", "k3", "k4"]


def test_bounded_put_overwrite_existing_does_not_grow():
    cache: dict = {"a": 1, "b": 2}
    _bounded_put(cache, "b", 99, max_size=2)
    assert cache == {"a": 1, "b": 99}
    assert len(cache) == 2


def test_bounded_put_size_one():
    cache: dict = {}
    _bounded_put(cache, "x", 1, max_size=1)
    _bounded_put(cache, "y", 2, max_size=1)
    assert cache == {"y": 2}
