"""
同步删除命名存储绑定测试：解析、三态判定、清理器传 ID、队列快照、配置兼容

全部无网络、无宿主依赖（配置兼容用例在无 pydantic 环境自动跳过）。
"""

import importlib.util
import sys
import threading
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import Mock

from test_p115_cleanup import AUDIO, M, ROOT, SUB, VIDEO, FakeChain, mod

PLUGIN = Path(__file__).resolve().parents[1]


def _load(name, relpath):
    spec = importlib.util.spec_from_file_location(name, PLUGIN / relpath)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


binding = _load(
    "storage_binding_under_test", "helper/mediasyncdel/storage_binding.py"
)

STORAGES = [
    SimpleNamespace(id="storage-main", type="u115", name="115网盘"),
    SimpleNamespace(id="storage-jax", type="u115", name="115网盘-jax"),
    SimpleNamespace(id="storage-local", type="local", name="本地"),
]


class TestResolveSyncDelStorage(TestCase):
    def test_empty_binding_keeps_legacy_alias(self):
        for empty in (None, "", "   "):
            resolved = binding.resolve_sync_del_storage(empty, "u115")
            self.assertEqual(resolved.ref, "u115")
            self.assertEqual(resolved.type, "u115")
            self.assertFalse(resolved.bound)

    def test_bound_id_resolves_exact_instance(self):
        resolved = binding.resolve_sync_del_storage(
            "storage-jax", "u115", STORAGES
        )
        self.assertEqual(resolved.ref, "storage-jax")
        self.assertEqual(resolved.type, "u115")
        self.assertEqual(resolved.name, "115网盘-jax")
        self.assertTrue(resolved.bound)

    def test_missing_id_rejected_no_fallback(self):
        with self.assertRaises(binding.StorageBindingError):
            binding.resolve_sync_del_storage("storage-gone", "u115", STORAGES)

    def test_type_mismatch_rejected(self):
        with self.assertRaises(binding.StorageBindingError):
            binding.resolve_sync_del_storage(
                "storage-local", "u115", STORAGES
            )

    def test_non_whitelist_type_rejected(self):
        with self.assertRaises(binding.StorageBindingError):
            binding.resolve_sync_del_storage(
                "storage-local", "local", STORAGES
            )

    def test_bound_without_storage_list_rejected(self):
        with self.assertRaises(binding.StorageBindingError):
            binding.resolve_sync_del_storage("storage-jax", "u115", None)

    def test_dict_shaped_storage_conf(self):
        resolved = binding.resolve_sync_del_storage(
            "storage-jax",
            "u115",
            [{"id": "storage-jax", "type": "u115", "name": "115网盘-jax"}],
        )
        self.assertEqual(resolved.name, "115网盘-jax")


class TestResolveDestStorage(TestCase):
    def setUp(self):
        self.bound = binding.resolve_sync_del_storage(
            "storage-jax", "u115", STORAGES
        )
        self.unbound = binding.resolve_sync_del_storage(None, "u115")

    def test_unbound_passthrough(self):
        self.assertEqual(
            binding.resolve_dest_storage("u115", self.unbound), "u115"
        )
        self.assertEqual(
            binding.resolve_dest_storage("CloudDrive储存", self.unbound),
            "CloudDrive储存",
        )
        self.assertIsNone(binding.resolve_dest_storage(None, self.unbound))

    def test_alias_same_type_replaced_by_id(self):
        self.assertEqual(
            binding.resolve_dest_storage("u115", self.bound), "storage-jax"
        )

    def test_same_id_kept(self):
        self.assertEqual(
            binding.resolve_dest_storage("storage-jax", self.bound),
            "storage-jax",
        )

    def test_other_instance_rejected(self):
        with self.assertRaises(binding.StorageBindingError):
            binding.resolve_dest_storage("storage-main", self.bound)

    def test_other_type_alias_rejected(self):
        with self.assertRaises(binding.StorageBindingError):
            binding.resolve_dest_storage("115网盘Plus", self.bound)
        with self.assertRaises(binding.StorageBindingError):
            binding.resolve_dest_storage(None, self.bound)


def _cleaner(chain, storage_ref="storage-jax", storage_type="u115"):
    return mod.P115Cleaner(
        chain,
        video_exts=VIDEO,
        sub_exts=SUB,
        audio_exts=AUDIO,
        dir_cleanup_storages={"u115", "115网盘Plus", "CloudDrive储存",
                              storage_ref, storage_type},
    )


class TestCleanerWithInstanceId(TestCase):
    def test_delete_file_and_empty_dirs_with_id(self):
        chain = FakeChain([f"{M}/Movie.mkv", f"{M}/Movie.ass"],
                          storage="storage-jax")
        res = _cleaner(chain).delete_group("storage-jax", f"{M}/Movie.mkv", ROOT)
        self.assertTrue(res.ok)
        self.assertEqual(chain.files, set())
        self.assertNotIn(M, chain.dirs)
        outcome = binding.classify_cleanup_result(res)
        self.assertEqual(outcome.status, "deleted")
        self.assertGreaterEqual(outcome.files_deleted, 1)

    def test_root_outside_rejected_with_id(self):
        # 传 ID 时根路径校验不得被跳过（本次改动最容易漏的一处）
        outside = "/其他库/Movie (2020)/Movie.mkv"
        chain = FakeChain([outside], storage="storage-jax")
        res = _cleaner(chain).delete_group("storage-jax", outside, ROOT)
        self.assertFalse(res.ok)
        self.assertIn("不在媒体库根下", res.reason)
        self.assertEqual(chain.files, {outside})

    def test_dir_level_delete_with_id(self):
        chain = FakeChain(
            [f"{M}/Season 01/E01.mkv", f"{M}/Season 01/E02.mkv"],
            storage="storage-jax",
        )
        res = _cleaner(chain).delete_group(
            "storage-jax", M, ROOT, allow_dir=True
        )
        self.assertTrue(res.ok)
        self.assertEqual(chain.files, set())
        self.assertEqual(
            binding.classify_cleanup_result(res).status, "deleted"
        )


class TestThreeStateClassification(TestCase):
    def test_parent_absent_is_unverified(self):
        chain = FakeChain([], storage="storage-jax")
        chain.dirs = {ROOT, "/115"}
        res = _cleaner(chain).delete_group("storage-jax", f"{M}/Movie.mkv", ROOT)
        self.assertTrue(res.ok)
        self.assertEqual(res.absent_scope, "parent")
        self.assertFalse(res.target_present)
        self.assertFalse(res.parent_present)
        outcome = binding.classify_cleanup_result(res)
        self.assertTrue(outcome.ok)
        self.assertEqual(outcome.status, "unverified_absent")
        self.assertEqual(outcome.files_deleted, 0)

    def test_video_absent_parent_present_is_already_absent(self):
        chain = FakeChain([f"{M}/Other.mkv"], storage="storage-jax")
        res = _cleaner(chain).delete_group("storage-jax", f"{M}/Movie.mkv", ROOT)
        self.assertTrue(res.ok)
        self.assertEqual(res.absent_scope, "video")
        self.assertTrue(res.parent_present)
        outcome = binding.classify_cleanup_result(res)
        self.assertEqual(outcome.status, "already_absent")

    def test_dir_absent_is_unverified(self):
        chain = FakeChain([], storage="storage-jax")
        chain.dirs = {ROOT, "/115"}
        res = _cleaner(chain).delete_group(
            "storage-jax", M, ROOT, allow_dir=True
        )
        self.assertTrue(res.ok)
        self.assertEqual(res.absent_scope, "dir")
        self.assertEqual(
            binding.classify_cleanup_result(res).status, "unverified_absent"
        )

    def test_failure_is_failed(self):
        chain = FakeChain([f"{M}/Movie.mkv"], storage="storage-jax")
        chain.fail_delete = {f"{M}/Movie.mkv"}
        res = _cleaner(chain).delete_group("storage-jax", f"{M}/Movie.mkv", ROOT)
        self.assertFalse(res.ok)
        outcome = binding.classify_cleanup_result(res)
        self.assertFalse(outcome.ok)
        self.assertFalse(bool(outcome))
        self.assertEqual(outcome.status, "failed")

    def test_aggregate_priority(self):
        self.assertEqual(
            binding.aggregate_delete_status(["deleted", "unverified_absent"]),
            "unverified_absent",
        )
        self.assertEqual(
            binding.aggregate_delete_status(["already_absent", "deleted"]),
            "deleted",
        )
        self.assertEqual(binding.aggregate_delete_status([]), "")


class TestWebhookQueueSnapshot(TestCase):
    def test_task_snapshot_id_passed_to_worker(self):
        # 用 stub 包结构加载真实 webhook_queue，验证快照透传
        import queue as queue_module

        pkg = ModuleType("syncdel_pkg")
        pkg.__path__ = []
        helper_pkg = ModuleType("syncdel_pkg.helper")
        helper_pkg.__path__ = []
        mediasyncdel_pkg = ModuleType("syncdel_pkg.helper.mediasyncdel")
        mediasyncdel_pkg.__path__ = []
        core_pkg = ModuleType("syncdel_pkg.core")
        core_pkg.__path__ = []

        received = {}
        done = threading.Event()

        class FakeHelper:
            def sync_del_by_webhook(self, **kwargs):
                received.update(kwargs)
                done.set()

        mediasyncdel_pkg.MediaSyncDelHelper = FakeHelper

        class FakeWorkerQueue:
            _SENTINEL = object()

            def __init__(self, name, label):
                self._queue = queue_module.Queue()

            def _enqueue_task(self, task, lazy_start=False):
                self._queue.put(task)
                return True

        worker_queue_mod = ModuleType("syncdel_pkg.core.worker_queue")
        worker_queue_mod.WorkerQueue = FakeWorkerQueue

        app_pkg = ModuleType("app")
        app_pkg.__path__ = []
        sdk_pkg = ModuleType("app.sdk")
        sdk_pkg.__path__ = []
        logging_mod = ModuleType("app.sdk.logging")
        logging_mod.logger = Mock()
        schemas_pkg = ModuleType("app.schemas")
        schemas_pkg.__path__ = []
        mediaserver_mod = ModuleType("app.schemas.mediaserver")
        mediaserver_mod.WebhookEventInfo = object

        stubs = {
            "syncdel_pkg": pkg,
            "syncdel_pkg.helper": helper_pkg,
            "syncdel_pkg.helper.mediasyncdel": mediasyncdel_pkg,
            "syncdel_pkg.core": core_pkg,
            "syncdel_pkg.core.worker_queue": worker_queue_mod,
            "app": app_pkg,
            "app.sdk": sdk_pkg,
            "app.sdk.logging": logging_mod,
            "app.schemas": schemas_pkg,
            "app.schemas.mediaserver": mediaserver_mod,
        }
        saved = {k: sys.modules.get(k) for k in stubs}
        sys.modules.update(stubs)
        try:
            spec = importlib.util.spec_from_file_location(
                "syncdel_pkg.helper.mediasyncdel.webhook_queue",
                PLUGIN / "helper/mediasyncdel/webhook_queue.py",
            )
            wq = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = wq
            spec.loader.exec_module(wq)

            config = SimpleNamespace(sync_del_storage_id="storage-jax")
            task = wq.SyncDelWebhookTask(
                event_data=SimpleNamespace(),
                enabled=True,
                notify=False,
                del_source=False,
                p115_library_path="/library#/mp#/115",
                p115_force_delete_files=True,
                sync_del_storage_id=config.sync_del_storage_id,
            )
            # 入队后改配置，已入队任务仍用快照值
            config.sync_del_storage_id = "storage-other"

            queue_obj = wq.SyncDelWebhookQueue()
            worker = threading.Thread(target=queue_obj._worker, daemon=True)
            worker.start()
            self.assertTrue(queue_obj.enqueue(task))
            self.assertTrue(done.wait(timeout=5))
            queue_obj._queue.put(queue_obj._SENTINEL)
            worker.join(timeout=5)
            self.assertEqual(received["sync_del_storage_id"], "storage-jax")
        finally:
            for key, value in saved.items():
                if value is None:
                    sys.modules.pop(key, None)
                else:
                    sys.modules[key] = value
            sys.modules.pop(
                "syncdel_pkg.helper.mediasyncdel.webhook_queue", None
            )


try:
    import pydantic  # noqa: F401

    _HAS_PYDANTIC = True
except ImportError:
    _HAS_PYDANTIC = False


@skipUnless(_HAS_PYDANTIC, "无 pydantic 环境跳过配置模型测试")
class TestConfigCompat(TestCase):
    def _load_config_manager(self):
        from pydantic import BaseModel

        pkg = ModuleType("cfg_pkg")
        pkg.__path__ = []
        core_pkg = ModuleType("cfg_pkg.core")
        core_pkg.__path__ = []
        schemas_pkg = ModuleType("cfg_pkg.schemas")
        schemas_pkg.__path__ = []
        utils_pkg = ModuleType("cfg_pkg.utils")
        utils_pkg.__path__ = []

        class _StubModel(BaseModel):
            pass

        def _mod(name, **attrs):
            module = ModuleType(name)
            for key, value in attrs.items():
                setattr(module, key, value)
            return module

        settings = SimpleNamespace(
            PLUGIN_DATA_PATH=Path("/tmp/p115-config-test"),
            USER_AGENT="test",
        )
        app_pkg = ModuleType("app")
        app_pkg.__path__ = []
        sdk_pkg = ModuleType("app.sdk")
        sdk_pkg.__path__ = []

        stubs = {
            "cfg_pkg": pkg,
            "cfg_pkg.core": core_pkg,
            "cfg_pkg.schemas": schemas_pkg,
            "cfg_pkg.utils": utils_pkg,
            "cfg_pkg.sidebar_nav": _mod(
                "cfg_pkg.sidebar_nav",
                sidebar_nav_keys_known=lambda: {"start"},
            ),
            "cfg_pkg.version": _mod("cfg_pkg.version", VERSION="3.1.4"),
            "cfg_pkg.core.aliyunpan": _mod(
                "cfg_pkg.core.aliyunpan", AliyunPanLogin=object
            ),
            "cfg_pkg.schemas.cookie": _mod(
                "cfg_pkg.schemas.cookie", U115Cookie=_StubModel
            ),
            "cfg_pkg.schemas.backup": _mod(
                "cfg_pkg.schemas.backup", StrmBackupItem=_StubModel
            ),
            "cfg_pkg.schemas.share": _mod(
                "cfg_pkg.schemas.share",
                ShareInteractiveGenStrmConfig=_StubModel,
                ShareStrmCleanupConfig=_StubModel,
                ShareStrmConfig=_StubModel,
            ),
            "cfg_pkg.schemas.strm_api": _mod(
                "cfg_pkg.schemas.strm_api", StrmApiConfig=_StubModel
            ),
            "cfg_pkg.utils.cron": _mod(
                "cfg_pkg.utils.cron",
                CronUtils=SimpleNamespace(
                    validate_cron_expression=lambda v: (True, ""),
                    fix_cron_expression=lambda v: v,
                    is_valid_cron=lambda v: True,
                    get_default_cron=lambda: "0 0 * * *",
                ),
            ),
            "cfg_pkg.utils.machineid": _mod(
                "cfg_pkg.utils.machineid",
                MachineID=SimpleNamespace(
                    get_or_generate_machine_id=lambda p: "test-id"
                ),
            ),
            "cfg_pkg.utils.user_agent": _mod(
                "cfg_pkg.utils.user_agent",
                UserAgentUtils=SimpleNamespace(
                    generate_u115_ios=lambda: "ua"
                ),
            ),
            "app": app_pkg,
            "app.sdk": sdk_pkg,
            "app.sdk.logging": _mod("app.sdk.logging", logger=Mock()),
            "app.sdk.config": _mod("app.sdk.config", settings=settings),
            "app.sdk.utilities": _mod(
                "app.sdk.utilities",
                SystemUtils=SimpleNamespace(cpu_arch=lambda: "x86_64"),
            ),
        }
        saved = {k: sys.modules.get(k) for k in stubs}
        sys.modules.update(stubs)
        try:
            spec = importlib.util.spec_from_file_location(
                "cfg_pkg.core.config", PLUGIN / "core/config.py"
            )
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module
            spec.loader.exec_module(module)
            return module.ConfigManager
        finally:
            for key, value in saved.items():
                if value is None:
                    sys.modules.pop(key, None)
                else:
                    sys.modules[key] = value
            sys.modules.pop("cfg_pkg.core.config", None)

    def test_old_config_without_key_defaults_none(self):
        ConfigManager = self._load_config_manager()
        config = ConfigManager.model_validate({})
        self.assertIsNone(config.sync_del_storage_id)

    def test_empty_string_normalized_to_none(self):
        ConfigManager = self._load_config_manager()
        config = ConfigManager.model_validate({"sync_del_storage_id": "  "})
        self.assertIsNone(config.sync_del_storage_id)

    def test_bound_id_preserved_and_trimmed(self):
        ConfigManager = self._load_config_manager()
        config = ConfigManager.model_validate(
            {"sync_del_storage_id": " storage-jax "}
        )
        self.assertEqual(config.sync_del_storage_id, "storage-jax")
        dumped = config.model_dump(mode="json")
        self.assertEqual(dumped["sync_del_storage_id"], "storage-jax")
