"""MoviePilot V3 适配入口。"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from app.schemas.types import EventType, MediaImageType, MediaSource, MediaType, MessageType
from app.sdk.events import Event, eventmanager
from app.sdk.logging import logger
from app.sdk.media import MetaInfoPath, resolve_media_identity
from app.sdk.network import WebUtils
from app.sdk.plugin import _PluginBase
from app.sdk.services import MediaServerHelper

from .core import MediaServerNotifyCore, build_library_records, merge_ip_location


class MediaServerNotifyPlus(MediaServerNotifyCore, _PluginBase):
    """支持按事件类型自定义字段的媒体服务器通知。"""

    plugin_name = "媒体库通知（X魔改版）"
    plugin_desc = "可自定义字段的媒体服务器通知；播放通知封面改为优先使用该集截图，取不到时回退整剧横图/海报。基于 changzhanghs 上游魔改"
    plugin_icon = "mediaplay.png"
    plugin_version = "3.1.21"
    plugin_author = "x421637707"
    author_url = "https://github.com/x421637707"
    plugin_config_prefix = "mediaservernotifyplus_"
    plugin_order = 14
    auth_level = 1

    _notification_type = MessageType.MediaServer

    def __init__(self) -> None:
        _PluginBase.__init__(self)
        self._initialize_core()

    @eventmanager.register(EventType.WebhookMessage)
    def send(self, event: Event) -> None:
        self.handle_webhook(event)

    def _server_options(self) -> List[Dict[str, str]]:
        try:
            return [
                {"title": config.name, "value": config.name}
                for config in MediaServerHelper().get_configs().values()
            ]
        except Exception as error:
            logger.debug(f"读取媒体服务器配置失败：{error}")
            return []

    def _mtype_options(self) -> List[Dict[str, str]]:
        # 场景值即中文名，以宿主 MessageType 枚举为准，不硬编码。
        return [{"title": member.value, "value": member.value} for member in MessageType]

    def _resolve_notification_type(self, value: str) -> Optional[MessageType]:
        try:
            return MessageType(value)
        except Exception:
            return None

    def _services(self, channel: Optional[str] = None) -> dict:
        try:
            return MediaServerHelper().get_services(
                type_filter=channel,
                name_filters=self._mediaservers or None,
            ) or {}
        except Exception as error:
            logger.debug(f"读取媒体服务器实例失败：{error}")
            return {}

    def _service_allowed(self, info: Any) -> bool:
        services = self._services(getattr(info, "channel", None))
        server_name = getattr(info, "server_name", None)
        return bool(services and (not server_name or server_name in services))

    def _service(self, server_name: Optional[str], channel: Optional[str] = None) -> Any:
        services = self._services(channel)
        if server_name and server_name in services:
            return services[server_name]
        return next(iter(services.values()), None)

    def _discover_libraries(self) -> List[Dict[str, Any]]:
        records: List[Dict[str, Any]] = []
        for server_name, service_info in self._services().items():
            try:
                instance = service_info.instance
                libraries = instance.get_librarys() or []
                virtual_libraries = []
                for method_name in ("get_emby_virtual_folders", "get_jellyfin_virtual_folders"):
                    method = getattr(instance, method_name, None)
                    if callable(method):
                        virtual_libraries = method() or []
                        break
            except Exception as error:
                logger.debug(f"读取 {server_name} 媒体库失败：{error}")
                continue
            records.extend(build_library_records(server_name, libraries, virtual_libraries))
        return records

    @staticmethod
    def _names(values: Any, limit: int = 5) -> str:
        if not isinstance(values, list):
            return str(values or "")
        names = []
        for value in values[:limit]:
            if isinstance(value, dict):
                name = value.get("name") or value.get("iso_3166_1")
            else:
                name = value
            if name:
                names.append(str(name))
        return "、".join(names)

    def _resolve_identity(self, info: Any) -> Tuple[Optional[MediaSource], Optional[str]]:
        source, media_id = resolve_media_identity(media=info)
        if source and media_id:
            return source, str(media_id)
        # 删除后已无法回查条目，直接使用 Webhook 保留的 ProviderIds。
        provider_ids = self._raw_item(info).get("ProviderIds") or {}
        if isinstance(provider_ids, dict) and provider_ids.get("Tmdb"):
            return MediaSource.TMDB, str(provider_ids["Tmdb"])
        item_path = getattr(info, "item_path", None)
        if item_path:
            source, media_id = resolve_media_identity(media=MetaInfoPath(Path(str(item_path))))
            if source and media_id:
                return source, str(media_id)
        service_info = self._service(
            getattr(info, "server_name", None), getattr(info, "channel", None)
        )
        item_id = getattr(info, "item_id", None)
        if service_info and item_id:
            try:
                media_item = service_info.instance.get_iteminfo(item_id)
                source, media_id = resolve_media_identity(media=media_item)
                if source and media_id:
                    return source, str(media_id)
            except Exception as error:
                logger.debug(f"从媒体服务器解析媒体身份失败：{error}")
        return None, None

    def _enrich_context(self, info: Any, context: Dict[str, Any]) -> None:
        action = str(context.get("_action") or "")
        if context.get("ip") and self._field_enabled(action, "ip"):
            try:
                location = WebUtils.get_location(str(context["ip"]))
                if location:
                    context["ip"] = merge_ip_location(context["ip"], location)
            except Exception as error:
                logger.debug(f"查询 IP 归属地失败：{error}")

        if action in {"auth_success", "auth_failed", "test"}:
            return

        source, media_id = self._resolve_identity(info)
        if not source or not media_id:
            return
        context["media_source"] = source.value if hasattr(source, "value") else str(source)
        context["media_id"] = media_id
        if source != MediaSource.TMDB:
            return
        kind = MediaType.MOVIE if str(getattr(info, "item_type", "")) == "MOV" else MediaType.TV
        context["tmdb_url"] = (
            f"https://www.themoviedb.org/movie/{media_id}"
            if kind == MediaType.MOVIE else f"https://www.themoviedb.org/tv/{media_id}"
        )
        # 播放事件优先使用该集截图，取不到再沿用媒体服务器图片或整剧图片。
        self._prefer_episode_still(info, context, media_id, kind)
        self._enrich_tmdb_image(
            info, context, media_id, kind,
            image_types=(MediaImageType.Poster,) if kind == MediaType.MOVIE else (
                MediaImageType.Backdrop, MediaImageType.Poster,
            ),
        )
        if not any(self._field_enabled(action, field) for field in (
            "rating", "region", "actors", "overview",
        )):
            return

        # TMDB ID 指向剧集本身，通知标题也应始终使用剧名。
        # 不再用季详情覆盖剧集标题，否则会显示成“第 1 季”。
        tmdb = self.chain.tmdb_info(tmdbid=media_id, mtype=kind) or {}
        title = tmdb.get("title") or tmdb.get("name")
        year = str(tmdb.get("release_date") or tmdb.get("first_air_date") or "")[:4]
        context["title"] = title or context["title"]
        context["year"] = year or context["year"]
        context["display_name"] = (
            f"{context['title']} ({context['year']})" if context.get("year") else context["title"]
        )
        context["overview"] = context.get("overview") or tmdb.get("overview") or ""
        vote = tmdb.get("vote_average")
        if vote not in (None, "", 0):
            context["rating"] = f"{float(vote):.1f}/10"
        credits = tmdb.get("credits") or {}
        context["actors"] = self._names(credits.get("cast") if isinstance(credits, dict) else [], 5)
        context["region"] = self._names(
            tmdb.get("production_countries") or tmdb.get("origin_country") or [], 3
        )

    def _prefer_episode_still(
        self, info: Any, context: Dict[str, Any], media_id: str, kind: Any
    ) -> None:
        """播放事件优先用该集截图做封面，取不到再沿用媒体服务器图片或整剧图片。

        仅对剧集播放类事件生效；季集号无法确定或 TMDB 无截图时保持原有封面。
        """
        if kind != MediaType.TV:
            return
        if not str(context.get("_action") or "").startswith("playback_"):
            return
        item = self._raw_item(info)
        season = item.get("ParentIndexNumber", item.get("parentIndex"))
        episode = item.get("IndexNumber", item.get("index"))
        season = season if season is not None else getattr(info, "season_id", None)
        episode = episode if episode is not None else getattr(info, "episode_id", None)
        try:
            season_number = int(season)
            episode_number = int(episode)
        except (TypeError, ValueError):
            return
        try:
            image = self.chain.obtain_specific_image(
                mediaid=media_id,
                mtype=kind,
                image_type=MediaImageType.Backdrop,
                season=season_number,
                episode=episode_number,
            )
        except Exception as error:
            logger.debug(f"补查单集截图失败：{error}")
            return
        if image and str(image).strip():
            context["_image"] = str(image).strip()

    # 洗版只读对账适配：凭据只从宿主媒体服务器配置进程内读取，
    # 不落日志；仅支持 Emby（Jellyfin/Plex 字段口径未验证，跳过）。
    def _wash_emby_configs(self) -> Dict[str, Tuple[str, str]]:
        configs: Dict[str, Tuple[str, str]] = {}
        for name, info in self._services().items():
            channel = str(getattr(info, "channel", "") or "").lower()
            if channel and channel != "emby":
                continue
            raw = getattr(getattr(info, "config", None), "config", None) or {}
            host = str(raw.get("host") or "")
            apikey = str(raw.get("apikey") or "")
            if not host or not apikey:
                continue
            if not host.endswith("/"):
                host += "/"
            if not host.startswith("http"):
                host = "http://" + host
            configs[name] = (host, apikey)
        return configs

    def _wash_servers(self) -> List[str]:
        return list(self._wash_emby_configs())

    def _wash_fetch_items(self, server_name: str, since_iso: Optional[str],
                          start: int, limit: int) -> Tuple[int, List[Dict[str, Any]]]:
        host, apikey = self._wash_emby_configs()[server_name]
        params: Dict[str, Any] = {
            "api_key": apikey,
            "Recursive": "true",
            "IncludeItemTypes": "Movie,Episode",
            "Fields": ("Path,DateCreated,DateModified,MediaSources,SeriesName,"
                       "ParentIndexNumber,IndexNumber,ProductionYear,ProviderIds,SeriesId"),
            "StartIndex": start,
            "Limit": limit,
            "SortBy": "DateModified",
            "SortOrder": "Ascending",
        }
        if since_iso:
            params["MinDateLastSaved"] = since_iso
        response = httpx.get(host + "emby/Items", params=params, timeout=60)
        response.raise_for_status()
        data = response.json() or {}
        items = data.get("Items") or []
        total = int(data.get("TotalRecordCount") or len(items))
        return total, [item for item in items if isinstance(item, dict)]

    def _wash_state_path(self) -> Path:
        return Path(self.get_data_path()) / "wash_reconcile_state.json"

    def _wash_state_load(self) -> Optional[Dict[str, Any]]:
        path = self._wash_state_path()
        if not path.exists():
            return None
        try:
            with path.open("r", encoding="utf-8") as handle:
                return json.load(handle)
        except Exception as error:
            # 日志跟随 wash_notify_enabled（core._wash_log 门控）；
            # 开关状态未初始化时默认关、静默重建基线。
            self._wash_log(f"[wash-reconcile] 快照读取失败，重建基线：{error}")
            return {"corrupt": True}

    @staticmethod
    def _atomic_write_json(path: Path, state: Dict[str, Any]) -> None:
        """唯一 tmp 名原子写 JSON：并发保存各写各的 tmp 再 replace，
        不再共用固定 tmp 名互相踩踏（先完成者 replace 后，后者
        的 tmp 已不存在而 FileNotFound，3.1.20 前残留状态两次
        写入失败即此因）。失败时清理自己的 tmp 并原样抛错，
        调用方 fail-open 语义不变。"""
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(state, handle, ensure_ascii=False)
            os.replace(tmp_name, path)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def _wash_state_save(self, state: Dict[str, Any]) -> None:
        self._atomic_write_json(self._wash_state_path(), state)

    # 跨类型残留去重状态：与洗版快照同一模式，get_data_path 下独立
    # JSON + tmp 原子替换。读取损坏返回标记由 core fail-open，
    # 下一次季/集删除记录时覆盖自愈。
    def _residual_state_path(self) -> Path:
        return Path(self.get_data_path()) / "residual_delete_state.json"

    def _residual_state_load(self) -> Optional[Dict[str, Any]]:
        path = self._residual_state_path()
        if not path.exists():
            return None
        try:
            with path.open("r", encoding="utf-8") as handle:
                return json.load(handle)
        except Exception as error:
            logger.info(
                f"[residual-dedup] 状态读取失败，fail-open 照常通知：{error}")
            return {"corrupt": True}

    def _residual_state_save(self, state: Dict[str, Any]) -> None:
        self._atomic_write_json(self._residual_state_path(), state)

    @staticmethod
    def _log_debug(message: str) -> None:
        logger.debug(message)

    @staticmethod
    def _log_error(message: str) -> None:
        logger.error(message, exc_info=True)

    @staticmethod
    def _log_info(message: str) -> None:
        logger.info(message)
