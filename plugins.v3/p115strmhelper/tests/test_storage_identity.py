import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from unittest import TestCase
from unittest.mock import patch


def _load_identity():
    """
    按文件路径加载存储身份模块，避免依赖宿主插件加载链
    """
    path = Path(__file__).resolve().parents[1] / "helper/transfer/storage_identity.py"
    spec = importlib.util.spec_from_file_location("p115_storage_identity_contract", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class _FakeStorageHelper:
    """
    复刻宿主 StorageHelper 的别名解析语义：类型别名等价于该类型首实例
    """

    def __init__(self, references):
        self.references = references

    def is_same_storage(self, left, right):
        if left == right:
            return True
        if not left or not right:
            return False
        return self.references.get(left, left) == self.references.get(right, right)

    def get_storage_id(self, storage):
        return self.references.get(storage, storage)

    def get_storage_type(self, storage):
        for alias, target in self.references.items():
            if target == storage:
                return alias
        return storage


def _fake_services(references):
    """
    构造只暴露 StorageHelper 的 app.sdk.services 假模块
    """
    services = ModuleType("app.sdk.services")
    services.StorageHelper = lambda: _FakeStorageHelper(references)
    app_package = ModuleType("app")
    sdk_package = ModuleType("app.sdk")
    app_package.sdk = sdk_package
    sdk_package.services = services
    return {
        "app": app_package,
        "app.sdk": sdk_package,
        "app.sdk.services": services,
    }


class TestStorageIdentity(TestCase):
    """
    验证 V3 存储实例 ID 与旧提供方类型别名的等价比对
    """

    def setUp(self):
        self.module = _load_identity()
        self.module._cache.clear()

    def test_type_alias_matches_first_instance(self):
        modules = _fake_services({"115网盘Plus": "storage-93b7"})
        with patch.dict(sys.modules, modules):
            self.assertTrue(self.module.same_storage("115网盘Plus", "storage-93b7"))
            self.assertTrue(self.module.same_storage("storage-93b7", "115网盘Plus"))

    def test_two_instances_of_same_type_stay_distinct(self):
        modules = _fake_services(
            {
                "u115": "storage-8e30",
                "storage-8e30": "storage-8e30",
                "storage-mxif": "storage-mxif",
            }
        )
        with patch.dict(sys.modules, modules):
            self.assertFalse(self.module.same_storage("storage-8e30", "storage-mxif"))
            self.assertFalse(self.module.same_storage("u115", "storage-mxif"))

    def test_equal_strings_short_circuit(self):
        self.assertTrue(self.module.same_storage("115网盘Plus", "115网盘Plus"))

    def test_invalid_references_are_not_matched(self):
        self.assertFalse(self.module.same_storage(None, "115网盘Plus"))
        self.assertFalse(self.module.same_storage("", "115网盘Plus"))
        self.assertFalse(self.module.same_storage("115网盘Plus", 123))

    def test_host_failure_falls_back_to_false(self):
        class _Broken:
            def __init__(self):
                raise RuntimeError("host unavailable")

        services = ModuleType("app.sdk.services")
        services.StorageHelper = _Broken
        modules = {"app.sdk.services": services}
        with patch.dict(sys.modules, modules):
            self.assertFalse(self.module.same_storage("115网盘Plus", "storage-93b7"))

    def test_storage_references_include_id_and_type(self):
        modules = _fake_services({"115网盘Plus": "storage-93b7"})
        with patch.dict(sys.modules, modules):
            references = self.module.storage_references("storage-93b7")
        self.assertIn("storage-93b7", references)
        self.assertIn("115网盘Plus", references)


    def test_second_instance_does_not_gain_type_alias(self):
        """
        同类型第二实例不会被别名匹配到首实例
        """
        modules = _fake_services({"u115": "storage-8e30", "storage-8e30": "storage-8e30"})
        with patch.dict(sys.modules, modules):
            references = self.module.storage_references("storage-mxif")
        self.assertEqual(references, {"storage-mxif"})

    def test_storage_references_without_host_keeps_original(self):
        self.assertEqual(self.module.storage_references("115网盘Plus"), {"115网盘Plus"})
        self.assertEqual(self.module.storage_references(""), set())
