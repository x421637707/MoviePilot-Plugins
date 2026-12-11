"""媒体库洗版助手：按 MoviePilot 过滤规则组体检媒体库文件的规格档位。

插件只读取媒体服务器条目与媒体流信息，复用宿主自带的过滤规则引擎判定每个文件
处于规则组的哪一档，用于发现可洗版条目与特效字幕覆盖情况。洗版动作不移动、不删除、
不替换任何文件，只把选中的候选提交给 MoviePilot 下载链，由宿主完成下载与自动整理。
"""

from __future__ import annotations

import hashlib
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from apscheduler.triggers.cron import CronTrigger

from app.chain.download import DownloadChain
from app.chain.search import SearchChain
from app.domain.context import Context
from app.runtime.config import settings
from app.schemas import Response
from app.schemas.types import MediaSource, MediaType, MessageType
from app.sdk import scheduler as scheduler_sdk
from app.sdk.logging import logger
from app.sdk.plugin import _PluginBase
from app.sdk.services import MediaServerHelper, RuleHelper

try:
    from app.sdk.services import DownloaderHelper
except ImportError:  # noqa: BLE001 - 旧宿主未导出下载器助手时以下拉回退
    DownloaderHelper = None  # type: ignore[assignment]

from .media_server import MediaServerClient, MediaServerError
from .rule_map import (
    LIBRARY_SUB_RULES,
    normalize_library_rule_map,
    resolve_rule_group_with_source,
)
from .models import (
    BatchSubmitRequest,
    BatchSubmitResult,
    CandidateEntry,
    CandidateGroup,
    CandidateListView,
    CandidateRequest,
    ConfigSnapshot,
    ConfigView,
    LibraryListView,
    LibraryOption,
    LibraryPreviewRequest,
    ReportView,
    ScanJob,
    ScanTriggerData,
    SpecSummary,
    SubmitRequest,
    SubmitResult,
    WashItem,
    WashReport,
    WashSeason,
)
from .rule_judge import RuleJudge
from .spec import analyze_media_item, find_specsub_keywords, spec_from_title, summary_from_spec

# 一次性体检任务的调度 ID
SCAN_JOB_ID = "scan"
# 周期体检服务的调度 ID 后缀
SCHEDULE_JOB_ID = "ScheduledScan"
# 最近一次体检结果在插件数据中的键名
REPORT_KEY = "report"
# 体检任务状态在插件数据中的键名
SCAN_JOB_KEY = "scan_job"
# 候选记录在插件数据中的键名（可恢复的 JSON 记录，不含资源上下文）
CANDIDATE_KEY = "candidates"
# 单次体检最多处理的条目数，避免超大媒体库拖垮实例
MAX_ITEMS = 5000
# 候选缓存上限，避免长时间运行占用过多内存
MAX_CACHED_CANDIDATES = 400
# 报告里最多保留的跳过条目明细，超出部分只计总数
MAX_SKIPPED_SHOWN = 20

# 提交模式：确认后直接提交（唯一模式，旧 manual 值按此处理）
SUBMIT_MODE_CONFIRM = "confirm"

# 前端保存配置时允许写入的字段白名单（写回时只写这些键）
PUBLIC_CONFIG_KEYS = (
    "enabled",
    "notify",
    "run_after_save",
    "server_name",
    "server_host",
    "server_apikey",
    "libraries",
    "library_rule_map",
    "specsub_keywords",
    "min_size_gb",
    "cron",
    "max_candidates",
    "downloader",
    "save_path",
)

# 插件默认配置：只含新版字段。旧版字段（onlyonce、item_types、rule_group、
# rule_mapping_mode、submit_mode、mediaserver、server_username）仍可读取，
# 但不再写入、不再出现在配置页。
DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": False,
    "notify": True,
    "run_after_save": False,
    "server_name": "",
    "server_host": "",
    "server_apikey": "",
    "libraries": [],
    # 体检范围是唯一入口：勾选哪些库就体检哪些库，不再另设不洗版列表。
    "library_rule_map": {},
    "specsub_keywords": "特效",
    "min_size_gb": 0,
    "cron": "",
    "max_candidates": 10,
    "downloader": "",
    "save_path": "",
}


class LibraryWashAssistant(_PluginBase):
    """媒体库洗版助手主类：管理配置、体检任务、候选搜索与提交。"""

    plugin_name = "媒体库洗版助手"
    plugin_desc = (
        "按 MoviePilot 过滤规则组体检媒体库文件规格档位，列出可洗版条目与特效字幕覆盖；"
        "可搜索候选并交由 MoviePilot 下载与自动整理，插件本身不改动任何文件。"
    )
    plugin_icon = "Emby_A.png"
    plugin_version = "1.5.3"
    plugin_label = "媒体库,洗版,Emby,体检,候选"
    plugin_author = "x421637707"
    author_url = "https://github.com/x421637707"
    plugin_config_prefix = "librarywashassistant_"
    plugin_order = 1
    auth_level = 1

    _enabled = False
    _config: Dict[str, Any]
    _scan_lock: Optional[threading.Lock] = None
    _scan_job: Optional[ScanJob] = None
    _cron_error: str = ""

    def __init__(self) -> None:
        """初始化宿主插件能力、默认配置副本、候选缓存与体检任务状态。"""
        super().__init__()
        self._config = dict(DEFAULT_CONFIG)
        self._scan_lock = threading.Lock()
        # 候选上下文只在内存中保留，重载或重启后按持久化记录重新搜索恢复
        self._candidate_cache: Dict[str, Dict[str, Any]] = {}
        self._scan_job = ScanJob(scan_id="", state="idle")
        self._cron_error = ""

    def init_plugin(self, config: Optional[dict] = None) -> None:
        """读取配置；校验定时表达式，旧版字段按兼容规则处理。

        宿主保存配置是完整替换：前端不再回传手动连接的 API Key 时用空串
        表示“不改”，这里用内存里已有的旧值恢复，避免保存一次配置就丢密钥。

        :param config: 宿主保存的插件配置
        """
        previous_apikey = str(self._config.get("server_apikey") or "")
        merged = dict(DEFAULT_CONFIG)
        if config:
            for key, value in config.items():
                if value is not None:
                    merged[key] = value
        restored_apikey = bool(previous_apikey) and not str(merged.get("server_apikey") or "").strip()
        if restored_apikey:
            merged["server_apikey"] = previous_apikey
        self._config = _normalize_config(merged)
        self._enabled = bool(self._config.get("enabled"))
        self._cron_error = _validate_cron(str(self._config.get("cron") or ""))
        if restored_apikey:
            # 宿主保存配置是完整替换，前端留空表示“不改”；这里把恢复的旧密钥
            # 写回存储，否则进程重启后密钥会丢失
            try:
                self.update_config(dict(self._config))
            except Exception as err:  # noqa: BLE001 - 写回失败不阻断插件初始化
                logger.debug(f"媒体库洗版助手：恢复 API Key 写回失败：{err}")
        if self._config.get("run_after_save"):
            # 保存后立即执行一次：只触发一次，执行后自动关闭，避免重启重复执行
            self._config["run_after_save"] = False
            try:
                self.update_config(dict(self._config))
            except Exception as err:  # noqa: BLE001 - 标志写回失败不阻断本次体检
                logger.debug(f"媒体库洗版助手：保存后立即执行标志写回失败：{err}")
            if self._enabled:
                self._queue_scan()
            else:
                logger.info("媒体库洗版助手：插件未启用，跳过保存后立即执行")

    def get_state(self) -> bool:
        """返回插件是否启用。"""
        return self._enabled

    @staticmethod
    def get_render_mode() -> Tuple[str, Optional[str]]:
        """返回联邦（Vue）渲染模式与前端构建产物目录。"""
        return "vue", "dist/assets"

    @staticmethod
    def get_command() -> List[Dict[str, Any]]:
        """不注册远程命令。"""
        return []

    def get_api(self) -> List[Dict[str, Any]]:
        """注册体检、结果查询、配置、候选搜索与提交接口。"""
        return [
            {
                "path": "/scan",
                "endpoint": self.api_scan,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "立即体检",
                "response_model": Response[ScanTriggerData],
            },
            {
                "path": "/scan/cancel",
                "endpoint": self.api_scan_cancel,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "取消正在进行的体检",
                "response_model": Response[ScanJob],
            },
            {
                "path": "/report",
                "endpoint": self.api_report,
                "methods": ["GET"],
                "auth": "bear",
                "summary": "查询体检结果",
                "response_model": Response[ReportView],
            },
            {
                "path": "/config",
                "endpoint": self.api_config,
                "methods": ["GET"],
                "auth": "bear",
                "summary": "读取配置、媒体库与规则组",
                "response_model": Response[ConfigView],
            },
            {
                "path": "/libraries",
                "endpoint": self.api_libraries,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "按当前表单值预览媒体库（不写入配置）",
                "response_model": Response[LibraryListView],
            },
            {
                "path": "/candidates",
                "endpoint": self.api_candidates,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "搜索洗版候选",
                "response_model": Response[CandidateListView],
            },
            {
                "path": "/submit",
                "endpoint": self.api_submit,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "提交单个洗版候选",
                "response_model": Response[SubmitResult],
            },
            {
                "path": "/submit-batch",
                "endpoint": self.api_submit_batch,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "批量提交洗版候选",
                "response_model": Response[BatchSubmitResult],
            },
        ]

    def get_form(self) -> Tuple[Optional[List[dict]], Dict[str, Any]]:
        """联邦模式下返回配置数据，配置页由前端组件渲染。"""
        return None, self._config_for_frontend()

    def get_page(self) -> List[dict]:
        """联邦模式下页面由前端组件渲染，不再返回 Vuetify JSON。"""
        return []

    def get_sidebar_nav(self) -> List[Dict[str, Any]]:
        """启用时在主界面左侧导航的“整理”分组里声明洗版体检入口。"""
        if not self.get_state():
            return []
        return [
            {
                "nav_key": "main",
                "title": "洗版体检",
                "icon": "mdi-stethoscope",
                "section": "organize",
                "permission": "manage",
                "order": 10,
            }
        ]

    def get_service(self) -> List[Dict[str, Any]]:
        """按配置的 cron 注册宿主周期体检服务。"""
        if not self._enabled:
            return []
        cron = str(self._config.get("cron") or "").strip()
        if not cron:
            self._cron_error = ""
            return []
        error = _validate_cron(cron)
        if error:
            self._cron_error = error
            logger.error(f"媒体库洗版助手：定时体检 cron 无效（{cron}）：{error}")
            return []
        self._cron_error = ""
        try:
            trigger = CronTrigger.from_crontab(cron, timezone=settings.TZ)
        except (TypeError, ValueError) as err:
            self._cron_error = str(err)
            logger.error(f"媒体库洗版助手：定时体检 cron 无效（{cron}）：{err}")
            return []
        return [
            {
                "id": f"{self.__class__.__name__}.{SCHEDULE_JOB_ID}",
                "name": "媒体库洗版助手定时体检",
                "trigger": trigger,
                "func": self.run_scan,
                "kwargs": {},
            }
        ]

    def stop_service(self) -> None:
        """停止插件时清理尚未执行的一次性体检任务。"""
        try:
            scheduler_sdk.remove_plugin_once_job(self.__class__.__name__, SCAN_JOB_ID)
        except Exception as err:  # noqa: BLE001 - 调度器未运行时无需阻断停用
            logger.debug(f"媒体库洗版助手：清理一次性体检任务失败：{err}")

    # ------------------------------------------------------------------
    # 接口
    # ------------------------------------------------------------------

    def api_scan(self) -> Response[ScanTriggerData]:
        """立即体检接口：把体检任务排入宿主调度器，同步返回任务标识。

        :return: 是否已排队与本次任务标识，前端据此立即进入扫描中状态
        """
        if not self._enabled:
            return Response(success=False, message="请先启用插件", data=ScanTriggerData(queued=False))
        job = self._scan_job
        if job is not None and job.state == "scanning":
            return Response(success=False, message="已有体检正在进行", data=ScanTriggerData(queued=False))
        scan_id = time.strftime("%Y%m%d-%H%M%S")
        self._set_scan_job(ScanJob(
            scan_id=scan_id,
            state="scanning",
            started_at=time.strftime("%Y-%m-%d %H:%M:%S"),
        ))
        queued = self._queue_scan()
        if not queued:
            self._set_scan_job(ScanJob(
                scan_id=scan_id,
                state="failed",
                error="调度器未运行，无法排队体检",
                started_at=self._scan_job.started_at if self._scan_job else "",
                finished_at=time.strftime("%Y-%m-%d %H:%M:%S"),
            ))
        return Response(
            success=queued,
            message="已开始体检" if queued else "调度器未运行，无法排队体检",
            data=ScanTriggerData(queued=queued, scan_id=scan_id if queued else ""),
        )

    def api_scan_cancel(self) -> Response[ScanJob]:
        """取消正在进行的体检，体检在下一个检查点提前结束并保留已扫部分。"""
        job = self._scan_job
        if job is None or job.state != "scanning":
            return Response(success=False, message="当前没有正在进行的体检", data=job)
        job.cancel_requested = True
        self._set_scan_job(job)
        return Response(success=True, message="已请求取消体检", data=job)

    def api_report(self) -> Response[ReportView]:
        """体检结果查询接口，附带任务状态与配置过期提示。"""
        job = self._load_scan_job()
        report = self._load_report()
        return Response(
            success=True,
            message="",
            data=ReportView(
                running=bool(job and job.state == "scanning"),
                progress=_job_progress_text(job),
                report=report,
                scan_job=job,
                config_stale=self._is_report_stale(report),
            ),
        )

    def api_config(self) -> Response[ConfigView]:
        """返回当前配置、可用规则组与媒体服务器媒体库列表。"""
        libraries: List[LibraryOption] = []
        error = ""
        try:
            client = self._build_client()
            libraries = [LibraryOption(**lib) for lib in client.libraries()]
        except Exception as err:  # noqa: BLE001 - 服务器不可用时仍返回配置供页面展示
            error = str(err)
        rule_groups = self._rule_group_names()
        return Response(
            success=True,
            message="",
            data=ConfigView(
                config=self._config_for_frontend(),
                libraries=libraries,
                servers=self._linked_servers(),
                rule_groups=rule_groups,
                rule_rows=self._rule_rows(
                    [lib.model_dump() for lib in libraries], rule_groups
                ),
                downloaders=self._downloader_names(),
                directories=self._directory_names(),
                cron_error=self._cron_error,
                server_apikey_set=bool(str(self._config.get("server_apikey") or "").strip()),
                error=error,
            ),
        )

    def _rule_rows(
        self, libraries: List[Dict[str, Any]], rule_groups: List[str],
    ) -> List[Dict[str, Any]]:
        """生成自定义映射页面的行：每库一行，动漫番剧再按子路径拆三行。

        每行给出自动模式下会用的规则组，供页面在自定义模式下作参考。
        未来新建的媒体库（例如演唱会）出现在这里后同样可配。

        :param libraries: 媒体库列表
        :param rule_groups: 宿主可用规则组名列表
        :return: 含 key、label、library、sub、auto 的行列表
        """
        rows: List[Dict[str, Any]] = []
        for library in libraries:
            name = str(library.get("name") or "").strip()
            if not name:
                continue
            auto, _source = resolve_rule_group_with_source(
                library_name=name, available_groups=rule_groups
            )
            rows.append(
                {
                    "key": name,
                    "label": name,
                    "library": name,
                    "sub": "",
                    "auto": auto,
                }
            )
            for sub in LIBRARY_SUB_RULES.get(name, []):
                sub_auto, _sub_source = resolve_rule_group_with_source(
                    item_path=f"/电视剧/{sub}/",
                    library_name=name,
                    available_groups=rule_groups,
                )
                rows.append(
                    {
                        "key": f"{name}/{sub}",
                        "label": f"{name} / {sub}",
                        "library": name,
                        "sub": sub,
                        "auto": sub_auto,
                    }
                )
        return rows

    def api_libraries(self, payload: LibraryPreviewRequest) -> Response[LibraryListView]:
        """按配置页当前表单值预览媒体库，不写入插件配置。

        :param payload: 含服务器名称或手动连接参数的预览请求
        """
        libraries: List[LibraryOption] = []
        error = ""
        try:
            client = self._build_client(
                {
                    "server_name": payload.server_name,
                    "mediaserver": payload.mediaserver,
                    "server_host": payload.server_host,
                    "server_apikey": payload.server_apikey,
                    "server_username": payload.server_username,
                }
            )
            libraries = [LibraryOption(**lib) for lib in client.libraries()]
        except Exception as err:  # noqa: BLE001 - 预览失败时把原因交回配置页展示
            error = str(err)
        return Response(
            success=True,
            message="",
            data=LibraryListView(libraries=libraries, error=error),
        )

    async def api_candidates(self, payload: CandidateRequest) -> Response[CandidateListView]:
        """按展示单元（电影或一季）搜索洗版候选，一季只搜索一次。

        :param payload: 含需要搜索候选的展示单元键（电影条目 ID 或季键）
        """
        report = self._load_report()
        if not report:
            return Response(success=False, message="请先执行一次体检", data=None)
        unit_keys = [str(key) for key in payload.item_ids if str(key).strip()]
        units = self._resolve_units(report, unit_keys)
        if not units:
            return Response(success=False, message="未找到对应的体检条目", data=None)

        groups: List[CandidateGroup] = []
        searched: Dict[str, CandidateGroup] = {}
        judge = RuleJudge(RuleHelper().get_rule_groups())
        for unit in units:
            # 季的 tmdb_id 已留空（集的 TMDB 不能按剧搜），用单元键去重
            key = str(unit.get("key") or "")
            if key in searched:
                cached = searched[key]
                groups.append(
                    CandidateGroup(
                        item_id=unit["key"],
                        kind=unit["kind"],
                        title=unit["title"],
                        season=unit["season"],
                        episodes=list(unit["episodes"]),
                        current_level=unit["current_level"],
                        max_level=unit["max_level"],
                        error=cached.error,
                        candidates=list(cached.candidates),
                    )
                )
                continue
            group = await self._search_candidates(unit, report, judge)
            searched[key] = group
            groups.append(group)
        return Response(success=True, message="", data=CandidateListView(groups=groups))

    @staticmethod
    def _resolve_units(report: WashReport, unit_keys: List[str]) -> List[Dict[str, Any]]:
        """把请求里的单元键解析成候选搜索用的单元字典。

        电影键是体检条目 ID，季键是 ``season:库名|剧集标识|Sxx``。
        同一季的多个集键只保留季本身，搜索与提交都按季进行。

        :param report: 当前体检结果
        :param unit_keys: 请求的单元键列表
        :return: 单元字典列表，每项含 key、kind、title、tmdb_id、media_type、season、episodes、rule_group、current_level、max_level
        """
        by_id = {item.id: item for item in report.items}
        seasons = {season.key: season for season in report.seasons}
        units: List[Dict[str, Any]] = []
        seen: set = set()
        for key in unit_keys:
            if key in seasons:
                season = seasons[key]
                if key in seen:
                    continue
                seen.add(key)
                units.append({
                    "key": key,
                    "kind": "season",
                    "title": f"{season.title} S{season.season:02d}",
                    "tmdb_id": season.tmdb_id,
                    "media_type": "tv",
                    "season": season.season,
                    "episodes": list(season.washable_episodes),
                    "rule_group": season.rule_group,
                    "current_level": season.current_level,
                    "max_level": season.target_level,
                })
                continue
            item = by_id.get(key)
            if item is None:
                # 兼容旧前端按集传 ID：同季的集只取其一，搜索与提交仍按季进行
                continue
            if item.media_type == "tv":
                season_key = _season_key(item.library, _season_identity(item), item.season)
                season = seasons.get(season_key)
                if season is None or season_key in seen:
                    continue
                seen.add(season_key)
                units.append({
                    "key": season_key,
                    "kind": "season",
                    "title": f"{season.title} S{season.season:02d}",
                    "tmdb_id": season.tmdb_id,
                    "media_type": "tv",
                    "season": season.season,
                    "episodes": list(season.washable_episodes),
                    "rule_group": season.rule_group,
                    "current_level": season.current_level,
                    "max_level": season.target_level,
                })
                continue
            if key in seen:
                continue
            seen.add(key)
            units.append({
                "key": key,
                "kind": "movie",
                "title": item.title,
                "tmdb_id": item.tmdb_id,
                "media_type": "movie",
                "season": 0,
                "episodes": [],
                "rule_group": item.rule_group,
                "current_level": item.level,
                "max_level": item.max_level or report.max_level,
            })
        return units

    def api_submit(self, payload: SubmitRequest) -> Response[SubmitResult]:
        """提交单个候选；未获得用户明确确认时一律不提交。

        :param payload: 含条目 ID、候选标识与确认标记
        """
        result = self._submit_one(payload)
        return Response(success=result.submitted, message=result.message, data=result)

    def api_submit_batch(self, payload: BatchSubmitRequest) -> Response[BatchSubmitResult]:
        """批量提交候选；每个展示单元只允许一个候选，避免重复下载同一影片。

        :param payload: 含候选列表与确认标记
        """
        if not payload.confirmed:
            return Response(success=False, message="未获得确认，已取消提交", data=None)
        if not payload.candidates:
            return Response(success=False, message="没有待提交的候选", data=None)
        unit_keys = [str(item.item_id or "").strip() for item in payload.candidates]
        if len(set(unit_keys)) != len(unit_keys):
            return Response(success=False, message="同一部影片或同一季只能提交一个候选", data=None)
        results = [self._submit_one(SubmitRequest(**{**item.model_dump(), "confirmed": True}))
                   for item in payload.candidates]
        submitted = sum(1 for item in results if item.submitted)
        return Response(
            success=submitted > 0,
            message=f"已提交 {submitted} 个，失败 {len(results) - submitted} 个",
            data=BatchSubmitResult(
                submitted=submitted,
                failed=len(results) - submitted,
                results=results,
            ),
        )

    # ------------------------------------------------------------------
    # 体检任务
    # ------------------------------------------------------------------

    def _queue_scan(self) -> bool:
        """把体检交给宿主调度器执行一次。"""
        queued = scheduler_sdk.add_plugin_once_job(
            self.__class__.__name__,
            SCAN_JOB_ID,
            self.run_scan,
            "媒体库洗版助手体检",
            delay_seconds=3,
        )
        return bool(queued)

    def run_scan(self) -> None:
        """执行一次体检；同一实例同时只允许一个体检任务。"""
        lock = self._scan_lock
        if lock is None or not lock.acquire(blocking=False):
            logger.info("媒体库洗版助手：已有体检正在进行，跳过本次触发")
            return
        job = self._scan_job
        # 仅复用“立即体检”接口刚排队的任务标识；定时触发或残留的旧任务重新生成
        if job is not None and job.state == "scanning" and job.scan_id:
            scan_id = job.scan_id
            started_at = job.started_at or time.strftime("%Y-%m-%d %H:%M:%S")
        else:
            scan_id = time.strftime("%Y%m%d-%H%M%S")
            started_at = time.strftime("%Y-%m-%d %H:%M:%S")
        try:
            self._set_scan_job(ScanJob(
                scan_id=scan_id,
                state="scanning",
                started_at=started_at,
            ))
            report = self._collect_report(scan_id, started_at)
            self.save_data(REPORT_KEY, report.model_dump())
            logger.info(
                f"媒体库洗版助手：体检完成，{report.total} 个文件，可洗版 {report.washable_count} 部/季，"
                f"耗时 {report.duration_seconds} 秒"
            )
            if self._config.get("notify", True):
                self.post_message(
                    mtype=MessageType.Plugin,
                    title="【媒体库洗版助手】体检完成",
                    text=self._build_summary_text(report),
                )
        except Exception as err:  # noqa: BLE001 - 后台任务需要记录异常而不是静默退出
            logger.error(f"媒体库洗版助手：体检失败：{err}", exc_info=True)
            self._set_scan_job(ScanJob(
                scan_id=scan_id,
                state="failed",
                error=str(err),
                started_at=started_at,
                finished_at=time.strftime("%Y-%m-%d %H:%M:%S"),
            ))
            if self._config.get("notify", True):
                self.post_message(
                    mtype=MessageType.Plugin,
                    title="【媒体库洗版助手】体检失败",
                    text=f"体检失败：{err}",
                )
        finally:
            lock.release()

    def _set_scan_job(self, job: ScanJob) -> None:
        """更新内存里的体检任务状态并持久化，供页面轮询与重载后恢复。"""
        self._scan_job = job
        try:
            self.save_data(SCAN_JOB_KEY, job.model_dump())
        except Exception as err:  # noqa: BLE001 - 状态持久化失败不阻断体检
            logger.debug(f"媒体库洗版助手：体检任务状态保存失败：{err}")

    def _load_scan_job(self) -> ScanJob:
        """读取体检任务状态，内存里没有时从持久化数据恢复。"""
        job = self._scan_job
        if job is not None and job.scan_id:
            return job
        try:
            data = self.get_data(SCAN_JOB_KEY)
            if data:
                job = ScanJob(**data)
                self._scan_job = job
                return job
        except Exception as err:  # noqa: BLE001 - 旧任务状态不兼容时回到空闲
            logger.debug(f"媒体库洗版助手：体检任务状态读取失败：{err}")
        return ScanJob(scan_id="", state="idle")

    def _is_report_stale(self, report: Optional[WashReport]) -> bool:
        """判断报告是否由旧配置产生：快照里的关键配置与当前配置不一致即过期。"""
        if not report:
            return False
        snapshot = report.config_snapshot
        if not snapshot.libraries and not snapshot.library_rule_map:
            return False
        current = self._config
        if _as_list(current.get("libraries")) != list(snapshot.libraries):
            return True
        if normalize_library_rule_map(current.get("library_rule_map")) != dict(snapshot.library_rule_map):
            return True
        if str(current.get("specsub_keywords") or "") != snapshot.specsub_keywords:
            return True
        if str(current.get("cron") or "").strip() != snapshot.cron:
            return True
        return str(current.get("server_name") or "") != snapshot.server_name

    def _collect_report(self, scan_id: str, started_at: str) -> WashReport:
        """读取媒体库并逐个文件判定档位，返回完整体检结果。

        每个文件按自己的路径类别或所属媒体库解析规则组（自定义映射表优先，
        其次路径类别段，再次媒体库名映射表）；解析不到专属规则组的条目跳过，
        并在报告里明确列出原因，不再静默兜底。剧集最后按季整季洗版：
        同季任一集低于最高档或无特效字幕，整季纳入，报告主视图按季聚合。
        """
        started = time.time()
        config = self._config
        report = WashReport(
            item_types=str(config.get("item_types") or "Movie,Series"),
            submit_mode=SUBMIT_MODE_CONFIRM,
            libraries=[],
            config_snapshot=ConfigSnapshot(
                libraries=_as_list(config.get("libraries")),
                library_rule_map=normalize_library_rule_map(config.get("library_rule_map")),
                specsub_keywords=str(config.get("specsub_keywords") or ""),
                cron=str(config.get("cron") or "").strip(),
                server_name=str(config.get("server_name") or ""),
            ),
        )
        errors: List[str] = []

        self._update_scan_progress(scan_id, started_at, "读取过滤规则组", 0, 0)
        groups = RuleHelper().get_rule_groups()
        judge = RuleJudge(groups)
        group_names = judge.group_names()
        if not group_names:
            raise RuntimeError("没有可用的过滤规则组，请先在过滤规则页配置")
        if not judge.available():
            errors.append(f"档位判定不可用：{judge.unavailable_reason() or '未启用 Rust 过滤加速'}")
        custom_map = normalize_library_rule_map(config.get("library_rule_map"))

        keywords = find_specsub_keywords(str(config.get("specsub_keywords") or ""))
        min_size = _parse_float(config.get("min_size_gb"))

        client = self._build_client()
        libraries = self._resolve_libraries(client)
        if not libraries:
            raise RuntimeError("没有找到可体检的媒体库，请检查媒体库选择配置")
        report.libraries = [lib["name"] for lib in libraries]

        items: List[WashItem] = []
        used_groups: List[str] = []
        max_levels: Dict[str, int] = {}
        skipped_by_library: Dict[str, int] = {}
        skipped_samples: List[str] = []
        visited = 0
        truncated = False
        cancelled = False
        unfinished_libraries: List[str] = []
        completed_libraries: List[str] = []
        for index, library in enumerate(libraries):
            if self._scan_cancelled():
                cancelled = True
                unfinished_libraries = [lib["name"] for lib in libraries[index:]]
                break
            self._update_scan_progress(
                scan_id, started_at, f"读取媒体库 {library['name']}",
                len(items), 0, library["name"],
            )
            item_types = self._library_item_types(library)
            for batch in client.iter_items(library["id"], item_types):
                if self._scan_cancelled():
                    cancelled = True
                    unfinished_libraries = [lib["name"] for lib in libraries[index:]]
                    break
                for raw in batch:
                    if str(raw.get("LocationType") or "").lower() == "virtual" or raw.get("IsMissing"):
                        # 显示缺失集等占位条目不代表库内有文件
                        continue
                    visited += 1
                    if visited > MAX_ITEMS:
                        errors.append(f"条目超过 {MAX_ITEMS} 个，本轮体检已截断")
                        truncated = True
                        break
                    spec = analyze_media_item(raw, keywords, library["name"])
                    item_path = str(spec.get("path") or raw.get("Path") or "")
                    size_gb = float(spec.get("size_bytes") or 0) / 1024 ** 3
                    if min_size > 0 and 0 < size_gb < min_size:
                        continue
                    group_name, _source = resolve_rule_group_with_source(
                        item_path=item_path,
                        library_name=library["name"],
                        custom_map=custom_map,
                        available_groups=group_names,
                    )
                    if not group_name:
                        skipped_by_library[library["name"]] = skipped_by_library.get(library["name"], 0) + 1
                        if len(skipped_samples) < MAX_SKIPPED_SHOWN:
                            skipped_samples.append(
                                f"{library['name']}：{raw.get('Name') or '未命名条目'}"
                            )
                        continue
                    if group_name not in used_groups:
                        used_groups.append(group_name)
                    verdict = judge.judge(group_name, spec)
                    max_levels[group_name] = int(verdict.get("max_level") or 0) or max_levels.get(group_name, 0)
                    media_facts = _media_identity(raw)
                    items.append(
                        WashItem(
                            id=str(raw.get("Id") or ""),
                            title=_item_title(raw),
                            year=str(raw.get("ProductionYear") or ""),
                            library=library["name"],
                            level=int(verdict.get("level") or 0),
                            max_level=int(verdict.get("max_level") or 0),
                            tier=int(verdict.get("tier") or 0),
                            status=str(verdict.get("status") or ""),
                            reason=str(verdict.get("reason") or ""),
                            file_name=str(spec.get("file_name") or ""),
                            tmdb_id=media_facts["tmdb_id"],
                            media_type=media_facts["media_type"],
                            season=media_facts["season"],
                            episode=media_facts["episode"],
                            series_name=media_facts["series_name"],
                            series_id=media_facts["series_id"],
                            rule_group=group_name,
                            spec=SpecSummary(**summary_from_spec(spec)),
                        )
                    )
                    if len(items) % 20 == 0:
                        self._update_scan_progress(
                            scan_id, started_at, f"{library['name']}：已体检 {len(items)} 个文件",
                            len(items), 0, library["name"],
                        )
                if truncated or cancelled:
                    break
            if not truncated and not cancelled:
                completed_libraries.append(library["name"])
            if truncated or cancelled:
                break

        items.sort(key=_sort_key)
        report.season_wash_count = self._apply_season_grouping(items, completed_libraries)
        report.seasons = self._build_seasons(items, completed_libraries)
        report.items = items
        report.total = len(items)
        report.truncated = truncated
        report.rule_groups = used_groups
        report.rule_group = used_groups[0] if len(used_groups) == 1 else ""
        report.max_levels = max_levels
        report.max_level = max(max_levels.values(), default=0)
        report.specsub_count = sum(1 for item in items if item.spec.specsub)
        report.below_top = sum(
            1 for item in items if item.status == "matched" and item.level < item.max_level
        )
        report.no_specsub = sum(
            1 for item in items if item.status == "matched" and not item.spec.specsub
        )
        report.unknown = sum(1 for item in items if item.status != "matched")
        washable_movies = sum(1 for item in items if _is_washable_item(item))
        washable_seasons = [season for season in report.seasons if season.washable_episodes]
        report.washable_count = washable_movies + len(washable_seasons)
        report.washable_episodes = washable_movies + sum(
            len(season.washable_episodes) for season in washable_seasons
        )
        for library_name, count in skipped_by_library.items():
            errors.append(f"媒体库「{library_name}」有 {count} 个文件未匹配到专属规则组，已跳过")
        if skipped_samples:
            errors.extend(f"未匹配规则组，已跳过：{sample}" for sample in skipped_samples)
            if sum(skipped_by_library.values()) > len(skipped_samples):
                errors.append(
                    f"另有 {sum(skipped_by_library.values()) - len(skipped_samples)} 个文件未匹配到专属规则组，已跳过"
                )
        if cancelled:
            errors.append(
                "体检已取消，以下媒体库未完成："
                + "、".join(unfinished_libraries)
                + "；已扫部分已保留"
            )
        elif truncated:
            errors.append("本次体检已截断，部分媒体库未完成")
        report.errors = errors
        report.duration_seconds = round(time.time() - started, 1)
        report.scanned_at = time.strftime("%Y-%m-%d %H:%M:%S")
        final_state = "cancelled" if cancelled else "done"
        self._set_scan_job(ScanJob(
            scan_id=scan_id,
            state=final_state,
            current_library="",
            processed=len(items),
            total_estimate=visited,
            percent=100 if not cancelled else 0,
            elapsed_seconds=report.duration_seconds,
            started_at=started_at,
            finished_at=report.scanned_at,
        ))
        return report

    def _scan_cancelled(self) -> bool:
        """判断当前体检是否已被请求取消。"""
        job = self._scan_job
        return bool(job and job.cancel_requested)

    def _update_scan_progress(
        self, scan_id: str, started_at: str, text: str,
        processed: int, total_estimate: int, current_library: str = "",
    ) -> None:
        """更新结构化扫描进度并持久化，供页面展示百分比与取消按钮。"""
        job = self._scan_job
        if job is None or job.scan_id != scan_id:
            job = ScanJob(scan_id=scan_id, state="scanning", started_at=started_at)
        job.current_library = current_library
        job.processed = processed
        job.total_estimate = total_estimate
        job.percent = min(100, int(processed * 100 / total_estimate)) if total_estimate > 0 else 0
        job.elapsed_seconds = round(time.time() - _started_timestamp(started_at), 1)
        self._set_scan_job(job)

    @staticmethod
    def _library_item_types(library: Dict[str, Any]) -> str:
        """按媒体库集合类型决定 Emby 查询的条目类型。

        电影库查 Movie，剧集库查 Episode（按集体检、按季洗版），
        未知类型默认查 Movie。

        :param library: 媒体库字典
        :return: 传给媒体服务器的条目类型
        """
        collection_type = str(library.get("collection_type") or "").strip().lower()
        if collection_type == "tvshows":
            return "Episode"
        return "Movie"

    @staticmethod
    def _apply_season_grouping(items: List[WashItem], complete_libraries=None) -> int:
        """剧集按季整季洗版：同季任一集低于最高档或缺集，整季纳入。

        只看是否满足规则组的档位需求，特效字幕不作为洗版条件。

        :param items: 体检条目列表，原地标记 season_wash 与 wash_reason
        :param complete_libraries: 已完整扫描的库名集合，未给或不在其中的库
            不算缺集（避免截断后按残缺集号误判）
        :return: 因整季洗版而额外纳入的条目数（本身已低于最高档的不重复计）
        """
        complete = set(complete_libraries or [])
        seasons: Dict[Tuple[str, str, int], List[WashItem]] = {}
        for item in items:
            if item.media_type != "tv" or not item.season:
                continue
            key = (item.library, _season_identity(item), item.season)
            seasons.setdefault(key, []).append(item)
        extra = 0
        for members in seasons.values():
            below_top = sum(
                1 for member in members
                if member.status == "matched" and member.level < member.max_level
            )
            missing = (
                _season_missing_episodes(members)
                if members and members[0].library in complete
                else []
            )
            washable = below_top > 0 or bool(missing)
            if not washable:
                continue
            reason = _season_reason(below_top, missing)
            for member in members:
                member.season_wash = True
                if member.status == "matched" and member.level < member.max_level:
                    continue
                member.wash_reason = reason
                extra += 1
        return extra

    @staticmethod
    def _build_seasons(items: List[WashItem], complete_libraries=None) -> List[WashSeason]:
        """把集级体检结果按季聚合成报告主视图：每季一行，集级明细保留在季内。

        聚合后整季洗版的语义不变：同季任一集低于最高档或缺集，
        整季纳入，待洗集号为本季全部已体检集号。只看是否满足规则组
        的档位需求，特效字幕不作为洗版条件。

        :param items: 已按季标记过的集级条目列表
        :param complete_libraries: 已完整扫描的库名集合，未给或不在其中的库
            不算缺集（避免截断后按残缺集号误判）
        :return: 按季聚合的列表，按库名、剧名、季号排序
        """
        complete = set(complete_libraries or [])
        seasons: Dict[Tuple[str, str, int], List[WashItem]] = {}
        for item in items:
            if item.media_type != "tv" or not item.season:
                continue
            key = (item.library, _season_identity(item), item.season)
            seasons.setdefault(key, []).append(item)
        result: List[WashSeason] = []
        for (library, identity, season_no), members in seasons.items():
            members.sort(key=lambda member: member.episode)
            first = members[0]
            title = (first.series_name or "").strip() or _series_title(first.title)
            below_top = sum(
                1 for member in members
                if member.status == "matched" and member.level < member.max_level
            )
            no_specsub = sum(1 for member in members if not member.spec.specsub)
            missing = (
                _season_missing_episodes(members) if library in complete else []
            )
            washable = below_top > 0 or bool(missing)
            target_level = max((member.max_level for member in members), default=0)
            current_level = max(
                (member.level for member in members if member.status == "matched"),
                default=0,
            )
            result.append(WashSeason(
                key=_season_key(library, identity, season_no),
                library=library,
                # 集的 TMDB 是单集标识，不能按剧搜候选，留空让候选搜索走剧名标题搜索
                tmdb_id="",
                title=title,
                year=first.year,
                season=season_no,
                episode_total=len(members),
                washable_episodes=sorted(member.episode for member in members) if washable else [],
                missing_episodes=missing,
                below_top_count=below_top,
                no_specsub_count=no_specsub,
                current_level=current_level,
                target_level=target_level,
                rule_group=first.rule_group,
                wash_reason=_season_reason(below_top, missing) if washable else "",
                episodes=list(members),
            ))
        result.sort(key=lambda season: (season.library, season.title, season.season))
        return result

    # ------------------------------------------------------------------
    # 候选搜索与提交
    # ------------------------------------------------------------------

    async def _search_candidates(
        self,
        unit: Dict[str, Any],
        report: WashReport,
        judge: RuleJudge,
    ) -> CandidateGroup:
        """为单个展示单元（电影或一季）搜索候选，并换算成同一规则组的档位。

        剧集一次搜索即整季候选，候选上下文绑定季键与本季待洗集号集合，
        不再绑定首次搜索的那一集。

        :param unit: _resolve_units 产出的单元字典
        :param report: 当前体检结果，用于复用规则组与最高档位
        :param judge: 已加载规则集的判定器，避免逐条重复初始化
        :return: 已排序的候选分组
        """
        group_name = str(unit.get("rule_group") or "")
        max_level = int(unit.get("max_level") or 0)
        try:
            contexts = await self._run_search(
                tmdb_id=str(unit.get("tmdb_id") or ""),
                media_type=str(unit.get("media_type") or "movie"),
                season=int(unit.get("season") or 0),
                title=str(unit.get("title") or ""),
            )
        except Exception as err:  # noqa: BLE001 - 单个单元搜索失败不影响其他单元
            logger.warning(f"媒体库洗版助手：搜索候选失败（{unit.get('title')}）：{err}")
            return CandidateGroup(
                item_id=str(unit.get("key") or ""),
                kind=str(unit.get("kind") or "movie"),
                title=str(unit.get("title") or ""),
                season=int(unit.get("season") or 0),
                episodes=list(unit.get("episodes") or []),
                current_level=int(unit.get("current_level") or 0),
                max_level=max_level,
                error=str(err),
            )
        keywords = find_specsub_keywords(str(self._config.get("specsub_keywords") or ""))
        entries: List[CandidateEntry] = []
        for context in contexts:
            torrent = context.torrent_info
            title = str(getattr(torrent, "title", "") or "").strip()
            if not title:
                continue
            spec = spec_from_title(title, keywords)
            verdict = judge.judge(group_name, spec) if group_name else {
                "status": "unmatched", "level": 0, "tier": 0
            }
            candidate_id = _candidate_id(context)
            self._remember_candidate(candidate_id, context, unit)
            entries.append(
                CandidateEntry(
                    id=candidate_id,
                    site_name=str(getattr(torrent, "site_name", "") or ""),
                    title=title,
                    description=str(getattr(torrent, "description", "") or ""),
                    size_gb=round(float(getattr(torrent, "size", 0) or 0) / 1024 ** 3, 2),
                    seeders=int(getattr(torrent, "seeders", 0) or 0),
                    level=int(verdict.get("level") or 0),
                    max_level=max_level,
                    tier=int(verdict.get("tier") or 0),
                    status=str(verdict.get("status") or ""),
                    resolution=str(spec.get("resolution") or ""),
                    source=str(spec.get("source") or ""),
                    dynamic_range=_dynamic_range_label(spec),
                    specsub=bool(spec.get("specsub")),
                    cnsub=bool(spec.get("cnsub")),
                    free=float(getattr(torrent, "downloadvolumefactor", 1) or 0) == 0,
                    upgrade=int(verdict.get("level") or 0) > int(unit.get("current_level") or 0),
                )
            )
        entries.sort(key=_candidate_sort_key)
        limit = int(self._config.get("max_candidates") or 10)
        return CandidateGroup(
            item_id=str(unit.get("key") or ""),
            kind=str(unit.get("kind") or "movie"),
            title=str(unit.get("title") or ""),
            season=int(unit.get("season") or 0),
            episodes=list(unit.get("episodes") or []),
            current_level=int(unit.get("current_level") or 0),
            max_level=max_level,
            candidates=entries[:limit],
        )

    async def _run_search(
        self, tmdb_id: str, media_type: str, season: int, title: str,
    ) -> List[Context]:
        """按 TMDB 身份搜索候选，缺少身份时退回标题搜索。

        :param tmdb_id: TMDB 标识
        :param media_type: 媒体类型 movie 或 tv
        :param season: 季号，剧集使用
        :param title: 媒体标题，剧集为“剧名 Sxx”
        :return: 命中的资源上下文列表
        """
        chain = SearchChain()
        mtype = MediaType.TV if media_type == "tv" else MediaType.MOVIE
        if tmdb_id:
            return await chain.async_search_by_id(
                media_source=MediaSource.TMDB,
                media_id=str(tmdb_id),
                mtype=mtype,
                season=season or None,
            )
        search_title = _series_title(title)
        if not search_title:
            return []
        return await chain.async_search_by_title(search_title, mtype=mtype)

    def _remember_candidate(
        self, candidate_id: str, context: Context, unit: Dict[str, Any],
    ) -> None:
        """把候选上下文放入内存缓存，并持久化可恢复的候选记录。

        内存缓存供提交时直接使用；持久化记录只含重建搜索所需的信息，
        重载或重启后按记录重新搜索即可恢复提交能力。

        :param candidate_id: 候选标识
        :param context: 搜索返回的资源上下文
        :param unit: 候选所属的展示单元字典
        """
        if len(self._candidate_cache) >= MAX_CACHED_CANDIDATES:
            oldest = next(iter(self._candidate_cache))
            self._candidate_cache.pop(oldest, None)
        self._candidate_cache[candidate_id] = {
            "context": context,
            "unit_key": str(unit.get("key") or ""),
            "kind": str(unit.get("kind") or "movie"),
            "title": str(getattr(context.torrent_info, "title", "") or ""),
            "episodes": list(unit.get("episodes") or []),
            "media_type": str(unit.get("media_type") or "movie"),
        }
        self._persist_candidate_record(candidate_id, unit)

    def _persist_candidate_record(self, candidate_id: str, unit: Dict[str, Any]) -> None:
        """把一条候选记录写进插件数据，供重载后重建搜索使用。"""
        try:
            stored = self.get_data(CANDIDATE_KEY) or {}
            records = dict(stored.get("records") or {})
            records[candidate_id] = {
                "unit_key": str(unit.get("key") or ""),
                "kind": str(unit.get("kind") or "movie"),
                "title": str(unit.get("title") or ""),
                "tmdb_id": str(unit.get("tmdb_id") or ""),
                "media_type": str(unit.get("media_type") or "movie"),
                "season": int(unit.get("season") or 0),
                "episodes": list(unit.get("episodes") or []),
                "rule_group": str(unit.get("rule_group") or ""),
                "current_level": int(unit.get("current_level") or 0),
                "max_level": int(unit.get("max_level") or 0),
            }
            while len(records) > MAX_CACHED_CANDIDATES:
                records.pop(next(iter(records)), None)
            self.save_data(CANDIDATE_KEY, {"records": records})
        except Exception as err:  # noqa: BLE001 - 候选记录持久化失败不阻断搜索
            logger.debug(f"媒体库洗版助手：候选记录保存失败：{err}")

    def _load_candidate_record(self, candidate_id: str) -> Optional[Dict[str, Any]]:
        """读取一条持久化的候选记录，找不到时返回 None。"""
        try:
            stored = self.get_data(CANDIDATE_KEY) or {}
            record = (stored.get("records") or {}).get(candidate_id)
            return dict(record) if isinstance(record, dict) else None
        except Exception as err:  # noqa: BLE001 - 候选记录读取失败按未找到处理
            logger.debug(f"媒体库洗版助手：候选记录读取失败：{err}")
            return None

    async def _rebuild_candidate(self, candidate_id: str) -> bool:
        """按持久化记录重新搜索，恢复内存里的候选上下文。

        :param candidate_id: 候选标识
        :return: 恢复成功返回 True
        """
        record = self._load_candidate_record(candidate_id)
        if not record:
            return False
        try:
            contexts = await self._run_search(
                tmdb_id=str(record.get("tmdb_id") or ""),
                media_type=str(record.get("media_type") or "movie"),
                season=int(record.get("season") or 0),
                title=str(record.get("title") or ""),
            )
        except Exception as err:  # noqa: BLE001 - 重建搜索失败按未恢复处理
            logger.warning(f"媒体库洗版助手：重建候选搜索失败：{err}")
            return False
        for context in contexts:
            if _candidate_id(context) != candidate_id:
                continue
            unit = {
                "key": str(record.get("unit_key") or ""),
                "kind": str(record.get("kind") or "movie"),
                "title": str(record.get("title") or ""),
                "tmdb_id": str(record.get("tmdb_id") or ""),
                "media_type": str(record.get("media_type") or "movie"),
                "season": int(record.get("season") or 0),
                "episodes": list(record.get("episodes") or []),
                "rule_group": str(record.get("rule_group") or ""),
                "current_level": int(record.get("current_level") or 0),
                "max_level": int(record.get("max_level") or 0),
            }
            self._candidate_cache[candidate_id] = {
                "context": context,
                "unit_key": unit["key"],
                "kind": unit["kind"],
                "title": str(getattr(context.torrent_info, "title", "") or ""),
                "episodes": unit["episodes"],
                "media_type": unit["media_type"],
            }
            return True
        return False

    def _submit_one(self, payload: SubmitRequest) -> SubmitResult:
        """提交单个候选给 MoviePilot 下载链；提交一季时一次提交整季待洗集号。

        :param payload: 含展示单元键、候选标识、集号与确认标记的请求
        :return: 提交结果
        """
        if not payload.confirmed:
            return SubmitResult(
                item_id=payload.item_id,
                submitted=False,
                message="未获得确认，已取消提交",
            )
        cached = self._candidate_cache.get(payload.candidate_id)
        if not cached:
            # 内存缓存已丢（重载或重启），按持久化记录重新搜索恢复
            rebuilt = False
            try:
                import asyncio

                rebuilt = asyncio.run(self._rebuild_candidate(payload.candidate_id))
            except Exception as err:  # noqa: BLE001 - 已有事件循环等情况按未恢复处理
                logger.debug(f"媒体库洗版助手：重建候选失败：{err}")
            cached = self._candidate_cache.get(payload.candidate_id) if rebuilt else None
        if not cached:
            return SubmitResult(
                item_id=payload.item_id,
                submitted=False,
                message="候选已过期，请重新搜索",
            )
        context: Context = cached["context"]
        title = str(cached.get("title") or "")
        episodes = None
        if cached.get("media_type") == "tv":
            wanted = [int(ep) for ep in (payload.episodes or cached.get("episodes") or []) if int(ep or 0) > 0]
            if wanted:
                episodes = set(wanted)
        try:
            download_hash, error_msg = DownloadChain().download_single(
                context=context,
                episodes=episodes,
                downloader=str(self._config.get("downloader") or "") or None,
                save_path=str(self._config.get("save_path") or "") or None,
                source="媒体库洗版助手",
                user_specified=True,
                return_detail=True,
            )
        except Exception as err:  # noqa: BLE001 - 提交异常需要返回可读原因
            logger.error(f"媒体库洗版助手：提交候选失败（{title}）：{err}", exc_info=True)
            return SubmitResult(
                item_id=payload.item_id,
                title=title,
                submitted=False,
                message=f"提交失败：{err}",
            )
        if download_hash:
            logger.info(f"媒体库洗版助手：已提交洗版下载 {title}，哈希 {download_hash}")
            self._mark_unit_submitted(payload.item_id, len(episodes) if episodes else 1)
            return SubmitResult(
                item_id=payload.item_id,
                title=title,
                submitted=True,
                download_hash=str(download_hash),
                message="已提交下载，MoviePilot 将自动整理入库",
            )
        return SubmitResult(
            item_id=payload.item_id,
            title=title,
            submitted=False,
            message=str(error_msg or "下载器未接受该资源"),
        )

    def _mark_unit_submitted(self, unit_key: str, episode_count: int) -> None:
        """把提交状态写回体检报告并持久化，刷新页面后“已提交”仍在。"""
        try:
            report = self._load_report()
            if not report:
                return
            changed = False
            for season in report.seasons:
                if season.key == unit_key:
                    season.candidate_status = "submitted"
                    season.submitted_count = max(season.submitted_count, int(episode_count))
                    changed = True
            for item in report.items:
                if item.id == unit_key:
                    item.candidate_status = "submitted"
                    item.submitted = True
                    changed = True
            if changed:
                self.save_data(REPORT_KEY, report.model_dump())
        except Exception as err:  # noqa: BLE001 - 提交状态写回失败不影响已提交的下载
            logger.debug(f"媒体库洗版助手：提交状态写回失败：{err}")

    # ------------------------------------------------------------------
    # 辅助
    # ------------------------------------------------------------------

    def _config_for_frontend(self) -> Dict[str, Any]:
        """返回适合前端直接使用的配置副本：只含新版字段，API Key 只留空占位。

        手动连接的 API Key 不回传明文；前端留空表示不改，保存时后端用
        内存里已有的旧值恢复（见 init_plugin）。
        """
        normalized = _normalize_config(dict(self._config))
        public = {key: normalized.get(key) for key in PUBLIC_CONFIG_KEYS}
        public["server_apikey"] = ""
        return public

    def _downloader_names(self) -> List[str]:
        """读取宿主已配置的下载器名称，供配置页下拉使用，失败时返回空列表。"""
        if DownloaderHelper is None:
            return []
        try:
            services = DownloaderHelper().get_services()
            return sorted(str(name) for name in services.keys() if str(name).strip())
        except Exception as err:  # noqa: BLE001 - 下拉读不到时前端回退为文本输入
            logger.debug(f"媒体库洗版助手：读取下载器列表失败：{err}")
            return []

    def _directory_names(self) -> List[str]:
        """读取宿主已配置的整理目录名称，供配置页下拉使用，失败时返回空列表。"""
        try:
            from app.application.configuration import get_configured_system_config
            from app.schemas.types import SystemConfigKey

            directories = get_configured_system_config().get(SystemConfigKey.Directories) or {}
            if isinstance(directories, dict):
                return sorted(str(name) for name in directories.keys() if str(name).strip())
            return []
        except Exception as err:  # noqa: BLE001 - 下拉读不到时前端回退为文本输入
            logger.debug(f"媒体库洗版助手：读取整理目录列表失败：{err}")
            return []

    def _build_client(self, overrides: Optional[Dict[str, Any]] = None) -> MediaServerClient:
        """按配置构建媒体服务器只读客户端。

        优先使用 MoviePilot 已连接的媒体服务器实例，避免重复填写地址与密钥。
        未指定服务器且未填写手动地址时，若宿主只有一台已连接的媒体服务器则自动采用，
        让首次安装的用户不必先保存配置就能看到媒体库。

        :param overrides: 配置页预览用的临时配置覆盖；提供的键即使为空也视为显式选择，
                          省略或为 None 时沿用已保存配置
        """
        config = dict(self._config)
        if overrides:
            for key, value in overrides.items():
                if value is not None:
                    config[key] = value
        server_name = str(config.get("server_name") or "").strip()
        server_host = str(config.get("server_host") or "").strip()
        instance = None
        if server_name:
            services = MediaServerHelper().get_services()
            service = services.get(server_name)
            instance = getattr(service, "instance", None) if service else None
            if instance is None:
                raise MediaServerError(f"媒体服务器 {server_name} 未连接或未启用")
        elif overrides is None and not server_host:
            services = MediaServerHelper().get_services()
            if len(services) == 1:
                instance = next(iter(services.values())).instance
        if instance is not None:
            host = str(getattr(instance, "_host", "") or "")
            apikey = str(getattr(instance, "_apikey", "") or "")
            server_type = "jellyfin" if "jellyfin" in instance.__class__.__name__.lower() else "emby"
            return MediaServerClient(host, apikey, str(config.get("server_username") or ""), server_type)
        return MediaServerClient(
            server_host,
            str(config.get("server_apikey") or ""),
            str(config.get("server_username") or ""),
            str(config.get("mediaserver") or "emby"),
        )

    def _resolve_libraries(self, client: MediaServerClient) -> List[Dict[str, Any]]:
        """按体检媒体库多选决定要体检的媒体库。

        未选任何库时默认体检全部媒体库；已选的库按选择体检。
        条目类型不再由配置决定，电影库与剧集库都会体检。

        :param client: 媒体服务器只读客户端
        :return: 待体检的媒体库列表
        """
        all_libraries = client.libraries()
        wanted = _as_list(self._config.get("libraries"))
        if not wanted:
            return all_libraries
        selected = [lib for lib in all_libraries if lib["name"] in wanted or lib["id"] in wanted]
        missing = [
            name for name in wanted
            if not any(lib["name"] == name or lib["id"] == name for lib in all_libraries)
        ]
        if missing:
            logger.warning(f"媒体库洗版助手：未找到媒体库 {'、'.join(missing)}")
        return selected

    def _rule_group_names(self) -> List[str]:
        """读取宿主过滤规则组名称，失败时返回空列表。"""
        try:
            return [
                str(getattr(group, "name", "") or "")
                for group in RuleHelper().get_rule_groups()
                if getattr(group, "name", None)
            ]
        except Exception as err:  # noqa: BLE001 - 页面构建不应因规则读取失败而崩溃
            logger.debug(f"媒体库洗版助手：读取规则组失败：{err}")
            return []

    def _linked_servers(self) -> List[str]:
        """读取 MoviePilot 已配置的媒体服务器名称。

        与媒体库通知插件保持一致，优先读已配置的服务器；读不到时回退到
        正在运行的服务实例，保证配置页下拉框总有可选项。
        """
        try:
            configs = MediaServerHelper().get_configs()
            names = [
                str(getattr(config, "name", "") or "")
                for config in configs.values()
            ]
            names = [name for name in names if name]
            if names:
                return names
        except Exception as err:  # noqa: BLE001 - 配置读取失败时回退到运行实例
            logger.debug(f"媒体库洗版助手：读取已配置服务器失败：{err}")
        try:
            return list(MediaServerHelper().get_services().keys())
        except Exception as err:  # noqa: BLE001 - 未配置媒体服务器时返回空列表
            logger.debug(f"媒体库洗版助手：读取已连接服务器失败：{err}")
            return []

    def _load_report(self) -> Optional[WashReport]:
        """读取最近一次体检结果；旧版报告无按季聚合时现场聚合成季。"""
        data = self.get_data(REPORT_KEY)
        if not data:
            return None
        try:
            report = WashReport(**data)
        except Exception as err:  # noqa: BLE001 - 旧数据格式不兼容时忽略
            logger.warning(f"媒体库洗版助手：体检结果读取失败：{err}")
            return None
        if not report.seasons and report.items:
            self._apply_season_grouping(report.items)
            report.seasons = self._build_seasons(report.items)
        return report

    def _build_summary_text(self, report: WashReport) -> str:
        """生成体检完成的通知摘要。"""
        groups = report.rule_groups or ([report.rule_group] if report.rule_group else [])
        lines = [
            f"媒体库：{'、'.join(report.libraries) or '无'}",
            f"规则组：{'、'.join(groups) or '无'}",
            f"文件：{report.total} 个，含特效 {report.specsub_count} 个，无特效 {report.no_specsub} 个",
            f"低于最高档：{report.below_top} 个，未判定：{report.unknown} 个",
            f"可洗版：{report.washable_count} 部/季，共 {report.washable_episodes} 集",
        ]
        low = [
            item for item in report.items
            if item.status == "matched" and item.level < item.max_level
        ][:3]
        if low:
            lines.append(
                "最低档示例："
                + "、".join(f"{item.title}（{item.level}/{item.max_level}）" for item in low)
            )
        return "\n".join(lines)


def _normalize_config(config: Dict[str, Any]) -> Dict[str, Any]:
    """把配置规范成前端与后端共用的结构，旧版字段按兼容规则处理。

    新版字段按白名单默认值补齐并规范；旧版字段仍读取（手动连接的
    mediaserver / server_username 继续生效），但提交模式统一为确认提交，
    映射模式与兜底规则组不再参与任何逻辑。

    :param config: 原始配置字典
    :return: 规范化后的配置字典
    """
    normalized = dict(config)
    for key, default in DEFAULT_CONFIG.items():
        if normalized.get(key) is None:
            normalized[key] = default
    normalized["libraries"] = _as_list(normalized.get("libraries"))
    normalized["cron"] = str(normalized.get("cron") or "").strip()
    normalized["library_rule_map"] = normalize_library_rule_map(
        normalized.get("library_rule_map")
    )
    normalized["submit_mode"] = SUBMIT_MODE_CONFIRM
    normalized["max_candidates"] = max(1, min(int(_parse_float(normalized.get("max_candidates")) or 10), 50))
    normalized["min_size_gb"] = _parse_float(normalized.get("min_size_gb"))
    normalized["enabled"] = bool(normalized.get("enabled"))
    normalized["notify"] = bool(normalized.get("notify", True))
    normalized["run_after_save"] = bool(normalized.get("run_after_save"))
    return normalized


def _validate_cron(cron: str) -> str:
    """校验五段 cron 表达式，有效返回空串，无效返回中文原因。"""
    text = (cron or "").strip()
    if not text:
        return ""
    parts = text.split()
    if len(parts) != 5:
        return "定时表达式必须是五段（分 时 日 月 周），例如 0 3 * * *"
    pattern = re.compile(r"^(\*|(\d+)(-\d+)?(,\d+(-\d+)?)*)(/\d+)?$")
    ranges = ((0, 59), (0, 23), (1, 31), (1, 12), (0, 7))
    for index, part in enumerate(parts):
        for token in part.split(","):
            if not pattern.match(token):
                return f"定时表达式第 {index + 1} 段「{token}」格式不正确"
            base = token.split("/")[0]
            if base == "*":
                continue
            low, high = ranges[index]
            for piece in base.split("-"):
                try:
                    number = int(piece)
                except ValueError:
                    return f"定时表达式第 {index + 1} 段「{token}」格式不正确"
                if not low <= number <= high:
                    return f"定时表达式第 {index + 1} 段「{token}」超出范围 {low}-{high}"
    try:
        CronTrigger.from_crontab(text)
    except (TypeError, ValueError) as err:
        return f"定时表达式无效：{err}"
    return ""


def _season_key(library: str, identity: str, season: int) -> str:
    """生成一季的稳定键，供候选搜索与提交按季定位使用。"""
    return f"season:{library}|{identity}|S{int(season):02d}"


def _season_identity(item: WashItem) -> str:
    """取一集所属剧集的聚合标识：优先媒体服务器剧集 ID，其次剧名。

    集的 TMDB 是单集标识、集标题是单集标题，都不能用来聚合：用它们
    会把每集各算成一季。旧报告里的条目没有剧集字段时才退回集标题。
    """
    return (
        (item.series_id or "").strip()
        or (item.series_name or "").strip()
        or _series_title(item.title)
    )


def _is_washable_item(item: WashItem) -> bool:
    """判断单个条目是否可洗版：只看是否满足规则组的档位需求，即已判定且低于最高档。

    特效字幕不是通用要求：规则组本身不要求特效字幕时，最高档文件即使
    无特效字幕也算达标；规则组某档位要求特效时，判定器按档位文本自然处理。
    """
    if item.media_type != "movie":
        return False
    if item.status != "matched":
        return False
    return item.level < item.max_level


def _season_missing_episodes(members: List[WashItem]) -> List[int]:
    """按已体检集号算缺集：1..最大集号之间没有文件的集号。

    只算中间缺口，不算尾部未播出的集；集号缺失的条目不参与。
    """
    present = {int(member.episode) for member in members if member.episode}
    if not present:
        return []
    return [n for n in range(1, max(present) + 1) if n not in present]


def _season_reason(below_top: int, missing: List[int]) -> str:
    """拼一季的洗版原因：只列非零项，如“本季 2 集低于最高档、缺 E05，整季洗版”。

    特效字幕不列入原因：只看是否满足规则组的档位需求。
    """
    parts: List[str] = []
    if below_top:
        parts.append(f"{below_top} 集低于最高档")
    if missing:
        shown = "、".join(f"E{num:02d}" for num in missing[:5])
        parts.append(f"缺 {shown}{'…' if len(missing) > 5 else ''}")
    if not parts:
        return ""
    return "本季 " + "、".join(parts) + "，整季洗版"


def _job_progress_text(job: Optional[ScanJob]) -> str:
    """把结构化扫描进度转成一行可读文字，供旧版页面兼容展示。"""
    if job is None:
        return ""
    if job.state == "scanning":
        if job.current_library:
            return f"正在体检 {job.current_library}：已体检 {job.processed} 个文件"
        return f"正在体检：已体检 {job.processed} 个文件"
    if job.state == "failed":
        return f"体检失败：{job.error}" if job.error else "体检失败"
    if job.state == "cancelled":
        return "体检已取消"
    if job.state == "done":
        return f"体检完成：已体检 {job.processed} 个文件"
    return ""


def _started_timestamp(started_at: str) -> float:
    """把“YYYY-MM-DD HH:MM:SS”格式的开始时间转成时间戳，解析失败返回当前时间。"""
    try:
        import datetime as _datetime

        moment = _datetime.datetime.strptime(started_at, "%Y-%m-%d %H:%M:%S")
        return moment.timestamp()
    except (TypeError, ValueError):
        return time.time()


def _as_list(value: Any) -> List[str]:
    """把媒体库配置统一成字符串列表，兼容历史逗号分隔写法。

    :param value: 配置值，可能是列表、字符串或空值
    :return: 去空白后的字符串列表
    """
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str):
        return [item for item in re.split(r"[,，;；\s]+", value) if item]
    return []


def _media_identity(raw: Dict[str, Any]) -> Dict[str, Any]:
    """从媒体服务器条目提取 TMDB 身份与季集信息。

    :param raw: 媒体服务器条目
    :return: 含 tmdb_id、media_type、season、episode、series_name、series_id 的字典
    """
    provider_ids = raw.get("ProviderIds") or {}
    tmdb_id = str(provider_ids.get("Tmdb") or provider_ids.get("TMDB") or "").strip()
    item_type = str(raw.get("Type") or "").strip()
    is_episode = item_type == "Episode" or bool(raw.get("SeriesId"))
    season = raw.get("ParentIndexNumber")
    episode = raw.get("IndexNumber")
    return {
        "tmdb_id": tmdb_id,
        "media_type": "tv" if is_episode else "movie",
        "season": _safe_int(season),
        "episode": _safe_int(episode),
        "series_name": str(raw.get("SeriesName") or "").strip(),
        "series_id": str(raw.get("SeriesId") or "").strip(),
    }


def _safe_int(value: Any) -> int:
    """把季集号等字段安全转换为整数，非法值返回 0。"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _candidate_id(context: Context) -> str:
    """为资源上下文生成稳定的候选标识。

    :param context: 搜索返回的资源上下文
    :return: 十六进制候选标识
    """
    torrent = context.torrent_info
    raw = "|".join(
        [
            str(getattr(torrent, "site_name", "") or ""),
            str(getattr(torrent, "title", "") or ""),
            str(getattr(torrent, "enclosure", "") or ""),
        ]
    )
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _dynamic_range_label(spec: Dict[str, Any]) -> str:
    """把动态范围字典压缩成候选列表使用的短标签。"""
    dynamic = spec.get("dynamic_range") or {}
    ranges: List[str] = []
    if dynamic.get("dovi"):
        ranges.append("DoVi")
    if dynamic.get("hdr10plus"):
        ranges.append("HDR10+")
    elif dynamic.get("hdr10"):
        ranges.append("HDR10")
    elif dynamic.get("hdr"):
        ranges.append("HDR")
    if dynamic.get("hlg"):
        ranges.append("HLG")
    return " ".join(ranges)


def _candidate_sort_key(entry: CandidateEntry) -> Tuple[int, int, int, str]:
    """候选排序：命中优先、档位由高到低、做种数由多到少。"""
    rank = 0 if entry.status == "matched" else 1
    return (rank, -entry.level, -entry.seeders, entry.title)


def _series_title(title: str) -> str:
    """去掉剧集条目标题里的季集后缀，得到可用于标题搜索的剧名。"""
    return re.sub(r"\s+S\d{1,2}E\d{1,3}$", "", title or "").strip()


def _parse_float(value: Any) -> float:
    """把配置值安全转换为浮点数，非法值返回 0。"""
    try:
        return max(float(value), 0.0)
    except (TypeError, ValueError):
        return 0.0


def _item_title(raw: Dict[str, Any]) -> str:
    """取条目标题，剧集条目带上季集号以便区分。"""
    title = str(raw.get("Name") or "").strip()
    season = raw.get("ParentIndexNumber")
    episode = raw.get("IndexNumber")
    if season is not None and episode is not None:
        try:
            return f"{title} S{int(season):02d}E{int(episode):02d}"
        except (TypeError, ValueError):
            return title
    return title


def _sort_key(item: WashItem) -> Tuple[int, int, int, str]:
    """排序：未命中的排最后，同档无特效的排前面。"""
    rank = 0 if item.status == "matched" else 1
    return (rank, item.level, 0 if not item.spec.specsub else 1, item.title)
