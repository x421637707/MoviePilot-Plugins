"""入库日报：每天定点把 Emby 当日新入库汇总推送到企业微信。

定点查 Emby 已选媒体库，与已推送台账 diff 出真新入库（洗版/多版本/
整库重建不误报），剧集按剧+季聚合，随机抽一部 TMDB 横版 backdrop
作头图，经独立企业微信应用直连发送（与 MP 现有通知剥离，多人同一份；
亦可切复用 MP 通知渠道、群机器人 webhook 或 PushPlus 群组）。
首次运行先把现存全库登记为基线，之后只报基线之后的新入库；
新纳入范围的媒体库同样先静默登记基线，不把存量当新入库刷屏。
"""

from __future__ import annotations

import threading
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Set, Tuple

import requests
from apscheduler.triggers.cron import CronTrigger
from pydantic import BaseModel, Field

from app.chain.tmdb import TmdbChain
from app.schemas import Response
from app.schemas.types import MediaType, MessageType, NotificationChannel
from app.sdk.logging import logger
from app.sdk.plugin import _PluginBase
from app.sdk.services import MediaServerHelper

from .digest import (
    DEFAULT_CONFIG, aggregate, entry_keys, filter_new_entries,
    full_listing, make_channel, new_library_ids, normalize_config,
    normalize_items, decide_action, parse_push_time, pick_backdrop,
    preview_channel_info, render_digest, send_digest,
    suggest_library_ids, tmdb_id_of, window_start,
)

LEDGER_KEY = "ledger"
STATE_KEY = "state"
HISTORY_LIMIT = 30


class StatusData(BaseModel):
    config: Dict[str, Any] = Field(default_factory=dict)
    libraries: List[Dict[str, Any]] = Field(default_factory=list)
    suggested_library_ids: List[str] = Field(default_factory=list)
    new_library_ids: List[str] = Field(default_factory=list)
    server: str = ""
    baseline_done: bool = False
    ledger_count: int = 0
    last_push_at: str = ""
    last_error: str = ""
    history: List[Dict[str, Any]] = Field(default_factory=list)
    last_digest: Dict[str, Any] = Field(default_factory=dict)


class PreviewData(BaseModel):
    title: str = ""
    content: str = ""
    backdrop_url: str = ""
    movie_count: int = 0
    series_count: int = 0
    episode_count: int = 0
    new_count: int = 0
    listing: List[str] = Field(default_factory=list)
    note: str = ""
    channel: str = "wecom_app"
    chunk_count: int = 1
    chunk_bytes: List[int] = Field(default_factory=list)
    card_description: str = ""
    card_bytes: int = 0
    card_included: int = 0
    card_omitted: int = 0


class EmbyReader:
    """借 MoviePilot 已连接的 Emby 实例做只读访问（Key 只走请求头）。"""

    FIELDS = ("ProviderIds,ProductionYear,SeriesId,SeriesName,"
              "ParentIndexNumber,IndexNumber,IndexNumberEnd,DateCreated")

    def __init__(self) -> None:
        services = MediaServerHelper().get_services(type_filter="emby") or {}
        if not services:
            raise RuntimeError("没有可用的 Emby 媒体服务器，请先在 MoviePilot 中连接")
        self.server_name, service = next(iter(services.items()))
        instance = service.instance
        host = str(getattr(instance, "_host", "") or "").rstrip("/")
        apikey = str(getattr(instance, "_apikey", "") or "")
        if not host or not apikey:
            raise RuntimeError("Emby 实例缺少地址或 API Key")
        if not host.endswith("/emby"):
            host = f"{host}/emby"
        self.host = host
        self._apikey = apikey
        self._session = requests.Session()
        self._user_id = ""

    def _get(self, path: str, params: Optional[Dict[str, Any]] = None,
             timeout: int = 120) -> Any:
        # API Key 走 X-Emby-Token 请求头，不进 URL 查询串（防日志记录密钥）
        resp = self._session.get(
            f"{self.host}{path}", params=params or {},
            headers={"X-Emby-Token": self._apikey}, timeout=timeout)
        resp.raise_for_status()
        return resp.json()

    def user_id(self) -> str:
        if not self._user_id:
            users = self._get("/Users") or []
            if not users:
                raise RuntimeError("Emby 未返回任何用户")
            self._user_id = str(users[0].get("Id") or "")
        return self._user_id

    def libraries(self) -> List[Dict[str, Any]]:
        views = self._get(f"/Users/{self.user_id()}/Views") or {}
        result = []
        for item in views.get("Items") or []:
            ctype = str(item.get("CollectionType") or "").lower()
            if ctype not in ("movies", "tvshows", "boxsets", ""):
                continue
            result.append({
                "id": str(item.get("Id") or ""),
                "name": str(item.get("Name") or ""),
                "type": "电视剧" if ctype == "tvshows" else "电影",
                "collection_type": ctype,
            })
        return [lib for lib in result if lib["id"] and lib["name"]]

    def items(self, library_id: str) -> List[Dict[str, Any]]:
        result: List[Dict[str, Any]] = []
        start = 0
        while True:
            payload = self._get(f"/Users/{self.user_id()}/Items", {
                "ParentId": library_id, "Recursive": "true",
                "IncludeItemTypes": "Movie,Series,Episode",
                "Fields": self.FIELDS, "Limit": 1000, "StartIndex": start,
            }, timeout=180) or {}
            batch = payload.get("Items") or []
            for item in batch:
                item["_library_id"] = library_id
            result.extend(batch)
            start += len(batch)
            if not batch or start >= int(payload.get("TotalRecordCount") or 0):
                return result


class EmbyDailyDigest(_PluginBase):
    """入库日报插件主类。"""

    plugin_name = "入库日报"
    plugin_desc = "每天定点汇总 Emby 当日新入库（电影逐部、剧集按季聚合、随机横版头图），经独立企业微信应用直连推送（与 MP 通知剥离，可切复用 MP 渠道/群机器人/PushPlus），多人同一份；台账去重，洗版与多版本不误报，无新增静默。"
    plugin_icon = "Emby_A.png"
    plugin_version = "1.1.2"
    plugin_label = "Emby,入库,日报,企业微信,应用,群机器人,PushPlus,通知"
    plugin_author = "x421637707"
    author_url = "https://github.com/x421637707"
    plugin_config_prefix = "embydailydigest_"
    plugin_order = 65
    auth_level = 1

    _enabled = False
    _config: Dict[str, Any]
    _lock: Optional[threading.Lock] = None

    def __init__(self) -> None:
        super().__init__()
        self._config = normalize_config(None)
        self._lock = threading.Lock()

    def init_plugin(self, config: Optional[dict] = None) -> None:
        self._config = normalize_config(config or {})
        self._enabled = self._config["enabled"]
        if self._lock is None:
            self._lock = threading.Lock()
        logger.info(
            f"入库日报：{'已启用' if self._enabled else '未启用'}，"
            f"推送时间 {self._config['push_time']}，"
            f"已选媒体库 {len(self._config['libraries'])} 个，"
            f"渠道 {self._config['channel']}，"
            f"渠道凭据 {'已配置' if (self._config['wecom_secret'] or self._config['wecom_webhook'] or self._config['pushplus_token']) else '未配置'}")

    def get_state(self) -> bool:
        return self._enabled

    @staticmethod
    def get_command() -> List[Dict[str, Any]]:
        return []

    def get_api(self) -> List[Dict[str, Any]]:
        return [
            {"path": "/status", "endpoint": self.api_status, "methods": ["GET"],
             "auth": "bear", "summary": "状态、媒体库与推送记录",
             "response_model": Response[StatusData]},
            {"path": "/preview", "endpoint": self.api_preview, "methods": ["POST"],
             "auth": "bear", "summary": "预览今日日报（不发送）",
             "response_model": Response[PreviewData]},
            {"path": "/send_now", "endpoint": self.api_send_now, "methods": ["POST"],
             "auth": "bear", "summary": "立即发送日报",
             "response_model": Response[PreviewData]},
        ]

    def get_service(self) -> List[Dict[str, Any]]:
        if not self._enabled:
            return []
        hour, minute = parse_push_time(self._config["push_time"])
        trigger = CronTrigger(hour=hour, minute=minute)
        return [{"id": f"{self.__class__.__name__}.daily",
                 "name": "入库日报定时推送",
                 "trigger": trigger, "func": self.run_scheduled, "kwargs": {}}]

    @staticmethod
    def get_render_mode() -> Tuple[str, str]:
        return "vue", "dist/assets"

    def get_form(self) -> Tuple[List[dict], Dict[str, Any]]:
        return [], dict(DEFAULT_CONFIG)

    def get_page(self) -> List[dict]:
        return []

    def stop_service(self) -> None:
        pass

    # ---------- 状态与台账 ----------

    def _state(self) -> Dict[str, Any]:
        raw = self.get_data(STATE_KEY)
        state = dict(raw) if isinstance(raw, dict) else {}
        state.setdefault("baseline_done", False)
        state.setdefault("baselined_library_ids", [])
        state.setdefault("last_push_at", "")
        state.setdefault("last_error", "")
        state.setdefault("history", [])
        state.setdefault("last_digest", {})
        return state

    def _ledger(self) -> Set[str]:
        raw = self.get_data(LEDGER_KEY)
        return {str(k) for k in raw} if isinstance(raw, list) else set()

    def _save_ledger(self, ledger: Set[str]) -> None:
        self.save_data(LEDGER_KEY, sorted(ledger))

    def _record_history(self, state: Dict[str, Any], entry: Dict[str, Any]) -> None:
        history = [entry] + list(state.get("history") or [])
        state["history"] = history[:HISTORY_LIMIT]

    @staticmethod
    def _now_text(now: Optional[datetime] = None) -> str:
        return (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")

    # ---------- 数据采集 ----------

    def _collect(self, reader: EmbyReader) -> Tuple[List[Dict[str, Any]], List[str]]:
        """已选库全部条目 → 日报条目；返回 (条目, 已选库ID)。"""
        selected = [str(x) for x in self._config["libraries"]]
        if not selected:
            raise RuntimeError("未选择媒体库，请先在设置页勾选")
        entries: List[Dict[str, Any]] = []
        for library_id in selected:
            items = reader.items(library_id)
            series_tmdb = {
                str(item.get("Id") or ""): tmdb_id_of(item)
                for item in items if str(item.get("Type") or "") == "Series"}
            entries.extend(normalize_items(items, series_tmdb))
        return entries, selected

    @staticmethod
    def _fetch_backdrop_path(tmdb_id: str, media_type: str) -> str:
        mtype = MediaType.TV if media_type == "tv" else MediaType.MOVIE
        info = TmdbChain().tmdb_info(tmdbid=int(tmdb_id), mtype=mtype) or {}
        return str(info.get("backdrop_path") or "")

    def _build_preview(self, new_entries: List[Dict[str, Any]],
                       now: datetime, note: str = "") -> PreviewData:
        agg = aggregate(new_entries)
        backdrop = pick_backdrop(agg["candidates"], self._fetch_backdrop_path)
        rendered = render_digest(agg, now, self._config["fold_limit"],
                                 backdrop["url"], backdrop["title"],
                                 channel=self._config["channel"])
        channel_info = preview_channel_info(
            self._config["channel"], rendered["content"],
            card_description=rendered["card_description"])
        return PreviewData(
            title=rendered["title"], content=rendered["content"],
            backdrop_url=backdrop["url"],
            movie_count=agg["movie_count"], series_count=agg["series_count"],
            episode_count=agg["episode_count"],
            new_count=len(entry_keys(new_entries)),
            listing=full_listing(agg), note=note,
            channel=channel_info["channel"],
            chunk_count=channel_info["chunk_count"],
            chunk_bytes=channel_info["chunk_bytes"],
            card_description=rendered["card_description"],
            card_bytes=rendered["card_bytes"],
            card_included=rendered["card_included"],
            card_omitted=rendered["card_omitted"])

    # ---------- 主流程 ----------

    def _prepare_new_entries(self, reader: EmbyReader, state: Dict[str, Any],
                             ledger: Set[str], now: datetime,
                             register_baseline: bool) -> Tuple[List[Dict[str, Any]], str]:
        """登记基线（首次/新纳入的库）并算出真新入库。

        register_baseline=False（预览且未建基线）时不写台账，
        改以近 24 小时 DateCreated 作样本口径。
        """
        entries, selected = self._collect(reader)
        baselined = {str(x) for x in state.get("baselined_library_ids") or []}
        fresh_libraries = [lid for lid in selected if lid not in baselined]
        if fresh_libraries and register_baseline:
            baseline_keys = entry_keys(
                [e for e in entries if e["library_id"] in fresh_libraries])
            ledger.update(baseline_keys)
            state["baselined_library_ids"] = sorted(baselined | set(selected))
            state["baseline_done"] = True
            self._save_ledger(ledger)
            self.save_data(STATE_KEY, state)
            logger.info(
                f"入库日报：基线登记 {len(baseline_keys)} 条"
                f"（{len(fresh_libraries)} 个媒体库），台账共 {len(ledger)} 条")
            return [], (f"已登记基线 {len(baseline_keys)} 条，"
                        "之后的新入库才进日报")
        if fresh_libraries and not register_baseline:
            since = window_start(None, now)
            sample = [e for e in entries
                      if e.get("date_created") and e["date_created"] > since]
            return filter_new_entries(sample, set()), (
                "样本口径：近 24 小时入库（正式启用先登记基线，"
                "只报基线之后的新入库）")
        return filter_new_entries(entries, ledger), ""

    def run_digest(self, send: bool) -> PreviewData:
        """预览（send=False）或发送日报；发送成功才推进台账与 last_push。"""
        now = datetime.now()
        with self._lock:
            state = self._state()
            ledger = self._ledger()
            reader = EmbyReader()
            new_entries, note = self._prepare_new_entries(
                reader, state, ledger, now, register_baseline=send)
            preview = self._build_preview(new_entries, now, note)
            if not send:
                return preview

            if note and not new_entries:
                # 刚登记基线：不发日报，推进 last_push 作为窗口起点
                state["last_push_at"] = self._now_text(now)
                state["last_error"] = ""
                self._record_history(state, {
                    "at": self._now_text(now), "status": "baseline",
                    "title": note, "movie_count": 0, "series_count": 0,
                    "episode_count": 0})
                self.save_data(STATE_KEY, state)
                return preview

            action = decide_action(preview.new_count,
                                   self._config["anomaly_limit"])
            if action == "empty":
                state["last_push_at"] = self._now_text(now)
                state["last_error"] = ""
                self._record_history(state, {
                    "at": self._now_text(now), "status": "empty",
                    "title": "无新增，静默不发", "movie_count": 0,
                    "series_count": 0, "episode_count": 0})
                self.save_data(STATE_KEY, state)
                logger.info("入库日报：无新增，静默不发")
                return preview

            anomaly_limit = self._config["anomaly_limit"]
            if action == "blocked":
                message = (f"新增 {preview.new_count} 条超过异常保护阈值 "
                           f"{anomaly_limit}，已拦截不发（疑似扫库重建；"
                           "确认无误后调高阈值再手动发送）")
                state["last_error"] = message
                self._record_history(state, {
                    "at": self._now_text(now), "status": "blocked",
                    "title": message, "movie_count": preview.movie_count,
                    "series_count": preview.series_count,
                    "episode_count": preview.episode_count})
                state["last_digest"] = {
                    "at": self._now_text(now), "title": preview.title,
                    "content": preview.content, "listing": preview.listing}
                self.save_data(STATE_KEY, state)
                logger.error(f"入库日报：{message}")
                preview.note = message
                return preview

            channel = make_channel(self._config,
                                   mp_post_fn=self._mp_wechat_post)
            ok, message, attempts = send_digest(
                channel, preview.title, preview.content,
                image_url=preview.backdrop_url,
                description=preview.card_description)
            if not ok:
                state["last_error"] = f"{message}（已重试 {attempts} 次）"
                self._record_history(state, {
                    "at": self._now_text(now), "status": "failed",
                    "title": state["last_error"],
                    "movie_count": preview.movie_count,
                    "series_count": preview.series_count,
                    "episode_count": preview.episode_count})
                self.save_data(STATE_KEY, state)
                logger.error(f"入库日报：发送失败：{state['last_error']}")
                preview.note = state["last_error"]
                return preview

            ledger.update(entry_keys(new_entries))
            self._save_ledger(ledger)
            state["last_push_at"] = self._now_text(now)
            state["last_error"] = ""
            state["last_digest"] = {
                "at": self._now_text(now), "title": preview.title,
                "content": preview.content, "listing": preview.listing}
            self._record_history(state, {
                "at": self._now_text(now), "status": "sent",
                "title": preview.title, "movie_count": preview.movie_count,
                "series_count": preview.series_count,
                "episode_count": preview.episode_count})
            self.save_data(STATE_KEY, state)
            logger.info(
                f"入库日报：已推送（电影 {preview.movie_count} 部、"
                f"剧 {preview.series_count} 部 {preview.episode_count} 集，"
                f"尝试 {attempts} 次）")
            preview.note = "已发送"
            return preview

    def run_scheduled(self) -> None:
        if not self._enabled:
            return
        try:
            self.run_digest(send=True)
        except Exception as err:
            logger.error(f"入库日报：定时推送失败：{err}", exc_info=True)
            try:
                state = self._state()
                state["last_error"] = str(err)
                self._record_history(state, {
                    "at": self._now_text(), "status": "failed",
                    "title": str(err), "movie_count": 0,
                    "series_count": 0, "episode_count": 0})
                self.save_data(STATE_KEY, state)
            except Exception:
                pass

    # ---------- API ----------

    def _mp_wechat_post(self, title: str, text: str,
                        image: Optional[str] = None,
                        native_image: bool = False) -> None:
        """复用 MP 现有企业微信应用通知渠道（备选渠道专用）。"""
        self.post_message(channel=NotificationChannel.Wechat,
                          mtype=MessageType.MediaServer,
                          title=title, text=text, image=image,
                          native_image=native_image)

    def _public_config(self) -> Dict[str, Any]:
        # secret/webhook/token 只报是否已配置，绝不回显原文
        config = dict(self._config)
        config["has_token"] = bool(config.pop("pushplus_token", ""))
        config["has_webhook"] = bool(config.pop("wecom_webhook", ""))
        config["has_secret"] = bool(config.pop("wecom_secret", ""))
        return config

    def api_status(self) -> Response[StatusData]:
        state = self._state()
        libraries: List[Dict[str, Any]] = []
        server = ""
        error = ""
        try:
            reader = EmbyReader()
            server = reader.server_name
            libraries = reader.libraries()
        except Exception as err:
            error = str(err)
        return Response(success=True, data=StatusData(
            config=self._public_config(),
            libraries=libraries,
            suggested_library_ids=suggest_library_ids(libraries),
            new_library_ids=new_library_ids(
                libraries, self._config["known_library_ids"]),
            server=server,
            baseline_done=bool(state.get("baseline_done")),
            ledger_count=len(self._ledger()),
            last_push_at=str(state.get("last_push_at") or ""),
            last_error=error or str(state.get("last_error") or ""),
            history=list(state.get("history") or []),
            last_digest=dict(state.get("last_digest") or {})))

    def api_preview(self) -> Response[PreviewData]:
        try:
            return Response(success=True, data=self.run_digest(send=False))
        except Exception as err:
            logger.error(f"入库日报：预览失败：{err}", exc_info=True)
            return Response(success=False, message=str(err), data=PreviewData())

    def api_send_now(self) -> Response[PreviewData]:
        try:
            data = self.run_digest(send=True)
            ok = data.note in ("已发送",) or "基线" in data.note or not data.new_count
            return Response(success=ok, message=data.note, data=data)
        except Exception as err:
            logger.error(f"入库日报：立即发送失败：{err}", exc_info=True)
            return Response(success=False, message=str(err), data=PreviewData())
