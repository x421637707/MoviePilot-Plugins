"""查漏补缺：扫描 Emby 缺季/缺集与电影合集缺片，联动 MP 搜索与订阅补齐。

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
    judge_series, normalize_config, normalize_ignore_rules, poster_url,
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


class DismissRequest(BaseModel):
    unit_key: str


class OptionsData(BaseModel):
    server: str = ""
    libraries: List[Dict[str, Any]] = Field(default_factory=list)
    config: Dict[str, Any] = Field(default_factory=dict)
    error: str = ""


class MediaGapFinder(_PluginBase):
    """查漏补缺插件主类。"""

    plugin_name = "查漏补缺"
    plugin_desc = "对比媒体库与 TMDB 资料找剧集缺季缺集、电影合集缺片，支持永久忽略（含合集）、只查订阅中的季、批量/自动订阅上限护栏与订阅记录撤销，并联动 MoviePilot 搜索下载与订阅补齐。"
    plugin_icon = "Emby_A.png"
    plugin_version = "1.1.0"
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

    def __init__(self) -> None:
        super().__init__()
        self._config = normalize_config(None)
        self._candidates = {}
        self._candidate_cache = {}
        self._submitted_candidates = set()

    def init_plugin(self, config: Optional[dict] = None) -> None:
        self.stop_service()
        self._config = normalize_config(config or {})
        self._enabled = self._config["enabled"]
        if self._stop_event is None:
            self._stop_event = threading.Event()
        if self._lock is None:
            self._lock = threading.Lock()
        self._progress = ""
        if self._config["onlyonce"]:
            self._config["onlyonce"] = False
            self.update_config(dict(self._config))
            if self._enabled:
                self._queue(SCAN_JOB_ID, self.run_scan, "查漏补缺扫描")

    def get_state(self) -> bool:
        return self._enabled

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
            {"path": "/candidates", "endpoint": self.api_candidates, "methods": ["POST"], "auth": "bear",
             "summary": "MP 搜索候选", "response_model": Response[Dict[str, Any]]},
            {"path": "/submit", "endpoint": self.api_submit, "methods": ["POST"], "auth": "bear",
             "summary": "提交候选下载", "response_model": Response[Dict[str, Any]]},
            {"path": "/subscribe", "endpoint": self.api_subscribe, "methods": ["POST"], "auth": "bear",
             "summary": "MP 订阅补齐", "response_model": Response[Dict[str, Any]]},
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
             "summary": "标记存在/删除（仅本次）", "response_model": Response[ReportData]},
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
            logger.error(f"查漏补缺：scan_cron 无效：{err}")
            return []
        return [{"id": f"{self.__class__.__name__}.scan_cron", "name": "查漏补缺定时扫描",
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
        queued = self._queue(SCAN_JOB_ID, self.run_scan, "查漏补缺扫描")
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
            logger.error(f"查漏补缺：搜索候选失败：{err}", exc_info=True)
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
            "查漏补缺批量订阅")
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
            units = apply_ignore_rule(report["units"], rule)
            report = {**report, "units": units,
                      "tv_units": sum(1 for u in units if u["kind"] == "tv"),
                      "collection_units": sum(1 for u in units if u["kind"] == "collection"),
                      "total_missing_episodes": sum(len(u.get("missing") or []) for u in units)}
            self.save_data(REPORT_KEY, report)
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
        state["ignore_rules"] = [r for r in state["ignore_rules"] if r["key"] not in keys]
        self.save_data(STATE_KEY, state)
        return Response(success=True, message="忽略规则已删除，下次扫描恢复检查",
                        data=self._report_data())

    def api_dismiss(self, payload: DismissRequest) -> Response[ReportData]:
        state = self._state()
        if payload.unit_key not in state["dismissed"]:
            state["dismissed"].append(payload.unit_key)
        self.save_data(STATE_KEY, state)
        return Response(success=True,
                        message="已从本次结果移除，下次扫描仍会出现（永久忽略请用忽略规则）",
                        data=self._report_data())

    def api_revoke_records(self, payload: RevokeRequest) -> Response[ReportData]:
        if not payload.confirmed:
            return Response(success=False, message="未确认，已取消", data=self._report_data())
        state = self._state()
        wanted = {int(x) for x in payload.subscribe_ids}
        # 只撤销本插件记录过的订阅，绝不碰用户手动订阅
        targets = [r for r in state["subscribe_records"]
                   if int(r.get("subscribe_id") or 0) in wanted]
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
                logger.error(f"查漏补缺：撤销订阅 {sid} 失败：{err}")
                failed.append(sid)
        state["subscribe_records"] = [
            r for r in state["subscribe_records"]
            if int(r.get("subscribe_id") or 0) not in set(revoked)]
        self.save_data(STATE_KEY, state)
        message = f"已撤销 {len(revoked)} 个本插件创建的订阅（不删已下载文件）"
        if failed:
            message += f"，{len(failed)} 个撤销失败"
        return Response(success=bool(revoked), message=message, data=self._report_data())

    def run_scheduled_scan(self) -> None:
        self.run_scan(scheduled=True)

    def run_scan(self, scheduled: bool = False) -> None:
        if not self._acquire():
            logger.info("查漏补缺：已有任务进行中，跳过扫描")
            return
        started = time.time()
        try:
            self._stop_event.clear()
            self._last_error = ""
            config = self._config
            subscribed_map: Optional[Dict[str, Dict[int, int]]] = None
            if config["only_subscribed"]:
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
                     "movies_no_tmdb": 0, "collections": 0}
            if config["check_tv"]:
                tv_libs = [lib for lib in libraries
                           if lib["collection_type"] in ("tvshows", "")]
                units.extend(self._scan_tv(reader, tv_libs, ignore_rules, deadline,
                                           subscribed_map, stats, errors))
            if self._stop_event.is_set():
                self._progress = "已停止"
                logger.info("查漏补缺：扫描被停止，保留上次报告")
                return
            if config["check_collection"]:
                movie_libs = [lib for lib in libraries
                              if lib["collection_type"] in ("movies", "")]
                units.extend(self._scan_collections(reader, movie_libs, stats, errors, ignore_rules, deadline))
            if self._stop_event.is_set():
                self._progress = "已停止"
                logger.info("查漏补缺：扫描被停止，保留上次报告")
                return
            units.sort(key=lambda u: (u["kind"], u["title"], u.get("season") or 0))
            previous = self.get_data(REPORT_KEY) or {}
            previous_keys = {u["key"] for u in previous.get("units") or []}
            new_units = [u for u in units if u["key"] not in previous_keys]
            report = {
                "scanned_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "duration": round(time.time() - started, 1),
                "libraries": [lib["name"] for lib in libraries],
                "only_subscribed": bool(config["only_subscribed"]),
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
            logger.info(f"查漏补缺：扫描完成，剧集缺失 {report['tv_units']} 季、"
                        f"合集缺片 {report['collection_units']} 部，"
                        f"耗时 {report['duration']} 秒，错误 {len(errors)}")
            if config["notify"] and new_units:
                lines = [self._unit_label(u) for u in new_units[:20]]
                self.post_message(
                    mtype=MessageType.Plugin,
                    title=f"【查漏补缺】新增 {len(new_units)} 项缺失",
                    text="\n".join(lines))
            if scheduled and config["auto_subscribe"]:
                self._auto_subscribe(units)
        except Exception as err:
            self._last_error = str(err)
            logger.error(f"查漏补缺：扫描失败：{err}", exc_info=True)
        finally:
            if self._progress != "已停止":
                self._progress = ""
            self._lock.release()

    def _scan_tv(self, reader, libraries, ignore_rules, deadline,
                 subscribed_map, stats, errors) -> List[Dict[str, Any]]:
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
        if subscribed_map is not None:
            series = {k: v for k, v in series.items() if k in subscribed_map}
        units: List[Dict[str, Any]] = []
        done = 0
        pool = ThreadPoolExecutor(max_workers=self._config["concurrency"])
        try:
            futures = {
                pool.submit(self._check_series, entry, ignore_rules, deadline,
                            (subscribed_map or {}).get(entry["tmdb_id"])
                            if subscribed_map is not None else None): entry
                for entry in series.values()
            }
            for future in as_completed(futures):
                if self._stop_event.is_set():
                    break
                done += 1
                entry = futures[future]
                self._progress = f"查剧集 {done}/{len(series)} {entry['title']}"
                try:
                    units.extend(future.result())
                except Exception as err:
                    errors.append(f"{entry['title']}：{err}")
        finally:
            pool.shutdown(wait=not self._stop_event.is_set(), cancel_futures=True)
        return units

    def _check_series(self, entry, ignore_rules, deadline,
                      subscribed_seasons) -> List[Dict[str, Any]]:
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
            subscribed_seasons=subscribed_seasons)
        if not rows:
            return []
        poster = ""
        overview = ""
        try:
            info = chain.tmdb_info(tmdbid=int(tmdb_id), mtype=MediaType.TV) or {}
            poster = poster_url(info.get("poster_path"))
            overview = str(info.get("overview") or "")
        except Exception:
            pass
        units = []
        for row in rows:
            meta = season_meta.get(row["season"]) or {}
            units.append({
                "key": f"tv:{tmdb_id}:{row['season']}",
                "kind": "tv",
                "tmdb_id": tmdb_id,
                "title": entry["title"], "year": entry["year"],
                "poster": meta.get("poster") or poster,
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
        return units

    def _scan_collections(self, reader, libraries, stats, errors, ignore_rules=None, deadline=None) -> List[Dict[str, Any]]:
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
        collections: Dict[str, Dict[str, Any]] = {}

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
                source="查漏补缺", user_specified=True, return_detail=True)
        except Exception as err:
            logger.error(f"查漏补缺：提交失败：{err}", exc_info=True)
            return {"submitted": False, "message": f"提交失败：{err}"}
        if download_hash:
            self._submitted_candidates.add(candidate_id)
            logger.info(f"查漏补缺：已提交下载 {cached['title']}")
            return {"submitted": True, "message": "已提交下载，MoviePilot 将自动整理入库",
                    "download_hash": str(download_hash)}
        return {"submitted": False, "message": str(error_msg or "下载器未接受该资源")}

    def _subscribe_unit(self, unit: Dict[str, Any], source: str = "查漏补缺",
                        existing_map: Optional[Dict[str, Dict[int, int]]] = None,
                        record: bool = True) -> Dict[str, Any]:
        """建订阅：起始集=首个缺集；已有订阅跳过不重置；新建记入审计记录。"""
        is_tv = unit["kind"] == "tv"
        start_episode = subscribe_start_episode(unit)
        if is_tv and int(unit.get("season") or 0) == 0:
            return {"success": False, "status": "skipped", "subscribe_id": None,
                    "start_episode": start_episode,
                    "message": "特别篇（第 0 季）不支持按季订阅，避免误订整剧，请用 MP 搜索补齐"}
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
            logger.error(f"查漏补缺：订阅 {unit['title']} 失败：{err}", exc_info=True)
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
                    "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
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
            logger.error(f"查漏补缺：读取现有订阅失败，{action}中止：{err}")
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
        logger.info(f"查漏补缺：{action}完成，共 {len(units)} 项，上限 {limit}，"
                    f"新建 {created}，跳过已有 {skipped}，失败 {failed}，"
                    f"超出上限 {truncated}")
        if self._config["notify"] and (created or failed or truncated):
            self.post_message(
                mtype=MessageType.Plugin, title=f"【查漏补缺】{action}完成",
                text=(f"新建 {created} 项，跳过已有 {skipped} 项，失败 {failed} 项"
                      + (f"，超出单次上限 {truncated} 项留待下次" if truncated else "")))
        return summary

    def run_subscribe_all(self, keys: Optional[List[str]] = None) -> None:
        if not self._acquire():
            logger.info("查漏补缺：已有任务进行中，跳过批量订阅")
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
                "批量订阅", "查漏补缺批量订阅")
        finally:
            self._progress = ""
            self._lock.release()

    def _auto_subscribe(self, units: List[Dict[str, Any]]) -> None:
        """定时扫描后自动给缺失季建订阅（首个缺集起订、单轮上限）。已持有扫描锁。"""
        tv_units = [u for u in units if u["kind"] == "tv"]
        self._run_subscribe_batch(
            tv_units, self._config["auto_subscribe_limit"],
            "自动订阅", "查漏补缺自动订阅")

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
            report = {**report, "units": [u for u in report.get("units") or []
                                          if u["key"] not in dismissed]}
        return ReportData(
            running=self._is_running(), progress=self._progress,
            last_error=self._last_error, report=report,
            ignore_rules=state["ignore_rules"],
            limits={"batch_subscribe_limit": self._config["batch_subscribe_limit"],
                    "auto_subscribe_limit": self._config["auto_subscribe_limit"],
                    "auto_subscribe": self._config["auto_subscribe"]},
            last_action=state["last_action"],
            subscribe_records=state["subscribe_records"])

    def _state(self) -> Dict[str, Any]:
        state = self.get_data(STATE_KEY) or {}
        records = []
        for record in state.get("subscribe_records") or []:
            if isinstance(record, dict) and str(record.get("subscribe_id") or "").isdigit():
                records.append(record)
        last_action = state.get("last_action")
        return {
            "ignore_rules": normalize_ignore_rules(state.get("ignore_rules")),
            "dismissed": [str(k) for k in state.get("dismissed") or []],
            "last_action": last_action if isinstance(last_action, dict) else None,
            "subscribe_records": records[:500],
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
