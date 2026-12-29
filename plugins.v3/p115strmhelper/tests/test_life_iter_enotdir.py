"""
生活事件文件夹遍历失效（ENOENT/ENOTDIR）降级回归守卫

2026-12-29 22:41 实测：type17 new_folder 命中待整理目录后，
media_transfer 遍历文件夹时 iter_files 抛 [Errno 20] <file_id>
（文件夹在事件发出到遍历之间已失效），异常冒泡杀生活事件
线程并发「30 秒后自动重启」通知，且该批 0 文件投递后被
防重复标记永久挡住。

修复口径：
- media_transfer / _create 两处文件夹遍历统一走
  _safe_iter_files，ENOENT/ENOTDIR 只警告跳过；
- 其余 OSError（鉴权、限流等）照常抛出；
- media_transfer 失效且 0 投递时撤销防重复标记。
"""

import ast
import errno
from pathlib import Path
from types import SimpleNamespace
from typing import Dict, Optional
from unittest import TestCase
from unittest.mock import MagicMock

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
CLIENT = PLUGIN_ROOT / "helper" / "life" / "client.py"


def _tree():
    return ast.parse(CLIENT.read_text(encoding="utf-8"))


def _func(tree, name):
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f"function {name} not found")


def _load_helper(iter_files_impl):
    """抽取 _safe_iter_files 源码，在桩环境中真实执行。"""
    node = _func(_tree(), "_safe_iter_files")
    module = ast.Module(body=[node], type_ignores=[])
    namespace = {
        "Dict": Dict,
        "Optional": Optional,
        "ENOENT": errno.ENOENT,
        "ENOTDIR": errno.ENOTDIR,
        "iter_files": iter_files_impl,
        "configer": SimpleNamespace(get_ios_ua_app=lambda: {}),
        "logger": MagicMock(),
    }
    exec(compile(module, str(CLIENT), "exec"), namespace)
    owner = SimpleNamespace(_client=object())
    return lambda **kw: namespace["_safe_iter_files"](owner, **kw), namespace["logger"]


class TestSafeIterFilesBehavior(TestCase):
    def test_enotdir_degrades_to_empty(self):
        def boom(*a, **kw):
            raise OSError(errno.ENOTDIR, "3594847970480096885")
            yield  # pragma: no cover

        safe, logger = _load_helper(boom)
        state = {}
        self.assertEqual(list(safe(cid=3594847970480096885, label="/x", state=state)), [])
        self.assertTrue(state["invalid"])
        self.assertNotIn("yielded", state)
        logger.warning.assert_called_once()

    def test_enoent_after_partial_yield_keeps_items(self):
        def partial(*a, **kw):
            yield {"id": 1}
            raise OSError(errno.ENOENT, "gone")

        safe, _ = _load_helper(partial)
        state = {}
        self.assertEqual(list(safe(cid=1, label="/x", state=state)), [{"id": 1}])
        self.assertTrue(state["invalid"])
        self.assertEqual(state["yielded"], 1)

    def test_other_oserror_reraises(self):
        def denied(*a, **kw):
            raise OSError(errno.EACCES, "denied")
            yield  # pragma: no cover

        safe, _ = _load_helper(denied)
        with self.assertRaises(OSError) as ctx:
            list(safe(cid=1, label="/x", state={}))
        self.assertEqual(ctx.exception.errno, errno.EACCES)

    def test_normal_iteration_unchanged(self):
        safe, logger = _load_helper(lambda *a, **kw: iter([{"id": 1}, {"id": 2}]))
        state = {}
        self.assertEqual(
            list(safe(cid=1, label="/x", state=state)), [{"id": 1}, {"id": 2}]
        )
        self.assertEqual(state["yielded"], 2)
        self.assertNotIn("invalid", state)
        logger.warning.assert_not_called()


class TestCallSitesUseSafeIter(TestCase):
    def test_no_direct_iter_files_outside_helper(self):
        tree = _tree()
        helper = _func(tree, "_safe_iter_files")
        direct = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "iter_files"
            and not (helper.lineno <= node.lineno <= helper.end_lineno)
        ]
        self.assertEqual(direct, [])

    def test_both_folder_traversals_use_helper(self):
        tree = _tree()
        for name in ("media_transfer", "_create"):
            func = _func(tree, name)
            calls = [
                node
                for node in ast.walk(func)
                if isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "_safe_iter_files"
            ]
            self.assertEqual(len(calls), 1, name)

    def test_media_transfer_removes_dedup_mark_on_invalid_empty(self):
        func = _func(_tree(), "media_transfer")
        src = ast.unparse(func)
        self.assertIn("_iter_state.get('invalid')", src)
        self.assertIn("delete_pan_transfer_list.remove", src)
