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
    SimpleNamespace(id="storage-plus", type="115网盘Plus", name="115网盘Plus"),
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
        # 非白名单类型仍拒绝（与 storage_module 是否一致无关）
        with self.assertRaises(binding.StorageBindingError):
            binding.resolve_sync_del_storage(
                "storage-local", "u115", STORAGES
            )

    def test_cross_type_binding_plus_module_binds_u115(self):
        # 主实例 storage_module=Plus 绑 u115 同账号通道：自由选择
        resolved = binding.resolve_sync_del_storage(
            "storage-main", "115网盘Plus", STORAGES
        )
        self.assertEqual(resolved.ref, "storage-main")
        self.assertEqual(resolved.type, "u115")
        self.assertTrue(resolved.bound)

    def test_cross_type_binding_u115_module_binds_plus(self):
        # 分身 storage_module=u115 绑 Plus：同样放行，按绑定实际类型执行
        resolved = binding.resolve_sync_del_storage(
            "storage-plus", "u115", STORAGES
        )
        self.assertEqual(resolved.ref, "storage-plus")
        self.assertEqual(resolved.type, "115网盘Plus")
        self.assertEqual(resolved.name, "115网盘Plus")

    def test_cross_type_missing_id_still_rejected(self):
        with self.assertRaises(binding.StorageBindingError):
            binding.resolve_sync_del_storage(
                "storage-gone", "115网盘Plus", STORAGES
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


class TestEnumerateStorages(TestCase):
    """宿主枚举间歇空/异常：短重试 + 最近成功结果兜底"""

    def setUp(self):
        binding.clear_storage_enum_cache()
        self.now = [1000.0]
        self.sleeps = []

    def tearDown(self):
        binding.clear_storage_enum_cache()

    def _enumerate(self, fetch, **kw):
        kw.setdefault("sleep", self.sleeps.append)
        kw.setdefault("clock", lambda: self.now[0])
        return binding.enumerate_storages(fetch, **kw)

    @staticmethod
    def _sequence(*results):
        it = iter(results)

        def fetch():
            result = next(it)
            if isinstance(result, Exception):
                raise result
            return result

        return fetch

    def test_normal_enumeration(self):
        result = self._enumerate(lambda: STORAGES)
        self.assertEqual([s.id for s in result], [s.id for s in STORAGES])
        self.assertEqual(self.sleeps, [])

    def test_empty_then_success_retries(self):
        result = self._enumerate(self._sequence([], [], STORAGES))
        self.assertEqual(len(result), len(STORAGES))
        self.assertEqual(len(self.sleeps), 2)

    def test_exception_then_success_retries(self):
        result = self._enumerate(
            self._sequence(RuntimeError("boom"), STORAGES)
        )
        self.assertEqual(len(result), len(STORAGES))

    def test_persistent_empty_falls_back_to_cache(self):
        self._enumerate(lambda: STORAGES)
        self.now[0] += 60
        result = self._enumerate(lambda: [])
        self.assertEqual([s.id for s in result], [s.id for s in STORAGES])

    def test_exception_falls_back_to_cache(self):
        self._enumerate(lambda: STORAGES)
        self.now[0] += 60

        def boom():
            raise RuntimeError("host down")

        result = self._enumerate(boom)
        self.assertEqual(len(result), len(STORAGES))

    def test_expired_cache_not_used(self):
        self._enumerate(lambda: STORAGES)
        self.now[0] += 301
        self.assertEqual(self._enumerate(lambda: []), [])

    def test_persistent_empty_without_cache_returns_empty(self):
        self.assertEqual(self._enumerate(lambda: []), [])
        self.assertEqual(len(self.sleeps), 2)

    def test_exception_without_cache_raises_enumeration_error(self):
        def boom():
            raise RuntimeError("host down")

        with self.assertRaises(binding.StorageEnumerationError):
            self._enumerate(boom)

    def test_resolve_unaffected_by_transient_empty(self):
        """枚举先空后恢复时 resolve 仍精确命中绑定实例"""
        storages = self._enumerate(self._sequence([], STORAGES))
        resolved = binding.resolve_sync_del_storage(
            "storage-jax", "u115", storages or None
        )
        self.assertEqual(resolved.ref, "storage-jax")
        self.assertTrue(resolved.bound)

    def test_resolve_empty_enumeration_reports_unable_not_missing(self):
        """枚举彻底为空传 None：报无法枚举而非绑定不存在，仍拒绝"""
        storages = self._enumerate(lambda: [])
        with self.assertRaises(binding.StorageBindingError) as ctx:
            binding.resolve_sync_del_storage(
                "storage-jax", "u115", storages or None
            )
        self.assertIn("无法枚举", str(ctx.exception))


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

    def test_other_type_alias_normalized_to_bound(self):
        # 跨类型绑定后旧整理记录的异类型别名归一到绑定实例
        self.assertEqual(
            binding.resolve_dest_storage("115网盘Plus", self.bound),
            "storage-jax",
        )
        cross = binding.resolve_sync_del_storage(
            "storage-plus", "u115", STORAGES
        )
        self.assertEqual(
            binding.resolve_dest_storage("u115", cross), "storage-plus"
        )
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
        sleep=lambda _: None,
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

            config = SimpleNamespace(
                sync_del_storage_id="storage-main",
                sync_del_storage_ids=["storage-plus"],
            )
            task = wq.SyncDelWebhookTask(
                event_data=SimpleNamespace(),
                enabled=True,
                notify=False,
                del_source=False,
                p115_library_path="/library#/mp#/115",
                p115_force_delete_files=True,
                sync_del_storage_id=config.sync_del_storage_id,
                sync_del_storage_ids=list(config.sync_del_storage_ids),
            )
            # 入队后改配置，已入队任务仍用快照值
            config.sync_del_storage_id = "storage-other"
            config.sync_del_storage_ids = ["storage-jax"]

            queue_obj = wq.SyncDelWebhookQueue()
            worker = threading.Thread(target=queue_obj._worker, daemon=True)
            worker.start()
            self.assertTrue(queue_obj.enqueue(task))
            self.assertTrue(done.wait(timeout=5))
            queue_obj._queue.put(queue_obj._SENTINEL)
            worker.join(timeout=5)
            self.assertEqual(received["sync_del_storage_id"], "storage-main")
            self.assertEqual(
                received["sync_del_storage_ids"], ["storage-plus"]
            )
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


class TestFrontendBindingSelect(TestCase):
    """前端 dist 同步删除「绑定存储」下拉 patch 的存在性契约"""

    @classmethod
    def setUpClass(cls):
        cls.dist = (
            PLUGIN
            / "dist/assets/__federation_expose_Config-CROOrvzK.js"
        ).read_text(encoding="utf-8")

    def test_select_bound_to_config_field(self):
        self.assertIn("syncDelStorageOptions", self.dist)
        self.assertIn(
            "modelValue:Ds(c).sync_del_storage_id", self.dist
        )
        self.assertIn(
            '"onUpdate:modelValue":e=>Ds(c).sync_del_storage_id=e',
            self.dist,
        )
        self.assertIn('title:"绑定存储（主绑定）"', self.dist)

    def test_options_list_all_115_storages_no_module_filter(self):
        self.assertIn("c.sync_del_storages", self.dist)
        # 列出全部 115 存储自由选择，不再按 storage_module 过滤；
        # local 等非 115 类型不进选项，当前绑定占位保留
        self.assertIn(
            '("u115"===t.type||"115网盘Plus"===t.type'
            "||t.value===c.sync_del_storage_id)",
            self.dist,
        )
        self.assertNotIn("t.type===c.storage_module", self.dist)
        # 选项标签带类型区分
        self.assertIn('title:t.title+"（"+t.type+"）"', self.dist)
        # 空选项文案须与后端语义一致：未绑定=按类型取首个（旧行为）
        self.assertIn("不绑定（按存储类型取首个，多账号勿用）", self.dist)
        self.assertIn("绑定失效时拒绝删除不回落", self.dist)

    def test_defaults_present(self):
        self.assertIn(
            "sync_del_storage_id:null,sync_del_storage_ids:[],"
            "sync_del_storages:[]",
            self.dist,
        )


@skipUnless(_HAS_PYDANTIC, "无 pydantic 环境跳过配置模型测试")
class TestFrontendSaveRoundtrip(TestConfigCompat):
    """模拟前端整表提交：含 sync_del_storage_id 与注入的额外键"""

    def test_frontend_payload_preserves_binding(self):
        ConfigManager = self._load_config_manager()
        payload = {
            "sync_del_enabled": True,
            "sync_del_storage_id": "storage-jax",
            # get_config 注入、前端整表回传的额外键，后端应忽略不报错
            "sync_del_storages": [
                {"title": "115网盘-jax", "value": "storage-jax",
                 "type": "u115"}
            ],
            "mediaservers": [
                {"title": "Emby", "value": "Emby", "type": "emby"}
            ],
        }
        config = ConfigManager.model_validate(payload)
        self.assertEqual(config.sync_del_storage_id, "storage-jax")
        dumped = config.model_dump(mode="json")
        self.assertEqual(dumped["sync_del_storage_id"], "storage-jax")
        self.assertNotIn("sync_del_storages", dumped)
        self.assertNotIn("mediaservers", dumped)

    def test_frontend_clear_binding_to_null(self):
        ConfigManager = self._load_config_manager()
        config = ConfigManager.model_validate(
            {"sync_del_storage_id": None}
        )
        self.assertIsNone(config.sync_del_storage_id)


class TestResolveSyncDelStorages(TestCase):
    """主绑定 + 白名单集合解析与 dest 判定"""

    def _set(self, primary="storage-main", allowed=("storage-plus",)):
        return binding.resolve_sync_del_storages(
            primary, list(allowed), "115网盘Plus", STORAGES
        )

    def test_primary_plus_allowlist_set(self):
        resolved = self._set()
        self.assertEqual(resolved.primary.ref, "storage-main")
        self.assertEqual(
            [item.ref for item in resolved.allowed],
            ["storage-main", "storage-plus"],
        )
        self.assertTrue(resolved.bound)

    def test_old_single_binding_behavior_unchanged(self):
        resolved = binding.resolve_sync_del_storages(
            "storage-jax", [], "u115", STORAGES
        )
        self.assertEqual([i.ref for i in resolved.allowed], ["storage-jax"])
        dest = binding.resolve_dest_storage_in_set("u115", resolved)
        self.assertEqual(dest.ref, "storage-jax")
        with self.assertRaises(binding.StorageBindingError):
            binding.resolve_dest_storage_in_set("storage-main", resolved)

    def test_unbound_legacy_passthrough(self):
        resolved = binding.resolve_sync_del_storages(None, [], "u115", STORAGES)
        self.assertFalse(resolved.bound)
        dest = binding.resolve_dest_storage_in_set("u115", resolved)
        self.assertEqual((dest.ref, dest.type, dest.bound), ("u115", "u115", False))

    def test_allowlist_only_first_becomes_primary(self):
        resolved = binding.resolve_sync_del_storages(
            None, ["storage-plus", "storage-main"], "u115", STORAGES
        )
        self.assertEqual(resolved.primary.ref, "storage-plus")
        self.assertEqual(
            [i.ref for i in resolved.allowed],
            ["storage-plus", "storage-main"],
        )

    def test_primary_duplicated_in_allowlist_deduped(self):
        resolved = self._set(allowed=("storage-main", "storage-plus", "storage-plus"))
        self.assertEqual(
            [i.ref for i in resolved.allowed],
            ["storage-main", "storage-plus"],
        )

    def test_invalid_allowlist_id_rejects_whole_set(self):
        with self.assertRaises(binding.StorageBindingError):
            self._set(allowed=("storage-gone",))
        with self.assertRaises(binding.StorageBindingError):
            self._set(allowed=("storage-local",))
        with self.assertRaises(binding.StorageBindingError):
            binding.resolve_sync_del_storages(
                "storage-main", ["storage-plus"], "u115", None
            )

    def test_dest_plus_record_allowed_via_plus(self):
        dest = binding.resolve_dest_storage_in_set("storage-plus", self._set())
        self.assertEqual((dest.ref, dest.type), ("storage-plus", "115网盘Plus"))

    def test_dest_u115_record_allowed_via_u115(self):
        dest = binding.resolve_dest_storage_in_set("storage-main", self._set())
        self.assertEqual((dest.ref, dest.type), ("storage-main", "u115"))

    def test_dest_jax_and_outside_and_empty_rejected(self):
        for dest in ("storage-jax", "storage-other", "", None):
            with self.assertRaises(binding.StorageBindingError):
                binding.resolve_dest_storage_in_set(dest, self._set())

    def test_alias_routes_to_same_type_entry(self):
        resolved = self._set()
        self.assertEqual(
            binding.resolve_dest_storage_in_set("u115", resolved).ref,
            "storage-main",
        )
        self.assertEqual(
            binding.resolve_dest_storage_in_set("115网盘Plus", resolved).ref,
            "storage-plus",
        )

    def test_alias_without_same_type_falls_back_primary(self):
        resolved = binding.resolve_sync_del_storages(
            "storage-jax", [], "u115", STORAGES
        )
        self.assertEqual(
            binding.resolve_dest_storage_in_set("115网盘Plus", resolved).ref,
            "storage-jax",
        )

    def test_alias_same_type_multiple_rejected(self):
        resolved = binding.resolve_sync_del_storages(
            "storage-main", ["storage-jax"], "u115", STORAGES
        )
        with self.assertRaises(binding.StorageBindingError):
            binding.resolve_dest_storage_in_set("u115", resolved)
        # 实例 ID 精确命中仍放行（歧义只针对别名）
        self.assertEqual(
            binding.resolve_dest_storage_in_set("storage-jax", resolved).ref,
            "storage-jax",
        )

    def test_normalize_storage_ids(self):
        self.assertEqual(binding.normalize_storage_ids(None), [])
        self.assertEqual(binding.normalize_storage_ids(" a "), ["a"])
        self.assertEqual(
            binding.normalize_storage_ids([" a", "", None, "a", "b"]),
            ["a", "b"],
        )


@skipUnless(_HAS_PYDANTIC, "无 pydantic 环境跳过配置模型测试")
class TestAllowlistConfigCompat(TestCase):
    _load_config_manager = TestConfigCompat._load_config_manager

    def test_old_config_without_allowlist_defaults_empty(self):
        ConfigManager = self._load_config_manager()
        config = ConfigManager.model_validate(
            {"sync_del_storage_id": "storage-main"}
        )
        self.assertEqual(config.sync_del_storage_ids, [])

    def test_allowlist_normalized_deduped(self):
        ConfigManager = self._load_config_manager()
        config = ConfigManager.model_validate(
            {"sync_del_storage_ids": [" storage-plus ", "", "storage-plus"]}
        )
        self.assertEqual(config.sync_del_storage_ids, ["storage-plus"])
        dumped = config.model_dump(mode="json")
        self.assertEqual(dumped["sync_del_storage_ids"], ["storage-plus"])

    def test_allowlist_single_string_wrapped_and_none_empty(self):
        ConfigManager = self._load_config_manager()
        self.assertEqual(
            ConfigManager.model_validate(
                {"sync_del_storage_ids": "storage-plus"}
            ).sync_del_storage_ids,
            ["storage-plus"],
        )
        self.assertEqual(
            ConfigManager.model_validate(
                {"sync_del_storage_ids": None}
            ).sync_del_storage_ids,
            [],
        )

    def test_allowlist_over_cap_rejected(self):
        ConfigManager = self._load_config_manager()
        with self.assertRaises(Exception):
            ConfigManager.model_validate(
                {"sync_del_storage_ids": [f"s{i}" for i in range(17)]}
            )

    def test_frontend_payload_preserves_allowlist(self):
        ConfigManager = self._load_config_manager()
        config = ConfigManager.model_validate(
            {
                "sync_del_storage_id": "storage-main",
                "sync_del_storage_ids": ["storage-plus"],
                "sync_del_storages": [
                    {"title": "115网盘Plus", "value": "storage-plus",
                     "type": "115网盘Plus"}
                ],
            }
        )
        dumped = config.model_dump(mode="json")
        self.assertEqual(dumped["sync_del_storage_id"], "storage-main")
        self.assertEqual(dumped["sync_del_storage_ids"], ["storage-plus"])
        self.assertNotIn("sync_del_storages", dumped)

    def test_old_frontend_payload_without_allowlist_safe_downgrade(self):
        # 旧前端整表保存不带新字段：白名单为空，退回单绑定 fail-closed
        ConfigManager = self._load_config_manager()
        config = ConfigManager.model_validate(
            {"sync_del_enabled": True, "sync_del_storage_id": "storage-plus"}
        )
        self.assertEqual(config.sync_del_storage_id, "storage-plus")
        self.assertEqual(config.sync_del_storage_ids, [])


class TestFrontendAllowlistSelect(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dist = (
            PLUGIN
            / "dist/assets/__federation_expose_Config-CROOrvzK.js"
        ).read_text(encoding="utf-8")

    """前端 dist 白名单多选 patch 的存在性契约"""

    def test_allowlist_select_bound_to_config_field(self):
        self.assertIn("syncDelAllowStorageOptions", self.dist)
        self.assertIn('title:"同时放行同账号其他通道"', self.dist)
        self.assertIn(
            "modelValue:Ds(c).sync_del_storage_ids||[]", self.dist
        )
        self.assertIn(
            '"onUpdate:modelValue":e=>Ds(c).sync_del_storage_ids=e',
            self.dist,
        )
        self.assertIn('multiple:"",chips:"","closable-chips":""', self.dist)

    def test_allowlist_options_all_115_with_type_labels(self):
        self.assertIn("c.sync_del_storage_ids", self.dist)
        self.assertIn(
            '("u115"===t.type||"115网盘Plus"===t.type'
            "||a.includes(t.value))",
            self.dist,
        )
        self.assertIn("当前放行存储（列表未返回，请核对）", self.dist)
        self.assertIn("不要勾选其他账号存储", self.dist)
