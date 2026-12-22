"""
同步删除的命名存储绑定解析与删除结果三态判定

背景：插件的 storage_module 只是提供方类型枚举（如 u115），宿主存储链收到
类型别名时按旧兼容行为取该类型第一个命名存储配置。多账号时分身实例会拿
自己的路径去首账号查询，查不到又被清理器判为幂等成功，形成假成功。

本模块只做纯判定，不依赖宿主：绑定解析、整理记录 dest_storage 归一、
清理结果三态分类。宿主命名存储枚举由调用方注入，便于单测。
"""

import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable, List, Optional, Tuple

# 同步删除允许的存储提供方类型（与清理器目录清理白名单一致）
SYNC_DEL_STORAGE_TYPES = frozenset({"u115", "115网盘Plus", "CloudDrive储存"})


class StorageBindingError(ValueError):
    """
    存储绑定解析失败：绑定失效、类型不在白名单或跨账号，一律拒绝删除
    """


class StorageEnumerationError(RuntimeError):
    """
    宿主命名存储枚举失败（异常且无可用缓存），与绑定不存在区分
    """


# 最近一次成功枚举的进程内缓存：宿主枚举间歇返回空/抛异常时兜底。
# 只缓存 id/type/name 视图对象本身，绑定仍按精确 ID 校验，缓存不会
# 把删除引向其他账号；存储被删后 ID 传给宿主链仍会失败，不误删。
_ENUM_CACHE_TTL = 300.0
_enum_cache_lock = threading.Lock()
_enum_cache_at = 0.0
_enum_cache_storages: List[Any] = []


def clear_storage_enum_cache() -> None:
    """清空枚举缓存（测试与配置变更后强制刷新用）"""
    global _enum_cache_at, _enum_cache_storages
    with _enum_cache_lock:
        _enum_cache_at = 0.0
        _enum_cache_storages = []


def enumerate_storages(
    fetch: Callable[[], Optional[Iterable[Any]]],
    *,
    retries: int = 3,
    delay: float = 0.2,
    cache_ttl: float = _ENUM_CACHE_TTL,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    log: Optional[Callable[[str], None]] = None,
) -> List[Any]:
    """
    枚举宿主命名存储，容忍间歇空结果/异常

    实测宿主 get_storagies() 会间歇返回空（系统 Storages 设置完好），
    直接透传会让前端绑定下拉无选项、删除 resolve 误判绑定不存在。
    策略：空/异常短重试；仍失败时回落到 TTL 内的最近成功结果；
    无缓存且异常则抛 StorageEnumerationError，持续为空（无异常）
    返回空列表交调用方区分。

    :param fetch (Callable): 实际枚举函数（如 StorageHelper().get_storagies）
    :return List: 存储配置列表（副本）
    """
    global _enum_cache_at, _enum_cache_storages
    last_exc: Optional[Exception] = None
    attempts = max(1, retries)
    for attempt in range(attempts):
        try:
            result = list(fetch() or [])
        except Exception as e:  # 宿主枚举异常不直接透传，先重试/兜底
            last_exc = e
            result = []
        if result:
            with _enum_cache_lock:
                _enum_cache_at = clock()
                _enum_cache_storages = list(result)
            return result
        if attempt < attempts - 1:
            sleep(delay)
    with _enum_cache_lock:
        cached = list(_enum_cache_storages)
        cached_at = _enum_cache_at
    if cached and clock() - cached_at <= cache_ttl:
        if log:
            reason = f"异常 {last_exc}" if last_exc else "返回空"
            log(
                f"命名存储枚举{reason}，使用 {clock() - cached_at:.0f} 秒前的"
                f"成功结果兜底（{len(cached)} 个）"
            )
        return cached
    if last_exc is not None:
        raise StorageEnumerationError(
            f"枚举宿主命名存储失败: {last_exc}"
        ) from last_exc
    if log:
        log("命名存储枚举持续返回空且无可用缓存")
    return []


@dataclass(frozen=True)
class ResolvedStorage:
    """
    解析后的同步删除目标存储

    :param ref (str): 传给宿主存储链的引用（绑定实例 ID 或旧类型别名）
    :param type (str): 提供方类型
    :param name (str): 显示名（日志与通知用）
    :param bound (bool): 是否绑定了具体命名存储实例
    """

    ref: str
    type: str
    name: str
    bound: bool


@dataclass(frozen=True)
class ResolvedStorageSet:
    """
    同步删除主绑定 + 白名单放行集合

    :param primary (ResolvedStorage): 主绑定（强制删除/后缀识别/别名兜底/
        通知默认存储；未绑定时为 storage_module 类型别名旧行为）
    :param allowed (Tuple[ResolvedStorage, ...]): 放行集合，含主绑定在内；
        整理记录 dest 实例 ID 在集合内才放行，执行走 dest 自己的通道
    """

    primary: ResolvedStorage
    allowed: Tuple[ResolvedStorage, ...]

    @property
    def bound(self) -> bool:
        """是否绑定了具体命名存储实例（旧行为未绑定为 False）"""
        return self.primary.bound

    @property
    def names(self) -> str:
        """放行集合显示名（日志/通知用，去重保序）"""
        seen: List[str] = []
        for item in self.allowed:
            if item.name not in seen:
                seen.append(item.name)
        return "、".join(seen)


@dataclass(frozen=True)
class DeleteOutcome:
    """
    单次网盘删除的三态结果

    :param ok (bool): 是否可视为完成（未确认也为 True，但计 warning 不计 error）
    :param status (str): deleted / already_absent / unverified_absent / failed
    :param files_deleted (int): 复核确认删除的文件数（含残留与字幕）
    :param absent_scope (str): 清理器标注的不存在范围（空/video/parent/dir）
    :param media_files (int): 细分计数-媒体文件（清理器 files_deleted）
    :param subtitles (int): 细分计数-字幕
    :param leftovers (int): 细分计数-残留文件
    :param dirs (int): 细分计数-清理的目录
    """

    ok: bool
    status: str
    files_deleted: int = 0
    absent_scope: str = ""
    media_files: int = 0
    subtitles: int = 0
    leftovers: int = 0
    dirs: int = 0

    def __bool__(self) -> bool:
        return self.ok


def _mask_id(value: str) -> str:
    """存储实例 ID 只显示头尾，通知与日志里不暴露全量"""
    text = str(value or "")
    return text[:6] + "…" + text[-4:] if len(text) > 12 else text


def _conf_value(conf: Any, key: str) -> Any:
    if isinstance(conf, dict):
        return conf.get(key)
    return getattr(conf, key, None)


def resolve_sync_del_storage(
    bound_id: Optional[str],
    storage_module: str,
    storages: Optional[Iterable[Any]] = None,
) -> ResolvedStorage:
    """
    解析同步删除目标存储，绑定时 fail-closed，绝不回落类型别名

    :param bound_id (str): 配置的命名存储实例 ID，空表示旧行为
    :param storage_module (str): 插件存储模块类型枚举，仅空绑定旧行为用；
        已绑定时允许与之不同类型的 115 存储（u115 与 115网盘Plus
        同账号双通道可自由选择），删除按绑定存储实际类型执行
    :param storages (Iterable): 宿主命名存储列表（带 id/type/name），绑定时必填

    :return ResolvedStorage: 解析结果
    """
    bound = str(bound_id).strip() if bound_id else ""
    if not bound:
        return ResolvedStorage(
            ref=storage_module, type=storage_module, name=storage_module, bound=False
        )
    if storages is None:
        raise StorageBindingError(
            f"已绑定存储实例 {_mask_id(bound)} 但无法枚举宿主命名存储，拒绝同步删除"
        )
    for conf in storages:
        if str(_conf_value(conf, "id") or "") != bound:
            continue
        conf_type = str(_conf_value(conf, "type") or "")
        # 允许跨类型绑定（storage_module=Plus 绑 u115、反之亦然）：
        # 删除链路全程透传绑定存储的 ref/type，清理器白名单含两类；
        # 账号正确性由用户显式绑定声明，失效仍 fail-closed 不回落。
        if conf_type not in SYNC_DEL_STORAGE_TYPES:
            raise StorageBindingError(
                f"绑定存储 {_mask_id(bound)} 类型 {conf_type} 不在同步删除白名单，拒绝同步删除"
            )
        name = str(_conf_value(conf, "name") or "").strip() or bound
        return ResolvedStorage(ref=bound, type=conf_type, name=name, bound=True)
    raise StorageBindingError(
        f"绑定存储实例 {_mask_id(bound)} 不存在（可能已被删除或重建），拒绝同步删除，"
        "不回落到同类型首个账号"
    )


def resolve_dest_storage(
    dest_storage: Optional[str], resolved: ResolvedStorage
) -> str:
    """
    归一整理记录的 dest_storage 到实际删除目标

    未绑定时原样返回（旧行为）；已绑定时任一 115 类型别名替换为
    绑定 ID（别名本身不标识账号，账号以用户显式绑定为准，跨类型
    绑定时整理记录的旧别名同样归一），另一个实例 ID 视为跨账号拒绝。

    :param dest_storage (str): 整理记录中的目标存储引用
    :param resolved (ResolvedStorage): 本实例解析后的绑定存储

    :return str: 实际传给存储链的引用
    """
    if not resolved.bound:
        return dest_storage
    dest = str(dest_storage).strip() if dest_storage else ""
    if dest == resolved.ref:
        return dest
    if dest in SYNC_DEL_STORAGE_TYPES:
        # 旧整理记录只存类型别名，别名指向首账号正是本次事故来源；
        # 跨类型绑定时别名与绑定类型不同同样归一到绑定实例
        return resolved.ref
    raise StorageBindingError(
        f"整理记录目标存储 {dest or '空'} 与绑定存储 {resolved.name}"
        f"（{_mask_id(resolved.ref)}）不一致，疑似跨账号，拒绝删除该条"
    )


def normalize_storage_ids(values: Any) -> List[str]:
    """
    归一白名单存储 ID 列表：strip、去空、去重保序

    :param values: 配置值（None/单个字符串/列表均可）
    :return List[str]: 归一后的实例 ID 列表
    """
    if values is None:
        return []
    if isinstance(values, str):
        values = [values]
    result: List[str] = []
    for value in values or []:
        text = str(value).strip() if value is not None else ""
        if text and text not in result:
            result.append(text)
    return result


def resolve_sync_del_storages(
    primary_id: Optional[str],
    allowed_ids: Any,
    storage_module: str,
    storages: Optional[Iterable[Any]] = None,
) -> ResolvedStorageSet:
    """
    解析主绑定 + 白名单放行集合，任一失效整体 fail-closed

    同一账号双通道（u115 与 115网盘Plus）整理记录 dest 实例不同，
    单绑定必然拒绝另一类记录；白名单由用户显式勾选同账号其他通道，
    主绑定自动并入集合。旧配置只有单绑定时集合=[主绑定]，行为不变。
    主绑定为空但白名单非空时以白名单首个为主绑定（用户已显式声明
    放行集合，不再走按类型取首个的旧行为）。

    :param primary_id (str): 主绑定命名存储实例 ID，空表示旧行为
    :param allowed_ids: 白名单实例 ID 列表（额外放行通道）
    :param storage_module (str): 插件存储模块类型枚举，仅旧行为用
    :param storages (Iterable): 宿主命名存储列表，绑定时必填
    :return ResolvedStorageSet: 主绑定与放行集合
    """
    primary_bound = str(primary_id).strip() if primary_id else ""
    extra_ids = [
        item
        for item in normalize_storage_ids(allowed_ids)
        if item != primary_bound
    ]
    if not primary_bound and not extra_ids:
        legacy = resolve_sync_del_storage(None, storage_module, storages)
        return ResolvedStorageSet(primary=legacy, allowed=(legacy,))
    if not primary_bound:
        primary_bound, extra_ids = extra_ids[0], extra_ids[1:]
    storage_list = list(storages) if storages is not None else None
    primary = resolve_sync_del_storage(
        primary_bound, storage_module, storage_list
    )
    allowed: List[ResolvedStorage] = [primary]
    for extra_id in extra_ids:
        # 白名单任一 ID 枚举不到/类型不在白名单：resolve 抛错，
        # 整体拒绝不部分放行（与主绑定失效语义一致）
        allowed.append(
            resolve_sync_del_storage(extra_id, storage_module, storage_list)
        )
    return ResolvedStorageSet(primary=primary, allowed=tuple(allowed))


def resolve_dest_storage_in_set(
    dest_storage: Optional[str], resolved_set: ResolvedStorageSet
) -> ResolvedStorage:
    """
    判定整理记录 dest_storage 并给出实际执行通道

    - 未绑定（旧行为）：原样透传 dest，类型/名称同 dest，与旧逻辑一致
    - dest 实例 ID 在白名单内：放行，执行走该 dest 实例自己的通道
    - dest 类型别名：优先归白名单内同类型条目；无同类型归主绑定；
      同类型多条目有歧义，拒绝（防别名指向错误账号）
    - dest 白名单外实例 ID（含其他账号）或为空：拒绝，文案不变

    :param dest_storage (str): 整理记录中的目标存储引用
    :param resolved_set (ResolvedStorageSet): 主绑定与放行集合
    :return ResolvedStorage: 实际执行删除的存储
    """
    primary = resolved_set.primary
    if not primary.bound:
        dest = str(dest_storage).strip() if dest_storage else dest_storage
        return ResolvedStorage(
            ref=dest, type=dest, name=dest, bound=False
        )
    dest = str(dest_storage).strip() if dest_storage else ""
    for item in resolved_set.allowed:
        if dest == item.ref:
            return item
    if dest in SYNC_DEL_STORAGE_TYPES:
        same_type = [
            item for item in resolved_set.allowed if item.type == dest
        ]
        if len(same_type) == 1:
            return same_type[0]
        if len(same_type) > 1:
            raise StorageBindingError(
                f"整理记录目标存储别名 {dest} 在放行集合中有 "
                f"{len(same_type)} 个同类型存储，无法确定账号，拒绝删除该条"
            )
        # 无同类型条目：别名不标识账号，归主绑定（兼容旧归一行为）
        return primary
    raise StorageBindingError(
        f"整理记录目标存储 {dest or '空'} 与绑定存储 {resolved_set.names}"
        f"（{_mask_id(primary.ref)}）不一致，疑似跨账号，拒绝删除该条"
    )


def classify_cleanup_result(res: Any) -> DeleteOutcome:
    """
    把清理器结果分类为三态：已删除 / 目标已不存在 / 未确认

    目标与父目录（或目录本身）均不存在且删除数为 0 时无法确认源文件
    已删除（可能查错账号，也可能已被手动删除），标 unverified_absent
    交调用方告警，不再报成功。

    :param res (CleanupResult): 清理器返回结果

    :return DeleteOutcome: 三态判定
    """
    media_files = len(getattr(res, "files_deleted", []) or [])
    leftovers = len(getattr(res, "leftovers_deleted", []) or [])
    subtitles = len(getattr(res, "subtitles_deleted", []) or [])
    dirs = len(getattr(res, "dirs_deleted", []) or [])
    files_deleted = media_files + leftovers + subtitles
    absent_scope = str(getattr(res, "absent_scope", "") or "")
    counts = {
        "media_files": media_files,
        "subtitles": subtitles,
        "leftovers": leftovers,
        "dirs": dirs,
    }
    if not getattr(res, "ok", False):
        return DeleteOutcome(False, "failed", files_deleted, absent_scope, **counts)
    if files_deleted >= 1 or getattr(res, "video_deleted", False):
        return DeleteOutcome(True, "deleted", files_deleted, absent_scope, **counts)
    if absent_scope in ("parent", "dir"):
        return DeleteOutcome(
            True, "unverified_absent", files_deleted, absent_scope, **counts
        )
    if absent_scope == "video" or getattr(res, "video_already_absent", False):
        return DeleteOutcome(
            True, "already_absent", files_deleted, absent_scope, **counts
        )
    # ok 但无删除数、无不存在标注：目录级空删等，按已删除处理
    return DeleteOutcome(True, "deleted", files_deleted, absent_scope, **counts)


def aggregate_delete_status(statuses: Iterable[str]) -> str:
    """
    聚合多次删除状态：未确认优先，其次已删除，再次已不存在

    :param statuses (Iterable): 各次删除的 status

    :return str: 聚合状态，无记录时为空字符串
    """
    seen = [s for s in statuses if s]
    for candidate in ("unverified_absent", "deleted", "already_absent", "failed"):
        if candidate in seen:
            return candidate
    return ""
