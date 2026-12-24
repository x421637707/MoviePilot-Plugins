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
    apply_episode_translations, build_episode_override,
    build_movie_override, cachepro_check,
    apply_movie_translations, build_person_payload, cap_items, chunked,
    collect_episode_texts,
    collect_movie_texts, library_allowed, needs_translation,
    normalize_media_type, override_path, quality_score,
    remaining_untranslated, write_new_override, write_override,
)

_DEFAULTS = {
    "enabled": False,
    "auto_trigger": False,          # 首次部署默认关，手动单条验证后再开
    "notify": True,
    "libraries": [],                # Emby 库 ID 多选，空=不处理（默认不含 NSFW 由用户勾选决定）
    "emby_server": "",
    "emby_admin_key": "",  # 可选：People 改名需管理员 Key，留空用 MP 媒体服务器 Key
    "cachepro_path": "/emby-cachepro",
    "ai_mode": "mp",                # mp=MP自带 / custom=单独配置
    "ai_endpoint": "",
    "ai_model": "",
    "ai_key": "",
    "douban_cookie": "",
    "douban_enabled": True,
    "max_actors": 50,
    "add_role_prefix": True,
    "remove_no_avatar": True,
    "manual_cap": 20,
    "daily_cap": 50,
    "daily_days": 7,
    "daily_cron": "30 3 * * *",
    "delay_seconds": 120,
    "refresh_after": True,   # 写 override 后触发 Emby 全量元数据刷新消费译文
}


class EmbyMetaTranslate(_PluginBase):
    plugin_name = "Emby元数据翻译"
    plugin_desc = "豆瓣中文优先、AI 兜底翻译演员/角色/简介，写入神医 cachepro override 并回写 Emby 演职人员；增量触发、带上限，与老 ETK 双跑对照。"
    plugin_icon = "Emby_A.png"
    plugin_version = "1.0.3"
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

    def _emby_refresh(self, media_type: str, tmdb_id: Any) -> bool:
        """写 override 后触发 Emby FullRefresh+ReplaceAllMetadata。

        实测 Default 刷新不消费新 override，FullRefresh 才消费；
        失败不影响翻译结果，只记日志。
        """
        if not self._cfg.get("refresh_after", True):
            return False
        host, user, apikey = self._emby()
        if not host or not apikey:
            return False
        item_type = "Movie" if media_type == "movie" else "Series"
        try:
            url = (f"{host}emby/Users/{user}/Items?Recursive=true"
                   f"&IncludeItemTypes={item_type}"
                   f"&AnyProviderIdEquals=tmdb.{tmdb_id}&Limit=1&api_key={apikey}")
            with RequestUtils().get_res(url) as res:
                items = (res.json() or {}).get("Items") or [] if res else []
            if not items:
                logger.info(f"[Emby元数据翻译] Emby 未找到 {media_type}:{tmdb_id}，跳过刷新")
                return False
            refresh = (f"{host}emby/Items/{items[0]['Id']}/Refresh?Recursive=true"
                       f"&MetadataRefreshMode=FullRefresh&ImageRefreshMode=Default"
                       f"&ReplaceAllMetadata=true&ReplaceAllImages=false"
                       f"&api_key={apikey}")
            with RequestUtils().post_res(refresh, data=b"") as res:
                ok = bool(res and res.status_code in (200, 204))
            logger.info(f"[Emby元数据翻译] Emby 刷新 {media_type}:{tmdb_id} "
                        f"{'已触发' if ok else '失败'}")
            return ok
        except Exception as err:
            logger.warn(f"[Emby元数据翻译] Emby 刷新失败：{err}")
            return False

    def _people_update(self, people: List[Tuple[str, str]]) -> int:
        """Emby People 回写：按原名查 Person 条目，名称一致才改名写回。"""
        host, user, apikey = self._emby()
        apikey = (self._cfg.get("emby_admin_key") or "").strip() or apikey
        if not host or not apikey or not people:
            return 0
        done = 0
        found = 0
        last_status = None
        for old, new in dict(people).items():
            try:
                url = (f"{host}emby/Persons/{quote(old)}?api_key={apikey}")
                with RequestUtils().get_res(url) as res:
                    last_status = getattr(res, "status_code", None)
                    person = res.json() if res and res.status_code == 200 else None
                if not person or person.get("Name") != old or not person.get("Id"):
                    continue
                found += 1
                # 必须显式带 Content-Type：RequestUtils 默认头会冲掉
                # json= 自动设置的头，Emby 绑不到 DTO 报 400 'source'
                with RequestUtils(headers={"Content-Type": "application/json"}).post_res(
                        f"{host}emby/Items/{person['Id']}?api_key={apikey}",
                        json=build_person_payload(person, new)) as res:
                    last_status = getattr(res, "status_code", None)
                    if res and res.status_code in (200, 204):
                        done += 1
                    else:
                        body = (getattr(res, "text", "") or "")[:120].replace("\n", " ")
                        logger.warn(f"[Emby元数据翻译] People 改名失败 {old}："
                                    f"状态 {last_status} {body}")
            except Exception as err:
                logger.warn(f"[Emby元数据翻译] People 回写失败 {old}：{err}")
        logger.info(f"[Emby元数据翻译] People 回写：候选 {len(dict(people))}，"
                    f"查到 {found}，改名 {done}，末次状态 {last_status}")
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
                # 分批翻译：单批 50 人姓名+角色一次喂 AI 会返回不全
                # （实测只回前 30），15 条/批，漏译再以 5 条/批重试一轮
                for size in (15, 5):
                    missing = [t for t in pending if t not in out]
                    if not missing:
                        break
                    for batch in chunked(missing, size):
                        ai = self._ai_translate(batch, kind)
                        for k, v in ai.items():
                            out[k] = v
                            cache.put(k, v, "ai")
                missing = [t for t in pending if t not in out]
                if missing:
                    logger.warn(f"[Emby元数据翻译] {kind} 仍有 {len(missing)} 条"
                                f"未译（分批重试后）：{missing[:5]}")
        return out

    # ---------- TMDB 自建 override ----------
    def _tmdb_movie_override(self, tmdb_id: Any) -> dict:
        from app.modules.themoviedb.tmdbapi import TmdbApi
        details = TmdbApi().movie.details(int(tmdb_id))
        return build_movie_override(details)

    def _tmdb_episode_override(self, tmdb_id: Any, season: int,
                               episode: int) -> dict:
        from app.modules.themoviedb.tmdbapi import TmdbApi
        tv = TmdbApi().tv.details(int(tmdb_id))
        ep_meta = {}
        try:
            from app.chain.tmdb import TmdbChain
            for ep in TmdbChain().tmdb_episodes(tmdbid=int(tmdb_id),
                                                season=int(season)) or []:
                num = ep.get("episode_number") if isinstance(ep, dict) \
                    else getattr(ep, "episode_number", None)
                if int(num or 0) == int(episode):
                    ep_meta = ep if isinstance(ep, dict) else {
                        k: getattr(ep, k, None) for k in
                        ("id", "name", "overview", "air_date",
                         "still_path", "vote_average")}
                    break
        except Exception as err:
            logger.warn(f"[Emby元数据翻译] 取分集 meta 失败，仅用剧集 credits 自建：{err}")
        return build_episode_override(tv, ep_meta, int(season), int(episode))

    def _emby_find_in_libraries(self, media_type: str, tmdb_id: Any) -> List[str]:
        """条目实际所在库（只查已选库）；查不到返回空，调用方 fail-closed。"""
        host, user, apikey = self._emby()
        libraries = self._cfg.get("libraries") or []
        if not host or not apikey or not libraries:
            return []
        item_type = "Movie" if media_type == "movie" else "Series"
        found = []
        for lib in libraries:
            url = (f"{host}emby/Users/{user}/Items?ParentId={lib}&Recursive=true"
                   f"&IncludeItemTypes={item_type}"
                   f"&AnyProviderIdEquals=tmdb.{tmdb_id}&Limit=1&api_key={apikey}")
            try:
                with RequestUtils().get_res(url) as res:
                    items = (res.json() or {}).get("Items") or [] if res else []
                if items:
                    found.append(str(lib))
            except Exception as err:
                logger.warn(f"[Emby元数据翻译] 查库归属失败 lib={lib}：{err}")
        return found

    def _emby_series_episodes(self, tmdb_id: Any) -> List[Tuple[int, int]]:
        """Emby 中该剧已有分集 [(季,集)]，供剧集 override 自建枚举，上限 50。"""
        host, user, apikey = self._emby()
        if not host or not apikey:
            return []
        try:
            url = (f"{host}emby/Users/{user}/Items?Recursive=true"
                   f"&IncludeItemTypes=Series&AnyProviderIdEquals=tmdb.{tmdb_id}"
                   f"&Limit=1&api_key={apikey}")
            with RequestUtils().get_res(url) as res:
                series = (res.json() or {}).get("Items") or [] if res else []
            if not series:
                return []
            url = (f"{host}emby/Users/{user}/Items?ParentId={series[0]['Id']}"
                   f"&Recursive=true&IncludeItemTypes=Episode"
                   f"&Fields=ParentIndexNumber,IndexNumber&Limit=200"
                   f"&api_key={apikey}")
            with RequestUtils().get_res(url) as res:
                eps = (res.json() or {}).get("Items") or [] if res else []
            pairs = sorted({(int(e["ParentIndexNumber"]), int(e["IndexNumber"]))
                            for e in eps
                            if e.get("ParentIndexNumber") is not None
                            and e.get("IndexNumber") is not None})
            return pairs[:50]
        except Exception as err:
            logger.warn(f"[Emby元数据翻译] 枚举 Emby 分集失败：{err}")
            return []

    # ---------- 处理单条目 ----------
    def process_item(self, media_type: Any, tmdb_id: Any, title: str = "",
                     season: Any = None, episodes: Any = None) -> dict:
        media_type = normalize_media_type(media_type)
        if not media_type or not tmdb_id:
            return {"ok": False, "changed": 0,
                    "error": f"媒体类型无法判定或缺 tmdb_id：{media_type}/{tmdb_id}"}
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
        total_changed, people_all, files, created, skipped_new = 0, [], 0, [], 0
        try:
            # 目标文件清单：(路径, 自建数据或 None=读现有文件)
            targets: List[Tuple[Path, Optional[dict]]] = []
            if media_type == "movie":
                path = override_path(cachepro, "movie", tmdb_id)
                targets.append((path, None if path.exists()
                                else self._tmdb_movie_override(tmdb_id)))
            else:
                tv_dir = root / "override" / "tmdb-tv" / str(tmdb_id)
                existing = {}
                if tv_dir.is_dir():
                    for p in tv_dir.glob("season-*-episode-*.json"):
                        existing[p.name] = p
                wanted: List[Tuple[int, int]] = []
                if season is not None and episodes:
                    wanted = [(int(season), int(e)) for e in episodes]
                elif existing:
                    wanted = []
                    targets = [(p, None) for p in
                               sorted(existing.values())[:50]]
                else:
                    wanted = self._emby_series_episodes(tmdb_id)
                for s_num, e_num in wanted[:50]:
                    path = override_path(cachepro, "tv", tmdb_id, s_num, e_num)
                    targets.append((path, None if path.exists() else
                                    self._tmdb_episode_override(
                                        tmdb_id, s_num, e_num)))
            if not targets:
                raise FileNotFoundError(
                    "无 override 且无法自建（剧集未指定季集、Emby 未找到分集）")
            for path, fresh in targets:
                is_new = fresh is not None
                data = fresh if is_new else json.loads(
                    path.read_text(encoding="utf-8"))
                item_title = title or data.get("title") or data.get("name") or ""
                if media_type == "movie":
                    grouped = collect_movie_texts(
                        data, int(self._cfg["max_actors"]),
                        bool(self._cfg["remove_no_avatar"]))
                    tr = self._translate(grouped, item_title, cache)
                    data, changed, people = apply_movie_translations(
                        data, tr, int(self._cfg["max_actors"]),
                        bool(self._cfg["add_role_prefix"]),
                        bool(self._cfg["remove_no_avatar"]))
                else:
                    grouped = collect_episode_texts(
                        data, int(self._cfg["max_actors"]),
                        bool(self._cfg["remove_no_avatar"]))
                    tr = self._translate(grouped, item_title, cache)
                    data, changed, people = apply_episode_translations(
                        data, tr, bool(self._cfg["add_role_prefix"]),
                        int(self._cfg["max_actors"]),
                        bool(self._cfg["remove_no_avatar"]))
                if is_new:
                    # 自建文件只有译文基本齐了才落盘，避免英文 override
                    # 冻结神医后续联网刮削的中文结果
                    if remaining_untranslated(grouped, tr) and not changed:
                        logger.warn(f"[Emby元数据翻译] {key} 自建 override "
                                    "译文未取得，不落盘，稍后增量再试")
                        skipped_new += 1
                        continue
                    write_new_override(path, data, backup_root=backup_root)
                    created.append(str(path))
                    files += 1
                elif changed:
                    write_override(path, data, backup_root=backup_root)
                    files += 1
                total_changed += changed
                people_all.extend(people)
            if skipped_new and not files:
                raise RuntimeError("自建 override 译文未取得，未落盘")
            people_done = self._people_update(people_all)
            refreshed = self._emby_refresh(media_type, tmdb_id)
            retry.record_success(key)
            result = {"ok": True, "changed": total_changed, "files": files,
                      "created": created, "people_updated": people_done,
                      "refreshed": refreshed,
                      "title": title}
        except Exception as err:
            retry.record_failure(key, str(err))
            result = {"ok": False, "error": str(err), "changed": total_changed,
                      "created": created}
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
        meta = getattr(data, "meta", None) or (
            data.get("meta") if isinstance(data, dict) else None)
        tmdb_id = getattr(mediainfo, "tmdb_id", None)
        # MP MediaType: str()='MediaType.MOVIE'、value='电影'，必须归一判定
        media_type = normalize_media_type(getattr(mediainfo, "type", None))
        if not tmdb_id or not media_type:
            logger.warn("[Emby元数据翻译] 整理完成事件缺 tmdb_id 或类型无法判定，跳过")
            return
        title = getattr(mediainfo, "title", "") or ""
        season = getattr(meta, "begin_season", None)
        episodes = getattr(meta, "episode_list", None) or (
            [meta.begin_episode] if getattr(meta, "begin_episode", None)
            else None)
        delay = max(0, int(self._cfg.get("delay_seconds") or 0))

        def _job():
            time.sleep(delay)
            with self._lock:
                # 库过滤：只处理已选库条目，查不到归属 fail-closed 跳过
                selected = self._cfg.get("libraries") or []
                if not selected:
                    logger.info(f"[Emby元数据翻译] 未选择媒体库，自动触发跳过 "
                                f"{media_type}:{tmdb_id} {title}")
                    return
                found = self._emby_find_in_libraries(media_type, tmdb_id)
                if not library_allowed(selected, found):
                    logger.info(f"[Emby元数据翻译] 条目不在已选库（或 Emby 尚未"
                                f"入库查不到归属），跳过 {media_type}:{tmdb_id} {title}")
                    return
                self.process_item(media_type, tmdb_id, title,
                                  season=season, episodes=episodes)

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
             "auth": "apikey", "summary": "手动增量扫描（带上限）"},
            {"path": "/status", "endpoint": self.api_status, "methods": ["GET"],
             "auth": "apikey", "summary": "翻译状态与 cachepro 可写性"},
            {"path": "/process", "endpoint": self.api_process, "methods": ["POST"],
             "auth": "apikey", "summary": "手动处理单条目 {media_type, tmdb_id, title}"},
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
                "max_actors": int(self._cfg.get("max_actors") or 50),
                "status": self._status}

    def api_process(self, payload: dict = None):
        payload = payload or {}
        return self.process_item(payload.get("media_type") or "movie",
                                 payload.get("tmdb_id"),
                                 payload.get("title") or "",
                                 season=payload.get("season"),
                                 episodes=payload.get("episodes"))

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
                    "hint": "整理完成自动/手动/定时都只处理勾选的库；不勾选不处理任何库",
                    "persistent-hint": True}}),
                col(12, 6, text("cachepro_path", "神医元数据缓存根目录（MP 容器内路径）",
                                "把神医元数据缓存根目录挂载到 MP 容器内此路径；默认 /emby-cachepro")),
                col(12, 6, text("emby_server", "Emby 服务名（留空取第一个）")),
                col(12, 6, text("emby_admin_key", "Emby 管理员 API Key（可选自填）",
                                "演职人员改名回写需管理员权限；留空用 MP 媒体服务器 Key，改名失败时填此项",
                                password=True)),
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
                col(12, 4, switch("refresh_after", "写后刷新 Emby 元数据")),
                col(6, 3, number("max_actors", "每条目演员上限",
                                 "保留上限个演员全翻，其余演员与导演/制片等 crew 删除；默认 50")),
                col(6, 3, number("manual_cap", "手动扫描上限")),
                col(6, 3, number("daily_cap", "每日增量上限")),
                col(6, 3, number("daily_days", "增量回溯天数")),
                col(12, 6, text("daily_cron", "每日增量 Cron", "默认 30 3 * * *（03:30）")),
                col(12, 6, number("delay_seconds", "整理后延迟秒数",
                                  "等 Emby 入库后核对库归属再翻译，默认 120；override 不存在时插件自建")),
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
