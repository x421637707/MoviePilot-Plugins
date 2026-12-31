"""
生活事件父目录已被清理（ENOENT/ENOTDIR）降级回归守卫

2026-12-31 19:21 实测：整理接管清空并删除源 Season 4 目录后，生活事件
再处理该目录下的移动事件，_get_path_by_cid 调 p115client.get_path 查已删除
目录抛 FileNotFoundError(ENOENT, <folder_id>)，异常冒泡杀生活事件监控线程
并触发「30 秒后自动重启」通知。

修复口径：
- _get_path_by_cid 对 ENOENT/ENOTDIR 只记警告并返回 None；
- 调用方按原有 None 分支跳过该事件；
- 其余 OSError（鉴权、限流等）照常抛出。
"""

import errno
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock

import ast

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
CLIENT = PLUGIN_ROOT / "helper" / "life" / "client.py"


def _func(name):
    tree = ast.parse(CLIENT.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f"function {name} not found")


def _load_get_path_by_cid(get_path_impl, database_row=None):
    """抽取 _get_path_by_cid 源码，在桩环境中真实执行。"""
    node = _func("_get_path_by_cid")
    module = ast.Module(body=[node], type_ignores=[])
    logger = MagicMock()
    database = MagicMock()
    database.get_by_id.return_value = database_row
    namespace = {
        "Optional": __import__("typing").Optional,
        "Path": Path,
        "ENOENT": errno.ENOENT,
        "ENOTDIR": errno.ENOTDIR,
        "FileDbHelper": lambda: database,
        "idpathcacher": SimpleNamespace(
            get_dir_by_id=lambda cid: None, add_cache=lambda **kw: None
        ),
        "get_path": get_path_impl,
        "configer": SimpleNamespace(get_ios_ua_app=lambda **kw: {}),
        "logger": logger,
    }
    exec(compile(module, str(CLIENT), "exec"), namespace)
    owner = SimpleNamespace(_client=object())
    return lambda cid: namespace["_get_path_by_cid"](owner, cid), logger


class TestGetPathByCidMissingFolder(TestCase):
    def test_enoent_degrades_to_none(self):
        def boom(**kw):
            raise FileNotFoundError(errno.ENOENT, "3596192323362359047")

        get_path_by_cid, logger = _load_get_path_by_cid(boom)
        self.assertIsNone(get_path_by_cid(3596192323362359047))
        logger.warning.assert_called_once()

    def test_enotdir_degrades_to_none(self):
        def boom(**kw):
            raise OSError(errno.ENOTDIR, "3596192323362359047")

        get_path_by_cid, _ = _load_get_path_by_cid(boom)
        self.assertIsNone(get_path_by_cid(3596192323362359047))

    def test_other_oserror_reraises(self):
        def denied(**kw):
            raise OSError(errno.EACCES, "denied")

        get_path_by_cid, _ = _load_get_path_by_cid(denied)
        with self.assertRaises(OSError) as ctx:
            get_path_by_cid(1)
        self.assertEqual(ctx.exception.errno, errno.EACCES)

    def test_normal_path_still_returned(self):
        get_path_by_cid, logger = _load_get_path_by_cid(
            lambda **kw: "/00待归档媒体/剧集/Season 4"
        )
        self.assertEqual(
            get_path_by_cid(123), Path("/00待归档媒体/剧集/Season 4")
        )
        logger.warning.assert_not_called()

    def test_database_path_skips_api(self):
        def boom(**kw):
            raise AssertionError("get_path should not be called")

        get_path_by_cid, _ = _load_get_path_by_cid(
            boom, database_row={"path": "/待整理"}
        )
        self.assertEqual(get_path_by_cid(10), Path("/待整理"))
