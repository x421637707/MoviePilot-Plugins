"""媒体库与过滤规则组的对应关系（纯函数，不依赖宿主）。

路径即分类：媒体文件统一存放在 ``/strm/01已归档媒体库/电影/<类别>/`` 或
``/strm/01已归档媒体库/电视剧/<类别>/`` 下面，类别段本身就是 MP 过滤规则组的
名字（例如 ``/电视剧/日番/`` 对应规则组「日番」）。因此自动模式优先从文件
路径里取类别段，取不到时再按媒体库名查内置映射表，最后才用配置里单个
兜底规则组。自定义模式下，页面上填的映射表优先于自动推导。
"""

from __future__ import annotations

from typing import Dict, List, Optional, Tuple

# 内置媒体库名到规则组的映射。动漫番剧默认走「日番」，因为库内 190 部剧里
# 日番 164 部占大多数；国漫、欧美漫靠路径类别段区分，不靠这张表。
DEFAULT_LIBRARY_RULE_MAP: Dict[str, str] = {
    "华语电影": "华语电影",
    "外语电影": "外语电影",
    "动画电影": "动画电影",
    "演唱会": "演唱会",
    "国产剧集": "国产剧",
    "欧美剧集": "欧美剧",
    "日韩剧集": "日韩剧",
    "动漫番剧": "日番",
    "纪录剧集": "纪录片",
    "综艺节目": "综艺",
}

# 一个媒体库内按路径再细分的子类别（键为媒体库名，值为路径类别段）。
# 目前只有动漫番剧需要细分：日番 / 国漫 / 欧美漫。
LIBRARY_SUB_RULES: Dict[str, List[str]] = {
    "动漫番剧": ["日番", "国漫", "欧美漫"],
}

# 默认不洗版的媒体库或路径类别。泡泡专享在 Emby 里不是一个独立媒体库，
# 因此排除判定同时看媒体库名和路径段，两种形式出现时都生效。
DEFAULT_EXCLUDED_LIBRARIES: List[str] = ["少儿动画", "SGNB特效", "beAst兽", "FRDS电影", "泡泡专享"]

# 规则组解析的来源标记，供体检报告说明某条目用了兜底规则。
SOURCE_CUSTOM = "custom"
SOURCE_PATH = "path"
SOURCE_LIBRARY = "library"
SOURCE_FALLBACK = "fallback"
SOURCE_FIRST = "first"

# 路径里的媒体类型标记段，其后第一段即类别。
_PATH_TYPE_MARKERS = ("电影", "电视剧")


def extract_path_category(path: str) -> str:
    """取文件路径里「电影/」或「电视剧/」后面的第一段作为类别。

    :param path: 媒体文件路径，可能是本地绝对路径或 302 代理链接
    :return: 类别段，例如「日番」「华语电影」；取不到时返回空串
    """
    text = (path or "").strip()
    if not text:
        return ""
    # 302 代理链接形如 http://host/d/xxx.mkv?/真实文件名.mkv，真实路径在问号后
    if "?" in text:
        tail = text.split("?", 1)[1].strip()
        if tail:
            text = tail
    text = text.split("#", 1)[0]
    parts = [part for part in text.replace("\\", "/").split("/") if part]
    for marker in _PATH_TYPE_MARKERS:
        if marker in parts:
            index = parts.index(marker)
            if index + 1 < len(parts):
                return parts[index + 1]
    return ""


def extract_path_segments(path: str) -> List[str]:
    """取文件路径的全部路径段，用于排除判定。

    :param path: 媒体文件路径
    :return: 路径段列表
    """
    text = (path or "").strip()
    if not text:
        return []
    if "?" in text:
        tail = text.split("?", 1)[1].strip()
        if tail:
            text = tail
    text = text.split("#", 1)[0]
    return [part for part in text.replace("\\", "/").split("/") if part]


def normalize_library_rule_map(value: object) -> Dict[str, str]:
    """把自定义映射配置规范成「键 -> 规则组名」的字典。

    :param value: 配置值，字典原样规范，非法值返回空字典
    :return: 去空白后的映射字典
    """
    if not isinstance(value, dict):
        return {}
    result: Dict[str, str] = {}
    for key, group in value.items():
        key_text = str(key or "").strip()
        group_text = str(group or "").strip()
        if key_text and group_text:
            result[key_text] = group_text
    return result


def _available(group: str, available_groups: Optional[List[str]]) -> bool:
    """判断规则组名是否在可用规则组里，未传可用列表时一律视为可用。"""
    if not available_groups:
        return True
    return group in available_groups


def resolve_rule_group_with_source(
    item_path: str = "",
    library_name: str = "",
    mode: str = "auto",
    custom_map: Optional[Dict[str, str]] = None,
    fallback_group: str = "",
    available_groups: Optional[List[str]] = None,
) -> Tuple[str, str]:
    """为单个媒体文件解析应使用的过滤规则组，并说明解析来源。

    优先级：自定义映射（「库名/子路径」键优先，其次库名键）> 路径类别段 >
    媒体库名映射表 > 配置的单个兜底规则组 > 第一个可用规则组。
    自定义模式下，未写进映射表的库仍按自动推导处理。

    :param item_path: 媒体文件路径
    :param library_name: 所属媒体库名
    :param mode: 映射模式，auto 自动 / custom 自定义
    :param custom_map: 自定义映射表
    :param fallback_group: 配置的单个兜底规则组
    :param available_groups: 宿主可用规则组名列表，用于校验结果真实存在
    :return: （规则组名，来源标记）；无可用规则组时返回（"", "first"）
    """
    custom = normalize_library_rule_map(custom_map)
    category = extract_path_category(item_path)
    library = (library_name or "").strip()
    if str(mode or "auto").strip() == "custom" and custom:
        for key in (f"{library}/{category}" if library and category else "", library):
            if key and key in custom and _available(custom[key], available_groups):
                return custom[key], SOURCE_CUSTOM
    if category and _available(category, available_groups):
        return category, SOURCE_PATH
    mapped = DEFAULT_LIBRARY_RULE_MAP.get(library, "")
    if mapped and _available(mapped, available_groups):
        return mapped, SOURCE_LIBRARY
    fallback = (fallback_group or "").strip()
    if fallback and _available(fallback, available_groups):
        return fallback, SOURCE_FALLBACK
    if available_groups:
        return available_groups[0], SOURCE_FIRST
    return "", SOURCE_FIRST


def resolve_rule_group(
    item_path: str = "",
    library_name: str = "",
    mode: str = "auto",
    custom_map: Optional[Dict[str, str]] = None,
    fallback_group: str = "",
    available_groups: Optional[List[str]] = None,
) -> str:
    """为单个媒体文件解析应使用的过滤规则组。

    :param item_path: 媒体文件路径
    :param library_name: 所属媒体库名
    :param mode: 映射模式，auto 自动 / custom 自定义
    :param custom_map: 自定义映射表
    :param fallback_group: 配置的单个兜底规则组
    :param available_groups: 宿主可用规则组名列表
    :return: 规则组名，无可用规则组时返回空串
    """
    group, _source = resolve_rule_group_with_source(
        item_path=item_path,
        library_name=library_name,
        mode=mode,
        custom_map=custom_map,
        fallback_group=fallback_group,
        available_groups=available_groups,
    )
    return group


def is_excluded(
    item_path: str = "",
    library_name: str = "",
    excluded: Optional[List[str]] = None,
) -> bool:
    """判断媒体文件是否属于不洗版范围。

    排除名同时匹配媒体库名、路径类别段与任意路径段，例如「泡泡专享」
    无论以后以媒体库名还是路径目录出现，都会被排除。

    :param item_path: 媒体文件路径
    :param library_name: 所属媒体库名
    :param excluded: 排除名列表
    :return: 在排除范围内返回 True
    """
    names = [str(item).strip() for item in (excluded or []) if str(item).strip()]
    if not names:
        return False
    excluded_set = set(names)
    if (library_name or "").strip() in excluded_set:
        return True
    segments = extract_path_segments(item_path)
    return any(segment in excluded_set for segment in segments)
