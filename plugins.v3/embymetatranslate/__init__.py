"""Emby元数据翻译：豆瓣中文优先 + AI 兜底，译文写神医 cachepro override + Emby People 回写。

与老 ETK 双跑对照：一期只处理增量（整理完成/手动/每日增量带上限），不碰存量全量。
部署前提：需把神医元数据缓存根目录挂载到 MP 容器 /emby-cachepro，未挂载时插件只报告不可写、不写任何文件。
"""
import asyncio
import copy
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
    CACHEPRO_MOUNT_HINT, DEFAULT_AI_PROMPTS, EventMerger, HistoryStore,
    MemoCache, SourceRecheckStore, RECHECK_UNCHANGED_LIMIT,
    ai_batch_size, apply_series_translations, backfill_cast_from_translated,
    build_ai_messages, build_douban_index, build_season_override,
    build_series_override, cast_incomplete_stats, collect_series_texts,
    douban_id_from_path, extract_imdb_id, extract_series_cast, extract_year,
    file_hash, file_hashes, find_douban_cache_file, is_animation_genres,
    item_casts, layer_cast_stats, match_douban_persons, merge_cast_list,
    merge_douban_characters, merge_series_cast, season_override_path,
    series_override_path, union_casts,
    pace_delay, parse_ai_response, pick_chinese_title_alias,
    ProcessedStore, RetryState, StatsStore, TranslationCache,
    apply_episode_translations, build_data_page, build_episode_override,
    build_movie_override, cache_stats, cachepro_check,
    apply_movie_translations, build_person_payload, chunked,
    parse_created_ts, prepare_candidates, run_capped_scan,
    collect_episode_texts,
    collect_movie_texts, config_signature, files_fingerprint,
    library_allowed, needs_translation,
    normalize_media_type, override_path, people_mappings, plan_post_actions,
    quality_score, recheck_decision, source_cast_fingerprint,
    remaining_untranslated, write_new_override, write_override,
    write_override_guarded, failure_rows, classify_person_lookup,
    ai_breaker_until, emby_headers,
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
    # 1.0.6 ETK 对齐
    "item_delay_seconds": 0.5,      # 批量处理项目间延迟（ETK 0.5）
    "ai_batch_delay_seconds": 1.5,  # AI 批次间隔（ETK 1.5）
    "douban_cooldown_seconds": 1,   # 豆瓣冷却（ETK 可配默认 1）
    "ai_translate_mode": "quality",  # fast 快速 / quality 顾问（ETK 现行）
    "prompt_fast": DEFAULT_AI_PROMPTS["fast"],
    "prompt_quality": DEFAULT_AI_PROMPTS["quality"],
    "prompt_overview": DEFAULT_AI_PROMPTS["overview"],
    "prompt_title": DEFAULT_AI_PROMPTS["title"],
    "translate_actors": True,
    "translate_title": False,
    "translate_overview": True,
    "translate_episode_overview": True,
    # 1.0.8 混合补全
    "source_recheck_enabled": True,   # series 补人+豆瓣 cache 补角色+复查队列
    "source_recheck_daily_cap": 20,   # 每日源头补全合并上限
}


class EmbyMetaTranslate(_PluginBase):
    plugin_name = "Emby元数据翻译"
    plugin_desc = "豆瓣中文优先、AI 兜底翻译演员/角色/简介/分集简介（片名可选），写入神医元数据缓存根目录 override 并回写 Emby 演职人员；支持快速/顾问翻译模式与自定义提示词，增量触发、带上限；剧集同步维护整剧/季层演职，演职不完整条目自动排队，源头补齐后混合补全（series 补人、豆瓣缓存补角色）。"
    plugin_icon = "Emby_A.png"
    plugin_version = "1.0.17"
    plugin_author = "x421637707"
    author_url = "https://github.com/x421637707/MoviePilot-Plugins"
    plugin_config_prefix = "embymetatranslate_"
    plugin_order = 30
    auth_level = 1

    _douban_lock = threading.Lock()  # 类级锁，所有路径串行（对齐 ETK）
    _douban_last = 0.0

    def __init__(self):
        super().__init__()
        self._cfg = dict(_DEFAULTS)
        self._lock = threading.Lock()
        self._merger = EventMerger(window_seconds=600)
        self._merger_lock = threading.Lock()
        self._ai_last = 0.0
        self._ai_down_until = 0.0
        self._status: Dict[str, Any] = {}

    # ---------- 配置 ----------
    def init_plugin(self, config: dict = None):
        cfg = dict(_DEFAULTS)
        if config:
            cfg.update({k: v for k, v in config.items() if k in _DEFAULTS})
        self._cfg = cfg
        self._status = self.get_data("status") or {}
        # 1.0.5 累计统计自上线后开始计：首次初始化落盘统计起始时间
        if not self.get_data("stats"):
            self.save_data("stats", StatsStore().dump())

    def get_state(self) -> bool:
        return bool(self._cfg.get("enabled"))

    def _cache(self) -> TranslationCache:
        return TranslationCache(self.get_data("translation_cache") or {})

    def _retry(self) -> RetryState:
        return RetryState(self.get_data("retry_state") or {})

    def _processed(self) -> ProcessedStore:
        return ProcessedStore(self.get_data("processed") or {})

    def _stats(self) -> StatsStore:
        return StatsStore(self.get_data("stats") or {})

    def _history(self) -> HistoryStore:
        return HistoryStore(self.get_data("history") or [])

    def _failures(self) -> HistoryStore:
        # 失败单独保留最近 100 条，不被正常记录挤出 50 条窗口；
        # 首次启用时从现有 history 播种已有失败
        data = self.get_data("failure_history")
        if data is None:
            data = failure_rows(self.get_data("history") or [], limit=100)
        return HistoryStore(data or [], max_entries=100)

    def _recheck(self) -> SourceRecheckStore:
        return SourceRecheckStore(self.get_data("source_recheck") or {})

    def _save_recheck(self, store: SourceRecheckStore):
        self.save_data("source_recheck", store.dump())

    def _save_state(self, cache: Optional[TranslationCache] = None,
                    retry: Optional[RetryState] = None,
                    processed: Optional[ProcessedStore] = None,
                    stats: Optional[StatsStore] = None,
                    history: Optional[HistoryStore] = None,
                    failures: Optional[HistoryStore] = None):
        if cache is not None:
            self.save_data("translation_cache", cache.dump())
        if retry is not None:
            self.save_data("retry_state", retry.dump())
        if processed is not None:
            self.save_data("processed", processed.dump())
        if stats is not None:
            self.save_data("stats", stats.dump())
        if history is not None:
            self.save_data("history", history.dump())
        if failures is not None:
            self.save_data("failure_history", failures.dump())
        self.save_data("status", self._status)

    def _finish_process(self, result: dict, key: str, media_type: Any,
                        tmdb_id: Any, title: str,
                        cache: Optional[TranslationCache] = None,
                        retry: Optional[RetryState] = None,
                        processed: Optional[ProcessedStore] = None) -> dict:
        """process_item 统一收尾：累计统计 + 最近记录 + 状态落盘。

        每个返回路径只走一次，scan/事件/手动都经 process_item，
        计数不重复累加。
        """
        stats, history, failures = self._stats(), self._history(), \
            self._failures()
        if result.get("cooldown"):
            # 冷却拒绝不是新失败：不写历史/失败记录，避免同一条目
            # 每天一条「重试冷却中」刷满失败页签掩盖真失败
            self._save_state(cache, retry, processed, stats, history,
                             failures)
            return result
        stats.record_result(result)
        entry = {
            "key": key, "media_type": media_type, "tmdb_id": tmdb_id,
            "title": title or result.get("title") or "",
            "changed": result.get("changed") or 0,
            "skipped": result.get("skipped") or False,
            "people_updated": result.get("people_updated") or 0,
            "people_residual": result.get("people_residual") or 0,
            "translation_residual": result.get(
                "translation_residual") or 0,
            "ok": result.get("ok", True),
            "error": result.get("error") or "",
        }
        history.record(entry)
        if entry["ok"] is False:
            failures.record(entry)
        self._status = {"last_run": int(time.time()), "last_item": key,
                        "last_result": result}
        self._save_state(cache, retry, processed, stats, history, failures)
        return result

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

    @staticmethod
    def _emby_req(apikey: str, extra: Optional[dict] = None):
        """Emby 请求统一入口：Key 只走 X-Emby-Token 请求头。

        禁止再把 api_key 拼进 URL 查询串——MP 请求日志会整行
        记录 URL，Key 明文落日志（1.0.17 根治其余 7 处）。
        """
        return RequestUtils(headers=emby_headers(apikey, extra))

    def _emby_libraries(self) -> List[dict]:
        host, user, apikey = self._emby()
        if not host or not apikey:
            return []
        try:
            with self._emby_req(apikey).get_res(
                    f"{host}emby/Users/{user}/Views") as res:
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
                   f"&AnyProviderIdEquals=tmdb.{tmdb_id}&Limit=1")
            with self._emby_req(apikey).get_res(url) as res:
                items = (res.json() or {}).get("Items") or [] if res else []
            if not items:
                logger.info(f"[Emby元数据翻译] Emby 未找到 {media_type}:{tmdb_id}，跳过刷新")
                return False
            refresh = (f"{host}emby/Items/{items[0]['Id']}/Refresh?Recursive=true"
                       f"&MetadataRefreshMode=FullRefresh&ImageRefreshMode=Default"
                       f"&ReplaceAllMetadata=true&ReplaceAllImages=false")
            with self._emby_req(apikey).post_res(refresh, data=b"") as res:
                ok = bool(res and res.status_code in (200, 204))
            logger.info(f"[Emby元数据翻译] Emby 刷新 {media_type}:{tmdb_id} "
                        f"{'已触发' if ok else '失败'}")
            return ok
        except Exception as err:
            logger.warn(f"[Emby元数据翻译] Emby 刷新失败：{err}")
            return False

    def _people_update(self, people: List[Tuple[str, str]]) -> Tuple[int, int]:
        """Emby People 回写：按原名查 Person 条目，名称一致才改名写回。

        返回 (改名数, 残留数)；残留=查到英文实体但改名失败，
        指纹据此决定下次是否仍需走 People。候选来自 override 的
        original_name 映射，每次全流程都会带上已改名的演员，故
        候选多、查到少是常态；Emby 对不存在的 Person 名返回 500
        （实测，见 core.classify_person_lookup），查不到不算残留。
        日志分开报查询/改名状态分布，不再用会被最后一个候选
        覆盖的「末次状态」误导排查。
        """
        host, user, apikey = self._emby()
        if self._cfg.get("emby_admin_key"):
            apikey = self._cfg["emby_admin_key"]
        if not host or not apikey or not people:
            return 0, len(dict(people)) if people else 0
        done = found = not_found = errors = 0
        get_status: Dict[Any, int] = {}
        post_status: Dict[Any, int] = {}
        for old, new in dict(people).items():
            try:
                url = f"{host}emby/Persons/{quote(old)}"
                with self._emby_req(apikey).get_res(url) as res:
                    status = getattr(res, "status_code", None)
                    person = res.json() if res and status == 200 else None
                get_status[status] = get_status.get(status, 0) + 1
                verdict = classify_person_lookup(status, person, old)
                if verdict == "not_found":
                    not_found += 1
                    continue
                if verdict == "error":
                    errors += 1
                    logger.warn(f"[Emby元数据翻译] People 查询异常 {old}："
                                f"状态 {status}")
                    continue
                found += 1
                # 必须显式带 Content-Type：RequestUtils 默认头会冲掉
                # json= 自动设置的头，Emby 绑不到 DTO 报 400 'source'；
                # Key 走 X-Emby-Token 请求头，不进 URL 查询串进日志
                with self._emby_req(apikey, {
                        "Content-Type": "application/json"}).post_res(
                        f"{host}emby/Items/{person['Id']}",
                        json=build_person_payload(person, new)) as res:
                    status = getattr(res, "status_code", None)
                    post_status[status] = post_status.get(status, 0) + 1
                    if res and status in (200, 204):
                        done += 1
                    else:
                        body = (getattr(res, "text", "") or "")[:120].replace("\n", " ")
                        logger.warn(f"[Emby元数据翻译] People 改名失败 {old}："
                                    f"状态 {status} {body}")
            except Exception as err:
                errors += 1
                logger.warn(f"[Emby元数据翻译] People 回写失败 {old}：{err}")
        residual = found - done + errors
        logger.info(f"[Emby元数据翻译] People 回写：候选 {len(dict(people))}，"
                    f"查到 {found}，改名 {done}，未找到 {not_found}，"
                    f"残留 {residual}，查询状态 {get_status}，"
                    f"改名状态 {post_status}")
        return done, residual

    # ---------- 翻译 ----------
    def _prompts(self) -> dict:
        return {"fast": self._cfg.get("prompt_fast"),
                "quality": self._cfg.get("prompt_quality"),
                "overview": self._cfg.get("prompt_overview"),
                "title": self._cfg.get("prompt_title")}

    def _douban_casts(self, title: str, media_type: str = "movie",
                      year: str = "", imdb_id: str = "",
                      ctx: Optional[dict] = None) -> List[Any]:
        """豆瓣演职员：复用 MP 内置豆瓣模块（chain.match_doubaninfo
        按 IMDb/片名+年份匹配条目 → apiv2 celebrities 取演职员，
        含 latin_name）。1.0.5 的网页 suggest 接口不带演职员恒空，
        已弃用。冷却可配+类级锁串行；失败记日志可见、不静默。"""
        cooldown = float(self._cfg.get("douban_cooldown_seconds") or 0)
        with EmbyMetaTranslate._douban_lock:
            wait = pace_delay(EmbyMetaTranslate._douban_last, cooldown,
                              time.time())
            if wait > 0:
                time.sleep(wait)
            EmbyMetaTranslate._douban_last = time.time()
            try:
                from app.schemas.types import MediaType
                mtype = MediaType.MOVIE if media_type == "movie" \
                    else MediaType.TV
                info = self.chain.match_doubaninfo(
                    name=title, imdbid=imdb_id or None, mtype=mtype,
                    year=year or None)
                douban_id = str((info or {}).get("id") or "")
                if douban_id and ctx is not None:
                    # 记下豆瓣 id 供复查队列定位纯豆瓣 id 命名的 cache 目录
                    ctx["douban_id"] = douban_id
                if not douban_id:
                    logger.warn(f"[Emby元数据翻译] 豆瓣未匹配到条目："
                                f"{title} ({year}) imdb={imdb_id or '-'}，走 AI")
                    return []
                # PluginChain 无 movie_credits、douban_info 投影后
                # actors 不带 latin_name（真机实测匹配 0）；直接用 MP
                # 内置豆瓣模块 apiv2 celebrities 原始响应（含 latin_name，
                # frodo 签名在 MP 模块内）
                from app.modules.douban.apiv2 import DoubanApi
                api = DoubanApi()
                detail = (api.movie_celebrities(subject_id=douban_id)
                          if media_type == "movie"
                          else api.tv_celebrities(subject_id=douban_id)) or {}
                persons = list(detail.get("actors") or []) + list(
                    detail.get("directors") or [])
                logger.info(f"[Emby元数据翻译] 豆瓣命中条目 {title} "
                            f"douban_id={douban_id}，演职员 {len(persons)} 人")
                return persons
            except Exception as err:
                logger.warn(f"[Emby元数据翻译] 豆瓣查询失败，走 AI 兜底：{err}")
                return []

    def _douban_person(self, title: str, names: List[str],
                       ctx: Optional[dict] = None,
                       media_type: str = "movie", year: str = "",
                       imdb_id: str = "") -> Dict[str, str]:
        """豆瓣中文优先：latin_name 匹配英文名；同剧一次处理只查 1 次。"""
        if not self._cfg.get("douban_enabled") or not title or not names:
            return {}
        key = (media_type, imdb_id or title, year)
        if ctx is not None:
            persons = ctx["douban"].get(
                key, lambda: self._douban_casts(title, media_type, year,
                                                 imdb_id, ctx))
        else:
            persons = self._douban_casts(title, media_type, year, imdb_id)
        out = match_douban_persons(persons, names)
        logger.info(f"[Emby元数据翻译] 豆瓣人名匹配 {title}："
                    f"待译 {len(names)}，命中 {len(out)}")
        return out

    def _ai_pace(self):
        """AI 批次间隔（默认 1.5 秒对齐 ETK），首批不等待。"""
        interval = float(self._cfg.get("ai_batch_delay_seconds") or 0)
        wait = pace_delay(self._ai_last, interval, time.time())
        if wait > 0:
            time.sleep(wait)
        self._ai_last = time.time()

    def _ai_translate(self, texts: List[str], kind: str,
                      title: str = "", year: str = "",
                      media_type: str = "movie") -> Dict[str, str]:
        if not texts:
            return {}
        if time.time() < self._ai_down_until:
            # AI 刚失败过（503 等）：熔断窗口内不再逐批重试刷调用，
            # 本批留未译残留，恢复后由残留重试机制自动补译
            return {}
        mode = self._cfg.get("ai_translate_mode") or "quality"
        system, user = build_ai_messages(
            mode, kind, texts, title=title, year=year,
            prompts=self._prompts(),
            media_type="Movie" if media_type == "movie" else "Series")
        self._ai_pace()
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
            messages = ([{"role": "system", "content": system}]
                        if system else []) + [{"role": "user", "content": user}]
            with RequestUtils(headers=headers).post_res(
                    f"{endpoint}/chat/completions",
                    json={"model": model, "temperature": 0,
                          "messages": messages}) as res:
                if not res or res.status_code != 200:
                    logger.warn(f"[Emby元数据翻译] AI 请求失败 status={getattr(res, 'status_code', None)}")
                    self._ai_down_until = ai_breaker_until(time.time())
                    return {}
                raw = ((res.json().get("choices") or [{}])[0]
                       .get("message", {}).get("content") or "")
        else:
            # MP LLMHelper 现行入口只收单条 prompt，未证实支持 system
            # 角色，system+user 拼单条发送（单独配置路径用真 system）
            raw = self._mp_llm((system + "\n\n" + user) if system else user)
        out = parse_ai_response(raw, texts, kind)
        if not out and raw:
            logger.warn(f"[Emby元数据翻译] AI 结果解析为空 kind={kind} "
                        f"条数={len(texts)}")
        return out

    def _mp_llm(self, prompt: str) -> str:
        """MP 自带 AI：走 app.agent.llm.helper.LLMHelper（读 MP 的 LLM_* 配置）。"""
        try:
            from app.agent.llm.helper import LLMHelper
        except Exception as err:
            logger.warn(f"[Emby元数据翻译] MP 自带 AI 接口不可用：{err}")
            return ""

        async def _run() -> str:
            llm = await LLMHelper.get_llm(temperature=0)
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
            self._ai_down_until = ai_breaker_until(time.time())
            return ""

    def _translate(self, grouped: Dict[str, List[str]], title: str,
                   cache: TranslationCache,
                   ctx: Optional[dict] = None,
                   media_type: str = "movie", year: str = "",
                   imdb_id: str = "", title_alias: str = ""
                   ) -> Dict[str, str]:
        out: Dict[str, str] = {}
        mode = self._cfg.get("ai_translate_mode") or "quality"
        for kind, texts in grouped.items():
            pending = []
            for t in texts:
                hit = cache.get(t)
                if hit:
                    out[t] = hit
                else:
                    pending.append(t)
            if kind == "title" and pending and title_alias:
                # TMDB 中文别名优先于 AI
                for t in list(pending):
                    out[t] = title_alias
                    cache.put(t, title_alias, "tmdb")
                pending = []
            if kind == "person" and pending:
                douban = self._douban_person(title, pending, ctx,
                                             media_type, year, imdb_id)
                for k, v in douban.items():
                    out[k] = v
                    cache.put(k, v, "douban")
                pending = [t for t in pending if t not in out]
            if pending:
                if kind in ("overview", "title"):
                    # 简介/片名提示词单条占位，逐条调用
                    for t in pending:
                        ai = self._ai_translate([t], kind, title, year,
                                                media_type)
                        for k, v in ai.items():
                            out[k] = v
                            cache.put(k, v, "ai")
                else:
                    # 模式批次（快速50/顾问30），漏译 5 条/批重试一轮；
                    # 批间间隔由 _ai_pace 按配置执行
                    for size in (ai_batch_size(mode), 5):
                        missing = [t for t in pending if t not in out]
                        if not missing:
                            break
                        for batch in chunked(missing, size):
                            ai = self._ai_translate(batch, kind, title,
                                                    year, media_type)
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
                               episode: int,
                               ctx: Optional[dict] = None) -> dict:
        from app.modules.themoviedb.tmdbapi import TmdbApi
        if ctx is not None:
            tv = ctx["tmdb_tv"].get(
                int(tmdb_id), lambda: TmdbApi().tv.details(int(tmdb_id)))
            tv = copy.deepcopy(tv)  # 各集独立副本，避免 cast 字典共享串改
        else:
            tv = TmdbApi().tv.details(int(tmdb_id))
        ep_meta = {}
        try:
            def _fetch_eps():
                from app.chain.tmdb import TmdbChain
                return TmdbChain().tmdb_episodes(
                    tmdbid=int(tmdb_id), season=int(season)) or []
            eps = ctx["tmdb_eps"].get((int(tmdb_id), int(season)),
                                      _fetch_eps) if ctx is not None \
                else _fetch_eps()
            for ep in eps:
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
                   f"&AnyProviderIdEquals=tmdb.{tmdb_id}&Limit=1")
            try:
                with self._emby_req(apikey).get_res(url) as res:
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
                   f"&Limit=1")
            with self._emby_req(apikey).get_res(url) as res:
                series = (res.json() or {}).get("Items") or [] if res else []
            if not series:
                return []
            url = (f"{host}emby/Users/{user}/Items?ParentId={series[0]['Id']}"
                   f"&Recursive=true&IncludeItemTypes=Episode"
                   f"&Fields=ParentIndexNumber,IndexNumber&Limit=200")
            with self._emby_req(apikey).get_res(url) as res:
                eps = (res.json() or {}).get("Items") or [] if res else []
            pairs = sorted({(int(e["ParentIndexNumber"]), int(e["IndexNumber"]))
                            for e in eps
                            if e.get("ParentIndexNumber") is not None
                            and e.get("IndexNumber") is not None})
            return pairs[:50]
        except Exception as err:
            logger.warn(f"[Emby元数据翻译] 枚举 Emby 分集失败：{err}")
            return []

    # ---------- 1.0.8 混合补全 ----------
    def _source_enabled(self) -> bool:
        return bool(self._cfg.get("source_recheck_enabled", True)) \
            and bool(self._cfg.get("translate_actors", True))

    def _load_source(self, media_type: str, tmdb_id: Any,
                     imdb_id: str = "", douban_id: str = "",
                     douban_index: Optional[dict] = None) -> dict:
        """只读加载补全源：override/cache 的 series/season cast + 豆瓣 cache。

        不调任何 API。1.0.9 起 cache series/season 也作源头：override
        整剧层缺失时用它自建（与神医样本同构、零调用），已有时只
        并入新增人物/具体角色，绝不覆盖已有译文。源头指纹纳入
        override 与 cache 两层名单，任一层被外部更新都能感知。
        """
        cachepro = (self._cfg.get("cachepro_path") or "/emby-cachepro").strip()
        root = Path(cachepro)
        series_cast: List[dict] = []
        series_data: dict = {}
        cache_series_data: dict = {}
        season_casts: Dict[str, List[dict]] = {}
        cache_season_data: Dict[str, dict] = {}
        extra_casts: Dict[str, List[dict]] = {}

        def _read(path: Path) -> dict:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
            except Exception as err:
                logger.warn(f"[Emby元数据翻译] 读源头文件失败 {path.name}：{err}")
                return {}

        if media_type == "tv":
            override_dir = root / "override" / "tmdb-tv" / str(tmdb_id)
            cache_dir = root / "cache" / "tmdb-tv" / str(tmdb_id)
            override_series: List[dict] = []
            cache_series: List[dict] = []
            if (override_dir / "series.json").is_file():
                series_data = _read(override_dir / "series.json")
                override_series = extract_series_cast(series_data)
                extra_casts["override_series"] = override_series
            if (cache_dir / "series.json").is_file():
                cache_series_data = _read(cache_dir / "series.json")
                cache_series = extract_series_cast(cache_series_data)
                extra_casts["cache_series"] = cache_series
            override_seasons: Dict[str, List[dict]] = {}
            cache_seasons: Dict[str, List[dict]] = {}
            for label, directory, store in (
                    ("override", override_dir, override_seasons),
                    ("cache", cache_dir, cache_seasons)):
                if not directory.is_dir():
                    continue
                for path in sorted(directory.glob("season-*.json")):
                    if "-episode-" in path.name:
                        continue
                    try:
                        season_no = str(int(path.name.split("-")[1]
                                            .split(".")[0]))
                    except Exception:
                        continue
                    data = _read(path)
                    if label == "cache" and data:
                        cache_season_data[season_no] = data
                    cast = extract_series_cast(data)
                    if cast:
                        store[season_no] = cast
                        extra_casts[f"{label}_season_{season_no}"] = cast
            series_cast = union_casts(
                override_series,
                *[override_seasons[k] for k in sorted(override_seasons)],
                cache_series,
                *[cache_seasons[k] for k in sorted(cache_seasons)])
            for season_no in sorted(set(override_seasons)
                                    | set(cache_seasons)):
                season_casts[season_no] = union_casts(
                    override_seasons.get(season_no) or [],
                    cache_seasons.get(season_no) or [],
                    override_series, cache_series)
            if not series_data:
                series_data = cache_series_data
            if not imdb_id:
                imdb_id = extract_imdb_id(series_data) \
                    or extract_imdb_id(cache_series_data)
        douban_actors: List[dict] = []
        douban_path = find_douban_cache_file(
            cachepro, media_type, imdb_id, douban_id, douban_index)
        douban_present = douban_path is not None
        if douban_path is not None:
            douban_id = douban_id or douban_id_from_path(douban_path)
            data = _read(douban_path)
            douban_actors = [a for a in data.get("actors") or []
                             if isinstance(a, dict)]
        return {"series_cast": series_cast, "series_data": series_data,
                "cache_series_data": cache_series_data,
                "cache_season_data": cache_season_data,
                "season_casts": season_casts,
                "douban_actors": douban_actors,
                "douban_present": douban_present,
                "douban_id": str(douban_id or ""), "imdb_id": imdb_id or "",
                "source_fp": source_cast_fingerprint(
                    series_cast, douban_actors, douban_present,
                    extra_casts=extra_casts)}

    def _merge_source_into(self, data: dict, media_type: str,
                           source: dict) -> Tuple[int, int]:
        """把补全源并入单个 override 数据，返回 (补人数, 补角色数)。"""
        added = upgraded = 0
        if media_type == "tv" and source.get("series_cast"):
            a, u = merge_series_cast(data, source["series_cast"])
            added += a
            upgraded += u
        actors = source.get("douban_actors") or []
        if actors:
            if media_type == "movie":
                upgraded += merge_douban_characters(
                    (data.get("casts") or {}).get("cast") or [], actors)
            else:
                credits = data.get("credits") or {}
                upgraded += merge_douban_characters(
                    credits.get("cast") or [], actors)
                upgraded += merge_douban_characters(
                    credits.get("guest_stars") or data.get("guest_stars")
                    or [], actors)
        return added, upgraded

    def _assess_recheck(self, key: str, media_type: str, tmdb_id: Any,
                        title: str, cast: List[dict], imdb_id: str = "",
                        douban_id: str = "",
                        source_fp: Optional[str] = None,
                        douban_present: Optional[bool] = None,
                        added: int = 0, upgraded: int = 0,
                        extra_incomplete: bool = False) -> dict:
        """处理后评估不完整并入队/出队；source_fp 仅在本次已实际
        合并源头时传入作基线，未合并过的入队留空指纹待首轮复查合并。"""
        stats = cast_incomplete_stats(
            cast, int(self._cfg.get("max_actors") or 50),
            bool(self._cfg.get("remove_no_avatar", True)))
        stats = {**stats,
                 "incomplete": bool(stats["incomplete"] or extra_incomplete)}
        if not self._source_enabled():
            return stats
        store = self._recheck()
        if stats["incomplete"]:
            row = store.upsert(key, media_type, tmdb_id, title,
                               imdb_id, douban_id)
            if source_fp is not None:
                row["source_fp"] = source_fp
                row["unchanged_count"] = 0
            if douban_present is not None:
                row["douban_present"] = bool(douban_present)
        else:
            store.remove(key)
        if added or upgraded:
            store.record_recent({"key": key, "title": title,
                                 "added": added, "upgraded": upgraded})
        self._save_recheck(store)
        return stats

    def _seed_recheck(self) -> int:
        """升级播种：用 processed 存量本地评估，不扫全库不调 API。

        1.0.9 播种版本 2：剧集判定纳入整剧层——series/season
        override 缺失、整剧层英文姓名/角色、通用角色达阈值都入队；
        已在队列的只补标题/imdb，不重置首次入队时间。
        """
        store = self._recheck()
        if store.seeded_version >= 2:
            return 0
        cachepro = (self._cfg.get("cachepro_path") or "/emby-cachepro").strip()
        if not cachepro_check(cachepro)["writable"]:
            return 0
        root = Path(cachepro)
        max_actors = int(self._cfg.get("max_actors") or 50)
        remove_no_avatar = bool(self._cfg.get("remove_no_avatar", True))
        seeded = 0
        for key in list(self._processed().data.keys()):
            media_type, _, tmdb_id = key.partition(":")
            if media_type not in ("movie", "tv") or not tmdb_id:
                continue
            cast, title, imdb_id = [], "", ""
            layer_incomplete = False
            if media_type == "movie":
                paths = [override_path(cachepro, "movie", tmdb_id)]
            else:
                tv_dir = root / "override" / "tmdb-tv" / tmdb_id
                paths = sorted(tv_dir.glob("season-*-episode-*.json"))[:50] \
                    if tv_dir.is_dir() else []
                seasons = sorted({int(p.name.split("-")[1]) for p in paths})
                layer_paths = [series_override_path(cachepro, tmdb_id)] + [
                    season_override_path(cachepro, tmdb_id, sn)
                    for sn in seasons]
                if not paths and not layer_paths[0].is_file():
                    continue  # 无分集无整剧层，疑已删条目，不入队空转
                for layer_path in layer_paths:
                    data = None
                    if layer_path.is_file():
                        try:
                            data = json.loads(
                                layer_path.read_text(encoding="utf-8"))
                        except Exception:
                            data = None
                    stats = layer_cast_stats(data, max_actors,
                                             remove_no_avatar)
                    layer_incomplete = layer_incomplete or stats["incomplete"]
                    if isinstance(data, dict):
                        title = title or data.get("name") or ""
                        imdb_id = imdb_id or extract_imdb_id(data)
            for path in paths:
                if not path.is_file():
                    continue
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except Exception:
                    continue
                cast = item_casts(data, media_type)
                title = (data.get("title") or data.get("show_name")
                         or title or data.get("name") or "")
                imdb_id = imdb_id or extract_imdb_id(data)
                if cast:
                    break
            stats = cast_incomplete_stats(cast, max_actors, remove_no_avatar)
            if stats["incomplete"] or layer_incomplete:
                store.upsert(key, media_type, tmdb_id, title, imdb_id)
                seeded += 1
        store.seeded_at = int(time.time())
        store.seeded_version = 2
        self._save_recheck(store)
        logger.info(f"[Emby元数据翻译] 源头补全队列播种 v2：{seeded} 条，"
                    f"队列共 {len(store.items)} 条")
        return seeded

    def source_recheck_job(self, cap: Optional[int] = None,
                           only_key: str = "",
                           seed_only: bool = False) -> dict:
        """每日复查：只查本地源头指纹，没变零 API 零刷新，变了才合并。"""
        if not self._source_enabled():
            return {"ok": True, "enabled": False, "queue": 0, "merged": 0}
        seeded = self._seed_recheck()
        store = self._recheck()
        summary = {"ok": True, "enabled": True, "seeded": seeded,
                   "queue": len(store.items), "checked": 0, "merged": 0,
                   "unchanged": 0, "expired": 0, "exited": 0,
                   "added": 0, "upgraded": 0, "failed": 0}
        if seed_only:
            return summary
        if cap is None:
            cap = int(self._cfg.get("source_recheck_daily_cap") or 20)
        cap = max(0, int(cap))
        indexes: Dict[str, dict] = {}
        cachepro = (self._cfg.get("cachepro_path") or "/emby-cachepro").strip()
        keys = [only_key] if only_key else [
            k for k, _ in sorted(
                store.items.items(),
                key=lambda kv: int(kv[1].get("first_at") or 0))]
        for key in keys:
            store = self._recheck()
            row = store.items.get(key)
            if not row:
                continue
            media_type = row.get("media_type") or ""
            if media_type not in indexes:
                indexes[media_type] = build_douban_index(cachepro, media_type)
            source = self._load_source(
                media_type, row.get("tmdb_id"), row.get("imdb_id") or "",
                row.get("douban_id") or "", indexes[media_type])
            summary["checked"] += 1
            decision = recheck_decision(row, time.time(),
                                        source["source_fp"],
                                        source["douban_present"])
            if decision == "expire":
                store.remove(key)
                self._save_recheck(store)
                summary["expired"] += 1
                continue
            if decision == "unchanged":
                row["last_check"] = int(time.time())
                row["douban_present"] = source["douban_present"]
                if source["douban_id"]:
                    row["douban_id"] = source["douban_id"]
                if source["douban_present"]:
                    row["unchanged_count"] = int(
                        row.get("unchanged_count") or 0) + 1
                else:
                    row["unchanged_count"] = 0
                if row["unchanged_count"] >= RECHECK_UNCHANGED_LIMIT:
                    store.remove(key)
                    summary["exited"] += 1
                self._save_recheck(store)
                summary["unchanged"] += 1
                continue
            if summary["merged"] >= cap:
                break
            result = self.process_item(media_type, row.get("tmdb_id"),
                                       row.get("title") or "", force=True)
            summary["merged"] += 1
            summary["added"] += int(result.get("source_added") or 0)
            summary["upgraded"] += int(result.get("source_upgraded") or 0)
            if not result.get("ok", True):
                summary["failed"] += 1
            store = self._recheck()
            row = store.items.get(key)
            if row:
                row["attempts"] = int(row.get("attempts") or 0) + 1
                row["last_check"] = int(time.time())
                row["last_merge_at"] = int(time.time())
                if result.get("ok", True) and not result.get("conflicts"):
                    # 整剧层写入后源头指纹已变，基线取合并后重读值，
                    # 否则下轮误判源头变化重复合并
                    post = self._load_source(
                        media_type, row.get("tmdb_id"),
                        row.get("imdb_id") or source["imdb_id"],
                        row.get("douban_id") or source["douban_id"],
                        indexes[media_type])
                    row["source_fp"] = post["source_fp"]
                    row["unchanged_count"] = 0
                row["douban_present"] = source["douban_present"]
                if source["douban_id"]:
                    row["douban_id"] = source["douban_id"]
                if source["imdb_id"]:
                    row["imdb_id"] = source["imdb_id"]
                self._save_recheck(store)
        summary["queue"] = len(self._recheck().items)
        logger.info(f"[Emby元数据翻译] 源头补全复查完成：{summary}")
        return summary

    def _maintain_series_layer(self, tmdb_id: Any, title: str,
                               season_numbers: List[int], source: dict,
                               episode_cast: List[dict], ctx: dict,
                               cache: TranslationCache, queue_row: dict,
                               switches: dict, tv_meta: dict,
                               calls: dict) -> dict:
        """维护整剧/季层 override（1.0.9）：series.json + 已处理季。

        已有 override 在其基础上合并翻译、只补不降级；缺失时优先
        用神医 cache series/season 自建（同构、零 API），cache 也
        没有才用 TMDB tv.details 构造。分集已译姓名/角色反哺，
        避免重复翻译。写前哈希比对+原子写+备份沿用。
        """
        cachepro = (self._cfg.get("cachepro_path") or "/emby-cachepro").strip()
        root = Path(cachepro)
        backup_root = root / "override" / ".embymetatranslate-backup"
        max_actors = int(self._cfg["max_actors"])
        remove_no_avatar = bool(self._cfg["remove_no_avatar"])
        out = {"changed": 0, "added": 0, "upgraded": 0, "conflicts": 0,
               "people": [], "hashes": {}, "created": [], "files": 0,
               "incomplete": False, "needs_work": False, "stats": {},
               "untranslated": 0}
        translated_cast = list(episode_cast or [])
        specs = [("series", series_override_path(cachepro, tmdb_id), None)]
        specs += [("season", season_override_path(cachepro, tmdb_id, sn), sn)
                  for sn in season_numbers]
        for layer, path, season_no in specs:
            try:
                is_new = not path.exists()
                read_hash = None if is_new else file_hash(path)
                if not is_new:
                    data = json.loads(path.read_text(encoding="utf-8"))
                elif layer == "series" and source.get("cache_series_data"):
                    data = copy.deepcopy(source["cache_series_data"])
                elif layer == "season" and (source.get("cache_season_data")
                                            or {}).get(str(season_no)):
                    data = copy.deepcopy(
                        source["cache_season_data"][str(season_no)])
                else:
                    if tv_meta:
                        details = tv_meta
                    else:
                        from app.modules.themoviedb.tmdbapi import TmdbApi
                        details = ctx["tmdb_tv"].get(
                            int(tmdb_id),
                            lambda: TmdbApi().tv.details(int(tmdb_id))) or {}
                    data = build_series_override(details) \
                        if layer == "series" else build_season_override(
                            details, int(season_no))
                credits = data.setdefault("credits", {})
                cast = credits.setdefault("cast", [])
                added = upgraded = 0
                if self._source_enabled():
                    incoming = source.get("series_cast") or []
                    if layer == "season":
                        incoming = (source.get("season_casts") or {}).get(
                            str(season_no)) or incoming
                    added, upgraded = merge_cast_list(cast, incoming)
                backfilled = backfill_cast_from_translated(
                    cast, translated_cast)
                if self._source_enabled() and source.get("douban_actors"):
                    upgraded += merge_douban_characters(
                        cast, source["douban_actors"])
                item_title = (title or data.get("name")
                              or tv_meta.get("name") or "")
                meta_src = {**tv_meta, **data}
                year = extract_year(meta_src)
                imdb_id = extract_imdb_id(meta_src) \
                    or source.get("imdb_id") or queue_row.get("imdb_id") or ""
                animation = is_animation_genres(
                    data.get("genres") or tv_meta.get("genres")
                    or (source.get("series_data") or {}).get("genres"))
                alias = pick_chinese_title_alias(meta_src) \
                    if switches["translate_title"] else ""
                grouped = collect_series_texts(
                    data, layer, max_actors, remove_no_avatar,
                    translate_actors=switches["translate_actors"],
                    translate_title=switches["translate_title"],
                    translate_overview=switches["translate_overview"])
                tr = self._translate(grouped, item_title, cache, ctx, "tv",
                                     year, imdb_id, alias)
                out["untranslated"] += remaining_untranslated(grouped, tr)
                data, changed, people = apply_series_translations(
                    data, tr, layer, bool(self._cfg["add_role_prefix"]),
                    max_actors, remove_no_avatar,
                    translate_actors=switches["translate_actors"],
                    translate_title=switches["translate_title"],
                    translate_overview=switches["translate_overview"],
                    is_animation=animation)
                activity = changed + added + upgraded + backfilled
                wrote = False
                if is_new:
                    if remaining_untranslated(grouped, tr) and not activity:
                        logger.warn(f"[Emby元数据翻译] tv:{tmdb_id} "
                                    f"{path.name} 自建译文未取得，不落盘")
                        out["incomplete"] = True
                        out["needs_work"] = True
                        continue
                    try:
                        write_new_override(path, data,
                                           backup_root=backup_root)
                        out["created"].append(str(path))
                        wrote = True
                    except FileExistsError:
                        out["conflicts"] += 1
                        out["incomplete"] = True
                        logger.warn(f"[Emby元数据翻译] tv:{tmdb_id} "
                                    f"{path.name} 自建时已被外部创建，本轮放弃")
                        continue
                elif activity:
                    if not write_override_guarded(
                            path, data, backup_root=backup_root,
                            expected_hash=read_hash):
                        out["conflicts"] += 1
                        out["incomplete"] = True
                        logger.warn(f"[Emby元数据翻译] tv:{tmdb_id} "
                                    f"{path.name} 处理期间被外部改动，本轮放弃")
                        continue
                    wrote = True
                if wrote:
                    out["files"] += 1
                out["changed"] += changed + added
                out["added"] += added
                out["upgraded"] += upgraded + backfilled
                out["people"].extend(people)
                digest = file_hash(path)
                if digest:
                    out["hashes"][path.name] = digest
                stats = layer_cast_stats(data, max_actors, remove_no_avatar)
                out["stats"][path.name] = stats
                out["incomplete"] = out["incomplete"] or stats["incomplete"]
                out["needs_work"] = out["needs_work"] or stats["needs_work"]
                translated_cast = union_casts(
                    translated_cast,
                    list((data.get("credits") or {}).get("cast") or []))
            except Exception as err:
                out["conflicts"] += 1
                out["incomplete"] = True
                out["needs_work"] = True
                logger.warn(f"[Emby元数据翻译] tv:{tmdb_id} {path.name} "
                            f"整剧层维护失败：{err}")
        out["people"] = list(dict.fromkeys(out["people"]))
        return out

    # ---------- 处理单条目 ----------
    def process_item(self, media_type: Any, tmdb_id: Any, title: str = "",
                     season: Any = None, episodes: Any = None,
                     episode_pairs: Any = None, force: bool = False) -> dict:
        """处理单条目。force=True（手动 /process 默认）不查已处理指纹。

        优化包（1.0.4）：指纹命中且 People 残留清零整条跳过；
        残留未清零只补 People 不刷新不重翻；上次刷新失败只补刷新；
        changed=0 且非新建不刷新（无指纹时先走一轮 People 确认残留
        并建指纹，之后零调用）；剧集 TMDB/豆瓣一次处理内去重。
        """
        raw_type = media_type
        media_type = normalize_media_type(media_type)
        if not media_type or not tmdb_id:
            return self._finish_process(
                {"ok": False, "changed": 0,
                 "error": f"媒体类型无法判定或缺 tmdb_id：{raw_type}/{tmdb_id}"},
                f"{raw_type}:{tmdb_id}", raw_type, tmdb_id, title)
        cachepro = (self._cfg.get("cachepro_path") or "/emby-cachepro").strip()
        root = Path(cachepro)
        check = cachepro_check(cachepro)
        if not check["writable"]:
            msg = check["message"]
            logger.error(f"[Emby元数据翻译] {msg}")
            return self._finish_process(
                {"ok": False, "error": msg, "changed": 0},
                f"{media_type}:{tmdb_id}", media_type, tmdb_id, title)
        cache, retry, processed = self._cache(), self._retry(), self._processed()
        key = f"{media_type}:{tmdb_id}"
        cfg_sig = config_signature(self._cfg)
        max_actors = int(self._cfg["max_actors"])
        remove_no_avatar = bool(self._cfg["remove_no_avatar"])
        ctx = {"douban": MemoCache(), "tmdb_tv": MemoCache(),
               "tmdb_eps": MemoCache(), "douban_id": ""}
        calls = {"douban": 0, "tmdb": 0}
        backup_root = root / "override" / ".embymetatranslate-backup"
        total_changed, people_all, files, created, skipped_new = 0, [], 0, [], 0
        source_added = source_upgraded = conflicts = 0
        untranslated_total = 0
        processed_hashes: Dict[str, str] = {}
        assess_cast: List[dict] = []
        assess_title, assess_imdb = title, ""
        source: dict = {}
        people_done = 0
        result: Dict[str, Any] = {}
        try:
            # 目标路径清单先定（不触发 TMDB/豆瓣），供指纹判定
            wanted: List[Tuple[int, int]] = []
            if episode_pairs:
                wanted = sorted({(int(a), int(b)) for a, b in episode_pairs
                                 if a is not None and b is not None})
            elif season is not None and episodes:
                wanted = [(int(season), int(e)) for e in episodes]
            if media_type == "movie":
                target_paths = [override_path(cachepro, "movie", tmdb_id)]
                fp_paths = target_paths
            else:
                tv_dir = root / "override" / "tmdb-tv" / str(tmdb_id)
                existing = sorted(tv_dir.glob("season-*-episode-*.json")) \
                    if tv_dir.is_dir() else []
                if wanted:
                    target_paths = [override_path(cachepro, "tv", tmdb_id, a, b)
                                    for a, b in wanted[:50]]
                elif existing:
                    target_paths = existing[:50]
                else:
                    wanted = self._emby_series_episodes(tmdb_id)
                    target_paths = [override_path(cachepro, "tv", tmdb_id, a, b)
                                    for a, b in wanted[:50]]
                fp_paths = sorted(set(existing) | set(target_paths))
            if not target_paths:
                raise FileNotFoundError(
                    "无 override 且无法自建（剧集未指定季集、Emby 未找到分集）")
            # 1.0.9 整剧层目标：series + 已处理季的 season 文件。
            # 指纹仍以分集为主判定，整剧层缺失/英文/crew 未删时
            # 强制全流程修复；整剧层完整时随跳过一并落账哈希，
            # 避免升级后存量整批重跑刷新。
            season_numbers: List[int] = []
            layer_paths: List[Path] = []
            if media_type == "tv" and self._cfg.get("translate_actors", True):
                season_numbers = sorted({
                    int(p.name.split("-")[1]) for p in target_paths})
                layer_paths = [series_override_path(cachepro, tmdb_id)] + [
                    season_override_path(cachepro, tmdb_id, sn)
                    for sn in season_numbers]
                fp_paths = sorted(set(fp_paths) | {
                    p for p in layer_paths if p.is_file()})
            layer_hashes = file_hashes(layer_paths)
            layer_stats = []
            for layer_path in layer_paths:
                layer_data = None
                if layer_path.is_file():
                    try:
                        layer_data = json.loads(
                            layer_path.read_text(encoding="utf-8"))
                    except Exception:
                        layer_data = None
                layer_stats.append(layer_cast_stats(
                    layer_data, max_actors, remove_no_avatar))
            layer_incomplete = any(st["incomplete"] for st in layer_stats)
            layer_needs_work = any(st["needs_work"] for st in layer_stats)
            # 1.0.8 指纹按目标文件逐个哈希落账：新集事件只处理新集时
            # 旧集外部改动不被误记已处理。旧版整组指纹记录兼容判定，
            # 命中后迁移为逐文件记录（整组哈希一致证明文件未变）。
            target_hashes = file_hashes(target_paths)
            row = processed.data.get(key) or {}
            if force:
                action = "run"
            elif row.get("files"):
                action = processed.lookup(
                    key, target_hashes, cfg_sig,
                    refresh_enabled=bool(self._cfg.get("refresh_after", True)))
                if len(target_hashes) < len(target_paths):
                    action = "run"  # 有目标文件缺失需自建，不可跳过
            else:
                legacy_fp = files_fingerprint(fp_paths)
                action = processed.lookup(
                    key, legacy_fp, cfg_sig,
                    refresh_enabled=bool(self._cfg.get("refresh_after", True)))
            if action in ("skip", "people_only", "refresh_only") \
                    and layer_needs_work:
                action = "run"  # 整剧层缺失/英文/crew 未删，必须修复
            if action in ("skip", "people_only", "refresh_only"):
                # 评估不完整入队（源头尚未合并，留空指纹待首轮复查）
                for path in target_paths:
                    if path.is_file():
                        try:
                            data = json.loads(
                                path.read_text(encoding="utf-8"))
                        except Exception:
                            continue
                        assess_cast = item_casts(data, media_type)
                        assess_title = (title or data.get("title")
                                        or data.get("show_name")
                                        or data.get("name") or "")
                        assess_imdb = extract_imdb_id(data)
                        if assess_cast:
                            break
                self._assess_recheck(key, media_type, tmdb_id, assess_title,
                                     assess_cast, assess_imdb,
                                     extra_incomplete=layer_incomplete)
            if action == "skip":
                # 迁移落账：分集+整剧层哈希一并记，后续外部改动可感知
                processed.record(
                    key, {**file_hashes(fp_paths), **layer_hashes},
                    cfg_sig, 0, refreshed=row.get("refreshed", True))
                result = {"ok": True, "changed": 0, "files": 0, "created": [],
                          "people_updated": 0, "people_residual": 0,
                          "refreshed": False, "skipped": True, "title": title}
                logger.debug(f"[Emby元数据翻译] 已处理跳过 {key} {title}")
                return self._finish_process(
                    result, key, media_type, tmdb_id, title,
                    cache, retry, processed)
            if action in ("people_only", "refresh_only"):
                people_done, residual, refreshed = 0, 0, True
                if action == "people_only":
                    mappings: List[Tuple[str, str]] = []
                    for path in target_paths + layer_paths:
                        if not path.is_file():
                            continue
                        data = json.loads(path.read_text(encoding="utf-8"))
                        mappings += people_mappings(
                            data, media_type, max_actors, remove_no_avatar)
                    people_done, residual = self._people_update(
                        list(dict.fromkeys(mappings)))
                prev_refreshed = row.get("refreshed", True)
                if (self._cfg.get("refresh_after", True)
                        and prev_refreshed is False):
                    refreshed = self._emby_refresh(media_type, tmdb_id)
                processed.record(key, {**target_hashes, **layer_hashes},
                                 cfg_sig, residual, refreshed=refreshed)
                result = {"ok": True, "changed": 0, "files": 0, "created": [],
                          "people_updated": people_done,
                          "people_residual": residual,
                          "refreshed": refreshed, "skipped": action,
                          "title": title}
                return self._finish_process(
                    result, key, media_type, tmdb_id, title,
                    cache, retry, processed)
            if not retry.should_try(key):
                return self._finish_process(
                    {"ok": False, "error": "重试冷却中", "changed": 0,
                     "cooldown": True},
                    key, media_type, tmdb_id, title, cache, retry, processed)
            # 全流程：缺文件才自建（TMDB/豆瓣经 ctx 去重）
            targets: List[Tuple[Path, Optional[dict]]] = []
            for path in target_paths:
                if path.exists():
                    targets.append((path, None))
                elif media_type == "movie":
                    calls["tmdb"] += 1
                    targets.append((path, self._tmdb_movie_override(tmdb_id)))
                else:
                    name = path.name  # season-<s>-episode-<e>.json
                    s_num = int(name.split("-")[1])
                    e_num = int(name.split("-")[3].split(".")[0])
                    targets.append((path, self._tmdb_episode_override(
                        tmdb_id, s_num, e_num, ctx)))
            switches = {
                "translate_actors": bool(self._cfg.get("translate_actors", True)),
                "translate_title": bool(self._cfg.get("translate_title", False)),
                "translate_overview": bool(self._cfg.get("translate_overview", True)),
                "translate_episode_overview": bool(
                    self._cfg.get("translate_episode_overview", True)),
            }
            tv_meta: dict = {}
            need_tv_meta = media_type == "tv" and any(
                fresh is None for _, fresh in targets)
            if need_tv_meta:
                # 存量分集 override 可能缺 genres/年份/剧名，一次处理
                # 内取 1 次 tv.details 补齐（ctx 去重），失败不阻断
                try:
                    from app.modules.themoviedb.tmdbapi import TmdbApi
                    tv_meta = ctx["tmdb_tv"].get(
                        int(tmdb_id),
                        lambda: TmdbApi().tv.details(int(tmdb_id))) or {}
                except Exception as err:
                    logger.warn(f"[Emby元数据翻译] 取剧集 meta 失败，"
                                f"动画判定按非动画：{err}")
            queue_row = self._recheck().items.get(key) or {}
            final_episode_cast: List[dict] = []
            layer_result: dict = {}
            for path, fresh in targets:
                is_new = fresh is not None
                read_hash = None if is_new else file_hash(path)
                data = fresh if is_new else json.loads(
                    path.read_text(encoding="utf-8"))
                meta_src = {**tv_meta, **data} if media_type == "tv" else data
                item_title = (title or data.get("title")
                              or data.get("show_name")
                              or tv_meta.get("name")
                              or data.get("name") or "")
                year = extract_year(meta_src)
                imdb_id = extract_imdb_id(meta_src) \
                    or queue_row.get("imdb_id") or ""
                # 1.0.8 首次处理即混合补全：先并 series 名单与豆瓣
                # cache 角色，再收集翻译（新增英文名/角色走翻译链）
                added = upgraded = 0
                if self._source_enabled():
                    if not source:
                        source = self._load_source(
                            media_type, tmdb_id, imdb_id,
                            queue_row.get("douban_id") or "")
                    imdb_id = imdb_id or source.get("imdb_id") or ""
                    added, upgraded = self._merge_source_into(
                        data, media_type, source)
                animation = is_animation_genres(
                    data.get("genres") or tv_meta.get("genres"))
                alias = pick_chinese_title_alias(meta_src) \
                    if switches["translate_title"] else ""
                if media_type == "movie":
                    grouped = collect_movie_texts(
                        data, max_actors, remove_no_avatar,
                        translate_actors=switches["translate_actors"],
                        translate_title=switches["translate_title"],
                        translate_overview=switches["translate_overview"])
                    tr = self._translate(grouped, item_title, cache, ctx,
                                         media_type, year, imdb_id, alias)
                    data, changed, people = apply_movie_translations(
                        data, tr, max_actors,
                        bool(self._cfg["add_role_prefix"]), remove_no_avatar,
                        translate_actors=switches["translate_actors"],
                        translate_title=switches["translate_title"],
                        translate_overview=switches["translate_overview"],
                        is_animation=animation)
                else:
                    grouped = collect_episode_texts(
                        data, max_actors, remove_no_avatar,
                        translate_actors=switches["translate_actors"],
                        translate_title=switches["translate_title"],
                        translate_episode_overview=switches[
                            "translate_episode_overview"])
                    tr = self._translate(grouped, item_title, cache, ctx,
                                         media_type, year, imdb_id, alias)
                    data, changed, people = apply_episode_translations(
                        data, tr, bool(self._cfg["add_role_prefix"]),
                        max_actors, remove_no_avatar,
                        translate_actors=switches["translate_actors"],
                        translate_title=switches["translate_title"],
                        translate_episode_overview=switches[
                            "translate_episode_overview"],
                        is_animation=animation)
                untranslated_total += remaining_untranslated(grouped, tr)
                if is_new:
                    # 自建文件只有译文基本齐了才落盘，避免英文 override
                    # 冻结神医后续联网刮削的中文结果
                    if remaining_untranslated(grouped, tr) and not changed:
                        logger.warn(f"[Emby元数据翻译] {key} 自建 override "
                                    "译文未取得，不落盘，稍后增量再试")
                        skipped_new += 1
                        continue
                    try:
                        write_new_override(path, data,
                                           backup_root=backup_root)
                    except FileExistsError:
                        conflicts += 1
                        logger.warn(f"[Emby元数据翻译] {key} {path.name} "
                                    "自建时文件已被外部创建，本轮放弃")
                        continue
                    created.append(str(path))
                    files += 1
                elif changed or added or upgraded:
                    # 写前哈希比对：读取后被外部写入者改过则放弃本文件
                    if not write_override_guarded(
                            path, data, backup_root=backup_root,
                            expected_hash=read_hash):
                        conflicts += 1
                        logger.warn(f"[Emby元数据翻译] {key} {path.name} "
                                    "处理期间被外部改动，本轮放弃下轮再并")
                        continue
                    files += 1
                # 补人数计入改动触发刷新；补角色已在 apply 的角色
                # 变化里计数（加前缀），不重复计
                total_changed += changed + added
                source_added += added
                source_upgraded += upgraded
                people_all.extend(people)
                digest = file_hash(path)
                if digest:
                    processed_hashes[path.name] = digest
                if not assess_cast:
                    assess_cast = item_casts(data, media_type)
                    assess_title = item_title
                    assess_imdb = imdb_id
                if media_type == "tv":
                    final_episode_cast = union_casts(
                        final_episode_cast, item_casts(data, media_type))
            if media_type == "tv" and layer_paths:
                # 1.0.9 整剧层：分集处理后同步 series/season，
                # 已译姓名/角色反哺，整剧页与分集页同口径
                if self._source_enabled() and not source:
                    source = self._load_source(
                        media_type, tmdb_id,
                        assess_imdb or queue_row.get("imdb_id") or "",
                        queue_row.get("douban_id") or "")
                layer_result = self._maintain_series_layer(
                    tmdb_id, assess_title or title, season_numbers, source,
                    final_episode_cast, ctx, cache, queue_row, switches,
                    tv_meta, calls)
                total_changed += layer_result["changed"]
                source_added += layer_result["added"]
                source_upgraded += layer_result["upgraded"]
                conflicts += layer_result["conflicts"]
                files += layer_result["files"]
                created.extend(layer_result["created"])
                people_all.extend(layer_result["people"])
                processed_hashes.update(layer_result["hashes"])
                layer_incomplete = bool(layer_result["incomplete"])
                untranslated_total += int(
                    layer_result.get("untranslated") or 0)
            if skipped_new and not files:
                raise RuntimeError("自建 override 译文未取得，未落盘")
            calls["douban"] = sum(ctx["douban"].calls.values())
            calls["tmdb"] += (sum(ctx["tmdb_tv"].calls.values())
                              + sum(ctx["tmdb_eps"].calls.values()))
            people_all = list(dict.fromkeys(people_all))
            do_people, do_refresh = plan_post_actions(
                total_changed, bool(created), len(people_all))
            people_done, residual, refreshed = 0, 0, False
            if do_people:
                people_done, residual = self._people_update(people_all)
            elif total_changed == 0 and not created and people_all:
                # 无指纹/指纹失效且 override 已中文：走一轮 People 确认
                # 英文名残留并建指纹；残留清零后后续整条跳过零调用。
                # 不刷新（无改动，Emby 已消费现状）。
                people_done, residual = self._people_update(people_all)
            if do_refresh:
                refreshed = self._emby_refresh(media_type, tmdb_id)
            if untranslated_total:
                # 部分译文已落盘但仍有未译：记失败进重试/失败页签，
                # 指纹带 translation_residual 不冻结，AI 恢复后
                # 每日残留重试自动补译（1.0.16，此前照常记成功）
                retry.record_failure(
                    key, f"仍有 {untranslated_total} 条文本未译")
            else:
                retry.record_success(key)
            # 指纹只按实际处理过的文件落账（冲突/未落盘文件不记）；
            # 刷新未触发（无改动）视为已消费，刷新失败记 False 只补刷新
            if processed_hashes:
                processed.record(
                    key, processed_hashes, cfg_sig, residual,
                    refreshed=refreshed or not do_refresh
                    or not self._cfg.get("refresh_after", True),
                    translation_residual=untranslated_total,
                    title=assess_title or title)
            post_source = source
            if self._source_enabled() and media_type == "tv" and not conflicts:
                # 整剧层写入后源头指纹已变，基线取合并后重读值；
                # 有冲突/未落盘时不落基线，下轮复查继续合并
                post_source = self._load_source(
                    media_type, tmdb_id, assess_imdb,
                    ctx.get("douban_id") or source.get("douban_id") or "")
            self._assess_recheck(
                key, media_type, tmdb_id, assess_title or title,
                assess_cast, assess_imdb,
                ctx.get("douban_id") or source.get("douban_id") or "",
                source_fp=post_source.get("source_fp")
                if self._source_enabled() and post_source
                and not conflicts else None,
                douban_present=post_source.get("douban_present")
                if post_source else None,
                added=source_added, upgraded=source_upgraded,
                extra_incomplete=layer_incomplete
                if media_type == "tv" else False)
            result = {"ok": not untranslated_total,
                      "error": (f"仍有 {untranslated_total} 条文本未译"
                                "（AI/豆瓣未取得译文），已保留待重试"
                                if untranslated_total else ""),
                      "translation_residual": untranslated_total,
                      "changed": total_changed, "files": files,
                      "created": created, "people_updated": people_done,
                      "people_residual": residual,
                      "source_added": source_added,
                      "source_upgraded": source_upgraded,
                      "conflicts": conflicts,
                      "layer_files": layer_result.get("files", 0),
                      "layer_created": layer_result.get("created", []),
                      "layer_incomplete": bool(
                          layer_result.get("incomplete")),
                      "refreshed": refreshed, "calls": calls,
                      "title": title}
        except Exception as err:
            retry.record_failure(key, str(err))
            result = {"ok": False, "error": str(err), "changed": total_changed,
                      "translation_residual": untranslated_total,
                      "people_updated": people_done, "created": created}
            logger.error(f"[Emby元数据翻译] 处理 {key} 失败：{err}")
        return self._finish_process(result, key, media_type, tmdb_id, title,
                                    cache, retry, processed)

    # ---------- 扫描 ----------
    def scan_recent(self, cap: int, days: int) -> dict:
        host, user, apikey = self._emby()
        libraries = self._cfg.get("libraries") or []
        if not host or not apikey:
            return {"ok": False, "error": "未找到 Emby 服务配置"}
        if not libraries:
            return {"ok": False, "error": "未选择媒体库（默认不处理任何库）"}
        since = time.time() - max(1, days) * 86400
        # 1.0.10：每库取数上限放大到覆盖整个回溯窗口（旧 cap*3 在
        # 批量入库时截断窗口尾部）；候选全局最旧优先+跨库去重，
        # 上限只计真正处理的条目，指纹跳过不占名额。
        fetch_limit = min(2000, max(int(cap or 1) * 10, 500))
        raw_items = []
        truncated_libs = 0
        for lib in libraries:
            url = (f"{host}emby/Users/{user}/Items?ParentId={lib}&Recursive=true"
                   f"&IncludeItemTypes=Movie,Series&SortBy=DateCreated&SortOrder=Descending"
                   f"&Fields=ProviderIds,DateCreated&Limit={fetch_limit}")
            try:
                with self._emby_req(apikey).get_res(url) as res:
                    items = (res.json() or {}).get("Items") or [] if res else []
            except Exception as err:
                logger.warn(f"[Emby元数据翻译] 扫描库 {lib} 失败：{err}")
                continue
            if len(items) >= fetch_limit:
                oldest_ts = parse_created_ts(
                    (items[-1] or {}).get("DateCreated"))
                if oldest_ts is None or oldest_ts >= since:
                    truncated_libs += 1
                    logger.warn(
                        f"[Emby元数据翻译] 扫描库 {lib} 取数达上限 "
                        f"{fetch_limit} 且最旧一条仍在窗口内，"
                        "窗口尾部可能截断")
            for item in items:
                created = item.get("DateCreated") or ""
                ts = parse_created_ts(created)
                if ts is not None and ts < since:
                    break  # 库内新到旧，后面只会更旧
                tmdb = (item.get("ProviderIds") or {}).get("Tmdb")
                if not tmdb:
                    continue
                raw_items.append({
                    "media_type": "movie" if item.get("Type") == "Movie"
                    else "tv",
                    "tmdb_id": tmdb,
                    "title": item.get("Name") or "",
                    "created": created,
                })
        candidates = prepare_candidates(raw_items, since)
        item_delay = float(self._cfg.get("item_delay_seconds") or 0)
        scan = run_capped_scan(candidates, cap, self.process_item,
                               item_delay=item_delay)
        dropped = scan["dropped_by_cap"]
        summary = {"ok": True, "candidates": scan["candidates"],
                   "processed": scan["processed"],
                   "counted": scan["counted"],
                   "skipped": scan["skipped"],
                   "skipped_not_counted": scan["skipped_not_counted"],
                   "dropped_by_cap": dropped,
                   "changed": scan["changed"],
                   "failed": scan["failed"],
                   "fetch_truncated_libs": truncated_libs}
        logger.info(f"[Emby元数据翻译] 增量扫描完成：{summary}")
        if self._cfg.get("notify"):
            self.post_message(mtype=NotificationType.Plugin, title="🎬 Emby元数据翻译",
                              text=f"处理 {summary['counted']} 条，改动 {summary['changed']} 处，"
                                   f"失败 {summary['failed']} 条"
                                   + (f"，已处理跳过 {summary['skipped_not_counted']} 条"
                                      if summary["skipped_not_counted"] else "")
                                   + (f"，超上限跳过 {dropped} 条" if dropped else ""))
        return summary

    def _retry_translation_residuals(self, cap: int = 20) -> dict:
        """每日补译残留条目（AI 503 等留下的未译文本）。

        不受每日回溯窗口限制，条目老出窗口也能在 AI 恢复后
        自动补齐；只重试 1 小时前落账的，避免与本轮增量扫描
        刚失败的条目同轮重复调用。重试冷却门控仍在
        process_item 内生效，配额有界。
        """
        items = self._processed().translation_residual_items(
            limit=cap, before_ts=time.time() - 3600)
        summary = {"candidates": len(items), "retried": 0,
                   "recovered": 0, "still_residual": 0, "cooldown": 0}
        for item in items:
            result = self.process_item(item["media_type"],
                                       item["tmdb_id"],
                                       item["title"] or "")
            if result.get("cooldown"):
                summary["cooldown"] += 1
                continue
            summary["retried"] += 1
            if result.get("ok"):
                summary["recovered"] += 1
            else:
                summary["still_residual"] += 1
        if items:
            logger.info(f"[Emby元数据翻译] 未译残留重试：{summary}")
        return summary

    def daily_job(self):
        if self.get_state():
            self.scan_recent(int(self._cfg["daily_cap"]),
                             int(self._cfg["daily_days"]))
            # 未译残留补译（窗口外条目也能恢复，配额独立）
            try:
                self._retry_translation_residuals()
            except Exception as err:
                logger.warn(f"[Emby元数据翻译] 未译残留重试失败：{err}")
            # 增量后跑源头补全复查（只查本地指纹，配额独立）
            try:
                self.source_recheck_job()
            except Exception as err:
                logger.warn(f"[Emby元数据翻译] 源头补全复查失败：{err}")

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
        key = f"{media_type}:{tmdb_id}"
        if media_type == "tv" and season is not None and episodes:
            pairs = {(int(season), int(e)) for e in episodes}
        else:
            pairs = {()}
        with self._merger_lock:
            verdict = self._merger.offer(key, pairs)
        if verdict != "schedule":
            logger.info(f"[Emby元数据翻译] 整理完成事件合并（{verdict}）"
                        f"跳过重复触发 {key} {title}")
            return

        def _job():
            time.sleep(delay)
            with self._merger_lock:
                drained = self._merger.drain(key)
            with self._lock:
                # 库过滤：只处理已选库条目，查不到归属 fail-closed 跳过；
                # 合并后整批只查一次库归属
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
                ep_pairs = sorted(p for p in drained if p)
                self.process_item(media_type, tmdb_id, title,
                                  episode_pairs=ep_pairs or None)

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
            {"path": "/recheck", "endpoint": self.api_recheck, "methods": ["POST"],
             "auth": "apikey",
             "summary": "源头补全复查 {cap, key, seed_only}（带上限）"},
            # Vue 前端接口（bear 鉴权，宿主登录态调用）
            {"path": "/dashboard", "endpoint": self.api_dashboard,
             "methods": ["GET"], "auth": "bear",
             "summary": "数据页聚合（统计/记录/缓存/补全队列/健康）"},
            {"path": "/options", "endpoint": self.api_options,
             "methods": ["GET"], "auth": "bear",
             "summary": "设置页选项（媒体库/挂载自检/提示词默认）"},
            {"path": "/ui/scan", "endpoint": self.api_ui_scan,
             "methods": ["POST"], "auth": "bear",
             "summary": "数据页手动增量扫描（带上限）"},
            {"path": "/ui/enabled", "endpoint": self.api_ui_enabled,
             "methods": ["POST"], "auth": "bear",
             "summary": "数据页主开关 {enabled}"},
        ]

    def api_recheck(self, payload: dict = None):
        payload = payload or {}
        cap = payload.get("cap")
        return self.source_recheck_job(
            cap=int(cap) if cap is not None else None,
            only_key=str(payload.get("key") or ""),
            seed_only=bool(payload.get("seed_only")))

    def api_scan(self):
        return self.scan_recent(int(self._cfg["manual_cap"]),
                                int(self._cfg["daily_days"]))

    def api_status(self):
        cachepro = (self._cfg.get("cachepro_path") or "/emby-cachepro").strip()
        check = cachepro_check(cachepro)
        retry = self._retry()
        return {"enabled": self.get_state(),
                "auto_trigger": bool(self._cfg.get("auto_trigger")),
                "cachepro": cachepro,
                "cachepro_mounted": check["mounted"],
                "cachepro_writable": check["writable"],
                "cachepro_message": check["message"],
                "override_exists": check["override_exists"],
                "libraries": self._cfg.get("libraries") or [],
                "max_actors": int(self._cfg.get("max_actors") or 50),
                "ai_translate_mode": self._cfg.get("ai_translate_mode"),
                "translate_switches": {
                    k: bool(self._cfg.get(k)) for k in (
                        "translate_actors", "translate_title",
                        "translate_overview",
                        "translate_episode_overview")},
                "processed_count": len(self._processed().data),
                "failure_total": len(self._failures().data),
                "translation_residual_count": len(
                    self._processed().translation_residual_items(
                        limit=10000)),
                "source_recheck": {
                    "enabled": bool(self._cfg.get(
                        "source_recheck_enabled", True)),
                    "daily_cap": int(self._cfg.get(
                        "source_recheck_daily_cap") or 20),
                    "queue_count": len(self._recheck().items),
                    "recent": self._recheck().recent,
                },
                "stats": self._stats().dump(),
                "cache": cache_stats(self._cache().data),
                "history": self._history().dump()[:20],
                "health": {
                    "daily_cron": self._cfg.get("daily_cron") or "",
                    "retry_cooling": retry.cooling_count(),
                    "retry_total": len(retry.data),
                    "libraries": self._cfg.get("libraries") or [],
                },
                "status": self._status}

    def api_process(self, payload: dict = None):
        payload = payload or {}
        # 手动显式指定默认强制重跑（不查指纹）；force=false 时走指纹跳过
        return self.process_item(payload.get("media_type") or "movie",
                                 payload.get("tmdb_id"),
                                 payload.get("title") or "",
                                 season=payload.get("season"),
                                 episodes=payload.get("episodes"),
                                 force=payload.get("force", True) is not False)

    # ---------- Vue 前端接口 ----------
    def api_dashboard(self):
        status = self.api_status()
        selected = [str(x) for x in status.get("libraries") or []]
        names = {}
        if selected:
            try:
                names = {str(i.get("value")): i.get("title")
                         for i in self._emby_libraries()}
            except Exception as err:
                logger.warn(f"[Emby元数据翻译] 数据页查库名失败：{err}")
        status["library_names"] = [names.get(lib, lib) for lib in selected]
        status["history"] = self._history().dump()[:50]
        failures = self._failures().dump()
        status["failures"] = failure_rows(failures, limit=50)
        status["failure_total"] = len(failures)
        status["cache"] = cache_stats(self._cache().data, recent_limit=50)
        items = sorted(
            (dict(v) for v in self._recheck().items.values()),
            key=lambda r: int(r.get("first_at") or 0), reverse=True)
        for row in items:
            row.pop("source_fp", None)
        status["source_recheck"]["items"] = items[:50]
        status["manual_cap"] = int(self._cfg.get("manual_cap") or 20)
        status["daily_cap"] = int(self._cfg.get("daily_cap") or 50)
        status["notify"] = bool(self._cfg.get("notify"))
        return status

    def api_options(self):
        cachepro = (self._cfg.get("cachepro_path") or "/emby-cachepro").strip()
        return {"libraries": self._emby_libraries(),
                "cachepro": cachepro_check(cachepro),
                "prompt_defaults": dict(DEFAULT_AI_PROMPTS)}

    def api_ui_scan(self, payload: dict = None):
        return self.api_scan()

    def api_ui_enabled(self, payload: dict = None):
        payload = payload or {}
        cfg = dict(self._cfg)
        cfg["enabled"] = bool(payload.get("enabled"))
        self.update_config(cfg)
        self.init_plugin(cfg)
        return {"enabled": self.get_state()}

    @staticmethod
    def get_command() -> Optional[dict]:
        return None

    @staticmethod
    def get_render_mode() -> Tuple[str, str]:
        return "vue", "dist/assets"

    def get_form(self) -> Tuple[List[dict], dict]:
        return [], dict(_DEFAULTS)

    def get_page(self) -> Optional[List[dict]]:
        return []

    def stop_service(self, ret: Any = None):
        pass
