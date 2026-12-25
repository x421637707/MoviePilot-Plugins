"""Emby元数据翻译核心逻辑（纯函数，无 MP/网络依赖，可单测）。

对齐老 ETK 现行行为：演员/角色/简介/分集简介翻译、标题默认不翻、
角色名「饰」前缀、删无头像演员（可配）、每条目演员上限、质量分。
译文写入神医 cachepro override 的 TMDB 原生格式 json（all.json / season-*-episode-*.json）。
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

_CJK = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")
_LETTER = re.compile(r"[A-Za-zÀ-ÿ]")


def has_chinese(text: Optional[str]) -> bool:
    return bool(text and _CJK.search(text))


def needs_translation(text: Optional[str]) -> bool:
    """含外文字母且无中文才需要翻译；纯数字/符号/已中文跳过。"""
    if not text or not isinstance(text, str):
        return False
    t = text.strip()
    if not t or has_chinese(t):
        return False
    return bool(_LETTER.search(t))


def clean_character(name: Optional[str]) -> str:
    """去掉角色名里的括号注释与多余空白（对齐 ETK clean_character_name 思路）。"""
    if not name:
        return ""
    t = re.sub(r"\s*\([^)]*\)\s*$", "", str(name)).strip()
    return re.sub(r"\s+", " ", t)


def role_with_prefix(character: str, add_prefix: bool = True) -> str:
    c = clean_character(character)
    if not c:
        return c
    if add_prefix and has_chinese(c) and not c.startswith("饰"):
        return f"饰 {c}"
    return c


def quality_score(cast: List[dict]) -> float:
    """演员表质量分 0-10：中文名 +5、中文角色 +5（按占比），对齐 ETK 评分思路。"""
    if not cast:
        return 0.0
    name_ok = sum(1 for c in cast if has_chinese(c.get("name")))
    role_ok = sum(1 for c in cast if has_chinese(clean_character(c.get("character"))))
    return round(5.0 * name_ok / len(cast) + 5.0 * role_ok / len(cast), 2)


class TranslationCache:
    """原文->译文缓存，存插件数据（dict 持久化由插件层负责）。"""

    def __init__(self, data: Optional[dict] = None):
        self.data: Dict[str, dict] = dict(data or {})

    def get(self, text: str) -> Optional[str]:
        row = self.data.get(text)
        if row and row.get("translated"):
            row["hit_count"] = int(row.get("hit_count") or 0) + 1
            return row["translated"]
        return None

    def put(self, text: str, translated: str, engine: str):
        if text and translated and translated != text:
            self.data[text] = {
                "translated": translated,
                "engine": engine,
                "hit_count": 0,
                "updated_at": int(time.time()),
            }

    def dump(self) -> dict:
        return self.data


# translator: (texts, kind) -> {原文: 译文}，kind in person/character/overview
Translator = Callable[[List[str], str], Dict[str, str]]


def select_cast(cast: List[dict], max_actors: int = 50,
                remove_no_avatar: bool = True) -> List[dict]:
    """保留演员口径（2026-12-24 用户定案）：上限 max_actors 个全翻，
    其余演员删除；删无头像时从后面补位到上限（ETK 样本无法证实补位与否，
    按「保留上限个」字面实现）。"""
    cap = max(1, int(max_actors or 50))
    cast = list(cast or [])
    if not remove_no_avatar:
        return cast[:cap]
    if len(cast) <= cap:
        return [c for c in cast if c.get("profile_path")]
    # 优先有头像补位到上限；有头像不足上限时无头像按原序补足，
    # 保证「保留上限个」不因删无头像缩水（实测虎胆龙威3有头像仅43人）
    kept = [c for c in cast if c.get("profile_path")][:cap]
    if len(kept) < cap:
        kept += [c for c in cast if not c.get("profile_path")][:cap - len(kept)]
    order = {id(c): i for i, c in enumerate(cast)}
    return sorted(kept, key=lambda c: order[id(c)])


def chunked(texts: List[str], size: int = 15) -> List[List[str]]:
    size = max(1, int(size or 15))
    return [texts[i:i + size] for i in range(0, len(texts), size)]


def collect_movie_texts(data: dict, max_actors: int = 50,
                        remove_no_avatar: bool = True) -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = {"person": [], "character": [], "overview": []}
    if needs_translation(data.get("overview")):
        out["overview"].append(data["overview"])
    casts = (data.get("casts") or {}).get("cast") or []
    for c in select_cast(casts, max_actors, remove_no_avatar):
        if needs_translation(c.get("name")):
            out["person"].append(c["name"])
        ch = clean_character(c.get("character"))
        if needs_translation(ch):
            out["character"].append(ch)
    # crew（导演/制片等）按用户定案全部删除，不收集翻译
    for k in out:
        out[k] = list(dict.fromkeys(out[k]))
    return out


def apply_movie_translations(
    data: dict,
    translations: Dict[str, str],
    max_actors: int = 50,
    add_role_prefix: bool = True,
    remove_no_avatar: bool = True,
) -> Tuple[dict, int, List[Tuple[str, str]]]:
    """译文写回 + 保留口径：演员截断到上限全翻、其余删除、crew 全删。

    返回 (新dict, 改动数含删除, [(原演员名, 译名)] 供 People 回写)。
    """
    changed = 0
    people: List[Tuple[str, str]] = []
    ov = data.get("overview")
    if ov and translations.get(ov) and translations[ov] != ov:
        data["overview"] = translations[ov]
        changed += 1
    casts = (data.get("casts") or {}).get("cast") or []
    kept = select_cast(casts, max_actors, remove_no_avatar)
    changed += len(casts) - len(kept)
    for c in kept:
        name = c.get("name")
        if name and translations.get(name) and translations[name] != name:
            people.append((name, translations[name]))
            c["name"] = translations[name]
            changed += 1
        # Emby 已有 Person 实体可能仍是英文名（override 中文名不覆盖存量
        # Person），用 original_name 做回写映射把实体改成中文名
        orig = c.get("original_name")
        if orig and c.get("name") and orig != c["name"] and has_chinese(c["name"]):
            people.append((orig, c["name"]))
        ch = clean_character(c.get("character"))
        final = role_with_prefix(translations.get(ch, ch), add_role_prefix)
        if final and final != c.get("character"):
            c["character"] = final
            changed += 1
    if isinstance(data.get("casts"), dict):
        data["casts"]["cast"] = kept
        crew = data["casts"].get("crew") or []
        if crew:
            changed += len(crew)
        data["casts"]["crew"] = []
    return data, changed, people


def _episode_casts(data: dict) -> List[dict]:
    """分集演员表：credits.cast（主演）+ guest_stars，样本两者都有。"""
    credits = data.get("credits") or {}
    return list(credits.get("cast") or []) + list(
        credits.get("guest_stars") or data.get("guest_stars") or [])


def collect_episode_texts(data: dict, max_actors: int = 50,
                          remove_no_avatar: bool = True) -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = {"person": [], "character": [], "overview": []}
    if needs_translation(data.get("overview")):
        out["overview"].append(data["overview"])
    for c in select_cast(_episode_casts(data), max_actors, remove_no_avatar):
        if needs_translation(c.get("name")):
            out["person"].append(c["name"])
        ch = clean_character(c.get("character"))
        if needs_translation(ch):
            out["character"].append(ch)
    for k in out:
        out[k] = list(dict.fromkeys(out[k]))
    return out


def apply_episode_translations(
    data: dict, translations: Dict[str, str], add_role_prefix: bool = True,
    max_actors: int = 50, remove_no_avatar: bool = True,
) -> Tuple[dict, int, List[Tuple[str, str]]]:
    changed = 0
    people: List[Tuple[str, str]] = []
    ov = data.get("overview")
    if ov and translations.get(ov) and translations[ov] != ov:
        data["overview"] = translations[ov]
        changed += 1
    kept = select_cast(_episode_casts(data), max_actors, remove_no_avatar)
    kept_ids = {id(c) for c in kept}
    changed += len(_episode_casts(data)) - len(kept)
    credits = data.get("credits")
    if isinstance(credits, dict):
        if credits.get("crew"):
            changed += len(credits["crew"])
        credits["crew"] = []
        credits["cast"] = [c for c in credits.get("cast") or []
                           if id(c) in kept_ids]
        credits["guest_stars"] = [c for c in credits.get("guest_stars") or []
                                  if id(c) in kept_ids]
    if isinstance(data.get("guest_stars"), list):
        data["guest_stars"] = [c for c in data["guest_stars"]
                               if id(c) in kept_ids]
    for c in kept:
        name = c.get("name")
        if name and translations.get(name) and translations[name] != name:
            people.append((name, translations[name]))
            c["name"] = translations[name]
            changed += 1
        # Emby 已有 Person 实体可能仍是英文名（override 中文名不覆盖存量
        # Person），用 original_name 做回写映射把实体改成中文名
        orig = c.get("original_name")
        if orig and c.get("name") and orig != c["name"] and has_chinese(c["name"]):
            people.append((orig, c["name"]))
        ch = clean_character(c.get("character"))
        final = role_with_prefix(translations.get(ch, ch), add_role_prefix)
        if final and final != c.get("character"):
            c["character"] = final
            changed += 1
    return data, changed, people


def override_path(cachepro: str, media_type: str, tmdb_id: Any,
                  season: Optional[int] = None, episode: Optional[int] = None) -> Path:
    base = Path(cachepro) / "override"
    if media_type == "movie":
        return base / "tmdb-movies2" / str(tmdb_id) / "all.json"
    if season is not None and episode is not None:
        return base / "tmdb-tv" / str(tmdb_id) / f"season-{season}-episode-{episode}.json"
    return base / "tmdb-tv" / str(tmdb_id) / "all.json"


def write_override(path: Path, data: dict, backup_root: Optional[Path] = None) -> Optional[Path]:
    """原子写 override；原文件存在时先按相对路径备份，返回备份路径。"""
    backup = None
    if path.exists() and backup_root is not None:
        rel = Path(*path.parts[-3:])
        backup = backup_root / time.strftime("%Y%m%d-%H%M%S") / rel
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, backup)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
    return backup


CACHEPRO_MOUNT_HINT = (
    "需把神医元数据缓存根目录（神医「构建」设置中「元数据源缓存根目录」所指目录）"
    "挂载到 MP 容器 /emby-cachepro（加挂载需重建 MP 容器）；"
    "未挂载时 override 写入不可用，翻译不会落盘。"
    "插件侧目标路径可在设置中配置，默认 /emby-cachepro。"
)


def cachepro_check(cachepro: str) -> Dict[str, Any]:
    """运行时自检：cachepro 是否已挂载且 override 可写。

    返回 {mounted, writable, override_exists, message}；未挂载/不可写时
    message 明确报未挂载并给出挂载方法，不静默失败。不写任何探针文件，
    只做存在性与权限位检查（os.access）。
    """
    import os

    root = Path(cachepro or "/emby-cachepro")
    override = root / "override"
    if not root.is_dir() or not override.is_dir():
        return {
            "mounted": False, "writable": False, "override_exists": False,
            "message": f"未挂载：{root}/override 不存在。{CACHEPRO_MOUNT_HINT}",
        }
    writable = os.access(override, os.W_OK)
    if not writable:
        return {
            "mounted": True, "writable": False, "override_exists": True,
            "message": f"已挂载但不可写：{override} 无写权限，override 写入不可用。"
                       f"{CACHEPRO_MOUNT_HINT}",
        }
    return {
        "mounted": True, "writable": True, "override_exists": True,
        "message": f"神医元数据缓存根目录已挂载且可写：{override}",
    }


def cap_items(items: List[Any], cap: int) -> Tuple[List[Any], int]:
    cap = max(1, int(cap or 1))
    return items[:cap], max(0, len(items) - cap)


class RetryState:
    """有界重试：失败不永久跳过，超过上限进冷却，状态可持久化。"""

    def __init__(self, data: Optional[dict] = None, max_attempts: int = 3,
                 cooldown_seconds: int = 86400):
        self.data: Dict[str, dict] = dict(data or {})
        self.max_attempts = max_attempts
        self.cooldown = cooldown_seconds

    def should_try(self, key: str, now: Optional[float] = None) -> bool:
        row = self.data.get(key)
        if not row:
            return True
        if int(row.get("attempts") or 0) < self.max_attempts:
            return True
        return (now or time.time()) - float(row.get("last_at") or 0) >= self.cooldown

    def record_failure(self, key: str, error: str = ""):
        row = self.data.get(key) or {"attempts": 0}
        row["attempts"] = int(row.get("attempts") or 0) + 1
        row["last_at"] = time.time()
        row["error"] = str(error)[:200]
        self.data[key] = row

    def record_success(self, key: str):
        self.data.pop(key, None)

    def cooling_count(self, now: Optional[float] = None) -> int:
        """当前处于重试冷却（尝试达上限且未过冷却期）的条目数。"""
        now = time.time() if now is None else now
        return sum(
            1 for row in self.data.values()
            if int(row.get("attempts") or 0) >= self.max_attempts
            and now - float(row.get("last_at") or 0) < self.cooldown)

    def dump(self) -> dict:
        return self.data


def normalize_media_type(value: Any) -> Optional[str]:
    """把 MP MediaType 的各种形态归一为 movie/tv，无法判定返回 None。

    实测 MP MediaType 枚举：str()='MediaType.MOVIE'、name='MOVIE'、
    value='电影'（TV 同理 value='电视剧'）。1.0.0 只判「电影 in str」
    与 lower()=='movie'，两种形态都命不中，电影被误判 tv。
    """
    if value is None:
        return None
    candidates = []
    for attr in ("value", "name"):
        v = getattr(value, attr, None)
        if v:
            candidates.append(str(v))
    candidates.append(str(value))
    for raw in candidates:
        t = raw.strip().lower()
        if t in ("movie", "电影", "mediatype.movie", "mov", "film"):
            return "movie"
        if t in ("tv", "电视剧", "mediatype.tv", "series", "show", "电视剧集"):
            return "tv"
    return None


def build_movie_override(details: dict) -> dict:
    """TMDB movie details -> override all.json（与神医/ETK 样本同构）。

    实测 TmdbApi().movie.details 默认 append casts，顶层键与样本
    all.json 一致（样本多 certification/mpaa/releases，缺失不影响消费）。
    """
    if not isinstance(details, dict) or not details.get("id"):
        raise ValueError("TMDB 电影详情为空或缺 id")
    casts = details.get("casts") or {}
    if not (casts.get("cast") or casts.get("crew")):
        raise ValueError("TMDB 电影详情缺 casts credits，无法自建 override")
    return details


def build_episode_override(tv_details: dict, episode: dict,
                           season: int, episode_number: int) -> dict:
    """TMDB tv details(credits) + 分集 meta -> season-*-episode-*.json。

    样本键：air_date/credits{cast,crew,guest_stars}/episode_number/
    external_ids/id/name/overview/season_number/still_path/videos/
    vote_average。guest_stars 无数据源时留空表，不编造。
    """
    if not isinstance(tv_details, dict) or not tv_details.get("id"):
        raise ValueError("TMDB 剧集详情为空或缺 id")
    credits = tv_details.get("credits") or {}
    if not (credits.get("cast") or credits.get("crew")):
        raise ValueError("TMDB 剧集详情缺 credits，无法自建 override")
    ep = episode or {}
    return {
        "air_date": ep.get("air_date") or "",
        "credits": {"cast": credits.get("cast") or [],
                    "crew": credits.get("crew") or [],
                    "guest_stars": ep.get("guest_stars") or []},
        "episode_number": int(episode_number),
        "external_ids": ep.get("external_ids") or {},
        "id": ep.get("id") or 0,
        "name": ep.get("name") or "",
        "overview": ep.get("overview") or "",
        "season_number": int(season),
        "still_path": ep.get("still_path"),
        "videos": ep.get("videos") or {"results": []},
        "vote_average": ep.get("vote_average") or 0,
    }


def remaining_untranslated(grouped: Dict[str, List[str]],
                           translations: Dict[str, str]) -> int:
    """自建 override 落盘前检查：还有多少待译文本没拿到译文。"""
    return sum(1 for texts in grouped.values() for t in texts
               if t not in translations)


def library_allowed(selected: List[Any], found_in: List[Any]) -> bool:
    """自动触发库过滤：条目实际所在库与已选库有交集才处理。

    selected 为空或 found_in 为空（查不到归属）一律 False（fail-closed）。
    """
    if not selected or not found_in:
        return False
    return bool({str(x) for x in selected} & {str(x) for x in found_in})


def write_new_override(path: Path, data: dict,
                       backup_root: Optional[Path] = None) -> Path:
    """自建 override：文件已存在绝不覆盖；落盘后在备份目录记新建标记，
    回滚时按标记删除该文件即可还原到自建前状态。"""
    if path.exists():
        raise FileExistsError(f"override 已存在，不覆盖自建：{path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
    if backup_root is not None:
        rel = Path(*path.parts[-3:])
        marker = backup_root / time.strftime("%Y%m%d-%H%M%S") / rel
        marker.parent.mkdir(parents=True, exist_ok=True)
        Path(str(marker) + ".created.json").write_text(
            json.dumps({"created": str(path), "at": int(time.time())},
                       ensure_ascii=False), encoding="utf-8")
    return path


_PERSON_KEEP = ("Id", "Type", "ProviderIds", "Overview", "PremiereDate",
                "ProductionYear", "SortName", "ForcedSortName", "LockData",
                "DateCreated")
_PERSON_COLLECTIONS = ("Genres", "Tags", "Studios", "People", "ExternalUrls",
                       "RemoteTrailers", "Taglines")


def build_person_payload(person: dict, new_name: str) -> dict:
    """构造 Emby Person 改名 payload（POST /emby/Items/{Id}）。

    实测（Emby 4.10.3）：最小 {Id,Name} 会因集合字段为 null 在
    ItemUpdateService.UpdateItem_Patch4 抛 ArgumentNullException('source')；
    白名单字段 + 集合字段补空数组 + LockedFields 含 Name 可成功（204）。
    调用方还必须显式带 Content-Type: application/json——MP RequestUtils
    默认头会冲掉 requests json= 自动设置的 Content-Type，Emby 绑不到 DTO
    同样报 400 'source'（2026-12-24 真机复现）。
    """
    payload = {k: person[k] for k in _PERSON_KEEP if person.get(k) is not None}
    payload["Name"] = new_name
    payload["LockedFields"] = sorted(set(person.get("LockedFields") or []) | {"Name"})
    for field in _PERSON_COLLECTIONS:
        payload[field] = person.get(field) or []
    payload.setdefault("ProviderIds", {})
    return payload


# ---------- 1.0.4 优化包：已处理指纹 / 事件合并 / 调用去重 ----------

# 指纹结构版本：翻译口径变化（演员保留/crew 删除等）时 bump 使旧指纹失效；
# 普通版本升级不失效，避免每次发版全量重跑 People。
FINGERPRINT_VERSION = 1


def files_fingerprint(paths: List[Path]) -> Optional[str]:
    """override 文件内容指纹（相对文件名 + 内容 sha256）。

    任一文件不存在返回 None（需自建/外部删除，不可跳过）；
    外部改动任一文件内容指纹即变化。
    """
    h = hashlib.sha256()
    for p in sorted(paths, key=lambda x: x.name):
        if not p.is_file():
            return None
        h.update(p.name.encode("utf-8"))
        h.update(b"\0")
        h.update(p.read_bytes())
        h.update(b"\0")
    return h.hexdigest()


def config_signature(cfg: dict) -> str:
    """影响翻译结果的关键配置签名；变化则旧指纹失效重跑。"""
    keys = ("max_actors", "add_role_prefix", "remove_no_avatar",
            "cachepro_path")
    raw = json.dumps({k: cfg.get(k) for k in keys},
                     ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


class ProcessedStore:
    """已成功处理条目指纹，存插件数据，有界（超上限删最旧）。

    记录 {fp, cfg, people_residual, at, v}：
    - fp/cfg/v 全匹配且 people_residual==0 才可整条跳过；
    - people_residual>0（Emby Person 英文名未清零）不得跳过 People，
      只走 People 回写、不刷新、不重翻；
    - 手动 /process 显式强制时调用方不查本表。
    """

    def __init__(self, data: Optional[dict] = None, max_entries: int = 2000):
        self.data: Dict[str, dict] = dict(data or {})
        self.max_entries = max(1, int(max_entries or 2000))

    def lookup(self, key: str, fp: Optional[str], cfg_sig: str,
               refresh_enabled: bool = True) -> str:
        """返回 skip / people_only / refresh_only / run。

        people_residual>0 只补 People（不重翻）；上次刷新失败
        （refreshed=False）只补刷新；两者皆清才整条跳过。
        """
        row = self.data.get(key)
        if not row or not fp:
            return "run"
        if (row.get("fp") != fp or row.get("cfg") != cfg_sig
                or int(row.get("v") or 0) != FINGERPRINT_VERSION):
            return "run"
        if int(row.get("people_residual") or 0) > 0:
            return "people_only"
        if refresh_enabled and row.get("refreshed") is False:
            return "refresh_only"
        return "skip"

    def record(self, key: str, fp: Optional[str], cfg_sig: str,
               people_residual: int, refreshed: bool = True):
        if not fp:
            return
        self.data[key] = {"fp": fp, "cfg": cfg_sig, "v": FINGERPRINT_VERSION,
                          "people_residual": max(0, int(people_residual or 0)),
                          "refreshed": bool(refreshed),
                          "at": int(time.time())}
        if len(self.data) > self.max_entries:
            oldest = sorted(self.data.items(),
                            key=lambda kv: int(kv[1].get("at") or 0))
            for k, _ in oldest[:len(self.data) - self.max_entries]:
                self.data.pop(k, None)

    def dump(self) -> dict:
        return self.data


def people_mappings(data: dict, media_type: str,
                    max_actors: int = 50,
                    remove_no_avatar: bool = True) -> List[Tuple[str, str]]:
    """从已翻译 override 提取 People 改名映射 [(英文原名, 中文名)]。

    只用 original_name->name（name 已中文时），供指纹 people_only
    路径与首次建指纹确认残留用，不触发翻译。
    """
    if media_type == "movie":
        cast = (data.get("casts") or {}).get("cast") or []
    else:
        cast = _episode_casts(data)
    out: List[Tuple[str, str]] = []
    for c in select_cast(cast, max_actors, remove_no_avatar):
        orig, name = c.get("original_name"), c.get("name")
        if orig and name and orig != name and has_chinese(name):
            out.append((orig, name))
    return list(dict.fromkeys(out))


def plan_post_actions(changed: int, created: bool,
                      people_count: int) -> Tuple[bool, bool]:
    """处理后是否走 People 回写 / Emby FullRefresh。

    有改动或新建 override 才两者都走；changed=0 且非新建时不刷新、
    不查 People——但调用方在无指纹记录时需先走一轮 People 确认
    英文名残留并建指纹（见插件层），此函数只管已有指纹语义下的
    常规后置动作判定。people_count=0 时 People 本就无事可做。
    """
    if changed > 0 or created:
        return people_count > 0, True
    return False, False


class MemoCache:
    """一次处理内的调用去重缓存（剧集 tv.details/分集列表/豆瓣）。

    整季 50 集自建时 tv.details 与同一季分集列表只取 1 次、
    豆瓣按剧只查 1 次；calls 记录实际执行次数供单测/日志断言。
    """

    def __init__(self):
        self._data: Dict[Any, Any] = {}
        self.calls: Dict[Any, int] = {}

    def get(self, key: Any, fn: Callable[[], Any]) -> Any:
        if key not in self._data:
            self.calls[key] = self.calls.get(key, 0) + 1
            self._data[key] = fn()
        return self._data[key]


class EventMerger:
    """TransferComplete 事件合并：同 media_type+tmdb_id 窗口内只处理一次。

    offer 返回 schedule（新开延迟任务）/ merged（已有任务等待中，
    集数累积进待处理集）/ skip（窗口内已处理过相同集数）。
    窗口内出现未处理过的新集数不误跳过，重新 schedule。
    电影 pairs 用 {()} 表示整条。
    """

    def __init__(self, window_seconds: int = 600, max_keys: int = 500):
        self.window = max(1, int(window_seconds or 600))
        self.max_keys = max(1, int(max_keys or 500))
        self._state: Dict[str, dict] = {}

    def offer(self, key: str, pairs, now: Optional[float] = None) -> str:
        now = time.time() if now is None else now
        pairs = set(pairs or {()})
        st = self._state.get(key)
        if st and st["scheduled"]:
            st["pending"] |= pairs
            return "merged"
        if (st and now - st["last_at"] < self.window
                and pairs <= st["done"]):
            return "skip"
        self._state[key] = {"pending": set(pairs),
                            "done": set(st["done"]) if st else set(),
                            "scheduled": True, "last_at": now}
        if len(self._state) > self.max_keys:
            oldest = sorted(self._state.items(),
                            key=lambda kv: kv[1]["last_at"])
            for k, _ in oldest[:len(self._state) - self.max_keys]:
                if k != key:
                    self._state.pop(k, None)
        return "schedule"

    def drain(self, key: str) -> set:
        """延迟任务开始时取走累积集数，并记为已处理集。"""
        st = self._state.get(key)
        if not st:
            return set()
        pairs = set(st["pending"])
        st["pending"] = set()
        st["scheduled"] = False
        st["done"] |= pairs
        return pairs


# ---------- 1.0.5 数据页：累计统计 / 处理记录 / 缓存统计 ----------

class StatsStore:
    """累计计数器，存插件数据；1.0.5 上线后开始计，不编造历史累计。

    changed_total=累计更新词条（process 结果 changed 总和，含删除计数，
    与结果口径一致）；people_renamed_total=People 累计改名；
    skipped_total=指纹跳过次数（仅 skipped is True，people_only/
    refresh_only 不算整条跳过）。同一 process 结果只 record 一次，
    调用方在每个返回路径走统一收尾，避免 scan/事件重复累加。
    """

    def __init__(self, data: Optional[dict] = None):
        self.data: Dict[str, Any] = dict(data or {})
        if not self.data.get("since"):
            self.data["since"] = int(time.time())
        for k in ("changed_total", "people_renamed_total", "skipped_total"):
            self.data[k] = max(0, int(self.data.get(k) or 0))

    def record_result(self, result: dict):
        if not isinstance(result, dict):
            return
        self.data["changed_total"] += max(0, int(result.get("changed") or 0))
        self.data["people_renamed_total"] += max(
            0, int(result.get("people_updated") or 0))
        if result.get("skipped") is True:
            self.data["skipped_total"] += 1

    def dump(self) -> dict:
        return dict(self.data)


class HistoryStore:
    """最近处理记录，存插件数据，上限 50 条滚动（新在前）。"""

    def __init__(self, data: Optional[list] = None, max_entries: int = 50):
        self.max_entries = max(1, int(max_entries or 50))
        rows = [r for r in (data or []) if isinstance(r, dict)]
        self.data: List[dict] = rows[:self.max_entries]

    def record(self, entry: dict):
        row = {
            "at": int(entry.get("at") or time.time()),
            "key": str(entry.get("key") or ""),
            "media_type": str(entry.get("media_type") or ""),
            "tmdb_id": str(entry.get("tmdb_id") or ""),
            "title": str(entry.get("title") or ""),
            "changed": max(0, int(entry.get("changed") or 0)),
            "skipped": entry.get("skipped") or False,
            "people_updated": max(0, int(entry.get("people_updated") or 0)),
            "people_residual": max(0, int(entry.get("people_residual") or 0)),
            "ok": bool(entry.get("ok", True)),
            "error": str(entry.get("error") or "")[:200],
        }
        self.data.insert(0, row)
        del self.data[self.max_entries:]

    def dump(self) -> list:
        return list(self.data)


def truncate_text(text: Any, limit: int = 40) -> str:
    t = str(text or "").replace("\n", " ").strip()
    limit = max(4, int(limit or 40))
    return t if len(t) <= limit else t[:limit - 1] + "…"


def cache_stats(cache_data: Optional[dict], recent_limit: int = 20) -> dict:
    """翻译缓存统计：总量/来源分布/命中总数/命中率/最近更新词条。

    命中率口径 = 命中总次数 / (命中总次数 + 缓存条数)，即每次
    「查缓存」里命中既有词条的占比近似（新增条数以现存条数计，
    历史删除不追溯）；无数据时为 0。
    """
    data = cache_data or {}
    by_engine: Dict[str, int] = {}
    hits_total = 0
    rows = []
    for original, row in data.items():
        if not isinstance(row, dict):
            continue
        engine = str(row.get("engine") or "unknown")
        by_engine[engine] = by_engine.get(engine, 0) + 1
        hits = max(0, int(row.get("hit_count") or 0))
        hits_total += hits
        rows.append({
            "original": truncate_text(original, 60),
            "translated": truncate_text(row.get("translated"), 60),
            "engine": engine,
            "hit_count": hits,
            "updated_at": int(row.get("updated_at") or 0),
        })
    total = len(rows)
    denom = hits_total + total
    rows.sort(key=lambda r: (r["updated_at"], r["hit_count"]), reverse=True)
    return {
        "total": total,
        "hits_total": hits_total,
        "hit_rate": round(hits_total / denom, 4) if denom else 0.0,
        "by_engine": by_engine,
        "recent": rows[:max(0, int(recent_limit or 20))],
    }


def _fmt_ts(ts: Any, with_year: bool = False) -> str:
    try:
        ts = int(ts or 0)
    except (TypeError, ValueError):
        ts = 0
    if not ts:
        return "—"
    return time.strftime("%Y-%m-%d %H:%M" if with_year else "%m-%d %H:%M",
                         time.localtime(ts))


def _fmt_date(ts: Any) -> str:
    try:
        ts = int(ts or 0)
    except (TypeError, ValueError):
        ts = 0
    return time.strftime("%Y-%m-%d", time.localtime(ts)) if ts else "—"


def _stat_card(label: str, value: Any, sub: str = "") -> dict:
    content = [
        {"component": "div", "props": {"class": "text-caption text-medium-emphasis"},
         "text": label},
        {"component": "div", "props": {"class": "text-h6 font-weight-bold"},
         "text": str(value)},
    ]
    if sub:
        content.append({"component": "div",
                        "props": {"class": "text-caption text-medium-emphasis"},
                        "text": sub})
    return {"component": "VCol", "props": {"cols": 6, "sm": 4, "md": 2},
            "content": [{"component": "VCard",
                         "props": {"variant": "tonal", "class": "h-100"},
                         "content": [{"component": "VCardText",
                                      "content": content}]}]}


def _section(title: str, content: List[dict]) -> dict:
    return {"component": "VCard", "props": {"class": "mb-4"},
            "content": [
                {"component": "VCardTitle", "text": title},
                {"component": "VCardText", "content": content},
            ]}


def _table(headers: List[str], rows: List[List[str]],
           nowrap_cols: Tuple[int, ...] = ()) -> dict:
    if not rows:
        return {"component": "div",
                "props": {"class": "text-body-2 text-medium-emphasis"},
                "text": "暂无数据"}

    def cell(tag: str, idx: int, text: str) -> dict:
        # 小列不换行防手机端表头竖排，表格整体横向滚动
        wrap = "text-no-wrap" if idx in nowrap_cols else "text-wrap"
        return {"component": tag,
                "props": {"class": f"text-start text-caption {wrap}"},
                "text": str(text)}

    return {"component": "VTable",
            "props": {"hover": True, "density": "compact"},
            "content": [
                {"component": "thead", "content": [
                    {"component": "tr", "content": [
                        cell("th", i, h) for i, h in enumerate(headers)]}]},
                {"component": "tbody", "content": [
                    {"component": "tr", "content": [
                        cell("td", i, c) for i, c in enumerate(row)]}
                    for row in rows]},
            ]}


def build_data_page(status: dict) -> List[dict]:
    """数据页组件 JSON（纯函数可单测）：概览/缓存/记录/健康四部分。"""
    stats = status.get("stats") or {}
    cache = status.get("cache") or {}
    history = status.get("history") or []
    health = status.get("health") or {}
    last = (status.get("status") or {}).get("last_result") or {}
    last_item = (status.get("status") or {}).get("last_item") or "无"
    by_engine = cache.get("by_engine") or {}
    engine_text = "｜".join(
        f"{label} {by_engine.get(name, 0)}"
        for name, label in (("ai", "AI"), ("douban", "豆瓣")))
    if by_engine.get("unknown"):
        engine_text += f"｜未知 {by_engine['unknown']}"
    hit_rate = float(cache.get("hit_rate") or 0)
    since = _fmt_date(stats.get("since"))

    overview = {"component": "VRow", "content": [
        _stat_card("已处理条目", status.get("processed_count", 0), "指纹记录数"),
        _stat_card("累计更新词条", stats.get("changed_total", 0),
                   f"统计自 {since}"),
        _stat_card("翻译缓存", cache.get("total", 0), engine_text),
        _stat_card("缓存命中", cache.get("hits_total", 0),
                   f"命中率 {hit_rate:.1%}"),
        _stat_card("People 累计改名", stats.get("people_renamed_total", 0),
                   f"统计自 {since}"),
        _stat_card("指纹跳过", stats.get("skipped_total", 0),
                   f"统计自 {since}"),
    ]}

    cache_rows = [[
        truncate_text(r.get("original"), 28),
        truncate_text(r.get("translated"), 28),
        {"ai": "AI", "douban": "豆瓣"}.get(r.get("engine"), r.get("engine") or "—"),
        str(r.get("hit_count", 0)),
        _fmt_ts(r.get("updated_at")),
    ] for r in (cache.get("recent") or [])[:20]]
    cache_section = _section("翻译缓存", [
        {"component": "div", "props": {"class": "text-body-2 mb-2"},
         "text": (f"共 {cache.get('total', 0)} 条（{engine_text}），"
                  f"命中 {cache.get('hits_total', 0)} 次，"
                  f"命中率 {hit_rate:.1%}"
                  "（命中次数/(命中次数+缓存条数)）。最近更新 20 条：")},
        _table(["原文", "译文", "来源", "命中", "更新"], cache_rows,
               nowrap_cols=(2, 3, 4)),
    ])

    def _skip_text(row: dict) -> str:
        if not row.get("ok", True):
            return "失败"
        skipped = row.get("skipped")
        if skipped is True:
            return "是"
        if skipped == "people_only":
            return "补改名"
        if skipped == "refresh_only":
            return "补刷新"
        return "否"

    history_rows = [[
        _fmt_ts(r.get("at")),
        truncate_text(r.get("title") or r.get("key"), 18),
        {"movie": "电影", "tv": "剧集"}.get(r.get("media_type"),
                                            r.get("media_type") or "—"),
        str(r.get("changed", 0)),
        _skip_text(r),
        str(r.get("people_residual", 0)),
    ] for r in history[:20]]
    history_section = _section("最近处理记录", [
        _table(["时间", "片名", "类型", "改动", "跳过", "英文残留"],
               history_rows, nowrap_cols=(0, 2, 3, 4, 5)),
    ])

    libraries = health.get("libraries") or status.get("libraries") or []
    library_names = health.get("library_names") or []
    library_text = ("、".join(str(x) for x in library_names)
                    if library_names else f"{len(libraries)} 个")
    last_text = (
        f"{last_item}｜改动 {last.get('changed', 0)}｜"
        f"跳过 {_skip_text({'ok': last.get('ok', True), 'skipped': last.get('skipped')})}｜"
        f"英文残留 {last.get('people_residual', 0)}"
        + (f"｜错误 {truncate_text(last.get('error'), 40)}"
           if last.get("error") else ""))
    health_lines = [
        f"启用：{'是' if status.get('enabled') else '否'}｜"
        f"自动触发：{'开' if status.get('auto_trigger') else '关'}",
        f"cachepro 自检：{status.get('cachepro_message') or '—'}",
        f"已选媒体库：{library_text}",
        f"每日增量 Cron：{health.get('daily_cron') or '—'}",
        f"重试冷却中：{health.get('retry_cooling', 0)} 条"
        f"（重试记录共 {health.get('retry_total', 0)} 条）",
        f"最近一次处理：{last_text}",
        "手动扫描：POST /api/v1/plugin/EmbyMetaTranslate/scan（带上限）",
    ]
    health_section = _section("健康状态", [
        {"component": "div", "props": {"class": "text-body-2"},
         "text": line} for line in health_lines])

    return [{"component": "VCard", "content": [
        {"component": "VCardTitle", "text": "Emby元数据翻译"},
        {"component": "VAlert", "props": {
            "type": "success" if status.get("cachepro_writable") else "warning",
            "variant": "tonal", "class": "ma-4",
            "title": "⚠️ 注意事项：需挂载神医元数据缓存根目录",
            "text": (status.get("cachepro_message")
                     if status.get("cachepro_writable") else
                     CACHEPRO_MOUNT_HINT + "当前自检："
                     + str(status.get("cachepro_message") or ""))}},
        {"component": "VCardText", "content": [
            overview, cache_section, history_section, health_section]},
    ]}]
