"""洗版管理：按画质阈值扫描 Emby 媒体库，一键搜索更优版本并提交 MoviePilot 下载。

移植自 Muvyo「洗版管理」一期核心：不达标扫描（增量缓存）、一键/定时自动洗版
（单季上限保护）、放弃/恢复标记、洗版历史。插件本身不删除、不移动任何媒体文件，
新版本入库与旧版本替换由 MoviePilot 下载整理链完成。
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
    DEFAULT_CONFIG, EmbyReader, effective_rule, extract_spec, fingerprint,
    judge, normalize_config, rule_summary, spec_score, threshold_hash,
    title_matches, title_spec,
)

SCAN_JOB_ID = "scan"
WASH_JOB_ID = "wash"
REPORT_KEY = "report"
CACHE_KEY = "scan_cache"
STATE_KEY = "state"


class ScanData(BaseModel):
    queued: bool = Field(description="是否已加入队列")


class ReportData(BaseModel):
    running: bool = False
    progress: str = ""
    washing: bool = False
    report: Optional[Dict[str, Any]] = None
    ignored: List[str] = Field(default_factory=list)
    history: List[Dict[str, Any]] = Field(default_factory=list)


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
    plugin_desc = "按全局或二级分类画质规则扫描媒体库不达标条目，一键/定时自动搜索更优版本并提交 MoviePilot 下载整理。"
    plugin_icon = "Emby_A.png"
    plugin_version = "1.1.0"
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
            {"path": "/wash_all", "endpoint": self.api_wash_all, "methods": ["POST"], "auth": "bear",
             "summary": "一键洗版", "response_model": Response[ScanData]},
            {"path": "/ignore", "endpoint": self.api_ignore, "methods": ["POST"], "auth": "bear",
             "summary": "放弃/恢复洗版", "response_model": Response[ReportData]},
            {"path": "/history", "endpoint": self.api_history, "methods": ["GET"], "auth": "bear",
             "summary": "洗版历史", "response_model": Response[HistoryData]},
            {"path": "/history/clear", "endpoint": self.api_history_clear, "methods": ["POST"], "auth": "bear",
             "summary": "清空历史", "response_model": Response[HistoryData]},
        ]

    def get_service(self) -> List[Dict[str, Any]]:
        if not self._enabled:
            return []
        services = []
        for key, func, name in (("scan_cron", self.run_scan, "洗版管理定时扫描"),
                                ("wash_cron", self.run_wash_all, "洗版管理定时自动洗版")):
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

    def api_report(self) -> Response[ReportData]:
        state = self._state()
        return Response(success=True, data=ReportData(
            running=self._is_running(), progress=self._progress, washing=self._washing,
            report=self.get_data(REPORT_KEY), ignored=state["ignored"],
            history=state["history"][:50]))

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
        unit = self._find_unit(payload.unit_key)
        if not unit:
            return Response(success=False, message="条目不存在，请重新扫描", data={})
        try:
            candidates = asyncio.run(self._search(unit))
        except Exception as err:
            logger.error(f"洗版管理：搜索候选失败：{err}", exc_info=True)
            return Response(success=False, message=f"搜索失败：{err}", data={})
        return Response(success=True, data={"unit": unit, "candidates": candidates})

    def api_submit(self, payload: SubmitRequest) -> Response[Dict[str, Any]]:
        if not payload.confirmed:
            return Response(success=False, message="未确认，已取消", data={})
        result = self._submit(payload.unit_key, payload.candidate_id)
        return Response(success=result["submitted"], message=result["message"], data=result)

    def api_wash_all(self, payload: WashAllRequest) -> Response[ScanData]:
        if not payload.confirmed:
            return Response(success=False, message="未确认，已取消", data=ScanData(queued=False))
        if not self._enabled:
            return Response(success=False, message="插件未启用", data=ScanData(queued=False))
        queued = self._queue(WASH_JOB_ID, self.run_wash_all, "洗版管理一键洗版")
        return Response(success=queued, message="已开始一键洗版" if queued else "已有任务进行中",
                        data=ScanData(queued=queued))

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
                for item in items:
                    total += 1
                    spec = extract_spec(item)
                    fp = fingerprint(item, spec)
                    hit = cached_items.get(str(item.get("Id")))
                    if hit and hit.get("fp") == fp:
                        reasons = hit.get("reasons") or []
                        cache_hits += 1
                    else:
                        reasons = judge(spec, rule)
                    new_cache[str(item.get("Id"))] = {"fp": fp, "reasons": reasons}
                    if reasons == ["无媒体信息"]:
                        no_info += 1
                        continue
                    if not reasons:
                        continue
                    below += 1
                    self._add_unit(units, library, item, spec, reasons, rule)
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

    def _add_unit(self, units, library, item, spec, reasons, rule=None) -> None:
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
            "rule_summaries": [],
            "episodes": [], "episode_count": 0,
            "reasons": [], "spec": spec, "score": spec_score(spec),
        })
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
        if episode:
            unit["episodes"].append(episode)
        unit["episode_count"] += 1
        for reason in reasons:
            if reason not in unit["reasons"]:
                unit["reasons"].append(reason)
        if spec_score(spec) < unit["score"]:
            unit["spec"] = spec
            unit["score"] = spec_score(spec)
        unit["episodes"] = sorted(set(unit["episodes"]))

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
            spec = title_spec(title)
            candidate_id = hashlib.md5(
                f"{getattr(torrent, 'site_name', '')}|{title}|{getattr(torrent, 'size', 0)}".encode()
            ).hexdigest()[:16]
            if len(self._candidates) >= 400:
                self._candidates.pop(next(iter(self._candidates)), None)
            self._candidates[candidate_id] = {"context": context, "unit_key": unit["key"],
                                              "title": title, "episodes": unit["episodes"]}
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
                "score": spec["score"] + min(30, seeders),
                "upgrade": spec["score"] > int(unit.get("score") or 0),
            })
        candidates.sort(key=lambda c: (c["upgrade"], c["score"], c["seeders"]), reverse=True)
        return candidates[: self._config["max_candidates"]]

    def _submit(self, unit_key: str, candidate_id: str) -> Dict[str, Any]:
        cached = self._candidates.get(candidate_id)
        if not cached:
            return {"submitted": False, "message": "候选已过期，请重新搜索"}
        unit = self._find_unit(unit_key) or {}
        episodes = set(cached["episodes"]) if unit.get("kind") == "tv" and cached["episodes"] else None
        try:
            download_hash, error_msg = DownloadChain().download_single(
                context=cached["context"], episodes=episodes,
                downloader=self._config["downloader"] or None,
                save_path=self._config["save_path"] or None,
                source="洗版管理", user_specified=True, return_detail=True)
        except Exception as err:
            logger.error(f"洗版管理：提交失败：{err}", exc_info=True)
            self._record(unit, cached["title"], "failed", str(err))
            return {"submitted": False, "message": f"提交失败：{err}"}
        if download_hash:
            self._record(unit, cached["title"], "submitted", str(download_hash))
            logger.info(f"洗版管理：已提交洗版 {cached['title']}")
            return {"submitted": True, "message": "已提交下载，MoviePilot 将自动整理入库",
                    "download_hash": str(download_hash)}
        self._record(unit, cached["title"], "failed", str(error_msg or "下载器未接受"))
        return {"submitted": False, "message": str(error_msg or "下载器未接受该资源")}

    def run_wash_all(self) -> None:
        if not self._acquire():
            logger.info("洗版管理：已有任务进行中，跳过自动洗版")
            return
        self._washing = True
        try:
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
            state = self._state()
            ignored = set(state["ignored"])
            done_keys = {h["unit_key"] for h in state["history"] if h.get("status") == "submitted"}
            cap = self._config["season_cap"]
            submitted = skipped = failed = 0
            for unit in units:
                if self._stop_event.is_set():
                    break
                if unit["key"] in ignored or unit["key"] in done_keys:
                    continue
                if unit["kind"] == "tv" and cap and unit["episode_count"] > cap:
                    skipped += 1
                    self._record(unit, "", "skipped",
                                 f"单季不达标 {unit['episode_count']} 集超过上限 {cap}，跳过自动洗版")
                    continue
                self._progress = f"洗版 {unit['title']}"
                try:
                    candidates = asyncio.run(self._search(unit))
                except Exception as err:
                    failed += 1
                    self._record(unit, "", "failed", f"搜索失败：{err}")
                    continue
                best = next((c for c in candidates if c["upgrade"] and c["seeders"] > 0), None)
                if not best:
                    skipped += 1
                    self._record(unit, "", "skipped", "未找到更优版本候选")
                    continue
                result = self._submit(unit["key"], best["id"])
                if result["submitted"]:
                    submitted += 1
                else:
                    failed += 1
            logger.info(f"洗版管理：自动洗版完成，提交 {submitted}，跳过 {skipped}，失败 {failed}")
            if self._config["notify"] and (submitted or failed):
                self.post_message(mtype=MessageType.Plugin, title="【洗版管理】自动洗版完成",
                                  text=f"提交 {submitted} 部/季，跳过 {skipped}，失败 {failed}")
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
        return next((u for u in report.get("units") or [] if u["key"] == unit_key), None)

    def _state(self) -> Dict[str, Any]:
        state = self.get_data(STATE_KEY) or {}
        return {"ignored": list(state.get("ignored") or []),
                "history": list(state.get("history") or [])}

    def _record(self, unit: Dict[str, Any], candidate_title: str, status: str, detail: str) -> None:
        state = self._state()
        state["history"].insert(0, {
            "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "unit_key": unit.get("key", ""), "title": unit.get("title", ""),
            "season": unit.get("season", 0), "candidate": candidate_title,
            "status": status, "detail": detail,
        })
        state["history"] = state["history"][:500]
        self.save_data(STATE_KEY, state)
