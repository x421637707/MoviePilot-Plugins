"""季终自动转全集洗版：按订阅批次边界原地转换普通剧集订阅。

与胖虎「季终前转分集洗版」不同：本模块在目标范围最后一集播出当天
（可提前/补转）把普通订阅原地重置为纯净全集洗版，赶合集包免费期。
动漫 TMDB 多季合并 S01 时按订阅批次边界判断，而非整季最后一集：
强边界=手动总集数或边界集 finale/mid_season；中边界=总集数等于当前季
最大集、无未来集且已完结/取消/已有下一季/无下一集信息；弱边界=总集数
等于当前最大集、末集已播但仍更新且下一集未公布。下一集与边界集间隔
>=21 天算分批，紧接播出且无强标记则边界跟随扩张。
开关关闭时完全不记录边界、不转换。
占位守卫：目标范围只有 1 集（典型为开播前总集数仅 E1 占位）且无强边界
证据（非手动总集数、边界集无 finale/mid_season）时不判定为批次边界，
不转换也不记录观察边界；真单集特辑带 finale 或手动总集数=1 仍可转。
"""
import time
from datetime import date, timedelta
from typing import Callable, Optional

from app.sdk.logging import logger

from ..shared.log import detail
from ..shared.media import episode_field, parse_date
from ..shared.notification import NOTICE_BEST_VERSION
from ..shared.subscribe import (
    format_subscribe,
    is_full_best_version_subscribe,
    resolve_subscribe_media_type,
    subscribe_media_identity,
    subscribe_tmdb_id,
)
from app.schemas.types import MediaType

RECORD_KEY = "season_end_wash"
GAP_DAYS = 21
RETENTION_DAYS = 180
FAILURE_NOTIFY_THRESHOLD = 3

# 转换时清空的订阅卡片字段（只清卡片，不动系统层规则）。
CLEAR_FIELDS = (
    "keyword", "quality", "resolution", "effect", "include", "exclude",
    "filter", "custom_words", "media_category", "media_category_id",
    "downloader", "save_path", "search_interval",
)
CLEAR_LIST_FIELDS = ("filter_groups", "sites")


def _ep_number(episode) -> Optional[int]:
    try:
        return int(episode_field(episode, "episode_number"))
    except (TypeError, ValueError):
        return None


def _ep_date(episode) -> Optional[date]:
    return parse_date(episode_field(episode, "air_date"))


def _ep_type(episode) -> str:
    return str(episode_field(episode, "episode_type") or "")


def _is_placeholder_range(start: int, boundary: int, manual: bool,
                          boundary_episode_obj, scope_max: int,
                          boundary_date, next_date) -> bool:
    """单集范围占位判定：无强证据的 1 集范围不算批次边界。

    强证据（手动总集数、finale/mid_season）保留可转；TMDB 已有后续集且
    与边界集间隔 >=21 天的分批证据也保留（非占位形态）。其余单集范围
    （含开播前总集数仅 E1、E1 已播的弱边界占位）一律不判边界，
    等总集数扩张为真实季终后再正常判定。
    """
    if boundary != start or manual:
        return False
    if _ep_type(boundary_episode_obj) in ("finale", "mid_season"):
        return False
    if (
        scope_max > boundary
        and boundary_date is not None
        and next_date is not None
        and (next_date - boundary_date).days >= GAP_DAYS
    ):
        return False
    return True


def build_conversion_payload(boundary_episode: int) -> dict:
    """构造原地转全集洗版的写入补丁：清卡片字段、锁范围、基线清零。"""
    payload = {field: None for field in CLEAR_FIELDS}
    payload.update({field: [] for field in CLEAR_LIST_FIELDS})
    payload.update({
        "best_version": 1,
        "best_version_full": 1,
        "total_episode": int(boundary_episode),
        "manual_total_episode": 1,
        "search_imdbid": 0,
        "current_priority": 0,
        "episode_priority": {},
        "state": "R",
    })
    return payload


def evaluate_boundary(subscribe, episodes, mediainfo=None, record=None,
                      today: Optional[date] = None,
                      catchup_days: int = 7) -> Optional[dict]:
    """评估订阅批次边界，返回边界信息 dict 或 None（无法判定）。

    返回字段：boundary_episode / boundary_date / strength(strong|medium|weak|gap)
    / scope_max / next_episode / next_air_date / actionable(bool 是否可按此边界转换)
    / reason。actionable=False 表示边界仍在扩张跟随或数据异常，只观察不转换。
    """
    today = today or date.today()
    start = subscribe.start_episode or 1
    total = subscribe.total_episode or 0
    if not total or total < start:
        return None
    by_number = {}
    for episode in episodes or []:
        number = _ep_number(episode)
        if number is not None:
            by_number[number] = episode
    if not by_number:
        return None
    scope_max = max(by_number)
    manual = bool(subscribe.manual_total_episode)

    boundary = total
    # 转换前扩集：观察记录中的旧边界若有强标记/分批间隔/手动锁定则保留，
    # 否则视为临时总集数，边界跟随扩张到当前总集数。
    if record and record.get("status") == "observing":
        old_boundary = record.get("boundary_episode") or 0
        if start <= old_boundary < total:
            old_episode = by_number.get(old_boundary)
            next_episode = by_number.get(old_boundary + 1)
            old_date = _ep_date(old_episode) if old_episode else None
            next_date = _ep_date(next_episode) if next_episode else None
            gap = (next_date - old_date).days if (old_date and next_date) else None
            if (
                manual
                or record.get("manual_total_episode")
                or (old_episode and _ep_type(old_episode) in ("finale", "mid_season"))
                or (gap is not None and gap >= GAP_DAYS)
            ):
                boundary = old_boundary

    # 首次观察时总集数已扩张（无观察记录）：扫描范围内强标记/分批间隔边界，
    # 取第一个仍在补转窗口内的批次终点，避免直接按扩张后总集数判断。
    if boundary == total and not manual and total > start:
        for candidate in range(start, total):
            cand_obj = by_number.get(candidate)
            next_obj = by_number.get(candidate + 1)
            if not cand_obj or not next_obj:
                continue
            cand_date = _ep_date(cand_obj)
            next_date = _ep_date(next_obj)
            if not cand_date or cand_date < today - timedelta(days=catchup_days):
                continue
            if _ep_type(cand_obj) in ("finale", "mid_season") or (
                next_date and (next_date - cand_date).days >= GAP_DAYS
            ):
                boundary = candidate
                break

    boundary_episode_obj = by_number.get(boundary)
    if boundary_episode_obj is None:
        # 单集范围且边界集不存在：无任何强证据，按占位处理不判边界。
        if boundary == start and not manual:
            return None
        return {
            "boundary_episode": boundary, "boundary_date": None,
            "strength": "weak", "scope_max": scope_max,
            "next_episode": boundary + 1, "next_air_date": None,
            "actionable": False, "reason": "boundary_episode_missing",
        }
    boundary_date = _ep_date(boundary_episode_obj)
    next_obj = by_number.get(boundary + 1)
    next_date = _ep_date(next_obj) if next_obj else None
    result = {
        "boundary_episode": boundary,
        "boundary_date": boundary_date,
        "strength": "weak",
        "scope_max": scope_max,
        "next_episode": boundary + 1,
        "next_air_date": next_date,
        "actionable": True,
        "reason": "",
    }
    # 占位守卫：单集范围无强证据不判边界（巡检不转换、观察不记录），
    # 返回 None 与无法判定同口径；总集数扩张后下轮重新正常判定。
    if _is_placeholder_range(start, boundary, manual, boundary_episode_obj,
                             scope_max, boundary_date, next_date):
        return None
    if boundary_date is None:
        result.update(actionable=False, reason="boundary_date_missing")
        return result
    # 目标范围内存在晚于边界集播出的集，数据异常，不转换。
    for number in range(start, boundary + 1):
        ep = by_number.get(number)
        if ep is None:
            result.update(actionable=False, reason="range_episode_missing")
            return result
        ep_date = _ep_date(ep)
        if ep_date is None or ep_date > boundary_date:
            result.update(actionable=False, reason="range_future_episode")
            return result

    if manual or _ep_type(boundary_episode_obj) in ("finale", "mid_season"):
        result["strength"] = "strong"
        return result

    if scope_max > boundary:
        # TMDB 已有后续集：间隔够长算分批，否则不是批次终点，跟随扩张。
        if next_date is not None and (next_date - boundary_date).days >= GAP_DAYS:
            result["strength"] = "gap"
            return result
        result.update(actionable=False, reason="following_expansion",
                      boundary_episode=scope_max)
        scope_obj = by_number.get(scope_max)
        result["boundary_date"] = _ep_date(scope_obj) if scope_obj else None
        result["next_episode"] = scope_max + 1
        result["next_air_date"] = None
        return result

    # boundary == scope_max：按剧级状态分中/弱。
    tmdb_info = getattr(mediainfo, "tmdb_info", None) if mediainfo else None
    status = ""
    next_to_air = None
    has_next_season = False
    if tmdb_info:
        status = str(episode_field(tmdb_info, "status") or "")
        next_to_air = episode_field(tmdb_info, "next_episode_to_air")
        seasons = episode_field(tmdb_info, "seasons") or []
        season = subscribe.season
        has_next_season = any(
            (episode_field(s, "season_number") or 0) > (season or 0)
            for s in seasons
        )
    if next_to_air:
        next_season = episode_field(next_to_air, "season_number")
        next_number = episode_field(next_to_air, "episode_number")
        next_air = parse_date(episode_field(next_to_air, "air_date"))
        result["next_air_date"] = next_air
        if next_season == subscribe.season and next_number and next_number > boundary:
            # 下一集已公布但尚未进入季集列表：按间隔判分批或跟随。
            if next_air and (next_air - boundary_date).days >= GAP_DAYS:
                result["strength"] = "gap"
                return result
            result.update(actionable=False, reason="next_episode_announced")
            return result
    if status in ("Ended", "Canceled") or has_next_season or not next_to_air:
        result["strength"] = "medium"
    else:
        result["strength"] = "weak"
    return result


class SeasonEndWashManager:
    """季终自动转全集洗版巡检：观察边界、原地转换、下一批提前结束。"""

    def __init__(self, *, enabled: bool, advance_days: int = 0,
                 catchup_days: int = 7, task_data_read: Callable,
                 task_data_update: Callable, subscribe_oper=None,
                 tmdb_episodes_fn: Optional[Callable] = None,
                 recognize_fn: Optional[Callable] = None,
                 pause_manager=None, pending_state=None,
                 update_fn: Optional[Callable] = None,
                 search_fn: Optional[Callable] = None,
                 notify_fn: Optional[Callable] = None,
                 snapshot_fn: Optional[Callable] = None,
                 verify_fn: Optional[Callable] = None,
                 detect_existing_fn: Optional[Callable] = None,
                 plugin_name: str = "订阅助手（X魔改版）"):
        self._enabled = bool(enabled)
        self._advance_days = max(0, int(advance_days or 0))
        self._catchup_days = max(0, int(catchup_days or 0))
        self._read = task_data_read
        self._update = task_data_update
        self._subscribe_oper = subscribe_oper
        self._tmdb_episodes = tmdb_episodes_fn
        self._recognize = recognize_fn
        self._pause_manager = pause_manager
        self._pending_state = pending_state
        self._update_subscribe = update_fn
        self._search = search_fn
        self._notify = notify_fn
        self._snapshot = snapshot_fn
        self._verify = verify_fn
        self._detect_existing = detect_existing_fn
        self._plugin_name = plugin_name

    @property
    def enabled(self) -> bool:
        return self._enabled

    # ---- 记录存取 ----

    def _records(self) -> dict:
        data = self._read(RECORD_KEY) or {}
        return dict(data) if isinstance(data, dict) else {}

    def _save_record(self, sid, record: dict):
        def updater(data):
            data = dict(data or {})
            data[str(sid)] = record
            return data
        self._update(RECORD_KEY, updater)

    def _delete_record(self, sid):
        def updater(data):
            data = dict(data or {})
            data.pop(str(sid), None)
            return data
        self._update(RECORD_KEY, updater)

    def boundary_for(self, subscribe) -> Optional[int]:
        """供提前完成路径取边界集：观察记录优先，其次订阅总集数。"""
        if not self._enabled or not subscribe:
            return None
        record = self._records().get(str(subscribe.id)) or {}
        start = subscribe.start_episode or 1
        boundary = record.get("boundary_episode") or 0
        if record.get("status") in ("observing", "converted") and boundary >= start:
            # 占位期误记的单集观察边界不作为批次边界（已转换记录除外）。
            if (
                record.get("status") == "observing"
                and boundary == start
                and not subscribe.manual_total_episode
                and not record.get("manual_total_episode")
            ):
                return None
            return int(boundary)
        total = subscribe.total_episode or 0
        # 无记录时单集总集数占位不锁边界，手动总集数=1 保留。
        if total == start and not subscribe.manual_total_episode:
            return None
        return int(total) if total >= start else None

    def handle_subscribe_deleted(self, subscribe_id):
        """订阅删除后清理观察/转换记录（开关关闭时也只做清理，不新建记录）。"""
        if subscribe_id and str(subscribe_id) in self._records():
            self._delete_record(subscribe_id)

    def handle_subscribe_modified(self, subscribe, old_info: dict,
                                  new_info: dict, scene: str = ""):
        """手动编辑尊重：改范围重置观察；转换后改标签/改回普通则停管该范围。

        宿主总集数扩张刷新（start 不变、total 增大、manual 不变）不重置，
        交给观察记录的扩集判定处理；本模块自己的写入 scene 直接忽略。
        """
        if not self._enabled or not subscribe or scene == "season_end_wash":
            return
        record = self._records().get(str(subscribe.id))
        if not record:
            return
        old_start = old_info.get("start_episode") or 1
        new_start = new_info.get("start_episode") or 1
        old_total = old_info.get("total_episode") or 0
        new_total = new_info.get("total_episode") or 0
        boundary = record.get("boundary_episode") or 0
        if new_start > boundary and boundary:
            # 手动改成下一批范围：删旧记录，下一轮巡检重新观察。
            self._delete_record(subscribe.id)
            detail(f"季终洗版：{format_subscribe(subscribe)} 手动改至下一批范围，重新观察边界")
            return
        range_changed = (
            new_start != old_start
            or bool(new_info.get("manual_total_episode")) != bool(old_info.get("manual_total_episode"))
            or (new_total and old_total and new_total < old_total)
        )
        if record.get("status") == "observing":
            if range_changed:
                self._delete_record(subscribe.id)
                detail(f"季终洗版：{format_subscribe(subscribe)} 手动改范围，重置边界观察")
            return
        if record.get("status") == "converted":
            tags_changed = any(
                new_info.get(field) != old_info.get(field)
                for field in CLEAR_FIELDS + CLEAR_LIST_FIELDS
                + ("best_version", "best_version_full", "total_episode",
                   "start_episode", "current_priority")
                if field in new_info and field in old_info
            )
            if tags_changed:
                record = dict(record)
                record["status"] = "manual_hold"
                record["updated_at"] = time.time()
                self._save_record(subscribe.id, record)
                detail(f"季终洗版：{format_subscribe(subscribe)} 转换后被手动修改，停管该范围")

    # ---- 巡检主入口 ----

    def run(self, today: Optional[date] = None) -> dict:
        """通用巡检入口：开关关闭时零记录、零转换、零读写。"""
        stats = {"observed": 0, "converted": 0, "early_finished": 0,
                 "skipped": 0, "failed": 0}
        if not self._enabled or not self._subscribe_oper:
            return stats
        today = today or date.today()
        subscribes = self._subscribe_oper.list(state="N,R,P,S") or []
        by_id = {str(s.id): s for s in subscribes if s}
        records = self._records()
        now = time.time()
        for sid, record in list(records.items()):
            updated = record.get("updated_at") or record.get("created_at") or 0
            if sid not in by_id or now - updated > RETENTION_DAYS * 86400:
                self._delete_record(sid)
                records.pop(sid, None)
        for subscribe in subscribes:
            try:
                self._process(subscribe, records.get(str(subscribe.id)),
                              today, stats)
            except Exception as err:
                stats["failed"] += 1
                logger.warning(
                    f"季终洗版：{format_subscribe(subscribe)} 处理失败，"
                    f"下轮重试，错误：{err}"
                )
        detail(
            "季终洗版巡检：观察 {observed}、转换 {converted}、"
            "提前结束 {early_finished}、跳过 {skipped}、失败 {failed}".format(**stats)
        )
        return stats

    def _process(self, subscribe, record, today, stats):
        if resolve_subscribe_media_type(subscribe) != MediaType.TV:
            return
        if record and record.get("status") == "manual_hold":
            stats["skipped"] += 1
            return
        if subscribe.best_version:
            if record and record.get("status") == "converted":
                self._check_early_finish(subscribe, record, today, stats)
            return
        self._observe_or_convert(subscribe, record, today, stats)

    def _observe_or_convert(self, subscribe, record, today, stats):
        start = subscribe.start_episode or 1
        total = subscribe.total_episode or 0
        if not total or total < start or subscribe.season is None:
            stats["skipped"] += 1
            return
        # 边界还远且总集数未变时跳过 TMDB 查询，降低巡检负担。
        if record and record.get("status") == "observing":
            known_date = parse_date(record.get("boundary_date"))
            if (
                known_date
                and record.get("observed_total") == total
                and record.get("start_episode") == start
                and today < known_date - timedelta(days=self._advance_days + 1)
            ):
                stats["observed"] += 1
                return
        tmdbid = subscribe_tmdb_id(subscribe)
        if not tmdbid or not self._tmdb_episodes:
            stats["skipped"] += 1
            return
        episodes = self._tmdb_episodes(
            tmdbid, subscribe.season, episode_group=subscribe.episode_group
        ) or []
        # 占位守卫上线前误记的单集观察边界直接清理，不让错误边界残留；
        # 总集数已扩张（total>start）时交给扩集判定保留/跟随，不在此删。
        if (
            record and record.get("status") == "observing"
            and (record.get("boundary_episode") or 0) == start
            and total == start
            and not subscribe.manual_total_episode
            and not record.get("manual_total_episode")
        ):
            boundary_obj = next(
                (ep for ep in episodes if _ep_number(ep) == start), None)
            if _ep_type(boundary_obj) not in ("finale", "mid_season"):
                self._delete_record(subscribe.id)
                record = None
        # 先无 mediainfo 评估；进入触发窗口再识别补中/弱判定。
        info = evaluate_boundary(subscribe, episodes, record=record, today=today, catchup_days=self._catchup_days)
        if not info:
            stats["skipped"] += 1
            return
        boundary_date = info["boundary_date"]
        in_window = bool(
            boundary_date
            and boundary_date - timedelta(days=self._advance_days) <= today
            <= boundary_date + timedelta(days=self._catchup_days)
        )
        mediainfo = None
        if in_window and info["actionable"] and self._recognize:
            mediainfo = self._recognize(subscribe)
            refined = evaluate_boundary(
                subscribe, episodes, mediainfo=mediainfo,
                record=record, today=today, catchup_days=self._catchup_days,
            )
            if refined:
                info = refined
                boundary_date = info["boundary_date"]
                in_window = bool(
                    boundary_date
                    and boundary_date - timedelta(days=self._advance_days) <= today
                    <= boundary_date + timedelta(days=self._catchup_days)
                )
        now = time.time()
        new_record = {
            "media_source": subscribe_media_identity(subscribe)[0],
            "media_id": subscribe_media_identity(subscribe)[1],
            "season": subscribe.season,
            "episode_group": subscribe.episode_group,
            "start_episode": start,
            "boundary_episode": info["boundary_episode"],
            "boundary_date": boundary_date.isoformat() if boundary_date else None,
            "strength": info["strength"],
            "manual_total_episode": bool(subscribe.manual_total_episode),
            "observed_total": total,
            "scope_max": info["scope_max"],
            "next_episode": info["next_episode"],
            "next_air_date": info["next_air_date"].isoformat()
            if info["next_air_date"] else None,
            "status": "observing",
            "failures": (record or {}).get("failures", 0),
            "failure_notified": (record or {}).get("failure_notified", False),
            "created_at": (record or {}).get("created_at", now),
            "updated_at": now,
        }
        if not info["actionable"] or not in_window:
            if boundary_date and today > boundary_date + timedelta(days=self._catchup_days):
                new_record["status"] = "missed"
            self._save_record(subscribe.id, new_record)
            stats["observed"] += 1
            return
        if not self._state_eligible(subscribe):
            self._save_record(subscribe.id, new_record)
            stats["skipped"] += 1
            return
        self._convert(subscribe, new_record, info, mediainfo, stats)

    def _state_eligible(self, subscribe) -> bool:
        """R/P 直接转；插件播出间隔/开播前暂停可转；外部/手动暂停不动。"""
        if subscribe.state in ("R", "P"):
            return True
        if subscribe.state == "S" and self._pause_manager:
            pause = self._pause_manager.get_pause_record(subscribe)
            return bool(pause and pause.reason in ("airing_gap", "pre_air"))
        return False

    def _convert(self, subscribe, record, info, mediainfo, stats):
        boundary = info["boundary_episode"]
        try:
            if subscribe.state == "S" and self._pause_manager:
                self._pause_manager.resume(subscribe, notify=False)
            if subscribe.state == "P" and self._pending_state:
                self._pending_state.clear_all_owned(
                    subscribe, reason="季终自动转全集洗版"
                )
            payload = build_conversion_payload(boundary)
            ok = self._update_subscribe(subscribe.id, payload) \
                if self._update_subscribe else None
            if not ok:
                raise RuntimeError("宿主未返回订阅更新结果")
        except Exception as err:
            record = dict(record)
            record["failures"] = int(record.get("failures") or 0) + 1
            record["updated_at"] = time.time()
            self._save_record(subscribe.id, record)
            stats["failed"] += 1
            logger.warning(
                f"季终洗版：{format_subscribe(subscribe)} 转换失败"
                f"（第 {record['failures']} 次），下轮重试，错误：{err}"
            )
            if (
                record["failures"] >= FAILURE_NOTIFY_THRESHOLD
                and not record.get("failure_notified")
                and self._notify
            ):
                record["failure_notified"] = True
                self._save_record(subscribe.id, record)
                self._notify(
                    f"{format_subscribe(subscribe)} 季终转全集洗版连续失败",
                    reason=str(err),
                    follow_up="请检查订阅状态",
                    diagnostic=True,
                    notice_type=NOTICE_BEST_VERSION,
                    subscribe=subscribe,
                    mediainfo=mediainfo,
                    template_vars={"operation": "season_end_full_wash_failed"},
                )
            return
        record = dict(record)
        record.update({
            "status": "converted",
            "converted_at": time.time(),
            "failures": 0,
            "failure_notified": False,
            "updated_at": time.time(),
        })
        self._save_record(subscribe.id, record)
        stats["converted"] += 1
        start = subscribe.start_episode or 1
        logger.info(
            f"季终洗版：{format_subscribe(subscribe)} 已原地转全集洗版"
            f"（范围 E{start:02d}-E{boundary:02d}，边界 {info['strength']}，"
            f"边界日期 {info['boundary_date']}），立即搜索合集包"
        )
        if self._search:
            try:
                self._search(subscribe)
            except Exception as err:
                logger.warning(f"季终洗版：转换后立即搜索失败，下轮巡检兜底，错误：{err}")
        if self._notify:
            self._notify(
                f"{format_subscribe(subscribe)} 季终已转全集洗版",
                extra_fields=[
                    ("范围", f"E{start:02d}-E{boundary:02d}", False),
                    ("边界日期", str(info["boundary_date"]), False),
                ],
                notice_type=NOTICE_BEST_VERSION,
                subscribe=subscribe,
                mediainfo=mediainfo,
                template_vars={
                    "operation": "season_end_full_wash",
                    "start_episode": start,
                    "boundary_episode": boundary,
                    "boundary_date": str(info["boundary_date"]),
                    "boundary_strength": info["strength"],
                },
            )

    def _check_early_finish(self, subscribe, record, today, stats):
        """下一批已开播且合集包已整理入库时，提前结束洗版重建下一批。"""
        if not is_full_best_version_subscribe(subscribe):
            return
        start = record.get("start_episode") or subscribe.start_episode or 1
        boundary = record.get("boundary_episode") or 0
        if not boundary or (subscribe.total_episode or 0) != boundary:
            return
        next_date = parse_date(record.get("next_air_date"))
        if next_date and next_date > today:
            return
        tmdbid = subscribe_tmdb_id(subscribe)
        if not tmdbid or not self._tmdb_episodes:
            return
        episodes = self._tmdb_episodes(
            tmdbid, subscribe.season, episode_group=subscribe.episode_group
        ) or []
        by_number = {}
        for episode in episodes:
            number = _ep_number(episode)
            if number is not None:
                by_number[number] = episode
        next_obj = by_number.get(boundary + 1)
        next_air = _ep_date(next_obj) if next_obj else None
        if next_air and next_air != next_date:
            record = dict(record)
            record["next_air_date"] = next_air.isoformat()
            record["scope_max"] = max(by_number) if by_number else boundary
            record["updated_at"] = time.time()
            self._save_record(subscribe.id, record)
        if not next_air or next_air > today:
            return
        # 合集包证据：current_priority>0 只在完整覆盖包下载确认后写入；
        # 再要求目标范围全部已入库，避免种子失败/未整理时提前结束。
        if not (subscribe.current_priority or 0):
            return
        if self._detect_existing:
            existing = set(self._detect_existing(subscribe) or [])
            if not set(range(start, boundary + 1)).issubset(existing):
                return
        mediainfo = self._recognize(subscribe) if self._recognize else None
        try:
            if self._snapshot:
                self._snapshot(subscribe=subscribe, mediainfo=mediainfo, scope=None)
            if self._verify:
                self._verify()
        except Exception as err:
            stats["failed"] += 1
            logger.warning(
                f"季终洗版：{format_subscribe(subscribe)} 提前结束洗版失败，"
                f"下轮重试，错误：{err}"
            )
            return
        record = dict(record)
        record["status"] = "early_finished"
        record["updated_at"] = time.time()
        self._save_record(subscribe.id, record)
        stats["early_finished"] += 1
        logger.info(
            f"季终洗版：{format_subscribe(subscribe)} 下一批已开播且合集包已入库，"
            "提前结束洗版并由自动纠错重建下一批普通订阅"
        )
