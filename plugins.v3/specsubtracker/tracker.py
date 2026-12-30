"""特效字幕记录核心逻辑：DownloadAdded 载荷解析、映射合并与统计。

纯函数模块，不依赖 MoviePilot 运行时，便于单测。映射语义：记录表达
「该媒体/季集曾经由 MP 下载过特效字幕版本」（证明是特效），供洗版
判定保护存量；非特效下载不删除已有记录——多版本共存、下载失败、
整理未入库时误删都会把已知特效打回未知，而误报代价只是候选需更高
分才能判升级。观测计数（observed/hit 来源分布）单独累计，用于量
标签独有占比，分母为监听期间全部 DownloadAdded。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

SPEC_KEYWORD = "特效"
HIT_FIELDS = ("title", "description", "labels")
DEFAULT_MAX_RECORDS = 2000


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _text(value: Any) -> str:
    return str(value or "").strip()


def _labels_text(labels: Any) -> str:
    if isinstance(labels, (list, tuple, set)):
        return " ".join(str(x) for x in labels if x)
    return _text(labels)


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def detect_hits(title: str, description: str, labels: Any) -> List[str]:
    """特效命中来源字段列表（title/description/labels 子集，顺序固定）。"""
    hits = []
    if SPEC_KEYWORD in _text(title):
        hits.append("title")
    if SPEC_KEYWORD in _text(description):
        hits.append("description")
    if SPEC_KEYWORD in _labels_text(labels):
        hits.append("labels")
    return hits


def _kind_of(media_info: Any, meta_info: Any) -> str:
    for obj in (media_info, meta_info):
        raw = _text(_get(obj, "type")).lower()
        if raw in ("tv", "电视剧", "剧集"):
            return "tv"
        if raw in ("movie", "电影"):
            return "movie"
    # 无类型时按季集信息推断：有季号视为剧集
    if _get(meta_info, "season_list") or _get(meta_info, "begin_season"):
        return "tv"
    return "movie"


def _tmdb_id(media_info: Any, meta_info: Any, torrent_info: Any) -> str:
    for obj in (media_info, meta_info, torrent_info):
        value = _get(obj, "tmdb_id")
        if value and str(value).isdigit():
            return str(value)
    for obj in (media_info, meta_info, torrent_info):
        source = _text(_get(obj, "media_source")).lower()
        media_id = _text(_get(obj, "media_id"))
        if media_id.isdigit() and source in ("", "tmdb", "themoviedb"):
            return media_id
    return ""


def _seasons(meta_info: Any, media_info: Any) -> List[int]:
    seasons = _get(meta_info, "season_list")
    if seasons:
        return sorted({int(s) for s in seasons if _as_int(s) or str(s) == "0"})
    begin = _get(meta_info, "begin_season")
    if begin is not None:
        end = _get(meta_info, "end_season")
        if end is not None and _as_int(end) >= _as_int(begin):
            return list(range(_as_int(begin), _as_int(end) + 1))
        return [_as_int(begin)]
    season = _get(media_info, "season")
    if season is not None:
        return [_as_int(season)]
    return []


def _episodes(payload: Dict[str, Any], meta_info: Any) -> List[int]:
    raw = payload.get("episodes")
    if raw:
        eps = sorted({_as_int(e) for e in raw if _as_int(e) > 0})
        if eps:
            return eps
    raw = _get(meta_info, "episode_list")
    if raw:
        eps = sorted({_as_int(e) for e in raw if _as_int(e) > 0})
        if eps:
            return eps
    begin, end = _get(meta_info, "begin_episode"), _get(meta_info, "end_episode")
    if begin is not None and _as_int(begin) > 0:
        if end is not None and _as_int(end) >= _as_int(begin):
            return list(range(_as_int(begin), _as_int(end) + 1))
        return [_as_int(begin)]
    return []


def parse_download_event(data: Any) -> Optional[Dict[str, Any]]:
    """解析 DownloadAdded 载荷（dict 或 schema 对象）为观测结果。

    返回 None 表示载荷不可用（无 context/torrent_info）；否则返回
    {hits, tmdb_id, kind, seasons, episodes, title, username, site_name}。
    只读 title/description/labels/site_name，绝不触碰 cookie 等字段。
    """
    if data is None:
        return None
    context = _get(data, "context")
    torrent = _get(context, "torrent_info")
    if torrent is None:
        return None
    media_info = _get(context, "media_info")
    meta_info = _get(context, "meta_info")
    title = _text(_get(torrent, "title"))
    hits = detect_hits(title, _text(_get(torrent, "description")),
                       _get(torrent, "labels"))
    kind = _kind_of(media_info, meta_info)
    payload = data if isinstance(data, dict) else {}
    return {
        "hits": hits,
        "tmdb_id": _tmdb_id(media_info, meta_info, torrent),
        "kind": kind,
        "media_title": _text(_get(media_info, "title")) or _text(_get(meta_info, "name")),
        "seasons": _seasons(meta_info, media_info) if kind == "tv" else [],
        "episodes": _episodes(payload, meta_info) if kind == "tv" else [],
        "title": title,
        "username": _text(_get(data, "username")),
        "site_name": _text(_get(torrent, "site_name")),
    }


def record_key(tmdb_id: str, kind: str, season: int) -> str:
    return f"{kind}:{tmdb_id}:{season if kind == 'tv' else 0}"


def build_records(obs: Dict[str, Any], now: Optional[str] = None) -> List[Dict[str, Any]]:
    """观测结果 → 映射记录列表（多季展开为每季一条；无 TMDB 身份不记录）。"""
    if not obs.get("hits") or not obs.get("tmdb_id"):
        return []
    now = now or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    kind = obs["kind"]
    seasons = obs.get("seasons") or ([1] if kind == "tv" else [0])
    episodes = obs.get("episodes") or []
    records = []
    for season in seasons:
        records.append({
            "key": record_key(obs["tmdb_id"], kind, season),
            "tmdb_id": obs["tmdb_id"],
            "kind": kind,
            "season": season if kind == "tv" else 0,
            # episodes 空 = 整季/整部范围（合集包或电影）
            "episodes": list(episodes) if kind == "tv" else [],
            "scope": "episodes" if (kind == "tv" and episodes) else
                     ("season" if kind == "tv" else "movie"),
            "hit_fields": list(obs["hits"]),
            "media_title": obs.get("media_title", ""),
            "torrent_title": obs.get("title", "")[:200],
            "site_name": obs.get("site_name", ""),
            "username": obs.get("username", ""),
            "count": 1,
            "first_at": now,
            "updated_at": now,
        })
    return records


def merge_records(existing: List[Dict[str, Any]],
                  new_records: List[Dict[str, Any]],
                  max_records: int = DEFAULT_MAX_RECORDS) -> List[Dict[str, Any]]:
    """合并映射：同键集数取并集、命中来源取并集、整季范围吸收单集。

    最新记录排最前；超上限按 updated_at 淘汰最旧。
    """
    by_key: Dict[str, Dict[str, Any]] = {}
    for record in existing or []:
        if isinstance(record, dict) and record.get("key"):
            by_key[record["key"]] = dict(record)
    for record in new_records or []:
        key = record["key"]
        old = by_key.get(key)
        if not old:
            by_key[key] = dict(record)
            continue
        merged = dict(old)
        if old.get("scope") in ("season", "movie") or record.get("scope") in ("season", "movie"):
            merged["episodes"] = []
            merged["scope"] = record["scope"] if record.get("scope") in ("season", "movie") else old["scope"]
        else:
            merged["episodes"] = sorted(set(old.get("episodes") or [])
                                         | set(record.get("episodes") or []))
            merged["scope"] = "episodes"
        merged["hit_fields"] = [f for f in HIT_FIELDS
                                if f in set(old.get("hit_fields") or [])
                                | set(record.get("hit_fields") or [])]
        merged["count"] = _as_int(old.get("count"), 1) + 1
        merged["updated_at"] = record.get("updated_at") or old.get("updated_at", "")
        for field in ("media_title", "torrent_title", "site_name", "username"):
            if record.get(field):
                merged[field] = record[field]
        by_key[key] = merged
    records = sorted(by_key.values(),
                       key=lambda r: r.get("updated_at") or "", reverse=True)
    cap = max(1, _as_int(max_records, DEFAULT_MAX_RECORDS))
    return records[:cap]


def empty_stats() -> Dict[str, Any]:
    return {"observed": 0, "hits": 0, "hit_title": 0, "hit_description": 0,
            "hit_labels": 0, "labels_only": 0, "description_only": 0,
            "title_only": 0, "hits_without_tmdb": 0, "since": "", "last_at": ""}


def update_stats(stats: Optional[Dict[str, Any]], obs: Dict[str, Any],
                 now: Optional[str] = None) -> Dict[str, Any]:
    """累计观测计数：分母=全部 DownloadAdded，来源分布量标签独有占比。"""
    result = {**empty_stats(), **(stats or {})}
    now = now or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    result["observed"] = _as_int(result.get("observed")) + 1
    if not result.get("since"):
        result["since"] = now
    result["last_at"] = now
    hits = obs.get("hits") or []
    if hits:
        result["hits"] = _as_int(result.get("hits")) + 1
        for field in hits:
            result[f"hit_{field}"] = _as_int(result.get(f"hit_{field}")) + 1
        if hits == ["labels"]:
            result["labels_only"] = _as_int(result.get("labels_only")) + 1
        elif hits == ["description"]:
            result["description_only"] = _as_int(result.get("description_only")) + 1
        elif hits == ["title"]:
            result["title_only"] = _as_int(result.get("title_only")) + 1
        if not obs.get("tmdb_id"):
            result["hits_without_tmdb"] = _as_int(result.get("hits_without_tmdb")) + 1
    return result


def summarize(records: List[Dict[str, Any]],
              stats: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    stats = {**empty_stats(), **(stats or {})}
    records = [r for r in records or [] if isinstance(r, dict)]
    return {
        "record_count": len(records),
        "movie_count": sum(1 for r in records if r.get("kind") == "movie"),
        "tv_count": sum(1 for r in records if r.get("kind") == "tv"),
        "stats": stats,
        "labels_only_ratio": (round(stats["labels_only"] / stats["hits"], 4)
                              if stats["hits"] else 0),
    }
