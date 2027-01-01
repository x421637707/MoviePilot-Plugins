"""MediaServerNotifyPlus 跨类型残留去重测试（备件，未部署）。

背景：2026-12-22 用户只删《吞噬星空 合集篇》唯一一季第 7 季
（16:54 Season 条目），Series 父条目成空壳，21:50 全库校验移除
空壳再发 library.deleted，插件渲染成第二次「已删除整剧」。
本组用例锁定：窗口内同剧 Series 整剧删除抑制、无先行记录/超窗/
不同剧/不同服务器不抑制、状态持久化与损坏 fail-open。
"""

import importlib.util
import json
import os
import pathlib
import tempfile
import threading
import unittest
from types import SimpleNamespace

_CORE_PATH = pathlib.Path(__file__).resolve().parent.parent / "core.py"
_spec = importlib.util.spec_from_file_location(
    "mediaservernotifyplus_core_residual", _CORE_PATH)
core = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(core)

MediaServerNotifyCore = core.MediaServerNotifyCore
HOUR = 3600
T0 = 1_767_000_000.0  # 任意固定起点，时钟由 stub 注入


def make_info(raw, **overrides):
    fields = dict(
        json_object=raw, channel="emby", server_name="家庭媒体库",
        item_id=None, item_type="TV", season_id=None, episode_id=None,
        item_name="", overview="", image_url="", user_name="", client="",
        device_name="", percentage=None, ip="", session_id=None,
    )
    fields.update(overrides)
    return SimpleNamespace(**fields)


def season_deleted_raw(series_id="series-1", name="吞噬星空 合集篇",
                       season=7):
    item = {"Id": f"season-{season}", "Name": f"第 {season} 季",
            "Type": "Season", "SeriesName": name, "IndexNumber": season}
    if series_id:
        item["SeriesId"] = series_id
    return {
        "Title": f"Z4Pro 上已移除了 {name} 中的 12 项",
        "Description": f"S{season:02d} E01-E12",
        "Event": "library.deleted",
        "Item": item,
    }


def episode_deleted_raw(series_id="series-1", name="吞噬星空 合集篇"):
    return {
        "Title": f"Z4Pro 上已移除了 {name} 中的 1 项",
        "Description": "S07 E01",
        "Event": "library.deleted",
        "Item": {"Id": "ep-1", "Name": "第 1 集", "Type": "Episode",
                 "SeriesId": series_id, "SeriesName": name,
                 "ParentIndexNumber": 7, "IndexNumber": 1},
    }


def aggregated_partial_raw(series_id="series-1", name="吞噬星空 合集篇",
                           description="S07 E01-E12", count=12):
    return {
        "Title": f"Z4Pro 上已移除了 {name} 中的 {count} 项",
        "Description": description,
        "Event": "library.deleted",
        "Item": {"Id": series_id, "Name": name, "Type": "Series"},
    }


def series_whole_raw(series_id="series-1", name="吞噬星空 合集篇"):
    return {
        "Title": f"已删除了 Z4Pro 中的 {name}",
        "Description": "一部国漫的简介。",
        "Event": "library.deleted",
        "Item": {"Id": series_id, "Name": name, "Type": "Series"},
    }


class ResidualStubPlugin(MediaServerNotifyCore):
    """文件状态 stub：镜像 __init__ 适配的 JSON 读写与损坏标记。"""

    _notification_type = "test"

    def __init__(self, state_path, now=T0):
        self._initialize_core()
        self._enabled = True
        self._accepting_events = True
        self._types = ["library_added", "library_deleted"]
        self._aggregate_enabled = False
        self._dedupe_library = 30
        self._dedupe_playback = 30
        self.sent = []
        self.infos = []
        self.debugs = []
        self.state_path = pathlib.Path(state_path)
        self.now = now
        self.fail_save = False

    def _residual_now(self):
        return self.now

    def _residual_state_load(self):
        if not self.state_path.exists():
            return None
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except Exception:
            return {"corrupt": True}

    def _residual_state_save(self, state):
        if self.fail_save:
            raise OSError("模拟写入失败")
        # 镜像 __init__ 的唯一 tmp 名原子写（3.1.20 起）。
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(self.state_path.parent),
            prefix=self.state_path.name + ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(state, handle, ensure_ascii=False)
            os.replace(tmp_name, self.state_path)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def _service_allowed(self, info):
        return True

    def _enrich_context(self, info, context):
        return None

    def _log_info(self, message):
        self.infos.append(message)

    def _log_debug(self, message):
        self.debugs.append(message)

    def _log_error(self, message):
        raise AssertionError(message)

    def post_message(self, **kwargs):
        self.sent.append(kwargs)

    def fire(self, raw, event="library.deleted", **overrides):
        info = make_info(raw, event=event, **overrides)
        self.handle_webhook(SimpleNamespace(event_data=info))


class ResidualDedupTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state_path = pathlib.Path(self.tmp.name) / "residual.json"

    def plugin(self, now=T0):
        return ResidualStubPlugin(self.state_path, now=now)

    def test_swallowed_star_timeline_suppressed(self):
        # 复现 2026-12-22 时间线：16:54 删第 7 季，约 4 小时 56 分
        # 后 Series 空壳被全库校验移除，只应收到第一条通知。
        plugin = self.plugin()
        plugin.fire(season_deleted_raw())
        self.assertEqual(len(plugin.sent), 1)
        plugin.now = T0 + 4 * HOUR + 56 * 60
        plugin.fire(series_whole_raw())
        self.assertEqual(len(plugin.sent), 1)
        suppressed = [line for line in plugin.infos
                      if "[residual-dedup]" in line and "已抑制" in line]
        self.assertEqual(len(suppressed), 1)
        self.assertIn("吞噬星空 合集篇", suppressed[0])
        self.assertIn("4.9 小时前", suppressed[0])

    def test_series_alone_not_suppressed(self):
        plugin = self.plugin()
        plugin.fire(series_whole_raw())
        self.assertEqual(len(plugin.sent), 1)
        self.assertIn("已删除整剧", plugin.sent[0]["title"])

    def test_over_window_not_suppressed(self):
        plugin = self.plugin()
        plugin.fire(season_deleted_raw())
        plugin.now = T0 + 48 * HOUR + 1
        plugin.fire(series_whole_raw())
        self.assertEqual(len(plugin.sent), 2)
        self.assertIn("已删除整剧", plugin.sent[1]["title"])

    def test_exactly_window_suppressed(self):
        plugin = self.plugin()
        plugin.fire(season_deleted_raw())
        plugin.now = T0 + 48 * HOUR
        plugin.fire(series_whole_raw())
        self.assertEqual(len(plugin.sent), 1)

    def test_different_series_not_suppressed(self):
        plugin = self.plugin()
        plugin.fire(season_deleted_raw())
        plugin.now = T0 + HOUR
        plugin.fire(series_whole_raw(series_id="series-2", name="另一部剧"))
        self.assertEqual(len(plugin.sent), 2)

    def test_same_name_different_id_not_suppressed(self):
        # 两侧都有稳定 Id 且不相交：同名也视为不同剧，不抑制。
        plugin = self.plugin()
        plugin.fire(season_deleted_raw(series_id="series-1"))
        plugin.now = T0 + HOUR
        plugin.fire(series_whole_raw(series_id="series-9"))
        self.assertEqual(len(plugin.sent), 2)

    def test_name_fallback_when_series_id_missing(self):
        plugin = self.plugin()
        plugin.fire(season_deleted_raw(series_id=None))
        plugin.now = T0 + HOUR
        plugin.fire(series_whole_raw(series_id="whatever"))
        self.assertEqual(len(plugin.sent), 1)

    def test_different_server_not_suppressed(self):
        plugin = self.plugin()
        plugin.fire(season_deleted_raw(), server_name="服务器甲")
        plugin.now = T0 + HOUR
        plugin.fire(series_whole_raw(), server_name="服务器乙")
        self.assertEqual(len(plugin.sent), 2)

    def test_episode_then_series_suppressed(self):
        plugin = self.plugin()
        plugin.fire(episode_deleted_raw())
        self.assertEqual(len(plugin.sent), 1)
        plugin.now = T0 + 2 * HOUR
        plugin.fire(series_whole_raw())
        self.assertEqual(len(plugin.sent), 1)

    def test_aggregated_partial_then_shell_suppressed(self):
        # 聚合形态的部分移除（Item 为 Series 级、带季集与数量）
        # 同样是先行记录，其后空壳删除抑制。
        plugin = self.plugin()
        plugin.fire(aggregated_partial_raw())
        self.assertEqual(len(plugin.sent), 1)
        plugin.now = T0 + 5 * HOUR
        plugin.fire(series_whole_raw())
        self.assertEqual(len(plugin.sent), 1)

    def test_partial_after_season_not_suppressed_then_shell(self):
        # 只抑制整剧形态：删一季后再删其余季（聚合部分移除）
        # 照常通知，之后的空壳才抑制。
        plugin = self.plugin()
        plugin.fire(season_deleted_raw(season=7))
        plugin.now = T0 + HOUR
        plugin.fire(aggregated_partial_raw(description="S06 E01-E12"))
        self.assertEqual(len(plugin.sent), 2)
        plugin.now = T0 + 6 * HOUR
        plugin.fire(series_whole_raw())
        self.assertEqual(len(plugin.sent), 2)

    def test_season_and_episode_never_suppressed(self):
        plugin = self.plugin()
        plugin.fire(season_deleted_raw(season=7))
        plugin.now = T0 + HOUR
        plugin.fire(episode_deleted_raw())
        plugin.now = T0 + 2 * HOUR
        plugin.fire(season_deleted_raw(season=6))
        self.assertEqual(len(plugin.sent), 3)

    def test_movie_never_recorded_nor_suppressed(self):
        plugin = self.plugin()
        movie = {
            "Title": "已删除了 Z4Pro 中的 吞噬星空 合集篇",
            "Description": "电影简介。",
            "Event": "library.deleted",
            "Item": {"Id": "movie-1", "Name": "吞噬星空 合集篇",
                     "Type": "Movie"},
        }
        plugin.fire(movie, item_type="MOV")
        plugin.now = T0 + HOUR
        plugin.fire(series_whole_raw())
        self.assertEqual(len(plugin.sent), 2)

    def test_persistence_across_instances(self):
        first = self.plugin()
        first.fire(season_deleted_raw())
        self.assertEqual(len(first.sent), 1)
        # 新实例（模拟插件重启）读同一状态文件仍能抑制。
        second = self.plugin(now=T0 + 5 * HOUR)
        second.fire(series_whole_raw())
        self.assertEqual(second.sent, [])

    def test_corrupt_state_fail_open(self):
        self.state_path.write_text("{不是JSON", encoding="utf-8")
        plugin = self.plugin()
        plugin.fire(series_whole_raw())
        self.assertEqual(len(plugin.sent), 1)
        self.assertTrue(any("fail-open" in line for line in plugin.infos))

    def test_corrupt_state_recovers_on_next_record(self):
        self.state_path.write_text("{不是JSON", encoding="utf-8")
        plugin = self.plugin()
        plugin.fire(season_deleted_raw())
        self.assertEqual(len(plugin.sent), 1)
        plugin.now = T0 + HOUR
        plugin.fire(series_whole_raw())
        self.assertEqual(len(plugin.sent), 1)

    def test_save_failure_fail_open(self):
        plugin = self.plugin()
        plugin.fire(season_deleted_raw())
        self.assertEqual(len(plugin.sent), 1)
        # 消费记录的写入失败：fail-open 照常发整剧删除通知。
        plugin.fail_save = True
        plugin.now = T0 + HOUR
        plugin.fire(series_whole_raw())
        self.assertEqual(len(plugin.sent), 2)
        self.assertTrue(any("状态写入失败" in line
                            for line in plugin.infos))

    def test_record_save_failure_still_notifies(self):
        plugin = self.plugin()
        plugin.fail_save = True
        plugin.fire(season_deleted_raw())
        self.assertEqual(len(plugin.sent), 1)
        plugin.fail_save = False
        plugin.now = T0 + HOUR
        plugin.fire(series_whole_raw())
        # 记录没落盘，空壳无法抑制，照常通知（漏抑制不多吞）。
        self.assertEqual(len(plugin.sent), 2)

    def test_suppression_consumes_record(self):
        # 同一先行删除只抑制一次：空壳抑制后，窗口内重新入库再
        # 真删整剧应照常通知。
        plugin = self.plugin()
        plugin.fire(season_deleted_raw())
        plugin.now = T0 + 5 * HOUR
        plugin.fire(series_whole_raw())
        self.assertEqual(len(plugin.sent), 1)
        plugin.now = T0 + 6 * HOUR
        plugin.fire(series_whole_raw())
        self.assertEqual(len(plugin.sent), 2)

    def test_concurrent_gate_records_not_lost(self):
        # 3.1.20 回归：webhook 线程并发删季，gate 的 load-modify-save
        # 须串行，16 部剧的先行记录一条不丢、无写入失败日志。
        # 修复前固定 tmp 名并发保存大概率 FileNotFound 且记录互相覆盖。
        plugin = self.plugin()
        context = {"title": "", "server": "家庭媒体库", "channel": "emby",
                   "season_episode": "S01", "file_count": "12"}
        barrier = threading.Barrier(16)

        def worker(index):
            raw = season_deleted_raw(series_id=f"series-{index}",
                                     name=f"剧{index}")
            barrier.wait()
            plugin._residual_delete_gate(make_info(raw), context)

        threads = [threading.Thread(target=worker, args=(i,))
                   for i in range(16)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertFalse(any("状态写入失败" in line
                             for line in plugin.infos))
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(len(state["records"]), 16)
        self.assertEqual(
            {record["display"] for record in state["records"]},
            {f"剧{i}" for i in range(16)})
        # 无 tmp 残留。
        self.assertEqual(
            [p.name for p in self.state_path.parent.iterdir()
             if p.name.endswith(".tmp")], [])

    def test_concurrent_save_unique_tmp_no_failure(self):
        # 直接并发调用保存层（唯一 tmp 名）：全部成功，最终文件
        # 是其中一份完整 JSON，无 tmp 残留。
        plugin = self.plugin()
        errors = []
        barrier = threading.Barrier(16)

        def worker(index):
            barrier.wait()
            try:
                plugin._residual_state_save(
                    {"version": 1, "records": [{"display": "剧" * 500,
                                                "i": index}]})
            except Exception as error:  # noqa: BLE001
                errors.append(error)

        threads = [threading.Thread(target=worker, args=(i,))
                   for i in range(16)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(len(state["records"]), 1)
        self.assertEqual(
            [p.name for p in self.state_path.parent.iterdir()
             if p.name.endswith(".tmp")], [])

    def test_expired_records_pruned_on_write(self):
        plugin = self.plugin()
        plugin.fire(season_deleted_raw())
        plugin.now = T0 + 49 * HOUR
        plugin.fire(season_deleted_raw(series_id="series-2", name="新剧"))
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(len(state["records"]), 1)
        self.assertEqual(state["records"][0]["display"], "新剧")


if __name__ == "__main__":
    unittest.main()
