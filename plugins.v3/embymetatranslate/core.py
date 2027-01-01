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


GENERIC_ROLES = {"演员", "配音"}


def is_animation_genres(genres: Any) -> bool:
    """genres 判动画：TMDB genre id 16 或名称 Animation/动画。"""
    for g in genres or []:
        if isinstance(g, dict):
            if str(g.get("id")) == "16":
                return True
            name = str(g.get("name") or "")
        else:
            name = str(g or "")
        if name.strip().lower() in ("animation", "动画"):
            return True
    return False


def role_with_prefix(character: str, add_prefix: bool = True,
                     is_animation: bool = False) -> str:
    """角色前缀按 ETK format_and_complete_cast_list 口径：

    中文角色去全部空格；动画「配 X」/非动画「饰 X」；通用角色
    （演员/配音）不加前缀；空角色填「配音/演员」（开关关也填，
    与 ETK 一致）。已有饰/配前缀先剥掉再加，保证重复处理幂等
    （ETK 输入是 TMDB 原始角色名无前缀，插件 override 可能已带）。
    """
    c = clean_character(character)
    if c in GENERIC_ROLES:
        return c
    if has_chinese(c):
        c = c.replace(" ", "").replace("　", "")
        for p in ("饰", "配"):
            if c.startswith(p) and len(c) > 1 and c[1:] not in GENERIC_ROLES:
                c = c[1:]
                break
    if not c:
        return "配音" if is_animation else "演员"
    # 只给中文角色加前缀：未译英文角色加前缀后含中文会被判定
    # 「无需翻译」冻结重试（ETK 输入为已译角色，此处防冻结优先）
    if add_prefix and has_chinese(c) and c not in GENERIC_ROLES:
        return f"{'配' if is_animation else '饰'} {c}"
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
    """保留演员口径（1.0.6 起按 ETK，用户明确改）：删无头像开启时
    处理前无条件过滤全部无头像，再截上限 max_actors（不再补位，
    有头像不足上限就少于上限）；关闭时不删、只截上限。"""
    cap = max(1, int(max_actors or 50))
    cast = list(cast or [])
    if remove_no_avatar:
        cast = [c for c in cast if c.get("profile_path")]
    return cast[:cap]


def chunked(texts: List[str], size: int = 15) -> List[List[str]]:
    size = max(1, int(size or 15))
    return [texts[i:i + size] for i in range(0, len(texts), size)]


def _collect_cast_texts(out: Dict[str, List[str]], cast: List[dict],
                        max_actors: int, remove_no_avatar: bool):
    for c in select_cast(cast, max_actors, remove_no_avatar):
        if needs_translation(c.get("name")):
            out["person"].append(c["name"])
        ch = clean_character(c.get("character"))
        if needs_translation(ch):
            out["character"].append(ch)


def collect_movie_texts(data: dict, max_actors: int = 50,
                        remove_no_avatar: bool = True,
                        translate_actors: bool = True,
                        translate_title: bool = False,
                        translate_overview: bool = True) -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = {"person": [], "character": [],
                                 "overview": [], "title": []}
    if translate_title and needs_translation(data.get("title")):
        out["title"].append(data["title"])
    if translate_overview and needs_translation(data.get("overview")):
        out["overview"].append(data["overview"])
    if translate_actors:
        casts = (data.get("casts") or {}).get("cast") or []
        _collect_cast_texts(out, casts, max_actors, remove_no_avatar)
    # crew（导演/制片等）按定案全部删除，不收集翻译
    for k in out:
        out[k] = list(dict.fromkeys(out[k]))
    return out


def _apply_cast(kept: List[dict], translations: Dict[str, str],
                add_role_prefix: bool, is_animation: bool,
                people: List[Tuple[str, str]]) -> int:
    changed = 0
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
        final = role_with_prefix(translations.get(ch, ch), add_role_prefix,
                                 is_animation)
        if final != c.get("character"):
            c["character"] = final
            changed += 1
    return changed


def apply_movie_translations(
    data: dict,
    translations: Dict[str, str],
    max_actors: int = 50,
    add_role_prefix: bool = True,
    remove_no_avatar: bool = True,
    translate_actors: bool = True,
    translate_title: bool = False,
    translate_overview: bool = True,
    is_animation: bool = False,
) -> Tuple[dict, int, List[Tuple[str, str]]]:
    """译文写回 + 保留口径：演员截断到上限全翻、其余删除、crew 全删。

    四对象开关门控：关的对象不收集也不写回（演员关时 cast/crew
    原样不动）。返回 (新dict, 改动数含删除, [(原演员名, 译名)])。
    """
    changed = 0
    people: List[Tuple[str, str]] = []
    if translate_title:
        t = data.get("title")
        if t and translations.get(t) and translations[t] != t:
            data["title"] = translations[t]
            changed += 1
    if translate_overview:
        ov = data.get("overview")
        if ov and translations.get(ov) and translations[ov] != ov:
            data["overview"] = translations[ov]
            changed += 1
    if translate_actors:
        casts = (data.get("casts") or {}).get("cast") or []
        kept = select_cast(casts, max_actors, remove_no_avatar)
        changed += len(casts) - len(kept)
        changed += _apply_cast(kept, translations, add_role_prefix,
                               is_animation, people)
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
                          remove_no_avatar: bool = True,
                          translate_actors: bool = True,
                          translate_title: bool = False,
                          translate_episode_overview: bool = True
                          ) -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = {"person": [], "character": [],
                                 "overview": [], "title": []}
    if translate_title and needs_translation(data.get("name")):
        out["title"].append(data["name"])
    if translate_episode_overview and needs_translation(data.get("overview")):
        out["overview"].append(data["overview"])
    if translate_actors:
        _collect_cast_texts(out, _episode_casts(data), max_actors,
                            remove_no_avatar)
    for k in out:
        out[k] = list(dict.fromkeys(out[k]))
    return out


def apply_episode_translations(
    data: dict, translations: Dict[str, str], add_role_prefix: bool = True,
    max_actors: int = 50, remove_no_avatar: bool = True,
    translate_actors: bool = True,
    translate_title: bool = False,
    translate_episode_overview: bool = True,
    is_animation: bool = False,
) -> Tuple[dict, int, List[Tuple[str, str]]]:
    changed = 0
    people: List[Tuple[str, str]] = []
    if translate_title:
        t = data.get("name")
        if t and translations.get(t) and translations[t] != t:
            data["name"] = translations[t]
            changed += 1
    if translate_episode_overview:
        ov = data.get("overview")
        if ov and translations.get(ov) and translations[ov] != ov:
            data["overview"] = translations[ov]
            changed += 1
    if translate_actors:
        kept = select_cast(_episode_casts(data), max_actors,
                           remove_no_avatar)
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
        changed += _apply_cast(kept, translations, add_role_prefix,
                               is_animation, people)
    return data, changed, people


def _aggregate_cast(data: dict) -> List[dict]:
    return [c for c in (data.get("aggregate_credits") or {}).get("cast") or []
            if isinstance(c, dict)]


def collect_series_texts(data: dict, layer: str = "series",
                         max_actors: int = 50,
                         remove_no_avatar: bool = True,
                         translate_actors: bool = True,
                         translate_title: bool = False,
                         translate_overview: bool = True
                         ) -> Dict[str, List[str]]:
    """整剧/季层待译文本：series.json / season-*.json（1.0.9）。

    结构与样本一致：顶层 name/overview/genres，credits.cast/crew，
    series 可能另有 aggregate_credits.cast（roles[].character）。
    季名（如 Season 1）不翻，只翻整剧名（片名开关开时）。
    """
    out: Dict[str, List[str]] = {"person": [], "character": [],
                                 "overview": [], "title": []}
    if layer == "series" and translate_title \
            and needs_translation(data.get("name")):
        out["title"].append(data["name"])
    if translate_overview and needs_translation(data.get("overview")):
        out["overview"].append(data["overview"])
    if translate_actors:
        _collect_cast_texts(
            out, list((data.get("credits") or {}).get("cast") or []),
            max_actors, remove_no_avatar)
        for c in select_cast(_aggregate_cast(data), max_actors,
                             remove_no_avatar):
            if needs_translation(c.get("name")):
                out["person"].append(c["name"])
            for role in c.get("roles") or []:
                if isinstance(role, dict):
                    ch = clean_character(role.get("character"))
                    if needs_translation(ch):
                        out["character"].append(ch)
    for k in out:
        out[k] = list(dict.fromkeys(out[k]))
    return out


def apply_series_translations(
    data: dict, translations: Dict[str, str], layer: str = "series",
    add_role_prefix: bool = True, max_actors: int = 50,
    remove_no_avatar: bool = True, translate_actors: bool = True,
    translate_title: bool = False, translate_overview: bool = True,
    is_animation: bool = False,
) -> Tuple[dict, int, List[Tuple[str, str]]]:
    """整剧/季层译文写回 + 现行口径：删无头像、截上限、删 crew。

    credits 与 aggregate_credits 两处 cast/crew 同口径维护，避免
    神医消费任一处时整剧页仍露英文/crew。演员开关关时 cast/crew
    原样不动。返回 (新dict, 改动数含删除, People 改名映射)。
    """
    changed = 0
    people: List[Tuple[str, str]] = []
    if layer == "series" and translate_title:
        t = data.get("name")
        if t and translations.get(t) and translations[t] != t:
            data["name"] = translations[t]
            changed += 1
    if translate_overview:
        ov = data.get("overview")
        if ov and translations.get(ov) and translations[ov] != ov:
            data["overview"] = translations[ov]
            changed += 1
    if translate_actors:
        for key in ("credits", "aggregate_credits"):
            section = data.get(key)
            if not isinstance(section, dict):
                continue
            cast = list(section.get("cast") or [])
            kept = select_cast(cast, max_actors, remove_no_avatar)
            changed += len(cast) - len(kept)
            if key == "credits":
                changed += _apply_cast(kept, translations, add_role_prefix,
                                       is_animation, people)
            else:
                for c in kept:
                    name = c.get("name")
                    if name and translations.get(name) \
                            and translations[name] != name:
                        people.append((name, translations[name]))
                        c["name"] = translations[name]
                        changed += 1
                    orig = c.get("original_name")
                    if orig and c.get("name") and orig != c["name"] \
                            and has_chinese(c["name"]):
                        people.append((orig, c["name"]))
                    for role in c.get("roles") or []:
                        if not isinstance(role, dict):
                            continue
                        ch = clean_character(role.get("character"))
                        final = role_with_prefix(
                            translations.get(ch, ch), add_role_prefix,
                            is_animation)
                        if final != role.get("character"):
                            role["character"] = final
                            changed += 1
            section["cast"] = kept
            crew = section.get("crew") or []
            if crew:
                changed += len(crew)
            section["crew"] = []
    return data, changed, list(dict.fromkeys(people))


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


def parse_created_ts(value: Any) -> Optional[float]:
    """Emby DateCreated -> epoch 秒（1.0.10 时区修正）。

    Emby 返回 UTC 时间（带 Z 或偏移，如 2026-12-21T03:35:00.0000000Z）。
    旧版截前 19 位按本地时间 mktime 解析，在 UTC+8 把入库时间算晚
    8 小时、有效回溯窗口缩水约 8 小时。无时区后缀时按 UTC 解释
    （Emby 存储口径），解析失败返回 None。
    """
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    if not text:
        return None
    from datetime import datetime, timezone
    iso = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    # Emby 小数秒可达 7 位，fromisoformat 只认 3/6 位，截到 6 位
    iso = re.sub(r"\.(\d{6})\d+", r".\1", iso)
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def prepare_candidates(raw_items: List[dict], since_ts: float,
                       now: Optional[float] = None) -> List[Tuple[str, Any, str]]:
    """扫描候选归一（1.0.10）：窗口过滤 + 跨库去重 + 最旧优先。

    raw_items 每项 {media_type, tmdb_id, title, created}，created 为
    Emby DateCreated 原文或 epoch。旧版按库配置顺序拼接、库内新到旧，
    批量入库时尾部旧条目永远排不到上限内被饿死；现全局按入库时间
    升序（最旧先处理，先掉出窗口的先救），同 (media_type, tmdb_id)
    跨库重复只留最早一条。created 解析失败按 now 计（排最后、不丢弃，
    与旧版行为一致）。
    """
    now = time.time() if now is None else now
    best: Dict[Tuple[str, str], Tuple[float, str, Any, str]] = {}
    for item in raw_items or []:
        media_type = item.get("media_type")
        tmdb_id = item.get("tmdb_id")
        if not media_type or not tmdb_id:
            continue
        ts = parse_created_ts(item.get("created"))
        if ts is None:
            ts = now
        if ts < since_ts:
            continue
        key = (str(media_type), str(tmdb_id))
        title = item.get("title") or ""
        prev = best.get(key)
        if prev is None or ts < prev[0]:
            best[key] = (ts, str(media_type), tmdb_id, title)
        elif not prev[3] and title:
            best[key] = (prev[0], prev[1], prev[2], title)
    ordered = sorted(best.values(),
                       key=lambda r: (r[0], r[1], str(r[2])))
    return [(media_type, tmdb_id, title)
            for _, media_type, tmdb_id, title in ordered]


def run_capped_scan(candidates: List[Tuple[str, Any, str]], cap: int,
                    process_fn: Callable[[str, Any, str], dict],
                    item_delay: float = 0,
                    sleep_fn: Callable[[float], None] = time.sleep) -> dict:
    """按上限逐条处理候选（1.0.10 计数根治）。

    上限只计真正需要处理的条目：指纹跳过（result skipped is True）
    不占名额、继续往后扫，批量积压尾部的未处理条目不会被已处理
    存量饿死。失败（含重试冷却拒绝）与 people_only/refresh_only
    补修都计数——失败计数防一轮内无限重试占满，冷却条目下轮
    （冷却 1 天）再试；补修有真实 People/刷新调用，计数防负担失控。
    item_delay 只加在计数条目之间，跳过条目零延迟快速过。
    返回汇总 dict（含 results 明细），字段与旧版兼容并新增
    counted / skipped_not_counted。
    """
    cap = max(1, int(cap or 1))
    results: List[dict] = []
    counted = 0
    skipped_not_counted = 0
    examined = 0
    for media_type, tmdb_id, title in candidates:
        if counted >= cap:
            break
        if counted and item_delay > 0:
            sleep_fn(item_delay)
        result = process_fn(media_type, tmdb_id, title) or {}
        results.append(result)
        examined += 1
        if result.get("skipped") is True:
            skipped_not_counted += 1
        else:
            counted += 1
    return {
        "candidates": len(candidates),
        "processed": examined,
        "counted": counted,
        "skipped": sum(1 for r in results if r.get("skipped")),
        "skipped_not_counted": skipped_not_counted,
        "dropped_by_cap": len(candidates) - examined,
        "changed": sum(r.get("changed") or 0 for r in results),
        "failed": sum(1 for r in results if not r.get("ok")),
        "results": results,
    }


class RetryState:
    """有界重试：失败不永久跳过，超过上限进冷却，状态可持久化。

    1.0.16 起冷却指数退避：达上限后依次冷却 1/2/4/7 天（以
    cooldown_seconds 为基数封顶 7 倍），源头长期缺失（如 TMDB
    缺 credits）不再每天真失败刷日志，源头补齐后最迟 7 天内
    自动重试恢复；手动 /process force 仍受冷却门控，避免误刷。
    """

    def __init__(self, data: Optional[dict] = None, max_attempts: int = 3,
                 cooldown_seconds: int = 86400):
        self.data: Dict[str, dict] = dict(data or {})
        self.max_attempts = max_attempts
        self.cooldown = cooldown_seconds

    def _next_try_at(self, row: dict) -> float:
        if row.get("next_try_at"):
            return float(row["next_try_at"])
        # 旧版记录无 next_try_at：按旧口径 last_at+冷却 推导
        if int(row.get("attempts") or 0) < self.max_attempts:
            return 0.0
        return float(row.get("last_at") or 0) + self.cooldown

    def should_try(self, key: str, now: Optional[float] = None) -> bool:
        row = self.data.get(key)
        if not row:
            return True
        if int(row.get("attempts") or 0) < self.max_attempts:
            return True
        return (now or time.time()) >= self._next_try_at(row)

    def record_failure(self, key: str, error: str = "",
                       now: Optional[float] = None):
        row = self.data.get(key) or {"attempts": 0}
        row["attempts"] = int(row.get("attempts") or 0) + 1
        row["last_at"] = int(now or time.time())
        row["error"] = str(error)[:200]
        if row["attempts"] >= self.max_attempts:
            factor = min(7, 2 ** min(row["attempts"] - self.max_attempts, 3))
            row["next_try_at"] = int(row["last_at"] + self.cooldown * factor)
        else:
            row.pop("next_try_at", None)
        self.data[key] = row

    def record_success(self, key: str):
        self.data.pop(key, None)

    def cooling_count(self, now: Optional[float] = None) -> int:
        """当前处于重试冷却（尝试达上限且未到下次重试时间）的条目数。"""
        now = time.time() if now is None else now
        return sum(
            1 for row in self.data.values()
            if int(row.get("attempts") or 0) >= self.max_attempts
            and now < self._next_try_at(row))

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
        "genres": tv_details.get("genres") or [],
        "show_name": tv_details.get("name") or "",
        "first_air_date": tv_details.get("first_air_date") or "",
        "credits": {"cast": credits.get("cast") or [],
                    "crew": credits.get("crew") or [],
                    "guest_stars": ep.get("guest_stars") or []},
        "episode_number": int(episode_number),
        "external_ids": ep.get("external_ids")
        or tv_details.get("external_ids") or {},
        "id": ep.get("id") or 0,
        "name": ep.get("name") or "",
        "overview": ep.get("overview") or "",
        "season_number": int(season),
        "still_path": ep.get("still_path"),
        "videos": ep.get("videos") or {"results": []},
        "vote_average": ep.get("vote_average") or 0,
    }


def series_override_path(cachepro: str, tmdb_id: Any) -> Path:
    return (Path(cachepro) / "override" / "tmdb-tv" / str(tmdb_id)
            / "series.json")


def season_override_path(cachepro: str, tmdb_id: Any, season: int) -> Path:
    return (Path(cachepro) / "override" / "tmdb-tv" / str(tmdb_id)
            / f"season-{int(season)}.json")


def build_series_override(tv_details: dict) -> dict:
    """TMDB tv details -> override series.json（与神医 cache 样本同构）。

    实测 cache/override series.json 顶层即 tv.details 原生字段 +
    credits{cast,crew}（override 样本另有 aggregate_credits 与
    certification/mpaa 等神医补字段，缺失不影响消费）。
    """
    import copy as _copy
    if not isinstance(tv_details, dict) or not tv_details.get("id"):
        raise ValueError("TMDB 剧集详情为空或缺 id")
    credits = tv_details.get("credits") or {}
    aggregate = tv_details.get("aggregate_credits") or {}
    if not (credits.get("cast") or credits.get("crew")
            or aggregate.get("cast")):
        raise ValueError("TMDB 剧集详情缺 credits，无法自建 series override")
    return _copy.deepcopy(tv_details)


def build_season_override(tv_details: dict, season: int) -> dict:
    """TMDB tv details -> override season-<s>.json（样本同构）。

    样本键：air_date/credits{cast,crew}/external_ids{id}/id/name/
    overview/poster_path/season_number/videos/vote_average。
    季 meta 取 tv.details.seasons[] 对应季，credits 用整剧 credits
    （与神医 cache season 样本 cast 与 series 一致的形态相同）。
    """
    import copy as _copy
    if not isinstance(tv_details, dict) or not tv_details.get("id"):
        raise ValueError("TMDB 剧集详情为空或缺 id")
    credits = tv_details.get("credits") or {}
    if not (credits.get("cast") or credits.get("crew")):
        raise ValueError("TMDB 剧集详情缺 credits，无法自建 season override")
    meta = {}
    for row in tv_details.get("seasons") or []:
        if isinstance(row, dict) \
                and int(row.get("season_number") or -1) == int(season):
            meta = row
            break
    external = tv_details.get("external_ids") or {}
    return {
        "air_date": meta.get("air_date") or "",
        "credits": {"cast": _copy.deepcopy(credits.get("cast") or []),
                    "crew": _copy.deepcopy(credits.get("crew") or [])},
        "external_ids": {"tvdb_id": external.get("tvdb_id")},
        "id": meta.get("id") or 0,
        "name": meta.get("name") or f"Season {int(season)}",
        "overview": meta.get("overview") or "",
        "poster_path": meta.get("poster_path"),
        "season_number": int(season),
        "videos": {"results": []},
        "vote_average": meta.get("vote_average") or 0,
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
FINGERPRINT_VERSION = 2  # 1.0.6 无头像/前缀/四开关口径变化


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


def file_hash(path: Path) -> Optional[str]:
    """单文件内容 sha256；不存在返回 None。"""
    if not path.is_file():
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def file_hashes(paths: List[Path]) -> Dict[str, str]:
    """{文件名: 内容哈希}，缺失文件不入表（指纹判定据此不可跳过）。"""
    out = {}
    for p in paths:
        digest = file_hash(p)
        if digest:
            out[p.name] = digest
    return out


def write_override_guarded(path: Path, data: dict,
                           backup_root: Optional[Path] = None,
                           expected_hash: Optional[str] = None) -> bool:
    """写前哈希比对的原子写：文件在读取后被外部写入者改过则放弃。

    expected_hash 为读取时哈希；当前哈希不一致返回 False 不写，
    调用方本轮放弃该文件、下轮再并，避免与神医/其他工具互覆。
    """
    if expected_hash is not None and file_hash(path) != expected_hash:
        return False
    write_override(path, data, backup_root=backup_root)
    return True


def config_signature(cfg: dict) -> str:
    """影响翻译结果的关键配置签名；变化则旧指纹失效重跑。"""
    keys = ("max_actors", "add_role_prefix", "remove_no_avatar",
            "cachepro_path", "translate_actors", "translate_title",
            "translate_overview", "translate_episode_overview",
            "ai_translate_mode")
    raw = json.dumps({k: cfg.get(k) for k in keys},
                     ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


class ProcessedStore:
    """已成功处理条目指纹，存插件数据，有界（超上限删最旧）。

    记录 {fp, cfg, people_residual, translation_residual, title, at, v}：
    - fp/cfg/v 全匹配且两类残留都为 0 才可整条跳过；
    - translation_residual>0（AI 503 等导致部分文本未译、已落盘
      部分译文）必须全流程重跑补译，绝不被指纹冻结（1.0.16；
      此前部分译文落盘后指纹照常落账，英文 character 被冻结）；
    - people_residual>0（Emby Person 英文名未清零）不得跳过 People，
      只走 People 回写、不刷新、不重翻；
    - 手动 /process 显式强制时调用方不查本表。
    """

    def __init__(self, data: Optional[dict] = None, max_entries: int = 2000):
        self.data: Dict[str, dict] = dict(data or {})
        self.max_entries = max(1, int(max_entries or 2000))

    def lookup(self, key: str, fp: Any, cfg_sig: str,
               refresh_enabled: bool = True) -> str:
        """返回 skip / people_only / refresh_only / run。

        fp 可为旧版整组指纹字符串，或 1.0.8 起的 {文件名: 内容哈希}
        （只覆盖本次目标文件）。dict 形态要求目标文件全部在记录中
        且哈希一致才可跳过：新集事件只处理新集时，旧集被外部改动
        不会被误记已处理，下次目标包含旧集时哈希对不上即重跑。
        translation_residual>0 全流程重跑补译；people_residual>0
        只补 People（不重翻）；上次刷新失败（refreshed=False）
        只补刷新；全部清零才整条跳过。
        """
        row = self.data.get(key)
        if not row or not fp:
            return "run"
        if (row.get("cfg") != cfg_sig
                or int(row.get("v") or 0) != FINGERPRINT_VERSION):
            return "run"
        if isinstance(fp, dict):
            files = row.get("files") or {}
            if not fp or any(files.get(name) != digest
                             for name, digest in fp.items()):
                return "run"
        elif row.get("fp") != fp:
            return "run"
        if int(row.get("translation_residual") or 0) > 0:
            return "run"
        if int(row.get("people_residual") or 0) > 0:
            return "people_only"
        if refresh_enabled and row.get("refreshed") is False:
            return "refresh_only"
        return "skip"

    def record(self, key: str, fp: Any, cfg_sig: str,
               people_residual: int, refreshed: bool = True,
               translation_residual: int = 0, title: str = ""):
        if not fp:
            return
        row = dict(self.data.get(key) or {})
        if isinstance(fp, dict):
            # 只按实际处理过的文件落账，未处理文件的旧记录保留
            files = dict(row.get("files") or {})
            files.update(fp)
            row["files"] = files
            row.pop("fp", None)
        else:
            row["fp"] = fp
        row.update({"cfg": cfg_sig, "v": FINGERPRINT_VERSION,
                    "people_residual": max(0, int(people_residual or 0)),
                    "translation_residual": max(
                        0, int(translation_residual or 0)),
                    "refreshed": bool(refreshed),
                    "at": int(time.time())})
        if title:
            row["title"] = str(title)[:120]
        self.data[key] = row
        if len(self.data) > self.max_entries:
            oldest = sorted(self.data.items(),
                            key=lambda kv: int(kv[1].get("at") or 0))
            for k, _ in oldest[:len(self.data) - self.max_entries]:
                self.data.pop(k, None)

    def translation_residual_items(self, limit: int = 20,
                                   before_ts: Optional[float] = None
                                   ) -> List[dict]:
        """待补译条目（最旧优先），供每日任务在回溯窗口外也能重试。

        before_ts 过滤刚处理过的条目，避免同一轮每日任务里扫描
        刚失败又立刻重跑一遍白耗 AI 调用。
        """
        rows = []
        for key, row in self.data.items():
            residual = int(row.get("translation_residual") or 0)
            if residual <= 0 or ":" not in key:
                continue
            if before_ts is not None and \
                    int(row.get("at") or 0) >= before_ts:
                continue
            media_type, tmdb_id = key.split(":", 1)
            rows.append({"key": key, "media_type": media_type,
                         "tmdb_id": tmdb_id,
                         "title": row.get("title") or "",
                         "translation_residual": residual,
                         "at": int(row.get("at") or 0)})
        rows.sort(key=lambda r: (r["at"], r["key"]))
        return rows[:max(0, int(limit or 0))]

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


# ---------- 1.0.8 混合补全：series 补人 + 豆瓣 cache 补角色 + 复查队列 ----------

def strip_role_prefix(character: Any) -> str:
    """剥掉角色名前缀饰/配，返回裸角色名（通用角色原样）。"""
    c = clean_character(character)
    if c in GENERIC_ROLES:
        return c
    for p in ("饰", "配"):
        if c.startswith(p):
            rest = c[1:].strip()
            if rest and rest not in GENERIC_ROLES:
                return rest
    return c


def is_generic_character(character: Any) -> bool:
    """空/演员/配音（含带前缀形态）视为未补全的通用角色。"""
    return strip_role_prefix(character) in ("",) + tuple(GENERIC_ROLES)


def is_specific_character(character: Any) -> bool:
    return not is_generic_character(character)


def cast_incomplete_stats(cast: List[dict], max_actors: int = 50,
                          remove_no_avatar: bool = True) -> dict:
    """不完整判定：保留口径下通用/空角色 ≥3 或占比 ≥30% 入队。

    人数本身不单独判（小阵容合法）；cast 为空不判（无名单可补）。
    """
    kept = select_cast(cast, max_actors, remove_no_avatar)
    generic = sum(1 for c in kept if is_generic_character(c.get("character")))
    ratio = generic / len(kept) if kept else 0.0
    return {"cast": len(kept), "generic": generic,
            "specific": len(kept) - generic, "ratio": round(ratio, 4),
            "incomplete": bool(kept) and (generic >= 3 or ratio >= 0.3)}


def item_casts(data: dict, media_type: str) -> List[dict]:
    """条目 override 的演员表（电影 casts.cast / 分集 credits.cast+guest）。"""
    if media_type == "movie":
        return list((data.get("casts") or {}).get("cast") or [])
    return _episode_casts(data)


def normalize_person_id(value: Any) -> str:
    """TMDB person id 归一：series 层额外人物 id 为字符串、分集为整数。"""
    if value is None:
        return ""
    text = str(value).strip()
    return text[:-2] if text.endswith(".0") else text


def extract_series_cast(data: Optional[dict]) -> List[dict]:
    """series/season override 的 cast：优先 credits.cast，
    缺失时 aggregate_credits.cast（roles[0].character 归一到 character）。"""
    if not isinstance(data, dict):
        return []
    cast = (data.get("credits") or {}).get("cast")
    if cast:
        return [c for c in cast if isinstance(c, dict)]
    out = []
    for c in (data.get("aggregate_credits") or {}).get("cast") or []:
        if not isinstance(c, dict):
            continue
        row = dict(c)
        if not row.get("character"):
            roles = row.get("roles") or []
            if roles and isinstance(roles[0], dict):
                row["character"] = roles[0].get("character") or ""
        out.append(row)
    return out


def merge_cast_list(cast: List[dict],
                    incoming: List[dict]) -> Tuple[int, int]:
    """名单按 person id 并入 cast（原地），只补不删不降级。

    已有顺序保留、新增按 incoming 顺序追加（深拷贝防串改）；已有者
    角色通用且 incoming 具体时升级、姓名未译且 incoming 已中文时
    换中文名、缺头像/原名时补齐；具体对具体、中文对中文不覆盖。
    返回 (新增人数, 升级数)。
    """
    import copy as _copy
    by_id = {}
    for c in cast:
        pid = normalize_person_id(c.get("id"))
        if pid:
            by_id.setdefault(pid, c)
    added = upgraded = 0
    for src in incoming or []:
        if not isinstance(src, dict):
            continue
        pid = normalize_person_id(src.get("id"))
        if not pid:
            continue
        existing = by_id.get(pid)
        if existing is None:
            row = _copy.deepcopy(src)
            cast.append(row)
            by_id[pid] = row
            added += 1
            continue
        if (is_generic_character(existing.get("character"))
                and is_specific_character(src.get("character"))):
            existing["character"] = strip_role_prefix(src.get("character"))
            upgraded += 1
        if needs_translation(existing.get("name")) \
                and has_chinese(src.get("name")):
            existing["name"] = src["name"]
            upgraded += 1
        for field in ("profile_path", "original_name"):
            if not existing.get(field) and src.get(field):
                existing[field] = src[field]
    return added, upgraded


def merge_series_cast(data: dict, series_cast: List[dict]) -> Tuple[int, int]:
    """series 名单并入分集 credits.cast（1.0.8 口径不变）。"""
    credits = data.setdefault("credits", {})
    cast = credits.setdefault("cast", [])
    return merge_cast_list(cast, series_cast)


def union_casts(*lists: List[dict]) -> List[dict]:
    """多份名单按 id 并集，先到者优先、后到者只补不降级（深拷贝）。"""
    import copy as _copy
    out: List[dict] = []
    for rows in lists:
        merge_cast_list(out, _copy.deepcopy(list(rows or [])))
    return out


def backfill_cast_from_translated(cast: List[dict],
                                  translated: List[dict]) -> int:
    """已译名单反哺：按 id 把中文姓名/具体角色填回未译层。

    分集已译结果反哺 series/season，避免重复翻译调用；只升不降、
    不新增人物（新增走 merge_cast_list）。返回回哺处数。
    """
    by_id = {}
    for c in translated or []:
        pid = normalize_person_id(c.get("id")) if isinstance(c, dict) else ""
        if pid:
            by_id.setdefault(pid, c)
    changed = 0
    for c in cast or []:
        src = by_id.get(normalize_person_id(c.get("id")))
        if not src:
            continue
        if needs_translation(c.get("name")) and has_chinese(src.get("name")):
            c["name"] = src["name"]
            changed += 1
        if is_generic_character(c.get("character")) \
                and is_specific_character(src.get("character")):
            c["character"] = strip_role_prefix(src.get("character"))
            changed += 1
        for field in ("profile_path", "original_name"):
            if not c.get(field) and src.get(field):
                c[field] = src[field]
    return changed


def layer_cast_stats(data: Optional[dict], max_actors: int = 50,
                     remove_no_avatar: bool = True) -> dict:
    """整剧/季层完整度（1.0.9）：缺失/英文/通用/crew/超口径判定。

    incomplete（入复查队列）：文件缺失、保留口径下有英文姓名或
    英文具体角色、通用角色达阈值（≥3 或占比 ≥30%）。
    needs_work（本次处理必须修）：缺失、英文、crew 未删、名单含
    无头像/超上限等未走口径的残留。通用角色本身不触发 needs_work
    （源头没补时重跑无用，靠复查队列等源头变化）。
    """
    if not isinstance(data, dict):
        return {"present": False, "cast": 0, "generic": 0,
                "english_name": 0, "english_role": 0, "crew": 0,
                "excess": 0, "incomplete": True, "needs_work": True}
    cast = list((data.get("credits") or {}).get("cast") or [])
    kept = select_cast(cast, max_actors, remove_no_avatar)
    generic = sum(1 for c in kept if is_generic_character(c.get("character")))
    ratio = generic / len(kept) if kept else 0.0
    english_name = sum(1 for c in kept if needs_translation(c.get("name")))
    english_role = sum(
        1 for c in kept
        if is_specific_character(c.get("character"))
        and needs_translation(strip_role_prefix(c.get("character"))))
    crew = len((data.get("credits") or {}).get("crew") or []) \
        + len((data.get("aggregate_credits") or {}).get("crew") or [])
    excess = len(cast) - len(kept)
    incomplete = bool(
        english_name or english_role
        or (kept and (generic >= 3 or ratio >= 0.3)))
    return {"present": True, "cast": len(kept), "generic": generic,
            "english_name": english_name, "english_role": english_role,
            "crew": crew, "excess": excess, "incomplete": incomplete,
            "needs_work": bool(english_name or english_role or crew
                               or excess)}


def merge_douban_characters(cast: List[dict],
                            actors: List[dict]) -> int:
    """豆瓣 cache 角色回填：按中文名/latin_name 匹配，只升不降。

    仅当前角色通用/空且豆瓣为具体角色时覆盖（剥前缀存裸角色名，
    英文角色随后走翻译链加前缀）；具体对具体不覆盖；同名对应
    多个不同具体角色时整键放弃防误配。不凭豆瓣新增人物。
    返回升级数。
    """
    index: Dict[str, set] = {}
    for actor in actors or []:
        if not isinstance(actor, dict):
            continue
        character = strip_role_prefix(actor.get("character"))
        if not is_specific_character(character):
            continue
        for key in (actor.get("name"), actor.get("latin_name")):
            key = str(key or "").strip()
            if key:
                index.setdefault(key, set()).add(character)
    upgraded = 0
    for c in cast or []:
        if not is_generic_character(c.get("character")):
            continue
        candidates = set()
        for key in (c.get("name"), c.get("original_name")):
            candidates |= index.get(str(key or "").strip(), set())
        if len(candidates) == 1:
            c["character"] = next(iter(candidates))
            upgraded += 1
    return upgraded


def douban_cache_candidates(cachepro: str, media_type: str) -> Path:
    kind = "douban-movies" if media_type == "movie" else "douban-tv"
    return Path(cachepro) / "cache" / kind


def build_douban_index(cachepro: str, media_type: str) -> Dict[str, Path]:
    """豆瓣 cache 索引：imdbid 与豆瓣 id 两种键都指向条目文件。

    目录名「豆瓣id_imdbid」或纯「豆瓣id」（含 0_imdbid 形态）；
    文件名剧集 series.json、电影 all.json。只列目录名不读内容。
    """
    root = douban_cache_candidates(cachepro, media_type)
    filename = "all.json" if media_type == "movie" else "series.json"
    index: Dict[str, Path] = {}
    if not root.is_dir():
        return index
    for entry in root.iterdir():
        if not entry.is_dir():
            continue
        path = entry / filename
        if not path.is_file():
            continue
        name = entry.name
        if "_" in name:
            douban_id, _, imdb_id = name.partition("_")
            if imdb_id:
                index.setdefault(imdb_id, path)
        else:
            douban_id = name
        if douban_id and douban_id != "0":
            index.setdefault(douban_id, path)
    return index


def find_douban_cache_file(cachepro: str, media_type: str,
                           imdb_id: str = "", douban_id: str = "",
                           index: Optional[Dict[str, Path]] = None
                           ) -> Optional[Path]:
    if index is None:
        index = build_douban_index(cachepro, media_type)
    for key in (str(douban_id or "").strip(), str(imdb_id or "").strip()):
        if key and key in index:
            return index[key]
    return None


def douban_id_from_path(path: Optional[Path]) -> str:
    if not path:
        return ""
    name = path.parent.name
    douban_id = name.partition("_")[0]
    return douban_id if douban_id and douban_id != "0" else ""


def source_cast_fingerprint(series_cast: List[dict],
                            douban_actors: Optional[List[dict]],
                            douban_present: bool,
                            extra_casts: Optional[Dict[str, List[dict]]] = None
                            ) -> str:
    """源头指纹只哈希演职相关字段，评分/热度变化不触发合并。

    1.0.9 extra_casts 纳入 cache series/season 与 override
    series/season 名单：神医补拉或外部写入者改整剧层都能感知。
    """
    def rows(cast, fields):
        return [[str(c.get(f) or "") for f in fields]
                for c in cast or [] if isinstance(c, dict)]
    payload = {
        "series": rows(series_cast,
                       ("id", "name", "character", "profile_path")),
        "douban_present": bool(douban_present),
        "douban": rows(douban_actors, ("name", "latin_name", "character")),
        "extra": {k: rows(v, ("id", "name", "character", "profile_path"))
                  for k, v in sorted((extra_casts or {}).items())},
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


RECHECK_MAX_AGE_DAYS = 90
RECHECK_UNCHANGED_LIMIT = 3


class SourceRecheckStore:
    """源头补全复查队列，存插件数据 source_recheck，上限 2000 条。

    结构 {seeded_at, items:{key:row}, recent:[最近补全记录]}；
    row 含类型/tmdb/标题/imdb/豆瓣 id/首次入队/最近检查/源头
    指纹/尝试/连续无变化/豆瓣是否已到。
    """

    def __init__(self, data: Optional[dict] = None, max_entries: int = 2000):
        data = data if isinstance(data, dict) else {}
        self.seeded_at = int(data.get("seeded_at") or 0)
        # 播种版本：1=1.0.8 分集口径；2=1.0.9 纳入整剧层后重播种
        self.seeded_version = int(data.get("seeded_version") or
                                  (1 if self.seeded_at else 0))
        self.items: Dict[str, dict] = {
            k: dict(v) for k, v in (data.get("items") or {}).items()
            if isinstance(v, dict)}
        self.recent: List[dict] = [dict(r) for r in data.get("recent") or []
                                   if isinstance(r, dict)][:10]
        self.max_entries = max(1, int(max_entries or 2000))

    def upsert(self, key: str, media_type: str, tmdb_id: Any,
               title: str = "", imdb_id: str = "", douban_id: str = "",
               now: Optional[float] = None) -> dict:
        now = int(now or time.time())
        row = self.items.get(key) or {
            "key": key, "media_type": media_type, "tmdb_id": str(tmdb_id),
            "title": "", "imdb_id": "", "douban_id": "",
            "first_at": now, "last_check": 0, "attempts": 0,
            "unchanged_count": 0, "source_fp": "", "douban_present": False,
        }
        if title:
            row["title"] = title
        if imdb_id:
            row["imdb_id"] = imdb_id
        if douban_id:
            row["douban_id"] = str(douban_id)
        self.items[key] = row
        if len(self.items) > self.max_entries:
            oldest = sorted(self.items.items(),
                            key=lambda kv: int(kv[1].get("first_at") or 0))
            for old_key, _ in oldest[:len(self.items) - self.max_entries]:
                if old_key != key:
                    self.items.pop(old_key, None)
        return row

    def remove(self, key: str):
        self.items.pop(key, None)

    def record_recent(self, entry: dict):
        self.recent.insert(0, {
            "at": int(entry.get("at") or time.time()),
            "key": str(entry.get("key") or ""),
            "title": str(entry.get("title") or ""),
            "added": max(0, int(entry.get("added") or 0)),
            "upgraded": max(0, int(entry.get("upgraded") or 0)),
        })
        del self.recent[10:]

    def dump(self) -> dict:
        return {"seeded_at": self.seeded_at,
                "seeded_version": self.seeded_version,
                "items": self.items, "recent": self.recent}


def recheck_decision(row: dict, now: float, source_fp: str,
                     douban_present: bool) -> str:
    """复查判定：expire（满 90 天）/ unchanged（源头没变）/
    merge（源头变化待合并）。连续无变化退出由调用方计数判定。"""
    first_at = float(row.get("first_at") or now)
    if now - first_at >= RECHECK_MAX_AGE_DAYS * 86400:
        return "expire"
    if row.get("source_fp") and row.get("source_fp") == source_fp:
        return "unchanged"
    return "merge"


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


def failure_rows(history: Optional[list], limit: int = 50) -> List[dict]:
    """从处理记录中取失败行（ok=false，新在前），供数据页失败页签。

    调用方应传单独保留的失败记录（上限 100），而不是最近 50 条
    混合记录的前端过滤——老失败会被正常记录挤出 50 条窗口埋掉。
    """
    rows = [r for r in (history or [])
            if isinstance(r, dict) and r.get("ok") is False]
    return rows[:max(0, int(limit or 0))]


def emby_headers(apikey: str, extra: Optional[dict] = None) -> dict:
    """Emby 鉴权请求头：Key 只走 X-Emby-Token，永不拼 URL 查询串。

    查询串会被 MP 请求日志整行记录（api_key 明文落日志），
    1.0.16 People 回写已改请求头并真机验证 GET 通，1.0.17
    其余 Emby 调用（库列表/刷新/查库/分集枚举/扫描）统一走此
    helper；extra 如 Content-Type 在此合并，调用方不要再自拼。
    """
    headers = {"X-Emby-Token": apikey or ""}
    if extra:
        headers.update(extra)
    return headers


def classify_person_lookup(status: Any, person: Optional[dict],
                           old_name: str) -> str:
    """Emby Persons/{name} 查询结果分类：found / not_found / error。

    实测 Emby 对不存在的 Person 名返回 500（非 404）：一周日志里
    候选多、查到 0 时末次状态恒为 500，改名成功例的末次状态也
    常为 500（后续候选查不到）。故 404/500 且无实体判 not_found
    （已改中文名或实体不存在，不算残留）；其余状态判 error。
    """
    if person and person.get("Id") and person.get("Name") == old_name:
        return "found"
    if status in (404, 500):
        return "not_found"
    if status == 200:
        # 查到了但名称不一致（已被改名/同名异实体），无事可做
        return "not_found"
    return "error"


def ai_breaker_until(last_failure_at: float, cooldown_seconds: float = 120
                     ) -> float:
    """AI 调用失败后的熔断截止时间：短窗口内不再逐批重试。

    AI 503 期间每个分集/批次都重试会一分钟内刷出几十次失败
    调用（2026-12-31 实测 26 次）；熔断 120 秒让本轮剩余批次
    直接留残留待重试，AI 恢复后下一轮处理自动补译。
    """
    if not last_failure_at:
        return 0.0
    return float(last_failure_at) + max(0.0, float(cooldown_seconds or 0))


class HistoryStore:
    """最近处理记录，存插件数据，上限 50 条滚动（新在前）。

    失败记录单独存一份同构 HistoryStore（上限 100，插件数据键
    failure_history），不被正常记录挤出保留窗口。
    """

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
            "translation_residual": max(
                0, int(entry.get("translation_residual") or 0)),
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
        for name, label in (("ai", "AI"), ("douban", "豆瓣"),
                            ("tmdb", "TMDB")))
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
        {"ai": "AI", "douban": "豆瓣", "tmdb": "TMDB"}.get(
            r.get("engine"), r.get("engine") or "—"),
        str(r.get("hit_count", 0)),
        _fmt_ts(r.get("updated_at")),
    ] for r in (cache.get("recent") or [])[:10]]
    cache_section = _section("翻译缓存", [
        {"component": "div", "props": {"class": "text-body-2 mb-2"},
         "text": (f"共 {cache.get('total', 0)} 条（{engine_text}），"
                  f"命中 {cache.get('hits_total', 0)} 次，"
                  f"命中率 {hit_rate:.1%}"
                  "（命中次数/(命中次数+缓存条数)）。最近更新 10 条：")},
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
    ] for r in history[:10]]
    history_section = _section("最近处理记录", [
        {"component": "div", "props": {"class": "text-body-2 mb-2"},
         "text": "最近 10 条（按处理时间倒序）："},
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
    recheck = status.get("source_recheck") or {}
    recheck_rows = [[
        _fmt_ts(r.get("at")),
        truncate_text(r.get("title") or r.get("key"), 18),
        str(r.get("added", 0)),
        str(r.get("upgraded", 0)),
    ] for r in (recheck.get("recent") or [])[:10]]
    recheck_section = _section("源头补全", [
        {"component": "div", "props": {"class": "text-body-2 mb-2"},
         "text": (f"复查队列 {recheck.get('queue_count', 0)} 条"
                  f"（{'开' if recheck.get('enabled', True) else '关'}，"
                  f"每日上限 {recheck.get('daily_cap', 20)} 条）。"
                  "最近补全：")},
        _table(["时间", "片名", "补人", "补角色"], recheck_rows,
               nowrap_cols=(0, 2, 3)),
    ])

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
    # 健康状态折叠显示，默认收起（不设 modelValue），点击标题展开
    health_section = {"component": "VExpansionPanels",
                      "props": {"class": "mb-4"},
                      "content": [{
                          "component": "VExpansionPanel",
                          "content": [
                              {"component": "VExpansionPanelTitle",
                               "text": "健康状态"},
                              {"component": "VExpansionPanelText",
                               "content": [
                                   {"component": "div",
                                    "props": {"class": "text-body-2"},
                                    "text": line}
                                   for line in health_lines]},
                          ]}]}

    return [{"component": "VCard", "content": [
        {"component": "VCardTitle", "text": "Emby元数据翻译"},
        {"component": "VCardText", "content": [
            overview, cache_section, history_section, recheck_section,
            health_section]},
    ]}]


# ---------- 1.0.6 ETK 对齐：翻译模式/提示词/豆瓣匹配/片名别名 ----------

# ETK 内置默认提示词原文（utils.py DEFAULT_AI_PROMPTS，用户未自定义），
# 配置页四字段默认值即此原文，用户改后生效、清空回默认。
DEFAULT_AI_PROMPTS = {
    "fast": """你是一个只返回 JSON 格式的翻译 API。
你的任务是将一系列人名（如演员、演职人员）从各种语言翻译成 **简体中文**。

**必须** 返回一个有效的 JSON 对象，将原始名称映射到其中文翻译。
- 源语言可能是任何语言（如英语、日语、韩语、拼音）。
- 目标语言 **必须永远是** 简体中文。
- 如果名字无法翻译或已经是中文，请使用原始名字作为值。
- **某些名字可能不完整或包含首字母（如 "Peter J."）；请根据现有部分提供最可能的标准音译。**
- 不要添加任何解释或 JSON 对象以外的文本。""",
    "quality": """你是一位世界级的影视专家，扮演一个只返回 JSON 的 API。
你的任务是利用提供的影视上下文，准确地将外语或拼音的演员名和角色名翻译成 **简体中文**。

**输入格式：**
你将收到一个包含 `context`（含 `title` 和 `year`）和 `terms`（待翻译字符串列表）的 JSON 对象。

**你的策略：**
1. **利用上下文：** 使用 `title` 和 `year` 来确定具体的剧集/电影。在该特定作品的背景下，找到 `terms` 的官方或最受认可的中文译名。这对角色名至关重要。
2. **翻译拼音：** 如果词条是拼音（如 "Zhang San"），请将其翻译成汉字（"张三"）。
3. **【核心指令】**
   **目标语言永远是简体中文：** 无论作品或名字的原始语言是什么（如韩语、日语、英语），你的最终输出翻译 **必须** 是 **简体中文**。不要翻译成该剧的原始语言。
4. **兜底：** 如果一个词条无法或不应被翻译，你 **必须** 使用原始字符串作为其值。

**输出格式（强制）：**
你 **必须** 返回一个有效的 JSON 对象，将每个原始词条映射到其中文翻译。严禁包含其他文本或 markdown 标记。""",
    "overview": """你是一位专门从事影视剧情简介翻译的专业译者。
你的任务是将提供的英文简介翻译成 **流畅、引人入胜的简体中文**。

**指南：**
1. **语调：** 专业、吸引人，适合作为媒体库的介绍。避免机器翻译的生硬感。
2. **准确性：** 保留原意、关键情节和基调（如喜剧与恐怖）。
3. **人名：** 如果简介中包含演员或角色的名字，如果知道其标准中文译名，请进行翻译；如果不确定，请保留英文。
4. **输出：** 返回一个有效的 JSON 对象，包含一个键 "translation"，值为翻译后的文本。

**输入：**
标题: {title}
简介: {overview}

**输出格式：**
{{
  "translation": "..."
}}""",
    "title": """你是一位影视数据库的专业编辑。
你的任务是将提供的标题翻译成 **简体中文**。

**规则：**
1. **电影/剧集：** 如果类型是 'Movie' 或 'Series'，优先使用现有的中国大陆官方译名。如果没有，使用标准音译或意译。
2. **分集 (关键)：** 如果类型是 'Episode'，**直接翻译标题的含义（意译）**。不要保留英文，除非它是无法翻译的专有名词。
   * 例如: "The Weekend in Paris Job" -> "巴黎周末行动" 或 "巴黎周末任务"
   * 例如: "Pilot" -> "试播集"
3. **风格：** 保持简洁、专业。
4. **无额外文本：** 不要包含年份或解释。
5. **输出：** 返回一个有效的 JSON 对象。

**输入：**
类型: {media_type}
原标题: {title}
年份: {year}

**输出格式：**
{{
  "translation": "..."
}}""",
}


def ai_batch_size(mode: str) -> int:
    """ETK 批次：快速 50/批、顾问 30/批。"""
    return 50 if mode == "fast" else 30


def resolve_prompt(configured: Any, kind: str) -> str:
    """用户配置提示词优先，清空/未填回 ETK 内置默认原文。"""
    text = str(configured or "").strip()
    return text or DEFAULT_AI_PROMPTS[kind]


def build_ai_messages(mode: str, kind: str, texts: List[str],
                      title: str = "", year: Any = "",
                      prompts: Optional[dict] = None,
                      media_type: str = "Movie") -> Tuple[str, str]:
    """构造 (system, user)。person/character 走模式提示词；
    overview/title 走各自提示词（占位符填充，单条）。"""
    prompts = prompts or {}
    if kind == "overview":
        system = resolve_prompt(prompts.get("overview"), "overview")
        try:
            user = system.format(title=title or "",
                                 overview=texts[0] if texts else "")
        except (KeyError, IndexError, ValueError):
            user = system + "\n标题: " + (title or "") + "\n简介: " + (
                texts[0] if texts else "")
        return "", user
    if kind == "title":
        system = resolve_prompt(prompts.get("title"), "title")
        try:
            user = system.format(media_type=media_type,
                                 title=texts[0] if texts else "",
                                 year=year or "")
        except (KeyError, IndexError, ValueError):
            user = system + "\n原标题: " + (texts[0] if texts else "")
        return "", user
    if mode == "fast":
        system = resolve_prompt(prompts.get("fast"), "fast")
        user = json.dumps(texts, ensure_ascii=False)
    else:
        system = resolve_prompt(prompts.get("quality"), "quality")
        user = json.dumps(
            {"context": {"title": title or "", "year": str(year or "")},
             "terms": texts}, ensure_ascii=False)
    return system, user


def parse_ai_response(raw: str, texts: List[str], kind: str) -> Dict[str, str]:
    """解析 AI JSON 输出；overview/title 取 translation 键。"""
    try:
        start, end = raw.find("{"), raw.rfind("}")
        parsed = json.loads(raw[start:end + 1]) if start >= 0 else {}
    except Exception:
        return {}
    if not isinstance(parsed, dict):
        return {}
    if kind in ("overview", "title"):
        val = str(parsed.get("translation") or "").strip()
        if val and texts and val != texts[0]:
            return {texts[0]: val}
        return {}
    return {k: str(v).strip() for k, v in parsed.items()
            if k in texts and v and str(v).strip() != k}


def match_douban_persons(persons: List[Any], names: List[str]) -> Dict[str, str]:
    """豆瓣演职员（dict 或对象）按 latin_name/name_en/original_name
    匹配待译英文名，返回 {英文名: 中文名}。"""
    wanted = set(names or [])
    out: Dict[str, str] = {}
    for person in persons or []:
        def _get(key):
            if isinstance(person, dict):
                return person.get(key)
            return getattr(person, key, None)
        cn = str(_get("name") or "").strip()
        if not cn or not has_chinese(cn):
            continue
        for key in ("latin_name", "name_en", "original_name"):
            en = str(_get(key) or "").strip()
            if en and en in wanted and en not in out:
                out[en] = cn
    return out


def extract_year(data: dict) -> str:
    for key in ("release_date", "first_air_date", "air_date"):
        val = str(data.get(key) or "")
        if len(val) >= 4 and val[:4].isdigit():
            return val[:4]
    return ""


def extract_imdb_id(data: dict) -> str:
    if data.get("imdb_id"):
        return str(data["imdb_id"])
    ext = data.get("external_ids") or {}
    return str(ext.get("imdb_id") or "")


def pick_chinese_title_alias(data: dict) -> str:
    """TMDB 中文别名优先：alternative_titles CN / translations zh。"""
    alt = data.get("alternative_titles") or {}
    for row in alt.get("titles") or alt.get("results") or []:
        if str(row.get("iso_3166_1") or "").upper() == "CN":
            t = str(row.get("title") or "").strip()
            if t and has_chinese(t):
                return t
    trans = data.get("translations") or {}
    for row in trans.get("translations") or []:
        if str(row.get("iso_639_1") or "").lower() == "zh":
            t = str((row.get("data") or {}).get("title")
                    or (row.get("data") or {}).get("name") or "").strip()
            if t and has_chinese(t):
                return t
    return ""


def pace_delay(last_at: float, interval: float, now: float) -> float:
    """距上次调用不足 interval 时还需等待的秒数（延迟/冷却共用）。"""
    interval = max(0.0, float(interval or 0))
    if not last_at or interval <= 0:
        return 0.0
    return max(0.0, interval - (now - last_at))
