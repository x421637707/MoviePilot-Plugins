"""洗版管理：按画质阈值扫描 Emby 媒体库，一键搜索更优版本并提交 MoviePilot 下载。

移植自 Muvyo「洗版管理」核心并结合 MoviePilot 实际治理：不达标扫描（增量
缓存、二级分类规则）、勾选/一键/定时洗版（单次总量上限、单季上限、预览
确认、逐项回执）、提交冷却窗口与重试、放弃/恢复标记、洗版历史、完结剧
整季包优先（默认关）。插件本身不删除、不移动任何媒体文件，新版本入库与
旧版本替换由 MoviePilot 下载整理链完成；多版本保留/淘汰处置涉及删文件，
本插件不自动执行。
"""

from __future__ import annotations

import asyncio
import hashlib
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from apscheduler.triggers.cron import CronTrigger
from pydantic import BaseModel, Field

from app.chain.download import DownloadChain
from app.chain.search import SearchChain
from app.schemas import Response
from app.schemas.types import MediaSource, MediaType, MessageType
from app.sdk import scheduler as scheduler_sdk
from app.sdk.logging import logger
from app.sdk.plugin import _PluginBase

from .scanner import (
    DEFAULT_CONFIG, EmbyReader, annotate_unit_specsub, effective_rule,
    extract_spec, fingerprint,
    is_season_pack, judge, normalize_config, plan_batch, resolution_tier,
    rule_summary,
    spec_score, threshold_hash, title_matches, title_season, title_spec,
    unit_require_specsub, unit_wash_state,
)

SCAN_JOB_ID = "scan"
WASH_JOB_ID = "wash"
REPORT_KEY = "report"
CACHE_KEY = "scan_cache"
STATE_KEY = "state"


class ScanData(BaseModel):
    queued: bool = Field(description="是否已加入队列")
    total: int = 0
    eligible: int = 0
    will_submit: int = 0
    truncated: int = 0
    limit: int = 0


class ReportData(BaseModel):
    running: bool = False
    progress: str = ""
    washing: bool = False
    report: Optional[Dict[str, Any]] = None
    ignored: List[str] = Field(default_factory=list)
    history: List[Dict[str, Any]] = Field(default_factory=list)
    last_action: Optional[Dict[str, Any]] = None
    limits: Dict[str, Any] = Field(default_factory=dict)


class UnitRequest(BaseModel):
    unit_key: str


class IgnoreRequest(BaseModel):
    unit_key: str
    remove: bool = False


class SubmitRequest(BaseModel):
    unit_key: str
    candidate_id: str
    confirmed: bool = False


class WashAllRequest(BaseModel):
    confirmed: bool = False
    # scope 必须显式：selected=勾选的 keys（空选择拒绝，不等于全部）；
    # all=全部待洗版单元（仍受单次总量上限截断）。
    scope: str = "selected"
    keys: List[str] = Field(default_factory=list)
    only_failed: bool = False


class PreviewRequest(BaseModel):
    scope: str = "selected"
    keys: List[str] = Field(default_factory=list)
    only_failed: bool = False


class HistoryResetRequest(BaseModel):
    unit_key: str
    confirmed: bool = False


class HistoryData(BaseModel):
    history: List[Dict[str, Any]] = Field(default_factory=list)


class OptionsData(BaseModel):
    server: str = ""
    libraries: List[Dict[str, Any]] = Field(default_factory=list)
    config: Dict[str, Any] = Field(default_factory=dict)
    error: str = ""


class MediaWashManager(_PluginBase):
    """洗版管理插件主类。"""

    plugin_name = "洗版管理"
    plugin_desc = "按全局或二级分类画质规则扫描媒体库不达标条目，勾选/一键/定时搜索更优版本并提交 MoviePilot 下载整理（单次总量上限与预览回执护栏）。"
    plugin_icon = "Emby_A.png"
    plugin_version = "1.2.4"
    plugin_label = "媒体库,洗版,Emby"
    plugin_author = "x421637707"
    author_url = "https://github.com/x421637707"
    plugin_config_prefix = "mediawashmanager_"
    plugin_order = 63
    auth_level = 1

    _enabled = False
    _config: Dict[str, Any]
    _stop_event: Optional[threading.Event] = None
    _lock: Optional[threading.Lock] = None
    _progress = ""
    _washing = False
    _candidates: Dict[str, Dict[str, Any]] = {}

    def __init__(self) -> None:
        super().__init__()
        self._config = normalize_config(None)
        self._candidates = {}

    def init_plugin(self, config: Optional[dict] = None) -> None:
        self.stop_service()
        self._config = normalize_config(config or {})
        self._enabled = self._config["enabled"]
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._progress = ""
        if self._config["onlyonce"]:
            self._config["onlyonce"] = False
            self.update_config(dict(self._config))
            if self._enabled:
                self._queue(SCAN_JOB_ID, self.run_scan, "洗版管理扫描")

    def get_state(self) -> bool:
        return self._enabled

    @staticmethod
    def get_command() -> List[Dict[str, Any]]:
        return []

    def get_api(self) -> List[Dict[str, Any]]:
        return [
            {"path": "/scan", "endpoint": self.api_scan, "methods": ["POST"], "auth": "bear",
             "summary": "立即扫描", "response_model": Response[ScanData]},
            {"path": "/report", "endpoint": self.api_report, "methods": ["GET"], "auth": "bear",
             "summary": "查询洗版报告", "response_model": Response[ReportData]},
            {"path": "/options", "endpoint": self.api_options, "methods": ["GET"], "auth": "bear",
             "summary": "媒体库与配置", "response_model": Response[OptionsData]},
            {"path": "/candidates", "endpoint": self.api_candidates, "methods": ["POST"], "auth": "bear",
             "summary": "搜索候选", "response_model": Response[Dict[str, Any]]},
            {"path": "/submit", "endpoint": self.api_submit, "methods": ["POST"], "auth": "bear",
             "summary": "提交候选下载", "response_model": Response[Dict[str, Any]]},
            {"path": "/wash_preview", "endpoint": self.api_wash_preview, "methods": ["POST"], "auth": "bear",
             "summary": "批量洗版预览（dry-run，不提交）", "response_model": Response[Dict[str, Any]]},
            {"path": "/wash_all", "endpoint": self.api_wash_all, "methods": ["POST"], "auth": "bear",
             "summary": "一键/勾选洗版", "response_model": Response[ScanData]},
            {"path": "/ignore", "endpoint": self.api_ignore, "methods": ["POST"], "auth": "bear",
             "summary": "放弃/恢复洗版", "response_model": Response[ReportData]},
            {"path": "/history", "endpoint": self.api_history, "methods": ["GET"], "auth": "bear",
             "summary": "洗版历史", "response_model": Response[HistoryData]},
            {"path": "/history/clear", "endpoint": self.api_history_clear, "methods": ["POST"], "auth": "bear",
             "summary": "清空历史", "response_model": Response[HistoryData]},
            {"path": "/history/reset", "endpoint": self.api_history_reset, "methods": ["POST"], "auth": "bear",
             "summary": "重置单项已提交标记（允许重洗）", "response_model": Response[ReportData]},
        ]

    def get_service(self) -> List[Dict[str, Any]]:
        if not self._enabled:
            return []
        services = []
        for key, func, name in (("scan_cron", self.run_scan, "洗版管理定时扫描"),
                                ("wash_cron", lambda: self.run_wash_all(source="auto"),
                                 "洗版管理定时自动洗版")):
            expr = self._config.get(key)
            if not expr:
                continue
            try:
                trigger = CronTrigger.from_crontab(expr)
            except ValueError as err:
                logger.error(f"洗版管理：{key} cron 无效：{err}")
                continue
            services.append({"id": f"{self.__class__.__name__}.{key}", "name": name,
                             "trigger": trigger, "func": func, "kwargs": {}})
        return services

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
        for job_id in (SCAN_JOB_ID, WASH_JOB_ID):
            try:
                scheduler_sdk.remove_plugin_once_job(self.__class__.__name__, job_id)
            except Exception:
                pass

    def api_scan(self) -> Response[ScanData]:
        if not self._enabled:
            return Response(success=False, message="插件未启用", data=ScanData(queued=False))
        queued = self._queue(SCAN_JOB_ID, self.run_scan, "洗版管理扫描")
        return Response(success=queued, message="已开始扫描" if queued else "扫描正在进行",
                        data=ScanData(queued=queued))

    def _limits(self) -> Dict[str, Any]:
        return {"batch_wash_limit": self._config["batch_wash_limit"],
                "auto_wash_limit": self._config["auto_wash_limit"],
                "retry_window_days": self._config["retry_window_days"],
                "season_cap": self._config["season_cap"],
                "whole_season_wash": self._config["whole_season_wash"]}

    def _load_specsub_records(self) -> List[Dict[str, Any]]:
        """跨插件读特效字幕记录映射；读不到 fail-open 返回空。

        映射为空/插件未装时判定与旧版一致，不报错、不新增不达标。
        """
        try:
            records = self.get_data("records", plugin_id="SpecSubTracker")
        except Exception as err:
            logger.warning(f"洗版管理：读取特效字幕记录映射失败，本轮按无映射判定：{err}")
            return []
        return records if isinstance(records, list) else []

    def _annotate(self, unit: Dict[str, Any],
                  records: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        if records is None:
            records = self._load_specsub_records()
        return annotate_unit_specsub(
            unit, records, self._config.get("specsub_bonus", 80))

    def api_report(self) -> Response[ReportData]:
        state = self._state()
        report = self.get_data(REPORT_KEY)
        if report:
            # 富化副本：每单元带洗版状态与库内已知特效三信号，不改存档
            report = dict(report)
            window = self._config["retry_window_days"]
            records = self._load_specsub_records()
            report["units"] = [
                {**self._annotate(unit, records), "wash_state": unit_wash_state(
                    state["history"], unit.get("key", ""), window)}
                for unit in report.get("units") or []]
        history = []
        for record in state["history"][:50]:
            item = dict(record)
            if record.get("status") == "submitted":
                ws = unit_wash_state(state["history"], record.get("unit_key", ""),
                                     self._config["retry_window_days"])
                item["retry_after"] = ws["retry_after"]
                item["cooling"] = ws["state"] == "recent_submitted"
            history.append(item)
        return Response(success=True, data=ReportData(
            running=self._is_running(), progress=self._progress, washing=self._washing,
            report=report, ignored=state["ignored"], history=history,
            last_action=state.get("last_action"), limits=self._limits()))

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
        try:
            candidates = asyncio.run(self._search(unit))
        except Exception as err:
            logger.error(f"洗版管理：搜索候选失败：{err}", exc_info=True)
            return Response(success=False, message=f"搜索失败：{err}", data={})
        # 硬门槛过滤明示计数：非特效候选仍列出（标不可提交），不静默消失
        filtered = sum(1 for c in candidates if c.get("specsub_blocked"))
        return Response(success=True, data={
            "unit": unit, "candidates": candidates,
            "require_specsub": unit_require_specsub(self._config, unit),
            "specsub_filtered_count": filtered})

    def api_submit(self, payload: SubmitRequest) -> Response[Dict[str, Any]]:
        if not payload.confirmed:
            return Response(success=False, message="未确认，已取消", data={})
        if not self._enabled:
            return Response(success=False, message="插件未启用", data={})
        result = self._submit(payload.unit_key, payload.candidate_id, source="manual")
        return Response(success=result["submitted"], message=result["message"], data=result)

    def _plan(self, scope: str, keys: List[str], only_failed: bool,
              limit: int) -> Dict[str, Any]:
        report = self.get_data(REPORT_KEY) or {}
        state = self._state()
        return plan_batch(report.get("units") or [], state["ignored"],
                          state["history"], self._config,
                          keys=None if scope == "all" else list(keys or []),
                          only_failed=only_failed, limit=limit,
                          subscribed=self._load_subscriptions(),
                          downloading_titles=self._load_downloading_titles())

    def api_wash_preview(self, payload: PreviewRequest) -> Response[Dict[str, Any]]:
        """批量洗版 dry-run 预览：只算计划，不搜索、不提交。"""
        if payload.scope not in ("all", "selected"):
            return Response(success=False, message="scope 无效", data={})
        if payload.scope == "selected" and not payload.keys:
            return Response(success=False,
                            message="未选择条目，已取消（空选择不会洗版全部）", data={})
        plan = self._plan(payload.scope, payload.keys, payload.only_failed,
                          self._config["batch_wash_limit"])
        return Response(success=True, data=plan)

    def api_wash_all(self, payload: WashAllRequest) -> Response[ScanData]:
        if not payload.confirmed:
            return Response(success=False, message="未确认，已取消", data=ScanData(queued=False))
        if not self._enabled:
            return Response(success=False, message="插件未启用", data=ScanData(queued=False))
        if payload.scope not in ("all", "selected"):
            return Response(success=False, message="scope 无效", data=ScanData(queued=False))
        if payload.scope == "selected" and not payload.keys:
            return Response(success=False,
                            message="未选择条目，已取消（空选择不会洗版全部）",
                            data=ScanData(queued=False))
        plan = self._plan(payload.scope, payload.keys, payload.only_failed,
                          self._config["batch_wash_limit"])
        keys = None if payload.scope == "all" else list(payload.keys)
        queued = self._queue(
            WASH_JOB_ID,
            lambda: self.run_wash_all(keys=keys, source="batch",
                                      only_failed=payload.only_failed),
            "洗版管理批量洗版")
        message = (f"已开始批量洗版：共 {plan['total']} 项，可处理 {plan['eligible']} 项，"
                   f"本次最多提交 {plan['will_submit']} 项"
                   + (f"，超出上限 {plan['truncated']} 项留待下次" if plan["truncated"] else "")
                   ) if queued else "已有任务进行中"
        return Response(success=queued, message=message,
                        data=ScanData(queued=queued, total=plan["total"],
                                      eligible=plan["eligible"],
                                      will_submit=plan["will_submit"],
                                      truncated=plan["truncated"],
                                      limit=plan["limit"]))

    def api_ignore(self, payload: IgnoreRequest) -> Response[ReportData]:
        state = self._state()
        ignored = set(state["ignored"])
        if payload.remove:
            ignored.discard(payload.unit_key)
        else:
            ignored.add(payload.unit_key)
        state["ignored"] = sorted(ignored)
        self.save_data(STATE_KEY, state)
        return self.api_report()

    def api_history(self) -> Response[HistoryData]:
        return Response(success=True, data=HistoryData(history=self._state()["history"]))

    def api_history_clear(self) -> Response[HistoryData]:
        state = self._state()
        state["history"] = []
        self.save_data(STATE_KEY, state)
        return Response(success=True, data=HistoryData(history=[]))

    def api_history_reset(self, payload: HistoryResetRequest) -> Response[ReportData]:
        """重置单项已提交标记：删该单元 submitted 历史，允许立即重洗。

        只动插件自己的历史记录，不动下载任务与媒体文件。
        """
        if not payload.confirmed:
            return Response(success=False, message="未确认，已取消",
                            data=self.api_report().data)
        state = self._state()
        before = len(state["history"])
        state["history"] = [h for h in state["history"]
                            if not (h.get("unit_key") == payload.unit_key
                                    and h.get("status") == "submitted")]
        removed = before - len(state["history"])
        self.save_data(STATE_KEY, state)
        logger.info(f"洗版管理：重置已提交标记 {payload.unit_key}，删除 {removed} 条")
        return self.api_report()

    def run_scan(self) -> None:
        if not self._acquire():
            logger.info("洗版管理：已有任务进行中，跳过扫描")
            return
        started = time.time()
        try:
            self._stop_event.clear()
            reader = EmbyReader()
            libraries = reader.libraries()
            wanted = set(self._config["libraries"])
            if wanted:
                libraries = [lib for lib in libraries if lib["name"] in wanted]
            cache = self.get_data(CACHE_KEY) or {}
            thash = threshold_hash(self._config)
            if cache.get("threshold") != thash:
                cache = {"threshold": thash, "items": {}}
            cached_items = cache.get("items") or {}
            new_cache: Dict[str, Any] = {}
            units: Dict[str, Dict[str, Any]] = {}
            total = below = no_info = cache_hits = skipped_items = 0
            skipped_libraries: List[str] = []
            errors: List[str] = []
            for library in libraries:
                if self._stop_event.is_set():
                    logger.info("洗版管理：扫描被停止，保留上次报告")
                    return
                self._progress = library["name"]
                rule = effective_rule(self._config, library["name"])
                try:
                    items = reader.items(library)
                except Exception as err:
                    errors.append(f"{library['name']}：{err}")
                    continue
                if not rule["wash_enabled"]:
                    # 分类规则关闭洗版：整库跳过，只计数不判定、不进待洗版列表
                    total += len(items)
                    skipped_items += len(items)
                    skipped_libraries.append(library["name"])
                    continue
                series_status: Dict[str, str] = {}
                if library.get("collection_type") == "tvshows":
                    try:
                        series_status = reader.series_status(library)
                    except Exception as err:
                        logger.warning(f"洗版管理：读取 {library['name']} 剧集状态失败"
                                       f"（完结标记未知）：{err}")
                for item in items:
                    total += 1
                    spec = extract_spec(item)
                    fp = fingerprint(item, spec)
                    hit = cached_items.get(str(item.get("Id")))
                    if hit and hit.get("fp") == fp:
                        reasons = hit.get("reasons") or []
                        cache_hits += 1
                    else:
                        reasons = judge(spec, rule,
                                        "tv" if item.get("Type") == "Episode" else "movie")
                    new_cache[str(item.get("Id"))] = {"fp": fp, "reasons": reasons}
                    if reasons == ["无媒体信息"]:
                        no_info += 1
                        continue
                    if not reasons:
                        continue
                    below += 1
                    self._add_unit(units, library, item, spec, reasons, rule,
                                   series_status.get(str(item.get("SeriesId") or ""), ""))
            previous = self.get_data(REPORT_KEY) or {}
            previous_keys = {u["key"] for u in previous.get("units") or []}
            unit_list = sorted(units.values(), key=lambda u: (u["title"], u["season"]))
            new_units = [u for u in unit_list if u["key"] not in previous_keys]
            report = {
                "scanned_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "duration": round(time.time() - started, 1),
                "libraries": [lib["name"] for lib in libraries],
                "total": total, "below": below, "no_info": no_info,
                "cache_hits": cache_hits, "errors": errors,
                "skipped_libraries": skipped_libraries,
                "skipped_items": skipped_items,
                "category_rules": self._config["category_rules"],
                "units": unit_list,
            }
            self.save_data(REPORT_KEY, report)
            self.save_data(CACHE_KEY, {"threshold": thash, "items": new_cache})
            logger.info(f"洗版管理：扫描完成 {total} 个文件，{below} 个不达标，"
                        f"{len(unit_list)} 部/季待洗版，缓存命中 {cache_hits}，"
                        f"分类关闭跳过 {skipped_items} 个（{skipped_libraries}），"
                        f"耗时 {report['duration']} 秒")
            if self._config["notify"] and new_units:
                lines = [f"{u['title']}{' S%02d' % u['season'] if u['season'] else ''}："
                         f"{u['episode_count']} 个不达标" for u in new_units[:20]]
                self.post_message(mtype=MessageType.Plugin,
                                  title=f"【洗版管理】新增 {len(new_units)} 部/季待洗版",
                                  text="\n".join(lines))
        except Exception as err:
            logger.error(f"洗版管理：扫描失败：{err}", exc_info=True)
        finally:
            self._progress = ""
            self._lock.release()

    def _add_unit(self, units, library, item, spec, reasons, rule=None,
                  series_status: str = "") -> None:
        is_tv = item.get("Type") == "Episode"
        season = int(item.get("ParentIndexNumber") or 0) if is_tv else 0
        episode = int(item.get("IndexNumber") or 0) if is_tv else 0
        title = str(item.get("SeriesName") or item.get("Name") or "未知")
        provider_ids = item.get("ProviderIds") or {}
        tmdb_id = str(provider_ids.get("Tmdb") or provider_ids.get("tmdb") or "")
        key = f"{'tv' if is_tv else 'movie'}:{tmdb_id or title}:{season}"
        rule = rule or effective_rule(self._config, library["name"])
        unit = units.setdefault(key, {
            "key": key, "kind": "tv" if is_tv else "movie", "title": title,
            "year": item.get("ProductionYear") or "", "season": season,
            "tmdb_id": tmdb_id if tmdb_id.isdigit() else "",
            "library": library["name"], "libraries": [],
            "rule_library": library["name"] if rule["source"] == "category" else "",
            "rule_source": rule["source"], "rule_summary": rule_summary(rule),
            "require_specsub": bool(rule.get("require_specsub")),
            "rule_summaries": [],
            "episodes": [], "episode_count": 0, "file_count": 0,
            "series_status": series_status,
            "ended": series_status.lower() == "ended",
            "reasons": [], "spec": spec,
            "score": spec_score(spec, self._config.get("specsub_bonus", 80)),
        })
        if series_status and not unit.get("series_status"):
            unit["series_status"] = series_status
            unit["ended"] = series_status.lower() == "ended"
        # 同一片在多个库都有副本时合并为一个单元，库与规则摘要并列展示
        if library["name"] not in unit["libraries"]:
            unit["libraries"].append(library["name"])
        label = (f"{library['name']}分类规则：{rule_summary(rule)}"
                 if rule["source"] == "category"
                 else f"全局规则：{rule_summary(rule)}")
        if label not in unit["rule_summaries"]:
            unit["rule_summaries"].append(label)
        if rule["source"] == "category" and not unit["rule_library"]:
            unit["rule_library"] = library["name"]
            unit["rule_source"] = "category"
            unit["rule_summary"] = rule_summary(rule)
        if rule.get("require_specsub"):
            unit["require_specsub"] = True
        if episode:
            unit["episodes"].append(episode)
        unit["file_count"] += 1
        for reason in reasons:
            if reason not in unit["reasons"]:
                unit["reasons"].append(reason)
        bonus = self._config.get("specsub_bonus", 80)
        if spec_score(spec, bonus) < unit["score"]:
            unit["spec"] = spec
            unit["score"] = spec_score(spec, bonus)
        unit["episodes"] = sorted(set(unit["episodes"]))
        # 集数按去重集号计（多库副本不重复计数触发单季上限）；电影记 1 部
        unit["episode_count"] = len(unit["episodes"]) if is_tv else 1

    async def _search(self, unit: Dict[str, Any]) -> List[Dict[str, Any]]:
        chain = SearchChain()
        mtype = MediaType.TV if unit["kind"] == "tv" else MediaType.MOVIE
        if unit.get("tmdb_id"):
            contexts = await chain.async_search_by_id(
                media_source=MediaSource.TMDB, media_id=str(unit["tmdb_id"]),
                mtype=mtype, season=unit["season"] or None)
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
            if unit.get("tmdb_id") and media_tmdb == str(unit["tmdb_id"]):
                pass  # TMDB ID 一致即视为匹配，种子标题语言不限
            elif not any(title_matches(unit["title"], title, mt) for mt in media_titles):
                continue
            # 季号明确标注且与目标季不一致的候选直接丢弃（防 S2 包洗 S1）
            cand_season = title_season(title)
            if (unit.get("kind") == "tv" and cand_season
                    and int(unit.get("season") or 0)
                    and cand_season != int(unit["season"])):
                continue
            # 标签解析扩围到副标题+标签（TorrentInfo.description/labels，
            # 与 MP 过滤规则同一匹配面）；特效加分用配置权重
            spec = title_spec(title,
                              str(getattr(torrent, "description", "") or ""),
                              getattr(torrent, "labels", None),
                              self._config.get("specsub_bonus", 80))
            pack = bool(unit.get("kind") == "tv"
                        and is_season_pack(title, int(unit.get("season") or 0)))
            candidate_id = hashlib.md5(
                f"{getattr(torrent, 'site_name', '')}|{title}|{getattr(torrent, 'size', 0)}".encode()
            ).hexdigest()[:16]
            if len(self._candidates) >= 400:
                self._candidates.pop(next(iter(self._candidates)), None)
            self._candidates[candidate_id] = {
                "context": context, "unit_key": unit["key"], "title": title,
                "episodes": unit["episodes"], "pack": pack,
                "specsub": bool(spec.get("specsub")),
                "site_name": str(getattr(torrent, "site_name", "") or ""),
                "size_gb": round(float(getattr(torrent, "size", 0) or 0) / 1024 ** 3, 2)}
            seeders = int(getattr(torrent, "seeders", 0) or 0)
            # 体积上限过滤（Muvyo 同款）：整季/多集包按集数折算单集体积
            size_gb = round(float(getattr(torrent, "size", 0) or 0) / 1024 ** 3, 2)
            if unit.get("kind") == "tv":
                cap = float(self._config.get("max_episode_size_gb") or 0)
                cap_total = cap * max(1, len(unit.get("episodes") or [])) if cap else 0
            else:
                cap_total = float(self._config.get("max_movie_size_gb") or 0)
            over_size = bool(cap_total and size_gb > cap_total)
            # 不得降级：候选分辨率档低于现有档位时自动洗版不选（手动仍可见）
            downgrade = bool(spec["height"] and resolution_tier(spec["height"])
                             < resolution_tier((unit.get("spec") or {}).get("height"),
                                               (unit.get("spec") or {}).get("width")))
            # 完结整季洗版开启且该剧已完结：整季包优先（仍须更优+有种）
            pack_bonus = 50 if (pack and self._config["whole_season_wash"]
                                and unit.get("ended")) else 0
            candidates.append({
                "id": candidate_id,
                "site_name": str(getattr(torrent, "site_name", "") or ""),
                "title": title,
                "size_gb": round(float(getattr(torrent, "size", 0) or 0) / 1024 ** 3, 2),
                "seeders": seeders,
                "resolution": spec["resolution"], "codec": spec["codec"],
                "source": spec["source"], "hdr": spec["hdr"], "cn_sub": spec["cn_sub"],
                "dv": bool(spec.get("dv")), "specsub": bool(spec.get("specsub")),
                "gz_official": bool(spec.get("gz_official")),
                "high_bitrate": bool(spec.get("high_bitrate")),
                # 分类规则硬门槛：非特效候选标不可提交（仍列出明示）
                "specsub_blocked": bool(
                    unit_require_specsub(self._config, unit)
                    and not spec.get("specsub")),
                "free": float(getattr(torrent, "downloadvolumefactor", 1) or 0) == 0,
                "pack": pack, "over_size": over_size, "downgrade": downgrade,
                "score": spec["score"] + min(30, seeders) + pack_bonus,
                "upgrade": spec["score"] > int(unit.get("score") or 0),
            })
        candidates.sort(key=lambda c: (c["upgrade"], c["score"], c["seeders"]), reverse=True)
        return candidates[: self._config["max_candidates"]]

    def _submit(self, unit_key: str, candidate_id: str,
                source: str = "batch") -> Dict[str, Any]:
        cached = self._candidates.get(candidate_id)
        if not cached:
            return {"submitted": False, "message": "候选已过期，请重新搜索"}
        if cached.get("unit_key") != unit_key:
            return {"submitted": False, "message": "候选与条目不匹配，请重新搜索"}
        unit = self._find_unit(unit_key) or {}
        # 分类规则硬门槛守卫：非特效候选不提交、不写历史/冷却标记
        if unit and unit_require_specsub(self._config, unit) \
                and not cached.get("specsub"):
            return {"submitted": False,
                    "message": "该库分类规则要求特效字幕候选，此候选非特效字幕，已拦截"}
        whole_season = bool(self._config["whole_season_wash"] and unit.get("ended")
                            and cached.get("pack"))
        episodes = None if whole_season else (
            set(cached["episodes"]) if unit.get("kind") == "tv" and cached["episodes"] else None)
        extra = {"source": source, "site": cached.get("site_name", ""),
                 "size_gb": cached.get("size_gb", 0), "pack": bool(cached.get("pack"))}
        try:
            download_hash, error_msg = DownloadChain().download_single(
                context=cached["context"], episodes=episodes,
                downloader=self._config["downloader"] or None,
                save_path=self._config["save_path"] or None,
                source="洗版管理", user_specified=True, return_detail=True)
        except Exception as err:
            logger.error(f"洗版管理：提交失败：{err}", exc_info=True)
            self._record(unit, cached["title"], "failed", str(err), extra)
            return {"submitted": False, "message": f"提交失败：{err}"}
        if download_hash:
            self._record(unit, cached["title"], "submitted", str(download_hash),
                         {**extra, "download_hash": str(download_hash)})
            logger.info(f"洗版管理：已提交洗版 {cached['title']}")
            return {"submitted": True, "message": "已提交下载，MoviePilot 将自动整理入库",
                    "download_hash": str(download_hash)}
        self._record(unit, cached["title"], "failed", str(error_msg or "下载器未接受"), extra)
        return {"submitted": False, "message": str(error_msg or "下载器未接受该资源")}

    def _load_subscriptions(self) -> Optional[set]:
        """读 MP 当前订阅 {(TMDB ID, 季)}；查不到返回 None（计划里明示未检查）。

        已有订阅的季 MP 本就在追更/洗版，批量自动洗版跳过防重复提交；
        单项手动提交是用户显式选择，不受此限。
        """
        try:
            from app.db.subscribe_oper import SubscribeOper
            result = set()
            for sub in SubscribeOper().list() or []:
                media_id = str(getattr(sub, "media_id", "") or "")
                if not media_id.isdigit():
                    continue
                source = str(getattr(sub, "media_source", "") or "").lower()
                if source and source not in ("tmdb", "themoviedb"):
                    continue
                result.add((media_id, int(getattr(sub, "season", 0) or 0)))
            return result
        except Exception as err:
            logger.warning(f"洗版管理：读取现有订阅失败，本轮未做订阅去重检查：{err}")
            return None

    def _load_downloading_titles(self) -> Optional[List[str]]:
        """读 MP 进行中下载的种子标题；查不到返回 None（计划里明示未检查）。"""
        try:
            torrents = DownloadChain().downloading()
        except Exception as err:
            logger.warning(f"洗版管理：读取进行中下载失败，本轮未做下载去重检查：{err}")
            return None
        if torrents is None:
            return []
        if not isinstance(torrents, (list, tuple)):
            logger.warning("洗版管理：进行中下载返回结构未知，本轮未做下载去重检查")
            return None
        titles = []
        for torrent in torrents:
            title = ""
            if isinstance(torrent, dict):
                title = str(torrent.get("title") or torrent.get("name") or "")
            else:
                title = str(getattr(torrent, "title", "")
                            or getattr(torrent, "name", "") or "")
            if title:
                titles.append(title)
        return titles

    def run_wash_all(self, keys: Optional[List[str]] = None, source: str = "auto",
                     only_failed: bool = False) -> None:
        """批量/定时洗版：计划截断后逐项执行，逐项回执存 last_action。

        keys=None 为全部单元（定时与一键全部）；勾选批量传显式 keys，
        空选择已在 API 层拒绝。单次总量上限：手动 batch_wash_limit、
        定时 auto_wash_limit，超出截断留待下次并在回执/通知明示。
        """
        if not self._acquire():
            logger.info("洗版管理：已有任务进行中，跳过自动洗版")
            return
        self._washing = True
        try:
            if self._stop_event is not None:
                self._stop_event.clear()
            report = self.get_data(REPORT_KEY) or {}
            units = report.get("units") or []
            if not units:
                logger.info("洗版管理：无洗版报告，先执行扫描")
                self._lock.release()
                self.run_scan()
                if not self._acquire():
                    return
                report = self.get_data(REPORT_KEY) or {}
                units = report.get("units") or []
            records = self._load_specsub_records()
            units = [self._annotate(unit, records) for unit in units]
            limit = (self._config["auto_wash_limit"] if source == "auto"
                     else self._config["batch_wash_limit"])
            state = self._state()
            plan = plan_batch(units, state["ignored"], state["history"],
                              self._config, keys=keys, only_failed=only_failed,
                              limit=limit, subscribed=self._load_subscriptions(),
                              downloading_titles=self._load_downloading_titles())
            by_key = {u["key"]: u for u in units}
            items: List[Dict[str, Any]] = []
            submitted = skipped = failed = 0
            for item in plan["items"]:
                if item["status"] != "eligible":
                    # 计划层跳过/截断也进回执明示，不再静默
                    if item["status"] == "truncated":
                        items.append({**item, "message": item["reason"]})
                    else:
                        skipped += 1
                        items.append({**item, "message": item["reason"]})
                    continue
                unit = by_key[item["unit_key"]]
                if self._stop_event is not None and self._stop_event.is_set():
                    skipped += 1
                    items.append({**item, "status": "skipped",
                                  "message": "任务被停止，未处理"})
                    continue
                self._progress = f"洗版 {unit['title']}"
                try:
                    candidates = asyncio.run(self._search(unit))
                except Exception as err:
                    failed += 1
                    self._record(unit, "", "failed", f"搜索失败：{err}",
                                 {"source": source})
                    items.append({**item, "status": "failed",
                                  "message": f"搜索失败：{err}"})
                    continue
                best = next((c for c in candidates
                             if c["upgrade"] and c["seeders"] > 0
                             and not c.get("over_size")
                             and not c.get("downgrade")
                             and not c.get("specsub_blocked")), None)
                if not best:
                    skipped += 1
                    blocked = sum(1 for c in candidates
                                  if c.get("specsub_blocked"))
                    if item.get("require_specsub") and blocked:
                        reason = (f"分类规则要求特效字幕，无特效候选"
                                  f"（过滤 {blocked} 个非特效候选）")
                    else:
                        reason = "未找到更优版本候选"
                    self._record(unit, "", "skipped", reason,
                                 {"source": source})
                    items.append({**item, "status": "skipped",
                                  "message": reason})
                    continue
                result = self._submit(unit["key"], best["id"], source=source)
                if result["submitted"]:
                    submitted += 1
                    items.append({**item, "status": "submitted",
                                  "message": best["title"]})
                else:
                    failed += 1
                    items.append({**item, "status": "failed",
                                  "message": result["message"]})
            summary = {
                "action": "定时自动洗版" if source == "auto" else "批量洗版",
                "source": source, "only_failed": bool(only_failed),
                "total": plan["total"], "eligible": plan["eligible"],
                "limit": limit, "will_submit": plan["will_submit"],
                "truncated": plan["truncated"],
                "subscriptions_checked": plan["subscriptions_checked"],
                "downloads_checked": plan["downloads_checked"],
                "submitted": submitted, "skipped": skipped, "failed": failed,
                "items": items,
                "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            }
            state = self._state()
            state["last_action"] = summary
            self.save_data(STATE_KEY, state)
            logger.info(f"洗版管理：{summary['action']}完成，共 {plan['total']} 项，"
                        f"可处理 {plan['eligible']} 项，上限 {limit}，提交 {submitted}，"
                        f"跳过 {skipped}，失败 {failed}，超出上限 {plan['truncated']} 项留待下次")
            if self._config["notify"] and (submitted or failed or plan["truncated"]):
                self.post_message(
                    mtype=MessageType.Plugin, title="【洗版管理】自动洗版完成",
                    text=(f"提交 {submitted} 部/季，跳过 {skipped}，失败 {failed}"
                          + (f"，超出单次上限 {plan['truncated']} 项留待下次"
                             if plan["truncated"] else "")))
        except Exception as err:
            logger.error(f"洗版管理：自动洗版失败：{err}", exc_info=True)
        finally:
            self._washing = False
            self._progress = ""
            try:
                self._lock.release()
            except RuntimeError:
                pass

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

    def _find_unit(self, unit_key: str) -> Optional[Dict[str, Any]]:
        report = self.get_data(REPORT_KEY) or {}
        unit = next((u for u in report.get("units") or [] if u["key"] == unit_key), None)
        # 候选 upgrade 对比用标注后评分（库内已知特效计加分保护存量）
        return self._annotate(unit) if unit else None

    def _state(self) -> Dict[str, Any]:
        state = self.get_data(STATE_KEY) or {}
        return {"ignored": list(state.get("ignored") or []),
                "history": list(state.get("history") or []),
                "last_action": state.get("last_action")}

    def _record(self, unit: Dict[str, Any], candidate_title: str, status: str,
                detail: str, extra: Optional[Dict[str, Any]] = None) -> None:
        state = self._state()
        record = {
            "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "unit_key": unit.get("key", ""), "title": unit.get("title", ""),
            "season": unit.get("season", 0), "candidate": candidate_title,
            "status": status, "detail": detail,
        }
        if extra:
            record.update(extra)
        state["history"].insert(0, record)
        state["history"] = state["history"][:500]
        self.save_data(STATE_KEY, state)
