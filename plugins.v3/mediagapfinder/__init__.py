"""EmbyEmby查漏补缺：扫描 Emby 缺季/缺集与电影合集缺片，联动搜索与订阅补齐。

移植自 Muvyo「查漏补缺」，适配 MoviePilot 独立插件。插件不删任何媒体文件。
"""

from __future__ import annotations

import asyncio
import hashlib
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Set, Tuple

from apscheduler.triggers.cron import CronTrigger
from pydantic import BaseModel, Field

from app.chain.download import DownloadChain
from app.chain.search import SearchChain
from app.chain.subscribe import SubscribeChain
from app.chain.tmdb import TmdbChain
from app.schemas import Response
from app.schemas.types import MediaSource, MediaType, MessageType
from app.sdk import scheduler as scheduler_sdk
from app.sdk.logging import logger
from app.sdk.plugin import _PluginBase

from .scanner import (
    DEFAULT_CONFIG, EmbyReader, apply_ignore_rule, cap_units, collection_missing,
    is_ended_status, judge_series, merge_rescan_units, merge_scanner_records,
    mark_stale_units, normalize_config,
    normalize_ignore_rules, normalize_subscribe_records, poster_url,
    recount_report,
    subscribe_start_episode, title_matches, title_spec, tmdb_id_of,
)

SCAN_JOB_ID = "scan"
SUBSCRIBE_JOB_ID = "subscribe_all"
REPORT_KEY = "report"
STATE_KEY = "state"
CANDIDATE_CACHE_SECONDS = 3600


class ScanData(BaseModel):
    queued: bool = Field(description="是否已加入队列")
    total: int = 0
    will_create: int = 0
    truncated: int = 0
    limit: int = 0


class ReportData(BaseModel):
    running: bool = False
    progress: str = ""
    last_error: str = ""
    report: Optional[Dict[str, Any]] = None
    ignore_rules: List[Dict[str, Any]] = Field(default_factory=list)
    limits: Dict[str, Any] = Field(default_factory=dict)
    last_action: Optional[Dict[str, Any]] = None
    subscribe_records: List[Dict[str, Any]] = Field(default_factory=list)


class UnitRequest(BaseModel):
    unit_key: str
    refresh: bool = False


class SubmitRequest(BaseModel):
    unit_key: str
    candidate_id: str
    confirmed: bool = False


class SubscribeRequest(BaseModel):
    unit_key: str


class SubscribeAllRequest(BaseModel):
    confirmed: bool = False
    keys: List[str] = Field(default_factory=list)


class IgnoreRequest(BaseModel):
    tmdb_id: str
    title: str = ""
    type: str = "season"
    season: int = 0
    start_episode: int = 0
    collection_id: str = ""
    collection_name: str = ""


class RevokeRequest(BaseModel):
    subscribe_ids: List[int] = Field(default_factory=list)
    confirmed: bool = False


class KeysRequest(BaseModel):
    keys: List[str] = Field(default_factory=list)
    # 恢复完结免检=True：删规则并记 exempt_restored，不再自动免检；
    # 删除记录=False：仅删规则，下次扫描可能重新免检（融合缺集扫描语义）
    restore_completed: bool = False


class DismissRequest(BaseModel):
    unit_key: str


class MarkExistingRequest(BaseModel):
    unit_key: str
    scope: str = "unit"  # unit 本季/单片 / card 整剧/整系列


class RescanRequest(BaseModel):
    unit_key: str


class OptionsData(BaseModel):
    server: str = ""
    libraries: List[Dict[str, Any]] = Field(default_factory=list)
    config: Dict[str, Any] = Field(default_factory=dict)
    error: str = ""



def _site_field(site: Any, name: str) -> Any:
    return site.get(name) if isinstance(site, dict) else getattr(site, name, None)


def build_search_sites_payload(sites: Any, default_ids: Any) -> Dict[str, Any]:
    """启用站点 + 搜索站点标记（纯逻辑，可单测）。

    口径与 MP 原生搜索一致（SearchBarDialog.queryAllSites）：
    列表只含 is_active 站点；默认勾选 = 系统设置 IndexerSites（搜索站点）
    与启用站点的交集，IndexerSites 为空表示全部启用站点。
    只输出 id/name/is_search，绝不带 url/cookie/auth 等敏感字段。
    排序与 MP 站点页一致：pri 升序（数值越小越优先），同 pri 按 id
    升序——MP SiteOper.async_list_order_by_pri 即 order_by(Site.pri,
    Site.id)，list_active 无排序不可直接用。pri 只参与排序不输出。
    """
    defaults = set()
    for value in default_ids or []:
        try:
            defaults.add(int(value))
        except (TypeError, ValueError):
            continue
    items = []
    for site in sites or []:
        if not _site_field(site, "is_active"):
            continue
        try:
            site_id = int(_site_field(site, "id"))
        except (TypeError, ValueError):
            continue
        try:
            pri = int(_site_field(site, "pri"))
        except (TypeError, ValueError):
            pri = None
        items.append((pri, {
            "id": site_id,
            "name": str(_site_field(site, "name") or f"站点 {site_id}"),
            "is_search": (site_id in defaults) if defaults else True,
        }))
    items = [item for _, item in sorted(
        items, key=lambda x: (x[0] is None, x[0] or 0, x[1]["id"]))]
    return {
        "sites": items,
        "enabled_count": len(items),
        "search_count": sum(1 for s in items if s["is_search"]),
    }


class MediaGapFinder(_PluginBase):
    """Emby查漏补缺插件主类。"""

    plugin_name = "Emby查漏补缺"
    plugin_desc = "对比媒体库与 TMDB 资料找剧集缺季缺集、电影合集缺片，融合媒体库缺集扫描的断层口径与卡片 UI：检查范围三选一（全部/仅库中已有季/仅订阅中的季）、一剧一卡、永久忽略（含合集/屏蔽全剧/完结免检）、批量订阅上限护栏与订阅记录撤销，联动 MoviePilot 搜索下载与订阅补齐。"
    plugin_icon = "Emby_A.png"
    plugin_version = "1.2.17"
    plugin_label = "媒体库,Emby,检查,订阅"
    plugin_author = "x421637707"
    author_url = "https://github.com/x421637707"
    plugin_config_prefix = "mediagapfinder_"
    plugin_order = 64
    auth_level = 1

    _enabled = False
    _config: Dict[str, Any]
    _stop_event: Optional[threading.Event] = None
    _lock: Optional[threading.Lock] = None
    _progress = ""
    _last_error = ""
    _candidates: Dict[str, Dict[str, Any]] = {}
    _candidate_cache: Dict[str, Dict[str, Any]] = {}
    _submitted_candidates: Set[str] = set()
    _rescan_queue: List[str] = []
    _rescan_queued_keys: Set[str] = set()
    _rescan_job_seq: int = 0
    _rescan_drain_scheduled: bool = False

    def __init__(self) -> None:
        super().__init__()
        self._config = normalize_config(None)
        self._candidates = {}
        self._candidate_cache = {}
        self._submitted_candidates = set()
        self._rescan_queue = []
        self._rescan_queued_keys = set()
        self._rescan_job_seq = 0
        self._rescan_drain_scheduled = False

    def init_plugin(self, config: Optional[dict] = None) -> None:
        self.stop_service()
        self._config = normalize_config(config or {})
        self._enabled = self._config["enabled"]
        if self._stop_event is None:
            self._stop_event = threading.Event()
        if self._lock is None:
            self._lock = threading.Lock()
        self._progress = ""
        self._migrate_state_once()
        if self._config["onlyonce"]:
            self._config["onlyonce"] = False
            self.update_config(dict(self._config))
            if self._enabled:
                self._queue(SCAN_JOB_ID, self.run_scan, "Emby查漏补缺扫描")

    def get_state(self) -> bool:
        return self._enabled

    @staticmethod
    def _now() -> str:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def _save_report(self, report: Dict[str, Any],
                     units: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        """落盘报告并刷新 updated_at（scanned_at 不动，表示全量扫描时间）。"""
        saved = recount_report(
            {**report, "units": units if units is not None
             else report.get("units") or []},
            updated_at=self._now())
        self.save_data(REPORT_KEY, saved)
        return saved

    def _migrate_state_once(self) -> None:
        """幂等数据迁移：忽略规则空来源→legacy、订阅记录补状态字段、
        移除已无用的 scanner_merge 残留。无变化不写盘。"""
        try:
            raw = self.get_data(STATE_KEY)
            if not isinstance(raw, dict) or not raw:
                return
            state = self._state()
            changed = (
                "scanner_merge" in raw
                or state["ignore_rules"] != (raw.get("ignore_rules") or [])
                or state["subscribe_records"] != (raw.get("subscribe_records") or []))
            if changed:
                self.save_data(STATE_KEY, state)
                logger.info(
                    f"Emby查漏补缺：状态数据已规范化（忽略 "
                    f"{len(state['ignore_rules'])} 条、订阅记录 "
                    f"{len(state['subscribe_records'])} 条）")
        except Exception as err:
            logger.error(f"Emby查漏补缺：状态迁移失败（不影响运行）：{err}")

    @staticmethod
    def get_command() -> List[Dict[str, Any]]:
        return []

    def get_api(self) -> List[Dict[str, Any]]:
        return [
            {"path": "/scan", "endpoint": self.api_scan, "methods": ["POST"], "auth": "bear",
             "summary": "开始查漏", "response_model": Response[ScanData]},
            {"path": "/scan/stop", "endpoint": self.api_scan_stop, "methods": ["POST"], "auth": "bear",
             "summary": "停止扫描", "response_model": Response[ScanData]},
            {"path": "/report", "endpoint": self.api_report, "methods": ["GET"], "auth": "bear",
             "summary": "查询查漏报告", "response_model": Response[ReportData]},
            {"path": "/options", "endpoint": self.api_options, "methods": ["GET"], "auth": "bear",
             "summary": "媒体库与配置", "response_model": Response[OptionsData]},
            {"path": "/search_sites", "endpoint": self.api_search_sites, "methods": ["GET"],
             "auth": "bear", "summary": "启用站点与搜索站点标记（只读）",
             "response_model": Response[Dict[str, Any]]},
            {"path": "/candidates", "endpoint": self.api_candidates, "methods": ["POST"], "auth": "bear",
             "summary": "搜索候选", "response_model": Response[Dict[str, Any]]},
            {"path": "/submit", "endpoint": self.api_submit, "methods": ["POST"], "auth": "bear",
             "summary": "提交候选下载", "response_model": Response[Dict[str, Any]]},
            {"path": "/subscribe", "endpoint": self.api_subscribe, "methods": ["POST"], "auth": "bear",
             "summary": "订阅补齐", "response_model": Response[Dict[str, Any]]},
            {"path": "/subscribe_all", "endpoint": self.api_subscribe_all, "methods": ["POST"], "auth": "bear",
             "summary": "批量订阅补齐", "response_model": Response[ScanData]},
            {"path": "/ignore", "endpoint": self.api_ignore, "methods": ["POST"], "auth": "bear",
             "summary": "添加忽略规则", "response_model": Response[ReportData]},
            {"path": "/ignore_rules", "endpoint": self.api_ignore_rules, "methods": ["GET"], "auth": "bear",
             "summary": "忽略规则列表", "response_model": Response[ReportData]},
            {"path": "/ignore_rules/delete", "endpoint": self.api_ignore_rules_delete,
             "methods": ["POST"], "auth": "bear", "summary": "删除忽略规则",
             "response_model": Response[ReportData]},
            {"path": "/dismiss", "endpoint": self.api_dismiss, "methods": ["POST"], "auth": "bear",
             "summary": "仅本次移除（兼容旧版）", "response_model": Response[ReportData]},
            {"path": "/mark_existing", "endpoint": self.api_mark_existing,
             "methods": ["POST"], "auth": "bear", "summary": "永久标记存在",
             "response_model": Response[ReportData]},
            {"path": "/rescan", "endpoint": self.api_rescan, "methods": ["POST"],
             "auth": "bear", "summary": "单剧/单合集重新扫描",
             "response_model": Response[ScanData]},
            {"path": "/subscribe_records/revoke", "endpoint": self.api_revoke_records,
             "methods": ["POST"], "auth": "bear", "summary": "撤销本插件创建的订阅",
             "response_model": Response[ReportData]},
        ]

    def get_service(self) -> List[Dict[str, Any]]:
        if not self._enabled or not self._config.get("scan_cron"):
            return []
        try:
            trigger = CronTrigger.from_crontab(self._config["scan_cron"])
        except ValueError as err:
            logger.error(f"Emby查漏补缺：scan_cron 无效：{err}")
            return []
        return [{"id": f"{self.__class__.__name__}.scan_cron", "name": "Emby查漏补缺定时扫描",
                 "trigger": trigger, "func": self.run_scheduled_scan, "kwargs": {}}]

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
        self._rescan_queue = []
        self._rescan_queued_keys = set()
        self._rescan_drain_scheduled = False
        for job_id in (SCAN_JOB_ID, SUBSCRIBE_JOB_ID):
            try:
                scheduler_sdk.remove_plugin_once_job(self.__class__.__name__, job_id)
            except Exception:
                pass

    # ------------------------------------------------------------------
    # 接口
    # ------------------------------------------------------------------

    def api_scan(self) -> Response[ScanData]:
        if not self._enabled:
            return Response(success=False, message="插件未启用", data=ScanData(queued=False))
        queued = self._queue(SCAN_JOB_ID, self.run_scan, "Emby查漏补缺扫描")
        return Response(success=queued, message="已开始查漏" if queued else "已有任务进行中",
                        data=ScanData(queued=queued))

    def api_scan_stop(self) -> Response[ScanData]:
        if self._stop_event is not None:
            self._stop_event.set()
        return Response(success=True, message="正在停止，部分结果不覆盖上次报告",
                        data=ScanData(queued=False))

    def api_report(self) -> Response[ReportData]:
        return Response(success=True, data=self._report_data())

    def api_options(self) -> Response[OptionsData]:
        try:
            reader = EmbyReader()
            return Response(success=True, data=OptionsData(
                server=reader.server_name, libraries=reader.libraries(),
                config=dict(self._config)))
        except Exception as err:
            return Response(success=True, data=OptionsData(
                config=dict(self._config), error=str(err)))

    def api_search_sites(self) -> Response[Dict[str, Any]]:
        """只读返回启用站点（id/名称/是否搜索站点），供搜索前选站点。

        搜索站点口径 = 系统设置 IndexerSites（空=全部启用），与 MP 原生
        搜索 SearchBarDialog 一致。绝不返回 url/cookie/auth。
        """
        try:
            from app.db.oper.site import SiteOper
            sites = SiteOper().list_active() or []
        except Exception as err:
            logger.error(f"Emby查漏补缺：读取启用站点失败：{type(err).__name__}")
            return Response(success=False, message="读取站点列表失败", data={})
        default_ids: Any = []
        try:
            from app.db.oper.systemconfig import SystemConfigOper
            from app.schemas.types import SystemConfigKey
            default_ids = SystemConfigOper().get(SystemConfigKey.IndexerSites) or []
        except Exception:
            try:
                from app.application.configuration import get_configured_system_config
                from app.schemas.types import SystemConfigKey
                default_ids = get_configured_system_config().get(
                    SystemConfigKey.IndexerSites) or []
            except Exception as err:
                logger.error(
                    f"Emby查漏补缺：读取搜索站点设置失败：{type(err).__name__}，"
                    "按全部启用站点默认勾选")
                default_ids = []
        return Response(success=True,
                        data=build_search_sites_payload(sites, default_ids))


    def api_candidates(self, payload: UnitRequest) -> Response[Dict[str, Any]]:
        if not self._enabled:
            return Response(success=False, message="插件未启用", data={})
        unit = self._find_unit(payload.unit_key)
        if not unit:
            return Response(success=False, message="条目不存在，请重新扫描", data={})
        cached = self._candidate_cache.get(payload.unit_key)
        if (cached and not payload.refresh
                and time.time() - cached["time"] < CANDIDATE_CACHE_SECONDS):
            return Response(success=True, data={
                "unit": unit, "candidates": cached["candidates"], "cached": True})
        try:
            candidates = asyncio.run(self._search(unit))
        except Exception as err:
            logger.error(f"Emby查漏补缺：搜索候选失败：{err}", exc_info=True)
            return Response(success=False, message=f"搜索失败：{err}", data={})
        self._candidate_cache[payload.unit_key] = {
            "time": time.time(), "candidates": candidates}
        return Response(success=True, data={
            "unit": unit, "candidates": candidates, "cached": False})

    def api_submit(self, payload: SubmitRequest) -> Response[Dict[str, Any]]:
        if not self._enabled:
            return Response(success=False, message="插件未启用", data={})
        if not payload.confirmed:
            return Response(success=False, message="未确认，已取消", data={})
        result = self._submit(payload.unit_key, payload.candidate_id)
        return Response(success=result["submitted"], message=result["message"], data=result)

    def api_subscribe(self, payload: SubscribeRequest) -> Response[Dict[str, Any]]:
        if not self._enabled:
            return Response(success=False, message="插件未启用", data={})
        unit = self._find_unit(payload.unit_key)
        if not unit:
            return Response(success=False, message="条目不存在，请重新扫描", data={})
        try:
            existing_map = self._load_subscriptions()
        except Exception:
            existing_map = None
        result = self._subscribe_unit(unit, existing_map=existing_map)
        state = self._state()
        state["last_action"] = {
            "action": "单项订阅", "total": 1, "limit": 1, "processed": 1,
            "created": 1 if result["status"] == "created" else 0,
            "skipped": 1 if result["status"] == "skipped" else 0,
            "failed": 1 if result["status"] == "failed" else 0,
            "truncated": 0,
            "items": [{"unit_key": unit["key"], "label": self._unit_label(unit),
                       "status": result["status"], "message": result["message"],
                       "start_episode": result["start_episode"]}],
            "at": self._now(),
        }
        self.save_data(STATE_KEY, state)
        return Response(success=result["success"], message=result["message"], data=result)

    def api_subscribe_all(self, payload: SubscribeAllRequest) -> Response[ScanData]:
        if not payload.confirmed:
            return Response(success=False, message="未确认，已取消", data=ScanData(queued=False))
        if not self._enabled:
            return Response(success=False, message="插件未启用", data=ScanData(queued=False))
        if not payload.keys:
            return Response(success=False, message="未选择条目，已取消（空选择不会订阅全部）",
                            data=ScanData(queued=False))
        report = self.get_data(REPORT_KEY) or {}
        dismissed = set(self._state()["dismissed"])
        total = sum(1 for u in report.get("units") or []
                    if u["key"] not in dismissed
                    and (not payload.keys or u["key"] in set(payload.keys)))
        limit = self._config["batch_subscribe_limit"]
        will_create = min(total, limit)
        truncated = max(0, total - limit)
        queued = self._queue(
            SUBSCRIBE_JOB_ID,
            lambda: self.run_subscribe_all(payload.keys or None),
            "Emby查漏补缺批量订阅")
        message = (f"已开始批量订阅：共 {total} 项，本次最多新建 {will_create} 项"
                   + (f"，超出上限 {truncated} 项留待下次" if truncated else "")
                   ) if queued else "已有任务进行中"
        return Response(success=queued, message=message,
                        data=ScanData(queued=queued, total=total,
                                      will_create=will_create, truncated=truncated,
                                      limit=limit))

    def api_ignore(self, payload: IgnoreRequest) -> Response[ReportData]:
        if payload.type not in ("show", "season", "from_episode", "movie", "collection"):
            return Response(success=False, message="忽略类型无效", data=self._report_data())
        tmdb_id = str(payload.collection_id or payload.tmdb_id) \
            if payload.type == "collection" else str(payload.tmdb_id)
        if not tmdb_id.isdigit():
            return Response(success=False, message="TMDB ID 无效", data=self._report_data())
        title = payload.collection_name or payload.title \
            if payload.type == "collection" else payload.title
        state = self._state()
        rule = {
            "tmdb_id": tmdb_id, "title": title,
            "type": payload.type,
            "season": int(payload.season or 0) if payload.type in ("season", "from_episode") else 0,
            "start_episode": int(payload.start_episode or 0),
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "source": "manual",  # 手动忽略统一记 manual，旧版非整剧写空已规范化为 legacy
        }
        rules = [r for r in state["ignore_rules"]
                 if not (r["tmdb_id"] == rule["tmdb_id"] and r["type"] == rule["type"]
                         and r["season"] == rule["season"])]
        rules.insert(0, rule)
        state["ignore_rules"] = normalize_ignore_rules(rules)
        self.save_data(STATE_KEY, state)
        # 立即应用到当前报告，不必等下次扫描才消失
        report = self.get_data(REPORT_KEY)
        if report and report.get("units"):
            self._save_report(report, apply_ignore_rule(report["units"], rule))
        label = {"show": "忽略整剧", "season": f"忽略第 {rule['season']} 季",
                 "from_episode": f"从第 {rule['start_episode']} 集开始查",
                 "movie": "永久忽略此片", "collection": "永久忽略整个合集"}[payload.type]
        return Response(success=True,
                        message=f"已添加忽略规则：{title} {label}，已从当前结果移除",
                        data=self._report_data())

    def api_ignore_rules(self) -> Response[ReportData]:
        return Response(success=True, data=self._report_data())

    def api_ignore_rules_delete(self, payload: KeysRequest) -> Response[ReportData]:
        keys = {str(k) for k in payload.keys}
        state = self._state()
        restored = set(state["exempt_restored"])
        if payload.restore_completed:
            for rule in state["ignore_rules"]:
                if rule["key"] in keys and rule.get("source") == "completed":
                    restored.add(rule["tmdb_id"])
        state["exempt_restored"] = sorted(restored)
        state["ignore_rules"] = [r for r in state["ignore_rules"] if r["key"] not in keys]
        self.save_data(STATE_KEY, state)
        return Response(success=True, message="忽略规则已删除，下次扫描恢复检查",
                        data=self._report_data())

    def api_dismiss(self, payload: DismissRequest) -> Response[ReportData]:
        state = self._state()
        if payload.unit_key not in state["dismissed"]:
            state["dismissed"].append(payload.unit_key)
        self.save_data(STATE_KEY, state)
        report = self.get_data(REPORT_KEY)
        if report:
            self._save_report(report)
        return Response(success=True,
                        message="已从本次结果移除，下次扫描仍会出现（永久忽略请用忽略规则）",
                        data=self._report_data())

    def api_mark_existing(self, payload: MarkExistingRequest) -> Response[ReportData]:
        """永久标记存在：按季/单片（scope=unit）或整剧/整系列（scope=card）
        建 source=marked_existing 忽略规则，立即移除、重扫不再出现，
        在忽略清单可删除恢复。旧 dismissed 仅本次数据兼容保留。"""
        unit = self._find_unit(payload.unit_key)
        if not unit:
            return Response(success=False, message="条目不存在，请重新扫描",
                            data=self._report_data())
        if payload.scope not in ("unit", "card"):
            return Response(success=False, message="标记范围无效", data=self._report_data())
        if unit["kind"] == "tv":
            rule_type = "show" if payload.scope == "card" else "season"
            tmdb_id, title = str(unit["tmdb_id"]), unit["title"]
            season = int(unit.get("season") or 0) if rule_type == "season" else 0
            label = "整部剧" if rule_type == "show" else f"第 {season} 季"
        else:
            rule_type = "collection" if payload.scope == "card" else "movie"
            tmdb_id = str(unit.get("collection_id") or "") \
                if rule_type == "collection" else str(unit["tmdb_id"])
            title = unit.get("collection_name") or unit["title"] \
                if rule_type == "collection" else unit["title"]
            season = 0
            label = "整个系列" if rule_type == "collection" else "这一部"
        rule = {"tmdb_id": tmdb_id, "title": title, "type": rule_type,
                "season": season, "start_episode": 0,
                "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "source": "marked_existing"}
        state = self._state()
        rules = [r for r in state["ignore_rules"]
                 if not (r["tmdb_id"] == tmdb_id and r["type"] == rule_type
                         and r["season"] == season)]
        rules.insert(0, rule)
        state["ignore_rules"] = normalize_ignore_rules(rules)
        report = self.get_data(REPORT_KEY) or {}
        units = apply_ignore_rule(report.get("units") or [], rule)
        removed_keys = {u["key"] for u in report.get("units") or []} - \
            {u["key"] for u in units}
        state["dismissed"] = [k for k in state["dismissed"] if k not in removed_keys]
        self.save_data(STATE_KEY, state)
        if report:
            self._save_report(report, units)
        for key in removed_keys:
            self._candidate_cache.pop(key, None)
        return Response(
            success=True,
            message=f"已永久标记存在：{title} {label}，已从结果移除，"
                    "重扫不再提示；可在忽略清单删除恢复",
            data=self._report_data())

    def api_rescan(self, payload: RescanRequest) -> Response[ScanData]:
        """单剧/单合集重新扫描：入串行队列逐个执行，不跑全量。

        旧版固定 job_id="rescan" 排队，连续点多个条目时同 ID 任务互相
        覆盖、无日志无回执地丢失（基线：注册 21 次仅完成 9 次）。现改为
        插件内串行队列 + 每次调度唯一 job_id：重复点同一条目明确回执
        「已在队列」，每个条目执行/失败/跳过都有日志。
        """
        if not self._enabled:
            return Response(success=False, message="插件未启用", data=ScanData(queued=False))
        unit = self._find_unit(payload.unit_key)
        if not unit:
            return Response(success=False, message="条目不存在，请重新扫描",
                            data=ScanData(queued=False))
        if payload.unit_key in self._rescan_queued_keys:
            return Response(success=True,
                            message=f"《{unit.get('title') or ''}》已在重扫队列中",
                            data=ScanData(queued=True))
        self._rescan_queue.append(payload.unit_key)
        self._rescan_queued_keys.add(payload.unit_key)
        position = len(self._rescan_queue)
        self._schedule_rescan_drain()
        logger.info(f"Emby查漏补缺：单项重扫入队 {unit.get('title')}，队列位置 {position}")
        message = ("已开始重新扫描该条目" if position == 1 and not self._is_running()
                   else f"已加入重扫队列（第 {position} 个），将逐个执行")
        return Response(success=True, message=message, data=ScanData(queued=True))

    def _schedule_rescan_drain(self, delay: int = 3, retries: int = 0) -> None:
        if self._rescan_drain_scheduled and retries == 0:
            return
        self._rescan_job_seq += 1
        job_id = f"rescan-drain-{self._rescan_job_seq}"
        scheduled = scheduler_sdk.add_plugin_once_job(
            self.__class__.__name__, job_id,
            lambda: self._run_rescan_queue(retries),
            "Emby查漏补缺单项重扫队列", delay_seconds=delay)
        self._rescan_drain_scheduled = bool(scheduled)
        if not scheduled:
            logger.error("Emby查漏补缺：单项重扫队列调度失败，队列保留待下次点击重试")

    def _run_rescan_queue(self, retries: int = 0) -> None:
        self._rescan_drain_scheduled = False
        if not self._rescan_queue:
            return
        if not self._acquire():
            # 全量扫描/批量订阅占锁：有界等待重试，超时逐项留跳过日志不静默丢
            if retries < 40:
                self._schedule_rescan_drain(delay=15, retries=retries + 1)
                return
            for key in list(self._rescan_queue):
                logger.info(f"Emby查漏补缺：已有任务长时间进行中，跳过单项重扫 {key}")
            self._rescan_queue.clear()
            self._rescan_queued_keys.clear()
            return
        try:
            self._stop_event.clear()
            while self._rescan_queue and not self._stop_event.is_set():
                unit_key = self._rescan_queue.pop(0)
                self._rescan_queued_keys.discard(unit_key)
                self._run_rescan_one(unit_key)
            if self._stop_event.is_set() and self._rescan_queue:
                for key in list(self._rescan_queue):
                    logger.info(f"Emby查漏补缺：重扫队列被停止，跳过单项重扫 {key}")
                self._rescan_queue.clear()
                self._rescan_queued_keys.clear()
        finally:
            if self._progress != "已停止":
                self._progress = ""
            self._lock.release()

    def run_rescan(self, unit_key: str) -> None:
        """直接执行单个重扫（兼容旧调用）；队列路径走 _run_rescan_one。"""
        if not self._acquire():
            logger.info("Emby查漏补缺：已有任务进行中，跳过单项重扫")
            return
        try:
            self._stop_event.clear()
            self._run_rescan_one(unit_key)
        finally:
            if self._progress != "已停止":
                self._progress = ""
            self._lock.release()

    def _mark_unit_stale(self, unit: Dict[str, Any]) -> None:
        """重扫发现条目已不在库中：打 stale 标记保留单元，前端给一键清退。"""
        report = self.get_data(REPORT_KEY) or {}
        units, marked = mark_stale_units(
            report.get("units") or [], unit["kind"], str(unit["tmdb_id"]),
            str(unit.get("collection_id") or ""), self._now())
        if report:
            self._save_report(report, units)
        self._last_error = f"《{unit.get('title')}》已不在库中，已标记待清退"
        logger.info(
            f"Emby查漏补缺：单项重扫发现《{unit.get('title')}》已不在库中，"
            f"标记 {marked} 个单元为待清退（不自动删除）")

    def _run_rescan_one(self, unit_key: str) -> None:
        """执行一个单项重扫（调用方已持有锁）。"""
        try:
            self._last_error = ""
            unit = self._find_unit(unit_key)
            if not unit:
                logger.info(f"Emby查漏补缺：单项重扫跳过，条目已不存在 {unit_key}")
                return
            config = self._config
            subscribed_map = None
            if config["tv_check_mode"] == "subscribed" and unit["kind"] == "tv":
                subscribed_map = self._load_subscriptions()
            reader = EmbyReader()
            libraries = reader.libraries()
            wanted = set(config["libraries"])
            if wanted:
                libraries = [lib for lib in libraries if lib["name"] in wanted]
                if not libraries:
                    raise RuntimeError("配置的媒体库均不存在，单项重扫中止并保留原结果")
            state = self._state()
            ignore_rules = state["ignore_rules"]
            deadline = date.today() - timedelta(days=config["air_buffer_days"])
            stats: Dict[str, Any] = {"series": 0, "series_no_tmdb": 0, "movies": 0,
                                     "movies_no_tmdb": 0, "collections": 0}
            errors: List[str] = []
            self._progress = f"重新扫描 {unit.get('title') or ''}"
            if unit["kind"] == "tv":
                tv_libs = [lib for lib in libraries
                           if lib["collection_type"] in ("tvshows", "")]
                new_units, new_exempt = self._scan_tv(
                    reader, tv_libs, ignore_rules, deadline, subscribed_map,
                    stats, errors, exempt_restored=set(state["exempt_restored"]),
                    only_tmdb_id=str(unit["tmdb_id"]))
                if not stats.get("found"):
                    self._mark_unit_stale(unit)
                    return
                if new_exempt:
                    merged_rules, added, _ = merge_scanner_records(
                        state["ignore_rules"], new_exempt)
                    state["ignore_rules"] = merged_rules
                    logger.info(f"Emby查漏补缺：单项重扫完结自动免检新增 {added} 部")
            else:
                movie_libs = [lib for lib in libraries
                              if lib["collection_type"] in ("movies", "")]
                new_units = self._scan_collections(
                    reader, movie_libs, stats, errors, ignore_rules, deadline,
                    only_collection=(str(unit.get("collection_id") or ""),
                                     unit.get("collection_name") or "",
                                     unit.get("libraries") or []))
                if not stats.get("movies"):
                    self._mark_unit_stale(unit)
                    return
            if self._stop_event.is_set():
                self._progress = "已停止"
                logger.info("Emby查漏补缺：单项重扫被停止，保留原结果")
                return
            if errors:
                raise RuntimeError("；".join(errors[:3]))
            report = self.get_data(REPORT_KEY) or {}
            def _is_target(u):
                if unit["kind"] == "tv":
                    return u.get("kind") == "tv" and \
                        str(u.get("tmdb_id")) == str(unit["tmdb_id"])
                return u.get("kind") == "collection" and \
                    str(u.get("collection_id") or "") == str(unit.get("collection_id") or "")
            old_keys = {u["key"] for u in report.get("units") or [] if _is_target(u)}
            units = merge_rescan_units(
                report.get("units") or [], unit["kind"], str(unit["tmdb_id"]),
                str(unit.get("collection_id") or ""), new_units)
            self._save_report(report, units)
            new_keys = {u["key"] for u in units if _is_target(u)}
            for key in old_keys | new_keys:
                self._candidate_cache.pop(key, None)
            state["dismissed"] = [k for k in state["dismissed"]
                                  if k not in old_keys]
            self.save_data(STATE_KEY, state)
            logger.info(f"Emby查漏补缺：单项重扫完成 {unit.get('title')}，"
                        f"该条目现 {len(new_units)} 项缺失")
        except Exception as err:
            self._last_error = str(err)
            logger.error(f"Emby查漏补缺：单项重扫失败：{err}", exc_info=True)

    def api_revoke_records(self, payload: RevokeRequest) -> Response[ReportData]:
        if not payload.confirmed:
            return Response(success=False, message="未确认，已取消", data=self._report_data())
        state = self._state()
        wanted = {int(x) for x in payload.subscribe_ids}
        # 只撤销本插件记录过的订阅，绝不碰用户手动订阅
        targets = [r for r in state["subscribe_records"]
                   if int(r.get("subscribe_id") or 0) in wanted
                   and r.get("status") != "revoked"]
        if not targets:
            return Response(success=False, message="没有可撤销的本插件订阅记录",
                            data=self._report_data())
        from app.db.subscribe_oper import SubscribeOper
        oper = SubscribeOper()
        revoked, failed = [], []
        for record in targets:
            sid = int(record["subscribe_id"])
            try:
                oper.delete(sid)
                revoked.append(sid)
            except Exception as err:
                logger.error(f"Emby查漏补缺：撤销订阅 {sid} 失败：{err}")
                failed.append(sid)
        # 撤销后保留审计记录并标 revoked，不再直接删记录
        for record in state["subscribe_records"]:
            if int(record.get("subscribe_id") or 0) in set(revoked):
                record["status"] = "revoked"
                record["revoked_at"] = self._now()
        self.save_data(STATE_KEY, state)
        message = f"已撤销 {len(revoked)} 个本插件创建的订阅（不删已下载文件）"
        if failed:
            message += f"，{len(failed)} 个撤销失败"
        return Response(success=bool(revoked), message=message, data=self._report_data())

    def run_scheduled_scan(self) -> None:
        self.run_scan(scheduled=True)

    def run_scan(self, scheduled: bool = False) -> None:
        if not self._acquire():
            logger.info("Emby查漏补缺：已有任务进行中，跳过扫描")
            return
        started = time.time()
        try:
            self._stop_event.clear()
            self._last_error = ""
            config = self._config
            subscribed_map: Optional[Dict[str, Dict[int, int]]] = None
            if config["tv_check_mode"] == "subscribed":
                subscribed_map = self._load_subscriptions()
            reader = EmbyReader()
            libraries = reader.libraries()
            wanted = set(config["libraries"])
            if wanted:
                libraries = [lib for lib in libraries if lib["name"] in wanted]
                if not libraries:
                    raise RuntimeError(
                        f"配置的媒体库 {sorted(wanted)} 在 Emby 中均不存在"
                        "（可能已改名），扫描中止并保留上次报告，请在配置页重新勾选媒体库")
            if not libraries:
                raise RuntimeError("Emby 未返回任何电影/电视剧媒体库，扫描中止并保留上次报告")
            state = self._state()
            ignore_rules = state["ignore_rules"]
            deadline = date.today() - timedelta(days=config["air_buffer_days"])
            units: List[Dict[str, Any]] = []
            errors: List[str] = []
            stats = {"series": 0, "series_no_tmdb": 0, "movies": 0,
                     "movies_no_tmdb": 0, "collections": 0, "timing": {}}
            if config["check_tv"]:
                tv_libs = [lib for lib in libraries
                           if lib["collection_type"] in ("tvshows", "")]
                tv_units, new_exempt = self._scan_tv(
                    reader, tv_libs, ignore_rules, deadline,
                    subscribed_map, stats, errors,
                    exempt_restored=set(state["exempt_restored"]))
                units.extend(tv_units)
                if new_exempt:
                    merged_rules, added, _ = merge_scanner_records(
                        state["ignore_rules"], new_exempt)
                    state["ignore_rules"] = merged_rules
                    stats["completed_exempt_added"] = added
                    logger.info(f"Emby查漏补缺：完结自动免检新增 {added} 部")
            if self._stop_event.is_set():
                self._progress = "已停止"
                logger.info("Emby查漏补缺：扫描被停止，保留上次报告")
                return
            if config["check_collection"]:
                movie_libs = [lib for lib in libraries
                              if lib["collection_type"] in ("movies", "")]
                units.extend(self._scan_collections(reader, movie_libs, stats, errors, ignore_rules, deadline))
            if self._stop_event.is_set():
                self._progress = "已停止"
                logger.info("Emby查漏补缺：扫描被停止，保留上次报告")
                return
            units.sort(key=lambda u: (u["kind"], u["title"], u.get("season") or 0))
            previous = self.get_data(REPORT_KEY) or {}
            previous_missing = {u["key"]: set(u.get("missing") or [])
                                for u in previous.get("units") or []}
            # 通知只报新增：新单元，或已有单元新增的缺集（集级做差）
            new_units = [u for u in units
                         if u["key"] not in previous_missing
                         or set(u.get("missing") or []) - previous_missing[u["key"]]]
            scanned_at = self._now()
            report = {
                "scanned_at": scanned_at,
                "updated_at": scanned_at,
                "duration": round(time.time() - started, 1),
                "libraries": [lib["name"] for lib in libraries],
                "only_subscribed": config["tv_check_mode"] == "subscribed",
                "tv_check_mode": config["tv_check_mode"],
                "stats": stats, "errors": errors,
                "tv_units": sum(1 for u in units if u["kind"] == "tv"),
                "collection_units": sum(1 for u in units if u["kind"] == "collection"),
                "total_missing_episodes": sum(len(u.get("missing") or []) for u in units),
                "limits": {"batch_subscribe_limit": config["batch_subscribe_limit"],
                           "auto_subscribe_limit": config["auto_subscribe_limit"]},
                "units": units,
            }
            self.save_data(REPORT_KEY, report)
            state["dismissed"] = []
            self.save_data(STATE_KEY, state)
            timing = stats.get("timing") or {}
            logger.info(f"Emby查漏补缺：扫描完成，剧集缺失 {report['tv_units']} 季、"
                        f"合集缺片 {report['collection_units']} 部，"
                        f"耗时 {report['duration']} 秒，错误 {len(errors)}；"
                        f"分段 Emby剧集枚举 {timing.get('emby_tv_seconds', 0)}s / "
                        f"TMDB剧集判定 {timing.get('tmdb_tv_seconds', 0)}s / "
                        f"Emby电影枚举 {timing.get('emby_movie_seconds', 0)}s / "
                        f"TMDB合集 {timing.get('tmdb_collection_seconds', 0)}s")
            if config["notify"] and new_units:
                self.post_message(
                    mtype=MessageType.Plugin,
                    title=f"🔍【Emby查漏补缺】新增 {len(new_units)} 项缺失",
                    text=self._notify_new_text(new_units))
            if scheduled and config["auto_subscribe"]:
                self._auto_subscribe(units)
        except Exception as err:
            self._last_error = str(err)
            logger.error(f"Emby查漏补缺：扫描失败：{err}", exc_info=True)
        finally:
            if self._progress != "已停止":
                self._progress = ""
            self._lock.release()

    def _scan_tv(self, reader, libraries, ignore_rules, deadline,
                 subscribed_map, stats, errors, exempt_restored=None,
                 only_tmdb_id=None):
        """返回 (缺失单元, 新完结免检记录)。"""
        _t0 = time.time()
        series: Dict[str, Dict[str, Any]] = {}
        for library in libraries:
            if self._stop_event.is_set():
                break
            self._progress = f"读取 {library['name']}"
            try:
                series_items = reader.items(library, "Series")
                episode_items = reader.items(library, "Episode")
            except Exception as err:
                errors.append(f"{library['name']}：{err}")
                continue
            episodes_by_series: Dict[str, Dict[int, Set[int]]] = {}
            for ep in episode_items:
                series_id = str(ep.get("SeriesId") or "")
                season = int(ep.get("ParentIndexNumber") or 0)
                number = int(ep.get("IndexNumber") or 0)
                end = int(ep.get("IndexNumberEnd") or 0)
                if series_id and number > 0:
                    have = episodes_by_series.setdefault(series_id, {}).setdefault(
                        season, set())
                    # 多集文件（E1-E2 合并）展开覆盖集号，防误报缺集
                    have.update(range(number, max(number, end) + 1))
            # Emby 可能只返回剧集列表中的主条目，而改名残留的重复剧集
            # （如心诉/极限刑诉）分集仍挂在孤立 SeriesId 下。只要该孤立
            # 剧集条目带有 TMDB 身份，就回查并并入列表，避免其分集被漏计。
            series_ids = {str(item.get("Id")) for item in series_items
                          if item.get("Id")}
            for orphan_id in list(episodes_by_series):
                if not orphan_id or orphan_id in series_ids:
                    continue
                meta = reader.item(orphan_id)
                if not meta or not tmdb_id_of(meta):
                    continue
                meta = dict(meta)
                meta["Id"] = str(meta.get("Id") or orphan_id)
                series_items.append(meta)
                series_ids.add(orphan_id)
            for item in series_items:
                tmdb_id = tmdb_id_of(item)
                if not tmdb_id:
                    stats["series_no_tmdb"] += 1
                    continue
                entry = series.setdefault(tmdb_id, {
                    "tmdb_id": tmdb_id,
                    "title": str(item.get("Name") or ""),
                    "year": str(item.get("ProductionYear") or ""),
                    "libraries": [], "existing": {},
                })
                if library["name"] not in entry["libraries"]:
                    entry["libraries"].append(library["name"])
                for season, eps in (episodes_by_series.get(str(item.get("Id"))) or {}).items():
                    entry["existing"].setdefault(season, set()).update(eps)
        stats["series"] = len(series)
        stats.setdefault("timing", {})["emby_tv_seconds"] = round(time.time() - _t0, 1)
        _t1 = time.time()
        if only_tmdb_id:
            stats["found"] = 1 if str(only_tmdb_id) in series else 0
            series = {k: v for k, v in series.items()
                      if k == str(only_tmdb_id)}
        if subscribed_map is not None:
            series = {k: v for k, v in series.items() if k in subscribed_map}
        units: List[Dict[str, Any]] = []
        new_exempt: List[Dict[str, Any]] = []
        done = 0
        pool = ThreadPoolExecutor(max_workers=self._config["concurrency"])
        try:
            futures = {
                pool.submit(self._check_series, entry, ignore_rules, deadline,
                            (subscribed_map or {}).get(entry["tmdb_id"])
                            if subscribed_map is not None else None,
                            exempt_restored or set()): entry
                for entry in series.values()
            }
            for future in as_completed(futures):
                if self._stop_event.is_set():
                    break
                done += 1
                entry = futures[future]
                self._progress = f"查剧集 {done}/{len(series)} {entry['title']}"
                try:
                    series_units, exempt = future.result()
                    units.extend(series_units)
                    if exempt:
                        new_exempt.append(exempt)
                except Exception as err:
                    errors.append(f"{entry['title']}：{err}")
        finally:
            pool.shutdown(wait=not self._stop_event.is_set(), cancel_futures=True)
        stats.setdefault("timing", {})["tmdb_tv_seconds"] = round(time.time() - _t1, 1)
        return units, new_exempt

    def _check_series(self, entry, ignore_rules, deadline,
                      subscribed_seasons, exempt_restored=None):
        """返回 (缺失单元, 完结免检记录或 None)。"""
        tmdb_id = entry["tmdb_id"]
        chain = TmdbChain()
        seasons = chain.tmdb_seasons(tmdbid=int(tmdb_id)) or []
        tmdb_episodes: Dict[int, List[Dict[str, Any]]] = {}
        season_meta: Dict[int, Dict[str, Any]] = {}
        for season in seasons:
            number = int(season.season_number or 0)
            episodes = chain.tmdb_episodes(tmdbid=int(tmdb_id), season=number) or []
            tmdb_episodes[number] = [{
                "episode_number": int(ep.episode_number or 0),
                "air_date": str(ep.air_date or ""),
                "name": str(getattr(ep, "name", "") or ""),
            } for ep in episodes]
            season_meta[number] = {
                "overview": str(getattr(season, "overview", "") or ""),
                "air_date": str(getattr(season, "air_date", "") or ""),
                "poster": poster_url(getattr(season, "poster_path", None)),
                "episode_count": int(getattr(season, "episode_count", 0) or 0),
            }
        rows = judge_series(
            tmdb_id, tmdb_episodes, entry["existing"], ignore_rules, deadline,
            include_specials=self._config["include_specials"],
            subscribed_seasons=subscribed_seasons,
            only_existing_seasons=self._config["tv_check_mode"] == "existing")
        if not rows:
            return [], None
        poster = ""
        overview = ""
        status = ""
        try:
            info = chain.tmdb_info(tmdbid=int(tmdb_id), mtype=MediaType.TV) or {}
            poster = poster_url(info.get("poster_path"))
            overview = str(info.get("overview") or "")
            status = str(info.get("status") or "")
        except Exception:
            pass
        # 完结自动免检（融合缺集扫描，默认关）：已完结且仍有缺集 → 整剧忽略，
        # 不再展示；用户删除该规则后记入 exempt_restored，不再自动加回。
        if (self._config["completed_exempt_enabled"]
                and tmdb_id not in (exempt_restored or set())
                and is_ended_status(status)):
            return [], {
                "key": tmdb_id, "media_id": tmdb_id,
                "title": entry["title"], "year": entry["year"],
                "type": "completed",
                "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            }
        units = []
        for row in rows:
            meta = season_meta.get(row["season"]) or {}
            units.append({
                "key": f"tv:{tmdb_id}:{row['season']}",
                "kind": "tv",
                "tmdb_id": tmdb_id,
                "title": entry["title"], "year": entry["year"],
                # 卡片海报整剧优先：季海报常为 3:4（如 300x400），与 2:3 卡框
                # 不合会 letterbox 留黑边；整剧海报多为标准 2:3，季海报兜底。
                "poster": poster or meta.get("poster") or "",
                "overview": meta.get("overview") or overview,
                "first_air_date": meta.get("air_date") or "",
                "libraries": entry["libraries"],
                "season": row["season"],
                "missing": row["missing"],
                "aired": row["aired"],
                "aired_episodes": row["aired_episodes"],
                "episode_count": meta.get("episode_count") or row["aired"],
                "existing_count": row["existing_count"],
                "whole_season": row["whole_season"],
                "latest_existing": row["latest_existing"],
                "start_episode": row["start_episode"],
                "first_missing": row["first_missing"],
                "subscribe_start_episode": row["subscribe_start_episode"],
                "episode_names": row["episode_names"],
            })
        return units, None

    def _scan_collections(self, reader, libraries, stats, errors, ignore_rules=None,
                          deadline=None, only_collection=None) -> List[Dict[str, Any]]:
        _t0 = time.time()
        owned: Dict[str, Dict[str, Any]] = {}
        for library in libraries:
            if self._stop_event.is_set():
                break
            self._progress = f"读取 {library['name']}"
            try:
                movie_items = reader.items(library, "Movie")
            except Exception as err:
                errors.append(f"{library['name']}：{err}")
                continue
            for item in movie_items:
                tmdb_id = tmdb_id_of(item)
                if not tmdb_id:
                    stats["movies_no_tmdb"] += 1
                    continue
                entry = owned.setdefault(tmdb_id, {
                    "title": str(item.get("Name") or ""), "libraries": []})
                if library["name"] not in entry["libraries"]:
                    entry["libraries"].append(library["name"])
        stats["movies"] = len(owned)
        stats.setdefault("timing", {})["emby_movie_seconds"] = round(time.time() - _t0, 1)
        _t1 = time.time()
        collections: Dict[str, Dict[str, Any]] = {}
        if only_collection:
            cid, cname, clibs = only_collection
            collections[str(cid)] = {"name": cname, "libraries": list(clibs or [])}
            stats["collections"] = 1
            result = self._collection_units(collections, owned, ignore_rules,
                                            deadline, errors)
            stats.setdefault("timing", {})["tmdb_collection_seconds"] = round(time.time() - _t1, 1)
            return result

        def lookup(tmdb_id: str):
            info = TmdbChain().tmdb_info(tmdbid=int(tmdb_id), mtype=MediaType.MOVIE) or {}
            belongs = info.get("belongs_to_collection") or {}
            if belongs.get("id"):
                return str(belongs["id"]), str(belongs.get("name") or "")
            return None

        done = 0
        pool = ThreadPoolExecutor(max_workers=self._config["concurrency"])
        try:
            futures = {pool.submit(lookup, tid): tid for tid in owned}
            for future in as_completed(futures):
                if self._stop_event.is_set():
                    break
                done += 1
                self._progress = f"查合集归属 {done}/{len(owned)}"
                try:
                    found = future.result()
                except Exception as err:
                    errors.append(f"电影 {owned[futures[future]]['title']} 合集查询失败：{err}")
                    continue
                if found:
                    collection_id, name = found
                    entry = collections.setdefault(collection_id, {
                        "name": name, "libraries": []})
                    for lib in owned[futures[future]]["libraries"]:
                        if lib not in entry["libraries"]:
                            entry["libraries"].append(lib)
        finally:
            pool.shutdown(wait=not self._stop_event.is_set(), cancel_futures=True)
        stats["collections"] = len(collections)
        result = self._collection_units(collections, owned, ignore_rules,
                                        deadline, errors)
        stats.setdefault("timing", {})["tmdb_collection_seconds"] = round(time.time() - _t1, 1)
        return result

    def _collection_units(self, collections, owned, ignore_rules,
                          deadline, errors) -> List[Dict[str, Any]]:
        units: List[Dict[str, Any]] = []
        owned_ids = set(owned)
        for collection_id, entry in collections.items():
            if self._stop_event.is_set():
                break
            self._progress = f"查合集 {entry['name']}"
            try:
                parts_info = TmdbChain().tmdb_collection(
                    collection_id=int(collection_id)) or []
            except Exception as err:
                errors.append(f"合集 {entry['name']} 查询失败：{err}")
                continue
            parts = [{
                "tmdb_id": str(getattr(part, "tmdb_id", "") or ""),
                "title": str(getattr(part, "title", "") or ""),
                "year": str(getattr(part, "year", "") or ""),
                "poster": poster_url(getattr(part, "poster_path", None)),
                "overview": str(getattr(part, "overview", "") or ""),
                "release_date": str(getattr(part, "release_date", "") or ""),
            } for part in parts_info]
            for part in collection_missing(parts, owned_ids, today=deadline, ignore_rules=ignore_rules, collection_id=collection_id):
                units.append({
                    "key": f"movie:{part['tmdb_id']}",
                    "kind": "collection",
                    "tmdb_id": part["tmdb_id"],
                    "title": part["title"], "year": part["year"],
                    "poster": part["poster"], "overview": part["overview"],
                    "first_air_date": part["release_date"],
                    "libraries": entry["libraries"],
                    "season": 0, "missing": [], "whole_season": False,
                    "collection_id": collection_id,
                    "collection_name": entry["name"],
                })
        return units

    def _load_subscriptions(self) -> Dict[str, Dict[int, int]]:
        """读 MP 当前订阅：{TMDB ID: {季: 起始集}}，季 0 表示全部季。失败抛错。"""
        from app.db.subscribe_oper import SubscribeOper
        result: Dict[str, Dict[int, int]] = {}
        for sub in SubscribeOper().list() or []:
            media_id = str(getattr(sub, "media_id", "") or "")
            if not media_id.isdigit():
                continue
            source = str(getattr(sub, "media_source", "") or "").lower()
            if source and source not in ("tmdb", "themoviedb"):
                continue
            season = int(getattr(sub, "season", 0) or 0)
            start_episode = int(getattr(sub, "start_episode", 0) or 0) or 1
            result.setdefault(media_id, {})[season] = start_episode
        return result

    async def _search(self, unit: Dict[str, Any]) -> List[Dict[str, Any]]:
        chain = SearchChain()
        mtype = MediaType.TV if unit["kind"] == "tv" else MediaType.MOVIE
        if unit.get("tmdb_id"):
            contexts = await chain.async_search_by_id(
                media_source=MediaSource.TMDB, media_id=str(unit["tmdb_id"]),
                mtype=mtype, season=unit.get("season") or None)
        else:
            contexts = await chain.async_search_by_title(unit["title"], mtype=mtype)
        candidates = []
        for context in contexts or []:
            torrent = context.torrent_info
            title = str(getattr(torrent, "title", "") or "").strip()
            if not title:
                continue
            media_info = getattr(context, "media_info", None)
            media_tmdb = str(getattr(media_info, "tmdb_id", "") or "")
            if unit.get("tmdb_id") and media_tmdb and media_tmdb != str(unit["tmdb_id"]):
                continue
            media_titles = [str(getattr(media_info, attr, "") or "")
                            for attr in ("title", "original_title", "en_title")]
            # 按 ID 搜索时 media_info 是被搜媒体本身，不能证明种子对题；
            # 种子标题必须含完整片名（中文/原名/英文名任一）才放行
            names = [unit["title"]] + media_titles
            if not any(title_matches(name, title) for name in names if name):
                continue
            spec = title_spec(title)
            candidate_id = hashlib.md5(
                f"{unit['key']}|{getattr(torrent, 'site_name', '')}|{title}|{getattr(torrent, 'size', 0)}".encode()
            ).hexdigest()[:16]
            if len(self._candidates) >= 400:
                self._candidates.pop(next(iter(self._candidates)), None)
            self._candidates[candidate_id] = {
                "context": context, "unit_key": unit["key"], "title": title,
                "episodes": unit.get("missing") or []}
            seeders = int(getattr(torrent, "seeders", 0) or 0)
            candidates.append({
                "id": candidate_id,
                "site_name": str(getattr(torrent, "site_name", "") or ""),
                "title": title,
                "size_gb": round(float(getattr(torrent, "size", 0) or 0) / 1024 ** 3, 2),
                "seeders": seeders,
                "resolution": spec["resolution"], "codec": spec["codec"],
                "source": spec["source"], "hdr": spec["hdr"], "cn_sub": spec["cn_sub"],
                "free": float(getattr(torrent, "downloadvolumefactor", 1) or 0) == 0,
                "pack": spec["pack"],
                "score": spec["score"] + min(30, seeders),
            })
        candidates.sort(key=lambda c: (c["score"], c["seeders"]), reverse=True)
        return candidates[: self._config["max_candidates"]]

    def _submit(self, unit_key: str, candidate_id: str) -> Dict[str, Any]:
        if candidate_id in self._submitted_candidates:
            return {"submitted": False, "message": "该资源已提交过，不重复提交"}
        cached = self._candidates.get(candidate_id)
        if not cached:
            return {"submitted": False, "message": "候选已过期，请重新搜索"}
        if cached.get("unit_key") != unit_key:
            return {"submitted": False, "message": "候选与条目不匹配，请重新搜索"}
        unit = self._find_unit(unit_key)
        if not unit:
            return {"submitted": False, "message": "条目不存在，请重新扫描"}
        episodes = set(cached["episodes"]) if unit.get("kind") == "tv" and cached["episodes"] else None
        try:
            download_hash, error_msg = DownloadChain().download_single(
                context=cached["context"], episodes=episodes,
                downloader=self._config["downloader"] or None,
                save_path=self._config["save_path"] or None,
                source="Emby查漏补缺", user_specified=True, return_detail=True)
        except Exception as err:
            logger.error(f"Emby查漏补缺：提交失败：{err}", exc_info=True)
            return {"submitted": False, "message": f"提交失败：{err}"}
        if download_hash:
            self._submitted_candidates.add(candidate_id)
            logger.info(f"Emby查漏补缺：已提交下载 {cached['title']}")
            return {"submitted": True, "message": "已提交下载，MoviePilot 将自动整理入库",
                    "download_hash": str(download_hash)}
        return {"submitted": False, "message": str(error_msg or "下载器未接受该资源")}

    def _subscribe_unit(self, unit: Dict[str, Any], source: str = "Emby查漏补缺",
                        existing_map: Optional[Dict[str, Dict[int, int]]] = None,
                        record: bool = True) -> Dict[str, Any]:
        """建订阅：起始集=首个缺集；已有订阅跳过不重置；新建记入审计记录。"""
        is_tv = unit["kind"] == "tv"
        start_episode = subscribe_start_episode(unit)
        if is_tv and int(unit.get("season") or 0) == 0:
            return {"success": False, "status": "skipped", "subscribe_id": None,
                    "start_episode": start_episode,
                    "message": "特别篇（第 0 季）不支持按季订阅，避免误订整剧，请用搜索补齐"}
        if existing_map is not None:
            seasons = existing_map.get(str(unit["tmdb_id"])) or {}
            if seasons and (not is_tv or int(unit.get("season") or 0) in seasons
                            or 0 in seasons):
                return {"success": True, "status": "skipped",
                        "subscribe_id": None, "start_episode": start_episode,
                        "message": "已有订阅，跳过（不重置）"}
        kwargs: Dict[str, Any] = {}
        if is_tv and start_episode > 1:
            kwargs["start_episode"] = start_episode
        try:
            subscribe_id, message = SubscribeChain().add(
                title=unit["title"], year=str(unit.get("year") or ""),
                mtype=MediaType.TV if is_tv else MediaType.MOVIE,
                season=(unit.get("season") or None) if is_tv else None,
                media_source=MediaSource.TMDB, media_id=str(unit["tmdb_id"]),
                exist_ok=True, source=source, **kwargs)
        except Exception as err:
            logger.error(f"Emby查漏补缺：订阅 {unit['title']} 失败：{err}", exc_info=True)
            return {"success": False, "status": "failed", "subscribe_id": None,
                    "start_episode": start_episode, "message": f"订阅失败：{err}"}
        success = bool(subscribe_id)
        if success and record:
            state = self._state()
            if not any(int(r.get("subscribe_id") or 0) == int(subscribe_id)
                       for r in state["subscribe_records"]):
                state["subscribe_records"].insert(0, {
                    "subscribe_id": int(subscribe_id),
                    "unit_key": unit["key"], "kind": unit["kind"],
                    "tmdb_id": str(unit["tmdb_id"]), "title": unit["title"],
                    "season": int(unit.get("season") or 0),
                    "start_episode": start_episode,
                    "missing_count": len(unit.get("missing") or []),
                    "source": source,
                    "status": "created",
                    "revoked_at": "",
                    "created_at": self._now(),
                })
                state["subscribe_records"] = state["subscribe_records"][:500]
                self.save_data(STATE_KEY, state)
        label = f"，从第 {start_episode} 集起订" if is_tv and start_episode > 1 else ""
        return {"success": success,
                "status": "created" if success else "failed",
                "subscribe_id": subscribe_id, "start_episode": start_episode,
                "message": (message or "订阅已创建") + label if success
                           else (message or "订阅未完成")}

    def _run_subscribe_batch(self, units: List[Dict[str, Any]], limit: int,
                             action: str, source: str) -> Dict[str, Any]:
        """批量/自动订阅统一执行：上限截断、跳过已有、逐项结果、审计回执。"""
        selected, truncated = cap_units(units, limit)
        try:
            existing_map = self._load_subscriptions()
        except Exception as err:
            logger.error(f"Emby查漏补缺：读取现有订阅失败，{action}中止：{err}")
            existing_map = None
        items = []
        created = skipped = failed = 0
        for unit in selected:
            if self._stop_event.is_set():
                break
            self._progress = f"{action} {self._unit_label(unit)}"
            result = self._subscribe_unit(unit, source=source,
                                          existing_map=existing_map)
            if result["status"] == "created":
                created += 1
                if existing_map is not None:
                    existing_map.setdefault(str(unit["tmdb_id"]), {})[
                        int(unit.get("season") or 0)] = result["start_episode"] or 1
            elif result["status"] == "skipped":
                skipped += 1
            else:
                failed += 1
            items.append({"unit_key": unit["key"], "label": self._unit_label(unit),
                          "status": result["status"], "message": result["message"],
                          "start_episode": result["start_episode"]})
        summary = {
            "action": action, "total": len(units), "limit": limit,
            "processed": len(items), "created": created, "skipped": skipped,
            "failed": failed, "truncated": truncated, "items": items,
            "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        state = self._state()
        state["last_action"] = summary
        self.save_data(STATE_KEY, state)
        logger.info(f"Emby查漏补缺：{action}完成，共 {len(units)} 项，上限 {limit}，"
                    f"新建 {created}，跳过已有 {skipped}，失败 {failed}，"
                    f"超出上限 {truncated}")
        if self._config["notify"] and (created or failed or truncated):
            self.post_message(
                mtype=MessageType.Plugin,
                title=f"🔔【Emby查漏补缺】{action}完成",
                text=self._notify_subscribe_text(created, skipped, failed, truncated))
        return summary

    def run_subscribe_all(self, keys: Optional[List[str]] = None) -> None:
        if not self._acquire():
            logger.info("Emby查漏补缺：已有任务进行中，跳过批量订阅")
            return
        try:
            self._stop_event.clear()
            report = self.get_data(REPORT_KEY) or {}
            dismissed = set(self._state()["dismissed"])
            units = [u for u in report.get("units") or []
                     if u["key"] not in dismissed
                     and (not keys or u["key"] in set(keys))]
            self._run_subscribe_batch(
                units, self._config["batch_subscribe_limit"],
                "批量订阅", "Emby查漏补缺批量订阅")
        finally:
            self._progress = ""
            self._lock.release()

    def _auto_subscribe(self, units: List[Dict[str, Any]]) -> None:
        """定时扫描后自动给缺失季建订阅（首个缺集起订、单轮上限）。已持有扫描锁。"""
        tv_units = [u for u in units if u["kind"] == "tv"]
        self._run_subscribe_batch(
            tv_units, self._config["auto_subscribe_limit"],
            "自动订阅", "Emby查漏补缺自动订阅")

    @staticmethod
    def _notify_new_text(new_units: List[Dict[str, Any]]) -> str:
        """扫描新增缺失通知正文：汇总一行 + 最多 10 行明细，超出折叠。"""
        tv = [u for u in new_units if u.get("kind") == "tv"]
        coll = [u for u in new_units if u.get("kind") != "tv"]
        parts = []
        if tv:
            parts.append(f"剧集 {len(tv)} 季")
        if coll:
            parts.append(f"合集 {len(coll)} 部")
        if tv:
            parts.append(f"共缺 {sum(len(u.get('missing') or []) for u in tv)} 集")
        lines = ["📊 " + " · ".join(parts)]
        for unit in new_units[:10]:
            if unit.get("kind") == "tv":
                whole = "（整季）" if unit.get("whole_season") else ""
                lines.append(f"📺 {unit['title']} S{unit.get('season') or 0:02d} "
                             f"缺 {len(unit.get('missing') or [])} 集{whole}")
            else:
                lines.append(f"🎬 {unit.get('collection_name') or '合集'} "
                             f"缺《{unit['title']}》")
        if len(new_units) > 10:
            lines.append(f"…等共 {len(new_units)} 项，详情见插件页")
        return "\n".join(lines)

    @staticmethod
    def _notify_subscribe_text(created: int, skipped: int, failed: int,
                               truncated: int) -> str:
        """订阅完成通知正文：只显示非零项。"""
        parts = []
        if created:
            parts.append(f"✅ 新建 {created}")
        if skipped:
            parts.append(f"⏭️ 跳过已有 {skipped}")
        if failed:
            parts.append(f"❌ 失败 {failed}")
        if truncated:
            parts.append(f"⚠️ 超限 {truncated} 留待下次")
        return " · ".join(parts)

    @staticmethod
    def _unit_label(unit: Dict[str, Any]) -> str:
        if unit["kind"] == "tv":
            missing = unit.get("missing") or []
            return (f"{unit['title']} S{unit.get('season') or 0:02d} "
                    f"缺 {len(missing)} 集")
        return f"{unit.get('collection_name') or '合集'} 缺《{unit['title']}》"

    def _report_data(self) -> ReportData:
        report = self.get_data(REPORT_KEY)
        state = self._state()
        if report:
            dismissed = set(state["dismissed"])
            report = recount_report({**report, "units": [
                u for u in report.get("units") or [] if u["key"] not in dismissed]})
        queued = len(self._rescan_queue)
        return ReportData(
            running=self._is_running() or queued > 0,
            progress=self._progress or (f"重扫队列等待 {queued} 个" if queued else ""),
            last_error=self._last_error, report=report,
            ignore_rules=state["ignore_rules"],
            limits={"batch_subscribe_limit": self._config["batch_subscribe_limit"],
                    "auto_subscribe_limit": self._config["auto_subscribe_limit"],
                    "auto_subscribe": self._config["auto_subscribe"]},
            last_action=state["last_action"],
            subscribe_records=state["subscribe_records"])

    def _state(self) -> Dict[str, Any]:
        state = self.get_data(STATE_KEY) or {}
        last_action = state.get("last_action")
        return {
            "ignore_rules": normalize_ignore_rules(state.get("ignore_rules")),
            "dismissed": [str(k) for k in state.get("dismissed") or []],
            "last_action": last_action if isinstance(last_action, dict) else None,
            "subscribe_records": normalize_subscribe_records(
                state.get("subscribe_records")),
            "exempt_restored": sorted({
                str(x) for x in state.get("exempt_restored") or []
                if str(x).isdigit()}),
            # scanner_merge 为融合期残留字段，已无读取方，迁移时移除
        }

    def _find_unit(self, unit_key: str) -> Optional[Dict[str, Any]]:
        report = self.get_data(REPORT_KEY) or {}
        return next((u for u in report.get("units") or [] if u["key"] == unit_key), None)

    def _queue(self, job_id: str, func, name: str) -> bool:
        if self._is_running():
            return False
        return bool(scheduler_sdk.add_plugin_once_job(
            self.__class__.__name__, job_id, func, name, delay_seconds=3))

    def _acquire(self) -> bool:
        if self._lock is None:
            self._lock = threading.Lock()
        return self._lock.acquire(blocking=False)

    def _is_running(self) -> bool:
        return bool(self._lock and self._lock.locked())
