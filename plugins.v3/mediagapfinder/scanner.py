"""查漏补缺扫描器：对比 Emby 媒体库与 TMDB 资料，找缺季/缺集与合集缺片。

移植自 Muvyo「查漏补缺」核心，适配 MoviePilot：只读媒体服务器与 TMDB，
补齐动作（搜索下载/订阅）由主类经 MoviePilot 链路完成，插件不删任何文件。
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Set

import requests

from app.sdk.logging import logger
from app.sdk.services import MediaServerHelper

DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": False,
    "notify": True,
    "onlyonce": False,
    "libraries": [],            # 不选 = 全部媒体库
    "check_tv": True,           # 检查剧集缺季/缺集
    "check_collection": True,   # 检查电影合集缺片
    "only_subscribed": False,   # 只查 MP 订阅中的季
    "concurrency": 4,
    "air_buffer_days": 1,       # 播出后缓冲天数，防时区/入库延迟误报
    "include_specials": False,  # 是否查第 0 季（特别篇）
    "scan_cron": "",
    "auto_subscribe": False,    # 定时扫描后自动给缺失季建 MP 订阅
    "batch_subscribe_limit": 20,   # 单次批量订阅最多新建数（护栏，超出留待下次）
    "auto_subscribe_limit": 20,    # 定时自动订阅单轮最多新建数（护栏）
    "max_candidates": 20,
    "downloader": "",
    "save_path": "",
}

# show 整剧 / season 整季 / from_episode 从第 N 集起查 /
# movie 合集缺片单片永久忽略 / collection 整个合集永久忽略
IGNORE_TYPES = ("show", "season", "from_episode", "movie", "collection")


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def normalize_config(config: Optional[dict]) -> Dict[str, Any]:
    raw = dict(config or {})
    libraries = raw.get("libraries") or []
    if isinstance(libraries, str):
        libraries = [x.strip() for x in libraries.split(",") if x.strip()]
    check_tv = bool(raw.get("check_tv", True))
    check_collection = bool(raw.get("check_collection", True))
    if not check_tv and not check_collection:
        check_tv = True  # 至少保留一种检查类型
    return {
        "enabled": bool(raw.get("enabled")),
        "notify": bool(raw.get("notify", True)),
        "onlyonce": bool(raw.get("onlyonce")),
        "libraries": [str(x) for x in libraries],
        "check_tv": check_tv,
        "check_collection": check_collection,
        "only_subscribed": bool(raw.get("only_subscribed")),
        "concurrency": min(16, max(1, _as_int(raw.get("concurrency"), 4))),
        "air_buffer_days": max(0, _as_int(raw.get("air_buffer_days"), 1)),
        "include_specials": bool(raw.get("include_specials")),
        "scan_cron": str(raw.get("scan_cron") or "").strip(),
        "auto_subscribe": bool(raw.get("auto_subscribe")),
        "batch_subscribe_limit": min(200, max(1, _as_int(raw.get("batch_subscribe_limit"), 20))),
        "auto_subscribe_limit": min(200, max(1, _as_int(raw.get("auto_subscribe_limit"), 20))),
        "max_candidates": min(50, max(1, _as_int(raw.get("max_candidates"), 20))),
        "downloader": str(raw.get("downloader") or "").strip(),
        "save_path": str(raw.get("save_path") or "").strip(),
    }


def normalize_ignore_rules(raw: Any) -> List[Dict[str, Any]]:
    """忽略规则：按 TMDB ID 记录。

    type=show 整剧 / season 整季 / from_episode 起查集 /
    movie 合集缺片单片（tmdb_id 为影片 ID）/
    collection 整个合集（tmdb_id 为 TMDB 合集 ID）。
    """
    if not isinstance(raw, list):
        return []
    by_key: Dict[str, Dict[str, Any]] = {}
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        tmdb_id = str(entry.get("tmdb_id") or "").strip()
        rule_type = str(entry.get("type") or "").strip()
        if not tmdb_id.isdigit() or rule_type not in IGNORE_TYPES:
            continue
        season = _as_int(entry.get("season"))
        if rule_type in ("season", "from_episode") and season < 0:
            continue
        if rule_type not in ("season", "from_episode"):
            season = 0
        key = f"{tmdb_id}:{rule_type}:{season}"
        by_key[key] = {
            "key": key,
            "tmdb_id": tmdb_id,
            "title": str(entry.get("title") or ""),
            "type": rule_type,
            "season": season,
            "start_episode": max(1, _as_int(entry.get("start_episode"), 1))
            if rule_type == "from_episode" else 0,
            "created_at": str(entry.get("created_at") or ""),
        }
    return sorted(by_key.values(), key=lambda r: r["created_at"], reverse=True)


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


def judge_series(
    tmdb_id: str,
    tmdb_episodes: Dict[int, List[Dict[str, Any]]],
    existing: Dict[int, Set[int]],
    ignore_rules: List[Dict[str, Any]],
    deadline: date,
    include_specials: bool = False,
    subscribed_seasons: Optional[Dict[int, int]] = None,
) -> List[Dict[str, Any]]:
    """判定一部剧各季缺失。

    tmdb_episodes: {季: [{episode_number, air_date, name}]}
    existing: {季: {已有集号}}
    subscribed_seasons: 只查订阅中的季时 {季: 起始集}，季 0 表示全部季；
        为 None 表示全查。
    返回缺失季行列表（无缺失为空）。
    """
    rules = [r for r in ignore_rules if r["tmdb_id"] == str(tmdb_id)]
    if any(r["type"] == "show" for r in rules):
        return []
    ignored_seasons = {r["season"] for r in rules if r["type"] == "season"}
    from_episode = {r["season"]: r["start_episode"]
                    for r in rules if r["type"] == "from_episode"}

    rows: List[Dict[str, Any]] = []
    for season in sorted(tmdb_episodes):
        if season == 0 and not include_specials:
            continue
        if season in ignored_seasons:
            continue
        start_episode = from_episode.get(season, 1)
        if subscribed_seasons is not None:
            if season in subscribed_seasons:
                start_episode = max(start_episode, subscribed_seasons[season] or 1)
            elif 0 in subscribed_seasons:
                start_episode = max(start_episode, subscribed_seasons[0] or 1)
            else:
                continue
        aired: List[int] = []
        episode_names: Dict[int, str] = {}
        for episode in tmdb_episodes.get(season) or []:
            number = _as_int(episode.get("episode_number"))
            air_date = parse_air_date(episode.get("air_date"))
            if number <= 0 or air_date is None or air_date > deadline:
                continue
            aired.append(number)
            episode_names[number] = str(episode.get("name") or "")
        aired = sorted(set(aired))
        if not aired:
            continue
        have = {int(n) for n in (existing.get(season) or set()) if int(n) > 0}
        missing = [ep for ep in aired if ep >= start_episode and ep not in have]
        if not missing:
            continue
        rows.append({
            "season": season,
            "missing": missing,
            "aired": len(aired),
            "aired_episodes": aired,
            "existing_count": len(have & set(aired)),
            "whole_season": not (have & set(aired)),
            "latest_existing": max(have) if have else 0,
            "start_episode": start_episode,
            # 订阅从首个缺集起订，避免只缺尾集时整季重新检索
            "first_missing": missing[0],
            "subscribe_start_episode": missing[0],
            "episode_names": {str(ep): episode_names.get(ep, "") for ep in missing},
        })
    return rows


def collection_missing(
    parts: List[Dict[str, Any]],
    owned_tmdb_ids: Set[str],
    today: Optional[date] = None,
    ignore_rules: Optional[List[Dict[str, Any]]] = None,
    collection_id: str = "",
) -> List[Dict[str, Any]]:
    """合集缺片：已上映且库内没有的合集影片。未定档/未上映不算缺。

    永久忽略：type=collection 且 tmdb_id=合集 ID 时整合集不报；
    type=movie 且 tmdb_id=影片 ID 时该片不报。
    """
    rules = ignore_rules or []
    if collection_id and any(
            r.get("type") == "collection" and str(r.get("tmdb_id")) == str(collection_id)
            for r in rules):
        return []
    ignored_movies = {str(r.get("tmdb_id")) for r in rules if r.get("type") == "movie"}
    today = today or date.today()
    missing = []
    for part in parts or []:
        tmdb_id = str(part.get("tmdb_id") or "").strip()
        if not tmdb_id.isdigit() or tmdb_id in owned_tmdb_ids:
            continue
        if tmdb_id in ignored_movies:
            continue
        release = parse_air_date(part.get("release_date"))
        if release is None or release > today:
            continue
        missing.append({**part, "tmdb_id": tmdb_id})
    return missing


def cap_units(units: List[Dict[str, Any]], limit: int):
    """批量/自动动作总量护栏：返回 (本次处理, 被上限截断数)。limit 至少 1。"""
    limit = max(1, int(limit or 1))
    return list(units[:limit]), max(0, len(units) - limit)


def subscribe_start_episode(unit: Dict[str, Any]) -> int:
    """订阅起始集 = 首个缺集（剧集）；电影返回 0。"""
    if unit.get("kind") != "tv":
        return 0
    missing = unit.get("missing") or []
    if missing:
        return int(missing[0])
    return int(unit.get("first_missing") or unit.get("start_episode") or 1)


def apply_ignore_rule(units: List[Dict[str, Any]],
                      rule: Dict[str, Any]) -> List[Dict[str, Any]]:
    """把新忽略规则立即应用到当前报告（不等下次扫描）。返回新列表，不改原对象。"""
    rule_type = rule.get("type")
    tmdb_id = str(rule.get("tmdb_id") or "")
    season = _as_int(rule.get("season"))
    result: List[Dict[str, Any]] = []
    for unit in units or []:
        if rule_type == "show" and unit.get("kind") == "tv" \
                and str(unit.get("tmdb_id")) == tmdb_id:
            continue
        if rule_type == "season" and unit.get("kind") == "tv" \
                and str(unit.get("tmdb_id")) == tmdb_id \
                and _as_int(unit.get("season")) == season:
            continue
        if rule_type == "movie" and unit.get("kind") == "collection" \
                and str(unit.get("tmdb_id")) == tmdb_id:
            continue
        if rule_type == "collection" and unit.get("kind") == "collection" \
                and str(unit.get("collection_id") or "") == tmdb_id:
            continue
        if rule_type == "from_episode" and unit.get("kind") == "tv" \
                and str(unit.get("tmdb_id")) == tmdb_id \
                and _as_int(unit.get("season")) == season:
            start = max(1, _as_int(rule.get("start_episode"), 1))
            missing = [ep for ep in (unit.get("missing") or []) if int(ep) >= start]
            if not missing:
                continue
            unit = {**unit, "missing": missing, "start_episode": start,
                    "first_missing": missing[0],
                    "subscribe_start_episode": missing[0],
                    "whole_season": bool(unit.get("whole_season")) and missing[0] <= start}
        result.append(unit)
    return result


def _norm_title(text: str) -> str:
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", (text or "").lower())


def title_matches(unit_title: str, candidate_title: str, media_title: str = "") -> bool:
    """候选匹配校验：媒体标题相等/包含，或种子标题含完整片名短语，防标题搜索误配。"""
    unit = _norm_title(unit_title)
    if not unit:
        return False
    media = _norm_title(media_title)
    if media and (media == unit or unit in media or media in unit):
        return True
    return unit in _norm_title(candidate_title)


def title_spec(title: str) -> Dict[str, Any]:
    """从种子标题推断规格，用于候选展示与排序。"""
    text = title or ""
    height = 2160 if re.search(r"(?i)2160p|4k|uhd", text) else \
        1080 if re.search(r"(?i)1080[pi]", text) else \
        720 if re.search(r"(?i)720p", text) else 0
    codec = "H265" if re.search(r"(?i)hevc|x265|h\.?265", text) else \
        "AV1" if re.search(r"(?i)\bav1\b", text) else \
        "H264" if re.search(r"(?i)avc|x264|h\.?264", text) else ""
    score = 400 if height >= 1800 else 300 if height >= 1000 else \
        200 if height >= 700 else 100 if height else 0
    score += {"AV1": 40, "H265": 35, "H264": 10}.get(codec, 0)
    hdr = bool(re.search(r"(?i)hdr|dovi|dolby\s*vision|(?<![a-z])dv(?![a-z])", text))
    if hdr:
        score += 30
    cn_sub = bool(re.search(r"中字|中文|简中|繁中|chs|cht|特效", text, re.I))
    if cn_sub:
        score += 15
    source = "REMUX" if re.search(r"(?i)remux", text) else \
        "BluRay" if re.search(r"(?i)blu-?ray|bdrip", text) else \
        "WEB-DL" if re.search(r"(?i)web-?dl", text) else \
        "WEBRip" if re.search(r"(?i)web-?rip", text) else ""
    score += 20 if source == "REMUX" else 10 if source == "BluRay" else 0
    pack = bool(re.search(
        r"(?i)complete|season\s*pack|全集|整季|合集|S\d{1,2}\s*[-~]\s*S?\d{1,2}\b", text))
    return {
        "height": height,
        "resolution": f"{height}p" if height else "未知",
        "codec": codec, "hdr": hdr, "cn_sub": cn_sub,
        "source": source, "score": score, "pack": pack,
    }


class EmbyReader:
    """借 MoviePilot 已连接的 Emby 实例做只读访问。"""

    FIELDS = ("ProviderIds,ProductionYear,SeriesId,SeriesName,"
              "ParentIndexNumber,IndexNumber,IndexNumberEnd")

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
        self.apikey = apikey
        self._session = requests.Session()
        self._user_id = ""

    def _get(self, path: str, params: Optional[Dict[str, Any]] = None,
             timeout: int = 120) -> Any:
        query: Dict[str, Any] = {"api_key": self.apikey}
        query.update(params or {})
        resp = self._session.get(f"{self.host}{path}", params=query, timeout=timeout)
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
            if ctype not in ("movies", "tvshows", ""):
                continue
            result.append({
                "id": str(item.get("Id") or ""),
                "name": str(item.get("Name") or ""),
                "type": "电视剧" if ctype == "tvshows" else "电影",
                "collection_type": ctype,
            })
        return [lib for lib in result if lib["id"] and lib["name"]]

    def items(self, library: Dict[str, Any], item_types: str) -> List[Dict[str, Any]]:
        result: List[Dict[str, Any]] = []
        start = 0
        while True:
            payload = self._get(f"/Users/{self.user_id()}/Items", {
                "ParentId": library["id"], "Recursive": "true",
                "IncludeItemTypes": item_types, "Fields": self.FIELDS,
                "Limit": 1000, "StartIndex": start,
            }, timeout=180) or {}
            batch = payload.get("Items") or []
            result.extend(batch)
            start += len(batch)
            if not batch or start >= int(payload.get("TotalRecordCount") or 0):
                return result


def tmdb_id_of(item: Dict[str, Any]) -> str:
    provider_ids = item.get("ProviderIds") or {}
    value = str(provider_ids.get("Tmdb") or provider_ids.get("tmdb") or "").strip()
    return value if value.isdigit() else ""
