from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, call

from cryptography.hazmat.primitives import hashes

from test_v3_worker_queue import _compile


class TestV3OpenSpeedRetry(TestCase):
    """
    验证 OpenAPI 通道测速连续失败时的重试与固定等待回退
    """

    def setUp(self) -> None:
        """
        构造可推进时钟与最小上传假件，保留真实等待循环逻辑
        """
        root = Path(__file__).resolve().parents[1]
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "video.mkv"
        self.path.write_bytes(b"0123456789" * 3)
        self.ticks = 0

        def perf_counter() -> int:
            self.ticks += 100
            return self.ticks

        values = {
            "upload_module_skip_upload_wait_size": 0,
            "upload_module_wait_timeout": 250,
            "upload_module_force_upload_wait_size": 0,
            "upload_module_wait_time": 300,
        }
        self.config = SimpleNamespace(
            notify=True,
            upload_module_notify=True,
            upload_module_skip_slow_upload=False,
            upload_open_result_notify=False,
            get_config=lambda key: values.get(key),
        )

        self.progress = []
        self.logger = MagicMock()
        self.sleep = MagicMock()
        self.bucket = MagicMock()
        self.bucket.init_multipart_upload.return_value = SimpleNamespace(
            upload_id="upload-1"
        )
        self.bucket.upload_part.return_value = SimpleNamespace(etag="etag-1")
        self.uploaded = SimpleNamespace(path="/movies/video.mkv")

        def request_api(method, endpoint, result_key=None, **kwargs):
            if endpoint == "/open/upload/init":
                return {
                    "state": True,
                    "data": {
                        "status": 1,
                        "bucket": "bucket-1",
                        "object": "object-1",
                        "callback": {"callback": "cb", "callback_var": "cv"},
                    },
                }
            if endpoint == "/open/upload/get_token":
                return {
                    "endpoint": "oss.example",
                    "AccessKeyId": "ak",
                    "AccessKeySecret": "sk",
                    "SecurityToken": "token",
                }
            return {}

        case = self

        class FakeBucket:
            def __init__(self, auth, endpoint, bucket_name, **kwargs):
                self.calls = []

            def init_multipart_upload(self, object_name, params=None):
                return case.bucket.init_multipart_upload(object_name, params=params)

            def upload_part(self, object_name, upload_id, part_number, data=None):
                return case.bucket.upload_part(
                    object_name, upload_id, part_number, data=data
                )

            def abort_multipart_upload(self, object_name, upload_id):
                case.bucket.abort_multipart_upload(object_name, upload_id)

            def complete_multipart_upload(
                self, object_name, upload_id, parts, headers=None
            ):
                return SimpleNamespace(
                    status=200,
                    resp=SimpleNamespace(
                        response=MagicMock(json=lambda: {"state": True})
                    ),
                )

        namespace = {
            "Path": Path,
            "perf_counter": perf_counter,
            "sleep": self.sleep,
            "datetime": MagicMock(),
            "timezone": MagicMock(),
            "hashes": hashes,
            "logger": self.logger,
            "configer": self.config,
            "UploadInfo": SimpleNamespace,
            "upload_notifier": SimpleNamespace(capture=MagicMock()),
            "post_message": MagicMock(),
            "i18n": MagicMock(),
            "MessageType": SimpleNamespace(Plugin="Plugin"),
            "b64encode_as_string": lambda value: value,
            "encode_callback": lambda value: value,
            "Bucket": FakeBucket,
            "StsAuth": MagicMock(),
            "SizedFileAdapter": lambda fileobj, size: fileobj.read(size),
            "PartInfo": lambda part_number, etag: (part_number, etag),
            "OssError": RuntimeError,
            "determine_part_size": lambda size, preferred_size: 10,
            "global_vars": SimpleNamespace(is_transfer_stopped=lambda path: False),
            "transfer_process": MagicMock(
                return_value=lambda value: self.progress.append(value)
            ),
            "StorageChain": MagicMock(
                return_value=SimpleNamespace(
                    get_file_item=MagicMock(return_value=self.uploaded)
                )
            ),
            "StringUtils": SimpleNamespace(str_filesize=lambda value: str(value)),
        }
        helper_class = _compile(root / "core/u115_open.py", namespace, "U115OpenHelper")
        self.helper = helper_class.__new__(helper_class)
        self.helper.chunk_size = 10
        self.helper.p115_center = MagicMock()
        self.helper.p115_center.user_speed_status.side_effect = RuntimeError("timeout")
        self.helper._request_api = request_api
        self.helper._calc_sha1 = lambda path, size=0: "sha1"

    def test_three_failures_fall_back_to_fixed_wait(self) -> None:
        """
        测速连续失败 3 次后按固定时长等待，并继续后续上传流程
        """
        target = SimpleNamespace(path="/movies", fileid="123")
        result = self.helper.upload(target_dir=target, local_path=self.path)

        self.assertEqual(result, self.uploaded)
        self.assertEqual(self.helper.p115_center.user_speed_status.call_count, 3)
        self.assertEqual(
            self.sleep.call_args_list[:3], [call(5), call(5), call(300)]
        )
        warns = [str(item) for item in self.logger.warn.call_args_list]
        self.assertTrue(any("第 1/3 次" in item for item in warns))
        self.assertTrue(any("连续 3 次失败" in item for item in warns))

    def test_retry_success_uses_dynamic_wait(self) -> None:
        """
        前两次失败、第三次成功时按测速结果动态计算等待时长
        """
        resp = SimpleNamespace(
            status="slow",
            fastest_user_speed_mbps=10,
            user_average_speed_mbps=5,
        )
        self.helper.p115_center.user_speed_status.side_effect = [
            RuntimeError("timeout"),
            RuntimeError("timeout"),
            resp,
        ]
        target = SimpleNamespace(path="/movies", fileid="123")
        result = self.helper.upload(target_dir=target, local_path=self.path)

        self.assertEqual(result, self.uploaded)
        self.assertEqual(self.helper.p115_center.user_speed_status.call_count, 3)
        # 30 字节按 9Mbps 估算远小于默认时长，会补足默认时长的一半（150 秒）
        self.assertEqual(
            self.sleep.call_args_list[:3], [call(5), call(5), call(150)]
        )
        warns = [str(item) for item in self.logger.warn.call_args_list]
        self.assertFalse(any("连续 3 次失败" in item for item in warns))
