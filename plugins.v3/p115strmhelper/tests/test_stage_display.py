"""
整理覆盖暂存名还原正式文件名的回归测试

覆盖：临时名识别（本地 .mp-stage- / 远端 mp-stage- 带扩展名 / 备份 mp-backup-）、
暂存步骤经覆盖裁决步骤反查、备份步骤与提升步骤直接反查、未命中时保持原样。
宿主整理步骤载荷字段以 app/modules/filemanager/transhandler.py 为准：
暂存步骤 intent 含 source/target_storage/target_path，重命名步骤含 source_path/target_path，
覆盖裁决步骤 intent 含 source/target_storage/target_path。
"""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from unittest import TestCase
from unittest.mock import patch


class _Query:
    """链式查询桩，仅保留调用顺序不解析过滤条件"""

    def where(self, *args, **kwargs):
        """忽略 where 条件并返回自身"""
        return self

    def order_by(self, *args, **kwargs):
        """忽略排序条件并返回自身"""
        return self

    def limit(self, *args, **kwargs):
        """忽略条数限制并返回自身"""
        return self


class _Scalars:
    """scalars 结果桩"""

    def __init__(self, rows):
        """保存待返回的行"""
        self._rows = rows

    def all(self):
        """返回全部预置行"""
        return list(self._rows)


class _Result:
    """execute 结果桩"""

    def __init__(self, rows):
        """保存待返回的行"""
        self._rows = rows

    def all(self):
        """按行返回查询结果"""
        return list(self._rows)

    def scalars(self):
        """按标量列返回查询结果"""
        return _Scalars(self._rows)


class _Session:
    """按查询顺序返回预置结果的会话桩"""

    def __init__(self, results):
        """保存预置查询结果"""
        self._results = list(results)

    def execute(self, statement):
        """返回下一个预置结果"""
        if not self._results:
            raise AssertionError("出现了测试未预置的额外查询")
        return self._results.pop(0)


class _Column:
    """模型列桩，支持 in_ 构造过滤表达式"""

    def in_(self, values):
        """忽略候选集合返回自身"""
        return self

    def desc(self):
        """忽略倒序修饰返回自身"""
        return self


class _StepModel:
    """整理步骤模型桩"""

    id = _Column()
    task_id = _Column()
    kind = _Column()
    intent_payload = _Column()


class _DbOper:
    """数据操作基类桩，解析逻辑由静态方法直接验证"""


class _Logger:
    """日志桩，记录级别与内容"""

    def __init__(self):
        """初始化日志记录列表"""
        self.messages = []

    def info(self, message):
        """记录信息日志"""
        self.messages.append(("info", message))

    def warn(self, message):
        """记录告警日志"""
        self.messages.append(("warn", message))


class _FakeOper:
    """临时名解析操作桩，可配置返回值或抛出异常"""

    result = None
    error = None

    def resolve(self, temp_path):
        """按配置返回正式文件名或抛出异常"""
        if self.error:
            raise self.error
        return self.result


class TestStageDisplay(TestCase):
    """暂存名还原正式文件名的回归测试"""

    def setUp(self):
        """隔离宿主依赖后加载待测模块"""
        self.logger = _Logger()

        sqlalchemy = ModuleType("sqlalchemy")
        sqlalchemy.select = lambda *columns: _Query()
        app_module = ModuleType("app")
        app_db = ModuleType("app.db")
        app_db_base = ModuleType("app.db.base")
        app_db_base.DbOper = _DbOper
        app_db_models = ModuleType("app.db.models")
        app_db_step = ModuleType("app.db.models.transferexecutionstep")
        app_db_step.TransferExecutionStep = _StepModel
        app_sdk = ModuleType("app.sdk")
        app_sdk_logging = ModuleType("app.sdk.logging")
        app_sdk_logging.logger = self.logger

        modules = patch.dict(
            sys.modules,
            {
                "sqlalchemy": sqlalchemy,
                "app": app_module,
                "app.db": app_db,
                "app.db.base": app_db_base,
                "app.db.models": app_db_models,
                "app.db.models.transferexecutionstep": app_db_step,
                "app.sdk": app_sdk,
                "app.sdk.logging": app_sdk_logging,
            },
        )
        modules.start()
        self.addCleanup(modules.stop)

        path = (
            Path(__file__).resolve().parents[1]
            / "helper/transfer/stage_display.py"
        )
        spec = importlib.util.spec_from_file_location("transfer_stage_display", path)
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)

    def test_is_temp_name(self):
        """识别本地暂存名、远端带扩展名暂存名与备份名，正式文件名不受影响"""
        is_temp = self.module.is_temp_name
        self.assertTrue(is_temp(".mp-stage-0123456789abcdef01234567"))
        self.assertTrue(is_temp("mp-stage-0123456789abcdef01234567.mkv"))
        self.assertTrue(is_temp("mp-backup-0123456789abcdef01234567.mkv"))
        self.assertFalse(is_temp("UNSEEN通灵者之战 - S01E01 - 2160p.mkv"))
        self.assertFalse(is_temp(""))
        self.assertFalse(is_temp("mp-stage-xyz.mkv"))

    def test_resolve_promote_step(self):
        """提升步骤按 source_path 命中暂存名并返回 target_path 文件名"""
        temp_path = "/01已归档媒体库/电影/示例 (2026)/.mp-stage-0123456789abcdef01234567"
        final_path = "/01已归档媒体库/电影/示例 (2026)/示例 (2026) - 2160p.mkv"
        session = _Session([
            _Result([
                ("t1", "promote_overwrite_target", {
                    "source_path": temp_path,
                    "target_path": final_path,
                }),
            ]),
        ])
        resolved = self.module.TransferStageNameOper._resolve_in_session(session, temp_path)
        self.assertEqual(resolved, "示例 (2026) - 2160p.mkv")

    def test_resolve_backup_step(self):
        """备份步骤按 target_path 命中备份名并返回 source_path 文件名"""
        temp_path = "/01已归档媒体库/电影/示例 (2026)/mp-backup-0123456789abcdef01234567.mkv"
        final_path = "/01已归档媒体库/电影/示例 (2026)/示例 (2026) - 2160p.mkv"
        session = _Session([
            _Result([
                ("t2", "backup_overwrite_target", {
                    "source_path": final_path,
                    "target_path": temp_path,
                }),
            ]),
        ])
        resolved = self.module.TransferStageNameOper._resolve_in_session(session, temp_path)
        self.assertEqual(resolved, "示例 (2026) - 2160p.mkv")

    def test_resolve_stage_step_via_decision(self):
        """暂存步骤按冻结源与存储匹配覆盖裁决步骤取得正式文件名"""
        temp_path = "/01已归档媒体库/电影/示例 (2026)/mp-stage-0123456789abcdef01234567.mkv"
        final_path = "/01已归档媒体库/电影/示例 (2026)/示例 (2026) - 2160p.mkv"
        source = {"storage": "115网盘Plus", "path": "/下载/示例 (2026).mkv"}
        session = _Session([
            _Result([
                ("t3", "stage_overwrite_target", {
                    "source": source,
                    "target_storage": "115网盘Plus",
                    "target_path": temp_path,
                }),
            ]),
            _Result([
                {
                    "source": source,
                    "target_storage": "115网盘Plus",
                    "target_path": final_path,
                },
            ]),
        ])
        resolved = self.module.TransferStageNameOper._resolve_in_session(session, temp_path)
        self.assertEqual(resolved, "示例 (2026) - 2160p.mkv")

    def test_resolve_missing_returns_none(self):
        """路径不匹配时不误用其他步骤结果"""
        temp_path = "/01已归档媒体库/电影/示例 (2026)/mp-stage-0123456789abcdef01234567.mkv"
        session = _Session([
            _Result([
                ("t4", "backup_overwrite_target", {
                    "source_path": "/other/无关文件.mkv",
                    "target_path": "/other/mp-backup-0123456789abcdef01234567.mkv",
                }),
            ]),
        ])
        self.assertIsNone(
            self.module.TransferStageNameOper._resolve_in_session(session, temp_path)
        )

    def test_resolve_display_name_variants(self):
        """展示名：非临时名原样返回，解析失败回落临时名，命中返回正式文件名"""
        resolve = self.module.resolve_display_name
        with patch.object(self.module, "TransferStageNameOper", _FakeOper):
            _FakeOper.result = None
            _FakeOper.error = None
            self.assertEqual(resolve("正式文件.mkv", "/dir"), "正式文件.mkv")
            self.assertEqual(
                resolve("mp-stage-0123456789abcdef01234567.mkv", None),
                "mp-stage-0123456789abcdef01234567.mkv",
            )

            _FakeOper.result = "正式文件.mkv"
            self.assertEqual(
                resolve("mp-stage-0123456789abcdef01234567.mkv", "/dir"),
                "正式文件.mkv",
            )

            _FakeOper.result = None
            self.assertEqual(
                resolve("mp-backup-0123456789abcdef01234567.mkv", "/dir"),
                "mp-backup-0123456789abcdef01234567.mkv",
            )

            _FakeOper.error = RuntimeError("数据库不可用")
            self.assertEqual(
                resolve("mp-stage-0123456789abcdef01234567.mkv", "/dir"),
                "mp-stage-0123456789abcdef01234567.mkv",
            )
            _FakeOper.error = None
        self.assertTrue(any(level == "info" for level, _ in self.logger.messages))
        self.assertTrue(any(level == "warn" for level, _ in self.logger.messages))
