from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, call

from test_v3_share_queue_lifecycle import _method


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "core/u115_open.py"


class _StorageOperationUncertainError(Exception):
    """测试用不确定存储异常。"""


class _StorageQueryError(Exception):
    """测试用存储查询异常。"""


class TestV3OpenRapidReconcile(TestCase):
    """
    验证秒传重名副本的安全收敛与不确定保护
    """

    def setUp(self) -> None:
        """
        准备重名副本与核验结果假件
        """
        self.logger = MagicMock()
        self.reconcile = _method(
            SOURCE,
            "_reconcile_rapid_upload",
            {
                "Path": Path,
                "StorageOperationUncertainError": _StorageOperationUncertainError,
                "logger": self.logger,
            },
        )
        self.content_ids = _method(
            SOURCE,
            "_rapid_upload_content_ids",
            {
                "Path": Path,
                "Set": set,
                "StorageQueryError": _StorageQueryError,
                "logger": self.logger,
            },
        )
        self.target_dir = SimpleNamespace(path="/movies", fileid="10")

    @staticmethod
    def _item(fileid: str, size: int = 10) -> SimpleNamespace:
        """
        构造同名文件项

        :param fileid (str): 远端文件标识
        :param size (int): 精确字节数
        :return SimpleNamespace: 文件项假件
        """
        return SimpleNamespace(
            path="/movies/a.mkv",
            fileid=fileid,
            name="a.mkv",
            type="file",
            size=size,
        )

    def test_reconcile_deletes_uploaded_duplicate_and_returns_retained(self) -> None:
        """
        两份文件内容完全一致时清理本次秒传副本并返回路径命中项
        """
        uploaded = self._item("101")
        retained = self._item("202")
        current = self._item("202")
        helper = SimpleNamespace(
            _risk_cooldown_active=MagicMock(return_value=False),
            _query_item_by_path=MagicMock(side_effect=[retained, current]),
            _rapid_upload_content_ids=MagicMock(return_value={"101", "202"}),
            _delete_rapid_upload_duplicate=MagicMock(return_value=True),
        )
        result = self.reconcile(helper, uploaded, self.target_dir, "a" * 40)
        self.assertIs(result, current)
        helper._delete_rapid_upload_duplicate.assert_called_once_with(uploaded)
        helper._query_item_by_path.assert_has_calls(
            [
                call(Path("/movies/a.mkv")),
                call(Path("/movies/a.mkv"), strict=True),
            ]
        )

    def test_reconcile_keeps_receipt_without_complete_content_evidence(self) -> None:
        """
        目录内容证据不完整时保留原秒传回执且不删除任何文件
        """
        uploaded = self._item("101")
        retained = self._item("202")
        helper = SimpleNamespace(
            _risk_cooldown_active=MagicMock(return_value=False),
            _query_item_by_path=MagicMock(return_value=retained),
            _rapid_upload_content_ids=MagicMock(return_value={"101", "303"}),
            _delete_rapid_upload_duplicate=MagicMock(return_value=True),
        )
        result = self.reconcile(helper, uploaded, self.target_dir, "a" * 40)
        self.assertIs(result, uploaded)
        helper._delete_rapid_upload_duplicate.assert_not_called()

    def test_reconcile_raises_when_duplicate_delete_is_uncertain(self) -> None:
        """
        冗余副本删除失败时抛出不确定异常以禁止自动重传
        """
        uploaded = self._item("101")
        retained = self._item("202")
        helper = SimpleNamespace(
            _risk_cooldown_active=MagicMock(return_value=False),
            _query_item_by_path=MagicMock(return_value=retained),
            _rapid_upload_content_ids=MagicMock(return_value={"101", "202"}),
            _delete_rapid_upload_duplicate=MagicMock(return_value=False),
        )
        with self.assertRaises(_StorageOperationUncertainError):
            self.reconcile(helper, uploaded, self.target_dir, "a" * 40)

    def test_content_ids_require_same_name_size_and_sha1(self) -> None:
        """
        目录分页结果只收集同名同大小且 SHA1 匹配的文件标识
        """
        uploaded = self._item("101")
        helper = SimpleNamespace(
            _request_api=MagicMock(
                return_value=[
                    {
                        "fid": 101,
                        "fc": 1,
                        "fn": "a.mkv",
                        "fs": "10",
                        "sha1": "a" * 40,
                    },
                    {
                        "fid": 202,
                        "fc": "1",
                        "fn": "a.mkv",
                        "fs": 10,
                        "sha1": "A" * 40,
                    },
                    {
                        "fid": 303,
                        "fc": 1,
                        "fn": "a.mkv",
                        "fs": "10",
                        "sha1": "b" * 40,
                    },
                    {
                        "fid": 404,
                        "fc": 0,
                        "fn": "a.mkv",
                        "fs": "10",
                        "sha1": "a" * 40,
                    },
                    {
                        "fid": 505,
                        "fc": 1,
                        "fn": "other.mkv",
                        "fs": "10",
                        "sha1": "a" * 40,
                    },
                ]
            )
        )
        result = self.content_ids(helper, self.target_dir, uploaded, "a" * 40)
        self.assertEqual(result, {"101", "202"})
        helper._request_api.assert_called_once()
        request = helper._request_api.call_args
        self.assertEqual(request.args[:3], ("GET", "/open/ufile/files", "data"))
        self.assertEqual(request.kwargs["params"]["cid"], 10)
        self.assertEqual(request.kwargs["accepted_codes"], (0, 20004))
