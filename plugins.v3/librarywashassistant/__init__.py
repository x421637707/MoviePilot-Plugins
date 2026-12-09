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

from .media_server import MediaServerClient, MediaServerError
from .rule_map import (
    DEFAULT_EXCLUDED_LIBRARIES,
    LIBRARY_SUB_RULES,
    SOURCE_FALLBACK,
    SOURCE_FIRST,
    is_excluded,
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
    ConfigView,
    LibraryListView,
    LibraryOption,
    LibraryPreviewRequest,
    ReportView,
    ScanTriggerData,
    SpecSummary,
    SubmitRequest,
    SubmitResult,
    WashItem,
    WashReport,
)
from .rule_judge import RuleJudge
from .spec import analyze_media_item, find_specsub_keywords, spec_from_title, summary_from_spec

# 一次性体检任务的调度 ID
SCAN_JOB_ID = "scan"
# 周期体检服务的调度 ID 后缀
SCHEDULE_JOB_ID = "ScheduledScan"
# 最近一次体检结果在插件数据中的键名
REPORT_KEY = "report"
# 单次体检最多处理的条目数，避免超大媒体库拖垮实例
MAX_ITEMS = 5000
# 候选缓存上限，避免长时间运行占用过多内存
MAX_CACHED_CANDIDATES = 400

# 提交模式：确认后直接提交
SUBMIT_MODE_CONFIRM = "confirm"
# 提交模式：只出候选，由用户手动挑选
SUBMIT_MODE_MANUAL = "manual"

# 插件默认配置
DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": False,
    "notify": True,
    "onlyonce": False,
    "server_name": "",
    "mediaserver": "emby",
    "server_host": "",
    "server_apikey": "",
    "server_username": "",
    "libraries": [],
    "libraries_exclude": list(DEFAULT_EXCLUDED_LIBRARIES),
    "item_types": "Movie,Series",
    "rule_group": "",
    "rule_mapping_mode": "auto",
    "library_rule_map": {},
    "specsub_keywords": "特效",
    "min_size_gb": 0,
    "cron": "",
    "submit_mode": SUBMIT_MODE_CONFIRM,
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
    plugin_version = "1.1.0"
    plugin_label = "媒体库,洗版,Emby,体检,候选"
    plugin_author = "x421637707"
    author_url = "https://github.com/x421637707"
    plugin_config_prefix = "librarywashassistant_"
    plugin_order = 1
    auth_level = 1

    _enabled = False
    _config: Dict[str, Any]
    _progress = ""
    _scan_lock: Optional[threading.Lock] = None

    def __init__(self) -> None:
        """初始化宿主插件能力、默认配置副本与候选缓存。"""
        super().__init__()
        self._config = dict(DEFAULT_CONFIG)
        self._scan_lock = threading.Lock()
        # 候选上下文只在内存中保留，重载或重启后需要重新搜索
        self._candidate_cache: Dict[str, Dict[str, Any]] = {}

    def init_plugin(self, config: Optional[dict] = None) -> None:
        """读取配置；勾选了保存后立即体检时排入一次性任务。

        :param config: 宿主保存的插件配置
        """
        merged = dict(DEFAULT_CONFIG)
        if config:
            for key, value in config.items():
                if value is not None:
                    merged[key] = value
        self._config = _normalize_config(merged)
        self._enabled = bool(self._config.get("enabled"))
        if merged.get("onlyonce"):
            # 立即体检是保存时的一次性动作，清掉标记避免每次启动重复触发
            self._config["onlyonce"] = False
            self.update_config(dict(self._config))
            if self._enabled:
                if not self._queue_scan():
                    logger.warning("媒体库洗版助手：调度器未运行，无法排队体检")
            else:
                logger.warning("媒体库洗版助手：插件未启用，已忽略立即体检")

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

    def get_service(self) -> List[Dict[str, Any]]:
        """按配置的 cron 注册宿主周期体检服务。"""
        if not self._enabled:
            return []
        cron = str(self._config.get("cron") or "").strip()
        if not cron:
            return []
        try:
            trigger = CronTrigger.from_crontab(cron, timezone=settings.TZ)
        except (TypeError, ValueError) as error:
            logger.error(f"媒体库洗版助手：定时体检 cron 无效（{cron}）：{error}")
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
        """停止插件时清理尚未执行的一次性体检任务与进度状态。"""
        self._progress = ""
        try:
            scheduler_sdk.remove_plugin_once_job(self.__class__.__name__, SCAN_JOB_ID)
        except Exception as err:  # noqa: BLE001 - 调度器未运行时无需阻断停用
            logger.debug(f"媒体库洗版助手：清理一次性体检任务失败：{err}")

    # ------------------------------------------------------------------
    # 接口
    # ------------------------------------------------------------------

    def api_scan(self) -> Response[ScanTriggerData]:
        """立即体检接口：把体检任务排入宿主调度器。"""
        if not self._enabled:
            return Response(success=False, message="请先启用插件", data=ScanTriggerData(queued=False))
        if self._progress:
            return Response(success=False, message="已有体检正在进行", data=ScanTriggerData(queued=False))
        queued = self._queue_scan()
        return Response(
            success=queued,
            message="已开始体检，稍后刷新页面查看结果" if queued else "调度器未运行，无法排队体检",
            data=ScanTriggerData(queued=queued),
        )

    def api_report(self) -> Response[ReportView]:
        """体检结果查询接口。"""
        return Response(
            success=True,
            message="",
            data=ReportView(running=bool(self._progress), progress=self._progress, report=self._load_report()),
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
                error=error,
            ),
        )

    def _rule_rows(
        self, libraries: List[Dict[str, Any]], rule_groups: List[str]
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
        """按体检条目搜索洗版候选，返回按档位与做种数排序的资源列表。

        :param payload: 含需要搜索候选的体检条目 ID
        """
        report = self._load_report()
        if not report:
            return Response(success=False, message="请先执行一次体检", data=None)
        item_ids = [str(item_id) for item_id in payload.item_ids if str(item_id).strip()]
        items = [item for item in report.items if item.id in set(item_ids)]
        if not items:
            return Response(success=False, message="未找到对应的体检条目", data=None)

        groups: List[CandidateGroup] = []
        searched: Dict[Tuple[str, str, int], CandidateGroup] = {}
        judge = RuleJudge(RuleHelper().get_rule_groups())
        for item in items:
            key = (item.tmdb_id, item.media_type, item.season if item.media_type == "tv" else 0)
            if key in searched:
                cached = searched[key]
                groups.append(
                    CandidateGroup(
                        item_id=item.id,
                        title=item.title,
                        current_level=item.level,
                        max_level=item.max_level or report.max_level,
                        error=cached.error,
                        candidates=list(cached.candidates),
                    )
                )
                continue
            group = await self._search_candidates(item, report, judge)
            searched[key] = group
            groups.append(group)
        return Response(success=True, message="", data=CandidateListView(groups=groups))

    def api_submit(self, payload: SubmitRequest) -> Response[SubmitResult]:
        """提交单个候选；未获得用户明确确认时一律不提交。

        :param payload: 含条目 ID、候选标识与确认标记
        """
        result = self._submit_one(payload)
        return Response(success=result.submitted, message=result.message, data=result)

    def api_submit_batch(self, payload: BatchSubmitRequest) -> Response[BatchSubmitResult]:
        """批量提交候选；候选模式下只允许逐个提交，避免误操作。

        :param payload: 含候选列表与确认标记
        """
        if not payload.confirmed:
            return Response(success=False, message="未获得确认，已取消提交", data=None)
        if not payload.candidates:
            return Response(success=False, message="没有待提交的候选", data=None)
        if (
            self._config.get("submit_mode") == SUBMIT_MODE_MANUAL
            and len(payload.candidates) > 1
        ):
            return Response(success=False, message="当前为候选模式，请逐个提交", data=None)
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
        try:
            self._progress = "准备体检"
            report = self._collect_report()
            self.save_data(REPORT_KEY, report.model_dump())
            logger.info(
                f"媒体库洗版助手：体检完成，{report.total} 个文件，含特效 {report.specsub_count} 个，"
                f"低于最高档 {report.below_top} 个，耗时 {report.duration_seconds} 秒"
            )
            if self._config.get("notify", True):
                self.post_message(
                    mtype=MessageType.Plugin,
                    title="【媒体库洗版助手】体检完成",
                    text=self._build_summary_text(report),
                )
        except Exception as err:  # noqa: BLE001 - 后台任务需要记录异常而不是静默退出
            logger.error(f"媒体库洗版助手：体检失败：{err}", exc_info=True)
        finally:
            self._progress = ""
            lock.release()

    def _collect_report(self) -> WashReport:
        """读取媒体库并逐个文件判定档位，返回完整体检结果。

        每个文件按自己的路径类别或所属媒体库解析规则组（自动模式优先取路径
        里「电影/」「电视剧/」后的类别段，自定义模式优先用页面映射表），
        剧集最后按季整季洗版：同季任一集低于最高档或无特效字幕，整季纳入。
        """
        started = time.time()
        config = self._config
        report = WashReport(
            item_types=str(config.get("item_types") or "Movie,Series"),
            submit_mode=str(config.get("submit_mode") or SUBMIT_MODE_CONFIRM),
            libraries=[],
        )
        errors: List[str] = []

        self._progress = "读取过滤规则组"
        groups = RuleHelper().get_rule_groups()
        judge = RuleJudge(groups)
        group_names = judge.group_names()
        if not group_names:
            raise RuntimeError("没有可用的过滤规则组，请先在过滤规则页配置")
        if not judge.available():
            errors.append(f"档位判定不可用：{judge.unavailable_reason() or '未启用 Rust 过滤加速'}")
        mapping_mode = str(config.get("rule_mapping_mode") or "auto").strip() or "auto"
        custom_map = normalize_library_rule_map(config.get("library_rule_map"))
        fallback_group = str(config.get("rule_group") or "").strip()
        excluded = _as_list(config.get("libraries_exclude"))

        keywords = find_specsub_keywords(str(config.get("specsub_keywords") or ""))
        min_size = _parse_float(config.get("min_size_gb"))

        client = self._build_client()
        libraries = self._resolve_libraries(client)
        if not libraries:
            raise RuntimeError("没有找到可体检的媒体库，请检查媒体库选择配置")
        report.libraries = [lib["name"] for lib in libraries]

        items: List[WashItem] = []
        used_groups: List[str] = []
        fallback_uses: Dict[str, List[str]] = {}
        visited = 0
        truncated = False
        for library in libraries:
            if truncated:
                break
            self._progress = f"读取媒体库 {library['name']}"
            item_types = self._library_item_types(library, report.item_types)
            for batch in client.iter_items(library["id"], item_types):
                for raw in batch:
                    if str(raw.get("LocationType") or "").lower() == "virtual" or raw.get("IsMissing"):
                        # 显示缺失集等占位条目不代表库内有文件
                        continue
                    if is_excluded(
                        item_path=str(raw.get("Path") or ""),
                        library_name=library["name"],
                        excluded=excluded,
                    ):
                        continue
                    visited += 1
                    if visited > MAX_ITEMS:
                        errors.append(f"条目超过 {MAX_ITEMS} 个，本轮体检已截断")
                        truncated = True
                        break
                    spec = analyze_media_item(raw, keywords)
                    item_path = str(spec.get("path") or raw.get("Path") or "")
                    if is_excluded(
                        item_path=item_path,
                        library_name=library["name"],
                        excluded=excluded,
                    ):
                        continue
                    size_gb = float(spec.get("size_bytes") or 0) / 1024 ** 3
                    if min_size > 0 and 0 < size_gb < min_size:
                        continue
                    group_name, source = resolve_rule_group_with_source(
                        item_path=item_path,
                        library_name=library["name"],
                        mode=mapping_mode,
                        custom_map=custom_map,
                        fallback_group=fallback_group,
                        available_groups=group_names,
                    )
                    if not group_name:
                        errors.append(f"条目 {raw.get('Name')} 未解析到规则组，已跳过")
                        continue
                    if group_name not in used_groups:
                        used_groups.append(group_name)
                    if source in (SOURCE_FALLBACK, SOURCE_FIRST):
                        fallback_uses.setdefault(group_name, [])
                        if library["name"] not in fallback_uses[group_name]:
                            fallback_uses[group_name].append(library["name"])
                    verdict = judge.judge(group_name, spec)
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
                            rule_group=group_name,
                            spec=SpecSummary(**summary_from_spec(spec)),
                        )
                    )
                    if len(items) % 20 == 0:
                        self._progress = f"{library['name']}：已体检 {len(items)} 个文件"
                if truncated:
                    break

        items.sort(key=_sort_key)
        report.season_wash_count = self._apply_season_grouping(items)
        report.items = items
        report.total = len(items)
        report.rule_groups = used_groups
        report.rule_group = used_groups[0] if len(used_groups) == 1 else ""
        report.max_level = max((item.max_level for item in items), default=0)
        report.specsub_count = sum(1 for item in items if item.spec.specsub)
        report.below_top = sum(
            1 for item in items if item.status == "matched" and item.level < item.max_level
        )
        report.no_specsub = report.total - report.specsub_count
        report.unknown = sum(1 for item in items if item.status != "matched")
        for group_name, libs in fallback_uses.items():
            errors.append(
                f"以下媒体库未匹配到专属规则组，已使用兜底规则组「{group_name}」：{'、'.join(libs)}"
            )
        report.errors = errors
        report.duration_seconds = round(time.time() - started, 1)
        report.scanned_at = time.strftime("%Y-%m-%d %H:%M:%S")
        return report

    @staticmethod
    def _library_item_types(library: Dict[str, Any], configured: str) -> str:
        """按媒体库集合类型决定 Emby 查询的条目类型。

        电影库查 Movie，剧集库查 Episode（按集体检、按季洗版），
        未知类型沿用配置值。

        :param library: 媒体库字典
        :param configured: 配置的条目类型
        :return: 传给媒体服务器的条目类型
        """
        collection_type = str(library.get("collection_type") or "").strip().lower()
        if collection_type == "movies":
            return "Movie"
        if collection_type == "tvshows":
            return "Episode"
        return configured

    @staticmethod
    def _apply_season_grouping(items: List[WashItem]) -> int:
        """剧集按季整季洗版：同季任一集低于最高档或无特效字幕，整季纳入。

        :param items: 体检条目列表，原地标记 season_wash 与 wash_reason
        :return: 因整季洗版而额外纳入的条目数（本身已低于最高档的不重复计）
        """
        seasons: Dict[Tuple[str, str, int], List[WashItem]] = {}
        for item in items:
            if item.media_type != "tv" or not item.season:
                continue
            key = (item.library, item.tmdb_id or _series_title(item.title), item.season)
            seasons.setdefault(key, []).append(item)
        extra = 0
        for members in seasons.values():
            washable = any(
                (member.status == "matched" and member.level < member.max_level)
                or not member.spec.specsub
                for member in members
            )
            if not washable:
                continue
            for member in members:
                member.season_wash = True
                below_top = member.status == "matched" and member.level < member.max_level
                if not below_top:
                    member.wash_reason = (
                        f"同季 S{member.season:02d} 有低档或无特效集，本季整季洗版"
                    )
                    extra += 1
        return extra

    # ------------------------------------------------------------------
    # 候选搜索与提交
    # ------------------------------------------------------------------

    async def _search_candidates(
        self,
        item: WashItem,
        report: WashReport,
        judge: RuleJudge,
    ) -> CandidateGroup:
        """为单个体检条目搜索候选，并换算成同一规则组的档位。

        :param item: 体检条目
        :param report: 当前体检结果，用于复用规则组与最高档位
        :param judge: 已加载规则集的判定器，避免逐条重复初始化
        :return: 已排序的候选分组
        """
        group_name = (
            item.rule_group
            or report.rule_group
            or self._pick_group(self._rule_group_names())
        )
        max_level = item.max_level or report.max_level
        try:
            contexts = await self._run_search(item)
        except Exception as err:  # noqa: BLE001 - 单个条目搜索失败不影响其他条目
            logger.warning(f"媒体库洗版助手：搜索候选失败（{item.title}）：{err}")
            return CandidateGroup(
                item_id=item.id,
                title=item.title,
                current_level=item.level,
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
            self._remember_candidate(candidate_id, context, item)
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
                    upgrade=int(verdict.get("level") or 0) > item.level,
                )
            )
        entries.sort(key=_candidate_sort_key)
        limit = int(self._config.get("max_candidates") or 10)
        return CandidateGroup(
            item_id=item.id,
            title=item.title,
            current_level=item.level,
            max_level=max_level,
            candidates=entries[:limit],
        )

    async def _run_search(self, item: WashItem) -> List[Context]:
        """按 TMDB 身份搜索候选，缺少身份时退回标题搜索。

        :param item: 体检条目
        :return: 命中的资源上下文列表
        """
        chain = SearchChain()
        mtype = MediaType.TV if item.media_type == "tv" else MediaType.MOVIE
        if item.tmdb_id:
            return await chain.async_search_by_id(
                media_source=MediaSource.TMDB,
                media_id=str(item.tmdb_id),
                mtype=mtype,
                season=item.season or None,
            )
        title = _series_title(item.title)
        if not title:
            return []
        return await chain.async_search_by_title(title, mtype=mtype)

    def _remember_candidate(self, candidate_id: str, context: Context, item: WashItem) -> None:
        """把候选上下文放入内存缓存，供后续提交使用。

        :param candidate_id: 候选标识
        :param context: 搜索返回的资源上下文
        :param item: 候选所属的体检条目
        """
        if len(self._candidate_cache) >= MAX_CACHED_CANDIDATES:
            oldest = next(iter(self._candidate_cache))
            self._candidate_cache.pop(oldest, None)
        self._candidate_cache[candidate_id] = {
            "context": context,
            "item_id": item.id,
            "title": str(getattr(context.torrent_info, "title", "") or ""),
            "episode": item.episode,
            "media_type": item.media_type,
        }

    def _submit_one(self, payload: SubmitRequest) -> SubmitResult:
        """提交单个候选给 MoviePilot 下载链。

        :param payload: 含候选标识与确认标记的请求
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
            return SubmitResult(
                item_id=payload.item_id,
                submitted=False,
                message="候选已过期，请重新搜索",
            )
        context: Context = cached["context"]
        title = str(cached.get("title") or "")
        episodes = None
        if (
            cached.get("media_type") == "tv"
            and int(cached.get("episode") or 0) > 0
        ):
            episodes = {int(cached["episode"])}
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

    # ------------------------------------------------------------------
    # 辅助
    # ------------------------------------------------------------------

    def _config_for_frontend(self) -> Dict[str, Any]:
        """返回适合前端直接使用的配置副本，敏感字段按原值交给宿主组件。"""
        return _normalize_config(dict(self._config))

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
        """按多选配置筛选要体检的媒体库，排除列表优先于选择。

        未选择时体检全部未排除的媒体库（按条目类型过滤）；已选的库里若有
        在排除列表中的，会记一条警告并跳过。

        :param client: 媒体服务器只读客户端
        :return: 待体检的媒体库列表
        """
        all_libraries = client.libraries()
        excluded = set(_as_list(self._config.get("libraries_exclude")))
        usable = [lib for lib in all_libraries if lib["name"] not in excluded]
        dropped = [lib["name"] for lib in all_libraries if lib["name"] in excluded]
        if dropped:
            logger.info(f"媒体库洗版助手：已排除媒体库 {'、'.join(dropped)}")
        wanted = _as_list(self._config.get("libraries"))
        if wanted:
            selected = [lib for lib in usable if lib["name"] in wanted or lib["id"] in wanted]
            missing = [
                name for name in wanted
                if not any(lib["name"] == name or lib["id"] == name for lib in usable)
            ]
            if missing:
                logger.warning(f"媒体库洗版助手：未找到媒体库 {'、'.join(missing)}")
            return self._filter_libraries_by_type(selected)
        return self._filter_libraries_by_type(usable)

    def _filter_libraries_by_type(
        self, libraries: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """按配置的条目类型过滤媒体库：电影只留电影库，剧集只留剧集库。

        :param libraries: 待过滤的媒体库列表
        :return: 符合条目类型的媒体库列表
        """
        wanted = _wanted_media_types(str(self._config.get("item_types") or ""))
        if not wanted:
            return libraries
        filtered: List[Dict[str, Any]] = []
        for library in libraries:
            collection_type = str(library.get("collection_type") or "").strip().lower()
            if collection_type in ("movies", "tvshows") and collection_type not in wanted:
                continue
            filtered.append(library)
        return filtered

    def _pick_group(self, group_names: List[str]) -> str:
        """选择要使用的过滤规则组：优先配置值，其次第一个可用组。"""
        configured = str(self._config.get("rule_group") or "").strip()
        if configured and configured in group_names:
            return configured
        if configured:
            logger.warning(f"媒体库洗版助手：规则组「{configured}」不存在，改用第一个可用规则组")
        return group_names[0] if group_names else ""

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
        """读取 MoviePilot 已连接的媒体服务器名称。"""
        try:
            return list(MediaServerHelper().get_services().keys())
        except Exception as err:  # noqa: BLE001 - 未配置媒体服务器时返回空列表
            logger.debug(f"媒体库洗版助手：读取已连接服务器失败：{err}")
            return []

    def _load_report(self) -> Optional[WashReport]:
        """读取最近一次体检结果。"""
        data = self.get_data(REPORT_KEY)
        if not data:
            return None
        try:
            return WashReport(**data)
        except Exception as err:  # noqa: BLE001 - 旧数据格式不兼容时忽略
            logger.warning(f"媒体库洗版助手：体检结果读取失败：{err}")
            return None

    def _build_summary_text(self, report: WashReport) -> str:
        """生成体检完成的通知摘要。"""
        groups = report.rule_groups or ([report.rule_group] if report.rule_group else [])
        lines = [
            f"媒体库：{'、'.join(report.libraries) or '无'}",
            f"规则组：{'、'.join(groups) or '无'}（共 {report.max_level} 档）",
            f"文件：{report.total} 个，含特效 {report.specsub_count} 个，无特效 {report.no_specsub} 个",
            f"低于最高档：{report.below_top} 个，未判定：{report.unknown} 个",
        ]
        if report.season_wash_count:
            lines.append(f"整季洗版额外纳入：{report.season_wash_count} 个")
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
    """把配置里的媒体库、cron 与提交模式规范成前端与后端共用的结构。

    :param config: 原始配置字典
    :return: 规范化后的配置字典
    """
    normalized = dict(config)
    normalized["libraries"] = _as_list(normalized.get("libraries"))
    normalized["libraries_exclude"] = _as_list(normalized.get("libraries_exclude"))
    normalized["cron"] = str(normalized.get("cron") or "").strip()
    mode = str(normalized.get("rule_mapping_mode") or "auto").strip()
    normalized["rule_mapping_mode"] = mode if mode in ("auto", "custom") else "auto"
    normalized["library_rule_map"] = normalize_library_rule_map(
        normalized.get("library_rule_map")
    )
    normalized["rule_group"] = str(normalized.get("rule_group") or "").strip()
    mode = str(normalized.get("submit_mode") or SUBMIT_MODE_CONFIRM).strip()
    normalized["submit_mode"] = mode if mode in (SUBMIT_MODE_CONFIRM, SUBMIT_MODE_MANUAL) else SUBMIT_MODE_CONFIRM
    normalized["max_candidates"] = max(1, min(int(_parse_float(normalized.get("max_candidates")) or 10), 50))
    normalized["min_size_gb"] = _parse_float(normalized.get("min_size_gb"))
    return normalized


def _wanted_media_types(item_types: str) -> set:
    """把配置的条目类型解析成媒体库集合类型集合。

    Movie 表示电影，Series 或 Episode 表示剧集；留空或无法解析时返回空集，
    表示不过滤。

    :param item_types: 配置的条目类型，例如 Movie、Series、Movie,Series
    :return: 集合类型集合，元素为 movies 或 tvshows
    """
    wanted = set()
    for part in re.split(r"[,，;；\s]+", item_types or ""):
        token = part.strip().lower()
        if token == "movie":
            wanted.add("movies")
        elif token in ("series", "episode", "tv"):
            wanted.add("tvshows")
    return wanted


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
    :return: 含 tmdb_id、media_type、season、episode 的字典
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
