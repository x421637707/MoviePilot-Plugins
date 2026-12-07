"""按 MoviePilot 过滤规则组判定媒体文件所处的规格档位。

判定复用宿主自带的过滤规则引擎（Rust 加速入口），不重新实现规则语义，
也不对文件做任何修改。
"""

from __future__ import annotations

import datetime
from typing import Any, Dict, List, Optional

from app.adapters.system import rust as rust_accel
from app.domain.context import TorrentInfo
from app.modules.filter import FilterModule
from app.sdk.logging import logger


class RuleJudge:
    """缓存规则集，按规则组计算单个媒体文件的命中档位。"""

    def __init__(self, rule_groups: List[Any]) -> None:
        """加载规则集并记录各规则组的层级数量。

        :param rule_groups: FilterRuleGroup 列表
        """
        self._groups: Dict[str, Dict[str, Any]] = {}
        for group in rule_groups:
            name = str(getattr(group, "name", "") or "").strip()
            rule_string = str(getattr(group, "rule_string", "") or "").strip()
            if not name or not rule_string:
                continue
            levels = [part.strip() for part in rule_string.split(">") if part.strip()]
            self._groups[name] = {
                "rule_string": rule_string,
                "max_level": len(levels),
                "media_type": getattr(group, "media_type", None),
                "category": getattr(group, "category", None),
            }
        self._rule_set: Optional[Dict[str, Any]] = None
        self._init_error: Optional[str] = None
        try:
            filter_module = FilterModule()
            filter_module.init_module()
            self._rule_set = filter_module.rule_set
        except Exception as err:  # noqa: BLE001 - 规则集加载失败需要可读提示
            self._init_error = str(err)
            logger.warning(f"[洗版助手] 过滤规则集加载失败：{err}")
        if not rust_accel.is_enabled():
            logger.warning("[洗版助手] 当前环境未启用 Rust 过滤加速，档位判定可能不可用")

    def group_names(self) -> List[str]:
        """返回可用于判定的规则组名称列表。"""
        return list(self._groups.keys())

    def group_levels(self, group_name: str) -> int:
        """返回规则组的层级数量（最高档位）。"""
        return int((self._groups.get(group_name) or {}).get("max_level") or 0)

    def group_scope(self, group_name: str) -> Dict[str, Any]:
        """返回规则组声明的媒体类型与分类范围。"""
        group = self._groups.get(group_name) or {}
        return {"media_type": group.get("media_type"), "category": group.get("category")}

    def available(self) -> bool:
        """判断档位判定所需能力是否可用。"""
        return bool(self._rule_set) and rust_accel.is_enabled()

    def unavailable_reason(self) -> str:
        """返回档位判定不可用的原因，可用时返回空串。"""
        if not rust_accel.is_enabled():
            return "当前环境未启用 Rust 过滤加速"
        return self._init_error or ""

    def judge(self, group_name: str, spec: Dict[str, Any]) -> Dict[str, Any]:
        """判定单个媒体文件在给定规则组中的档位。

        宿主规则引擎以 pri_order=100 表示规则表达式第一层（最优），每下降一层减 1，
        因此层序号为 101 - pri_order；这里的 level 统一换算成“档位分数”，
        最高层等于 max_level，最低层为 1，越大越好，便于排序与统计。

        :param group_name: 规则组名称
        :param spec: analyze_media_item 产出的规格字典
        :return: 含 status、level、max_level、tier 与说明的判定结果
        """
        group = self._groups.get(group_name)
        if not group:
            return {"status": "missing", "level": 0, "max_level": 0, "reason": "规则组不存在"}
        max_level = int(group["max_level"])
        if not self.available():
            reason = self._init_error or "当前环境缺少 Rust 过滤加速，无法复用宿主规则引擎"
            return {"status": "unsupported", "level": 0, "max_level": max_level, "reason": reason}
        torrent = _build_torrent(spec)
        try:
            result = rust_accel.filter_torrents(
                groups=[{"name": group_name, "rule_string": group["rule_string"]}],
                torrent_list=[torrent],
                rule_set=self._rule_set,
                mediainfo=None,
            )
        except Exception as err:  # noqa: BLE001 - 单条目判定失败不阻断整次体检
            return {"status": "error", "level": 0, "max_level": max_level, "reason": str(err)}
        if result is None:
            return {
                "status": "unsupported",
                "level": 0,
                "max_level": max_level,
                "reason": "Rust 过滤加速返回空结果",
            }
        orders = result[0] if isinstance(result, tuple) else result
        if not orders:
            return {"status": "unmatched", "level": 0, "max_level": max_level, "reason": "未命中任何档位"}
        pri_order = int(orders[0][1]) if isinstance(orders[0], (list, tuple)) else int(torrent.pri_order or 0)
        # 层序号 1 为最优；越界值按边界收敛，避免异常规则集把档位算成负数
        tier = min(max(101 - pri_order, 1), max_level)
        return {
            "status": "matched",
            "level": max_level - tier + 1,
            "max_level": max_level,
            "tier": tier,
            "pri_order": pri_order,
            "reason": "",
        }


def _build_torrent(spec: Dict[str, Any]) -> TorrentInfo:
    """把媒体规格包装成宿主过滤引擎可接受的种子对象。

    做种数、发布时间等运行态字段取对已入库文件最宽松的取值，
    使档位只反映规格本身。
    """
    size = float(spec.get("size_bytes") or 0)
    if size <= 0:
        size = 20 * 1024 ** 3
    pubdate = (datetime.datetime.now() - datetime.timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
    labels = []
    if spec.get("specsub"):
        labels.append("特效")
    if spec.get("cnsub"):
        labels.append("中字")
    return TorrentInfo(
        site_name="LibraryWash",
        title=str(spec.get("match_title") or ""),
        description=str(spec.get("match_text") or ""),
        size=size,
        seeders=9999,
        peers=999,
        grabs=999,
        pubdate=pubdate,
        labels=labels,
    )
