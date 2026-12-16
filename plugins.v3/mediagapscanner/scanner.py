"""媒体库缺集扫描：遍历 Emby 剧集库，对比 TMDB 已播集号生成缺集卡片。

本模块只读取媒体服务器与 TMDB 数据，不修改任何媒体文件。
完结状态通过宿主媒体识别结果的 status 字段判断。
"""

from __future__ import annotations

import threading
import time
from datetime import date, datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.chain.tmdb import TmdbChain
from app.domain.meta.metabase import MetaBase
from app.schemas.media import resolve_media_identity
from app.schemas.types import MediaSource, MediaType
from app.sdk.logging import logger
from app.sdk.services import MediaServerHelper

DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": False,
    "servers": [],
    "blocked_libraries": [],
    "cache_refresh_hours": 1,
    "cron": "",
    "onlyonce": False,
    "notify": True,
    "air_buffer_days": 1,
    "include_specials": False,
    "only_existing_seasons": True,
    "max_series": 0,
    "exempt_enabled": True,
    "takeover_enabled": False,
    # 记录列表：[{key, media_id, title, year, poster, type, created_at}]
    "manual_blocked": [],
    "completed_exempt": [],
    # 已恢复的完结免检键，恢复后不再自动免检
    "exempt_restored": [],
}

ENDED_STATUSES = {"ended", "canceled", "cancelled", "完结", "已完结", "ended series"}


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def _as_list(value: Any) -> List[str]:
    if isinstance(value, str):
        items = value.replace("，", ",").split(",")
    elif isinstance(value, (list, tuple, set)):
        items = list(value)
    else:
        items = []
    return [str(i).strip() for i in items if str(i).strip()]


def _as_records(value: Any) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    if not isinstance(value, list):
        return records
    seen = set()
    for item in value:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or item.get("media_id") or "").strip()
        if not key or key in seen:
            continue
        seen.add(key)
        records.append(
            {
                "key": key,
                "media_id": str(item.get("media_id") or key),
                "title": str(item.get("title") or ""),
                "year": str(item.get("year") or ""),
                "poster": str(item.get("poster") or ""),
                "type": str(item.get("type") or ""),
                "created_at": str(item.get("created_at") or ""),
            }
        )
    return records


def normalize_config(config: Optional[dict]) -> Dict[str, Any]:
    raw = dict(config or {})
    return {
        "enabled": bool(raw.get("enabled")),
        "servers": _as_list(raw.get("servers")),
        "blocked_libraries": _as_list(raw.get("blocked_libraries")),
        "cache_refresh_hours": max(0, _as_int(raw.get("cache_refresh_hours"), 1)),
        "cron": str(raw.get("cron") or "").strip(),
        "onlyonce": bool(raw.get("onlyonce")),
        "notify": bool(raw.get("notify", True)),
        "air_buffer_days": max(0, _as_int(raw.get("air_buffer_days"), 1)),
        "include_specials": bool(raw.get("include_specials")),
        "only_existing_seasons": bool(raw.get("only_existing_seasons", True)),
        "max_series": max(0, _as_int(raw.get("max_series"), 0)),
        "exempt_enabled": bool(raw.get("exempt_enabled", True)),
        "takeover_enabled": bool(raw.get("takeover_enabled")),
        "manual_blocked": _as_records(raw.get("manual_blocked")),
        "completed_exempt": _as_records(raw.get("completed_exempt")),
        "exempt_restored": _as_list(raw.get("exempt_restored")),
    }


def poster_url(path: Any) -> str:
    text = str(path or "").strip()
    if not text or text == "None":
        return ""
    if text.startswith("http"):
        if "/t/p/" in text:
            head, _, tail = text.partition("/t/p/")
            _, sep, rest = tail.partition("/")
            if sep and rest:
                return f"{head}/t/p/w300/{rest}"
        return text
    return f"https://image.tmdb.org/t/p/w300{text}"


def parse_air_date(value: Any) -> Optional[date]:
    text = str(value or "").strip()
    if len(text) < 10:
        return None
    for fmt in ("%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(text[:10], fmt).date()
        except ValueError:
            continue
    return None


def merge_cards(cards: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """同一部剧出现在多个媒体库/服务器时合并为一张卡片。

    已有集取并集，等价于缺失集取交集：某集只要在任一库里存在，
    就不算缺集。避免重复卡片和重复计数。
    """
    merged: Dict[str, Dict[str, Any]] = {}
    for card in cards:
        key = str(card.get("key") or "")
        if not key:
            continue
        if key not in merged:
            merged[key] = {
                **card,
                "seasons": [
                    {**row, "missing": list(row.get("missing") or [])}
                    for row in card.get("seasons") or []
                ],
            }
            continue
        target = merged[key]
        if not target.get("poster") and card.get("poster"):
            target["poster"] = card["poster"]
        rows = {row["season"]: row for row in target["seasons"]}
        target_seasons = set(target.get("existing_seasons") or [])
        for row in card.get("seasons") or []:
            season = row["season"]
            if season not in rows:
                if season in target_seasons:
                    # 本库该季已完整，另一库的缺集不算缺集。
                    continue
                # 本库未收录该季，另一库的缺集即整体缺集，并入。
                new_row = {**row, "missing": list(row.get("missing") or [])}
                target["seasons"].append(new_row)
                rows[season] = new_row
                continue
            rows[season]["missing"] = sorted(
                set(rows[season]["missing"]) & set(row.get("missing") or [])
            )
        target["seasons"] = [r for r in target["seasons"] if r["missing"]]
        target["existing_seasons"] = sorted(
            set(target.get("existing_seasons") or [])
            | set(card.get("existing_seasons") or [])
        )
    result = [c for c in merged.values() if c["seasons"]]
    for card in result:
        card["total_missing"] = sum(len(r["missing"]) for r in card["seasons"])
    return result


class GapScanner:
    """扫描 Emby 剧集缺集，输出按剧聚合的卡片与新发现的完结免检记录。"""

    def __init__(
        self,
        config: Dict[str, Any],
        stop_event: threading.Event,
        progress: Optional[Callable[[str], None]] = None,
        recognize: Optional[Callable[..., Any]] = None,
    ) -> None:
        self._config = config
        self._stop_event = stop_event
        self._progress = progress or (lambda text: None)
        self._recognize = recognize
        self._tmdb = TmdbChain()

    def scan(self) -> Dict[str, Any]:
        started = time.time()
        cards: List[Dict[str, Any]] = []
        errors: List[str] = []
        new_exempt: List[Dict[str, Any]] = []
        series_count = 0
        cancelled = False

        manual_keys = {r["key"] for r in self._config["manual_blocked"]}
        exempt_keys = {r["key"] for r in self._config["completed_exempt"]}
        restored_keys = set(self._config["exempt_restored"])
        blocked_libs = set(self._config["blocked_libraries"])

        for server_name, service_info in self._services(errors).items():
            if cancelled:
                break
            instance = service_info.instance
            for library in instance.get_librarys() or []:
                if self._stop_event.is_set():
                    cancelled = True
                    break
                if library.type != MediaType.TV.value:
                    continue
                library_name = str(library.name or "未命名媒体库")
                if library_name in blocked_libs:
                    continue
                self._progress(f"{server_name} / {library_name}")
                try:
                    items = list(instance.get_items(parent=library.item_id, limit=-1))
                except Exception as err:  # noqa: BLE001
                    logger.error(f"媒体库缺集扫描：读取媒体库 {library_name} 失败：{err}")
                    errors.append(f"{server_name} / {library_name}：读取条目失败（{err}）")
                    continue
                for item in items:
                    if self._stop_event.is_set():
                        cancelled = True
                        break
                    if not item or item.item_type != "Series":
                        continue
                    max_series = self._config["max_series"]
                    if max_series and series_count >= max_series:
                        errors.append(f"已达到单次扫描上限 {max_series} 部")
                        cancelled = True
                        break
                    series_count += 1
                    self._progress(f"{server_name} / {item.title or item.item_id}")
                    try:
                        card, exempt = self._series_card(
                            server_name, library_name, instance, item, errors,
                            manual_keys, exempt_keys, restored_keys,
                        )
                    except Exception as err:  # noqa: BLE001
                        logger.error(f"媒体库缺集扫描：处理 {item.title} 失败：{err}")
                        errors.append(f"{item.title}：{err}")
                        continue
                    if exempt:
                        new_exempt.append(exempt)
                        exempt_keys.add(exempt["key"])
                    if card:
                        cards.append(card)

        cards = merge_cards(cards)
        cards.sort(key=lambda c: (c["title"], c["year"]))
        return {
            "scanned_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "duration": round(time.time() - started, 1),
            "series": series_count,
            "cards": cards,
            "total_missing": sum(c["total_missing"] for c in cards),
            "errors": errors,
            "cancelled": cancelled,
            "new_exempt": new_exempt,
        }

    def _services(self, errors: List[str]) -> Dict[str, Any]:
        try:
            services = MediaServerHelper().get_services(
                type_filter="emby", name_filters=self._config["servers"] or None
            )
        except Exception as err:  # noqa: BLE001
            logger.error(f"媒体库缺集扫描：获取媒体服务器失败：{err}")
            errors.append(f"获取媒体服务器失败（{err}）")
            return {}
        active: Dict[str, Any] = {}
        for name, service_info in (services or {}).items():
            try:
                if service_info.instance.is_inactive():
                    errors.append(f"{name}：未连接，已跳过")
                    continue
            except Exception as err:  # noqa: BLE001
                errors.append(f"{name}：连接检查失败（{err}）")
                continue
            active[name] = service_info
        if not active:
            errors.append("没有可用的 Emby 媒体服务器，请检查媒体服务器配置与插件设置")
        return active

    def _series_card(
        self, server_name, library_name, instance, item, errors,
        manual_keys, exempt_keys, restored_keys,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        tmdb_id = self._tmdb_id(item)
        if not tmdb_id:
            errors.append(f"{item.title}：未识别到 TMDB ID，已跳过")
            return None, None
        key = str(tmdb_id)
        if key in manual_keys or key in exempt_keys:
            return None, None

        _, season_map = instance.get_tv_episodes(
            item_id=item.item_id,
            title=item.title,
            year=item.year,
            media_source=item.media_source,
            media_id=item.media_id,
        )
        season_map = season_map or {}
        seasons = self._tmdb.tmdb_seasons(tmdbid=int(tmdb_id)) or []
        deadline = date.today() - timedelta(days=self._config["air_buffer_days"])

        season_rows: List[Dict[str, Any]] = []
        poster = ""
        for season in seasons:
            if self._stop_event.is_set():
                break
            season_number = int(season.season_number or 0)
            if season_number == 0 and not self._config["include_specials"]:
                continue
            if self._config["only_existing_seasons"] and season_number not in season_map:
                continue
            episodes = self._tmdb.tmdb_episodes(tmdbid=int(tmdb_id), season=season_number) or []
            aired = []
            for episode in episodes:
                air_date = parse_air_date(episode.air_date)
                if air_date is None or air_date > deadline:
                    continue
                number = int(episode.episode_number or 0)
                if number > 0:
                    aired.append(number)
            if not aired:
                continue
            existing = {int(n) for n in (season_map.get(season_number) or []) if n}
            missing = sorted(set(aired) - existing)
            if not poster:
                poster = poster_url(getattr(season, "poster_path", None))
            if missing:
                season_rows.append(
                    {
                        "season": season_number,
                        "missing": missing,
                        "aired": len(aired),
                        "existing": len(existing & set(aired)),
                    }
                )
        if not season_rows:
            return None, None

        mediainfo = self._mediainfo(tmdb_id)
        if not poster and mediainfo is not None:
            poster = poster_url(getattr(mediainfo, "poster_path", None))

        # 完结免检：已完结且仍有缺集的剧集自动进入免检清单，不再展示卡片
        if (
            self._config["exempt_enabled"]
            and key not in restored_keys
            and self._is_ended(mediainfo)
        ):
            return None, {
                "key": key,
                "media_id": key,
                "title": str(item.title or ""),
                "year": str(item.year or ""),
                "poster": poster,
                "type": "completed",
                "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            }

        return {
            "key": key,
            "server": server_name,
            "library": library_name,
            "title": str(item.title or ""),
            "year": str(item.year or ""),
            "media_source": MediaSource.TMDB.value,
            "media_id": key,
            "poster": poster,
            "total_missing": sum(len(s["missing"]) for s in season_rows),
            "seasons": season_rows,
            "existing_seasons": sorted(int(s) for s in season_map.keys()),
        }, None

    def _mediainfo(self, tmdb_id: str) -> Optional[Any]:
        if not self._recognize:
            return None
        try:
            return self._recognize(
                mtype=MediaType.TV,
                media_source=MediaSource.TMDB,
                media_id=str(tmdb_id),
            )
        except Exception as err:  # noqa: BLE001
            logger.warning(f"媒体库缺集扫描：识别 {tmdb_id} 失败：{err}")
            return None

    @staticmethod
    def _is_ended(mediainfo: Optional[Any]) -> bool:
        if mediainfo is None:
            return False
        status = str(getattr(mediainfo, "status", "") or "").strip().lower()
        return status in ENDED_STATUSES

    def _tmdb_id(self, item: Any) -> Optional[str]:
        source, media_id = resolve_media_identity(item)
        if source == MediaSource.TMDB and media_id:
            return str(media_id)
        if not self._recognize or not item.title:
            return None
        try:
            meta = MetaBase(title=str(item.title))
            meta.type = MediaType.TV
            meta.name = str(item.title)
            if item.year:
                meta.year = str(item.year)
            mediainfo = self._recognize(meta=meta, mtype=MediaType.TV)
            if not mediainfo:
                return None
            fallback_source, fallback_id = resolve_media_identity(media=mediainfo)
            if fallback_source == MediaSource.TMDB and fallback_id:
                return str(fallback_id)
        except Exception as err:  # noqa: BLE001
            logger.warning(f"媒体库缺集扫描：{item.title} 回退识别失败：{err}")
        return None
