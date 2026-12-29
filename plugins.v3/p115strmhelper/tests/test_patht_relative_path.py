"""
get_id_to_path 调用点回归守卫

p115client 0.0.9.8.7.1 的 get_id_to_path 对绝对路径漏赋 patht，
会抛 UnboundLocalError。本插件所有调用点必须传相对路径
（去掉开头 /，cid 默认 0 语义不变）且不得传非默认 cid。
上游修复后如还原绝对路径，同步更新本测试。
"""

import ast
from pathlib import Path
from unittest import TestCase

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
CALL_SITES = [
    PLUGIN_ROOT / "helper" / "monitor" / "__init__.py",
    PLUGIN_ROOT / "helper" / "webdav" / "__init__.py",
]


def _get_id_to_path_calls(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "get_id_to_path"
    ]


class TestPathtRelativePath(TestCase):
    """monitor/webdav 共 3 处调用全部传相对路径、无 cid"""

    def test_all_call_sites_relative_without_cid(self):
        total = 0
        for path in CALL_SITES:
            for call in _get_id_to_path_calls(path):
                total += 1
                keywords = {kw.arg for kw in call.keywords}
                self.assertNotIn("cid", keywords, f"{path}:{call.lineno}")
                # 路径参数：第二个位置参数或 path= 关键字
                if len(call.args) >= 2:
                    path_arg = call.args[1]
                else:
                    path_arg = next(
                        kw.value for kw in call.keywords if kw.arg == "path"
                    )
                src = ast.unparse(path_arg)
                self.assertIn(
                    "lstrip('/')", src, f"{path}:{call.lineno} 未去开头斜杠: {src}"
                )
        self.assertEqual(total, 3)
