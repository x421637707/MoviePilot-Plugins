"""
P115Api._query_item 回归测试

p115client 0.0.9.8.7.1 的 get_id_to_path 对绝对路径漏赋 patht，
会抛 UnboundLocalError，导致目标文件状态查询失败、整理被跳过。
_query_item 必须传相对路径（cid 默认 0，语义不变）绕开，
同时 FileItem 与缓存仍保留绝对路径。
"""

import importlib
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch


def _load_api_module():
    """按 MoviePilot 插件包路径加载 p115_api 模块"""
    plugin_root = Path(__file__).resolve().parent.parent
    package_name = "app.plugins.p115disk"
    package = ModuleType(package_name)
    package.__path__ = [str(plugin_root)]
    sys.modules[package_name] = package
    module_name = "app.plugins.p115disk.p115_api"
    sys.modules.pop(module_name, None)
    return importlib.import_module(module_name)


def _build_api(module):
    """构造只带缓存与 mock 客户端的 P115Api 实例，不碰真实网络"""
    api = object.__new__(module.P115Api)
    api.client = Mock()
    api._disk_name = "115网盘Plus"
    api._id_cache = module.IdPathCache(maxsize=16)
    api._id_item_cache = module.ItemIdCache(maxsize=16)
    api._get_item_fail_records = {}
    return api


_FILE_ATTR = {
    "id": 12345,
    "parent_id": 678,
    "is_dir": False,
    "name": "movie.mkv",
    "size": 1024,
    "mtime": 1700000000,
    "pickcode": "fake-pickcode",
}


class TestQueryItemRelativePath(TestCase):
    """_query_item 传给 get_id_to_path 的路径不得以 / 开头"""

    def test_queries_with_relative_path(self):
        module = _load_api_module()
        api = _build_api(module)
        with patch.object(module, "get_id_to_path", return_value=12345) as query, \
                patch.object(module, "get_attr", return_value=dict(_FILE_ATTR)):
            item = api._query_item(
                Path("/01已归档媒体库/电影/我演洛奇 (2026)/movie.mkv")
            )
        query.assert_called_once()
        kwargs = query.call_args.kwargs
        self.assertEqual(
            kwargs["path"], "01已归档媒体库/电影/我演洛奇 (2026)/movie.mkv"
        )
        self.assertNotIn("cid", kwargs)
        # FileItem 仍保留绝对路径
        self.assertEqual(
            item.path, "/01已归档媒体库/电影/我演洛奇 (2026)/movie.mkv"
        )
        self.assertEqual(item.fileid, "12345")

    def test_refresh_retry_also_relative(self):
        module = _load_api_module()
        api = _build_api(module)
        with patch.object(
            module, "get_id_to_path", side_effect=[KeyError("cache"), 12345]
        ) as query, patch.object(
            module, "get_attr", return_value=dict(_FILE_ATTR)
        ):
            api._query_item(Path("/00待归档媒体/迷鼠 (2026)/movie.srt"))
        self.assertEqual(query.call_count, 2)
        for call in query.call_args_list:
            self.assertEqual(
                call.kwargs["path"], "00待归档媒体/迷鼠 (2026)/movie.srt"
            )
            self.assertNotIn("cid", call.kwargs)
        self.assertTrue(query.call_args_list[1].kwargs["refresh"])


class TestEnsureFileHint(TestCase):
    """ensure_file 提示传递：目录路径需显式声明，避免被 get_id_to_path 当文件解析"""

    def test_query_item_forwards_ensure_file(self):
        module = _load_api_module()
        api = _build_api(module)
        with patch.object(module, "get_id_to_path", return_value=12345) as query, \
                patch.object(module, "get_attr", return_value=dict(_FILE_ATTR)):
            api._query_item(Path("/01已归档媒体库/喜剧之王单口季 (2024)"), ensure_file=False)
        self.assertIs(query.call_args.kwargs["ensure_file"], False)

    def test_query_item_default_hint_is_none(self):
        module = _load_api_module()
        api = _build_api(module)
        with patch.object(module, "get_id_to_path", return_value=12345) as query, \
                patch.object(module, "get_attr", return_value=dict(_FILE_ATTR)):
            api._query_item(Path("/01已归档媒体库/喜剧之王单口季 (2024)/ep.mkv"))
        self.assertIsNone(query.call_args.kwargs["ensure_file"])

    def test_get_parent_requests_directory(self):
        module = _load_api_module()
        api = _build_api(module)
        fileitem = SimpleNamespace(path="/00待归档媒体/喜剧之王单口季 (2024)/Season 3/ep.mkv")
        with patch.object(api, "get_item", return_value=None) as get_item:
            api.get_parent(fileitem)
        args, kwargs = get_item.call_args
        self.assertEqual(args[0], Path("/00待归档媒体/喜剧之王单口季 (2024)/Season 3"))
        self.assertIs(kwargs["ensure_file"], False)
