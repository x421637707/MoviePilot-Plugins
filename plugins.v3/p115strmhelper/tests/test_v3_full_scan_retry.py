from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from typing import Any, Dict, Iterator
from unittest import TestCase
from unittest.mock import MagicMock


_spec = spec_from_file_location(
    "_full_scan_retry",
    Path(__file__).resolve().parents[1] / "helper/strm/full/scan.py",
)
_scan = module_from_spec(_spec)
_spec.loader.exec_module(_scan)
FullScanIterator = _scan.FullScanIterator
DirectoryScanError = _scan.DirectoryScanError

_upstream = {"__name__": "p115client.tool.iterdir"}
exec("def get_ancestors(cache, pid):\n    return cache[pid]\n", _upstream)

MISSING_ID = 2909903070567595380


def _missing_directory(directory_id: int = MISSING_ID) -> None:
    _upstream["get_ancestors"]({}, directory_id)


def _item(file_id: int) -> Dict[str, Any]:
    return {
        "id": file_id,
        "parent_id": 1,
        "name": f"{file_id}.mkv",
        "path": f"/media/{file_id}.mkv",
    }


def _affected_item(file_id: int, directory_id: int = MISSING_ID) -> Dict[str, Any]:
    """缺失目录占位后产出的受影响文件，路径带占位段"""
    return {
        "id": file_id,
        "parent_id": directory_id,
        "name": f"{file_id}.mkv",
        "path": f"/__p115_missing_dir_{directory_id}__/{file_id}.mkv",
        "ancestors": [
            {"id": 0, "parent_id": 0, "name": ""},
            {
                "id": directory_id,
                "parent_id": 0,
                "name": f"__p115_missing_dir_{directory_id}__",
            },
        ],
    }


class TestV3FullScanRetry(TestCase):
    """
    验证缺失目录跳过续扫、批次交付与未完成标记
    """

    def test_missing_directory_skips_affected_and_continues(self) -> None:
        """
        缺失目录下文件跳过计数，其余文件继续交付，已交付不重复
        """
        caches = []
        closed = []

        def iterate(client: Any, **kwargs: Any) -> Iterator[Dict]:
            cache = kwargs["id_to_dirnode"]
            caches.append(cache)
            attempt = len(caches)
            try:
                if attempt == 2:
                    # 重启时预置占位节点，旧扫描缓存不污染
                    self.assertEqual(
                        cache,
                        {MISSING_ID: (f"__p115_missing_dir_{MISSING_ID}__", 0)},
                    )
                    caches[0][99] = ("旧扫描迟到的目录", 0)
                    self.assertNotIn(99, cache)
                cache[1] = ("media", 0)
                yield _item(1)
                yield _item(2)
                yield _item(3)
                if attempt == 1:
                    _missing_directory()
                yield _affected_item(9)
                yield _item(4)
            finally:
                closed.append(attempt)

        warn = MagicMock()
        scanner = FullScanIterator(object(), iterate, {"cid": 1}, 2, "/media", warn)
        batches = list(scanner)
        self.assertEqual(
            [[item["id"] for item in batch] for batch in batches],
            [[1, 2], [3], [4]],
        )
        self.assertTrue(scanner.retried)
        self.assertTrue(scanner.incomplete)
        self.assertEqual(scanner.missing_directory_ids, [MISSING_ID])
        self.assertEqual(scanner.skipped_count, 1)
        self.assertEqual(closed, [1, 2])
        warn.assert_called_once()
        self.assertIn("跳过该目录下的文件", warn.call_args.args[0])
        self.assertIn(str(MISSING_ID), warn.call_args.args[0])

    def test_multiple_missing_directories_each_skipped(self) -> None:
        """
        多个缺失目录逐个占位跳过，汇总 ID 与跳过数
        """
        attempts = []

        def iterate(client: Any, **kwargs: Any) -> Iterator[Dict]:
            attempts.append(kwargs["id_to_dirnode"])
            yield _item(1)
            if len(attempts) == 1:
                _missing_directory(111)
            yield _affected_item(8, 111)
            if len(attempts) == 2:
                _missing_directory(222)
            yield _affected_item(9, 222)
            yield _item(2)

        scanner = FullScanIterator(object(), iterate, {}, 2, "/media", MagicMock())
        batches = list(scanner)
        self.assertEqual(
            [item["id"] for batch in batches for item in batch], [1, 2]
        )
        self.assertEqual(scanner.missing_directory_ids, [111, 222])
        self.assertEqual(scanner.skipped_count, 2)
        self.assertEqual(len(attempts), 3)

    def test_same_missing_directory_after_placeholder_stops(self) -> None:
        """
        占位后同一目录仍失败则停止并保留原始异常
        """
        iterate = MagicMock(side_effect=lambda *args, **kwargs: _missing_directory())
        scanner = FullScanIterator(object(), iterate, {}, 2, "/媒体库", MagicMock())
        with self.assertRaises(DirectoryScanError) as caught:
            list(scanner)
        self.assertEqual(iterate.call_count, 2)
        self.assertIsInstance(caught.exception.__cause__, KeyError)
        for text in ("/媒体库", str(MISSING_ID), "占位跳过后仍", "不会清理"):
            self.assertIn(text, str(caught.exception))

    def test_too_many_missing_directories_stops(self) -> None:
        """
        缺失目录超过上限判定目录树大面积损坏并停止
        """
        counter = [0]

        def iterate(client: Any, **kwargs: Any) -> Iterator[Dict]:
            counter[0] += 1
            _missing_directory(1000 + counter[0])
            yield _item(1)  # pragma: no cover

        scanner = FullScanIterator(object(), iterate, {}, 2, "/media", MagicMock())
        with self.assertRaisesRegex(DirectoryScanError, "缺失目录已达 32 个"):
            list(scanner)
        self.assertEqual(len(scanner.missing_directory_ids), 32)

    def test_unrelated_errors_do_not_retry(self) -> None:
        """
        网络故障、字段缺失与其他来源的数字键异常原样报错
        """
        for error in (TimeoutError("超时"), KeyError("name"), KeyError(123)):
            with self.subTest(error=repr(error)):
                iterate = MagicMock(side_effect=error)
                warn = MagicMock()
                scanner = FullScanIterator(object(), iterate, {}, 1, "/media", warn)
                with self.assertRaises(type(error)) as caught:
                    list(scanner)
                self.assertIs(caught.exception, error)
                iterate.assert_called_once()
                warn.assert_not_called()

    def test_network_failure_after_skip_is_reported_as_is(self) -> None:
        """
        跳过续扫后遇到不同错误原样抛出，不再整批重试
        """
        attempts = []

        def iterate(client: Any, **kwargs: Any) -> Iterator[Dict]:
            attempts.append(kwargs)
            if len(attempts) == 1:
                _missing_directory()
            raise TimeoutError("读取超时")

        scanner = FullScanIterator(object(), iterate, {}, 1, "/media", MagicMock())
        with self.assertRaisesRegex(TimeoutError, "读取超时"):
            list(scanner)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(scanner.missing_directory_ids, [MISSING_ID])

    def test_normal_scan_passes_parameters_and_isolates_cache(self) -> None:
        """
        正常扫描保留参数，末尾不足一批也正常交付，无跳过标记
        """
        shared = {9: ("其他任务", 0)}
        kwargs = {
            "cid": 1,
            "with_path": True,
            "with_ancestors": True,
            "id_to_dirnode": shared,
        }
        iterate = MagicMock(return_value=iter([_item(1)]))
        scanner = FullScanIterator(object(), iterate, kwargs, 2, "/media", MagicMock())
        self.assertEqual(list(scanner), [(_item(1),)])
        self.assertFalse(scanner.retried)
        self.assertFalse(scanner.incomplete)
        self.assertEqual(scanner.skipped_count, 0)
        self.assertEqual(shared, {9: ("其他任务", 0)})
        self.assertEqual(iterate.call_args.kwargs, dict(kwargs, id_to_dirnode={}))

    def test_failed_scan_does_not_delete_or_report_success(self) -> None:
        """
        占位后仍失败时保留文件，通知与历史显示扫描未完成
        """
        from test_v3_full_worker_lifecycle import TestV3FullWorkerLifecycle

        fixture = TestV3FullWorkerLifecycle()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)

        def iterate(*args: Any, **kwargs: Any) -> Iterator[Dict]:
            yield _item(1)
            _missing_directory()

        fixture.namespace["iter_files_skim"] = MagicMock(side_effect=iterate)
        helper = fixture.helper
        helper.remove_unless_strm = True
        helper._FullSyncStrmHelper__process_single_item = MagicMock(return_value=None)
        helper._FullSyncStrmHelper__apply_remove_unless_strm_path = MagicMock()
        helper._FullSyncStrmHelper__process_db_item = MagicMock(
            return_value=(set(), {"1"})
        )
        fixture.fixture.namespace["configer"].get_config.side_effect = lambda key: (
            True if key == "notify" else f"{fixture.temporary.name}#/media"
        )
        fixture.fixture.service.full_sync_strm_files()
        self.assertEqual(fixture.namespace["iter_files_skim"].call_count, 2)
        helper._FullSyncStrmHelper__process_single_item.assert_called_once()
        helper._FullSyncStrmHelper__apply_remove_unless_strm_path.assert_not_called()
        history = fixture.namespace[
            "StrmExecHistoryManager"
        ].append_run.call_args.kwargs
        self.assertFalse(history["success"])
        self.assertIn("占位跳过后仍扫描失败", history["error"])
        notification = fixture.fixture.namespace["post_message"].call_args.kwargs
        self.assertIn("未完成", notification["title"])
        self.assertIn("不会清理", notification["text"])

    def test_partial_skip_scan_skips_cleanup_and_reports_incomplete(self) -> None:
        """
        部分跳过继续处理其余文件，跳过清理且结果标记未完成
        """
        from test_v3_full_worker_lifecycle import TestV3FullWorkerLifecycle

        fixture = TestV3FullWorkerLifecycle()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        attempts = []

        def iterate(*args: Any, **kwargs: Any) -> Iterator[Dict]:
            attempts.append(kwargs)
            yield _item(1)
            if len(attempts) == 1:
                _missing_directory()
            yield _affected_item(9)
            yield _item(2)

        fixture.namespace["iter_files_skim"] = iterate
        helper = fixture.helper
        helper.remove_unless_strm = True
        helper._FullSyncStrmHelper__process_single_item = MagicMock(return_value=None)
        helper._FullSyncStrmHelper__apply_remove_unless_strm_path = MagicMock()
        helper._FullSyncStrmHelper__process_db_item = MagicMock(
            return_value=(set(), {"1", "2"})
        )
        helper.mediainfodownloader.batch_auto_downloader.return_value = (0, 0, {})
        self.assertFalse(helper.generate_strm_files(f"{fixture.temporary.name}#/media"))
        self.assertEqual(len(attempts), 2)
        self.assertEqual(helper.total_count, 2)
        self.assertEqual(helper._FullSyncStrmHelper__process_single_item.call_count, 2)
        helper._FullSyncStrmHelper__apply_remove_unless_strm_path.assert_not_called()
        helper.local_tree.compare_trees.assert_not_called()
        self.assertEqual(helper.scan_skipped_count, 1)
        self.assertEqual(helper.scan_missing_directory_ids, [MISSING_ID])
        self.assertIn("跳过 1 个文件", helper.scan_error)
        self.assertIn("未清理失效文件", helper.scan_error)

    def test_database_cleanup_requires_a_complete_scan(self) -> None:
        """
        数据库扫描部分跳过或失败都不删除幽灵记录，正常扫描仍会清理
        """
        from test_v3_full_worker_lifecycle import TestV3FullWorkerLifecycle

        for mode in ("normal", "partial", "failed"):
            with self.subTest(mode=mode):
                fixture = TestV3FullWorkerLifecycle()
                fixture.setUp()
                self.addCleanup(fixture.doCleanups)
                attempts = []

                def iterate(*args: Any, **kwargs: Any) -> Iterator[Dict]:
                    attempts.append(kwargs)
                    yield _item(1)
                    if mode == "failed" or mode == "partial" and len(attempts) == 1:
                        _missing_directory()
                    if mode == "partial":
                        yield _affected_item(9)

                fixture.namespace["iter_files_skim"] = iterate
                helper = fixture.helper
                helper._FullSyncStrmHelper__process_db_item = MagicMock(
                    return_value=(set(), {"1"})
                )
                result = helper.generate_database(f"{fixture.temporary.name}#/media")
                helper._FullSyncStrmHelper__process_db_item.assert_called_once()
                if mode == "normal":
                    helper.databasehelper.remove_ghost_records.assert_called_once()
                    self.assertTrue(result)
                    self.assertIsNone(helper.scan_error)
                else:
                    helper.databasehelper.remove_ghost_records.assert_not_called()
                    self.assertFalse(result)
                if mode == "partial":
                    self.assertEqual(helper.scan_skipped_count, 1)
                    self.assertIn("跳过 1 个文件", helper.scan_error)
