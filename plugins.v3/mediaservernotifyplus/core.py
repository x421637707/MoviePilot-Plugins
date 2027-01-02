"""MoviePilot V2/V3 共用的媒体服务器通知业务核心。

本模块只使用 Python 标准库，宿主差异由各代 ``__init__.py`` 中的适配方法处理。
"""

from __future__ import annotations

import hashlib
import ipaddress
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from html import unescape
from typing import Any, Dict, List, Mapping, Optional, Tuple
from urllib.parse import urlsplit


# 消息渠道使用可公开访问的图片 URL；原图随仓库 icons 资源发布。
DEFAULT_NOTIFICATION_IMAGE = (
    "https://raw.githubusercontent.com/changzhanghs/MoviePilot-Plugins/"
    "main/icons/mediaservernotifyplus-default.jpg"
)


ACTION_LABELS: Dict[str, str] = {
    "library_added": "已入库",
    "library_deleted": "已删除",
    "playback_started": "开始播放",
    "playback_stopped": "停止播放",
    "playback_paused": "暂停播放",
    "playback_resumed": "继续播放",
    "auth_success": "登录成功",
    "auth_failed": "登录失败",
    "rated": "已标记",
    "test": "测试",
}

ACTION_ICONS: Dict[str, str] = {
    "library_added": "📂",
    "library_deleted": "🗑️",
    "playback_started": "▶️",
    "playback_stopped": "⏹️",
    "playback_paused": "⏸️",
    "playback_resumed": "▶️",
    "auth_success": "🔐",
    "auth_failed": "⚠️",
    "rated": "⭐",
    "test": "🧪",
}

ACTION_DESCRIPTIONS: Dict[str, str] = {
    "library_added": "媒体文件加入媒体库时通知",
    "library_deleted": "媒体文件从媒体库移除时通知",
    "playback_started": "用户开始播放媒体时通知",
    "playback_stopped": "用户停止播放媒体时通知",
    "playback_paused": "用户暂停播放媒体时通知",
    "playback_resumed": "用户继续播放媒体时通知",
    "auth_success": "用户成功登录媒体服务器时通知",
    "auth_failed": "媒体服务器登录失败时通知",
    "rated": "用户标记已看、未看或评分时通知",
    "test": "用于检查当前通知样式",
}

FIELD_CATALOG: Dict[str, Dict[str, str]] = {
    "time": {"label": "时间", "icon": "🕐"},
    "server": {"label": "服务器", "icon": "🖥️"},
    "library": {"label": "媒体库分类", "icon": "🗂️"},
    "season_episode": {"label": "季集", "icon": "📺"},
    "rating": {"label": "评分", "icon": "⭐"},
    "region": {"label": "地区", "icon": "🏳️"},
    "actors": {"label": "演员", "icon": "🎬"},
    "overview": {"label": "剧情简介", "icon": "📖", "style": "block"},
    "user": {"label": "用户", "icon": "👤"},
    "device": {"label": "设备", "icon": "📱"},
    "ip": {"label": "IP", "icon": "🌐"},
    "progress": {"label": "播放进度", "icon": "⏱️"},
    "event_details": {"label": "事件详情", "icon": "📝", "style": "block"},
}

COMMON_MEDIA_FIELDS: Tuple[str, ...] = (
    "season_episode", "user", "device", "progress", "server", "library",
    "rating", "actors", "region", "ip", "time", "overview",
)
LIBRARY_MEDIA_FIELDS: Tuple[str, ...] = tuple(
    field for field in COMMON_MEDIA_FIELDS
    if field not in {"user", "device", "progress", "ip"}
)

ACTION_FIELDS: Dict[str, Tuple[str, ...]] = {
    "library_added": LIBRARY_MEDIA_FIELDS,
    "library_deleted": LIBRARY_MEDIA_FIELDS,
    "playback_started": COMMON_MEDIA_FIELDS,
    "playback_stopped": COMMON_MEDIA_FIELDS,
    "playback_paused": COMMON_MEDIA_FIELDS,
    "playback_resumed": COMMON_MEDIA_FIELDS,
    "auth_success": ("user", "device", "ip", "server", "time"),
    "auth_failed": ("user", "device", "ip", "server", "time", "event_details"),
    "rated": COMMON_MEDIA_FIELDS,
    "test": ("server", "time"),
}

DEFAULT_ENABLED_FIELDS: Dict[str, Tuple[str, ...]] = {
    "library_added": ("season_episode", "rating", "server", "time", "overview"),
    "library_deleted": ("season_episode", "library", "server", "time"),
    "playback_started": ("season_episode", "user", "device", "ip", "progress", "server", "time"),
    "playback_stopped": ("season_episode", "user", "device", "ip", "progress", "server", "time"),
    "playback_paused": ("season_episode", "user", "device", "ip", "progress", "time"),
    "playback_resumed": ("season_episode", "user", "device", "ip", "progress", "time"),
    "auth_success": ("user", "device", "ip", "server", "time"),
    "auth_failed": ("user", "device", "ip", "server", "time", "event_details"),
    "rated": ("season_episode", "user", "rating", "server", "time"),
    "test": ("server", "time"),
}

ACTION_ALIASES: Dict[str, str] = {
    "library.new": "library_added",
    "itemadded": "library_added",
    "library.deleted": "library_deleted",
    "itemdeleted": "library_deleted",
    "playback.start": "playback_started",
    "playbackstart": "playback_started",
    "media.play": "playback_started",
    "playback.stop": "playback_stopped",
    "playbackstop": "playback_stopped",
    "media.stop": "playback_stopped",
    "playback.pause": "playback_paused",
    "media.pause": "playback_paused",
    "playback.unpause": "playback_resumed",
    "media.resume": "playback_resumed",
    "user.authenticated": "auth_success",
    "authenticationsuccess": "auth_success",
    "user.authenticationfailed": "auth_failed",
    "authenticationfailure": "auth_failed",
    "item.rate": "rated",
    "item.markplayed": "rated",
    "item.markunplayed": "rated",
    "system.webhooktest": "test",
    "system.notificationtest": "test",
}

def default_field_configs() -> Dict[str, List[Dict[str, Any]]]:
    """返回可直接序列化的默认字段顺序、名称和启用状态。"""
    result: Dict[str, List[Dict[str, Any]]] = {}
    for action, fields in ACTION_FIELDS.items():
        enabled = set(DEFAULT_ENABLED_FIELDS[action])
        result[action] = [
            {
                "key": field,
                "label": FIELD_CATALOG[field]["label"],
                "enabled": field in enabled,
            }
            for field in fields
        ]
    return result


def normalize_field_configs(value: Any) -> Dict[str, List[Dict[str, Any]]]:
    """清洗前端字段配置，拒绝未知字段并补齐新版本增加的字段。"""
    defaults = default_field_configs()
    if not isinstance(value, dict):
        return defaults
    normalized: Dict[str, List[Dict[str, Any]]] = {}
    for action, default_rows in defaults.items():
        allowed = {row["key"] for row in default_rows}
        source_rows = value.get(action)
        source_rows = source_rows if isinstance(source_rows, list) else []
        rows: List[Dict[str, Any]] = []
        seen = set()
        for row in source_rows:
            if not isinstance(row, dict):
                continue
            key = str(row.get("key") or "")
            if key not in allowed or key in seen:
                continue
            label = str(row.get("label") or FIELD_CATALOG[key]["label"]).strip()
            if key == "device" and label in {"设备 / 客户端", "设备/客户端"}:
                label = FIELD_CATALOG[key]["label"]
            if key == "library" and label in {"媒体库", "媒体类别"}:
                label = FIELD_CATALOG[key]["label"]
            rows.append({
                "key": key,
                "label": (label or FIELD_CATALOG[key]["label"])[:30],
                "enabled": bool(row.get("enabled")),
            })
            seen.add(key)
        for row in default_rows:
            if row["key"] not in seen:
                rows.append(dict(row))
        normalized[action] = rows
    return normalized


def merge_ip_location(ip: Any, location: Any) -> str:
    """把 IP 与归属地合成一个可通知字段，避免界面出现两个重复选项。"""
    address = str(ip or "").strip()
    place = str(location or "").strip()
    if not address:
        return ""
    if not place or place in address:
        return address
    return f"{address} {place}"


def build_library_records(
    server_name: str,
    libraries: Any,
    virtual_libraries: Any = None,
) -> List[Dict[str, Any]]:
    """合并媒体库概要与 VirtualFolders 路径，生成稳定的库匹配记录。"""

    def value(item: Any, *names: str) -> Any:
        if isinstance(item, Mapping):
            for name in names:
                if item.get(name) not in (None, ""):
                    return item.get(name)
            return None
        for name in names:
            current = getattr(item, name, None)
            if current not in (None, ""):
                return current
        return None

    def paths(item: Any) -> List[str]:
        raw_paths = value(item, "path", "Path", "paths", "Paths") or []
        if not isinstance(raw_paths, (list, tuple, set)):
            raw_paths = [raw_paths]
        return [str(path) for path in raw_paths if path]

    virtual_by_id: Dict[str, List[str]] = {}
    virtual_by_name: Dict[str, List[str]] = {}
    for folder in virtual_libraries if isinstance(virtual_libraries, list) else []:
        folder_paths = paths(folder)
        folder_id = str(value(folder, "id", "Id", "item_id", "ItemId") or "")
        folder_name = str(value(folder, "name", "Name") or "").strip().casefold()
        if folder_id:
            virtual_by_id.setdefault(folder_id, []).extend(folder_paths)
        if folder_name:
            virtual_by_name.setdefault(folder_name, []).extend(folder_paths)

    records: List[Dict[str, Any]] = []
    for library in libraries if isinstance(libraries, list) else []:
        library_id = value(library, "id", "Id", "item_id", "ItemId")
        if library_id in (None, ""):
            continue
        library_id = str(library_id)
        name = str(value(library, "name", "Name") or library_id)
        merged_paths = paths(library)
        merged_paths.extend(virtual_by_id.get(library_id, []))
        merged_paths.extend(virtual_by_name.get(name.strip().casefold(), []))
        merged_paths = list(dict.fromkeys(path for path in merged_paths if path))
        records.append({
            "server": server_name,
            "id": library_id,
            "name": name,
            "paths": merged_paths,
        })
    return records


class FieldTemplateRenderer:
    """按照用户选择的字段顺序生成通知正文。"""

    def __init__(self, field_configs: Mapping[str, List[Mapping[str, Any]]]) -> None:
        self._field_configs = normalize_field_configs(dict(field_configs))

    def render(self, action: str, context: Mapping[str, Any]) -> Tuple[str, str]:
        if action not in ACTION_LABELS:
            raise TemplateError(f"未知通知类型：{action}")
        title = self._event_heading(action, context)
        display_name = str(context.get("display_name") or "").strip()
        if display_name and action not in {"auth_success", "auth_failed", "test"}:
            # MoviePilot 会以大号标题样式渲染 title；媒体名放在第二行即可
            # 获得与事件标题一致的醒目层级，同时保留正文的自定义字段布局。
            title = f"{title}\n{display_name}"
        detail_lines: List[str] = []
        for row in self._field_configs[action]:
            if not row.get("enabled"):
                continue
            key = str(row["key"])
            value = str(context.get(key) or "").strip()
            if not value:
                continue
            meta = FIELD_CATALOG[key]
            label = str(row.get("label") or meta["label"]).strip()
            if meta.get("style") == "block":
                detail_lines.append(f"{meta['icon']} {label}\n{value}")
            else:
                detail_lines.append(f"{meta['icon']} {label}：{value}")
        return title, "\n".join(detail_lines).strip()

    @staticmethod
    def _event_heading(action: str, context: Mapping[str, Any]) -> str:
        label = ACTION_LABELS[action]
        if action == "library_added":
            count = str(context.get("file_count") or "1").strip()
            label = f"已入库 {count} 个文件"
        elif action == "library_deleted":
            # 删除项数解析不到时 file_count 为空；整剧删除（payload 无
            # 季集无数量）单独区分，其余保持原标题「已删除」。
            count = str(context.get("file_count") or "").strip()
            if count:
                label = f"已删除 {count} 个文件"
            elif context.get("_whole_series_deleted"):
                label = "已删除整剧"
        return f"{ACTION_ICONS[action]} {label}"


class TemplateError(ValueError):
    """通知字段配置不合法。"""


# 洗版对账：Emby library.new 只报真新增，洗版替换已有条目文件不发
# 事件。对账主动拉 Emby Items 与本地快照比对；3.1.14-3.1.18 只记日志
# 观察误报率，3.1.19 起 wash_notify_enabled 开启后每轮一条汇总通知
# （默认关，场景沿用 library_added 的 route_types 分流）；3.1.21 起
# [wash-reconcile] 日志跟随同一开关，关则对账静默维护快照不记日志。
WASH_LOG_PREFIX = "[wash-reconcile]"
WASH_PAGE_SIZE = 1000
WASH_OVERLAP_SECONDS = 300
WASH_CANDIDATE_LOG_LIMIT = 200
WASH_NOTIFY_DETAIL_LIMIT = 20
WASH_FIRST_DELAY_SECONDS = 60
# 3.1.18：strm 洗版是删旧 strm+建新文件名 strm，Emby 生成新条目 Id，
# 只按 Id 对账时洗版全计 new、candidate 天然为 0（2026-12-28 实锤：
# 整季洗版 11 集全计 new）。快照加第二键（剧 SeriesId/剧名+季+集、
# 电影 TMDB Id），new 条目集键已存在且文件不同判 candidate；被替换的
# 旧条目标记 superseded 保留 48 小时宽限（期内同文件重加不误判），
# 期满从快照剪除。同名大小清零不立即更新快照，保留上次非零待定，
# 恢复后不同判 candidate、相同归 noise 抖动。
WASH_STATE_VERSION = 2
WASH_SUPERSEDED_GRACE_SECONDS = 48 * 3600

# 跨类型残留去重：删掉唯一一季后 Series 父条目成空壳，全库校验数小时
# 后移除空壳再发 library.deleted，渲染成第二次「已删除整剧」（2026-12-22
# 《吞噬星空 合集篇》实锤，间隔约 4 小时 56 分，无 Folder 事件）。
# 记录近期 Season/Episode（及聚合的部分移除）删除，窗口内同剧 Series
# 整剧删除视为残留清理抑制并记日志。误杀面：窗口内先删季/集、再主动
# 连删整剧时第二条被吞（第一条已告知）；多季剧删一季不成空壳，但若
# 窗口内又删整剧同样命中此误杀面。状态读写失败一律 fail-open 照常发。
RESIDUAL_LOG_PREFIX = "[residual-dedup]"
RESIDUAL_WINDOW_SECONDS = 48 * 3600
RESIDUAL_MAX_RECORDS = 500


def _wash_hash(value: Any) -> str:
    text = str(value or "")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16] if text else ""


def wash_snapshot_entry(item: Mapping[str, Any]) -> Dict[str, Any]:
    """把 Emby Item 压成快照条目；路径只存哈希与文件名，不存完整路径。"""
    sources = item.get("MediaSources")
    sources = sources if isinstance(sources, list) else []
    primary = sources[0] if sources and isinstance(sources[0], Mapping) else {}
    path = str(item.get("Path") or primary.get("Path") or "")
    filename = path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] if path else ""
    try:
        size = int(primary.get("Size") or 0)
    except (TypeError, ValueError):
        size = 0
    series = str(item.get("SeriesName") or "").strip()
    name = str(item.get("Name") or "").strip()
    label = series or name
    season, episode = item.get("ParentIndexNumber"), item.get("IndexNumber")
    if series and season is not None and episode is not None:
        try:
            label = f"{series} S{int(season):02d}E{int(episode):02d}"
        except (TypeError, ValueError):
            pass
    elif not series and item.get("ProductionYear"):
        label = f"{name} ({item.get('ProductionYear')})"
    return {
        "p": _wash_hash(path),
        "f": filename,
        "s": size,
        "m": _wash_hash(primary.get("Id")),
        "n": len(sources),
        "c": str(item.get("DateCreated") or ""),
        "d": str(item.get("DateModified") or ""),
        "t": str(item.get("Type") or ""),
        "label": label,
        "k": wash_second_key(item),
    }


def wash_second_key(item: Mapping[str, Any]) -> str:
    """第二键：剧集 SeriesId（缺失退剧名哈希）+季+集；电影 TMDB Id
    （缺失退片名+年份哈希）。拿不到稳定标识返回空串，不参与匹配。"""
    item_type = str(item.get("Type") or "")
    if item_type == "Episode":
        season, episode = item.get("ParentIndexNumber"), item.get("IndexNumber")
        if season is None or episode is None:
            return ""
        series_id = str(item.get("SeriesId") or "").strip()
        series_name = str(item.get("SeriesName") or "").strip()
        anchor = series_id or (_wash_hash(series_name) if series_name else "")
        if not anchor:
            return ""
        try:
            return f"ep:{anchor}:S{int(season):02d}E{int(episode):02d}"
        except (TypeError, ValueError):
            return ""
    if item_type == "Movie":
        providers = item.get("ProviderIds")
        providers = providers if isinstance(providers, Mapping) else {}
        tmdb = str(providers.get("Tmdb") or providers.get("TMDB") or "").strip()
        if tmdb:
            return f"movie:tmdb:{tmdb}"
        name = str(item.get("Name") or "").strip()
        if name:
            return f"movie:name:{_wash_hash(name + '|' + str(item.get('ProductionYear') or ''))}"
    return ""


def wash_key_index(snapshot: Mapping[str, Mapping[str, Any]]) -> Dict[str, List[str]]:
    """第二键 -> 快照条目 Id 列表（含 superseded，调用方按标记区分）。"""
    index: Dict[str, List[str]] = {}
    for item_id, entry in snapshot.items():
        key = str(entry.get("k") or "")
        if key:
            index.setdefault(key, []).append(item_id)
    return index


def _wash_file_differs(old: Mapping[str, Any],
                       new: Mapping[str, Any]) -> List[str]:
    changes = []
    old_name, new_name = str(old.get("f") or ""), str(new.get("f") or "")
    if old_name and new_name and old_name != new_name:
        changes.append("file")
    old_size, new_size = int(old.get("s") or 0), int(new.get("s") or 0)
    if old_size > 0 and new_size > 0 and old_size != new_size:
        changes.append("size")
    return changes


def wash_classify_by_key(snapshot: Mapping[str, Mapping[str, Any]],
                         index: Mapping[str, List[str]],
                         new_id: str,
                         new: Mapping[str, Any]) -> Tuple[str, List[str], Optional[str]]:
    """new Id 条目按第二键判定。返回 (kind, changes, replaced_id)。

    集键不存在 -> new；与任一现存条目同名同大小 -> new（删后重加
    同文件/多版本同文件不误判）；现存活跃条目 >=2（多版本并存）
    再加一个 -> new；恰 1 个活跃条目且文件不同 -> candidate 并
    指出被替换旧条目；仅 superseded 宽限内条目且文件不同 -> new
    （旧文件删后重加的反向操作不重复报洗版）。
    """
    key = str(new.get("k") or "")
    if not key:
        return "new", [], None
    others = [item_id for item_id in index.get(key, []) if item_id != new_id]
    if not others:
        return "new", [], None
    for item_id in others:
        old = snapshot[item_id]
        if (str(old.get("f") or "") == str(new.get("f") or "")
                and int(old.get("s") or 0) == int(new.get("s") or 0)
                and str(new.get("f") or "")):
            return "new", [], None
    active = [item_id for item_id in others
              if not snapshot[item_id].get("x")]
    if len(active) != 1:
        return "new", [], None
    old = snapshot[active[0]]
    changes = _wash_file_differs(old, new)
    if changes:
        return "candidate", changes, active[0]
    return "new", [], None


def wash_classify(old: Optional[Mapping[str, Any]],
                  new: Mapping[str, Any]) -> Tuple[str, List[str]]:
    """分类单个条目：new 新增 / candidate 洗版候选 / noise 刷新噪音 /
    unchanged 未变化。候选只认文件名变更或双侧非零大小变化；大小
    任一侧为 0 视为未知不算候选，其余仅 DateModified 变化是噪音。"""
    if old is None:
        return "new", []
    # 收紧口径（3.1.17）：130 轮样本 29 条候选全为大小 0↔真实值跳变
    # （Emby 媒体信息探测/刮削时大小字段清零又恢复），文件名从未变。
    # 大小任一侧为 0 只静默更新快照；路径目录移动/media source
    # 变化不再单独触发候选。
    changes = []
    old_name, new_name = str(old.get("f") or ""), str(new.get("f") or "")
    if old_name and new_name and old_name != new_name:
        changes.append("file")
    old_size, new_size = int(old.get("s") or 0), int(new.get("s") or 0)
    if old_size > 0 and new_size > 0 and old_size != new_size:
        changes.append("size")
    if changes:
        return "candidate", changes
    if str(old.get("d") or "") != str(new.get("d") or ""):
        return "noise", []
    return "unchanged", []


class MediaServerNotifyCore:
    """V2/V3 共用的事件路由、去重、聚合和字段排版逻辑。"""

    DEFAULT_AGGREGATE_TIME = 15
    DEFAULT_DEDUPE_TIME = 30
    SHUTDOWN_TIMEOUT = 3.0

    def _initialize_core(self) -> None:
        self._condition = threading.Condition(threading.RLock())
        self._accepting_events = False
        self._generation = 0
        self._active_operations = 0
        self._owned_timers: set[threading.Timer] = set()
        self._aggregate_timers: Dict[str, threading.Timer] = {}
        self._pending_messages: Dict[str, List[Dict[str, Any]]] = {}
        self._dedupe_cache: Dict[str, float] = {}
        self._enabled = False
        self._types: List[str] = []
        self._mediaservers: List[str] = []
        self._library_records: List[Dict[str, Any]] = []
        self._field_configs = default_field_configs()
        self._renderer = FieldTemplateRenderer(self._field_configs)
        self._route_types: Dict[str, str] = {}
        self._wash_enabled = True
        self._wash_notify_enabled = False
        self._wash_interval_minutes = 30
        self._wash_timer: Optional[threading.Timer] = None
        self._wash_running = False
        # 残留去重 gate 由 webhook 事件线程并发调用，load-modify-save
        # 必须串行，否则并发记录互相覆盖（丢失更新）且固定 tmp 名
        # 原子写会互相踩踏（3.1.20 前真机两次状态写入失败）。
        self._residual_lock = threading.Lock()

    def init_plugin(self, config: Optional[dict] = None) -> None:
        """可重复调用地读取配置并重建运行状态。"""
        if not self._quiesce():
            self._log_debug("旧通知任务停止超时，已隔离旧任务并重建配置")
        config = config or {}
        field_configs = normalize_field_configs(config.get("field_configs"))
        route_types = self._normalize_route_types(config.get("route_types"))
        with self._condition:
            self._enabled = bool(config.get("enabled"))
            if "types" in config:
                self._types = [item for item in list(config.get("types") or []) if item in ACTION_LABELS]
            else:
                self._types = [
                    action for action in ACTION_LABELS
                    if bool(config.get(f"event_enabled_{action}", True))
                ]
            self._mediaservers = list(config.get("mediaservers") or [])
            self._aggregate_enabled = bool(config.get("aggregate_enabled", True))
            self._aggregate_time = max(1, int(config.get("aggregate_time") or self.DEFAULT_AGGREGATE_TIME))
            self._dedupe_library = max(0, int(
                self.DEFAULT_DEDUPE_TIME if config.get("dedupe_library") in (None, "") else config["dedupe_library"]
            ))
            self._dedupe_playback = max(0, int(
                self.DEFAULT_DEDUPE_TIME if config.get("dedupe_playback") in (None, "") else config["dedupe_playback"]
            ))
            self._flush_on_stop = bool(config.get("flush_on_stop", False))
            self._field_configs = field_configs
            self._renderer = FieldTemplateRenderer(field_configs)
            self._route_types = route_types
            self._wash_enabled = bool(config.get("wash_reconcile_enabled", True))
            self._wash_notify_enabled = bool(config.get("wash_notify_enabled", False))
            try:
                wash_interval = int(config.get("wash_reconcile_interval_minutes") or 30)
            except (TypeError, ValueError):
                wash_interval = 30
            self._wash_interval_minutes = max(5, wash_interval)
            self._accepting_events = True
        self._refresh_library_records()
        self._schedule_wash_reconcile(WASH_FIRST_DELAY_SECONDS)
        if config.get("send_test"):
            self._send_template_test(str(config.get("preview_type") or "library_added"))
            saved_config = dict(config)
            saved_config["send_test"] = False
            self.update_config(saved_config)

    def get_state(self) -> bool:
        return self._enabled

    @staticmethod
    def get_command() -> List[Dict[str, Any]]:
        return []

    def get_api(self) -> List[Dict[str, Any]]:
        return []

    def get_page(self) -> List[dict]:
        # 非空返回值兼容通过页面内容判断插件卡片是否可点击的 V2 前端。
        return [{"component": "div", "text": "媒体库通知（X魔改版）"}]

    @staticmethod
    def get_render_mode() -> Tuple[str, str]:
        """使用 Vue 联邦组件实现卡片、弹窗和拖动排序。"""
        return "vue", "dist/assets"

    def get_form(self) -> Tuple[Optional[List[dict]], Dict[str, Any]]:
        """Vue 配置组件读取默认值、字段元数据和媒体服务器列表。"""
        defaults: Dict[str, Any] = {
            "enabled": False,
            "mediaservers": [],
            "types": list(ACTION_LABELS),
            "field_configs": default_field_configs(),
            "_default_field_configs": default_field_configs(),
            "aggregate_enabled": True,
            "aggregate_time": self.DEFAULT_AGGREGATE_TIME,
            "dedupe_library": self.DEFAULT_DEDUPE_TIME,
            "dedupe_playback": self.DEFAULT_DEDUPE_TIME,
            "flush_on_stop": False,
            "preview_type": "library_added",
            "send_test": False,
            "route_types": {},
            "wash_reconcile_enabled": True,
            "wash_notify_enabled": False,
            "wash_reconcile_interval_minutes": 30,
            "_mtype_options": self._mtype_options(),
            "_server_options": self._server_options(),
            "_action_meta": {
                action: {
                    "label": label,
                    "description": ACTION_DESCRIPTIONS[action],
                    "icon": ACTION_ICONS[action],
                }
                for action, label in ACTION_LABELS.items()
            },
            "_field_catalog": {key: dict(value) for key, value in FIELD_CATALOG.items()},
        }
        return None, defaults

    def _refresh_library_records(self) -> None:
        try:
            records = self._discover_libraries()
            if isinstance(records, list):
                self._library_records = records
        except Exception as error:
            self._log_debug(f"读取具体媒体库失败：{error}")

    def _match_library(self, info: Any, context: Dict[str, Any]) -> bool:
        """从事件中的库 ID 或文件路径匹配配置页列出的具体媒体库。"""
        raw = self._raw_object(info)
        item = self._raw_item(info)
        candidates = {
            str(value)
            for value in (
                item.get("CollectionFolderId"), item.get("LibrarySectionId"),
                item.get("librarySectionID"), item.get("topParentId"),
                raw.get("CollectionFolderId"), raw.get("LibrarySectionId"),
                raw.get("librarySectionID"), raw.get("topParentId"),
            )
            if value not in (None, "")
        }
        names = {
            str(value).strip().casefold()
            for value in (
                item.get("CollectionName"), item.get("LibraryName"),
                item.get("librarySectionTitle"), raw.get("CollectionName"),
                raw.get("LibraryName"), raw.get("librarySectionTitle"),
            )
            if value not in (None, "")
        }
        item_path = str(
            getattr(info, "item_path", "") or item.get("Path") or raw.get("Path") or ""
        ).replace("\\", "/").rstrip("/").lower()
        server_name = str(context.get("server") or "")
        for record in self._library_records:
            if server_name and str(record.get("server") or "") != server_name:
                continue
            if str(record.get("id") or "") in candidates:
                context["library"] = str(record.get("name") or "")
                return True
            if str(record.get("name") or "").strip().casefold() in names:
                context["library"] = str(record.get("name") or "")
                return True
            paths = record.get("paths") or []
            if isinstance(paths, str):
                paths = [paths]
            for path in paths:
                normalized = str(path or "").replace("\\", "/").rstrip("/").lower()
                if item_path and normalized and (
                    item_path == normalized or item_path.startswith(normalized + "/")
                ):
                    context["library"] = str(record.get("name") or "")
                    return True
        return False

    def _field_enabled(self, action: str, field: str) -> bool:
        return any(
            row.get("key") == field and row.get("enabled")
            for row in self._field_configs.get(action, [])
        )

    def _enrich_tmdb_image(
        self, info: Any, context: Dict[str, Any], media_id: str, kind: Any,
        *, image_types: Tuple[Any, ...],
    ) -> None:
        """补图独立于文字字段；删除事件使用不依赖媒体服务器的整部作品图片。"""
        deleted = context.get("_action") == "library_deleted"
        if context.get("_image") and not deleted:
            return
        lookups = []
        season = getattr(info, "season_id", None)
        episode = getattr(info, "episode_id", None)
        if not deleted and (season is not None or episode is not None):
            lookups.append((image_types[0], season, episode))
        lookups.extend((image_type, None, None) for image_type in image_types)
        for image_type, season, episode in lookups:
            try:
                image = self.chain.obtain_specific_image(
                    mediaid=media_id, mtype=kind, image_type=image_type,
                    season=season, episode=episode,
                )
                if image and str(image).strip():
                    context["_image"] = str(image).strip()
                    return
            except Exception as error:
                self._log_debug(f"补查媒体图片失败：{error}")

    def handle_webhook(self, event: Any) -> None:
        """标准化并处理 MoviePilot WebhookMessage 事件。"""
        generation = self._begin_operation()
        if generation is None:
            return
        try:
            if not self._enabled:
                return
            info = getattr(event, "event_data", None)
            raw_event = str(getattr(info, "event", "") or "")
            action = ACTION_ALIASES.get(raw_event.lower())
            if not info or not action or action not in self._types:
                return
            if not self._service_allowed(info):
                return
            if action == "library_deleted" and self._is_folder_item(info):
                # Emby 深度删除先移除 Movie/Series 条目发 library.deleted，
                # 目录非空（如残留 poster.jpg）时 Folder 条目未随清，全库
                # 校验再移除残留 Folder 又发一条同名 library.deleted，
                # 渲染成第二次「已删除」。Folder 是目录容器不是媒体条目，
                # 其删除事件直接丢弃；放在建 context/去重/诊断/聚合之前，
                # 不占去重键、不记诊断日志。仅限删除事件，入库不变。
                try:
                    self._log_debug(
                        "已过滤 Folder 条目删除事件（目录残留清理，不发通知）"
                    )
                except Exception:
                    pass
                return
            context = self._base_context(info, action)
            context["_generation"] = generation
            if action not in {"auth_success", "auth_failed", "test"}:
                self._match_library(info, context)
            if action == "library_deleted" and self._residual_delete_gate(
                    info, context):
                # 残留 Series 空壳删除被抑制：不占去重键、不记诊断日志，
                # 抑制原因已由 _residual_delete_gate 记一条明确日志。
                return
            if self._is_duplicate(info, action, context):
                return
            if action in {"library_added", "library_deleted"} and not str(
                context.get("season_episode") or ""
            ).strip() and self._diagnostic_worth_logging(info):
                self._log_payload_diagnostic(action, info)
            try:
                self._enrich_context(info, context)
            except Exception as error:
                self._log_debug(f"元数据增强失败，将使用 Webhook 原始字段：{error}")
            if self._should_aggregate(info, action):
                self._queue_aggregate(info, context)
                return
            self._send_context(action, context)
        except Exception as error:
            self._log_error(f"处理 Webhook 失败：{error}")
        finally:
            self._finish_operation()

    @classmethod
    def _is_folder_item(cls, info: Any) -> bool:
        """原始 payload 的 Item（Plex 为 Metadata）类型是否为 Folder。

        类型缺失或非字符串时返回 False，事件按原流程处理，不凭标题
        猜测过滤。大小写不敏感，兼容各服务器的 Type 写法。
        """
        item_type = cls._raw_item(info).get("Type")
        return isinstance(item_type, str) and item_type.strip().lower() == "folder"

    @classmethod
    def _diagnostic_worth_logging(cls, info: Any) -> bool:
        """季集为空时是否值得记诊断日志：仅剧集类事件或带季集痕迹时。

        电影入库/删除季集天然为空，每条都记会刷屏；故要求宿主
        item_type 为 TV/SHOW、Item 类型为 Series/Season/Episode
        （或带 SeriesName/SeriesId/季集序号字段）、宿主带
        season_id/episode_id，或 Title/Description 首行含
        ``SxxExx`` / 「第 N 季/集」痕迹。类型未知且无痕迹时不记，
        避免把电影事件误当解析失败。
        """
        if str(getattr(info, "item_type", "") or "").upper() in {"TV", "SHOW"}:
            return True
        if getattr(info, "season_id", None) is not None or (
            getattr(info, "episode_id", None) is not None
        ):
            return True
        item = cls._raw_item(info)
        if str(item.get("Type") or "").lower() in {"series", "season", "episode", "show"}:
            return True
        if any(
            item.get(key) not in (None, "")
            for key in ("SeriesName", "SeriesId", "ParentIndexNumber", "IndexNumber")
        ):
            return True
        raw = cls._raw_object(info)
        texts = []
        title = raw.get("Title")
        if isinstance(title, str):
            texts.append(title)
        description = raw.get("Description")
        if isinstance(description, str):
            for candidate in description.splitlines():
                if candidate.strip():
                    texts.append(candidate.strip())
                    break
        trace = r"[Ss]\d{1,3}\s*[Ee]\d{1,4}|第\s*\d+\s*[季集]"
        return any(re.search(trace, text) for text in texts)

    def _log_payload_diagnostic(self, action: str, info: Any) -> None:
        """入库/删除季集仍为空时记录 payload 格式样本，以便校准解析。

        只记 Title 与 Description 首行（各截断 200 字符），不记整个
        payload。调用前经 ``_diagnostic_worth_logging`` 收窄到剧集类
        事件或带季集痕迹的事件，电影事件不刷屏。
        """
        raw = self._raw_object(info)
        title = raw.get("Title")
        title = title[:200] if isinstance(title, str) else ""
        description = raw.get("Description")
        first_line = ""
        if isinstance(description, str):
            for candidate in description.splitlines():
                if candidate.strip():
                    first_line = candidate.strip()[:200]
                    break
        self._log_info(
            "入库/删除通知季集解析为空，记录 payload 格式以便校准解析："
            f"action={action} Title={title!r} Description首行={first_line!r}"
        )

    # 跨类型残留去重（见 RESIDUAL_* 常量处说明）。本组方法绝不抛错
    # 中断事件处理：任何异常都记日志并 fail-open（照常发通知）。
    def _residual_now(self) -> float:
        return time.time()

    @staticmethod
    def _residual_normalize_name(value: Any) -> str:
        text = str(value or "").strip().casefold()
        return re.sub(r"\s+", "", text)

    @classmethod
    def _residual_identity(
        cls, info: Any, context: Mapping[str, Any]
    ) -> Optional[Dict[str, Any]]:
        """分类删除事件并提取剧身份；无法可靠判定时返回 None。

        kind 取值：season / episode / partial（聚合的部分移除，Item 为
        Series 级但带季集或数量）为先行记录；series_whole（Series 级
        且无季集无数量，或整剧措辞判定命中）为可抑制对象。Movie、
        Folder 及其它类型返回 None，永不记录、永不抑制。
        身份优先 SeriesId 类稳定标识，剧名规范化后作兜底；Season 的
        Name 是季名、Episode 的 Name 是集名，无 SeriesName 时剧名
        留空，不拿季名/集名冒充剧名。
        """
        item = cls._raw_item(info)
        raw = cls._raw_object(info)
        item_type = str(item.get("Type") or "").strip().lower()
        if item_type in {"movie", "folder"}:
            return None
        series_name = cls._first_text(
            item.get("SeriesName"), item.get("grandparentTitle"),
            raw.get("SeriesName"),
        )
        item_name = cls._first_text(item.get("Name"), item.get("title"))
        title = str(context.get("title") or "").strip()

        def ids(*values: Any) -> List[str]:
            result: List[str] = []
            for value in values:
                text = str(value).strip() if value not in (None, "") else ""
                if text and text not in result:
                    result.append(text)
            return result

        if item_type == "season":
            kind = "season"
            identity_ids = ids(
                item.get("SeriesId"), item.get("seriesId"),
                item.get("grandparentRatingKey"), item.get("ParentId"),
                item.get("parentId"),
            )
            name = series_name or cls._first_text(item.get("parentTitle"))
        elif item_type == "episode":
            kind = "episode"
            identity_ids = ids(
                item.get("SeriesId"), item.get("seriesId"),
                item.get("grandparentRatingKey"),
            )
            name = series_name
        elif item_type in {"series", "show"}:
            partial = bool(
                str(context.get("season_episode") or "").strip()
                or str(context.get("file_count") or "").strip()
            )
            kind = "partial" if partial else "series_whole"
            identity_ids = ids(
                item.get("Id"), item.get("ratingKey"),
                item.get("SeriesId"), item.get("seriesId"),
            )
            name = series_name or item_name or title
        elif context.get("_whole_series_deleted"):
            # Item 类型缺失但整剧措辞判定命中（见 _is_whole_series_deleted）。
            kind = "series_whole"
            identity_ids = ids(
                item.get("Id"), item.get("ratingKey"),
                item.get("SeriesId"), item.get("seriesId"),
            )
            name = series_name or item_name or title
        elif str(getattr(info, "item_type", "") or "").upper() in {"TV", "SHOW"} and (
            getattr(info, "season_id", None) is not None
            or getattr(info, "episode_id", None) is not None
            or str(context.get("season_episode") or "").strip()
            or str(context.get("file_count") or "").strip()
        ):
            # 类型缺失的剧集类部分移除（聚合形态）：Id 可能是 Series 级。
            kind = "partial"
            identity_ids = ids(
                item.get("SeriesId"), item.get("seriesId"),
                item.get("grandparentRatingKey"), item.get("Id"),
                item.get("ratingKey"),
            )
            name = series_name or item_name or title
        else:
            return None
        normalized = cls._residual_normalize_name(name)
        if not identity_ids and not normalized:
            return None
        return {
            "kind": kind,
            "ids": identity_ids,
            "name": normalized,
            "display": name or title,
            "server": str(context.get("server") or "").strip(),
            "channel": str(context.get("channel") or "").strip(),
        }

    @staticmethod
    def _residual_same_series(
        record: Mapping[str, Any], identity: Mapping[str, Any]
    ) -> bool:
        """先行记录与当前事件是否同剧：服务器/渠道都已知时必须一致
        （多服务器/多库同名剧不串扰；任一侧缺失时不作区分依据）；
        两侧都有稳定 Id 时必须相交（同名不同 Id 视为不同剧）；
        否则以规范化剧名相等为准。"""
        for key in ("server", "channel"):
            recorded = str(record.get(key) or "").strip().casefold()
            current = str(identity.get(key) or "").strip().casefold()
            if recorded and current and recorded != current:
                return False
        recorded_ids = {str(value) for value in record.get("ids") or [] if value}
        current_ids = {str(value) for value in identity.get("ids") or [] if value}
        if recorded_ids and current_ids:
            return bool(recorded_ids & current_ids)
        recorded_name = str(record.get("name") or "")
        current_name = str(identity.get("name") or "")
        return bool(recorded_name and current_name
                    and recorded_name == current_name)

    def _residual_load_records(
        self, now: float
    ) -> Tuple[List[Dict[str, Any]], bool]:
        """读状态并在内存中剔除超窗记录；返回 (记录, 读取是否可靠)。

        读取抛错或格式损坏返回 ([], False)，调用方 fail-open；
        绝不因状态文件损坏吞通知。
        """
        try:
            state = self._residual_state_load()
        except Exception as error:
            self._log_info(
                f"{RESIDUAL_LOG_PREFIX} 状态读取失败，fail-open 照常通知："
                f"{type(error).__name__}: {error}")
            return [], False
        if state is None:
            return [], True
        if not isinstance(state, Mapping) or not isinstance(
                state.get("records"), list):
            self._log_info(
                f"{RESIDUAL_LOG_PREFIX} 状态损坏或格式不符，"
                "fail-open 照常通知")
            return [], False
        records: List[Dict[str, Any]] = []
        for record in state["records"]:
            if not isinstance(record, Mapping):
                continue
            try:
                timestamp = float(record.get("ts"))
            except (TypeError, ValueError):
                continue
            age = now - timestamp
            if age > RESIDUAL_WINDOW_SECONDS or age < -300:
                continue
            records.append(dict(record))
        return records, True

    def _residual_save_records(self, records: List[Dict[str, Any]]) -> bool:
        try:
            self._residual_state_save({"version": 1, "records": records})
            return True
        except Exception as error:
            self._log_info(
                f"{RESIDUAL_LOG_PREFIX} 状态写入失败，fail-open 照常通知："
                f"{type(error).__name__}: {error}")
            return False

    def _residual_delete_gate(
        self, info: Any, context: Mapping[str, Any]
    ) -> bool:
        """残留门入口：整段 load-modify-save 持锁串行，防并发丢失更新。"""
        lock = getattr(self, "_residual_lock", None)
        if lock is None:
            lock = self._residual_lock = threading.Lock()
        with lock:
            return self._residual_delete_gate_locked(info, context)

    def _residual_delete_gate_locked(
        self, info: Any, context: Mapping[str, Any]
    ) -> bool:
        """删除事件残留门：先行季/集删除只记录不拦截；窗口内同剧
        Series 整剧删除抑制（返回 True）并记日志。抑制后消费该条
        记录（同一先行删除只抑制一次，窗口内重新入库再真删整剧
        不被旧记录吞）。任何失败都 fail-open 返回 False。"""
        try:
            identity = self._residual_identity(info, context)
            if identity is None:
                return False
            now = self._residual_now()
            records, load_ok = self._residual_load_records(now)
            if identity["kind"] != "series_whole":
                # 先行记录：状态损坏时以新记录覆盖自愈；写入失败只
                # 记日志，本条通知照常发送（后续空壳可能漏抑制）。
                merged = False
                for record in records:
                    if self._residual_same_series(record, identity):
                        record["ts"] = now
                        record["kind"] = identity["kind"]
                        known = [str(v) for v in record.get("ids") or [] if v]
                        for value in identity["ids"]:
                            if value not in known:
                                known.append(value)
                        record["ids"] = known
                        if identity["name"]:
                            record["name"] = identity["name"]
                        if identity["display"]:
                            record["display"] = identity["display"]
                        for key in ("server", "channel"):
                            if identity[key]:
                                record[key] = identity[key]
                        merged = True
                        break
                if not merged:
                    records.append({
                        "ids": list(identity["ids"]),
                        "name": identity["name"],
                        "display": identity["display"],
                        "server": identity["server"],
                        "channel": identity["channel"],
                        "kind": identity["kind"],
                        "ts": now,
                    })
                records.sort(key=lambda record: float(record.get("ts") or 0))
                self._residual_save_records(records[-RESIDUAL_MAX_RECORDS:])
                try:
                    self._log_debug(
                        f"{RESIDUAL_LOG_PREFIX} 已记录{identity['kind']}删除："
                        f"{identity['display']}")
                except Exception:
                    pass
                return False
            if not load_ok:
                return False
            for index, record in enumerate(records):
                if not self._residual_same_series(record, identity):
                    continue
                age_hours = (now - float(record.get("ts") or now)) / 3600
                remaining = records[:index] + records[index + 1:]
                if not self._residual_save_records(remaining):
                    # 消费写入失败同样 fail-open：宁可多发一条，
                    # 不凭未能落盘的状态吞通知。
                    return False
                self._log_info(
                    f"{RESIDUAL_LOG_PREFIX} 已抑制残留 Series 删除通知："
                    f"{identity['display'] or record.get('display') or ''}"
                    f"（{age_hours:.1f} 小时前删过季/集，判定为 Series "
                    "空壳清理，不重复通知）")
                return True
            return False
        except Exception as error:
            try:
                self._log_info(
                    f"{RESIDUAL_LOG_PREFIX} 残留判定失败，fail-open 照常通知："
                    f"{type(error).__name__}: {error}")
            except Exception:
                pass
            return False

    def _begin_operation(self) -> Optional[int]:
        with self._condition:
            if not self._accepting_events:
                return None
            self._active_operations += 1
            return self._generation

    def _context_is_current(self, context: Mapping[str, Any]) -> bool:
        """拒绝停止或重载前创建的事件；显式测试消息不携带运行代际。"""
        generation = context.get("_generation")
        return generation is None or (
            self._enabled and self._accepting_events and generation == self._generation
        )

    def _finish_operation(self) -> None:
        with self._condition:
            self._active_operations = max(0, self._active_operations - 1)
            self._condition.notify_all()

    @staticmethod
    def _raw_object(info: Any) -> dict:
        raw = getattr(info, "json_object", None)
        return raw if isinstance(raw, dict) else {}

    @classmethod
    def _raw_item(cls, info: Any) -> dict:
        raw = cls._raw_object(info)
        item = raw.get("Item") or raw.get("Metadata") or {}
        return item if isinstance(item, dict) else {}

    @staticmethod
    def _first_text(*values: Any) -> str:
        for value in values:
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""

    @classmethod
    def _auth_details(cls, raw: Mapping[str, Any]) -> str:
        # 仅保留服务器的事件说明，避免将整个认证请求（可能含凭据）发入通知。
        lines = []
        for key in ("Title", "Description", "Message", "ShortOverview", "LongOverview"):
            text = cls._first_text(raw.get(key))
            # Emby 的说明既可能是纯文本，也可能带 HTML 换行和时间尾块。
            text = re.sub(r"<(?:br\b[^>]*|/(?:p|div|tr|li|h[1-6]))\s*>", "\n", text, flags=re.I)
            text = unescape(re.sub(r"<[^>]+>", "", text))
            lines.extend(line.strip() for line in text.splitlines() if line.strip())

        timestamp = (
            r"\d{4}(?:年\d{1,2}月\d{1,2}日(?:星期[一二三四五六日天]|周[一二三四五六日天])?"
            r"|[-/]\d{1,2}[-/]\d{1,2})[T\s]+\d{1,2}:\d{2}"
            r"(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?"
        )
        result = []
        index = 0
        while index < len(lines):
            line = lines[index]
            if (
                re.fullmatch(r"Time\s*[:：]?", line, flags=re.I)
                and index + 1 < len(lines)
                and re.fullmatch(timestamp, lines[index + 1])
            ):
                index += 2
                continue
            index += 1
            if re.fullmatch(r"Time\s*[:：]\s*" + timestamp, line, flags=re.I):
                continue
            address_line = re.sub(
                r"^(?:IP(?:地址)?|RemoteEndPoint|Remote IP|来源IP|远程地址)\s*[:：]\s*",
                "", line, flags=re.I,
            )
            if cls._parse_ip_endpoint(address_line):
                continue
            if line not in result:
                result.append(line)
        return "\n".join(result)

    @staticmethod
    def _parse_ip_endpoint(value: str) -> str:
        """只接受完整的 IP 或 IP:端口，供文本提取及详情去重共用。"""
        value = value.strip()
        if value.startswith("["):
            match = re.fullmatch(r"\[([^\]]+)\](?::(\d+))?", value)
            if not match or (match.group(2) is not None and int(match.group(2)) > 65535):
                return ""
            value = match.group(1)
        elif value.count(":") == 1 and "." in value:
            address, port = value.rsplit(":", 1)
            if not port.isdigit() or not 0 <= int(port) <= 65535:
                return ""
            value = address
        try:
            return str(ipaddress.ip_address(value))
        except ValueError:
            return ""

    @classmethod
    def _auth_text_identity(cls, raw: Mapping[str, Any]) -> Tuple[str, str]:
        """Emby 登录失败可能只提供本地化标题和包含 IP 的说明。"""
        username = ""
        patterns = (
            r"^.+?\s*上来自\s*(?P<user>.+?)\s*的登录尝试失败[。.!！]?$",
            r"^Failed login attempt from\s+(?P<user>.+?)\s+on\s+.+?[.!]?$",
            r"^Authentication failed for\s+(?P<user>.+?)(?:\s+on\s+.+?)?[.!]?$",
        )
        for key in ("Title", "ShortOverview", "Message"):
            text = cls._first_text(raw.get(key))
            for pattern in patterns:
                match = re.fullmatch(pattern, text, flags=re.IGNORECASE)
                if match:
                    username = match.group("user").strip()
                    break
            if username:
                break

        # 说明中的地址优先于标题；只接受标准库能验证的 IP，不猜测设备或客户端。
        for key in ("Description", "LongOverview", "Message", "ShortOverview", "Title"):
            text = cls._first_text(raw.get(key))
            candidates = re.findall(
                r"(?<![\w.])[\da-fA-F:.]+(?:%[\w.-]+)?(?![\w.])", text,
            )
            for candidate in candidates:
                address = cls._parse_ip_endpoint(candidate)
                if address:
                    return username, address
        return username, ""

    @staticmethod
    def _description_season_episode(raw: Mapping[str, Any]) -> str:
        """解析 Emby 入库/删除 Description 首行的季集摘要，失败返回空串。

        形如 ``S02 E16``、``S01 E13-E25``、
        ``S01 E01-E19, E21-E23, E25-E26, E28-E40``；跨季聚合时各季
        用斜杠分隔，如
        ``S01 E01-E22 / S02 E01-E22 / S04 E01, E03-E22``（2026-12-20
        诊断日志实锤）。严格锚定整行，规范化为 ``S02E16`` /
        ``S01E13-E25``，多段保留原分隔符（逗号或斜杠）以保留季分组，
        不展开逐集。Description 是本地化文本，格式对不上时保持为空，
        不抛错。
        """
        description = raw.get("Description")
        if not isinstance(description, str):
            return ""
        line = ""
        for candidate in description.splitlines():
            if candidate.strip():
                line = candidate.strip()
                break
        if not line:
            return ""
        segment = r"(?:[Ss](\d{1,3})\s*)?[Ee](\d{1,4})(?:\s*[-~]\s*[Ee]?(\d{1,4}))?"
        if not re.fullmatch(segment + r"(?:\s*[,/]\s*" + segment + r")*", line):
            return ""
        # 逐段连同其前置分隔符一起取，输出时原样保留逗号/斜杠分组。
        token = r"\s*(?:([,/])\s*)?" + segment
        parts: List[str] = []
        separators: List[str] = []
        for separator, season, episode, episode_end in re.findall(token, line):
            part = f"S{int(season):02d}E{int(episode):02d}" if season else f"E{int(episode):02d}"
            if episode_end:
                part += f"-E{int(episode_end):02d}"
            parts.append(part)
            separators.append(separator)
        # 首段必须带季号，否则不是季集摘要（如只有 E16 的残缺文本）。
        if not parts or not parts[0].startswith("S"):
            return ""
        result = parts[0]
        for separator, part in zip(separators[1:], parts[1:]):
            result += (" / " if separator == "/" else ", ") + part
        return result

    @staticmethod
    def _added_item_count(raw: Mapping[str, Any]) -> Optional[int]:
        """解析 Emby 入库 Title 里的新增项数，失败返回 None。"""
        title = raw.get("Title")
        if not isinstance(title, str):
            return None
        match = re.search(r"(?:已)?添加了\s*(\d{1,6})\s*项", title)
        if not match:
            match = re.search(r"added\s+(\d{1,6})\s+items?\b", title, flags=re.IGNORECASE)
        if not match:
            return None
        count = int(match.group(1))
        return count if count > 0 else None

    @staticmethod
    def _deleted_item_count(raw: Mapping[str, Any]) -> Optional[int]:
        """解析 Emby 删除 Title 里的删除项数，失败返回 None。

        部分移除的真实措辞（2026-12-20 诊断日志实锤）为
        「Z4Pro 上已移除了 越狱 中的 55 项」；另保留与入库镜像推断的
        「已删除了 N 项」/ ``removed N items`` 兼容。整剧删除 Title
        「已删除了 Z4Pro 中的 越狱」无项数，解析不到回落原标题。
        """
        title = raw.get("Title")
        if not isinstance(title, str):
            return None
        match = re.search(r"已移除了.+中的\s*(\d{1,6})\s*项", title)
        if not match:
            match = re.search(r"(?:已)?删除了\s*(\d{1,6})\s*项", title)
        if not match:
            match = re.search(
                r"(?:removed|deleted)\s+(\d{1,6})\s+items?\b", title, flags=re.IGNORECASE
            )
        if not match:
            return None
        count = int(match.group(1))
        return count if count > 0 else None

    @staticmethod
    def _is_whole_series_deleted(
        info: Any,
        item: Mapping[str, Any],
        raw: Mapping[str, Any],
        season_episode: str,
        item_count: Optional[int],
    ) -> bool:
        """保守判定整剧删除：整剧措辞、无数量、无季集、Series 类。

        整剧删除真实 Title（2026-12-20 诊断日志实锤）为
        「已删除了 Z4Pro 中的 越狱」，Description 首行是简介，
        payload 无季集无数量。部分移除措辞「已移除了…中的 N 项」
        带数量、季集摘要，天然不命中。电影同措辞（Item=Movie）
        不得误判为整剧；判定不了回落原标题，不抛错。
        """
        if season_episode or item_count is not None:
            return False
        title = raw.get("Title")
        if not isinstance(title, str):
            return False
        if not re.fullmatch(r"已删除了\s*.+?\s*中的\s*.+", title.strip()):
            return False
        item_type = str(item.get("Type") or "").strip().lower()
        if item_type in {"movie", "episode", "season"}:
            return False
        if item_type in {"series", "show"}:
            return True
        # Item 类型缺失时，宿主判定为剧集且无季集字段才算整剧。
        if str(getattr(info, "item_type", "") or "").upper() not in {"TV", "SHOW"}:
            return False
        if getattr(info, "season_id", None) is not None or (
            getattr(info, "episode_id", None) is not None
        ):
            return False
        return all(
            item.get(key) in (None, "")
            for key in ("ParentIndexNumber", "parentIndex", "IndexNumber", "index")
        )

    @classmethod
    def _base_context(cls, info: Any, action: str) -> Dict[str, Any]:
        raw = cls._raw_object(info)
        item = cls._raw_item(info)
        user = raw.get("User") if isinstance(raw.get("User"), dict) else {}
        session = raw.get("Session") if isinstance(raw.get("Session"), dict) else {}
        auth = raw.get("AuthenticationInfo") if isinstance(raw.get("AuthenticationInfo"), dict) else {}
        text_user, text_ip = cls._auth_text_identity(raw) if action == "auth_failed" else ("", "")
        title = (
            item.get("SeriesName") or item.get("grandparentTitle") or raw.get("SeriesName")
            or item.get("Name") or item.get("title") or raw.get("Name")
            or getattr(info, "item_name", None) or "未知媒体"
        )
        year = item.get("ProductionYear") or raw.get("Year") or item.get("year") or ""
        season = item.get("ParentIndexNumber", item.get("parentIndex"))
        episode = item.get("IndexNumber", item.get("index"))
        season = season if season is not None else getattr(info, "season_id", None)
        episode = episode if episode is not None else getattr(info, "episode_id", None)
        season_episode = ""
        if season is not None and episode is not None:
            try:
                season_episode = f"S{int(season):02d}E{int(episode):02d}"
            except (TypeError, ValueError):
                season_episode = f"S{season}E{episode}"
            episode_name = item.get("Name") or item.get("title") or raw.get("Name")
            if episode_name and str(episode_name) not in str(title):
                season_episode += f" - {episode_name}"
        if not season_episode and action in {"library_added", "library_deleted"}:
            # Emby library.new/library.deleted 聚合后 Item 是整部剧（Series 级），
            # 无季集字段；季集只写在 payload 顶层 Description 首行，解析兜底。
            # 严格整行锚定，格式对不上（如整剧删除首行是简介）保持为空。
            season_episode = cls._description_season_episode(raw)
        if action == "library_added":
            item_count = cls._added_item_count(raw)
        elif action == "library_deleted":
            item_count = cls._deleted_item_count(raw)
        else:
            item_count = None
        client = cls._first_text(
            getattr(info, "client", None), raw.get("ClientName"), raw.get("Client"),
            raw.get("App"), raw.get("AppName"), session.get("Client"),
            session.get("ClientName"), auth.get("Client"), auth.get("App"),
        )
        device_name = cls._first_text(
            getattr(info, "device_name", None), raw.get("DeviceName"),
            session.get("DeviceName"), auth.get("DeviceName"),
        )
        percentage = getattr(info, "percentage", None)
        progress = ""
        if percentage is not None:
            try:
                progress = f"{float(percentage):.2f}".rstrip("0").rstrip(".") + "%"
            except (TypeError, ValueError):
                progress = str(percentage)
        raw_server = raw.get("Server")
        raw_server_name = raw_server.get("Name", "") if isinstance(raw_server, dict) else ""
        image = cls._first_text(getattr(info, "image_url", None))
        if action == "library_deleted" and image:
            # Item 图片接口在删除后失效，交给 TMDB 补图或默认图处理。
            path = urlsplit(image).path.lower()
            if ("/items/" in path and "/images/" in path) or (
                "/library/metadata/" in path and "/thumb" in path
            ):
                image = ""
        return {
            "_action": action,
            "channel": getattr(info, "channel", ""),
            "server": getattr(info, "server_name", "") or raw.get("ServerName") or raw_server_name,
            "title": title,
            "display_name": f"{title} ({year})" if year and str(year) not in str(title) else title,
            "year": year,
            "time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime()),
            "library": "",
            "season_episode": season_episode,
            "rating": "",
            "region": "",
            "actors": "",
            "overview": getattr(info, "overview", "") or raw.get("Overview") or item.get("Overview") or "",
            "user": cls._first_text(
                getattr(info, "user_name", None), raw.get("NotificationUsername"),
                raw.get("Username"), raw.get("UserName"), user.get("Name"),
                user.get("Username"), user.get("UserName"), auth.get("UserName"),
                auth.get("Username"), session.get("UserName"), session.get("Username"),
                text_user,
            ),
            "device": " · ".join(
                value for value in (str(device_name).strip(), str(client).strip()) if value
            ),
            "client": client,
            "ip": cls._first_text(
                getattr(info, "ip", None), raw.get("RemoteEndPoint"),
                raw.get("RemoteEndpoint"), raw.get("DeviceIP"), raw.get("DeviceIp"),
                raw.get("IpAddress"), raw.get("IPAddress"),
                session.get("RemoteEndPoint"), session.get("RemoteEndpoint"),
                auth.get("RemoteEndPoint"), auth.get("RemoteEndpoint"),
                text_ip,
            ),
            "event_details": cls._auth_details(raw) if action == "auth_failed" else "",
            "progress": progress,
            # Emby 聚合入库/删除一条事件可含多项，真实项数在 Title 里；
            # 入库解析不到按 1 项计、聚合时求和；删除解析不到 file_count
            # 留空，标题回落「已删除」。
            "_added_count": item_count or 1,
            "file_count": (
                str(item_count) if item_count else ""
            ) if action == "library_deleted" else str(item_count or 1),
            "_whole_series_deleted": (
                action == "library_deleted"
                and cls._is_whole_series_deleted(
                    info, item, raw, season_episode, item_count)
            ),
            "tmdb_url": "",
            "media_source": "",
            "media_id": "",
            "_image": image or None,
            "_link": None,
        }

    def _dedupe_key(self, info: Any, action: str, context: Mapping[str, Any]) -> str:
        raw = self._raw_object(info)
        raw_session = raw.get("Session")
        raw_session_id = raw_session.get("Id") if isinstance(raw_session, dict) else None
        session = getattr(info, "session_id", None) or raw_session_id
        item_id = getattr(info, "item_id", None)
        if item_id in (None, "") and action in {"library_added", "library_deleted"}:
            # Emby 聚合入库/删除的 Item 是 Series 级，宿主 item_id 为空；
            # 并入 Item 自身 Id 等稳定标识，避免所有剧集共用同一去重键。
            item = self._raw_item(info)
            item_id = (
                item.get("Id") or item.get("SeriesId")
                or item.get("grandparentRatingKey") or item.get("ratingKey")
            )
        parts = [
            context.get("server"), context.get("channel"), action,
            item_id,
        ]
        if action.startswith("playback_"):
            parts.extend([session, context.get("user"), context.get("client"), context.get("device")])
        elif action in {"library_added", "library_deleted"}:
            # 同剧不同集/不同批次不互相去重，完全相同的重复 webhook 仍命中。
            parts.append(context.get("season_episode"))
        elif action in {"auth_success", "auth_failed"}:
            parts.extend([
                context.get("user"), context.get("ip"),
                context.get("client"), context.get("device"), session,
            ])
        return "|".join(str(part or "") for part in parts)

    def _is_duplicate(self, info: Any, action: str, context: Mapping[str, Any]) -> bool:
        ttl = self._dedupe_playback if action.startswith("playback_") else self._dedupe_library
        if ttl <= 0:
            return False
        key = self._dedupe_key(info, action, context)
        now = time.monotonic()
        with self._condition:
            if not self._context_is_current(context):
                return True
            expired = [item for item, expiry in self._dedupe_cache.items() if expiry <= now]
            for item in expired:
                self._dedupe_cache.pop(item, None)
            if self._dedupe_cache.get(key, 0) > now:
                return True
            self._dedupe_cache[key] = now + ttl
        return False

    def _should_aggregate(self, info: Any, action: str) -> bool:
        return bool(
            self._aggregate_enabled
            and action == "library_added"
            and str(getattr(info, "item_type", "")) in {"TV", "SHOW"}
        )

    def _aggregate_key(self, info: Any, context: Mapping[str, Any]) -> str:
        item = self._raw_item(info)
        series_id = item.get("SeriesId") or item.get("grandparentRatingKey")
        identity = series_id or context.get("media_id") or item.get("SeriesName") or context.get("title")
        return "|".join(str(value or "") for value in (
            context.get("server"), context.get("channel"), context.get("media_source"), identity,
        ))

    def _queue_aggregate(self, info: Any, context: Dict[str, Any]) -> None:
        key = self._aggregate_key(info, context)
        with self._condition:
            if not self._accepting_events or not self._context_is_current(context):
                return
            self._owned_timers = {timer for timer in self._owned_timers if timer.is_alive()}
            self._pending_messages.setdefault(key, []).append(dict(context))
            previous = self._aggregate_timers.get(key)
            if previous:
                previous.cancel()
            timer = threading.Timer(self._aggregate_time, self._aggregate_timer_callback, [key, self._generation])
            timer.daemon = True
            self._aggregate_timers[key] = timer
            self._owned_timers.add(timer)
            timer.start()

    def _aggregate_timer_callback(self, key: str, generation: int) -> None:
        timer = threading.current_thread()
        try:
            with self._condition:
                if not self._accepting_events or self._aggregate_timers.get(key) is not timer:
                    return
            self._flush_aggregate(key, expected_generation=generation, expected_timer=timer)
        finally:
            with self._condition:
                if self._aggregate_timers.get(key) is timer:
                    self._aggregate_timers.pop(key, None)
                self._condition.notify_all()

    def _flush_aggregate(
        self, key: str, *, expected_generation: Optional[int] = None,
        expected_timer: Optional[threading.Timer] = None, allow_stopped: bool = False
    ) -> None:
        with self._condition:
            if expected_generation is not None and expected_generation != self._generation:
                return
            if expected_timer is not None and self._aggregate_timers.get(key) is not expected_timer:
                return
            messages = self._pending_messages.pop(key, [])
            if not messages:
                return
            context = dict(messages[0])
            episodes = []
            for message in messages:
                value = str(message.get("season_episode") or "").strip()
                if value and value not in episodes:
                    episodes.append(value)
            context["season_episode"] = "、".join(episodes)
            # Emby 聚合后一条事件可含多项，按各条真实项数求和，
            # 解析不到项数的按 1 计。
            total = 0
            for message in messages:
                try:
                    count = int(message.get("_added_count") or 1)
                except (TypeError, ValueError):
                    count = 1
                total += count if count > 0 else 1
            context["_added_count"] = total
            context["file_count"] = str(total)
            self._send_context("library_added", context, allow_stopped=allow_stopped)

    def _send_context(self, action: str, context: Dict[str, Any], *, allow_stopped: bool = False) -> None:
        with self._condition:
            if not allow_stopped and not self._context_is_current(context):
                return
            renderer = self._renderer
        title, body = renderer.render(action, context)
        # 登录和测试通知不属于媒体卡片，不附带 TMDB 跳转。
        if action in {"auth_success", "auth_failed", "test"}:
            context["_link"] = None
        else:
            # MoviePilot 的 link 会让整张消息卡片可点击；优先跳转 TMDB。
            context["_link"] = context.get("tmdb_url") or context.get("_link")
        with self._condition:
            if not allow_stopped and not self._context_is_current(context):
                return
            # 校验和提交在同一临界区，停止不能插入两者之间。
            self.post_message(
                mtype=self._route_type_for(action),
                title=title,
                text=body,
                image=str(context.get("_image") or "").strip() or DEFAULT_NOTIFICATION_IMAGE,
                link=context.get("_link"),
            )

    def _send_template_test(self, action: str) -> None:
        """使用稳定的示例字段测试指定通知排版。"""
        if action not in ACTION_LABELS:
            action = "library_added"
        sample = {
            "channel": "emby", "server": "家庭媒体库", "title": "示例影片",
            "display_name": "示例影片 (2026)", "year": "2026",
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "season_episode": "S01E02 - 示例集",
            "rating": "8.6/10", "region": "中国大陆", "actors": "演员甲、演员乙",
            "overview": "这是一段用于检查自定义通知排版的示例简介。", "user": "测试用户",
            "device": "MoviePilot 测试设备 · Emby", "client": "Emby",
            "ip": "192.0.2.1 中国 上海",
            "progress": "36%", "tmdb_url": "https://www.themoviedb.org/movie/1",
            "media_source": "themoviedb", "media_id": "1", "file_count": "3",
            "library": "电影库",
            "event_details": "测试用户登录失败，请核对账号信息。" if action == "auth_failed" else "",
            "_image": (
                "https://image.tmdb.org/t/p/w500/1E5baAaEse26fej7uHcjOgEE2t2.jpg"
                if action not in {"auth_success", "auth_failed", "test"} else None
            ),
            "_link": None,
        }
        self._send_context(action, sample)

    def _quiesce(self, flush: Optional[bool] = None) -> bool:
        if not hasattr(self, "_condition"):
            return True
        should_flush = self._flush_on_stop if flush is None and hasattr(self, "_flush_on_stop") else bool(flush)
        deadline = time.monotonic() + self.SHUTDOWN_TIMEOUT
        with self._condition:
            self._accepting_events = False
            self._generation += 1
            timers = set(self._owned_timers) | set(self._aggregate_timers.values())
            if getattr(self, "_wash_timer", None) is not None:
                timers.add(self._wash_timer)
            pending_keys = list(self._pending_messages)
            for timer in timers:
                timer.cancel()
        for timer in timers:
            if timer is threading.current_thread():
                continue
            try:
                timer.join(timeout=max(0.0, deadline - time.monotonic()))
            except RuntimeError:
                pass
        if should_flush:
            for key in pending_keys:
                self._flush_aggregate(key, allow_stopped=True)
        with self._condition:
            while self._active_operations:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._condition.wait(remaining)
            alive = {timer for timer in timers if timer.is_alive()}
            self._aggregate_timers.clear()
            self._pending_messages.clear()
            self._dedupe_cache.clear()
            if alive or self._active_operations:
                self._owned_timers = alive
                return False
            self._owned_timers.clear()
        return True

    def close(self) -> bool:
        return self._quiesce()

    def stop_service(self) -> bool:
        return self._quiesce()

    # 通知场景分流：配置 route_types 存宿主 MessageType 的值字符串，
    # core 不 import 宿主枚举，合法值与枚举解析由适配入口注入。
    def _default_route_value(self) -> str:
        notification_type = getattr(self, "_notification_type", None)
        return str(getattr(notification_type, "value", notification_type) or "")

    def _mtype_options(self) -> List[Dict[str, str]]:
        """可选通知场景（值+中文名）；适配入口以宿主枚举为准覆盖。"""
        default = self._default_route_value()
        return [{"title": default, "value": default}] if default else []

    def _resolve_notification_type(self, value: str) -> Any:
        """场景值字符串转宿主枚举；适配入口覆盖，无法解析返回 None。"""
        if value and value == self._default_route_value():
            return getattr(self, "_notification_type", None)
        return None

    def _normalize_route_types(self, raw: Any) -> Dict[str, str]:
        """校验 route_types 配置；未知 action/非法场景值丢弃并记日志。

        旧配置无此键时返回空表，全部 action 回落默认场景，行为不变。
        """
        if raw is None:
            return {}
        if not isinstance(raw, Mapping):
            self._log_route_warning(f"route_types 配置不是对象，已忽略：{type(raw).__name__}")
            return {}
        valid_values = {
            str(option.get("value") or "")
            for option in self._mtype_options()
            if isinstance(option, Mapping)
        }
        routes: Dict[str, str] = {}
        for action, value in raw.items():
            if action not in ACTION_LABELS:
                self._log_route_warning(f"route_types 含未知事件 {action!r}，已忽略")
                continue
            text = str(value or "").strip()
            if not text:
                continue
            if valid_values and text not in valid_values:
                self._log_route_warning(
                    f"route_types[{action}] 场景 {text!r} 不合法，已回落默认场景")
                continue
            routes[str(action)] = text
        return routes

    def _log_route_warning(self, message: str) -> None:
        try:
            self._log_debug(message)
        except Exception:
            pass

    def _route_type_for(self, action: str) -> Any:
        """按 action 查表选通知场景；未配置或解析失败回落默认场景。"""
        value = (getattr(self, "_route_types", None) or {}).get(action)
        if value:
            resolved = self._resolve_notification_type(str(value))
            if resolved is not None:
                return resolved
        return getattr(self, "_notification_type", None)

    # 洗版对账：wash_notify_enabled 开启后 candidate 汇总发一条通知；
    # 3.1.21 起 [wash-reconcile] 日志跟随同一开关（关则全静默），
    # 对账本身照常运行维护快照，重开通知不因快照过期爆发 candidate。
    def _wash_log(self, message: str) -> None:
        if getattr(self, "_wash_notify_enabled", False):
            self._log_info(message)

    def _schedule_wash_reconcile(self, delay_seconds: float) -> None:
        with self._condition:
            if not (self._enabled and self._wash_enabled and self._accepting_events):
                return
            generation = self._generation
            timer = threading.Timer(
                max(1.0, delay_seconds), self._wash_timer_callback, [generation])
            timer.daemon = True
            self._wash_timer = timer
            self._owned_timers.add(timer)
        timer.start()

    def _wash_timer_callback(self, generation: int) -> None:
        timer = threading.current_thread()
        try:
            with self._condition:
                if generation != self._generation or not self._accepting_events:
                    return
                if self._wash_running:
                    return
                self._wash_running = True
            try:
                self._run_wash_reconcile(generation)
            except Exception as error:  # 单轮失败只记日志，不崩插件不重试
                self._wash_log(f"{WASH_LOG_PREFIX} 对账失败：{type(error).__name__}: {error}")
            finally:
                with self._condition:
                    self._wash_running = False
            self._schedule_wash_reconcile(self._wash_interval_minutes * 60)
        finally:
            with self._condition:
                self._owned_timers.discard(timer)  # type: ignore[arg-type]

    def _wash_alive(self, generation: int) -> bool:
        with self._condition:
            return generation == self._generation and self._accepting_events

    def _run_wash_reconcile(self, generation: int) -> None:
        servers = self._wash_servers()
        if not servers:
            self._wash_log(f"{WASH_LOG_PREFIX} 无可用 Emby 服务器，跳过本轮")
            return
        state = self._wash_state_load()
        if not isinstance(state, dict) or not isinstance(state.get("servers"), dict):
            if state is not None:
                self._wash_log(f"{WASH_LOG_PREFIX} 快照损坏或格式不符，重建基线")
            state = {"version": WASH_STATE_VERSION, "servers": {}}
        elif int(state.get("version") or 1) < WASH_STATE_VERSION:
            # 旧快照无第二键，增量无法匹配洗版新 Id，重建基线补齐。
            self._wash_log(f"{WASH_LOG_PREFIX} 快照版本升级，重建基线补第二键")
            state = {"version": WASH_STATE_VERSION, "servers": {}}
        changed = False
        for server_name in servers:
            if not self._wash_alive(generation):
                return
            server_state = state["servers"].get(server_name)
            try:
                if not isinstance(server_state, dict) or not isinstance(
                        server_state.get("items"), dict):
                    server_state = self._wash_build_baseline(server_name, generation)
                    if server_state is None:
                        continue
                else:
                    server_state = self._wash_incremental(
                        server_name, server_state, generation)
                    if server_state is None:
                        continue
            except Exception as error:
                self._wash_log(
                    f"{WASH_LOG_PREFIX} server={server_name} 对账失败："
                    f"{type(error).__name__}: {error}")
                continue
            state["servers"][server_name] = server_state
            changed = True
        if changed:
            self._wash_state_save(state)

    def _wash_fetch_all(self, server_name: str, since_iso: Optional[str],
                        generation: int) -> Optional[List[Dict[str, Any]]]:
        """分页拉取条目；中途停机返回 None。"""
        items: List[Dict[str, Any]] = []
        start = 0
        while True:
            if not self._wash_alive(generation):
                return None
            total, page = self._wash_fetch_items(
                server_name, since_iso, start, WASH_PAGE_SIZE)
            items.extend(page)
            start += len(page)
            if not page or start >= total:
                return items

    @staticmethod
    def _wash_field_coverage(items: List[Dict[str, Any]]) -> Tuple[float, float]:
        if not items:
            return 0.0, 0.0
        with_path = sum(1 for item in items
                        if item.get("Path") or (item.get("MediaSources") or [{}])[0].get("Path")
                        if isinstance(item, Mapping))
        with_size = sum(1 for item in items
                        if (item.get("MediaSources") or [{}])[0].get("Size")
                        if isinstance(item, Mapping))
        return with_path / len(items), with_size / len(items)

    def _wash_build_baseline(self, server_name: str,
                             generation: int) -> Optional[Dict[str, Any]]:
        started = time.monotonic()
        run_start = datetime.now(timezone.utc)
        items = self._wash_fetch_all(server_name, None, generation)
        if items is None:
            return None
        path_cov, size_cov = self._wash_field_coverage(items)
        if items and (path_cov < 0.5 or size_cov < 0.5):
            # 字段不足以区分洗版与刷新时拒绝假对账，不保存基线。
            self._wash_log(
                f"{WASH_LOG_PREFIX} server={server_name} 基线中止：字段覆盖不足 "
                f"path={path_cov:.2f} size={size_cov:.2f} items={len(items)}")
            return None
        snapshot: Dict[str, Dict[str, Any]] = {}
        max_modified = ""
        for item in items:
            item_id = str(item.get("Id") or "")
            if not item_id:
                continue
            entry = wash_snapshot_entry(item)
            snapshot[item_id] = entry
            max_modified = max(max_modified, entry["d"])
        watermark = max_modified or run_start.strftime("%Y-%m-%dT%H:%M:%S.000Z")
        self._wash_log(
            f"{WASH_LOG_PREFIX} server={server_name} 基线建立 items={len(snapshot)} "
            f"path_cov={path_cov:.2f} size_cov={size_cov:.2f} "
            f"elapsed={time.monotonic() - started:.1f}s watermark={watermark}")
        return {"items": snapshot, "watermark": watermark,
                "baseline_at": run_start.isoformat()}

    def _wash_incremental(self, server_name: str, server_state: Dict[str, Any],
                          generation: int) -> Optional[Dict[str, Any]]:
        started = time.monotonic()
        run_start = datetime.now(timezone.utc)
        snapshot: Dict[str, Dict[str, Any]] = server_state["items"]
        watermark = str(server_state.get("watermark") or "")
        since_iso = None
        if watermark:
            try:
                parsed = datetime.fromisoformat(watermark.replace("Z", "+00:00"))
                since_iso = (parsed - timedelta(seconds=WASH_OVERLAP_SECONDS)).strftime(
                    "%Y-%m-%dT%H:%M:%S.000Z")
            except ValueError:
                since_iso = watermark
        items = self._wash_fetch_all(server_name, since_iso, generation)
        if items is None:
            return None
        counts = {"candidate": 0, "noise": 0, "new": 0, "unchanged": 0}
        candidate_lines: List[str] = []
        candidate_details: List[Dict[str, Any]] = []
        noise_lines: List[str] = []
        max_modified = watermark
        # superseded 宽限期满剪除，防快照无限增长与远期重加误判。
        grace_cutoff = run_start - timedelta(
            seconds=WASH_SUPERSEDED_GRACE_SECONDS)
        for stale_id in [item_id for item_id, entry in snapshot.items()
                         if entry.get("x")]:
            try:
                marked = datetime.fromisoformat(
                    str(snapshot[stale_id]["x"]).replace("Z", "+00:00"))
            except ValueError:
                marked = None
            if marked is None or marked < grace_cutoff:
                del snapshot[stale_id]
        index = wash_key_index(snapshot)
        for item in items:
            item_id = str(item.get("Id") or "")
            if not item_id:
                continue
            entry = wash_snapshot_entry(item)
            old = snapshot.get(item_id)
            replaced_id = None
            if old is None:
                kind, changes, replaced_id = wash_classify_by_key(
                    snapshot, index, item_id, entry)
                old = snapshot.get(replaced_id) if replaced_id else None
            else:
                kind, changes = wash_classify(old, entry)
                # 同名大小清零：保留上次非零大小待定，不立即更新，
                # 恢复后与保留值比对（不同 candidate/相同 noise）。
                if (entry["s"] == 0 and int(old.get("s") or 0) > 0
                        and entry["f"] == str(old.get("f") or "")):
                    entry = dict(entry)
                    entry["s"] = int(old["s"])
                    entry["pz"] = 1
            counts[kind] += 1
            if kind == "candidate":
                candidate_details.append({
                    "label": entry['label'],
                    "old_file": (old or {}).get('f') or '',
                    "new_file": entry['f'],
                    "old_size": int((old or {}).get('s') or 0),
                    "new_size": entry['s'],
                })
            if kind == "candidate" and len(candidate_lines) < WASH_CANDIDATE_LOG_LIMIT:
                candidate_lines.append(
                    f"{WASH_LOG_PREFIX} candidate server={server_name} "
                    f"label={entry['label']} changes={','.join(changes)} "
                    f"size={int((old or {}).get('s') or 0)}->{entry['s']} "
                    f"file={(old or {}).get('f') or ''}->{entry['f']}"
                    + (" via=key" if replaced_id else ""))
            if kind == "noise" and len(noise_lines) < WASH_CANDIDATE_LOG_LIMIT:
                noise_lines.append(
                    f"{WASH_LOG_PREFIX} noise server={server_name} "
                    f"label={entry['label']} "
                    f"size={int((old or {}).get('s') or 0)}->{entry['s']} "
                    f"file={(old or {}).get('f') or ''}->{entry['f']}")
            if replaced_id and replaced_id in snapshot:
                snapshot[replaced_id] = dict(snapshot[replaced_id])
                snapshot[replaced_id]["x"] = run_start.isoformat()
            snapshot[item_id] = entry
            if entry.get("k"):
                bucket = index.setdefault(entry["k"], [])
                if item_id not in bucket:
                    bucket.append(item_id)
            max_modified = max(max_modified, entry["d"])
        # 增量模式不判删除：快照中未再出现的条目保留，靠现有删除事件；
        # 洗版新 Id 靠第二键匹配旧集键判 candidate，旧条目 superseded
        # 保留 48 小时宽限后剪除。
        new_watermark = max(
            max_modified, run_start.strftime("%Y-%m-%dT%H:%M:%S.000Z")) \
            if items else run_start.strftime("%Y-%m-%dT%H:%M:%S.000Z")
        for line in candidate_lines:
            self._wash_log(line)
        for line in noise_lines:
            self._wash_log(line)
        if counts["noise"] > len(noise_lines):
            self._wash_log(
                f"{WASH_LOG_PREFIX} noise 明细已截断 "
                f"shown={len(noise_lines)} total={counts['noise']}")
        if counts["candidate"] > len(candidate_lines):
            self._wash_log(
                f"{WASH_LOG_PREFIX} candidate 明细已截断 "
                f"shown={len(candidate_lines)} total={counts['candidate']}")
        self._wash_log(
            f"{WASH_LOG_PREFIX} server={server_name} 汇总 "
            f"candidate={counts['candidate']} noise={counts['noise']} "
            f"new={counts['new']} unchanged={counts['unchanged']} "
            f"fetched={len(items)} snapshot={len(snapshot)} "
            f"elapsed={time.monotonic() - started:.1f}s watermark={new_watermark}")
        if candidate_details:
            self._send_wash_summary(server_name, candidate_details, generation)
        server_state["watermark"] = new_watermark
        server_state["updated_at"] = run_start.isoformat()
        return server_state

    @staticmethod
    def _wash_human_size(size: int) -> str:
        value = float(size or 0)
        for unit in ("B", "KB", "MB", "GB", "TB"):
            if value < 1024 or unit == "TB":
                return f"{value:.0f} {unit}" if unit == "B" else f"{value:.2f} {unit}"
            value /= 1024
        return f"{value:.2f} TB"

    def _send_wash_summary(self, server_name: str,
                           details: List[Dict[str, Any]],
                           generation: int) -> None:
        """洗版汇总通知：每服务器每轮一条，场景沿用入库分流。

        开关默认关；发送失败只记日志不崩对账、不重试（快照已更新，
        同一 candidate 下一轮 overlap 重抓判 unchanged/noise 不重发）。
        """
        if not (getattr(self, "_enabled", False)
                and getattr(self, "_wash_notify_enabled", False)
                and self._wash_alive(generation)):
            return
        lines = []
        for detail in details[:WASH_NOTIFY_DETAIL_LIMIT]:
            old_file, new_file = detail["old_file"], detail["new_file"]
            file_part = (f"{old_file} → {new_file}" if old_file and old_file != new_file
                         else new_file)
            lines.append(
                f"• {detail['label']}\n  {file_part}\n"
                f"  {self._wash_human_size(detail['old_size'])} → "
                f"{self._wash_human_size(detail['new_size'])}")
        if len(details) > WASH_NOTIFY_DETAIL_LIMIT:
            lines.append(
                f"…另有 {len(details) - WASH_NOTIFY_DETAIL_LIMIT} 项未列出"
                f"（共 {len(details)} 项）")
        try:
            self.post_message(
                mtype=self._route_type_for("library_added"),
                title=f"🔄 洗版汇总（{len(details)} 项）",
                text="\n".join(lines),
                image=DEFAULT_NOTIFICATION_IMAGE,
            )
            self._wash_log(
                f"{WASH_LOG_PREFIX} 洗版汇总通知已发送 server={server_name} "
                f"items={len(details)}")
        except Exception as error:
            self._wash_log(
                f"{WASH_LOG_PREFIX} 洗版汇总通知发送失败 server={server_name} "
                f"items={len(details)}：{type(error).__name__}: {error}")

    # 以下方法由 V2/V3 适配入口实现。
    def _wash_servers(self) -> List[str]:
        return []

    def _wash_fetch_items(self, server_name: str, since_iso: Optional[str],
                          start: int, limit: int) -> Tuple[int, List[Dict[str, Any]]]:
        raise NotImplementedError

    def _wash_state_load(self) -> Optional[Dict[str, Any]]:
        return getattr(self, "_wash_memory_state", None)

    def _wash_state_save(self, state: Dict[str, Any]) -> None:
        self._wash_memory_state = state

    def _residual_state_load(self) -> Optional[Dict[str, Any]]:
        return getattr(self, "_residual_memory_state", None)

    def _residual_state_save(self, state: Dict[str, Any]) -> None:
        self._residual_memory_state = state

    def _server_options(self) -> List[Dict[str, str]]:
        raise NotImplementedError

    def _discover_libraries(self) -> List[Dict[str, Any]]:
        return []

    def _service_allowed(self, info: Any) -> bool:
        raise NotImplementedError

    def _enrich_context(self, info: Any, context: Dict[str, Any]) -> None:
        raise NotImplementedError

    def _log_debug(self, message: str) -> None:
        raise NotImplementedError

    def _log_error(self, message: str) -> None:
        raise NotImplementedError

    def _log_info(self, message: str) -> None:
        # 宿主适配未提供 info 日志时回落 debug；连 debug 也缺失则静默，
        # 诊断日志缺失不能影响通知主流程。
        try:
            self._log_debug(message)
        except Exception:
            pass
