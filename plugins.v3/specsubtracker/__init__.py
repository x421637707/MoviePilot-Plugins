"""特效字幕记录：监听 DownloadAdded，记录特效字幕下载映射。

种子副标题/标签里的「特效」在整理阶段不可见、下载历史又不存标签，
只有 DownloadAdded 事件能捕获。本插件只记录不干预：标题/副标题/标签
任一含「特效」即按媒体身份+季集记映射，供洗版管理等插件跨插件读取
（get_data("records", plugin_id="SpecSubTracker")）判定库内已知特效；
同时累计观测计数，量标签独有命中占比。不改名、不写 Emby、不提交下载。
"""

from __future__ import annotations

import threading
from typing import Any, Dict, List, Optional, Tuple

from pydantic import BaseModel, Field

from app.schemas import Response
from app.schemas.types import EventType
from app.sdk.events import Event, eventmanager
from app.sdk.logging import logger
from app.sdk.plugin import _PluginBase

from .tracker import (
    DEFAULT_MAX_RECORDS, build_records, empty_stats, merge_records,
    parse_download_event, summarize, update_stats,
)

RECORDS_KEY = "records"
STATS_KEY = "stats"

DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": True,
    "record_enabled": True,
    "max_records": DEFAULT_MAX_RECORDS,
}


class RecordsData(BaseModel):
    summary: Dict[str, Any] = Field(default_factory=dict)
    records: List[Dict[str, Any]] = Field(default_factory=list)
    config: Dict[str, Any] = Field(default_factory=dict)


class ClearRequest(BaseModel):
    confirmed: bool = False


def _normalize_config(config: Optional[dict]) -> Dict[str, Any]:
    raw = dict(config or {})
    try:
        max_records = int(float(raw.get("max_records", DEFAULT_MAX_RECORDS)))
    except (TypeError, ValueError):
        max_records = DEFAULT_MAX_RECORDS
    return {
        "enabled": bool(raw.get("enabled", True)),
        "record_enabled": bool(raw.get("record_enabled", True)),
        "max_records": min(20000, max(10, max_records)),
    }


class SpecSubTracker(_PluginBase):
    """特效字幕记录插件主类。"""

    plugin_name = "特效字幕记录"
    plugin_desc = "监听下载添加事件，记录标题/副标题/标签含特效字幕的媒体映射与来源分布，供洗版管理判定库内已知特效；只记录不干预。"
    plugin_icon = "Emby_A.png"
    plugin_version = "1.0.0"
    plugin_label = "字幕,特效字幕,记录,洗版"
    plugin_author = "x421637707"
    author_url = "https://github.com/x421637707"
    plugin_config_prefix = "specsubtracker_"
    plugin_order = 64
    auth_level = 1

    _enabled = False
    _config: Dict[str, Any]
    _lock: Optional[threading.Lock] = None

    def __init__(self) -> None:
        super().__init__()
        self._config = _normalize_config(None)
        self._lock = threading.Lock()

    def init_plugin(self, config: Optional[dict] = None) -> None:
        self._config = _normalize_config(config or {})
        self._enabled = self._config["enabled"]
        if self._lock is None:
            self._lock = threading.Lock()
        logger.info(
            f"特效字幕记录：{'已启用' if self._enabled else '未启用'}，"
            f"记录开关 {'开' if self._config['record_enabled'] else '关'}，"
            f"映射上限 {self._config['max_records']}")

    def get_state(self) -> bool:
        return self._enabled

    @staticmethod
    def get_command() -> List[Dict[str, Any]]:
        return []

    def get_api(self) -> List[Dict[str, Any]]:
        return [
            {"path": "/records", "endpoint": self.api_records, "methods": ["GET"],
             "auth": "bear", "summary": "特效映射与统计",
             "response_model": Response[RecordsData]},
            {"path": "/clear", "endpoint": self.api_clear, "methods": ["POST"],
             "auth": "bear", "summary": "清空映射与统计",
             "response_model": Response[RecordsData]},
        ]

    def get_service(self) -> List[Dict[str, Any]]:
        return []

    @staticmethod
    def get_render_mode() -> Tuple[str, str]:
        return "vue", "dist/assets"

    def get_form(self) -> Tuple[List[dict], Dict[str, Any]]:
        return [], dict(DEFAULT_CONFIG)

    def get_page(self) -> List[dict]:
        return []

    def stop_service(self) -> None:
        pass

    @eventmanager.register(EventType.DownloadAdded)
    def on_download_added(self, event: Event) -> None:
        """DownloadAdded → 观测计数 + 特效映射记录（只读载荷三字段）。"""
        if not self._enabled or not self._config.get("record_enabled"):
            return
        if not event or not getattr(event, "event_data", None):
            return
        try:
            obs = parse_download_event(event.event_data)
            if obs is None:
                return
            with self._lock:
                stats = update_stats(self.get_data(STATS_KEY), obs)
                self.save_data(STATS_KEY, stats)
                new_records = build_records(obs)
                if new_records:
                    merged = merge_records(self.get_data(RECORDS_KEY) or [],
                                           new_records,
                                           self._config["max_records"])
                    self.save_data(RECORDS_KEY, merged)
                    logger.info(
                        f"特效字幕记录：{obs.get('media_title') or obs['tmdb_id']} "
                        f"命中 {'/'.join(obs['hits'])}，映射共 {len(merged)} 条")
        except Exception as err:
            logger.error(f"特效字幕记录：处理 DownloadAdded 失败：{err}", exc_info=True)

    def _records_data(self, limit: int = 100) -> RecordsData:
        records = self.get_data(RECORDS_KEY) or []
        stats = self.get_data(STATS_KEY) or empty_stats()
        return RecordsData(
            summary=summarize(records, stats),
            records=list(records)[:limit],
            config=dict(self._config))

    def api_records(self) -> Response[RecordsData]:
        return Response(success=True, data=self._records_data())

    def api_clear(self, payload: ClearRequest) -> Response[RecordsData]:
        if not payload.confirmed:
            return Response(success=False, message="未确认，已取消",
                            data=self._records_data())
        with self._lock:
            self.save_data(RECORDS_KEY, [])
            self.save_data(STATS_KEY, empty_stats())
        logger.info("特效字幕记录：映射与统计已清空")
        return Response(success=True, message="已清空", data=self._records_data())
