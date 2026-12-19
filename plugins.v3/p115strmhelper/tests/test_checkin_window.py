"""
签到排期校验测试：旧排期在窗口外（今早场景）、窗口未到/已过、
今日已签、跨午夜窗口、改窗口清 next 的配置侧逻辑（无 pydantic 跳过）
"""

import importlib.util
from datetime import datetime
from pathlib import Path
from unittest import TestCase, skipUnless

from pytz import timezone as pytz_timezone

PLUGIN = Path(__file__).resolve().parents[1]
TZ = pytz_timezone("Asia/Shanghai")


def _load(name, relpath):
    spec = importlib.util.spec_from_file_location(name, PLUGIN / relpath)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cw = _load("checkin_window_under_test", "service/checkin_window.py")


def at(day, hh, mm, ss=0):
    return TZ.localize(datetime(2026, 12, day, hh, mm, ss))


def epoch(day, hh, mm, ss=0):
    return at(day, hh, mm, ss).timestamp()


class TestNextRunDecision(TestCase):
    WINDOW = "05:00-05:10"

    def decide(self, now, next_ts, done=False, window=None, attempted=False):
        return cw.next_run_decision(
            now,
            TZ,
            window or self.WINDOW,
            next_ts,
            done,
            attempted_today=attempted,
        )

    def test_stale_next_inside_window_executes_now(self):
        # 今早场景复现：窗口已改 05:00-05:10，旧排期 10:00:29
        action, _ = self.decide(at(19, 5, 0), epoch(19, 10, 0, 29))
        self.assertEqual(action, "execute")
        action, _ = self.decide(at(19, 5, 5), epoch(19, 10, 0, 29))
        self.assertEqual(action, "execute")

    def test_stale_next_before_window_reschedules_today(self):
        action, epoch_new = self.decide(at(19, 4, 55), epoch(19, 10, 0, 29))
        self.assertEqual(action, "reschedule")
        self.assertGreaterEqual(epoch_new, epoch(19, 5, 0))
        self.assertLessEqual(epoch_new, epoch(19, 5, 10))

    def test_valid_next_kept_before_and_inside_window(self):
        self.assertEqual(
            self.decide(at(19, 4, 55), epoch(19, 5, 7))[0], "keep"
        )
        self.assertEqual(
            self.decide(at(19, 5, 5), epoch(19, 5, 7))[0], "keep"
        )

    def test_due_next_executes(self):
        self.assertEqual(
            self.decide(at(19, 5, 10), epoch(19, 5, 7))[0], "execute"
        )

    def test_window_passed_not_done_executes_catchup(self):
        # 窗口已过、旧排期还在更晚：立即补签不等旧排期
        self.assertEqual(
            self.decide(at(19, 6, 0), epoch(19, 10, 0, 29))[0], "execute"
        )
        # 窗口已过、无排期（改窗口清 next 后）：立即补签
        self.assertEqual(self.decide(at(19, 6, 0), None)[0], "execute")
        # 窗口已过、排期已到点：执行
        self.assertEqual(
            self.decide(at(19, 10, 5), epoch(19, 10, 0, 29))[0], "execute"
        )

    def test_failed_today_next_tomorrow_keeps_no_retry_loop(self):
        # 3.1.5 回归复现：RE0 窗口 10:00-10:10，10:05 失败排明日，
        # 之后每个 tick 都不得再 execute
        for hh, mm in ((10, 10), (10, 15), (12, 0), (23, 55)):
            action, _ = self.decide(
                at(19, hh, mm),
                epoch(20, 10, 5),
                window="10:00-10:10",
                attempted=True,
            )
            self.assertEqual(action, "keep", f"{hh}:{mm}")

    def test_legacy_failed_next_tomorrow_keeps_without_attempt(self):
        # 存量状态：升级前刚失败、无 attempt 记录、next 已排明日，
        # 窗口内/已过都 keep，部署后立即止血不多跑一轮
        for hh, mm in ((10, 7), (10, 15)):
            action, _ = self.decide(
                at(19, hh, mm), epoch(20, 10, 5), window="10:00-10:10"
            )
            self.assertEqual(action, "keep", f"{hh}:{mm}")

    def test_stale_today_next_not_attempted_still_executes(self):
        # 旧排期是今日窗口外时刻且未尝试：仍立即补签，不被兜底误伤
        self.assertEqual(
            self.decide(at(19, 10, 15), epoch(19, 15, 0),
                        window="10:00-10:10")[0],
            "execute",
        )

    def test_attempted_today_missing_next_reschedules_tomorrow(self):
        # 今日已失败、排期被清（改窗口等）：重排明日，今天不再执行
        action, epoch_new = self.decide(
            at(19, 10, 15), None, window="10:00-10:10", attempted=True
        )
        self.assertEqual(action, "reschedule")
        self.assertGreaterEqual(epoch_new, epoch(20, 10, 0))
        self.assertLessEqual(epoch_new, epoch(20, 10, 10))

    def test_attempted_cross_midnight_tail_keeps(self):
        # 跨午夜尾段 00:30 失败，scheduler 排「明日起始日」窗口
        # （21 日 23:00 起）：后续 tick keep，不在尾段内循环重试
        action, _ = self.decide(
            at(20, 0, 35),
            epoch(21, 23, 20),
            window="23:00-01:00",
            attempted=True,
        )
        self.assertEqual(action, "keep")
        # 23:30 失败排明日窗口：当晚后续 tick 同样 keep
        action, _ = self.decide(
            at(19, 23, 40),
            epoch(20, 23, 20),
            window="23:00-01:00",
            attempted=True,
        )
        self.assertEqual(action, "keep")

    def test_no_next_before_window_reschedules_today(self):
        action, epoch_new = self.decide(at(19, 4, 0), None)
        self.assertEqual(action, "reschedule")
        self.assertGreaterEqual(epoch_new, epoch(19, 5, 0))
        self.assertLessEqual(epoch_new, epoch(19, 5, 10))

    def test_done_today_keeps_tomorrow_window_next(self):
        self.assertEqual(
            self.decide(at(19, 5, 6), epoch(20, 5, 8), done=True)[0], "keep"
        )

    def test_done_today_stale_next_reschedules_tomorrow(self):
        # 今日已签但排期还停在今天/窗口外：重排明日，防重复签
        for stale in (epoch(19, 10, 0), epoch(20, 10, 0), None):
            action, epoch_new = self.decide(at(19, 5, 6), stale, done=True)
            self.assertEqual(action, "reschedule")
            self.assertGreaterEqual(epoch_new, epoch(20, 5, 0))
            self.assertLessEqual(epoch_new, epoch(20, 5, 10))

    def test_cross_midnight_window_parse(self):
        ws, we = cw.parse_window_for_date("23:00-01:00", at(19, 0, 0).date(), TZ)
        self.assertEqual(ws, at(19, 23, 0))
        self.assertEqual(we, at(20, 1, 0))

    def test_cross_midnight_tail_keeps_tonight_next(self):
        # 昨晚已签、排期今晚：凌晨尾段内不提前执行
        action, _ = self.decide(
            at(19, 0, 30), epoch(19, 23, 20), window="23:00-01:00"
        )
        self.assertEqual(action, "keep")

    def test_cross_midnight_tail_stale_next_executes(self):
        action, _ = self.decide(
            at(19, 0, 30), epoch(20, 23, 20), window="23:00-01:00"
        )
        self.assertEqual(action, "execute")

    def test_cross_midnight_after_tail_reschedules_tonight(self):
        action, epoch_new = self.decide(
            at(19, 2, 0), epoch(19, 10, 0), window="23:00-01:00"
        )
        self.assertEqual(action, "reschedule")
        self.assertGreaterEqual(epoch_new, epoch(19, 23, 0))
        self.assertLessEqual(epoch_new, epoch(20, 1, 0))

    def test_invalid_range_falls_back_default(self):
        ws, we = cw.parse_window_for_date("bad", at(19, 0, 0).date(), TZ)
        self.assertEqual((ws.hour, we.hour), (6, 9))


try:
    import pydantic  # noqa: F401

    _HAS_PYDANTIC = True
except ImportError:
    _HAS_PYDANTIC = False


@skipUnless(_HAS_PYDANTIC, "无 pydantic 环境跳过配置侧用例")
class TestConfigWindowChangeClearsNext(TestCase):
    def test_window_change_clears_next_but_first_load_does_not(self):
        # 配置模块依赖宿主 app.sdk，本地无宿主时由契约测试覆盖；
        # 这里仅在依赖齐全时验证 update_config 的清排期行为
        try:
            config_mod = _load("core_config_under_test", "core/config.py")
        except Exception:
            self.skipTest("宿主依赖不可用")
        manager = config_mod.ConfigManager()
        saved = {}

        class FakePlugin:
            def save_data(self, key, value, plugin_id=None):
                saved[key] = value

        manager.bind_plugin(FakePlugin())
        # 首次加载（启动读存量配置）不清排期
        self.assertTrue(
            manager.update_config({"p115_checkin_time_range": "05:00-05:10"})
        )
        self.assertNotIn("p115_checkin_next_run_ts", saved)
        # 用户改窗口清旧排期
        self.assertTrue(
            manager.update_config({"p115_checkin_time_range": "06:00-06:10"})
        )
        self.assertIn("p115_checkin_next_run_ts", saved)
        self.assertIsNone(saved["p115_checkin_next_run_ts"])
        # 窗口未变不清
        saved.clear()
        self.assertTrue(
            manager.update_config({"p115_checkin_time_range": "06:00-06:10"})
        )
        self.assertNotIn("p115_checkin_next_run_ts", saved)
