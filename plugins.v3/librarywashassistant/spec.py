"""把媒体服务器返回的媒体流信息翻译为可读规格，并生成规则匹配文本。

这里的判定只依据媒体源与媒体流的客观字段，不修改任何文件。
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional

from .media_server import extract_file_name
from .rule_map import extract_path_category

# 中文字幕常见语言标记
CN_LANGUAGE_TAGS = {
    "chi", "zho", "zh", "zh-cn", "zh-sg", "zh-hans", "chs", "chinese", "中文", "中",
}
# 中文音轨常见语言标记（普通话 / 粤语）
CN_AUDIO_TAGS = {
    "chi", "zho", "zh", "zh-cn", "zh-sg", "zh-hans", "chs", "cmn", "yue",
    "zh-tw", "zh-hk", "zh-hant", "cht",
}
# 原产中文内容分类：这类内容本身就是中文对白，硬字幕是常态。
# Emby 报不出字幕流时，按有中字处理（见 analyze_media_item）。
DOMESTIC_CATEGORIES = {"国产剧", "华语电影", "国漫", "综艺"}
# 原产中文的媒体库：库名本身就能说明内容是中文对白，路径格式不可靠时
# 用库名兜底（动漫番剧是混合库，不能整库算国产，只按路径类别判断）。
DOMESTIC_LIBRARIES = {"国产剧集", "华语电影", "综艺节目"}
# 繁体字幕标记
CHT_LANGUAGE_TAGS = {"zh-tw", "zh-hk", "zh-hant", "cht", "繁体", "繁體", "繁中", "繁体中文"}
# 简体字幕标记
CHS_LANGUAGE_TAGS = {"zh-cn", "zh-sg", "zh-hans", "chs", "简体", "简中", "简体中文", "简"}

# 文件名中需要剥离的规格词，避免与真实媒体流冲突
_STRIP_PATTERNS = [
    r"(?i)\b(?:2160p|1080p|720p|576p|480p|4k|uhd)\b",
    r"(?i)\b(?:blu-?ray|bdrip|bd-?remux|remux|web-?dl|web-?rip|webrip|hdtv|hdrip|dvdrip)\b",
    r"(?i)\b(?:x265|x264|h\.?265|h\.?264|hevc|avc|av1|vp9)\b",
    r"(?i)\b(?:dovi|dolby\s*vision|dv|hdr10\+|hdr10|hdr|sdr|hlg)\b",
    r"(?i)\b(?:truehd|dts(?:-hd)?(?:\s*ma)?|eac3|ddp|dd\+?|ac3|aac|flac|opus|atmos)\b",
    r"(?i)\b[1-8]\.[01]\b",
    r"(?:特效字幕|特效|中文字幕|中字|中英|简英|繁英|简体中文|繁体中文|简中|繁中|简体|繁体|简|繁|双语|字幕)",
]


def extract_title_year(item: Dict[str, Any]) -> str:
    """返回条目的展示标题（优先中文名）。

    :param item: 媒体服务器条目
    :return: 标题文本
    """
    return str(item.get("Name") or "").strip()


def _video_stream(streams: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    """挑选分辨率最高的视频流。"""
    videos = [stream for stream in streams if str(stream.get("Type") or "") == "Video"]
    if not videos:
        return {}
    return max(videos, key=lambda stream: int(stream.get("Height") or 0))


def _audio_stream(streams: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    """挑选第一条默认优先的音频流。"""
    audios = [stream for stream in streams if str(stream.get("Type") or "") == "Audio"]
    if not audios:
        return {}
    return next((stream for stream in audios if stream.get("IsDefault")), audios[0])


def _resolution_tag(height: int, text: str) -> str:
    """按视频高度给出分辨率标记。

    规则组普遍使用 4K / 1080P 这类大写标记，因此统一用大写形式，
    同时保留 2160P 副本以便兼容写 2160p 的规则。
    """
    if height >= 1800:
        return "4K"
    if height >= 1000:
        return "1080P"
    if height >= 700:
        return "720P"
    if height >= 560:
        return "576P"
    if height > 0:
        return "SD"
    if re.search(r"(?i)\b(?:2160p|4k|uhd)\b", text):
        return "4K"
    if re.search(r"(?i)\b1080p\b", text):
        return "1080P"
    if re.search(r"(?i)\b720p\b", text):
        return "720P"
    return ""


def _source_tag(text: str) -> str:
    """从文件名推断片源类型。

    输出使用规则组中常见的大写标记，如 BLURAY、WEBDL。
    """
    lowered = text.lower()
    if re.search(r"remux", lowered):
        return "REMUX"
    if re.search(r"uhd\s*blu-?ray|uhd\s*bluray", lowered):
        return "UHD BLURAY"
    if re.search(r"blu-?ray|bdrip|bd-?remux|原盘", lowered):
        return "BLURAY"
    if re.search(r"web-?dl|webdl", lowered):
        return "WEBDL"
    if re.search(r"web-?rip|webrip", lowered):
        return "WEBRIP"
    if re.search(r"hdtv", lowered):
        return "HDTV"
    return ""


def _codec_tag(codec: str, text: str) -> str:
    """给出视频编码标记（大写形式）。"""
    value = (codec or "").lower()
    if value in ("hevc", "h265", "h.265") or re.search(r"(?i)\b(?:hevc|x265|h\.?265)\b", text):
        return "H265"
    if value in ("h264", "avc") or re.search(r"(?i)\b(?:avc|x264|h\.?264)\b", text):
        return "H264"
    if value == "av1" or re.search(r"(?i)\bav1\b", text):
        return "AV1"
    if value == "vp9":
        return "VP9"
    return value.upper() if value else ""


def _dynamic_range(video: Dict[str, Any], text: str) -> Dict[str, Any]:
    """识别杜比视界与 HDR 类型。"""
    range_type = str(video.get("VideoRangeType") or "").upper().replace(" ", "")
    video_range = str(video.get("VideoRange") or "").upper().replace(" ", "")
    joined = f"{range_type}|{video_range}|{text.upper()}"
    dovi = any(token in joined for token in ("DOVI", "DOLBYVISION", "杜比视界"))
    if not dovi and re.search(r"(?i)(?<![a-z])dv(?![a-z])", text):
        dovi = True
    hdr10plus = "HDR10PLUS" in joined or "HDR10+" in joined
    hdr10 = "HDR10" in joined or "HDR 10" in joined
    hlg = "HLG" in joined
    hdr = bool(
        hdr10plus
        or hdr10
        or hlg
        or "HDR" in video_range
        or re.search(r"(?i)(?<![a-z0-9])hdr(?![a-z0-9])", text)
    )
    return {
        "dovi": dovi,
        "hdr": hdr,
        "hdr10plus": hdr10plus,
        "hdr10": hdr10,
        "hlg": hlg,
    }


def _audio_label(audio: Dict[str, Any]) -> Dict[str, Any]:
    """给出音频编码、声道与全景声标记。"""
    codec = str(audio.get("Codec") or "").lower()
    title = f"{audio.get('Title') or ''} {audio.get('Profile') or ''}".lower()
    codec_map = {
        "truehd": "TrueHD",
        "dts": "DTS",
        "eac3": "EAC3",
        "ac3": "AC3",
        "aac": "AAC",
        "flac": "FLAC",
        "opus": "Opus",
        "mp3": "MP3",
        "pcm": "PCM",
    }
    codec_tag = codec_map.get(codec, codec.upper() if codec else "")
    channels = int(audio.get("Channels") or 0)
    channel_tag = {8: "7.1", 6: "5.1", 2: "2.0", 1: "1.0"}.get(channels, f"{channels}ch" if channels else "")
    if codec == "dts" and re.search(r"dts-hd|dts hd|ma", title):
        codec_tag = "DTS-HD"
    return {
        "codec": codec_tag,
        "channels": channel_tag,
        "atmos": "atmos" in title or "全景声" in title,
    }


def _audio_languages(streams: Iterable[Dict[str, Any]]) -> set:
    """提取全部音频流的语言标记，归一化为 chi / yue / eng / jpn / kor 等。

    Emby 对未标注语言的音轨常填 und（未定义）或 def（默认），这类占位
    标记按未知处理，不计入语言集合。
    """
    placeholders = {"und", "def", "mis", "mul", "zxx"}
    found = set()
    for stream in streams:
        if str(stream.get("Type") or "") != "Audio":
            continue
        language = str(stream.get("Language") or "").strip().lower()
        if language in placeholders:
            language = ""
        if language in ("chi", "zho", "zh", "zh-cn", "zh-sg", "zh-hans", "chs", "cmn", "chinese"):
            found.add("chi")
        elif language in ("yue", "zh-tw", "zh-hk", "zh-hant", "cht"):
            found.add("yue")
        elif language:
            found.add(language)
        haystack = f"{stream.get('Title') or ''} {stream.get('DisplayTitle') or ''}"
        if any(hint in haystack for hint in ("国语", "普通话", "中文", "中字")):
            found.add("chi")
        elif any(hint in haystack for hint in ("粤语", "广东话")):
            found.add("yue")
    return found


def _subtitle_facts(streams: Iterable[Dict[str, Any]], specsub_keywords: List[str]) -> Dict[str, Any]:
    """统计字幕语言、中文覆盖与特效字幕命中。"""
    cnsub = False
    chs = False
    cht = False
    specsub = False
    specsub_titles: List[str] = []
    languages: List[str] = []
    external = 0
    for stream in streams:
        if str(stream.get("Type") or "") != "Subtitle":
            continue
        language = str(stream.get("Language") or "").strip().lower()
        title = str(stream.get("Title") or "")
        display = str(stream.get("DisplayTitle") or "")
        path = str(stream.get("Path") or "")
        haystack = f"{language} {title} {display} {path}".lower()
        if language:
            languages.append(language)
        if stream.get("IsExternal"):
            external += 1
        if language in CN_LANGUAGE_TAGS or any(
            hint in f"{title}{display}{path}" for hint in ("中字", "中文", "简中", "繁中", "中英", "chs", "cht", "CHS", "CHT")
        ):
            cnsub = True
        if language in CHS_LANGUAGE_TAGS or any(hint in haystack for hint in ("chs", "简", "hans", "zh-cn", "zh-sg")):
            chs = True
        if language in CHT_LANGUAGE_TAGS or any(hint in haystack for hint in ("cht", "繁", "hant", "zh-tw", "zh-hk")):
            cht = True
        for keyword in specsub_keywords:
            if keyword and keyword.lower() in haystack:
                specsub = True
                if title or display:
                    specsub_titles.append(title or display)
                break
    return {
        "cnsub": cnsub,
        "chs": chs,
        "cht": cht,
        "specsub": specsub,
        "specsub_titles": specsub_titles,
        "languages": sorted(set(languages)),
        "external_count": external,
    }


def strip_spec_tokens(text: str) -> str:
    """剥离文本中的规格与字幕关键词，避免污染规则匹配。"""
    result = text or ""
    for pattern in _STRIP_PATTERNS:
        result = re.sub(pattern, " ", result)
    result = re.sub(r"[\[\]【】()（）]+", " ", result)
    result = re.sub(r"\s{2,}", " ", result)
    return result.strip(" -_.")


def build_match_text(spec: Dict[str, Any]) -> str:
    """把规格拼成过滤规则可识别的文本。

    规则组普遍按大写标记书写（4K / DOLBY / BLURAY 等），因此这里统一输出大写形式，
    并为同一维度补上常见别名（4K 附 2160P、DoVi 附 DOLBY / DV），避免字面差异漏判。
    """
    parts: List[str] = []
    resolution = str(spec.get("resolution") or "").strip()
    if resolution:
        parts.append(resolution)
        if resolution == "4K":
            parts.append("2160P")
    for key in ("source", "video_codec"):
        value = str(spec.get(key) or "").strip()
        if value:
            parts.append(value.upper())
    bit_depth = str(spec.get("bit_depth") or "").strip()
    if bit_depth:
        parts.append(bit_depth)
    dynamic = spec.get("dynamic_range") or {}
    if dynamic.get("dovi"):
        parts.extend(["DOVI", "DV", "DOLBY", "DOLBYVISION"])
    if dynamic.get("hdr10plus"):
        parts.extend(["HDR10+", "HDR10", "HDR"])
    elif dynamic.get("hdr10"):
        parts.extend(["HDR10", "HDR"])
    elif dynamic.get("hdr"):
        parts.append("HDR")
    if dynamic.get("hlg"):
        parts.extend(["HLG", "HDR"])
    audio = spec.get("audio") or {}
    if audio.get("codec"):
        parts.append(str(audio["codec"]).upper())
    if audio.get("channels"):
        parts.append(str(audio["channels"]))
    if audio.get("atmos"):
        parts.append("ATMOS")
    if spec.get("cnsub"):
        parts.append("中字")
    if spec.get("specsub"):
        parts.append("特效")
    if spec.get("chs"):
        parts.append("简中")
    elif spec.get("cht"):
        parts.append("繁中")
    return " ".join(dict.fromkeys(part for part in parts if part))


def analyze_media_item(item: Dict[str, Any], specsub_keywords: List[str],
                       library_name: str = "") -> Dict[str, Any]:
    """解析单个媒体服务器条目的规格信息。

    :param item: 媒体服务器条目（含 MediaSources）
    :param specsub_keywords: 特效字幕标题关键词列表
    :param library_name: 所属媒体库名，用于国产库兜底（路径格式不可靠时）
    :return: 规格字典，含用于规则匹配的 match_text
    """
    sources = item.get("MediaSources") or []
    source = next((entry for entry in sources if entry.get("MediaStreams")), sources[0] if sources else {})
    streams = source.get("MediaStreams") or []
    path = str(source.get("Path") or item.get("Path") or "")
    file_name = extract_file_name(path) or str(source.get("Name") or "") or extract_title_year(item)
    haystack = f"{file_name} {source.get('Name') or ''}"

    video = _video_stream(streams)
    height = int(video.get("Height") or 0)
    bit_depth = video.get("BitDepth")
    spec: Dict[str, Any] = {
        "path": path,
        "file_name": file_name,
        "container": str(source.get("Container") or ""),
        "size_bytes": int(source.get("Size") or 0),
        "resolution": _resolution_tag(height, haystack),
        "width": int(video.get("Width") or 0),
        "height": height,
        "source": _source_tag(haystack),
        "video_codec": _codec_tag(str(video.get("Codec") or ""), haystack),
        "bit_depth": f"{int(bit_depth)}bit" if bit_depth else "",
        "dynamic_range": _dynamic_range(video, haystack),
        "audio": _audio_label(_audio_stream(streams)),
    }
    spec.update(_subtitle_facts(streams, specsub_keywords))
    # 硬字幕兜底：硬字幕烧在画面里，Emby 没有字幕流可报，上面按字幕流判会
    # 把这类文件判成没中字。按 emby-toolkit 的内嵌规则豁免：缺中字但有国语
    # 音轨时视为达标；音轨语言也未知时，国产内容分类再兜一层底。
    # cnsub_source 说明中字结论的来源：stream 字幕流 / audio 音轨豁免 /
    # library 国产库兜底 / none 未确认有中字。
    audio_langs = _audio_languages(streams)
    cnsub_source = "stream"
    if not spec["cnsub"]:
        if "chi" in audio_langs or "yue" in audio_langs:
            spec["cnsub"] = True
            cnsub_source = "audio"
        elif (
            not audio_langs
            and (
                extract_path_category(path) in DOMESTIC_CATEGORIES
                or (library_name or "").strip() in DOMESTIC_LIBRARIES
            )
        ):
            # 国产内容本身就是中文对白：Emby 常把音轨语言标成 und，
            # 字幕流也可能只有外语一条，这时仍按有中字处理。路径格式
            # 不可靠时用库名判断（国产剧集 / 华语电影 / 综艺节目）。
            spec["cnsub"] = True
            cnsub_source = "library"
        else:
            cnsub_source = "none"
    spec["cnsub_source"] = cnsub_source
    spec["audio_languages"] = sorted(audio_langs)
    spec["match_text"] = build_match_text(spec)
    base_name = strip_spec_tokens(file_name) or extract_title_year(item)
    spec["match_title"] = f"{base_name} {spec['match_text']}".strip()
    return spec


def summary_from_spec(spec: Dict[str, Any]) -> Dict[str, Any]:
    """把规格压缩为前端展示所需的精简结构。"""
    dynamic = spec.get("dynamic_range") or {}
    ranges: List[str] = []
    if dynamic.get("dovi"):
        ranges.append("DoVi")
    if dynamic.get("hdr10plus"):
        ranges.append("HDR10+")
    elif dynamic.get("hdr10"):
        ranges.append("HDR10")
    elif dynamic.get("hdr"):
        ranges.append("HDR")
    if dynamic.get("hlg"):
        ranges.append("HLG")
    audio = spec.get("audio") or {}
    audio_label = " ".join(
        part for part in (str(audio.get("codec") or ""), str(audio.get("channels") or "")) if part
    )
    if audio.get("atmos"):
        audio_label = f"{audio_label} Atmos".strip()
    return {
        "resolution": spec.get("resolution") or "",
        "source": spec.get("source") or "",
        "video": " ".join(
            part for part in (str(spec.get("video_codec") or ""), str(spec.get("bit_depth") or "")) if part
        ),
        "dynamic_range": " ".join(ranges),
        "audio": audio_label,
        "cnsub": bool(spec.get("cnsub")),
        "chs": bool(spec.get("chs")),
        "cht": bool(spec.get("cht")),
        "specsub": bool(spec.get("specsub")),
        "specsub_titles": (spec.get("specsub_titles") or [])[:3],
        "cnsub_source": str(spec.get("cnsub_source") or ""),
        "audio_languages": list(spec.get("audio_languages") or []),
        "size_gb": round(float(spec.get("size_bytes") or 0) / 1024 ** 3, 2),
    }


def find_specsub_keywords(raw: Optional[str]) -> List[str]:
    """把配置的逗号分隔关键词解析为列表。"""
    text = (raw or "").strip()
    if not text:
        return ["特效"]
    keywords = [item.strip() for item in re.split(r"[,，;；\s]+", text) if item.strip()]
    return keywords or ["特效"]


def spec_from_title(title: str, specsub_keywords: List[str]) -> Dict[str, Any]:
    """把种子标题解析成与媒体条目同结构的规格字典。

    洗版候选只有标题，没有媒体流字段，因此分辨率、片源、编码与动态范围全部从标题
    文本推断，输出结构与 `analyze_media_item` 保持一致，便于复用同一套规则组判定。

    :param title: 种子标题，通常包含媒体名与规格标记
    :param specsub_keywords: 特效字幕标题关键词列表
    :return: 含 match_text 与 match_title 的规格字典
    """
    text = (title or "").strip()
    lowered = text.lower()
    spec: Dict[str, Any] = {
        "path": "",
        "file_name": text,
        "container": "",
        "size_bytes": 0,
        "resolution": _resolution_tag(0, text),
        "width": 0,
        "height": 0,
        "source": _source_tag(text),
        "video_codec": _codec_tag("", text),
        "bit_depth": "",
        "dynamic_range": _dynamic_range({}, text),
        "audio": _audio_label({}),
        "cnsub": bool(
            re.search(r"(?i)(中字|中文|简中|繁中|中英|简英|繁英|简体|繁体|chs|cht)", text)
        ),
        "chs": bool(re.search(r"(?i)(简中|简体|简英|chs)", text)),
        "cht": bool(re.search(r"(?i)(繁中|繁体|繁英|cht)", text)),
        "specsub": any(keyword.lower() in lowered for keyword in specsub_keywords if keyword),
        "specsub_titles": [],
        "languages": [],
        "external_count": 0,
    }
    match_text = build_match_text(spec)
    if spec["source"] in ("REMUX", "UHD BLURAY"):
        # 原盘/Remux 属于蓝光片源，补上 BLURAY 标记才能命中要求蓝光的最高档
        match_text = f"{match_text} BLURAY".strip()
    spec["match_text"] = match_text
    base_name = strip_spec_tokens(text) or text
    spec["match_title"] = f"{base_name} {spec['match_text']}".strip()
    return spec
