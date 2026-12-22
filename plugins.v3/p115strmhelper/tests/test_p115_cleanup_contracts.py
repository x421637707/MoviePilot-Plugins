"""
同步删除入口与实际存储模块的无网络契约测试
"""

import ast
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, Optional
from unittest import TestCase
from unittest.mock import Mock

from test_p115_cleanup import AUDIO, M, ROOT, SUB, VIDEO, FakeChain, mod


PLUGIN = Path(__file__).resolve().parents[1]

_binding_spec = importlib.util.spec_from_file_location(
    "storage_binding_under_test",
    PLUGIN / "helper/mediasyncdel/storage_binding.py",
)
binding = importlib.util.module_from_spec(_binding_spec)
_binding_spec.loader.exec_module(binding)

_notify_spec = importlib.util.spec_from_file_location(
    "notify_text_under_test",
    PLUGIN / "helper/mediasyncdel/notify_text.py",
)
notify_text = importlib.util.module_from_spec(_notify_spec)
_notify_spec.loader.exec_module(notify_text)


def _load_class(
    path: Path, name: str, namespace: Dict[str, Any], method: Optional[str] = None
) -> Any:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    node = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == name)
    node.decorator_list = []
    node.bases = []
    if method:
        node.body = [
            n for n in node.body if isinstance(n, ast.FunctionDef) and n.name == method
        ]
    module = ast.Module(
        body=[ast.parse("from __future__ import annotations").body[0], node],
        type_ignores=[],
    )
    exec(compile(ast.fix_missing_locations(module), str(path), "exec"), namespace)
    return namespace[name]


class StorageProviderContracts(TestCase):
    """
    验证插件入口不会吞掉底层严格查询错误
    """

    def test_storage_providers_propagate_errors_and_missing_state(self) -> None:
        """
        网络错误、未初始化和真实不存在必须保持不同结果
        """
        for folder, name, attribute, storage in (
            ("p115disk", "P115Disk", "_p115_api", "115网盘Plus"),
            ("clouddrivedisk", "CloudDriveDisk", "_clouddrive_api", "CloudDrive储存"),
        ):
            with self.subTest(storage=storage):
                source = PLUGIN.parent / folder / "__init__.py"
                cls = _load_class(source, name, {}, "get_file_item")
                provider = object.__new__(cls)
                provider._disk_name = storage
                api = Mock()
                setattr(provider, attribute, api)
                api.get_item.return_value = None
                self.assertIsNone(provider.get_file_item(storage, Path("/missing")))
                api.get_item.assert_called_once_with(Path("/missing"))
                api.get_item_strict.assert_not_called()
                receipt_cls = _load_class(
                    source,
                    name,
                    {"FileItemQueryResult": SimpleNamespace},
                    "get_file_item_strict",
                )
                receipt_provider = object.__new__(receipt_cls)
                receipt_provider._disk_name = storage
                setattr(receipt_provider, attribute, api)
                api.get_item.reset_mock()
                api.get_item_strict.side_effect = OSError("offline")
                with self.assertRaises(OSError):
                    receipt_provider.get_file_item_strict(storage, Path("/media"))
                api.get_item.assert_not_called()
                api.get_item_strict.side_effect = None
                api.get_item_strict.return_value = None
                receipt = receipt_provider.get_file_item_strict(
                    storage, Path("/missing")
                )
                self.assertIsNotNone(receipt)
                self.assertIsNone(receipt.item)
                item = SimpleNamespace(path="/media/Movie.mkv")
                api.get_item_strict.return_value = item
                self.assertIs(
                    receipt_provider.get_file_item_strict(
                        storage, Path(item.path)
                    ).item,
                    item,
                )
                api.get_item_strict.reset_mock()
                self.assertIsNone(
                    receipt_provider.get_file_item_strict("unrelated", Path("/media"))
                )
                api.get_item_strict.assert_not_called()
                self.assertIn(
                    '"get_file_item_strict": self.get_file_item_strict',
                    source.read_text(),
                )
                setattr(provider, attribute, None)
                self.assertIsNone(provider.get_file_item(storage, Path("/media")))
                self.assertIsNone(provider.get_file_item("unrelated", Path("/media")))
                setattr(receipt_provider, attribute, None)
                with self.assertRaises(RuntimeError):
                    receipt_provider.get_file_item_strict(storage, Path("/media"))


class SyncDeleteEntryContracts(TestCase):
    """
    在真实助手方法上验证类型筛选、后缀回退与历史删除顺序
    """

    def setUp(self) -> None:
        """
        加载真实方法并隔离宿主资源
        """
        self.config = SimpleNamespace(
            sync_del_remove_versions=False,
            sync_del_mediaservers=[],
            storage_module="u115",
            sync_del_storage_id=None,
            sync_del_storage_ids=[],
        )
        self.storages = [
            SimpleNamespace(id="storage-main", type="u115", name="115网盘"),
            SimpleNamespace(id="storage-jax", type="u115", name="115网盘-jax"),
            SimpleNamespace(
                id="storage-plus", type="115网盘Plus", name="115网盘Plus"
            ),
        ]
        self.settings = SimpleNamespace(
            RMT_MEDIAEXT=VIDEO, RMT_SUBEXT=SUB, RMT_AUDIOEXT=AUDIO
        )
        self.ns = {
            "Path": Path,
            "configer": self.config,
            "settings": self.settings,
            "logger": Mock(),
            "P115Cleaner": mod.P115Cleaner,
            "is_video_library_item": mod.is_video_library_item,
            "dir_event_allowed": mod.dir_event_allowed,
            "looks_like_media_file": mod.looks_like_media_file,
            "valid_container_suffix": mod.valid_container_suffix,
            "_FALLBACK_MEDIA_EXTENSIONS": VIDEO,
            "PathUtils": SimpleNamespace(
                get_p115_media_path=lambda *args: (
                    True,
                    ["/library", "/not-existing-pr492", ROOT],
                ),
                get_media_file_paths_with_suffix=lambda file_path, media_suffix: (
                    file_path,
                    file_path,
                ),
            ),
            "MediaType": SimpleNamespace(MOVIE="movie", TV="tv"),
            "MediaSource": SimpleNamespace(TMDB="tmdb"),
            "MediaImageType": SimpleNamespace(Backdrop="backdrop", Poster="poster"),
            "MessageType": SimpleNamespace(Plugin="plugin"),
            "Optional": Optional,
            "List": list,
            "Dict": Dict,
            "Any": Any,
            "Tuple": tuple,
            "DeleteOutcome": binding.DeleteOutcome,
            "ResolvedStorage": binding.ResolvedStorage,
            "ResolvedStorageSet": binding.ResolvedStorageSet,
            "StorageBindingError": binding.StorageBindingError,
            "aggregate_delete_status": binding.aggregate_delete_status,
            "aggregate_counts": notify_text.aggregate_counts,
            "build_sync_del_notification": notify_text.build_sync_del_notification,
            "classify_cleanup_result": binding.classify_cleanup_result,
            "normalize_storage_ids": binding.normalize_storage_ids,
            "resolve_dest_storage_in_set": binding.resolve_dest_storage_in_set,
            "resolve_sync_del_storages": binding.resolve_sync_del_storages,
            "enumerate_storages": binding.enumerate_storages,
            "StorageEnumerationError": binding.StorageEnumerationError,
            "StorageHelper": lambda: SimpleNamespace(
                get_storagies=lambda: self.storages
            ),
            "i18n": SimpleNamespace(translate=lambda key, **kw: key),
            "post_message": Mock(),
            "strftime": lambda *a: "2026-12-18 23:59:59",
            "localtime": lambda *a: None,
            "time": lambda: 0,
        }
        cls = _load_class(
            PLUGIN / "helper/mediasyncdel/__init__.py", "MediaSyncDelHelper", self.ns
        )
        self.helper = object.__new__(cls)
        self.helper.storagechain = FakeChain([f"{M}/Movie.mkv", f"{M}/Movie.ass"])

    def _event(self, raw: Any, normalized: str = "Movie") -> Any:
        return SimpleNamespace(
            event="deep.delete",
            item_type=normalized,
            item_name="Movie",
            item_path="/library/电影/Movie (2020)/Movie.strm",
            tmdb_id="42",
            season_id=None,
            episode_id=None,
            json_object=raw,
        )

    def _run_event(self, event: Any) -> Any:
        return self.helper.sync_del_by_webhook(
            event, True, False, False, "/library#/not-existing-pr492#" + ROOT, False
        )

    def test_explicit_video_type_fallback_only(self) -> None:
        """
        缺少原始类型时接受明确 Movie，拒绝含混 MOV 和明确非视频类型
        """
        self.helper._MediaSyncDelHelper__sync_del = Mock(return_value={"ok": True})
        self.helper._MediaSyncDelHelper__get_p115_media_suffix = Mock(
            return_value="mkv"
        )
        self.assertEqual(self._run_event(self._event({"Item": {}})), {"ok": True})
        self.helper._MediaSyncDelHelper__sync_del.reset_mock()
        for raw, normalized in (
            ({}, "MOV"),
            ({"Item": {"Type": "Audio"}}, "Movie"),
            ({"Item": []}, "MOV"),
        ):
            self.assertIsNone(self._run_event(self._event(raw, normalized)))
        self.helper._MediaSyncDelHelper__sync_del.assert_not_called()

    def test_actual_delete_entry_resolves_unique_container(self) -> None:
        """
        实际删除入口保留唯一真实后缀回退并复核结果
        """
        result = self.helper._MediaSyncDelHelper__delete_p115_files(
            "u115", f"{M}/Movie.mp4", "Movie", ROOT
        )
        self.assertTrue(result)
        self.assertEqual(self.helper.storagechain.files, set())

    def _sync(self) -> Dict[str, Any]:
        return self.helper._MediaSyncDelHelper__sync_del(
            media_type="Movie",
            media_name="Movie",
            media_path="/library/电影/Movie (2020)/Movie.mkv",
            tmdb_id=42,
            season_num=None,
            episode_num=None,
            media_suffix="mkv",
            p115_library_path="/library#/not-existing-pr492#" + ROOT,
            p115_force_delete_files=False,
            del_source=False,
            notify=False,
        )

    def test_history_is_retained_when_cloud_cleanup_fails(self) -> None:
        """
        网盘查询异常不得清除转移历史或写入成功记录
        """
        record = SimpleNamespace(
            id=1,
            title="Movie",
            image=None,
            year=2020,
            dest=f"{M}/Movie.mkv",
            dest_storage="u115",
        )
        self.helper._MediaSyncDelHelper__get_transfer_his = Mock(
            return_value=("Movie", [record])
        )
        self.helper.storagechain.get_file_item_strict = Mock(
            side_effect=OSError("offline")
        )
        self.helper._delete_transfer_history = Mock(return_value=True)
        self.helper._save_sync_del_history = Mock()
        result = self._sync()
        self.assertEqual(result["error_cnt"], 1)
        self.helper._delete_transfer_history.assert_not_called()
        self.helper._save_sync_del_history.assert_not_called()

    def test_history_removed_only_after_cloud_verification(self) -> None:
        """
        删除转移记录时网盘文件必须已经确认消失
        """
        record = SimpleNamespace(
            id=1,
            title="Movie",
            image=None,
            year=2020,
            dest=f"{M}/Movie.mkv",
            dest_storage="u115",
        )
        self.helper._MediaSyncDelHelper__get_transfer_his = Mock(
            return_value=("Movie", [record])
        )

        def history(record_id):
            self.assertNotIn(record.dest, self.helper.storagechain.files)
            return True

        self.helper._delete_transfer_history = Mock(side_effect=history)
        self.helper._save_sync_del_history = Mock()
        self.assertEqual(self._sync()["error_cnt"], 0)
        self.helper._delete_transfer_history.assert_called_once_with(1)
        self.helper._save_sync_del_history.assert_called_once()


    def _bound_sync(self, force=False):
        """绑定 jax 存储后执行 __sync_del（转移记录由各用例注入）"""
        return self.helper._MediaSyncDelHelper__sync_del(
            media_type="Movie",
            media_name="Movie",
            media_path="/library/电影/Movie (2020)/Movie.mkv",
            tmdb_id=42,
            season_num=None,
            episode_num=None,
            media_suffix="mkv",
            p115_library_path="/library#/not-existing-pr492#" + ROOT,
            p115_force_delete_files=force,
            del_source=False,
            notify=False,
            resolved_storage=binding.resolve_sync_del_storage(
                "storage-jax", "u115", self.storages
            ),
        )

    def test_bound_force_delete_uses_instance_id(self) -> None:
        """
        绑定后强制删除传实例 ID 而非类型别名，删的是 jax 账号文件
        """
        self.helper.storagechain = FakeChain(
            [f"{M}/Movie.mkv"], storage="storage-jax"
        )
        self.helper._MediaSyncDelHelper__get_transfer_his = Mock(
            return_value=("Movie", [])
        )
        self.helper._save_sync_del_history = Mock()
        result = self._bound_sync(force=True)
        self.assertEqual(result["error_cnt"], 0)
        self.assertEqual(result["warning_cnt"], 0)
        self.assertEqual(result["status"], "deleted")
        self.assertEqual(result["storage_id"], "storage-jax")
        self.assertEqual(self.helper.storagechain.files, set())

    def test_unverified_absent_warns_and_writes_history(self) -> None:
        """
        目标与父目录均不存在：warning 计数、历史标 unverified_absent、不报完成
        """
        # jax 账号里根本没有该目录（模拟查错账号或已被手动删）
        self.helper.storagechain = FakeChain([], storage="storage-jax")
        self.helper.storagechain.dirs = {ROOT, "/115"}
        self.helper._MediaSyncDelHelper__get_transfer_his = Mock(
            return_value=("Movie", [])
        )
        self.helper._save_sync_del_history = Mock()
        result = self._bound_sync(force=True)
        self.assertEqual(result["error_cnt"], 0)
        self.assertEqual(result["warning_cnt"], 1)
        self.assertEqual(result["status"], "unverified_absent")
        self.helper._save_sync_del_history.assert_called_once()
        saved = self.helper._save_sync_del_history.call_args.args[0]
        self.assertEqual(saved["status"], "unverified_absent")

    def test_dest_storage_alias_replaced_by_bound_id(self) -> None:
        """
        旧整理记录 dest_storage 为类型别名时，绑定后替换为实例 ID 删除
        """
        self.helper.storagechain = FakeChain(
            [f"{M}/Movie.mkv"], storage="storage-jax"
        )
        record = SimpleNamespace(
            id=1, title="Movie", image=None, year=2020,
            dest=f"{M}/Movie.mkv", dest_storage="u115",
        )
        self.helper._MediaSyncDelHelper__get_transfer_his = Mock(
            return_value=("Movie", [record])
        )
        self.helper._delete_transfer_history = Mock(return_value=True)
        self.helper._save_sync_del_history = Mock()
        result = self._bound_sync()
        self.assertEqual(result["error_cnt"], 0)
        self.assertEqual(self.helper.storagechain.files, set())
        self.helper._delete_transfer_history.assert_called_once_with(1)

    def test_dest_storage_other_instance_rejected(self) -> None:
        """
        整理记录指向另一个实例 ID 时跨账号拒绝，不删文件不删记录
        """
        self.helper.storagechain = FakeChain(
            [f"{M}/Movie.mkv"], storage="storage-jax"
        )
        record = SimpleNamespace(
            id=1, title="Movie", image=None, year=2020,
            dest=f"{M}/Movie.mkv", dest_storage="storage-main",
        )
        self.helper._MediaSyncDelHelper__get_transfer_his = Mock(
            return_value=("Movie", [record])
        )
        self.helper._delete_transfer_history = Mock(return_value=True)
        self.helper._save_sync_del_history = Mock()
        result = self._bound_sync()
        self.assertEqual(result["error_cnt"], 1)
        self.assertEqual(self.helper.storagechain.files, {f"{M}/Movie.mkv"})
        self.helper._delete_transfer_history.assert_not_called()
        self.helper._save_sync_del_history.assert_not_called()
    def _allowlist_sync(self, dest_storage, chain_storage, force=False):
        """主绑定 u115 + 白名单 Plus 后执行 __sync_del"""
        self.helper.storagechain = FakeChain(
            [f"{M}/Movie.mkv"], storage=chain_storage
        )
        records = []
        if not force:
            records = [
                SimpleNamespace(
                    id=1, title="Movie", image=None, year=2020,
                    dest=f"{M}/Movie.mkv", dest_storage=dest_storage,
                )
            ]
        self.helper._MediaSyncDelHelper__get_transfer_his = Mock(
            return_value=("Movie", records)
        )
        self.helper._delete_transfer_history = Mock(return_value=True)
        self.helper._save_sync_del_history = Mock()
        return self.helper._MediaSyncDelHelper__sync_del(
            media_type="Movie",
            media_name="Movie",
            media_path="/library/电影/Movie (2020)/Movie.mkv",
            tmdb_id=42,
            season_num=None,
            episode_num=None,
            media_suffix="mkv",
            p115_library_path="/library#/not-existing-pr492#" + ROOT,
            p115_force_delete_files=force,
            del_source=False,
            notify=False,
            resolved_storage=binding.resolve_sync_del_storages(
                "storage-main", ["storage-plus"], "115网盘Plus", self.storages
            ),
        )

    def test_allowlist_plus_record_deleted_via_plus_channel(self) -> None:
        """网盘整理 Plus 记录：主绑定 u115+白名单 Plus 放行，走 Plus 通道删"""
        result = self._allowlist_sync("storage-plus", "storage-plus")
        self.assertEqual(result["error_cnt"], 0)
        self.assertEqual(result["status"], "deleted")
        self.assertEqual(result["storage_ids"], ["storage-plus"])
        self.assertEqual(result["storage_name"], "115网盘Plus")
        self.assertEqual(self.helper.storagechain.files, set())
        self.helper._delete_transfer_history.assert_called_once_with(1)

    def test_allowlist_u115_record_deleted_via_u115_channel(self) -> None:
        """正常 MP 整理 u115 记录：走 u115 通道删，不受白名单 Plus 影响"""
        result = self._allowlist_sync("storage-main", "storage-main")
        self.assertEqual(result["error_cnt"], 0)
        self.assertEqual(result["storage_ids"], ["storage-main"])
        self.assertEqual(result["storage_name"], "115网盘")
        self.assertEqual(self.helper.storagechain.files, set())

    def test_allowlist_jax_record_rejected_zero_delete(self) -> None:
        """jax 记录不在白名单：拒绝且零删除、不删整理记录"""
        result = self._allowlist_sync("storage-jax", "storage-jax")
        self.assertEqual(result["error_cnt"], 1)
        self.assertEqual(self.helper.storagechain.files, {f"{M}/Movie.mkv"})
        self.helper._delete_transfer_history.assert_not_called()

    def test_allowlist_forced_delete_uses_primary(self) -> None:
        """无记录强制删除走主绑定 u115，不走白名单 Plus"""
        result = self._allowlist_sync(None, "storage-main", force=True)
        self.assertEqual(result["error_cnt"], 0)
        self.assertEqual(result["storage_ids"], ["storage-main"])
        self.assertEqual(self.helper.storagechain.files, set())
