"""洗版管理扫描器：读取 Emby 媒体流规格，按画质阈值判定不达标条目。

只读访问媒体服务器，不移动、不删除、不替换任何文件；洗版动作由主类
把候选提交给 MoviePilot 下载链完成。
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests

from app.sdk.logging import logger
from app.sdk.services import MediaServerHelper

DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": False,
    "notify": True,
    "onlyonce": False,
    "libraries": [],
    "min_resolution": 1080,
    "require_codec": "",
    "min_bitrate_mbps": 0,
    "require_hdr": False,
    "require_cnsub": False,
    "min_channels": 0,
    "season_cap": 50,
    "scan_cron": "",
    "wash_cron": "",
    "max_candidates": 20,
    "downloader": "",
    "save_path": "",
    # 二级分类规则：每条对应一个 Emby 媒体库，整套覆盖全局画质要求；
    # 数值 0、编码空、开关关均表示该项不要求（不继承全局）。
    "category_rules": [],
}

RULE_KEYS = ("min_resolution", "require_codec", "min_bitrate_mbps",
             "require_hdr", "require_cnsub", "min_channels")

CN_TAGS = {"chi", "zho", "zh", "zh-cn", "zh-sg", "zh-hans", "chs", "cht", "cmn", "yue",
           "zh-tw", "zh-hk", "zh-hant", "chinese"}


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def normalize_category_rules(raw: Any) -> List[Dict[str, Any]]:
    """归一化二级分类规则：无库名的行丢弃，同库重复保留最后一条。"""
    if not isinstance(raw, list):
        return []
    by_library: Dict[str, Dict[str, Any]] = {}
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        library = str(entry.get("library") or "").strip()
        if not library:
            continue
        by_library[library] = {
            "library": library,
            "wash_enabled": bool(entry.get("wash_enabled", True)),
            "min_resolution": max(0, _as_int(entry.get("min_resolution"))),
            "require_codec": str(entry.get("require_codec") or "").strip().lower(),
            "min_bitrate_mbps": max(0.0, _as_float(entry.get("min_bitrate_mbps"))),
            "require_hdr": bool(entry.get("require_hdr")),
            "require_cnsub": bool(entry.get("require_cnsub")),
            "min_channels": max(0, _as_int(entry.get("min_channels"))),
        }
    return [by_library[name] for name in sorted(by_library)]


def effective_rule(config: Dict[str, Any], library_name: str) -> Dict[str, Any]:
    """条目所属库的生效规则：配了分类规则整套覆盖全局，否则用全局阈值。"""
    for rule in config.get("category_rules") or []:
        if rule.get("library") == library_name:
            return {"source": "category", "library": library_name,
                    "wash_enabled": bool(rule.get("wash_enabled", True)),
                    **{key: rule.get(key) for key in RULE_KEYS}}
    return {"source": "global", "library": library_name, "wash_enabled": True,
            **{key: config.get(key) for key in RULE_KEYS}}


def rule_summary(rule: Dict[str, Any]) -> str:
    """规则摘要，如「≥2160p · H265 · HDR · 中字」；无任何要求时明示。"""
    if not rule.get("wash_enabled", True):
        return "该分类不参与洗版"
    parts = []
    if _as_int(rule.get("min_resolution")):
        parts.append(f"≥{_as_int(rule.get('min_resolution'))}p")
    if rule.get("require_codec"):
        parts.append(str(rule["require_codec"]).upper())
    if _as_float(rule.get("min_bitrate_mbps")):
        parts.append(f"≥{_as_float(rule.get('min_bitrate_mbps')):g}Mbps")
    if rule.get("require_hdr"):
        parts.append("HDR")
    if rule.get("require_cnsub"):
        parts.append("中字")
    if _as_int(rule.get("min_channels")):
        parts.append(f"≥{_as_int(rule.get('min_channels'))}声道")
    return " · ".join(parts) if parts else "不设画质要求"


def normalize_config(config: Optional[dict]) -> Dict[str, Any]:
    raw = dict(config or {})
    libraries = raw.get("libraries") or []
    if isinstance(libraries, str):
        libraries = [x.strip() for x in libraries.split(",") if x.strip()]
    return {
        "enabled": bool(raw.get("enabled")),
        "notify": bool(raw.get("notify", True)),
        "onlyonce": bool(raw.get("onlyonce")),
        "libraries": [str(x) for x in libraries],
        "min_resolution": max(0, _as_int(raw.get("min_resolution"), 1080)),
        "require_codec": str(raw.get("require_codec") or "").strip().lower(),
        "min_bitrate_mbps": max(0.0, _as_float(raw.get("min_bitrate_mbps"))),
        "require_hdr": bool(raw.get("require_hdr")),
        "require_cnsub": bool(raw.get("require_cnsub")),
        "min_channels": max(0, _as_int(raw.get("min_channels"))),
        "season_cap": max(0, _as_int(raw.get("season_cap"), 50)),
        "scan_cron": str(raw.get("scan_cron") or "").strip(),
        "wash_cron": str(raw.get("wash_cron") or "").strip(),
        "max_candidates": min(50, max(1, _as_int(raw.get("max_candidates"), 20))),
        "downloader": str(raw.get("downloader") or "").strip(),
        "save_path": str(raw.get("save_path") or "").strip(),
        "category_rules": normalize_category_rules(raw.get("category_rules")),
    }


def threshold_hash(config: Dict[str, Any]) -> str:
    """全局阈值+分类规则的指纹，任一变化都使增量缓存失效、全量重检。"""
    payload = json.dumps(
        {**{k: config.get(k) for k in RULE_KEYS},
         "category_rules": normalize_category_rules(config.get("category_rules"))},
        sort_keys=True, ensure_ascii=False)
    return hashlib.md5(payload.encode()).hexdigest()[:12]


def resolution_label(height: int) -> str:
    if height >= 1800:
        return "2160p"
    if height >= 1000:
        return "1080p"
    if height >= 700:
        return "720p"
    if height >= 560:
        return "576p"
    return f"{height}p" if height else "未知"


def _codec_label(codec: str) -> str:
    value = (codec or "").lower()
    if value in ("hevc", "h265", "h.265"):
        return "H265"
    if value in ("h264", "avc"):
        return "H264"
    if value == "av1":
        return "AV1"
    if value == "vp9":
        return "VP9"
    return value.upper()


def extract_spec(item: Dict[str, Any]) -> Dict[str, Any]:
    """从 Emby 条目的媒体源/媒体流提取规格。"""
    sources = item.get("MediaSources") or []
    source = sources[0] if sources else {}
    streams = item.get("MediaStreams") or source.get("MediaStreams") or []
    videos = [s for s in streams if s.get("Type") == "Video"]
    video = max(videos, key=lambda s: _as_int(s.get("Height")), default={})
    audios = [s for s in streams if s.get("Type") == "Audio"]
    audio = next((s for s in audios if s.get("IsDefault")), audios[0] if audios else {})
    subs = [s for s in streams if s.get("Type") == "Subtitle"]
    height = _as_int(video.get("Height"))
    width = _as_int(video.get("Width"))
    bitrate = _as_int(source.get("Bitrate")) or _as_int(video.get("BitRate"))
    if not bitrate and source.get("Size") and item.get("RunTimeTicks"):
        seconds = _as_int(item.get("RunTimeTicks")) / 10_000_000
        if seconds > 0:
            bitrate = int(_as_int(source.get("Size")) * 8 / seconds)
    path = str(source.get("Path") or item.get("Path") or "")
    name = path.replace("\\", "/").rsplit("/", 1)[-1]
    if "?" in name:
        name = name.split("?", 1)[-1]
    range_text = f"{video.get('VideoRangeType') or ''} {video.get('VideoRange') or ''} {name}".upper()
    hdr = any(t in range_text for t in ("HDR", "DOVI", "DOLBYVISION", "HLG")) or bool(
        re.search(r"(?<![A-Z])DV(?![A-Z])", range_text))
    def _is_cn(stream: Dict[str, Any]) -> bool:
        lang = str(stream.get("Language") or "").strip().lower()
        title = f"{stream.get('Title') or ''}{stream.get('DisplayTitle') or ''}"
        return lang in CN_TAGS or any(h in title for h in ("中文", "中字", "简中", "繁中", "国语", "粤语"))
    return {
        "height": height,
        "width": width,
        "resolution": resolution_label(height),
        "codec": _codec_label(str(video.get("Codec") or "")),
        "bitrate_mbps": round(bitrate / 1_000_000, 2) if bitrate else 0,
        "hdr": hdr,
        "audio_codec": _codec_label(str(audio.get("Codec") or "")),
        "channels": _as_int(audio.get("Channels")),
        "cn_audio": any(_is_cn(s) for s in audios),
        "cn_sub": any(_is_cn(s) for s in subs),
        "size_gb": round(_as_int(source.get("Size")) / 1024 ** 3, 2),
        "file_name": name,
        "has_info": bool(height or video.get("Codec")),
    }


def judge(spec: Dict[str, Any], config: Dict[str, Any]) -> List[str]:
    """返回不达标原因列表，空列表表示达标；无媒体信息返回特殊标记。"""
    if not spec.get("has_info"):
        return ["无媒体信息"]
    reasons: List[str] = []
    min_res = _as_int(config.get("min_resolution"))
    if min_res and spec["height"] and spec["height"] < min_res * 0.9:
        reasons.append(f"分辨率 {spec['resolution']} < {min_res}p")
    require_codec = str(config.get("require_codec") or "").lower()
    if require_codec and spec["codec"].lower() != require_codec:
        reasons.append(f"编码 {spec['codec'] or '未知'} 非 {require_codec.upper()}")
    min_br = _as_float(config.get("min_bitrate_mbps"))
    if min_br and spec["bitrate_mbps"] and spec["bitrate_mbps"] < min_br:
        reasons.append(f"码率 {spec['bitrate_mbps']}Mbps < {min_br}Mbps")
    if config.get("require_hdr") and not spec["hdr"]:
        reasons.append("无 HDR/杜比视界")
    if config.get("require_cnsub") and not spec["cn_sub"]:
        reasons.append("无中文字幕")
    min_ch = _as_int(config.get("min_channels"))
    if min_ch and spec["channels"] and spec["channels"] < min_ch:
        reasons.append(f"声道 {spec['channels']} < {min_ch}")
    return reasons


def spec_score(spec: Dict[str, Any]) -> int:
    """粗略质量分，用于候选与现有规格比较。"""
    score = 0
    height = _as_int(spec.get("height"))
    score += 400 if height >= 1800 else 300 if height >= 1000 else 200 if height >= 700 else 100 if height else 0
    score += {"AV1": 40, "H265": 35, "VP9": 25, "H264": 10}.get(str(spec.get("codec") or ""), 0)
    if spec.get("hdr"):
        score += 30
    if spec.get("cn_sub"):
        score += 15
    score += min(40, int(_as_float(spec.get("bitrate_mbps")) * 2))
    return score


def title_spec(title: str) -> Dict[str, Any]:
    """从种子标题推断规格并评分。"""
    text = title or ""
    height = 2160 if re.search(r"(?i)2160p|4k|uhd", text) else \
        1080 if re.search(r"(?i)1080[pi]", text) else \
        720 if re.search(r"(?i)720p", text) else 0
    codec = "H265" if re.search(r"(?i)hevc|x265|h\.?265", text) else \
        "AV1" if re.search(r"(?i)\bav1\b", text) else \
        "H264" if re.search(r"(?i)avc|x264|h\.?264", text) else ""
    spec = {
        "height": height,
        "resolution": resolution_label(height),
        "codec": codec,
        "hdr": bool(re.search(r"(?i)hdr|dovi|dolby\s*vision|(?<![a-z])dv(?![a-z])", text)),
        "cn_sub": bool(re.search(r"中字|中文|简中|繁中|chs|cht|特效", text, re.I)),
        "bitrate_mbps": 0,
        "source": "REMUX" if re.search(r"(?i)remux", text) else
                  "BluRay" if re.search(r"(?i)blu-?ray|bdrip", text) else
                  "WEB-DL" if re.search(r"(?i)web-?dl", text) else
                  "WEBRip" if re.search(r"(?i)web-?rip", text) else "",
    }
    spec["score"] = spec_score(spec) + (20 if spec["source"] == "REMUX" else 10 if spec["source"] == "BluRay" else 0)
    return spec


def _norm_title(text: str) -> str:
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", (text or "").lower())


def title_matches(unit_title: str, candidate_title: str, media_title: str = "") -> bool:
    """候选匹配校验：媒体标题相等/包含，或种子标题含完整剧名短语，防止标题搜索误配。"""
    unit = _norm_title(unit_title)
    if not unit:
        return False
    media = _norm_title(media_title)
    if media and (media == unit or unit in media or media in unit):
        return True
    return unit in _norm_title(candidate_title)


class EmbyReader:
    """借 MoviePilot 已连接的 Emby 实例做只读访问。"""

    FIELDS = ("Path,ProviderIds,MediaSources,MediaStreams,ProductionYear,"
              "RunTimeTicks,SeriesName,SeriesId,ParentIndexNumber,IndexNumber,DateModified")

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

    def _get(self, path: str, params: Optional[Dict[str, Any]] = None, timeout: int = 120) -> Any:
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

    def items(self, library: Dict[str, Any]) -> List[Dict[str, Any]]:
        types = "Episode" if library["collection_type"] == "tvshows" else "Movie"
        result: List[Dict[str, Any]] = []
        start = 0
        while True:
            payload = self._get(f"/Users/{self.user_id()}/Items", {
                "ParentId": library["id"], "Recursive": "true",
                "IncludeItemTypes": types, "Fields": self.FIELDS,
                "Limit": 500, "StartIndex": start,
            }, timeout=180) or {}
            batch = payload.get("Items") or []
            result.extend(batch)
            start += len(batch)
            if not batch or start >= int(payload.get("TotalRecordCount") or 0):
                return result


def fingerprint(item: Dict[str, Any], spec: Dict[str, Any]) -> str:
    sources = item.get("MediaSources") or []
    size = _as_int((sources[0] or {}).get("Size")) if sources else 0
    raw = f"{item.get('Id')}|{size}|{item.get('DateModified') or ''}|{spec.get('file_name')}"
    return hashlib.md5(raw.encode()).hexdigest()[:16]
