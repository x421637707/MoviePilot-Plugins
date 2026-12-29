"""
整理接管的存储身份比较：兼容 V3 实例 ID 与旧插件类型别名

背景：V3 已把 FileItem/任务/计划里的 storage 替换为具体存储实例 ID（storage-xxx），
插件配置 storage_module 仍是提供方类型枚举（如 115网盘Plus）。直接比较字符串
会让 115 → 115 的网盘整理永远不命中接管条件，源目录清理也不会执行。
"""

from threading import RLock
from time import monotonic
from typing import Any, Dict, Optional, Set, Tuple

_CACHE_TTL = 10.0
_CACHE_LIMIT = 256
_cache: Dict[Tuple[str, str], Tuple[float, bool]] = {}
_cache_lock = RLock()


def same_storage(left: Any, right: Any) -> bool:
    """
    判断两个存储引用是否指向同一存储实例

    实例 ID 与提供方类型别名按宿主 StorageHelper 语义比对（类型别名只等价于
    该类型首个实例），两个不同实例即使同类型也不相等；无法比对时退回字符串相等。

    :param left (Any): 存储实例 ID 或旧类型别名
    :param right (Any): 存储实例 ID 或旧类型别名
    :return bool: 同一存储实例返回 True
    """
    if not isinstance(left, str) or not isinstance(right, str):
        return False
    if not left or not right:
        return False
    if left == right:
        return True
    key = (left, right)
    now = monotonic()
    with _cache_lock:
        cached = _cache.get(key)
        if cached and cached[0] > now:
            return cached[1]
    try:
        from app.sdk.services import StorageHelper

        matched = bool(StorageHelper().is_same_storage(left, right))
    except Exception:
        matched = False
    with _cache_lock:
        if len(_cache) >= _CACHE_LIMIT:
            _cache.clear()
        _cache[key] = (now + _CACHE_TTL, matched)
    return matched


def storage_references(storage: str) -> Set[str]:
    """
    返回可与 storage 匹配的持久化存储引用集合

    :param storage (str): 存储实例 ID 或旧类型别名
    :return Set[str]: 自身、当前解析的实例 ID 与提供方类型别名
    """
    references: Set[str] = {storage} if storage else set()
    if not storage:
        return references
    try:
        from app.sdk.services import StorageHelper

        helper = StorageHelper()
        resolved = helper.get_storage_id(storage)
        if resolved:
            references.add(resolved)
        storage_type = helper.get_storage_type(storage)
        # 仅当该类型别名确实解析回同一实例时才算等价，避免同类型多账号串台
        if storage_type and helper.get_storage_id(storage_type) == resolved:
            references.add(storage_type)
    except Exception:
        pass
    return references
