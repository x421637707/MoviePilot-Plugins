"""Emby元数据翻译：豆瓣中文优先 + AI 兜底，译文写神医 cachepro override + Emby People 回写。

与老 ETK 双跑对照：一期只处理增量（整理完成/手动/每日增量带上限），不碰存量全量。
部署前提：需把神医元数据缓存根目录挂载到 MP 容器 /emby-cachepro，未挂载时插件只报告不可写、不写任何文件。
"""
import asyncio
import json
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from apscheduler.triggers.cron import CronTrigger

from app.plugins import _PluginBase
from app.sdk.events import Event, eventmanager
from app.sdk.logging import logger
from app.sdk.network import RequestUtils
from app.sdk.services import MediaServerHelper
from app.schemas import NotificationType
from app.schemas.types import EventType

from .core import (
    CACHEPRO_MOUNT_HINT, RetryState, TranslationCache,
    apply_episode_translations, cachepro_check,
    apply_movie_translations, cap_items, collect_episode_texts,
    collect_movie_texts, needs_translation, override_path, quality_score,
    write_override,
)

_DEFAULTS = {
    "enabled": False,
    "auto_trigger": False,          # 首次部署默认关，手动单条验证后再开
    "notify": True,
    "libraries": [],                # Emby 库 ID 多选，空=不处理（默认不含 NSFW 由用户勾选决定）
    "emby_server": "",
    "cachepro_path": "/emby-cachepro",
    "ai_mode": "mp",                # mp=MP自带 / custom=单独配置
    "ai_endpoint": "",
    "ai_model": "",
    "ai_key": "",
    "douban_cookie": "",
    "douban_enabled": True,
    "max_actors": 30,
    "add_role_prefix": True,
    "remove_no_avatar": True,
    "manual_cap": 20,
    "daily_cap": 50,
    "daily_days": 7,
    "daily_cron": "30 3 * * *",
    "delay_seconds": 120,
}


class EmbyMetaTranslate(_PluginBase):
    plugin_name = "Emby元数据翻译"
    plugin_desc = "豆瓣中文优先、AI 兜底翻译演员/角色/简介，写入神医 cachepro override 并回写 Emby 演职人员；增量触发、带上限，与老 ETK 双跑对照。"
    plugin_icon = "Emby_A.png"
    plugin_version = "1.0.0"
    plugin_author = "x421637707"
    author_url = "https://github.com/x421637707/MoviePilot-Plugins"
    plugin_config_prefix = "embymetatranslate_"
    plugin_order = 30
    auth_level = 1

    def __init__(self):
        super().__init__()
        self._cfg = dict(_DEFAULTS)
        self._lock = threading.Lock()
        self._douban_last = 0.0
        self._status: Dict[str, Any] = {}

    # ---------- 配置 ----------
    def init_plugin(self, config: dict = None):
        cfg = dict(_DEFAULTS)
        if config:
            cfg.update({k: v for k, v in config.items() if k in _DEFAULTS})
        self._cfg = cfg
        self._status = self.get_data("status") or {}

    def get_state(self) -> bool:
        return bool(self._cfg.get("enabled"))

    def _cache(self) -> TranslationCache:
        return TranslationCache(self.get_data("translation_cache") or {})

    def _retry(self) -> RetryState:
        return RetryState(self.get_data("retry_state") or {})

    def _save_state(self, cache: TranslationCache, retry: RetryState):
        self.save_data("translation_cache", cache.dump())
        self.save_data("retry_state", retry.dump())
        self.save_data("status", self._status)

    # ---------- Emby ----------
    def _emby(self) -> Tuple[str, str, str]:
        helper = MediaServerHelper()
        name = (self._cfg.get("emby_server") or "").strip()
        service = None
        if name:
            service = helper.get_service(name=name, type_filter="emby")
        if not service:
            services = helper.get_services(type_filter="emby") or {}
            service = next(iter(services.values()), None)
        if not service:
            return "", "", ""
        host = (service.config.config.get("host") or "").strip()
        apikey = service.config.config.get("apikey") or ""
        try:
            user = service.instance.get_user() or ""
        except Exception:
            user = ""
        if host and not host.startswith("http"):
            host = "http://" + host
        if host and not host.endswith("/"):
            host += "/"
        return host, user, apikey

    def _emby_libraries(self) -> List[dict]:
        host, user, apikey = self._emby()
        if not host or not apikey:
            return []
        try:
            with RequestUtils().get_res(
                    f"{host}emby/Users/{user}/Views?api_key={apikey}") as res:
                items = (res.json() or {}).get("Items") or [] if res else []
            return [{"title": i.get("Name") or i.get("Id"), "value": i.get("Id")}
                    for i in items if i.get("Id")]
        except Exception as err:
            logger.warn(f"[Emby元数据翻译] 获取 Emby 库列表失败：{err}")
            return []

    def _people_update(self, people: List[Tuple[str, str]]) -> int:
        """Emby People 回写：按原名查 Person 条目，名称一致才改名写回。"""
        host, user, apikey = self._emby()
        if not host or not apikey or not people:
            return 0
        done = 0
        for old, new in dict(people).items():
            try:
                url = (f"{host}emby/Persons/{quote(old)}?api_key={apikey}")
                with RequestUtils().get_res(url) as res:
                    person = res.json() if res and res.status_code == 200 else None
                if not person or person.get("Name") != old or not person.get("Id"):
                    continue
                person["Name"] = new
                with RequestUtils().post_res(
                        f"{host}emby/Items/{person['Id']}?api_key={apikey}",
                        json=person) as res:
                    if res and res.status_code in (200, 204):
                        done += 1
            except Exception as err:
                logger.warn(f"[Emby元数据翻译] People 回写失败 {old}：{err}")
        return done

    # ---------- 翻译 ----------
    def _douban_person(self, title: str, names: List[str]) -> Dict[str, str]:
        """豆瓣中文优先（best-effort）：按片名搜条目，演职员中文名与英文名匹配。

        豆瓣接口可能风控/改版，失败一律返回空走 AI 兜底；冷却 1 秒。
        """
        if not self._cfg.get("douban_enabled") or not title or not names:
            return {}
        wait = 1.0 - (time.time() - self._douban_last)
        if wait > 0:
            time.sleep(wait)
        self._douban_last = time.time()
        headers = {"User-Agent": "Mozilla/5.0", "Referer": "https://movie.douban.com/"}
        cookie = (self._cfg.get("douban_cookie") or "").strip()
        if cookie:
            headers["Cookie"] = cookie
        try:
            url = f"https://movie.douban.com/j/subject_suggest?q={quote(title)}"
            with RequestUtils(headers=headers).get_res(url) as res:
                data = res.json() if res and res.status_code == 200 else []
            out: Dict[str, str] = {}
            for item in data or []:
                for person in (item.get("casts") or []) + (item.get("directors") or []):
                    cn = (person.get("name") or "").strip()
                    en = (person.get("name_en") or "").strip()
                    if cn and en and en in names:
                        out[en] = cn
            return out
        except Exception as err:
            logger.warn(f"[Emby元数据翻译] 豆瓣查询失败，走 AI 兜底：{err}")
            return {}

    def _ai_translate(self, texts: List[str], kind: str) -> Dict[str, str]:
        if not texts:
            return {}
        prompt = (
            "把下面影视元数据逐条翻译成简体中文，只输出 JSON 对象，键为原文、值为译文，"
            "不要解释。人名用通行中文译名，角色名只译角色本身不要加“饰”，简介保持原意简洁。\n"
            + json.dumps(texts, ensure_ascii=False))
        raw = ""
        if self._cfg.get("ai_mode") == "custom":
            endpoint = (self._cfg.get("ai_endpoint") or "").strip().rstrip("/")
            model = (self._cfg.get("ai_model") or "").strip()
            key = (self._cfg.get("ai_key") or "").strip()
            if not endpoint or not model:
                logger.warn("[Emby元数据翻译] AI 单独配置未填 endpoint/模型，跳过 AI 兜底")
                return {}
            headers = {"Content-Type": "application/json"}
            if key:
                headers["Authorization"] = f"Bearer {key}"
            with RequestUtils(headers=headers).post_res(
                    f"{endpoint}/chat/completions",
                    json={"model": model, "temperature": 0.2,
                          "messages": [{"role": "user", "content": prompt}]}) as res:
                if not res or res.status_code != 200:
                    logger.warn(f"[Emby元数据翻译] AI 请求失败 status={getattr(res, 'status_code', None)}")
                    return {}
                raw = ((res.json().get("choices") or [{}])[0]
                       .get("message", {}).get("content") or "")
        else:
            raw = self._mp_llm(prompt)
        try:
            start, end = raw.find("{"), raw.rfind("}")
            parsed = json.loads(raw[start:end + 1]) if start >= 0 else {}
            return {k: str(v).strip() for k, v in parsed.items()
                    if k in texts and v and str(v).strip() != k}
        except Exception as err:
            logger.warn(f"[Emby元数据翻译] AI 结果解析失败：{err}")
            return {}

    def _mp_llm(self, prompt: str) -> str:
        """MP 自带 AI：走 app.agent.llm.helper.LLMHelper（读 MP 的 LLM_* 配置）。"""
        try:
            from app.agent.llm.helper import LLMHelper
        except Exception as err:
            logger.warn(f"[Emby元数据翻译] MP 自带 AI 接口不可用：{err}")
            return ""

        async def _run() -> str:
            llm = await LLMHelper.get_llm(temperature=0.2)
            try:
                resp = await llm.ainvoke(prompt)
                return getattr(resp, "content", "") or str(resp)
            finally:
                close = getattr(LLMHelper, "close_llm", None)
                if close:
                    try:
                        await close(llm)
                    except Exception:
                        pass

        try:
            return asyncio.run(_run())
        except Exception as err:
            logger.warn(f"[Emby元数据翻译] MP 自带 AI 调用失败：{err}")
            return ""

    def _translate(self, grouped: Dict[str, List[str]], title: str,
                   cache: TranslationCache) -> Dict[str, str]:
        out: Dict[str, str] = {}
        for kind, texts in grouped.items():
            pending = []
            for t in texts:
                hit = cache.get(t)
                if hit:
                    out[t] = hit
                else:
                    pending.append(t)
            if kind == "person" and pending:
                douban = self._douban_person(title, pending)
                for k, v in douban.items():
                    out[k] = v
                    cache.put(k, v, "douban")
                pending = [t for t in pending if t not in out]
            if pending:
                ai = self._ai_translate(pending, kind)
                for k, v in ai.items():
                    out[k] = v
                    cache.put(k, v, "ai")
        return out

    # ---------- 处理单条目 ----------
    def process_item(self, media_type: str, tmdb_id: Any, title: str = "") -> dict:
        cachepro = (self._cfg.get("cachepro_path") or "/emby-cachepro").strip()
        root = Path(cachepro)
        check = cachepro_check(cachepro)
        if not check["writable"]:
            msg = check["message"]
            logger.error(f"[Emby元数据翻译] {msg}")
            return {"ok": False, "error": msg, "changed": 0}
        cache, retry = self._cache(), self._retry()
        key = f"{media_type}:{tmdb_id}"
        if not retry.should_try(key):
            return {"ok": False, "error": "重试冷却中", "changed": 0}
        backup_root = root / "override" / ".embymetatranslate-backup"
        total_changed, people_all, files = 0, [], 0
        try:
            if media_type == "movie":
                paths = [override_path(cachepro, "movie", tmdb_id)]
            else:
                tv_dir = root / "override" / "tmdb-tv" / str(tmdb_id)
                paths = sorted(tv_dir.glob("season-*-episode-*.json"))[:50] \
                    if tv_dir.is_dir() else []
            if not paths or not any(p.exists() for p in paths):
                raise FileNotFoundError("override 文件不存在（神医尚未刮削），稍后增量再试")
            for path in paths:
                if not path.exists():
                    continue
                data = json.loads(path.read_text(encoding="utf-8"))
                item_title = title or data.get("title") or data.get("name") or ""
                if media_type == "movie":
                    grouped = collect_movie_texts(data, int(self._cfg["max_actors"]))
                    tr = self._translate(grouped, item_title, cache)
                    data, changed, people = apply_movie_translations(
                        data, tr, int(self._cfg["max_actors"]),
                        bool(self._cfg["add_role_prefix"]),
                        bool(self._cfg["remove_no_avatar"]))
                else:
                    grouped = collect_episode_texts(data)
                    tr = self._translate(grouped, item_title, cache)
                    data, changed, people = apply_episode_translations(
                        data, tr, bool(self._cfg["add_role_prefix"]))
                if changed:
                    write_override(path, data, backup_root=backup_root)
                    files += 1
                total_changed += changed
                people_all.extend(people)
            people_done = self._people_update(people_all)
            retry.record_success(key)
            result = {"ok": True, "changed": total_changed, "files": files,
                      "people_updated": people_done, "title": title}
        except Exception as err:
            retry.record_failure(key, str(err))
            result = {"ok": False, "error": str(err), "changed": total_changed}
            logger.error(f"[Emby元数据翻译] 处理 {key} 失败：{err}")
        self._status = {"last_run": int(time.time()), "last_item": key,
                        "last_result": result}
        self._save_state(cache, retry)
        return result

    # ---------- 扫描 ----------
    def scan_recent(self, cap: int, days: int) -> dict:
        host, user, apikey = self._emby()
        libraries = self._cfg.get("libraries") or []
        if not host or not apikey:
            return {"ok": False, "error": "未找到 Emby 服务配置"}
        if not libraries:
            return {"ok": False, "error": "未选择媒体库（默认不处理任何库）"}
        since = time.time() - max(1, days) * 86400
        candidates = []
        for lib in libraries:
            url = (f"{host}emby/Users/{user}/Items?ParentId={lib}&Recursive=true"
                   f"&IncludeItemTypes=Movie,Series&SortBy=DateCreated&SortOrder=Descending"
                   f"&Fields=ProviderIds,DateCreated&Limit={cap * 3}&api_key={apikey}")
            try:
                with RequestUtils().get_res(url) as res:
                    items = (res.json() or {}).get("Items") or [] if res else []
            except Exception as err:
                logger.warn(f"[Emby元数据翻译] 扫描库 {lib} 失败：{err}")
                continue
            for item in items:
                tmdb = (item.get("ProviderIds") or {}).get("Tmdb")
                if not tmdb:
                    continue
                created = item.get("DateCreated") or ""
                try:
                    ts = time.mktime(time.strptime(created[:19], "%Y-%m-%dT%H:%M:%S"))
                except Exception:
                    ts = time.time()
                if ts >= since:
                    candidates.append((
                        "movie" if item.get("Type") == "Movie" else "tv",
                        tmdb, item.get("Name") or ""))
        picked, dropped = cap_items(candidates, cap)
        results = [self.process_item(t, i, title) for t, i, title in picked]
        summary = {"ok": True, "candidates": len(candidates), "processed": len(picked),
                   "dropped_by_cap": dropped,
                   "changed": sum(r.get("changed") or 0 for r in results),
                   "failed": sum(1 for r in results if not r.get("ok"))}
        logger.info(f"[Emby元数据翻译] 增量扫描完成：{summary}")
        if self._cfg.get("notify"):
            self.post_message(mtype=NotificationType.Plugin, title="🎬 Emby元数据翻译",
                              text=f"处理 {summary['processed']} 条，改动 {summary['changed']} 处，"
                                   f"失败 {summary['failed']} 条"
                                   + (f"，超上限跳过 {dropped} 条" if dropped else ""))
        return summary

    def daily_job(self):
        if self.get_state():
            self.scan_recent(int(self._cfg["daily_cap"]), int(self._cfg["daily_days"]))

    # ---------- 事件 ----------
    @eventmanager.register(EventType.TransferComplete)
    def on_transfer_complete(self, event: Event):
        if not self.get_state() or not self._cfg.get("auto_trigger"):
            return
        data = event.event_data if event else None
        mediainfo = getattr(data, "mediainfo", None) or (
            data.get("mediainfo") if isinstance(data, dict) else None)
        tmdb_id = getattr(mediainfo, "tmdb_id", None)
        mtype = str(getattr(mediainfo, "type", "") or "")
        if not tmdb_id:
            return
        media_type = "movie" if "电影" in mtype or mtype.lower() == "movie" else "tv"
        title = getattr(mediainfo, "title", "") or ""
        delay = max(0, int(self._cfg.get("delay_seconds") or 0))

        def _job():
            time.sleep(delay)
            with self._lock:
                self.process_item(media_type, tmdb_id, title)

        threading.Thread(target=_job, daemon=True,
                         name="embymetatranslate-transfer").start()

    # ---------- 服务/API/页面 ----------
    def get_service(self) -> List[dict]:
        if not self.get_state():
            return []
        return [{
            "id": "EmbyMetaTranslateDaily",
            "name": "Emby元数据翻译每日增量",
            "trigger": CronTrigger.from_crontab(self._cfg.get("daily_cron") or "30 3 * * *"),
            "func": self.daily_job,
            "kwargs": {},
        }]

    def get_api(self) -> List[dict]:
        return [
            {"path": "/scan", "endpoint": self.api_scan, "methods": ["POST"],
             "auth": "bear", "summary": "手动增量扫描（带上限）"},
            {"path": "/status", "endpoint": self.api_status, "methods": ["GET"],
             "auth": "bear", "summary": "翻译状态与 cachepro 可写性"},
            {"path": "/process", "endpoint": self.api_process, "methods": ["POST"],
             "auth": "bear", "summary": "手动处理单条目 {media_type, tmdb_id, title}"},
        ]

    def api_scan(self):
        return self.scan_recent(int(self._cfg["manual_cap"]),
                                int(self._cfg["daily_days"]))

    def api_status(self):
        cachepro = (self._cfg.get("cachepro_path") or "/emby-cachepro").strip()
        check = cachepro_check(cachepro)
        return {"enabled": self.get_state(),
                "auto_trigger": bool(self._cfg.get("auto_trigger")),
                "cachepro": cachepro,
                "cachepro_mounted": check["mounted"],
                "cachepro_writable": check["writable"],
                "cachepro_message": check["message"],
                "override_exists": check["override_exists"],
                "libraries": self._cfg.get("libraries") or [],
                "status": self._status}

    def api_process(self, payload: dict = None):
        payload = payload or {}
        return self.process_item(payload.get("media_type") or "movie",
                                 payload.get("tmdb_id"),
                                 payload.get("title") or "")

    @staticmethod
    def get_command() -> Optional[dict]:
        return None

    def get_form(self) -> Tuple[List[dict], dict]:
        def col(cols, md, comp):
            return {"component": "VCol", "props": {"cols": cols, "md": md},
                    "content": [comp]}

        def switch(model, label):
            return {"component": "VSwitch", "props": {"model": model, "label": label}}

        def text(model, label, hint="", password=False):
            props = {"model": model, "label": label, "hint": hint,
                     "persistent-hint": bool(hint)}
            if password:
                props["type"] = "password"
            return {"component": "VTextField", "props": props}

        def number(model, label, hint=""):
            return {"component": "VTextField",
                    "props": {"model": model, "label": label, "type": "number",
                              "hint": hint, "persistent-hint": bool(hint)}}

        check = cachepro_check(
            (self._cfg.get("cachepro_path") or "/emby-cachepro").strip())
        alert = {"component": "VAlert", "props": {
            "type": "success" if check["writable"] else "warning",
            "variant": "tonal", "class": "mb-2",
            "title": "⚠️ 注意事项：需挂载神医元数据缓存根目录",
            "text": (check["message"] if check["writable"] else
                     CACHEPRO_MOUNT_HINT + "当前自检：" + check["message"])}}
        form = [{"component": "VForm", "content": [
            {"component": "VRow", "content": [
                col(12, 12, alert),
                col(12, 4, switch("enabled", "启用插件")),
                col(12, 4, switch("auto_trigger", "整理完成自动翻译")),
                col(12, 4, switch("notify", "发送通知")),
                col(12, 12, {"component": "VSelect", "props": {
                    "model": "libraries", "label": "处理媒体库（多选，默认不含 NSFW 由勾选决定）",
                    "items": self._emby_libraries(), "multiple": True, "chips": True,
                    "hint": "只处理勾选的库；不勾选则手动/定时扫描不处理任何库",
                    "persistent-hint": True}}),
                col(12, 6, text("cachepro_path", "神医元数据缓存根目录（MP 容器内路径）",
                                "把神医元数据缓存根目录挂载到 MP 容器内此路径；默认 /emby-cachepro")),
                col(12, 6, text("emby_server", "Emby 服务名（留空取第一个）")),
                col(12, 4, {"component": "VSelect", "props": {
                    "model": "ai_mode", "label": "AI 来源",
                    "items": [{"title": "MP 自带 AI", "value": "mp"},
                              {"title": "单独配置", "value": "custom"}]}}),
                col(12, 4, text("ai_endpoint", "AI Endpoint（单独配置时）",
                                "OpenAI 兼容地址，如 https://api.example.com/v1")),
                col(12, 4, text("ai_model", "AI 模型（单独配置时）")),
                col(12, 6, text("ai_key", "AI Key（单独配置时自填）", password=True)),
                col(12, 6, text("douban_cookie", "豆瓣 Cookie（可选自填）",
                                "留空也可查询，填了更稳；插件不提取任何现有 cookie",
                                password=True)),
                col(12, 4, switch("douban_enabled", "豆瓣中文优先")),
                col(12, 4, switch("add_role_prefix", "角色名加「饰」前缀")),
                col(12, 4, switch("remove_no_avatar", "删除无头像演员")),
                col(6, 3, number("max_actors", "每条目演员上限")),
                col(6, 3, number("manual_cap", "手动扫描上限")),
                col(6, 3, number("daily_cap", "每日增量上限")),
                col(6, 3, number("daily_days", "增量回溯天数")),
                col(12, 6, text("daily_cron", "每日增量 Cron", "默认 30 3 * * *（03:30）")),
                col(12, 6, number("delay_seconds", "整理后延迟秒数",
                                  "等神医刮削生成 override 后再翻译，默认 120")),
            ]},
        ]}]
        return form, dict(_DEFAULTS)

    def get_page(self) -> Optional[List[dict]]:
        status = self.api_status()
        last = status.get("status") or {}
        lines = [
            f"启用：{'是' if status['enabled'] else '否'}｜自动触发："
            f"{'开' if status['auto_trigger'] else '关'}",
            f"cachepro 自检：{status['cachepro_message']}",
            f"已选媒体库：{len(status['libraries'])} 个",
            f"最近处理：{last.get('last_item') or '无'} "
            f"{json.dumps(last.get('last_result') or {}, ensure_ascii=False)}",
            "手动扫描：POST /api/v1/plugin/EmbyMetaTranslate/scan（带上限）",
        ]
        return [{"component": "VCard", "content": [
            {"component": "VCardTitle", "content": [{"component": "VCardTitle",
                                                     "text": "Emby元数据翻译"}]},
            {"component": "VAlert", "props": {
                "type": "success" if status["cachepro_writable"] else "warning",
                "variant": "tonal", "class": "ma-4",
                "title": "⚠️ 注意事项：需挂载神医元数据缓存根目录",
                "text": (status["cachepro_message"]
                         if status["cachepro_writable"] else
                         CACHEPRO_MOUNT_HINT + "当前自检："
                         + status["cachepro_message"])}},
            {"component": "VCardText", "content": [
                {"component": "div", "props": {"class": "text-body-2"},
                 "text": line} for line in lines]},
        ]}]

    def stop_service(self, ret: Any = None):
        pass
