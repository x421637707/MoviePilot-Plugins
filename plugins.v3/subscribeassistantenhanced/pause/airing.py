"""播出暂停：完结信号前置过滤后按间隔判断是否暂停订阅。"""
import re
from datetime import date, timedelta
from typing import Callable, Optional

from app.schemas.types import MediaSource, MediaType

from ..engine.types import CompletionSignal, PauseRecord
from ..shared.log import detail
from ..shared.media import (
    episode_candidates_after,
    episode_field,
    date_context,
    first_available_scope_episode_air_date,
    get_tv_season_air_date,
    movie_release_anchor,
    parse_date,
    resolve_airing_next_episode,
)
from ..shared.subscribe import format_subscribe, resolve_subscribe_media_type


class AiringPauseChecker:
    """播出暂停判定：完结信号确认后不暂停，否则按间隔判断。"""

    def __init__(self, pause_days: int, evidence_pipeline,
                 movie_air_days: int = 0, tv_air_days: int = 0,
                 pause_delay_days: int = 0,
                 movie_use_digital_release: bool = True,
                 movie_digital_release_offset_days: int = 0,
                 last_download_date_fn: Optional[Callable[[object], Optional[date]]] = None):
        """保存播出间隔与上映前暂停阈值。

        :param pause_days: 即将播出暂停天数，下一集距离超过 N 天时暂停；0 表示播出当日即恢复，负数表示关闭该规则
        :param movie_air_days: 电影上映暂停天数，上映日减 N 天之前暂停；0 表示上映当日即恢复，负数表示关闭该规则
        :param tv_air_days: 剧集开播暂停天数，开播日减 N 天之前暂停；0 表示开播当日即恢复，负数表示关闭该规则
        :param pause_delay_days: 最近一次下载后 N 天内不新建播出间隔暂停，0 表示不延迟
        :param movie_use_digital_release: 电影是否用数字发行日作为上映锚点，关闭时沿用院线上映日
        :param movie_digital_release_offset_days: 缺少数字发行日时在院线上映日基础上推算的间隔天数，0 表示不推算
        :param last_download_date_fn: 读取订阅最近一次下载日期，仅在命中播出间隔条件且启用延迟时调用
        """
        self._pause_days = pause_days
        self._evidence_pipeline = evidence_pipeline
        self._movie_air_days = movie_air_days
        self._tv_air_days = tv_air_days
        self._pause_delay_days = pause_delay_days
        self._movie_use_digital_release = movie_use_digital_release
        self._movie_digital_release_offset_days = movie_digital_release_offset_days
        self._last_download_date = last_download_date_fn

    def check_pre_air(self, subscribe, mediainfo,
                      as_of: Optional[date] = None,
                      episodes: Optional[list] = None) -> Optional[PauseRecord]:
        """检查电影上映或剧集开播前是否应暂停。

        阈值 0 表示窗口收敛到上映/开播当日：当日之前暂停，当日恢复搜索。
        只有负阈值才表示关闭该规则，避免 0 被当作「不处理」。
        """
        today = as_of or date.today()
        media_type = resolve_subscribe_media_type(subscribe)

        if media_type == MediaType.MOVIE:
            if self._movie_air_days < 0:
                return None
            release_date, release_label = movie_release_anchor(
                mediainfo,
                use_digital_release=self._movie_use_digital_release,
                digital_release_offset_days=self._movie_digital_release_offset_days,
            )
            if release_date is None:
                # 上映日期无法解析时默认暂停，避免在不明窗口期下载
                return PauseRecord(
                    reason="pre_air",
                    since=0.0,
                    detail=f"{release_label}未知，暂停等待",
                )
            if today < release_date - timedelta(days=self._movie_air_days):
                return PauseRecord(
                    reason="pre_air",
                    since=0.0,
                    detail=f"{date_context(release_label, release_date, as_of=today)}，暂未到订阅窗口",
                )
            return None

        if media_type != MediaType.TV:
            return None

        if self._tv_air_days < 0:
            return None
        air_date = parse_date(get_tv_season_air_date(
            mediainfo,
            subscribe.season,
        ))
        if air_date is None:
            air_date = first_available_scope_episode_air_date(subscribe, episodes or [])
        if air_date is None and mediainfo.media_source == MediaSource.Douban:
            air_date = parse_date(mediainfo.release_date)
        if air_date is None:
            # 剧集没有任何可用排期时保持暂停，避免未知开播窗口被集数待定提前接管。
            return PauseRecord(
                reason="pre_air",
                since=0.0,
                detail="开播日期未知",
            )
        if today < air_date - timedelta(days=self._tv_air_days):
            return PauseRecord(
                reason="pre_air",
                since=0.0,
                detail=f"{date_context('开播日期', air_date, as_of=today)}，暂未到订阅窗口",
            )
        return None

    def check(self, subscribe, mediainfo, next_episode, latest_episode,
              episodes: Optional[list] = None,
              as_of: Optional[date] = None) -> Optional[PauseRecord]:
        """按聚合字段、SeasonScope 和 note 首待下载集检查是否应播出暂停。

        阈值 0 表示窗口收敛到播出当日：下一集还没到播出日就暂停，播出当日恢复搜索。
        只有负阈值才表示关闭该规则。
        """
        if self._pause_days < 0:
            return None
        today = as_of or date.today()

        signal: CompletionSignal = self._evidence_pipeline.evaluate(
            subscribe,
            mediainfo,
        ).primary_signal
        if signal.completed:
            return None

        resolved_next = resolve_airing_next_episode(
            subscribe,
            next_episode,
            episodes or [],
            as_of=today,
        )
        if resolved_next:
            next_air_date = episode_field(resolved_next, "air_date")
            air = parse_date(next_air_date)
            if air:
                days_until = (air - today).days
                if days_until > self._pause_days:
                    if self._within_pause_delay(subscribe, today):
                        return None
                    return PauseRecord(
                        reason="airing_gap",
                        since=0.0,
                        detail=f"{date_context('下一集日期', air, as_of=today)}",
                    )
                return None

        return None

    def should_resume_airing_gap(self, subscribe, mediainfo, next_episode,
                                 episodes: Optional[list] = None,
                                 current_record: Optional[PauseRecord] = None,
                                 as_of: Optional[date] = None) -> bool:
        """判断已有 airing_gap 暂停是否具备明确恢复证据。

        阈值 0 时恢复窗口收敛到播出当日，暂停说明里的下一集日期到期即恢复；
        只有负阈值才表示规则关闭，此时遗留的 airing_gap 暂停不再有依据。
        """
        return self.airing_gap_resume_detail(
            subscribe,
            mediainfo,
            next_episode,
            episodes=episodes,
            current_record=current_record,
            as_of=as_of,
        ) is not None

    def airing_gap_resume_detail(self, subscribe, mediainfo, next_episode,
                                 episodes: Optional[list] = None,
                                 current_record: Optional[PauseRecord] = None,
                                 as_of: Optional[date] = None) -> Optional[str]:
        """返回 airing_gap 暂停的当前恢复原因文案；不具备恢复条件时返回 None。

        完结信号解除时返回完结依据，避免通知复用暂停时保存的旧「下一集日期」；
        窗口解除时返回当前生效的下一集日期。
        """
        if self._pause_days < 0:
            # 播出间隔规则已关闭，遗留的 airing_gap 暂停不再有依据。
            return "播出间隔暂停规则已关闭"
        today = as_of or date.today()

        signal: CompletionSignal = self._evidence_pipeline.evaluate(
            subscribe,
            mediainfo,
        ).primary_signal
        if signal.completed:
            reason = (signal.reason or "").strip()
            if reason:
                return f"目标范围已播完（{reason}），不再等待下一集"
            return "目标范围已播完，不再等待下一集"

        paused_air_date = self._parse_pause_air_date(current_record)
        if paused_air_date and paused_air_date <= today:
            return f"下一集日期：{paused_air_date.isoformat()}，已进入播出窗口"

        resolved_next = self._resolve_airing_resume_episode(
            subscribe,
            next_episode,
            episodes or [],
            as_of=today,
        )
        if not resolved_next:
            return None
        next_air_date = episode_field(resolved_next, "air_date")
        air = parse_date(next_air_date)
        if not air:
            return None
        if (air - today).days <= self._pause_days:
            return f"下一集日期：{air.isoformat()}，已进入播出窗口"
        return None

    def _within_pause_delay(self, subscribe, today: date) -> bool:
        """最近一次下载仍在延迟期内时推迟播出间隔暂停，让刚更新的集继续搜索后续版本。

        0 表示不延迟（立即按原规则判定），负数（-1）表示关闭该延迟规则，两者都不推迟暂停。
        只推迟新建暂停；延迟期满后由下一次巡检按原规则暂停，已暂停订阅的恢复不受影响。
        """
        if self._pause_delay_days <= 0 or not self._last_download_date:
            return False
        last_download = self._last_download_date(subscribe)
        if not last_download:
            return False
        elapsed = (today - last_download).days
        if elapsed >= self._pause_delay_days:
            return False
        detail(
            f"播出暂停：{format_subscribe(subscribe)} 最近下载于 {last_download}，"
            f"仍在 {self._pause_delay_days} 天延迟期内，暂不暂停"
        )
        return True

    def _resolve_airing_resume_episode(self, subscribe, aggregate_episode,
                                       episodes: list, as_of: date):
        """解析 airing_gap 恢复使用的窗口集，允许下一集已进入下载窗口。"""
        resolved_next = resolve_airing_next_episode(
            subscribe,
            aggregate_episode,
            episodes,
            as_of=as_of,
        )
        if resolved_next:
            return resolved_next
        window_start = as_of - timedelta(days=self._pause_days)
        candidates = [
            episode
            for episode in episode_candidates_after(subscribe, episodes, date.min)
            if parse_date(episode_field(episode, "air_date")) >= window_start
        ]
        if not candidates:
            return None
        return min(
            candidates,
            key=lambda episode: (
                parse_date(episode_field(episode, "air_date")),
                episode_field(episode, "episode_number", 0),
            ),
        )

    @staticmethod
    def _parse_pause_air_date(record: Optional[PauseRecord]) -> Optional[date]:
        """从已保存的播出暂停说明中提取当时的下一集日期。"""
        if not record or record.reason != "airing_gap" or not record.detail:
            return None
        match = re.search(r"\d{4}-\d{2}-\d{2}", record.detail)
        if not match:
            return None
        return parse_date(match.group(0))
