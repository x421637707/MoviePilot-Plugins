"""洗版管理扫描器：读取 Emby 媒体流规格，按画质阈值判定不达标条目。

只读访问媒体服务器，不移动、不删除、不替换任何文件；洗版动作由主类
把候选提交给 MoviePilot 下载链完成。
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from datetime import datetime, timedelta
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
    # 特效字幕加分（对齐 MP 洗版规则 SPECSUB 最高档的折中权重）：
    # 候选与库内已知特效同口径计分，影响排序与 upgrade 判定；
    # 不进库内 judge、不新增不达标；0=关加分，钳制 0-200。
    # 特效候选同时得中字分（特效字幕本身是中字）。
    "specsub_bonus": 80,
    # Muvyo 扫描维度补充（全局生效，默认关/不限）：体积上限、最低音轨数、
    # 无字幕轨视为不达标。体积超限候选在搜索/一键时自动过滤。
    "max_movie_size_gb": 0,
    "max_episode_size_gb": 0,
    "min_audio_tracks": 0,
    "require_subtitle": False,
    "season_cap": 50,
    # 批量/定时单次提交总量上限（护栏，钳制 1-200，不允许 0=不限）；
    # 超出部分明示截断、留待下次。
    "batch_wash_limit": 20,
    "auto_wash_limit": 20,
    # 提交成功后跳过窗口（天）：窗口内不重复提交，过期可重试；0=不设窗口。
    "retry_window_days": 7,
    # 完结剧整季洗版：默认关；开启后已完结剧优先整季包候选且不按集过滤。
    "whole_season_wash": False,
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
EXTRA_RULE_KEYS = ("max_movie_size_gb", "max_episode_size_gb",
                   "min_audio_tracks", "require_subtitle")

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
            # 候选侧硬门槛（默认关，旧规则缺字段按关）：开启的库只提交
            # 特效字幕候选；不进 judge、不判定存量、不新增不达标。
            "require_specsub": bool(entry.get("require_specsub")),
        }
    return [by_library[name] for name in sorted(by_library)]


def effective_rule(config: Dict[str, Any], library_name: str) -> Dict[str, Any]:
    """条目所属库的生效规则：配了分类规则整套覆盖全局，否则用全局阈值。"""
    extras = {key: config.get(key) for key in EXTRA_RULE_KEYS}
    for rule in config.get("category_rules") or []:
        if rule.get("library") == library_name:
            return {"source": "category", "library": library_name,
                    "wash_enabled": bool(rule.get("wash_enabled", True)),
                    "require_specsub": bool(rule.get("require_specsub")),
                    **{key: rule.get(key) for key in RULE_KEYS}, **extras}
    return {"source": "global", "library": library_name, "wash_enabled": True,
            "require_specsub": False,
            **{key: config.get(key) for key in RULE_KEYS}, **extras}


def unit_require_specsub(config: Dict[str, Any], unit: Dict[str, Any]) -> bool:
    """单元是否受分类规则「候选必须特效字幕」硬门槛约束。

    按当前配置实时算（不依赖扫描时快照）：单元所属任一库的分类规则
    开了 require_specsub 且参与洗版即生效——多库合并单元只要有一库
    要求，非特效候选就满足不了该库。全局无此开关（仅分类级）。
    """
    libraries = set(unit.get("libraries") or [])
    if unit.get("library"):
        libraries.add(unit["library"])
    if unit.get("rule_library"):
        libraries.add(unit["rule_library"])
    for rule in normalize_category_rules(config.get("category_rules")):
        if (rule["library"] in libraries and rule["wash_enabled"]
                and rule["require_specsub"]):
            return True
    return False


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
    if rule.get("require_specsub"):
        parts.append("候选须特效字幕")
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
        "specsub_bonus": min(200, max(0, _as_int(raw.get("specsub_bonus"), 80))),
        "max_movie_size_gb": max(0.0, _as_float(raw.get("max_movie_size_gb"))),
        "max_episode_size_gb": max(0.0, _as_float(raw.get("max_episode_size_gb"))),
        "min_audio_tracks": max(0, _as_int(raw.get("min_audio_tracks"))),
        "require_subtitle": bool(raw.get("require_subtitle")),
        "season_cap": max(0, _as_int(raw.get("season_cap"), 50)),
        "batch_wash_limit": min(200, max(1, _as_int(raw.get("batch_wash_limit"), 20))),
        "auto_wash_limit": min(200, max(1, _as_int(raw.get("auto_wash_limit"), 20))),
        "retry_window_days": min(90, max(0, _as_int(raw.get("retry_window_days"), 7))),
        "whole_season_wash": bool(raw.get("whole_season_wash")),
        "scan_cron": str(raw.get("scan_cron") or "").strip(),
        "wash_cron": str(raw.get("wash_cron") or "").strip(),
        "max_candidates": min(50, max(1, _as_int(raw.get("max_candidates"), 20))),
        "downloader": str(raw.get("downloader") or "").strip(),
        "save_path": str(raw.get("save_path") or "").strip(),
        "category_rules": normalize_category_rules(raw.get("category_rules")),
    }


def threshold_hash(config: Dict[str, Any]) -> str:
    """全局阈值+分类规则的指纹，任一变化都使增量缓存失效、全量重检。

    judge_v 是判定逻辑版本：v2 起分辨率宽高任一达标即算该档（修宽银幕
    误判），升级后旧缓存结论作废、全量重检一次。
    """
    payload = json.dumps(
        {**{k: config.get(k) for k in RULE_KEYS + EXTRA_RULE_KEYS},
         "judge_v": 2,
         "category_rules": normalize_category_rules(config.get("category_rules"))},
        sort_keys=True, ensure_ascii=False)
    return hashlib.md5(payload.encode()).hexdigest()[:12]


# 分辨率档位（名义 p 值）。横屏宽银幕高度被裁切（1920×804 是 1080p 档），
# 只看高度会误判；判定改为宽高任一达标即算该档。竖屏则以短边（宽）为
# p 值基准、长边需达到 16:9 全幅高度才算该档，避免 1080×1920 被算 2160p。
RESOLUTION_TIERS = (2160, 1440, 1080, 720, 576)


def resolution_tier(height: int, width: int = 0) -> int:
    """宽高归一到名义分辨率档位，0 表示未知。"""
    height, width = _as_int(height), _as_int(width)
    if not height and not width:
        return 0
    for tier in RESOLUTION_TIERS:
        if meets_resolution(height, width, tier, label_tolerance=True):
            return tier
    return min(height, width) if height and width else height or width


def meets_resolution(height: int, width: int, min_res: int,
                     label_tolerance: bool = False) -> bool:
    """是否达到 min_res 档：宽高任一达标即算（竖屏按短边/全幅长边）。

    判定容差 0.9（与旧版一致，容忍轻微裁切）；标签分档容差更宽，
    只用于显示名义档位。
    """
    height, width, min_res = _as_int(height), _as_int(width), _as_int(min_res)
    if not min_res:
        return True
    if not height and not width:
        return False
    factor = 0.84 if label_tolerance else 0.9
    short_req = min_res * factor
    long_req = min_res * 16 / 9 * factor
    if width and height and height > width:
        # 竖屏：宽是短边（p 值），高需达 16:9 全幅才算该档
        return width >= short_req or height >= long_req
    return height >= short_req or width >= long_req


def resolution_label(height: int, width: int = 0) -> str:
    tier = resolution_tier(height, width)
    if tier in RESOLUTION_TIERS:
        return f"{tier}p"
    return f"{tier}p" if tier else "未知"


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
    video = max(videos,
                key=lambda s: _as_int(s.get("Width")) * _as_int(s.get("Height")),
                default={})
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
    # 库内已知特效信号（只证明是、不证明不是）：文件名含特效、字幕轨
    # Title/DisplayTitle 含特效。映射信号在 annotate_unit_specsub 合并。
    # 不改 cn_sub/judge 口径，只供评分与标示，避免存量判定被牵动。
    specsub_sources = []
    if "特效" in name:
        specsub_sources.append("filename")
    if any("特效" in f"{s.get('Title') or ''}{s.get('DisplayTitle') or ''}"
           for s in subs):
        specsub_sources.append("subtitle_title")
    return {
        "height": height,
        "width": width,
        "resolution": resolution_label(height, width),
        "codec": _codec_label(str(video.get("Codec") or "")),
        "bitrate_mbps": round(bitrate / 1_000_000, 2) if bitrate else 0,
        "hdr": hdr,
        "audio_codec": _codec_label(str(audio.get("Codec") or "")),
        "channels": _as_int(audio.get("Channels")),
        "cn_audio": any(_is_cn(s) for s in audios),
        "cn_sub": any(_is_cn(s) for s in subs),
        "specsub": bool(specsub_sources),
        "specsub_sources": specsub_sources,
        "audio_tracks": len(audios),
        "subtitle_tracks": len(subs),
        "size_gb": round(_as_int(source.get("Size")) / 1024 ** 3, 2),
        "file_name": name,
        "has_info": bool(height or width or video.get("Codec")),
    }


def judge(spec: Dict[str, Any], config: Dict[str, Any],
          kind: str = "movie") -> List[str]:
    """返回不达标原因列表，空列表表示达标；无媒体信息返回特殊标记。"""
    if not spec.get("has_info"):
        return ["无媒体信息"]
    reasons: List[str] = []
    min_res = _as_int(config.get("min_resolution"))
    if min_res and (spec.get("height") or spec.get("width")) and not meets_resolution(
            spec.get("height"), spec.get("width"), min_res):
        dims = (f"（{spec['width']}×{spec['height']}）"
                if spec.get("width") and spec.get("height") else "")
        reasons.append(f"分辨率 {spec['resolution']}{dims} < {min_res}p")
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
    size_cap = _as_float(config.get("max_episode_size_gb" if kind == "tv"
                                    else "max_movie_size_gb"))
    if size_cap and spec.get("size_gb") and spec["size_gb"] > size_cap:
        reasons.append(f"体积 {spec['size_gb']}GB 超上限 {size_cap:g}GB")
    min_tracks = _as_int(config.get("min_audio_tracks"))
    if min_tracks and _as_int(spec.get("audio_tracks")) < min_tracks:
        reasons.append(f"音轨 {spec.get('audio_tracks', 0)} < {min_tracks}")
    if config.get("require_subtitle") and not _as_int(spec.get("subtitle_tracks")):
        reasons.append("无字幕轨")
    return reasons


def spec_score(spec: Dict[str, Any], specsub_bonus: int = 80) -> int:
    """粗略质量分，用于候选与现有规格比较。

    库内规格（extract_spec）带 specsub 信号（文件名/字幕轨标题，
    映射信号在 annotate_unit_specsub 合并），与候选同口径计
    +specsub_bonus（默认 80，可配 0-200，0=关），保护特效存量
    不被非特效候选轻易判 upgrade 覆盖；库内无 gz_official/
    high_bitrate/dv 字段，HDR 合并布尔按 +30。候选规格
    （title_spec）另带 GZ 官种 +30、高码 +20、DV +40/HDR +30
    取高不叠加。特效候选同时得中字 +15（特效字幕本身是中字，
    与审计权重测算 300+80+15=395 的口径一致）。
    """
    score = 0
    tier = resolution_tier(spec.get("height"), spec.get("width"))
    score += {2160: 400, 1440: 350, 1080: 300, 720: 200, 576: 120}.get(
        tier, 100 if tier else 0)
    score += {"AV1": 40, "H265": 35, "VP9": 25, "H264": 10}.get(str(spec.get("codec") or ""), 0)
    if spec.get("dv"):
        score += 40
    elif spec.get("hdr"):
        score += 30
    if spec.get("cn_sub"):
        score += 15
    if spec.get("specsub"):
        score += min(200, max(0, _as_int(specsub_bonus, 80)))
    if spec.get("gz_official"):
        score += 30
    if spec.get("high_bitrate"):
        score += 20
    score += min(40, int(_as_float(spec.get("bitrate_mbps")) * 2))
    return score


def _labels_text(labels: Any) -> str:
    if isinstance(labels, (list, tuple, set)):
        return " ".join(str(x) for x in labels if x)
    return str(labels or "")


def title_spec(title: str, description: str = "", labels: Any = None,
               specsub_bonus: int = 80) -> Dict[str, Any]:
    """从种子标题+副标题+标签推断规格并评分（对齐 MP 过滤规则匹配面）。

    旧签名 title_spec(title) 保持兼容。标签信号口径按 MP 规则实查：
    SPECSUB=文本含「特效」（标题/副标题/标签任一）；GZ 官种只看
    labels 含官方/官种/官组；high 高码=HQ/高码且不含 EDR；
    DV 与 HDR 分开识别（hdr 字段保留合并语义兼容旧调用）。
    """
    labels_text = _labels_text(labels)
    text = " ".join(x for x in (title or "", description or "", labels_text) if x)
    height = 2160 if re.search(r"(?i)2160p|4k|uhd", text) else \
        1440 if re.search(r"(?i)1440p|2k", text) else \
        1080 if re.search(r"(?i)1080[pi]", text) else \
        720 if re.search(r"(?i)720p", text) else \
        576 if re.search(r"(?i)576[pi]|480p", text) else 0
    codec = "H265" if re.search(r"(?i)hevc|x265|h\.?265", text) else \
        "AV1" if re.search(r"(?i)\bav1\b", text) else \
        "H264" if re.search(r"(?i)avc|x264|h\.?264", text) else ""
    dv = bool(re.search(r"(?i)dovi|dolby\s*vision|杜比视界|(?<![a-z])dv(?![a-z])", text))
    hdr_only = bool(re.search(r"(?i)hdr|hlg", text))
    spec = {
        "height": height,
        "resolution": resolution_label(height),
        "codec": codec,
        "dv": dv,
        "hdr": dv or hdr_only,
        "cn_sub": bool(re.search(r"中字|中文|简中|繁中|chs|cht|特效", text, re.I)),
        "specsub": "特效" in text,
        "gz_official": any(k in labels_text for k in ("官方", "官种", "官组")),
        "high_bitrate": bool(re.search(r"(?<![A-Za-z])HQ(?![A-Za-z])|高码", text))
                        and not re.search(r"(?i)(?<![a-z])edr(?![a-z])", text),
        "bitrate_mbps": 0,
        "source": "REMUX" if re.search(r"(?i)remux", text) else
                  "BluRay" if re.search(r"(?i)blu-?ray|bdrip", text) else
                  "WEB-DL" if re.search(r"(?i)web-?dl", text) else
                  "WEBRip" if re.search(r"(?i)web-?rip", text) else "",
    }
    spec["score"] = spec_score(spec, specsub_bonus) + (20 if spec["source"] == "REMUX" else 10 if spec["source"] == "BluRay" else 0)
    return spec


def _norm_title(text: str) -> str:
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", (text or "").lower())


def title_matches(unit_title: str, candidate_title: str, media_title: str = "") -> bool:
    """候选匹配校验，防止标题搜索误配（如 Running Man 搜出 The Running Man）。

    媒体标题须与单元标题归一化后完全相等才算命中（包含不算，繁花≠繁花似锦）；
    种子标题须以完整片名开头（容忍字幕组括号前缀与年份前缀），中文片名
    也可作为独立词出现在标题中部（前后不能连着其他汉字）。
    """
    unit = _norm_title(unit_title)
    if not unit:
        return False
    if media_title and _norm_title(media_title) == unit:
        return True
    text = candidate_title or ""
    # 去掉字幕组/站点括号前缀
    text = re.sub(r"^\s*(\[[^\]]*\]|【[^】]*】|\([^)]*\)|（[^）]*）)\s*", "", text)
    unit_tokens = re.findall(r"[0-9a-z]+|[\u4e00-\u9fff]+", (unit_title or "").lower())
    cand_tokens = re.findall(r"[0-9a-z]+|[\u4e00-\u9fff]+", text.lower())
    if cand_tokens and re.fullmatch(r"(19|20)\d{2}", cand_tokens[0]):
        cand_tokens = cand_tokens[1:]
    if not unit_tokens or not cand_tokens:
        return False
    # 种子标题以完整片名（逐词相等）开头：Running Man S01E01 ✓，
    # The Running Man ✗，繁花似锦 ✗（整词不等），繁花 Blossoms ✓
    if cand_tokens[:len(unit_tokens)] == unit_tokens:
        return True
    # 中文片名可作为独立词出现在标题中部（Blossoms Shanghai 繁花 2023）
    if re.search(r"[\u4e00-\u9fff]", unit_title or ""):
        joined = " ".join(cand_tokens)
        return " ".join(unit_tokens) in joined.split(" ") or any(
            cand_tokens[i:i + len(unit_tokens)] == unit_tokens
            for i in range(len(cand_tokens) - len(unit_tokens) + 1))
    return False


def is_season_pack(title: str, season: int = 0) -> bool:
    """候选标题是否像整季包：Sxx 后不跟集号、Season x、全集/整季/Complete。

    只作启发式偏好信号（完结整季洗版开启时优先、且不按集过滤提交），
    不单独决定提交——仍需评分更优与做种等原有条件。
    """
    text = title or ""
    if re.search(r"(?i)\bS\d{1,2}E\d{1,3}\b", text):
        return False  # 明确单集/多集标记，不是整季包
    if re.search(r"全集|整季|全季|全\d+集", text):
        return True
    if re.search(r"(?i)\bcomplete\b.*\b(season|series)\b|\bseason\s*pack\b", text):
        return True
    if season:
        if re.search(rf"(?i)\bS0?{int(season)}\b(?!\s*E\d)", text):
            return True
        if re.search(rf"(?i)\bSeason\s*0?{int(season)}\b", text):
            return True
        if re.search(rf"第\s*{int(season)}\s*季", text):
            return True
    return bool(re.search(r"(?i)\bS\d{1,2}\b(?!\s*E\d)|\bSeason\s*\d{1,2}\b", text))


def title_season(title: str) -> int:
    """种子标题里明确标注的季号（Sxx/Season x/第x季），无标注返回 0。"""
    text = title or ""
    match = re.search(r"(?i)\bS(\d{1,2})(?:E\d{1,3})?\b", text)
    if match:
        return int(match.group(1))
    match = re.search(r"(?i)\bSeason\s*(\d{1,2})\b", text)
    if match:
        return int(match.group(1))
    match = re.search(r"第\s*(\d{1,2})\s*季", text)
    if match:
        return int(match.group(1))
    cn = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
          "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
    match = re.search(r"第\s*([一二三四五六七八九十])\s*季", text)
    return cn.get(match.group(1), 0) if match else 0


SPECSUB_SOURCE_LABELS = {"filename": "文件名", "subtitle_title": "字幕轨标题",
                         "tracker": "下载记录"}


def mapping_hit(records: Any, tmdb_id: Any, kind: str, season: Any,
                episodes: Any = None) -> bool:
    """特效字幕记录插件映射是否命中该媒体/季集。

    记录格式（SpecSubTracker）：{tmdb_id, kind, season, episodes, scope}，
    episodes 空表示整季/整部范围。单元集数为空时按整季命中；记录集数
    与单元不达标集数有交集即命中（该季至少一集已知特效，保护整单元）。
    数据形态异常一律不命中（fail-open，不新增不达标、不误判升级）。
    """
    if not tmdb_id or not isinstance(records, list):
        return False
    season = _as_int(season)
    unit_eps = {_as_int(e) for e in episodes or [] if _as_int(e) > 0}
    for record in records:
        if not isinstance(record, dict):
            continue
        if str(record.get("tmdb_id") or "") != str(tmdb_id):
            continue
        if str(record.get("kind") or "") != kind:
            continue
        if kind == "tv" and _as_int(record.get("season")) != season:
            continue
        record_eps = {_as_int(e) for e in record.get("episodes") or []
                      if _as_int(e) > 0}
        if not record_eps or not unit_eps or record_eps & unit_eps:
            return True
    return False


def annotate_unit_specsub(unit: Dict[str, Any], records: Any,
                          specsub_bonus: int = 80) -> Dict[str, Any]:
    """给单元副本标注库内已知特效三信号并校正评分（不改存档）。

    来源：文件名含特效 / 字幕轨标题含特效（扫描 spec 携带，旧报告
    只有文件名可补判）/ 特效字幕记录映射命中。库内已知特效时评分
    计入 specsub_bonus（与候选同口径），使非特效候选不轻易判
    upgrade 覆盖特效存量；已计入扫描评分的不重复加。
    """
    result = dict(unit or {})
    spec = dict(result.get("spec") or {})
    sources = [s for s in spec.get("specsub_sources") or []
               if s in SPECSUB_SOURCE_LABELS]
    if "特效" in str(spec.get("file_name") or "") and "filename" not in sources:
        sources.insert(0, "filename")
    already_scored = bool(spec.get("specsub"))
    if mapping_hit(records, result.get("tmdb_id"), str(result.get("kind") or ""),
                   result.get("season"), result.get("episodes")):
        if "tracker" not in sources:
            sources.append("tracker")
    known = bool(sources)
    result["specsub_known"] = known
    result["specsub_sources"] = sources
    result["specsub_source_labels"] = [SPECSUB_SOURCE_LABELS[s] for s in sources]
    if known and not already_scored:
        bonus = min(200, max(0, _as_int(specsub_bonus, 80)))
        result["score"] = _as_int(result.get("score")) + bonus
        spec["specsub"] = True
        spec["specsub_sources"] = sources
        result["spec"] = spec
    return result


def cap_units(units: List[Dict[str, Any]], limit: int):
    """批量上限截断：返回 (本次处理, 超出上限数)。"""
    limit = max(1, _as_int(limit, 20))
    return units[:limit], max(0, len(units) - limit)


def _parse_time(text: Any) -> Optional[datetime]:
    try:
        return datetime.strptime(str(text or ""), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def unit_wash_state(history: List[Dict[str, Any]], unit_key: str,
                    window_days: int, now: Optional[datetime] = None) -> Dict[str, Any]:
    """单元洗版状态：最近一次记录 + 提交冷却窗口。

    state: none（无记录）/ recent_submitted（窗口内已提交，跳过）/
    submitted_expired（已提交但过窗口，可重试）/ failed / skipped。
    旧版 submitted 永久跳过，v1.2.0 起改为有界窗口（默认 7 天）。
    """
    now = now or datetime.now()
    records = [h for h in history or [] if h.get("unit_key") == unit_key]
    if not records:
        return {"state": "none", "last_time": "", "last_status": "",
                "retry_after": "", "days_left": 0}
    latest = records[0]  # 历史头插，首条即最近
    last_status = str(latest.get("status") or "")
    result = {"state": last_status or "none",
              "last_time": str(latest.get("time") or ""),
              "last_status": last_status, "retry_after": "", "days_left": 0}
    if last_status == "submitted":
        submitted_at = _parse_time(latest.get("time"))
        window = max(0, _as_int(window_days, 7))
        if submitted_at and window:
            retry_after = submitted_at + timedelta(days=window)
            if now < retry_after:
                delta = retry_after - now
                result.update(state="recent_submitted",
                              retry_after=retry_after.strftime("%Y-%m-%d %H:%M:%S"),
                              days_left=max(1, delta.days + (1 if delta.seconds else 0)))
                return result
        result["state"] = "submitted_expired"
    return result


def plan_batch(units: List[Dict[str, Any]], ignored: Any,
               history: List[Dict[str, Any]], config: Dict[str, Any],
               keys: Optional[List[str]] = None, only_failed: bool = False,
               limit: int = 20,
               subscribed: Optional[set] = None,
               downloading_titles: Optional[List[str]] = None) -> Dict[str, Any]:
    """批量洗版计划（dry-run 预览与实际执行共用同一判定，保证所见即所行）。

    keys=None 表示全部单元（调用方须显式区分「全部」与「空选择」，
    空选择在 API 层拒绝，不会落到这里当全部）。subscribed 为已订阅
    {(tmdb_id, season)} 集合，None 表示未能查询（结果里明示未检查）。
    可处理单元按「最久未尝试优先、不达标集数多优先」排序后截断到
    limit，超出明示 truncated 留待下次，避免同一批无候选条目长期堵队。
    """
    ignored_set = set(ignored or [])
    season_cap = _as_int(config.get("season_cap"), 50)
    window = _as_int(config.get("retry_window_days"), 7)
    wanted = set(keys) if keys is not None else None
    considered = [u for u in units or [] if wanted is None or u.get("key") in wanted]
    items: List[Dict[str, Any]] = []
    eligible: List[Dict[str, Any]] = []
    for unit in considered:
        state = unit_wash_state(history, unit.get("key", ""), window)
        item = {"unit_key": unit.get("key", ""), "title": unit.get("title", ""),
                "season": unit.get("season", 0), "kind": unit.get("kind", ""),
                "episode_count": unit.get("episode_count", 0),
                "wash_state": state["state"], "retry_after": state["retry_after"],
                # 预览明示候选侧硬门槛（实际过滤在搜索候选时，见回执原因）
                "require_specsub": unit_require_specsub(config, unit),
                "status": "eligible", "reason": ""}
        if unit.get("key") in ignored_set:
            item.update(status="skipped_ignored", reason="已放弃洗版")
        elif state["state"] == "recent_submitted":
            item.update(status="skipped_recent",
                        reason=f"{window} 天内已提交，{state['retry_after']} 后可重试")
        elif only_failed and state["state"] not in ("failed", "skipped"):
            item.update(status="skipped_not_failed", reason="上次未失败/未跳过")
        elif (subscribed is not None and unit.get("tmdb_id")
              and (str(unit["tmdb_id"]), int(unit.get("season") or 0)) in subscribed):
            item.update(status="skipped_subscribed",
                        reason="MoviePilot 已有该季订阅，不重复提交")
        elif (downloading_titles and any(
                title_matches(str(unit.get("title") or ""), torrent_title)
                and (not unit.get("season")
                     or not title_season(torrent_title)
                     or title_season(torrent_title) == int(unit["season"]))
                for torrent_title in downloading_titles)):
            item.update(status="skipped_downloading",
                        reason="已有同名下载进行中，不重复提交")
        elif (unit.get("kind") == "tv" and season_cap
              and _as_int(unit.get("episode_count")) > season_cap):
            item.update(status="skipped_season_cap",
                        reason=f"单季不达标 {unit.get('episode_count')} 集超过上限 {season_cap}")
        else:
            eligible.append((unit, item))
        items.append(item)
    eligible.sort(key=lambda pair: (
        unit_wash_state(history, pair[0].get("key", ""), window)["last_time"] or "",
        -_as_int(pair[0].get("episode_count")), str(pair[0].get("title") or "")))
    selected, truncated = cap_units([pair[0] for pair in eligible], limit)
    selected_keys = {u.get("key") for u in selected}
    for unit, item in eligible:
        if unit.get("key") not in selected_keys:
            item.update(status="truncated",
                        reason=f"超出单次上限 {max(1, _as_int(limit, 20))} 项，留待下次")
    counts: Dict[str, int] = {}
    for item in items:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    return {
        "total": len(considered),
        "eligible": len(eligible),
        "limit": max(1, _as_int(limit, 20)),
        "will_submit": len(selected),
        "truncated": truncated,
        "only_failed": bool(only_failed),
        "subscriptions_checked": subscribed is not None,
        "downloads_checked": downloading_titles is not None,
        "counts": counts,
        "items": items,
        "selected_keys": [u.get("key") for u in selected],
    }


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

    def series_status(self, library: Dict[str, Any]) -> Dict[str, str]:
        """电视剧库的剧集状态 {SeriesId: Status}（Ended/Continuing）。

        完结判定以 Emby Series 的 Status 为准；查询失败返回空表，
        调用方按未知处理（不误标完结）。
        """
        if library.get("collection_type") != "tvshows":
            return {}
        result: Dict[str, str] = {}
        start = 0
        while True:
            payload = self._get(f"/Users/{self.user_id()}/Items", {
                "ParentId": library["id"], "Recursive": "true",
                "IncludeItemTypes": "Series", "Fields": "Status",
                "Limit": 500, "StartIndex": start,
            }, timeout=120) or {}
            batch = payload.get("Items") or []
            for item in batch:
                if item.get("Id") and item.get("Status"):
                    result[str(item["Id"])] = str(item["Status"])
            start += len(batch)
            if not batch or start >= int(payload.get("TotalRecordCount") or 0):
                return result


def fingerprint(item: Dict[str, Any], spec: Dict[str, Any]) -> str:
    sources = item.get("MediaSources") or []
    size = _as_int((sources[0] or {}).get("Size")) if sources else 0
    raw = f"{item.get('Id')}|{size}|{item.get('DateModified') or ''}|{spec.get('file_name')}"
    return hashlib.md5(raw.encode()).hexdigest()[:16]
