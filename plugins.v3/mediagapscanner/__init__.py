"""媒体库缺集扫描：卡片式缺集报告、忽略与完结免检清单、按季一键补齐订阅。

v1 范围：扫描 Emby 缺集、屏蔽媒体库、手动屏蔽全剧、完结自动免检、
忽略清单恢复/删除、配置读写、一键补齐（按季添加 MoviePilot 订阅）。
整季种子包切除非必要集的下载器接管仅保留配置开关，切除逻辑待后续版本，
本插件不删除任何媒体或下载文件。
"""

from __future__ import annotations

import json
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from apscheduler.triggers.cron import CronTrigger
from pydantic import BaseModel, Field

from app.chain.subscribe import SubscribeChain
from app.schemas import Response
from app.schemas.types import MediaSource, MediaType, MessageType
from app.sdk import scheduler as scheduler_sdk
from app.sdk.logging import logger
from app.sdk.plugin import _PluginBase
from app.sdk.services import MediaServerHelper

from .scanner import DEFAULT_CONFIG, GapScanner, normalize_config

SCAN_JOB_ID = "scan"
REPORT_FILE = "report.json"


class ScanData(BaseModel):
    queued: bool = Field(description="是否已加入执行队列")


class ReportData(BaseModel):
    running: bool = Field(description="是否正在扫描")
    progress: str = Field(default="", description="当前扫描进度")
    report: Optional[Dict[str, Any]] = Field(default=None, description="最近一次扫描报告")
    config: Dict[str, Any] = Field(default_factory=dict, description="当前插件配置")


class SubscribeRequest(BaseModel):
    title: str = Field(description="剧名")
    year: Optional[str] = Field(default=None, description="年份")
    season: Optional[int] = Field(default=None, description="季号")
    media_source: Optional[str] = Field(default=None, description="媒体数据源")
    media_id: Optional[str] = Field(default=None, description="数据源原生 ID")


class SubscribeData(BaseModel):
    subscribe_id: Optional[int] = Field(default=None, description="新增订阅 ID")
    message: str = Field(default="", description="订阅结果说明")


class BlockRequest(BaseModel):
    key: str = Field(description="剧集键（TMDB ID）")
    title: str = Field(default="", description="剧名")
    year: str = Field(default="", description="年份")
    poster: str = Field(default="", description="海报地址")


class RecordsRequest(BaseModel):
    keys: List[str] = Field(default_factory=list, description="记录键列表")


class RecordsData(BaseModel):
    records: List[Dict[str, Any]] = Field(default_factory=list, description="忽略与免检记录")


class LibraryOption(BaseModel):
    name: str = Field(description="媒体库名称")
    server: str = Field(default="", description="服务器名称")
    series_count: int = Field(default=0, description="剧集数量")
    type: str = Field(default="", description="媒体库类型")


class OptionsData(BaseModel):
    servers: List[str] = Field(default_factory=list, description="Emby 服务器名称")
    libraries: List[LibraryOption] = Field(default_factory=list, description="电视剧媒体库")
    config: Dict[str, Any] = Field(default_factory=dict, description="当前插件配置")


class SettingsRequest(BaseModel):
    cache_refresh_hours: Optional[int] = Field(default=None, description="追剧缓存更新间隔（小时）")
    blocked_libraries: Optional[List[str]] = Field(default=None, description="屏蔽媒体库")
    exempt_enabled: Optional[bool] = Field(default=None, description="完结自动免检")
    takeover_enabled: Optional[bool] = Field(default=None, description="底层接管开关（v1 仅配置）")


class MediaGapScanner(_PluginBase):
    """媒体库缺集扫描插件主类。"""

    plugin_name = "媒体库缺集扫描"
    plugin_desc = "智能截胡与缺失补全网络：扫描 Emby 剧集缺集，卡片展示断层，支持一键补齐、手动屏蔽与完结免检。"
    plugin_icon = "Emby_A.png"
    plugin_version = "1.0.1"
    plugin_label = "媒体库,Emby,检查"
    plugin_author = "x421637707"
    plugin_config_prefix = "mediagapscanner_"
    plugin_order = 62
    auth_level = 1

    _enabled = False
    _config: Dict[str, Any]
    _stop_event: Optional[threading.Event] = None
    _scan_lock: Optional[threading.Lock] = None
    _progress = ""

    def __init__(self) -> None:
        super().__init__()
        self._config = normalize_config(None)

    def init_plugin(self, config: Optional[dict] = None) -> None:
        self.stop_service()
        self._config = normalize_config(config or {})
        self._enabled = self._config["enabled"]
        self._stop_event = threading.Event()
        self._scan_lock = threading.Lock()
        self._progress = ""
        if self._config["onlyonce"]:
            self._config["onlyonce"] = False
            self.update_config(dict(self._config))
            if self._enabled:
                self._queue_scan()
            else:
                logger.warning("媒体库缺集扫描：插件未启用，已忽略立即扫描")

    def get_state(self) -> bool:
        return self._enabled

    @staticmethod
    def get_command() -> List[Dict[str, Any]]:
        return []

    def get_api(self) -> List[Dict[str, Any]]:
        return [
            {"path": "/scan", "endpoint": self.api_scan, "methods": ["POST"],
             "auth": "bear", "summary": "重新扫描", "response_model": Response[ScanData]},
            {"path": "/report", "endpoint": self.api_report, "methods": ["GET"],
             "auth": "bear", "summary": "查询缺集报告", "response_model": Response[ReportData]},
            {"path": "/subscribe", "endpoint": self.api_subscribe, "methods": ["POST"],
             "auth": "bear", "summary": "一键补齐（按季订阅）", "response_model": Response[SubscribeData]},
            {"path": "/block", "endpoint": self.api_block, "methods": ["POST"],
             "auth": "bear", "summary": "手动屏蔽全剧", "response_model": Response[RecordsData]},
            {"path": "/records", "endpoint": self.api_records, "methods": ["GET"],
             "auth": "bear", "summary": "忽略与免检清单", "response_model": Response[RecordsData]},
            {"path": "/records/restore", "endpoint": self.api_records_restore, "methods": ["POST"],
             "auth": "bear", "summary": "恢复记录", "response_model": Response[RecordsData]},
            {"path": "/records/delete", "endpoint": self.api_records_delete, "methods": ["POST"],
             "auth": "bear", "summary": "删除记录", "response_model": Response[RecordsData]},
            {"path": "/options", "endpoint": self.api_options, "methods": ["GET"],
             "auth": "bear", "summary": "媒体库与配置选项", "response_model": Response[OptionsData]},
            {"path": "/settings", "endpoint": self.api_settings, "methods": ["POST"],
             "auth": "bear", "summary": "保存底层接管配置", "response_model": Response[OptionsData]},
        ]

    def get_service(self) -> List[Dict[str, Any]]:
        if not self._enabled or not self._config.get("cron"):
            return []
        try:
            trigger = CronTrigger.from_crontab(self._config["cron"])
        except ValueError as err:
            logger.error(f"媒体库缺集扫描：cron 表达式无效：{err}")
            return []
        return [{
            "id": f"{self.__class__.__name__}.Scan",
            "name": "媒体库缺集扫描",
            "trigger": trigger,
            "func": self.run_scan,
            "kwargs": {},
        }]

    @staticmethod
    def get_render_mode() -> Tuple[str, str]:
        return "vue", "dist/assets"

    def get_form(self) -> Tuple[List[dict], Dict[str, Any]]:
        return [], dict(DEFAULT_CONFIG)

    def get_page(self) -> List[dict]:
        return []

    def stop_service(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        try:
            scheduler_sdk.remove_plugin_once_job(self.__class__.__name__, SCAN_JOB_ID)
        except Exception as err:  # noqa: BLE001
            logger.debug(f"媒体库缺集扫描：取消一次性扫描失败：{err}")

    # ------------------------------------------------------------------
    # 接口
    # ------------------------------------------------------------------

    def api_scan(self) -> Response[ScanData]:
        if not self._enabled:
            return Response(success=False, message="请先启用插件", data=ScanData(queued=False))
        if self._is_running():
            return Response(success=False, message="已有扫描正在进行", data=ScanData(queued=False))
        queued = self._queue_scan()
        return Response(
            success=queued,
            message="已开始扫描" if queued else "调度器未运行，无法开始扫描",
            data=ScanData(queued=queued),
        )

    def api_report(self) -> Response[ReportData]:
        return Response(success=True, data=ReportData(
            running=self._is_running(),
            progress=self._progress,
            report=self._load_report(),
            config=self._public_config(),
        ))

    def api_subscribe(self, payload: SubscribeRequest) -> Response[SubscribeData]:
        title = str(payload.title or "").strip()
        if not title:
            return Response(success=False, message="剧名不能为空", data=SubscribeData(message="剧名不能为空"))
        media_source: Optional[MediaSource] = None
        if payload.media_source:
            try:
                media_source = MediaSource(payload.media_source)
            except ValueError:
                return Response(success=False, message="媒体数据源无效", data=SubscribeData(message="媒体数据源无效"))
        media_id = str(payload.media_id or "").strip() or None
        if bool(media_source) != bool(media_id):
            return Response(success=False, message="媒体数据源与 ID 需要成对提供",
                            data=SubscribeData(message="媒体数据源与 ID 需要成对提供"))
        try:
            subscribe_id, message = SubscribeChain().add(
                title=title,
                year=str(payload.year or ""),
                mtype=MediaType.TV,
                season=payload.season,
                media_source=media_source,
                media_id=media_id,
                exist_ok=True,
            )
        except Exception as err:  # noqa: BLE001
            logger.error(f"媒体库缺集扫描：订阅 {title} 失败：{err}")
            return Response(success=False, message=f"订阅失败：{err}", data=SubscribeData(message=str(err)))
        success = bool(subscribe_id)
        return Response(
            success=success,
            message=message or ("一键补齐已提交订阅" if success else "订阅未完成"),
            data=SubscribeData(subscribe_id=subscribe_id, message=message or ""),
        )

    def api_block(self, payload: BlockRequest) -> Response[RecordsData]:
        key = str(payload.key or "").strip()
        if not key:
            return Response(success=False, message="条目键无效", data=RecordsData(records=self._all_records()))
        records = [r for r in self._config["manual_blocked"] if r["key"] != key]
        records.insert(0, {
            "key": key,
            "media_id": key,
            "title": str(payload.title or ""),
            "year": str(payload.year or ""),
            "poster": str(payload.poster or ""),
            "type": "manual",
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        })
        self._config["manual_blocked"] = records
        self.update_config(dict(self._config))
        self._remove_card(key)
        return Response(success=True, message=f"已屏蔽全剧：{payload.title}",
                        data=RecordsData(records=self._all_records()))

    def api_records(self) -> Response[RecordsData]:
        return Response(success=True, data=RecordsData(records=self._all_records()))

    def api_records_restore(self, payload: RecordsRequest) -> Response[RecordsData]:
        keys = {str(k).strip() for k in payload.keys if str(k).strip()}
        self._config["manual_blocked"] = [
            r for r in self._config["manual_blocked"] if r["key"] not in keys
        ]
        restored = set(self._config["exempt_restored"])
        for record in self._config["completed_exempt"]:
            if record["key"] in keys:
                restored.add(record["key"])
        self._config["completed_exempt"] = [
            r for r in self._config["completed_exempt"] if r["key"] not in keys
        ]
        self._config["exempt_restored"] = sorted(restored)
        self.update_config(dict(self._config))
        return Response(success=True, message="已恢复，重新扫描后生效",
                        data=RecordsData(records=self._all_records()))

    def api_records_delete(self, payload: RecordsRequest) -> Response[RecordsData]:
        keys = {str(k).strip() for k in payload.keys if str(k).strip()}
        self._config["manual_blocked"] = [
            r for r in self._config["manual_blocked"] if r["key"] not in keys
        ]
        self._config["completed_exempt"] = [
            r for r in self._config["completed_exempt"] if r["key"] not in keys
        ]
        self.update_config(dict(self._config))
        return Response(success=True, message="记录已删除",
                        data=RecordsData(records=self._all_records()))

    def api_options(self) -> Response[OptionsData]:
        servers, libraries = self._library_options()
        return Response(success=True, data=OptionsData(
            servers=servers, libraries=libraries, config=self._public_config(),
        ))

    def api_settings(self, payload: SettingsRequest) -> Response[OptionsData]:
        if payload.cache_refresh_hours is not None:
            self._config["cache_refresh_hours"] = max(0, int(payload.cache_refresh_hours))
        if payload.blocked_libraries is not None:
            self._config["blocked_libraries"] = [
                str(x).strip() for x in payload.blocked_libraries if str(x).strip()
            ]
        if payload.exempt_enabled is not None:
            self._config["exempt_enabled"] = bool(payload.exempt_enabled)
        if payload.takeover_enabled is not None:
            self._config["takeover_enabled"] = bool(payload.takeover_enabled)
        self.update_config(dict(self._config))
        servers, libraries = self._library_options()
        return Response(success=True, message="配置已保存", data=OptionsData(
            servers=servers, libraries=libraries, config=self._public_config(),
        ))

    # ------------------------------------------------------------------
    # 扫描
    # ------------------------------------------------------------------

    def run_scan(self) -> None:
        lock = self._scan_lock
        stop_event = self._stop_event
        if lock is None or stop_event is None:
            return
        if not lock.acquire(blocking=False):
            logger.info("媒体库缺集扫描：已有扫描正在进行，跳过")
            return
        try:
            stop_event.clear()
            scanner = GapScanner(
                self._config, stop_event,
                progress=self._set_progress,
                recognize=self.chain.recognize_media,
            )
            logger.info("媒体库缺集扫描：开始扫描")
            report = scanner.scan()
            if report.get("cancelled"):
                logger.info("媒体库缺集扫描：扫描被停止，保留上一次报告")
                return
            new_exempt = report.pop("new_exempt", []) or []
            if new_exempt:
                existing = {r["key"] for r in self._config["completed_exempt"]}
                merged = list(self._config["completed_exempt"])
                for record in new_exempt:
                    if record["key"] not in existing:
                        merged.insert(0, record)
                self._config["completed_exempt"] = merged
                self.update_config(dict(self._config))
                logger.info(f"媒体库缺集扫描：新增完结免检 {len(new_exempt)} 部")
            previous = self._load_report() or {}
            self._save_report(report)
            logger.info(
                f"媒体库缺集扫描：完成，{report.get('series')} 部剧，"
                f"{len(report.get('cards') or [])} 张缺集卡片，耗时 {report.get('duration')} 秒"
            )
            # 只通知本次新出现或新增的缺集，避免定时扫描每天重复刷同一批卡片
            prev_missing = {
                str(c.get("key")): {
                    (row.get("season"), ep)
                    for row in c.get("seasons") or []
                    for ep in row.get("missing") or []
                }
                for c in previous.get("cards") or []
            }
            new_lines = []
            for card in report.get("cards") or []:
                current = {
                    (row.get("season"), ep)
                    for row in card.get("seasons") or []
                    for ep in row.get("missing") or []
                }
                added = current - prev_missing.get(str(card.get("key")), set())
                if added:
                    new_lines.append(
                        f"{card['title']}：新增 {len(added)} 处断层"
                        f"（共 {card['total_missing']} 处）"
                    )
            if self._config["notify"] and new_lines:
                self.post_message(
                    mtype=MessageType.Plugin,
                    title="【媒体库缺集扫描】发现新缺集",
                    text="\n".join(new_lines[:20]),
                )
        except Exception as err:  # noqa: BLE001
            logger.error(f"媒体库缺集扫描：扫描失败：{err}", exc_info=True)
        finally:
            self._progress = ""
            lock.release()

    def _queue_scan(self) -> bool:
        queued = scheduler_sdk.add_plugin_once_job(
            self.__class__.__name__, SCAN_JOB_ID, self.run_scan,
            "媒体库缺集扫描", delay_seconds=3,
        )
        return bool(queued)

    def _is_running(self) -> bool:
        lock = self._scan_lock
        if lock is None:
            return False
        if lock.acquire(blocking=False):
            lock.release()
            return False
        return True

    def _set_progress(self, text: str) -> None:
        self._progress = str(text or "")

    # ------------------------------------------------------------------
    # 辅助
    # ------------------------------------------------------------------

    def _public_config(self) -> Dict[str, Any]:
        keys = (
            "enabled", "servers", "blocked_libraries", "cache_refresh_hours",
            "cron", "notify", "air_buffer_days", "include_specials",
            "only_existing_seasons", "max_series", "exempt_enabled",
            "takeover_enabled",
        )
        return {key: self._config.get(key) for key in keys}

    def _all_records(self) -> List[Dict[str, Any]]:
        records = []
        for record in self._config["manual_blocked"]:
            records.append({**record, "type": "manual"})
        for record in self._config["completed_exempt"]:
            records.append({**record, "type": "completed"})
        records.sort(key=lambda r: r.get("created_at") or "", reverse=True)
        return records

    def _library_options(self) -> Tuple[List[str], List[LibraryOption]]:
        try:
            services = MediaServerHelper().get_services(type_filter="emby")
        except Exception as err:  # noqa: BLE001
            logger.warning(f"媒体库缺集扫描：读取媒体服务器失败：{err}")
            return [], []
        servers: List[str] = []
        libraries: List[LibraryOption] = []
        seen = set()
        for name, service_info in (services or {}).items():
            servers.append(str(name))
            instance = getattr(service_info, "instance", None)
            if instance is None:
                continue
            try:
                for library in instance.get_librarys() or []:
                    if library.type != MediaType.TV.value:
                        continue
                    lib_name = str(library.name or "")
                    if not lib_name or lib_name in seen:
                        continue
                    seen.add(lib_name)
                    count = 0
                    try:
                        items = instance.get_items(parent=library.item_id, limit=-1) or []
                        count = sum(1 for i in items if i and i.item_type == "Series")
                    except Exception:  # noqa: BLE001
                        count = 0
                    libraries.append(LibraryOption(
                        name=lib_name, server=str(name),
                        series_count=count, type=str(library.type or ""),
                    ))
            except Exception as err:  # noqa: BLE001
                logger.warning(f"媒体库缺集扫描：读取 {name} 媒体库失败：{err}")
        return sorted(set(servers)), libraries

    def _remove_card(self, key: str) -> None:
        report = self._load_report()
        if not report:
            return
        cards = [c for c in report.get("cards") or [] if str(c.get("key")) != key]
        if len(cards) != len(report.get("cards") or []):
            report["cards"] = cards
            report["total_missing"] = sum(c.get("total_missing", 0) for c in cards)
            self._save_report(report)

    def _report_path(self) -> Path:
        return Path(self.get_data_path()) / REPORT_FILE

    def _load_report(self) -> Optional[Dict[str, Any]]:
        path = self._report_path()
        if not path.exists():
            return None
        try:
            with path.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
            return data if isinstance(data, dict) else None
        except Exception as err:  # noqa: BLE001
            logger.warning(f"媒体库缺集扫描：读取报告失败：{err}")
            return None

    def _save_report(self, report: Dict[str, Any]) -> None:
        path = self._report_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = dict(report)
            payload["saved_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            with path.open("w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
        except Exception as err:  # noqa: BLE001
            logger.error(f"媒体库缺集扫描：保存报告失败：{err}")
