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
    "channel": "wecom_app",     # 投送渠道：wecom_app 独立企微应用 / mp_wechat 复用 MP 通知 / wecom_bot 群机器人 / pushplus
    "wecom_corp_id": "",        # 独立企微应用：企业 ID
    "wecom_agent_id": "",       # 独立企微应用：AgentId
    "wecom_secret": "",         # 独立企微应用：Secret（密钥）
    "wecom_touser": "@all",     # 独立企微应用：接收成员，@all=应用可见范围全员
    "wecom_webhook": "",        # 企业微信群机器人 webhook 完整 URL（含 key，密钥）
    "pushplus_token": "",
    "pushplus_topic": "",       # PushPlus 群组编码
    "fold_limit": 50,           # 明细折叠阈值（行/类），0=不折叠；企微为单类明细上限
    "anomaly_limit": 200,       # 异常保护阈值（条），0=关闭
}

CHANNELS = ("wecom_app", "mp_wechat", "wecom_bot", "pushplus")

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
    channel = str(raw.get("channel") or "wecom_app").strip().lower()
    if channel == "wecom":      # 1.1.0 开发期旧值
        channel = "wecom_bot"
    if channel not in CHANNELS:
        channel = "wecom_app"
    return {
        "enabled": bool(raw.get("enabled")),
        "push_time": f"{hour:02d}:{minute:02d}",
        "libraries": _id_list("libraries"),
        "known_library_ids": _id_list("known_library_ids"),
        "channel": channel,
        "wecom_corp_id": str(raw.get("wecom_corp_id") or "").strip(),
        "wecom_agent_id": str(raw.get("wecom_agent_id") or "").strip(),
        "wecom_secret": str(raw.get("wecom_secret") or "").strip(),
        "wecom_touser": str(raw.get("wecom_touser") or "@all").strip() or "@all",
        "wecom_webhook": str(raw.get("wecom_webhook") or "").strip(),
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


def _fold_lines(lines: List[str], fold_limit: int, unit: str,
                channel: str = "pushplus") -> List[str]:
    if fold_limit > 0 and len(lines) > fold_limit:
        if channel != "pushplus":
            # 企微类渠道不支持折叠：单类明细上限，超出省略并标注其余条数
            prefix = "" if channel in ("wecom_app", "mp_wechat") else "- "
            return lines[:fold_limit] + [
                f"{prefix}…其余 {len(lines) - fold_limit} {unit}未列出"
                "（完整清单见插件页）"]
        return lines[:fold_limit] + [
            f"- …等共 {len(lines)} {unit}（完整清单见插件页）"]
    return lines


def render_digest(agg: Dict[str, Any], now: datetime, fold_limit: int = 50,
                  backdrop_url: str = "", backdrop_title: str = "",
                  channel: str = "pushplus") -> Dict[str, str]:
    """生成日报标题与 markdown 正文。末尾不加任何链接。

    channel=wecom_bot 时正文按企业微信 markdown_v2 口径渲染（头图 ![](url)
    嵌首行）；wecom_app/mp_wechat 渲染纯文本（头图单独发图文卡片/图片，
    不嵌正文，兼容微信插件接收）；分片由 split_markdown 负责。
    """
    counts = []
    if agg["movie_count"]:
        counts.append(f"{agg['movie_count']} 部电影")
    if agg["series_count"]:
        counts.append(f"{agg['series_count']} 部剧 {agg['episode_count']} 集")
    count_text = " · ".join(counts) or "无新增"
    title = f"🎬 今日入库｜{now.month}月{now.day}日 · {count_text}"

    plain = channel in ("wecom_app", "mp_wechat")
    lines: List[str] = []
    if backdrop_url and not plain:
        lines.append(f"![{backdrop_title or '今日入库'}]({backdrop_url})")
        lines.append("")
    lines.append(f"🎬 今日入库 · {now.month}月{now.day}日" if plain
                 else f"## 🎬 今日入库 · {now.month}月{now.day}日")
    lines.append(f"共 {count_text}")
    if agg["movies"]:
        lines.append("")
        lines.append("【🎞 电影】" if plain else "### 🎞 电影")
        movie_lines = [
            ("" if plain else "- ")
            + f"《{m['title']}》" + (f"（{m['year']}）" if m.get("year") else "")
            for m in agg["movies"]]
        lines.extend(_fold_lines(movie_lines, fold_limit, "部", channel))
    if agg["series"]:
        lines.append("")
        lines.append("【📺 剧集】" if plain else "### 📺 剧集")
        series_lines = []
        for group in agg["series"]:
            season = group.get("season")
            season_text = f"S{season:02d} " if season is not None else ""
            eps = sorted(set(group.get("episodes") or []))
            range_text = _episode_range_text(eps)
            detail = f"{season_text}{range_text}".strip()
            series_lines.append(
                ("" if plain else "- ")
                + f"《{group['title']}》" + (f" {detail}" if detail else "")
                + (f"（{len(eps)}集）" if eps else ""))
        lines.extend(_fold_lines(series_lines, fold_limit, "部", channel))
    card = render_card_description(agg)
    return {"title": title, "content": "\n".join(lines),
            "card_description": card["description"],
            "card_bytes": card["bytes"],
            "card_included": card["included"],
            "card_omitted": card["omitted"]}


CARD_DESCRIPTION_MAX_BYTES = 512   # 企微 news 卡片 description 上限（字节）
CARD_TITLE_MAX_BYTES = 128         # 企微 news 卡片 title 上限（字节）


def _compact_episode_detail(group: Dict[str, Any]) -> str:
    """剧+季精简明细：「S1 E4-6」；集号太散时退化为「S1 共81集」。"""
    season = group.get("season")
    season_text = f"S{season} " if season is not None else ""
    eps = sorted(set(group.get("episodes") or []))
    if not eps:
        return season_text.strip()
    ranges: List[str] = []
    start = prev = eps[0]
    for ep in eps[1:] + [None]:  # type: ignore[list-item]
        if ep is not None and ep == prev + 1:
            prev = ep
            continue
        ranges.append(f"E{start}" if start == prev else f"E{start}-{prev}")
        if ep is not None:
            start = prev = ep
    range_text = "、".join(ranges)
    if len(range_text.encode("utf-8")) > 24:
        return f"{season_text}共{len(eps)}集".strip()
    return f"{season_text}{range_text}".strip()


def render_card_description(agg: Dict[str, Any],
                            max_bytes: int = CARD_DESCRIPTION_MAX_BYTES
                            ) -> Dict[str, Any]:
    """单卡片精简版描述：每部一行带类型图标，打包至 ≤512 字节。

    计数只在卡片标题出现，正文不再重复汇总行，省下的字节装更多明细。
    装不下的合并标注「📌 …其余 N 部，完整明细见插件数据页」（预留其
    字节，必要时回退已装行）；图标字节计入预算，不截断多字节字符。
    返回描述与装入/省略部数。
    """
    detail_lines = [
        f"🍿 《{m['title']}》" + (f"（{m['year']}）" if m.get("year") else "")
        for m in agg["movies"]]
    for group in agg["series"]:
        detail = _compact_episode_detail(group)
        detail_lines.append(f"📺 《{group['title']}》"
                            + (f" {detail}" if detail else ""))
    total = len(detail_lines)
    if not total:
        description = "✨ 无新增"
        return {"description": description, "included": 0, "omitted": 0,
                "bytes": len(description.encode("utf-8"))}

    def _omit_line(omitted: int) -> str:
        return f"📌 …其余 {omitted} 部，完整明细见插件数据页"

    def _bytes(lines: Sequence[str]) -> int:
        return len("\n".join(lines).encode("utf-8"))

    included = 0
    lines: List[str] = []
    for line in detail_lines:
        remaining = total - included - 1
        reserve = (_bytes([_omit_line(remaining)]) + 1) if remaining else 0
        added = _bytes([line]) + (1 if lines else 0)
        if _bytes(lines) + added + reserve <= max_bytes:
            lines.append(line)
            included += 1
        else:
            break
    omitted = total - included
    while omitted and _bytes(lines + [_omit_line(omitted)]) > max_bytes \
            and lines:
        lines.pop()
        included -= 1
        omitted = total - included
    if omitted:
        lines.append(_omit_line(omitted))
    description = "\n".join(lines)
    if _bytes([description]) > max_bytes:
        # 单行本身超限的极端情况：按字符边界硬截
        description = description.encode("utf-8")[:max_bytes].decode(
            "utf-8", errors="ignore")
    return {"description": description, "included": included,
            "omitted": omitted,
            "bytes": len(description.encode("utf-8"))}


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

    def send(self, title: str, content: str,
             image_url: str = "", description: str = "") -> Tuple[bool, str]:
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


WECOM_MAX_BYTES = 4096          # 企业微信 markdown_v2 content 上限（UTF-8 字节）
WECOM_SEND_URL = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send"


def _utf8_len(text: str) -> int:
    return len(text.encode("utf-8"))


def split_markdown(content: str, max_bytes: int = WECOM_MAX_BYTES,
                   header_template: str = "### 🎬 今日入库（续 {i}/{n}）"
                   ) -> List[str]:
    """按行切分正文，每片 ≤ max_bytes 字节（UTF-8），不截断单行。

    续片带小标题（header_template），标题字节计入上限。
    单行本身超上限（极端长标题）时才按字符边界硬切，保证能发出。
    """
    if _utf8_len(content) <= max_bytes:
        return [content]
    header_reserve = _utf8_len(header_template.format(i=99, n=99) + "\n")
    chunks: List[List[str]] = [[]]
    used = 0
    for line in content.split("\n"):
        pieces = [line]
        while _utf8_len(pieces[-1]) + 1 > max_bytes - header_reserve:
            # 单行超限：按字符边界硬切（正常标题行不会走到这里）
            piece = pieces.pop()
            cut = 0
            size = 0
            for ch in piece:
                ch_size = _utf8_len(ch)
                if size + ch_size > max_bytes - header_reserve - 1:
                    break
                size += ch_size
                cut += 1
            pieces.append(piece[:cut])
            pieces.append(piece[cut:])
        for piece in pieces:
            piece_len = _utf8_len(piece) + (1 if chunks[-1] else 0)
            budget = max_bytes if len(chunks) == 1 else max_bytes - header_reserve
            if chunks[-1] and used + piece_len > budget:
                chunks.append([])
                used = 0
                piece_len = _utf8_len(piece)
            chunks[-1].append(piece)
            used += piece_len
    total = len(chunks)
    result = []
    for index, chunk_lines in enumerate(chunks, start=1):
        body = "\n".join(chunk_lines)
        if index > 1:
            body = header_template.format(i=index, n=total) + "\n" + body
        result.append(body)
    return result


WECOM_APP_MAX_BYTES = 2048      # 企微应用 text/markdown 上限（UTF-8 字节）
PLAIN_HEADER = "🎬 今日入库（续 {i}/{n}）"


def preview_channel_info(channel: str, content: str,
                         card_description: str = "") -> Dict[str, Any]:
    """预览用渠道信息：企微应用单卡片报描述字节，其余报分片数与字节。"""
    if channel == "wecom_app":
        return {"channel": channel, "chunk_count": 1,
                "chunk_bytes": [_utf8_len(card_description)]}
    if channel == "wecom_bot":
        chunks = split_markdown(content)
        return {"channel": channel, "chunk_count": len(chunks),
                "chunk_bytes": [_utf8_len(c) for c in chunks]}
    if channel == "mp_wechat":
        chunks = split_markdown(content, WECOM_APP_MAX_BYTES, PLAIN_HEADER)
        return {"channel": channel, "chunk_count": len(chunks),
                "chunk_bytes": [_utf8_len(c) for c in chunks]}
    return {"channel": "pushplus", "chunk_count": 1,
            "chunk_bytes": [_utf8_len(content)]}


class WeComChannel:
    """企业微信群机器人投送（markdown_v2）。

    webhook 含 key 属密钥：只进请求 URL，永不进日志/预览/异常信息
    （requests 异常字符串带完整 URL，故只报异常类型名）。
    超 4096 字节自动分片顺序发送，片间隔守 20 条/分钟限频；
    每片失败重试 3 次，任一片最终失败整体判失败（台账不推进，
    已发出的片下次会重发，属已知取舍）。
    """

    name = "wecom_bot"
    self_retry = True           # 分片内自带每片重试，外层不要整包重发

    def __init__(self, webhook: str,
                 post_fn: Optional[Callable[..., Any]] = None,
                 sleep_fn: Callable[[float], None] = time.sleep,
                 pace_seconds: float = 3.1) -> None:
        self._webhook = (webhook or "").strip()
        self._post_fn = post_fn
        self._sleep_fn = sleep_fn
        self._pace_seconds = pace_seconds

    def _url(self) -> str:
        if "://" not in self._webhook:
            # 只填了 key 也接受，拼官方地址
            return f"{WECOM_SEND_URL}?key={self._webhook}"
        return self._webhook

    def _scrub(self, text: str) -> str:
        """报错信息脱敏：抹掉 webhook 与 key 原文。"""
        result = text
        if self._webhook:
            result = result.replace(self._webhook, "***")
            key = self._webhook.rsplit("key=", 1)[-1].split("&")[0]
            if key:
                result = result.replace(key, "***")
        return result

    def _post(self, url: str, payload: Dict[str, Any]) -> Any:
        if self._post_fn is not None:
            return self._post_fn(url, payload)
        import requests
        return requests.post(url, json=payload, timeout=20)

    def _send_chunk(self, chunk: str) -> Tuple[bool, str]:
        payload = {"msgtype": "markdown_v2",
                   "markdown_v2": {"content": chunk}}
        message = ""
        for attempt in range(1, 4):
            try:
                resp = self._post(self._url(), payload)
                data = resp.json() if hasattr(resp, "json") else {}
            except Exception as err:  # 异常字符串含 webhook，只报类型名
                message = f"请求失败：{type(err).__name__}"
            else:
                if isinstance(data, dict) and data.get("errcode") == 0:
                    return True, ""
                if isinstance(data, dict):
                    message = (f"errcode={data.get('errcode')} "
                               f"{self._scrub(str(data.get('errmsg') or ''))}")
                else:
                    message = "返回格式异常"
            if attempt < 3:
                self._sleep_fn(5 if attempt == 1 else 15)
        return False, message

    def send(self, title: str, content: str,
             image_url: str = "", description: str = "") -> Tuple[bool, str]:
        # image_url 已嵌在 markdown 正文首行，此处不用
        if not self._webhook:
            return False, "未配置企业微信群机器人 webhook"
        if "://" in self._webhook and not self._webhook.startswith("https://"):
            return False, "企业微信 webhook 须为 https 地址"
        chunks = split_markdown(content)
        for index, chunk in enumerate(chunks, start=1):
            if index > 1:
                self._sleep_fn(self._pace_seconds)   # 守 20 条/分钟
            ok, message = self._send_chunk(chunk)
            if not ok:
                return False, (f"企业微信群机器人第 {index}/{len(chunks)} 片"
                               f"发送失败（已重试 3 次）：{message}")
        return True, f"企业微信群机器人已发送（{len(chunks)} 片）"


WECOM_API_BASE = "https://qyapi.weixin.qq.com/cgi-bin"


class WeComAppChannel:
    """独立企业微信应用直连（与 MoviePilot 现有通知彻底剥离）。

    gettoken 缓存（提前 5 分钟过期）+ message/send；只发一条 news
    图文卡片（标题+精简聚合明细描述≤512 字节+横版头图，1.1.1 起
    不再另发 text 明细片；应用 markdown 在微信侧不渲染，故不用）。
    secret/access_token 只进请求参数，永不进日志/预览/异常信息
    （requests 异常字符串带完整 URL，故只报异常类型名）。
    发送失败重试 3 次；token 失效（40001/42001）清缓存重取一次；
    60020 为出口 IP 不在该应用企业可信 IP 列表，报错带处置提示。
    """

    name = "wecom_app"
    self_retry = True
    _token_cache: Dict[Tuple[str, str], Tuple[str, float]] = {}

    def __init__(self, corp_id: str, agent_id: str, secret: str,
                 touser: str = "@all",
                 get_fn: Optional[Callable[..., Any]] = None,
                 post_fn: Optional[Callable[..., Any]] = None,
                 sleep_fn: Callable[[float], None] = time.sleep,
                 pace_seconds: float = 1.0) -> None:
        self._corp_id = (corp_id or "").strip()
        self._agent_id = (agent_id or "").strip()
        self._secret = (secret or "").strip()
        self._touser = (touser or "@all").strip() or "@all"
        self._get_fn = get_fn
        self._post_fn = post_fn
        self._sleep_fn = sleep_fn
        self._pace_seconds = pace_seconds

    def _scrub(self, text: str) -> str:
        result = text
        for secret in (self._secret, self._corp_id):
            if secret:
                result = result.replace(secret, "***")
        cached = self._token_cache.get((self._corp_id, self._agent_id))
        if cached and cached[0]:
            result = result.replace(cached[0], "***")
        return result

    def _get(self, url: str, params: Dict[str, Any]) -> Any:
        if self._get_fn is not None:
            return self._get_fn(url, params)
        import requests
        return requests.get(url, params=params, timeout=20)

    def _post(self, url: str, payload: Dict[str, Any]) -> Any:
        if self._post_fn is not None:
            return self._post_fn(url, payload)
        import requests
        return requests.post(url, json=payload, timeout=20)

    def _access_token(self, force: bool = False) -> Tuple[str, str]:
        key = (self._corp_id, self._agent_id)
        cached = self._token_cache.get(key)
        if cached and not force and cached[1] > time.time() + 300:
            return cached[0], ""
        try:
            resp = self._get(f"{WECOM_API_BASE}/gettoken",
                             {"corpid": self._corp_id,
                              "corpsecret": self._secret})
            data = resp.json() if hasattr(resp, "json") else {}
        except Exception as err:
            return "", f"gettoken 请求失败：{type(err).__name__}"
        if isinstance(data, dict) and data.get("errcode") == 0 \
                and data.get("access_token"):
            expires = _as_int(data.get("expires_in"), 7200)
            self._token_cache[key] = (str(data["access_token"]),
                                      time.time() + max(60, expires))
            return str(data["access_token"]), ""
        errcode = data.get("errcode") if isinstance(data, dict) else "?"
        errmsg = self._scrub(str(data.get("errmsg") or "")) \
            if isinstance(data, dict) else ""
        return "", f"gettoken 失败 errcode={errcode} {errmsg}".strip()

    def _send_payload(self, payload: Dict[str, Any]) -> Tuple[bool, str]:
        """发一条 message/send，token 失效自动重取重试，每片共 3 次。"""
        message = ""
        force_token = False
        for attempt in range(1, 4):
            token, error = self._access_token(force=force_token)
            force_token = False
            if not token:
                message = error
            else:
                try:
                    resp = self._post(
                        f"{WECOM_API_BASE}/message/send?access_token={token}",
                        payload)
                    data = resp.json() if hasattr(resp, "json") else {}
                except Exception as err:
                    message = f"请求失败：{type(err).__name__}"
                else:
                    if isinstance(data, dict) and data.get("errcode") == 0:
                        invalid = str(data.get("invaliduser") or "")
                        if invalid:
                            return False, f"接收成员无效：{invalid}"
                        return True, ""
                    errcode = data.get("errcode") if isinstance(data, dict) else "?"
                    errmsg = self._scrub(str(data.get("errmsg") or "")) \
                        if isinstance(data, dict) else ""
                    message = f"errcode={errcode} {errmsg}".strip()
                    if errcode in (40001, 42001):
                        force_token = True
                    elif errcode == 60020:
                        message += ("（出口 IP 不在该应用企业可信 IP 列表，"
                                    "去企微后台该应用详情页添加当前出口 IP）")
                        return False, message   # 配置问题，重试无意义
            if attempt < 3:
                self._sleep_fn(5 if attempt == 1 else 15)
        return False, message

    def send(self, title: str, content: str,
             image_url: str = "", description: str = "") -> Tuple[bool, str]:
        if not self._corp_id or not self._agent_id or not self._secret:
            return False, "未配置独立企微应用（企业 ID/AgentId/Secret）"
        if not self._agent_id.isdigit():
            return False, "企微应用 AgentId 应为数字"
        if not description:
            # 兜底：从纯文本正文取汇总行（正常路径由渲染层打包描述）
            description = next((line for line in content.split("\n")
                                if line.startswith("共 ")), "")
        description = description.encode(
            "utf-8")[:CARD_DESCRIPTION_MAX_BYTES].decode(
                "utf-8", errors="ignore")
        card_title = title.encode("utf-8")[:CARD_TITLE_MAX_BYTES].decode(
            "utf-8", errors="ignore")
        article: Dict[str, Any] = {
            "title": card_title, "description": description,
            # url 必填：有头图点开看大图，无头图指向企微官网占位
            "url": image_url or "https://work.weixin.qq.com"}
        if image_url:
            article["picurl"] = image_url
        ok, message = self._send_payload({
            "touser": self._touser, "msgtype": "news",
            "agentid": int(self._agent_id),
            "news": {"articles": [article]}})
        if not ok:
            return False, f"企微应用卡片发送失败（已重试 3 次）：{message}"
        return True, "独立企微应用已发送（单卡片）"


class MpWechatChannel:
    """复用 MoviePilot 现有企业微信应用通知渠道（备选）。

    经宿主 post_message(channel=Wechat) 投递：收件人走 MP 通知场景
    开关与用户绑定路由，宿主队列异步发送、无投递确认回执——
    入队即视为成功推进台账，实际失败只见 MP 日志。此为与独立应用
    直连的核心差异，默认不选。
    """

    name = "mp_wechat"
    self_retry = True   # 宿主队列异步，重发只会重复入队

    def __init__(self, post_fn: Optional[Callable[..., Any]] = None) -> None:
        self._post_fn = post_fn

    def send(self, title: str, content: str,
             image_url: str = "", description: str = "") -> Tuple[bool, str]:
        if self._post_fn is None:
            return False, "MP 通知渠道不可用"
        try:
            self._post_fn(title=title, text=content,
                          image=image_url or None,
                          native_image=bool(image_url))
        except Exception as err:
            return False, f"MP 通知入队失败：{type(err).__name__}"
        return True, "已提交 MP 企业微信通知渠道（宿主队列发送，无投递确认）"



def make_channel(config: Dict[str, Any],
                 mp_post_fn: Optional[Callable[..., Any]] = None) -> Any:
    """按配置渠道构造投送渠道（默认独立企业微信应用直连）。"""
    channel = config.get("channel")
    if channel == "pushplus":
        return PushPlusChannel(config.get("pushplus_token", ""),
                               config.get("pushplus_topic", ""))
    if channel == "wecom_bot":
        return WeComChannel(config.get("wecom_webhook", ""))
    if channel == "mp_wechat":
        return MpWechatChannel(mp_post_fn)
    return WeComAppChannel(config.get("wecom_corp_id", ""),
                           config.get("wecom_agent_id", ""),
                           config.get("wecom_secret", ""),
                           config.get("wecom_touser", "@all"))


def send_digest(channel: Any, title: str, content: str,
                image_url: str = "", description: str = "",
                sleep_fn: Callable[[float], None] = time.sleep
                ) -> Tuple[bool, str, int]:
    """统一发送入口：自带重试的渠道只调一次，其余走整包重试。"""
    if getattr(channel, "self_retry", False):
        ok, message = channel.send(title, content, image_url,
                                   description=description)
        return ok, message, 1
    message = ""
    for attempt in range(1, 4):
        ok, message = channel.send(title, content, image_url,
                                   description=description)
        if ok:
            return True, message, attempt
        if attempt < 3:
            sleep_fn(5 if attempt == 1 else 15)
    return False, message, 3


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
