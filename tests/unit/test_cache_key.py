"""审计修复回归：语义缓存键必须区分不同 user_id（跨用户范围泄漏）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from src.web_main import _cache_key


def test_cache_key_differs_by_user_id():
    # 用户 A（授权 [S1,S2]）与用户 B（授权 [S1,S3]）的 user_context 截断后都是 S1，
    # 缓存键必须因 user_id 不同而不同，否则 A 的行级过滤结果会泄漏给 B。
    a = _cache_key("华东销售额", "business", None, {"store_id": "S1"}, None, user_id=1)
    b = _cache_key("华东销售额", "business", None, {"store_id": "S1"}, None, user_id=2)
    assert a != b


def test_cache_key_stable_for_same_user():
    k1 = _cache_key("q", "admin", None, None, None, user_id=7)
    k2 = _cache_key("q", "admin", None, None, None, user_id=7)
    assert k1 == k2
