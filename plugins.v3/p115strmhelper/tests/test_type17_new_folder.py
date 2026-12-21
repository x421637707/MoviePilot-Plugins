"""
P115StrmHelper type17 (new_folder) 待整理目录触发整理 —— 隔离单测

加载插件 helper/life/client.py，用桩模块替代插件重依赖
（configer / 数据库 / p115client / 宿主 app.* 等），PathUtils 使用
utils/path.py 的真实实现。风格参考插件 tests/test_life_path_sync.py
（object.__new__ 构造 MonitorLife + patch.object 注入 mock）。

运行: python3 -m unittest tests.test_type17_new_folder -v
对照未打补丁版本（预期命中用例失败）时用 TYPE17_CLIENT 指向旧版
client.py 的绝对路径。
"""

import importlib.util
import os
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest import TestCase
from unittest.mock import MagicMock, patch

HERE = Path(__file__).resolve().parent
CLIENT_PATH = HERE / os.environ.get(
    "TYPE17_CLIENT",
    "../helper/life/client.py",
)
PKG = "type17pkg"


def _stub(name: str, **attrs: Any) -> ModuleType:
    """在 sys.modules 注册一个带指定属性的桩模块"""
    module = ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    sys.modules[name] = module
    return module


def _load_path_utils() -> Any:
    """加载真实 utils/path.py（仅桩掉其宿主依赖）"""
    _stub("app")
    _stub("app.sdk")
    _stub("app.sdk.logging", logger=MagicMock())
    _stub("app.sdk.utilities", SystemUtils=MagicMock())
    spec = importlib.util.spec_from_file_location(
        "type17_reference_path", HERE.parent / "utils" / "path.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_client_module() -> Any:
    """以假包层级加载 client.py，使其相对导入落到桩模块"""
    path_module = _load_path_utils()

    for name in (
        PKG,
        f"{PKG}.core",
        f"{PKG}.utils",
        f"{PKG}.db_manager",
        f"{PKG}.helper",
        f"{PKG}.helper.life",
    ):
        package = _stub(name)
        package.__path__ = []

    sentry_manager = MagicMock()
    sentry_manager.capture_all_class_exceptions = lambda cls: cls

    _stub(f"{PKG}.core.config", configer=MagicMock())
    _stub(f"{PKG}.core.message", post_message=MagicMock())
    _stub(f"{PKG}.core.scrape", media_scrape_metadata=MagicMock())
    _stub(
        f"{PKG}.core.cache",
        idpathcacher=MagicMock(),
        pantransfercacher=SimpleNamespace(
            delete_pan_transfer_list=[], creata_pan_transfer_list=[]
        ),
    )
    _stub(f"{PKG}.core.i18n", i18n=MagicMock())
    _stub(f"{PKG}.core.p115", get_pid_by_path=MagicMock())
    _stub(
        f"{PKG}.utils.path",
        PathUtils=path_module.PathUtils,
        PathRemoveUtils=path_module.PathRemoveUtils,
    )
    _stub(
        f"{PKG}.utils.storage_item",
        resolve_directory_via_parent_list=MagicMock(),
        resolve_file_via_parent_list=MagicMock(),
    )
    _stub(f"{PKG}.utils.sentry", sentry_manager=sentry_manager)
    _stub(
        f"{PKG}.utils.strm",
        StrmUrlGetter=MagicMock(),
        StrmGenerater=MagicMock(),
    )
    _stub(f"{PKG}.utils.automaton", AutomatonUtils=MagicMock())
    _stub(
        f"{PKG}.utils.mediainfo_download",
        MediainfoDownloadMiddleware=MagicMock(),
    )
    _stub(f"{PKG}.utils.http", check_iter_path_data=MagicMock())
    _stub(
        f"{PKG}.utils.exception",
        FileItemKeyMiss=type("FileItemKeyMiss", (Exception,), {}),
    )
    _stub(
        f"{PKG}.db_manager.oper",
        FileDbHelper=MagicMock(),
        LifeEventDbHelper=MagicMock(),
    )
    _stub(f"{PKG}.helper.mediainfo_download", MediaInfoDownloader=MagicMock())
    _stub(f"{PKG}.helper.mediasyncdel", MediaSyncDelHelper=MagicMock())
    _stub(
        f"{PKG}.helper.mediaserver",
        MediaServerRefresh=MagicMock(),
        emby_mediainfo_queue=MagicMock(),
    )
    _stub(
        f"{PKG}.helper.life.transfer_wait",
        wait_for_transfer_complete=MagicMock(return_value=False),
    )

    _stub("p115client", P115Client=MagicMock(), check_response=MagicMock())
    _stub(
        "p115client.exception",
        P115AuthenticationError=type("P115AuthenticationError", (Exception,), {}),
        P115OSError=type("P115OSError", (Exception,), {}),
    )
    _stub("p115client.tool")
    _stub(
        "p115client.tool.attr",
        get_path=MagicMock(),
        normalize_attr=MagicMock(),
    )
    _stub("p115client.tool.fs_files", fs_files_iter=MagicMock())
    _stub("p115client.tool.iterdir", iter_files=MagicMock())
    _stub(
        "p115client.tool.life",
        life_show=MagicMock(),
        iter_life_behavior_once=MagicMock(),
        BEHAVIOR_TYPE_TO_NAME={17: "new_folder", 18: "copy_folder"},
    )

    _stub("app.schemas", MessageType=MagicMock(), FileItem=MagicMock())
    _stub("app.sdk.config", settings=MagicMock())
    _stub("app.chain")
    _stub("app.chain.storage", StorageChain=MagicMock())
    _stub("app.chain.transfer", TransferChain=MagicMock())

    spec = importlib.util.spec_from_file_location(
        f"{PKG}.helper.life.client", CLIENT_PATH
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _make_event(**overrides: Any) -> dict:
    """构造一条 type17 new_folder 事件（字段与生活事件入库字段一致）"""
    event = {
        "id": 1001,
        "type": 17,
        "file_id": 2002,
        "parent_id": 3003,
        "file_name": "示例电影 (1994)",
        "file_category": 0,
        "file_type": 0,
        "file_size": 0,
        "sha1": "",
        "pick_code": "",
        "update_time": 1700000000,
        "create_time": 1700000000,
    }
    event.update(overrides)
    return event


class TestType17NewFolder(TestCase):
    """once_pull 对 type17 事件的分支行为"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.module = _load_client_module()

    def _run_once_pull(
        self,
        *,
        parent_path: str,
        pan_enabled: bool = True,
        pan_paths: Any = "/00待归档媒体",
        unrecognized_path: Any = "/03冗余数据",
        delete_list: Any = None,
        event: Any = None,
    ) -> SimpleNamespace:
        """跑一轮 once_pull，只喂一条 type17 事件，返回各 mock 供断言"""
        module = self.module
        event = event if event is not None else _make_event()

        config = MagicMock()
        config.pan_transfer_enabled = pan_enabled
        config.pan_transfer_paths = pan_paths
        config.pan_transfer_unrecognized_path = unrecognized_path
        config.get_config.side_effect = lambda key: {
            "user_rmt_mediaext": "mkv,iso",
            "user_download_mediaext": "srt",
        }[key]

        database = MagicMock()
        database.process_life_dir_item.return_value = [{"table": "folders"}]
        cache = SimpleNamespace(
            delete_pan_transfer_list=list(delete_list or []),
            creata_pan_transfer_list=[],
        )

        monitor = object.__new__(module.MonitorLife)
        monitor.stop_event = MagicMock()
        monitor.stop_event.wait.return_value = True

        with (
            patch.object(module, "configer", config),
            patch.object(module, "FileDbHelper", return_value=database),
            patch.object(module, "LifeEventDbHelper", return_value=MagicMock()),
            patch.object(module, "pantransfercacher", cache),
            patch.object(module, "sleep") as sleep_mock,
            patch.object(
                monitor, "_wait_for_transfer_complete", return_value=False
            ),
            patch.object(monitor, "_get_life_event_app", return_value="ios"),
            patch.object(monitor, "_reset_ios_405_count"),
            patch.object(
                monitor, "_pull_life_events", return_value=[event]
            ),
            patch.object(
                monitor,
                "_get_path_by_cid",
                return_value=Path(parent_path),
            ),
            patch.object(monitor, "media_transfer") as media_transfer,
        ):
            monitor.once_pull(from_time=0, from_id=0)

        return SimpleNamespace(
            media_transfer=media_transfer,
            database=database,
            sleep=sleep_mock,
            cache=cache,
        )

    def test_hit_transfer_path_triggers_media_transfer(self) -> None:
        """命中待整理目录：触发 media_transfer 文件夹投递，不写数据库"""
        result = self._run_once_pull(parent_path="/00待归档媒体")

        result.media_transfer.assert_called_once_with(
            event=_make_event(),
            file_path=Path("/00待归档媒体/示例电影 (1994)"),
            rmt_mediaext=[".mkv", ".iso"],
        )
        result.database.upsert_batch.assert_not_called()
        result.sleep.assert_called_once_with(3)

    def test_hit_normalizes_string_file_category(self) -> None:
        """file_category 为字符串 "0" 时归一为整数 0 再投递"""
        result = self._run_once_pull(
            parent_path="/00待归档媒体",
            event=_make_event(file_category="0"),
        )

        result.media_transfer.assert_called_once()
        passed_event = result.media_transfer.call_args.kwargs["event"]
        self.assertEqual(passed_event["file_category"], 0)

    def test_miss_transfer_path_writes_database(self) -> None:
        """未命中待整理目录：原行为，写数据库不投递"""
        result = self._run_once_pull(parent_path="/01已归档媒体库/电影")

        result.media_transfer.assert_not_called()
        result.database.process_life_dir_item.assert_called_once_with(
            event=_make_event(),
            file_path=Path("/01已归档媒体库/电影/示例电影 (1994)"),
        )
        result.database.upsert_batch.assert_called_once()

    def test_unrecognized_path_skips(self) -> None:
        """命中未识别目录：原行为，跳过（不投递、不写数据库）"""
        result = self._run_once_pull(parent_path="/03冗余数据")

        result.media_transfer.assert_not_called()
        result.database.upsert_batch.assert_not_called()

    def test_unrecognized_nested_under_transfer_path_skips(self) -> None:
        """未识别目录嵌在待整理目录下：仍跳过，不误整理"""
        result = self._run_once_pull(
            parent_path="/00待归档媒体/未识别",
            unrecognized_path="/00待归档媒体/未识别",
        )

        result.media_transfer.assert_not_called()
        result.database.upsert_batch.assert_not_called()

    def test_pan_transfer_disabled_writes_database(self) -> None:
        """pan_transfer 未启用：即使在待整理路径下也保持原行为写数据库"""
        result = self._run_once_pull(
            parent_path="/00待归档媒体", pan_enabled=False
        )

        result.media_transfer.assert_not_called()
        result.database.upsert_batch.assert_called_once()

    def test_pan_transfer_paths_empty_writes_database(self) -> None:
        """pan_transfer 路径未配置：保持原行为写数据库"""
        result = self._run_once_pull(
            parent_path="/00待归档媒体", pan_paths=""
        )

        result.media_transfer.assert_not_called()
        result.database.upsert_batch.assert_called_once()

    def test_already_transferred_folder_not_retriggered(self) -> None:
        """同一文件夹已在整理删除缓存中：不重复触发"""
        result = self._run_once_pull(
            parent_path="/00待归档媒体", delete_list=["2002"]
        )

        result.media_transfer.assert_not_called()
        result.database.upsert_batch.assert_not_called()


if __name__ == "__main__":
    import unittest

    unittest.main()
