"""
同步删除目录残留兜底清理契约测试

覆盖整理记录只覆盖部分集数时，目录级（Season/Series）删除事件的兜底行为。
"""

from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, Optional
from unittest import TestCase
from unittest.mock import Mock

from test_p115_cleanup import AUDIO, ROOT, SUB, VIDEO, FakeChain, mod
from test_p115_cleanup_contracts import (
    PLUGIN,
    _load_class,
    binding,
    notify_text,
)


SERIES = f"{ROOT}/剧集/Show (2020)"
SEASON = f"{SERIES}/Season 1"
E01 = f"{SEASON}/Show - S01E01.mkv"
E02 = f"{SEASON}/Show - S01E02.mkv"
E03 = f"{SEASON}/Show - S01E03.mkv"


class DirLeftoverCleanup(TestCase):
    """
    验证目录级事件在整理记录只覆盖部分集数时仍清理残留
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
        self.settings = SimpleNamespace(
            RMT_MEDIAEXT=VIDEO, RMT_SUBEXT=SUB, RMT_AUDIOEXT=AUDIO
        )
        self.logger = Mock()
        self.ns: Dict[str, Any] = {
            "Path": Path,
            "configer": self.config,
            "settings": self.settings,
            "logger": self.logger,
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
                get_storagies=lambda: [
                    SimpleNamespace(id="storage-main", type="u115", name="115网盘")
                ]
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
        self.helper.storagechain = FakeChain(
            [E01, E02, E03], dirs=[SEASON, SERIES]
        )

    def _record(self, title: str = "Show", dest: str = E03) -> Any:
        """
        构造整理记录（dest 指向 115 网盘文件）
        """
        return SimpleNamespace(
            id=1,
            title=title,
            image=None,
            year=2020,
            dest=dest,
            dest_storage="u115",
            media_source="tmdb",
            media_id="42",
        )

    def _dir_sync(self, records: Any, allow_dir: bool = True) -> Dict[str, Any]:
        """
        以剧集目录事件执行 __sync_del
        """
        self.helper._MediaSyncDelHelper__get_transfer_his = Mock(
            return_value=("剧集 Show 42", records)
        )
        self.helper._delete_transfer_history = Mock(return_value=True)
        self.helper._save_sync_del_history = Mock()
        return self.helper._MediaSyncDelHelper__sync_del(
            media_type="TV",
            media_name="Show",
            media_path=SEASON,
            tmdb_id=42,
            season_num=None,
            episode_num=None,
            media_suffix=None,
            p115_library_path="/library#/not-existing-pr492#" + ROOT,
            p115_force_delete_files=True,
            del_source=False,
            notify=False,
            allow_dir=allow_dir,
        )

    def test_dir_event_cleans_leftover_after_partial_records(self) -> None:
        """
        记录只覆盖 S01E03 时，目录事件仍清理同目录剩余视频
        """
        result = self._dir_sync([self._record()])
        self.assertEqual(result["error_cnt"], 0)
        self.assertEqual(result["warning_cnt"], 0)
        self.assertEqual(result["status"], "deleted")
        self.assertEqual(self.helper.storagechain.files, set())
        self.assertNotIn(SEASON, self.helper.storagechain.dirs)
        self.assertEqual(result["delete_counts"]["media_files"], 3)
        self.helper._delete_transfer_history.assert_called_once_with(1)

    def test_dir_event_without_leftover_reports_no_warning(self) -> None:
        """
        记录覆盖全部文件时目录已清空，兜底清理不产生额外计数或告警
        """
        self.helper.storagechain = FakeChain([E01], dirs=[SEASON, SERIES])
        result = self._dir_sync([self._record(dest=E01)], allow_dir=True)
        self.assertEqual(result["error_cnt"], 0)
        self.assertEqual(result["warning_cnt"], 0)
        self.assertEqual(result["status"], "deleted")
        self.assertEqual(self.helper.storagechain.files, set())
        self.assertEqual(result["delete_counts"]["media_files"], 1)
        infos = [str(call.args[0]) for call in self.logger.info.call_args_list if call.args]
        self.assertTrue(any("已不存在，无残留" in text for text in infos), infos)

    def test_record_title_mismatch_skips_leftover_cleanup(self) -> None:
        """
        整理记录标题不符（防误删拒绝）时不触发目录兜底清理
        """
        result = self._dir_sync([self._record(title="Other")])
        self.assertEqual(result["error_cnt"], 1)
        self.assertEqual(self.helper.storagechain.files, {E01, E02, E03})
        self.helper._delete_transfer_history.assert_not_called()

    def test_episode_event_keeps_other_episodes(self) -> None:
        """
        单集事件（allow_dir=False）只删记录文件，不清理同目录其他集数
        """
        result = self._dir_sync([self._record()], allow_dir=False)
        self.assertEqual(result["error_cnt"], 0)
        self.assertEqual(self.helper.storagechain.files, {E01, E02})

    def test_unknown_file_blocks_leftover_cleanup(self) -> None:
        """
        目录含未知文件时兜底清理整体拒绝，残留保留并记告警日志
        """
        self.helper.storagechain.files.add(f"{SEASON}/notes.txt")
        result = self._dir_sync([self._record()])
        self.assertEqual(result["error_cnt"], 0)
        self.assertEqual(self.helper.storagechain.files, {E01, E02, f"{SEASON}/notes.txt"})
        reasons = [
            str(call.args[0])
            for call in self.logger.warning.call_args_list
            if call.args
        ]
        self.assertTrue(
            any("目录残留清理跳过" in text for text in reasons),
            reasons,
        )
