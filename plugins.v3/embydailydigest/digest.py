"""入库日报核心逻辑：窗口、去重台账、聚合、渲染、投送渠道。

纯函数与可注入依赖，不 import MoviePilot 宿主模块，便于单测。
Emby 读取与 TMDB 查询在主类（__init__.py）完成，结果以普通 dict 传入。
"""

from __future__ import annotations

import random
import re
import time
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": False,
    "push_time": "22:00",
    "libraries": [],            # 已选 Emby 媒体库 ID（存 ID 不存库名）
    "known_library_ids": [],    # 上次保存时已知的库 ID，用于提示新库
    "pushplus_token": "",
    "pushplus_topic": "",       # PushPlus 群组编码
    "fold_limit": 50,           # 明细折叠阈值（行/类），0=不折叠
    "anomaly_limit": 200,       # 异常保护阈值（条），0=关闭
}

# 默认不建议纳入日报的库名关键词（NSFW/合集/专享/特效版本库）
EXCLUDE_LIBRARY_KEYWORDS = ("nsfw", "合集", "泡泡", "frds", "sgnb", "beast")

PUSHPLUS_SEND_URL = "https://www.pushplus.plus/send"


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def parse_push_time(value: Any) -> Tuple[int, int]:
    """解析 HH:MM，非法值回退 22:00。"""
    match = re.fullmatch(r"\s*([01]?\d|2[0-3]):([0-5]\d)\s*", str(value or ""))
    if not match:
        return 22, 0
    return int(match.group(1)), int(match.group(2))


def normalize_config(config: Optional[dict]) -> Dict[str, Any]:
    raw = dict(config or {})

    def _id_list(key: str) -> List[str]:
        values = raw.get(key) or []
        if isinstance(values, str):
            values = [x.strip() for x in values.split(",") if x.strip()]
        return [str(x) for x in values if str(x).strip()]

    hour, minute = parse_push_time(raw.get("push_time", DEFAULT_CONFIG["push_time"]))
    return {
        "enabled": bool(raw.get("enabled")),
        "push_time": f"{hour:02d}:{minute:02d}",
        "libraries": _id_list("libraries"),
        "known_library_ids": _id_list("known_library_ids"),
        "pushplus_token": str(raw.get("pushplus_token") or "").strip(),
        "pushplus_topic": str(raw.get("pushplus_topic") or "").strip(),
        "fold_limit": min(500, max(0, _as_int(raw.get("fold_limit"), 50))),
        "anomaly_limit": min(100000, max(0, _as_int(raw.get("anomaly_limit"), 200))),
    }


def suggest_library_ids(libraries: Sequence[Dict[str, Any]]) -> List[str]:
    """默认勾选建议：主库类，排除 NSFW/合集/泡泡专享/特效版本库。"""
    result = []
    for lib in libraries:
        name = str(lib.get("name") or "").lower()
        if any(keyword in name for keyword in EXCLUDE_LIBRARY_KEYWORDS):
            continue
        if lib.get("id"):
            result.append(str(lib["id"]))
    return result


def new_library_ids(libraries: Sequence[Dict[str, Any]],
                    known_ids: Sequence[str]) -> List[str]:
    """上次保存后新出现的库（首次配置 known 为空时不算新库）。"""
    if not known_ids:
        return []
    known = {str(x) for x in known_ids}
    return [str(lib["id"]) for lib in libraries
            if lib.get("id") and str(lib["id"]) not in known]


def window_start(last_push_at: Optional[datetime], now: datetime) -> datetime:
    """统计窗口起点：上次成功推送时刻；从未推送则近 24 小时。"""
    if last_push_at and last_push_at < now:
        return last_push_at
    return now - timedelta(hours=24)


def parse_emby_datetime(value: Any) -> Optional[datetime]:
    """解析 Emby DateCreated（ISO8601，可能带 Z 与 7 位小数），返回本地 naive。"""
    text = str(value or "").strip()
    if not text:
        return None
    text = text.replace("Z", "+00:00")
    # Emby 小数位可达 7 位，fromisoformat 只接受 3/6 位
    match = re.match(r"^(.*\.\d{6})\d+(.*)$", text)
    if match:
        text = match.group(1) + match.group(2)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone().replace(tzinfo=None)
    return parsed


def tmdb_id_of(item: Dict[str, Any]) -> str:
    provider_ids = item.get("ProviderIds") or {}
    value = str(provider_ids.get("Tmdb") or provider_ids.get("tmdb") or "").strip()
    return value if value.isdigit() else ""


def normalize_items(items: Iterable[Dict[str, Any]],
                    series_tmdb: Dict[str, str]) -> List[Dict[str, Any]]:
    """Emby 条目 → 日报条目（电影/剧集集），带去重键。

    键：电影 tmdb:<id>；剧集 tv:<剧TMDB>:S<季>E<集>。
    无 TMDB ID 时用 Emby ItemId 兜底（emby:<id>），洗版换 ItemId 会误报，
    属已知取舍（无 TMDB 身份无从判定同一作品）。
    Series 条目本身不进日报（整剧入库由其分集体现），只作 TMDB 映射来源。
    """
    entries: List[Dict[str, Any]] = []
    for item in items:
        item_type = str(item.get("Type") or "")
        item_id = str(item.get("Id") or "")
        created = parse_emby_datetime(item.get("DateCreated"))
        if item_type == "Movie":
            tmdb_id = tmdb_id_of(item)
            key = f"tmdb:{tmdb_id}" if tmdb_id else f"emby:{item_id}"
            entries.append({
                "kind": "movie",
                "keys": [key],
                "title": str(item.get("Name") or "未知电影"),
                "year": _as_int(item.get("ProductionYear")) or None,
                "tmdb_id": tmdb_id,
                "media_type": "movie",
                "date_created": created,
                "library_id": str(item.get("_library_id") or ""),
            })
        elif item_type == "Episode":
            series_id = str(item.get("SeriesId") or "")
            series_tmdb_id = series_tmdb.get(series_id, "")
            season = item.get("ParentIndexNumber")
            episode = item.get("IndexNumber")
            episode_end = item.get("IndexNumberEnd")
            series_name = str(item.get("SeriesName") or item.get("Name") or "未知剧集")
            if season is None or episode is None:
                keys = [f"emby:{item_id}"]
                episodes: List[int] = []
            else:
                season_i, episode_i = _as_int(season), _as_int(episode)
                end_i = _as_int(episode_end, episode_i)
                if end_i < episode_i:
                    end_i = episode_i
                episodes = list(range(episode_i, end_i + 1))
                identity = series_tmdb_id or f"series:{series_id}"
                keys = [f"tv:{identity}:S{season_i}E{ep}" for ep in episodes]
            entries.append({
                "kind": "episode",
                "keys": keys,
                "title": series_name,
                "season": _as_int(season) if season is not None else None,
                "episodes": episodes,
                "tmdb_id": series_tmdb_id,
                "media_type": "tv",
                "date_created": created,
                "library_id": str(item.get("_library_id") or ""),
            })
    return entries


def filter_new_entries(entries: Sequence[Dict[str, Any]],
                       ledger: Set[str]) -> List[Dict[str, Any]]:
    """只留台账没有的条目；同批多版本/多库重复按钥匙去重。

    多集合并文件（E05-E06）若其中一集已在台账，只报未知的集。
    """
    seen: Set[str] = set()
    result: List[Dict[str, Any]] = []
    for entry in entries:
        fresh_keys = [k for k in entry["keys"] if k not in ledger and k not in seen]
        if not fresh_keys:
            continue
        seen.update(fresh_keys)
        if entry["kind"] == "episode" and entry.get("episodes"):
            fresh_eps = [ep for ep, key in zip(entry["episodes"], entry["keys"])
                         if key in fresh_keys]
            entry = {**entry, "keys": fresh_keys, "episodes": fresh_eps}
        else:
            entry = {**entry, "keys": fresh_keys}
        result.append(entry)
    return result


def entry_keys(entries: Iterable[Dict[str, Any]]) -> List[str]:
    keys: List[str] = []
    for entry in entries:
        keys.extend(entry["keys"])
    return keys


def _episode_range_text(episodes: Sequence[int]) -> str:
    """[5,6,7,9] → E05–E07、E09。"""
    if not episodes:
        return ""
    ordered = sorted(set(episodes))
    parts: List[str] = []
    start = prev = ordered[0]
    for ep in ordered[1:] + [None]:  # type: ignore[list-item]
        if ep is not None and ep == prev + 1:
            prev = ep
            continue
        if start == prev:
            parts.append(f"E{start:02d}")
        else:
            parts.append(f"E{start:02d}–E{prev:02d}")
        if ep is not None:
            start = prev = ep
    return "、".join(parts)


def aggregate(entries: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """聚合为电影清单 + 剧+季清单，附计数与头图候选。"""
    movies: List[Dict[str, Any]] = []
    series_map: Dict[Tuple[str, Optional[int]], Dict[str, Any]] = {}
    episode_count = 0
    for entry in entries:
        if entry["kind"] == "movie":
            movies.append(entry)
        else:
            episode_count += len(entry.get("episodes") or []) or 1
            group_key = (entry["title"], entry.get("season"))
            group = series_map.setdefault(group_key, {
                "title": entry["title"], "season": entry.get("season"),
                "episodes": [], "tmdb_id": entry.get("tmdb_id") or "",
            })
            group["episodes"].extend(entry.get("episodes") or [])
            if not group["tmdb_id"] and entry.get("tmdb_id"):
                group["tmdb_id"] = entry["tmdb_id"]
    movies.sort(key=lambda e: (e["title"], e.get("year") or 0))
    series = sorted(series_map.values(),
                    key=lambda g: (g["title"], g["season"] if g["season"] is not None else -1))
    candidates: List[Dict[str, str]] = []
    seen_tmdb: Set[str] = set()
    for entry in movies:
        if entry.get("tmdb_id") and entry["tmdb_id"] not in seen_tmdb:
            seen_tmdb.add(entry["tmdb_id"])
            candidates.append({"tmdb_id": entry["tmdb_id"], "media_type": "movie",
                               "title": entry["title"]})
    for group in series:
        if group.get("tmdb_id") and group["tmdb_id"] not in seen_tmdb:
            seen_tmdb.add(group["tmdb_id"])
            candidates.append({"tmdb_id": group["tmdb_id"], "media_type": "tv",
                               "title": group["title"]})
    return {
        "movies": movies,
        "series": series,
        "movie_count": len(movies),
        "series_count": len({g["title"] for g in series}),
        "episode_count": episode_count,
        "candidates": candidates,
    }


def _fold_lines(lines: List[str], fold_limit: int, unit: str) -> List[str]:
    if fold_limit > 0 and len(lines) > fold_limit:
        return lines[:fold_limit] + [
            f"- …等共 {len(lines)} {unit}（完整清单见插件页）"]
    return lines


def render_digest(agg: Dict[str, Any], now: datetime, fold_limit: int = 50,
                  backdrop_url: str = "", backdrop_title: str = "") -> Dict[str, str]:
    """生成日报标题与 markdown 正文。末尾不加任何链接。"""
    counts = []
    if agg["movie_count"]:
        counts.append(f"{agg['movie_count']} 部电影")
    if agg["series_count"]:
        counts.append(f"{agg['series_count']} 部剧（{agg['episode_count']} 集）")
    count_text = "、".join(counts) or "无新增"
    title = f"🎬 今日入库 · {now.month}月{now.day}日（{count_text}）"

    lines: List[str] = []
    if backdrop_url:
        lines.append(f"![{backdrop_title or '今日入库'}]({backdrop_url})")
        lines.append("")
    lines.append(f"## 🎬 今日入库 · {now.month}月{now.day}日")
    lines.append(f"共 {count_text}")
    if agg["movies"]:
        lines.append("")
        lines.append("### 🎞 电影")
        movie_lines = [
            f"- 《{m['title']}》" + (f"（{m['year']}）" if m.get("year") else "")
            for m in agg["movies"]]
        lines.extend(_fold_lines(movie_lines, fold_limit, "部"))
    if agg["series"]:
        lines.append("")
        lines.append("### 📺 剧集")
        series_lines = []
        for group in agg["series"]:
            season = group.get("season")
            season_text = f"S{season:02d} " if season is not None else ""
            eps = sorted(set(group.get("episodes") or []))
            range_text = _episode_range_text(eps)
            detail = f"{season_text}{range_text}".strip()
            series_lines.append(
                f"- 《{group['title']}》" + (f" {detail}" if detail else "")
                + (f"（{len(eps)}集）" if eps else ""))
        lines.extend(_fold_lines(series_lines, fold_limit, "部"))
    return {"title": title, "content": "\n".join(lines)}


def full_listing(agg: Dict[str, Any]) -> List[str]:
    """不折叠的完整清单行，供插件页查看。"""
    lines = [f"《{m['title']}》" + (f"（{m['year']}）" if m.get("year") else "")
             for m in agg["movies"]]
    for group in agg["series"]:
        season = group.get("season")
        season_text = f"S{season:02d} " if season is not None else ""
        eps = sorted(set(group.get("episodes") or []))
        lines.append(f"《{group['title']}》 {season_text}"
                     f"{_episode_range_text(eps)}（{len(eps)}集）".strip())
    return lines


def backdrop_url(path: Any, size: str = "w1280") -> str:
    """TMDB backdrop_path → 公开 CDN 横版图地址（不带密钥）。"""
    text = str(path or "").strip()
    if not text or text == "None":
        return ""
    if text.startswith("http"):
        if "/t/p/" in text:
            head, _, tail = text.partition("/t/p/")
            _, sep, rest = tail.partition("/")
            if sep and rest:
                return f"{head}/t/p/{size}/{rest}"
        return text
    return f"https://image.tmdb.org/t/p/{size}{text}"


def pick_backdrop(candidates: Sequence[Dict[str, str]],
                  fetch_backdrop_path: Callable[[str, str], str],
                  rng: Optional[random.Random] = None,
                  max_try: int = 8) -> Dict[str, str]:
    """从当日新入库随机抽一部取横版 backdrop；无图换下一部，全无返回空。"""
    if not candidates:
        return {"url": "", "title": ""}
    pool = list(candidates)
    (rng or random).shuffle(pool)
    for candidate in pool[:max_try]:
        try:
            path = fetch_backdrop_path(candidate["tmdb_id"], candidate["media_type"])
        except Exception:
            path = ""
        url = backdrop_url(path)
        if url:
            return {"url": url, "title": candidate.get("title") or ""}
    return {"url": "", "title": ""}


def decide_action(new_count: int, anomaly_limit: int) -> str:
    """发送决策：empty=无新增静默 / blocked=超异常阈值拦截 / send=发送。"""
    if new_count <= 0:
        return "empty"
    if anomaly_limit > 0 and new_count > anomaly_limit:
        return "blocked"
    return "send"


class PushPlusChannel:
    """PushPlus 群组投送。token 只进请求体，永不进日志与异常信息。"""

    name = "pushplus"

    def __init__(self, token: str, topic: str = "",
                 post_fn: Optional[Callable[..., Any]] = None) -> None:
        self._token = (token or "").strip()
        self._topic = (topic or "").strip()
        self._post_fn = post_fn

    def _post(self, url: str, payload: Dict[str, Any]) -> Any:
        if self._post_fn is not None:
            return self._post_fn(url, payload)
        import requests
        return requests.post(url, json=payload, timeout=20)

    def send(self, title: str, content: str) -> Tuple[bool, str]:
        if not self._token:
            return False, "未配置 PushPlus token"
        payload: Dict[str, Any] = {
            "token": self._token,
            "title": title,
            "content": content,
            "template": "markdown",
            "channel": "wechat",
        }
        if self._topic:
            payload["topic"] = self._topic
        try:
            resp = self._post(PUSHPLUS_SEND_URL, payload)
            data = resp.json() if hasattr(resp, "json") else {}
        except Exception as err:  # 网络/解析失败，错误信息不含 token
            return False, f"PushPlus 请求失败：{type(err).__name__}"
        if isinstance(data, dict) and data.get("code") == 200:
            return True, "PushPlus 已受理"
        message = ""
        if isinstance(data, dict):
            message = str(data.get("msg") or data.get("message") or "")
        return False, f"PushPlus 返回异常：{message or '未知错误'}"


def send_with_retry(channel: Any, title: str, content: str, attempts: int = 3,
                    sleep_fn: Callable[[float], None] = time.sleep) -> Tuple[bool, str, int]:
    """失败重试（5s/15s 退避），返回 (成功, 信息, 实际尝试次数)。"""
    message = ""
    for attempt in range(1, max(1, attempts) + 1):
        ok, message = channel.send(title, content)
        if ok:
            return True, message, attempt
        if attempt < attempts:
            sleep_fn(5 if attempt == 1 else 15)
    return False, message, max(1, attempts)
