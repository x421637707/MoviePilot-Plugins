"""
同步删除间隔与重试测试：115 删除异步串行占用，忙碌被拒后退避重试
"""

from types import SimpleNamespace
from unittest import TestCase

from test_p115_cleanup import AUDIO, M, ROOT, SUB, VIDEO, FakeChain, mod


class FakeTime:
    def __init__(self, now=1000.0):
        self.now = now
        self.sleeps = []

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class BusyChain(FakeChain):
    """前 busy 次删除返回 False（115 忙碌拒绝），之后正常删除"""

    def __init__(self, *args, busy=0, vanish=False, mutate=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.busy = busy
        self.vanish = vanish
        self.mutate = mutate
        self.delete_calls = 0
        self._failed_once = False

    def delete_file(self, item):
        self.delete_calls += 1
        if self.delete_calls <= self.busy:
            self._failed_once = True
            if self.vanish:
                # 首删实际已生效但返回 False
                self.files.discard(item.path.rstrip("/"))
            return False
        return super().delete_file(item)

    def get_file_item_strict(self, storage, path):
        item = super().get_file_item_strict(storage, path)
        if self.mutate and self._failed_once and item is not None:
            return SimpleNamespace(
                storage=item.storage,
                type=item.type,
                path=item.path,
                name=item.name,
                fileid="replaced-fileid",
            )
        return item


def make_cleaner(chain, fake_time):
    return mod.P115Cleaner(
        chain, VIDEO, SUB, AUDIO, sleep=fake_time.sleep, clock=fake_time.clock
    )


class DeleteIntervalAndRetry(TestCase):
    def setUp(self):
        self._saved_last = mod.P115Cleaner._last_delete_at
        mod.P115Cleaner._last_delete_at = 0.0
        self.time = FakeTime()

    def tearDown(self):
        mod.P115Cleaner._last_delete_at = self._saved_last

    def test_busy_failure_retries_until_success(self):
        c = BusyChain([f"{M}/Movie.mkv"], busy=2)
        r = make_cleaner(c, self.time).delete_video_group(
            "u115", f"{M}/Movie.mkv", ROOT
        )
        self.assertTrue(r.ok, r)
        self.assertTrue(r.video_deleted)
        self.assertEqual(c.files, set())
        # 视频两次忙碌失败退避 5/10 秒，目录删除前补间隔 3 秒
        self.assertEqual(self.time.sleeps[:2], [5.0, 10.0])
        self.assertIn(3.0, self.time.sleeps)

    def test_target_vanished_before_retry_counts_as_deleted(self):
        c = BusyChain([f"{M}/Movie.mkv"], busy=1, vanish=True)
        r = make_cleaner(c, self.time).delete_video_group(
            "u115", f"{M}/Movie.mkv", ROOT
        )
        self.assertTrue(r.ok, r)
        self.assertTrue(r.video_deleted)
        # 视频只删一次，重试前复核已不存在不再删；其后只有两级空目录删除
        self.assertEqual(c.delete_calls, 3)
        self.assertEqual(c.files, set())

    def test_identity_change_stops_retry_fail_closed(self):
        c = BusyChain([f"{M}/Movie.mkv"], busy=1, mutate=True)
        r = make_cleaner(c, self.time).delete_video_group(
            "u115", f"{M}/Movie.mkv", ROOT
        )
        self.assertFalse(r.ok)
        self.assertEqual(c.delete_calls, 1)
        self.assertIn(f"{M}/Movie.mkv", c.files)

    def test_retry_exhaustion_reports_failure(self):
        c = BusyChain([f"{M}/Movie.mkv"], busy=99)
        r = make_cleaner(c, self.time).delete_video_group(
            "u115", f"{M}/Movie.mkv", ROOT
        )
        self.assertFalse(r.ok)
        self.assertEqual(r.reason, "视频删除失败，未处理字幕与目录")
        self.assertEqual(c.delete_calls, 5)
        self.assertEqual(self.time.sleeps, [5.0, 10.0, 20.0, 30.0])
        self.assertIn(f"{M}/Movie.mkv", c.files)

    def test_min_interval_between_consecutive_deletes(self):
        c = BusyChain([f"{M}/Movie.mkv", f"{M}/Movie.zh-CN.ass"])
        r = make_cleaner(c, self.time).delete_video_group(
            "u115", f"{M}/Movie.mkv", ROOT
        )
        self.assertTrue(r.ok, r)
        # 视频→字幕→目录→上级目录共 4 次删除，后 3 次各补等 3 秒间隔
        self.assertEqual(self.time.sleeps, [3.0, 3.0, 3.0])

    def test_interval_state_shared_across_cleaner_instances(self):
        c = BusyChain([f"{M}/Movie.mkv", f"{ROOT}/电影/Other/Other.mkv"])
        make_cleaner(c, self.time).delete_video_group(
            "u115", f"{M}/Movie.mkv", ROOT
        )
        sleeps_before = list(self.time.sleeps)
        # 新任务新建清理器，紧接着删下一部：首删也要补间隔
        r = make_cleaner(c, self.time).delete_video_group(
            "u115", f"{ROOT}/电影/Other/Other.mkv", ROOT
        )
        self.assertTrue(r.ok, r)
        self.assertEqual(self.time.sleeps[len(sleeps_before)], 3.0)
