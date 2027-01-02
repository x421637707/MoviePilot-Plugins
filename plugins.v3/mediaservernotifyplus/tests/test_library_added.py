"""MediaServerNotifyPlus 入库通知季集/文件数/去重键回归测试。

背景：Emby library.new 聚合后只发一条 Series 级 Item，季集在
Description 首行、新增项数在 Title，插件原先都不读，导致入库通知
无季集、文件数恒为 1、去重键跨剧碰撞（v3.1.9 修复）。
"""

import importlib.util
import pathlib
import unittest
from types import SimpleNamespace

_CORE_PATH = pathlib.Path(__file__).resolve().parent.parent / "core.py"
_spec = importlib.util.spec_from_file_location("mediaservernotifyplus_core", _CORE_PATH)
core = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(core)

MediaServerNotifyCore = core.MediaServerNotifyCore


def make_info(raw, **overrides):
    fields = dict(
        json_object=raw,
        channel="emby",
        server_name="家庭媒体库",
        item_id=None,
        item_type="TV",
        season_id=None,
        episode_id=None,
        item_name="",
        overview="",
        image_url="",
        user_name="",
        client="",
        device_name="",
        percentage=None,
        ip="",
        session_id=None,
    )
    fields.update(overrides)
    return SimpleNamespace(**fields)


def series_added_raw(description, title, item_id="series-1", name="背后", year=2025):
    return {
        "Title": title,
        "Description": description,
        "Event": "library.new",
        "Item": {"Id": item_id, "Name": name, "Type": "Series", "ProductionYear": year},
    }


class DescriptionSeasonEpisodeTest(unittest.TestCase):
    def parse(self, description):
        return MediaServerNotifyCore._description_season_episode(
            {"Description": description}
        )

    def test_single_episode(self):
        self.assertEqual(self.parse("S02 E16\n\nTmdbId: 291862"), "S02E16")

    def test_range(self):
        self.assertEqual(self.parse("S01 E13-E25\n\nTmdbId: 1"), "S01E13-E25")

    def test_multi_segment(self):
        self.assertEqual(
            self.parse("S01 E01-E19, E21-E23, E25-E26, E28-E40"),
            "S01E01-E19, E21-E23, E25-E26, E28-E40",
        )

    def test_range_variants(self):
        self.assertEqual(self.parse("S1 E3-5"), "S01E03-E05")
        self.assertEqual(self.parse("s02e07"), "S02E07")

    def test_cross_season_slash_separated_real_samples(self):
        # 2026-12-20 诊断日志实锤：跨季聚合各季用「 / 」分隔，
        # 季内多段仍用逗号；输出保留分隔符以保留季分组。
        self.assertEqual(
            self.parse("S01 E01-E22 / S02 E01-E22 / S03 E01-E13 / S04 E01, E03-E22"),
            "S01E01-E22 / S02E01-E22 / S03E01-E13 / S04E01, E03-E22",
        )
        self.assertEqual(
            self.parse("S01 E01-E22 / S03 E01-E13 / S04 E01, E03-E21"),
            "S01E01-E22 / S03E01-E13 / S04E01, E03-E21",
        )

    def test_slash_garbage_not_filled(self):
        for value in ("S01 E01 / 简介", "S01 E01/", "/ S01 E01", "S01 E01 // S02 E01"):
            self.assertEqual(self.parse(value), "", repr(value))

    def test_movie_description_not_filled(self):
        self.assertEqual(self.parse("TmdbId: 12345"), "")
        self.assertEqual(self.parse("一部电影的简介\nS01 E01"), "")

    def test_garbage_does_not_raise(self):
        for value in (None, 123, "", "   ", "S E", "E16", "第2季第16集", "S02 E16 完"):
            self.assertEqual(self.parse(value), "", repr(value))


class AddedItemCountTest(unittest.TestCase):
    def parse(self, title):
        return MediaServerNotifyCore._added_item_count({"Title": title})

    def test_chinese_title(self):
        self.assertEqual(self.parse("家庭媒体库上已添加了 1 项到 背后"), 1)
        self.assertEqual(self.parse("家庭媒体库上已添加了 37 项到 某剧"), 37)

    def test_english_title(self):
        self.assertEqual(self.parse("Added 13 items to Some Show"), 13)
        self.assertEqual(self.parse("added 1 item to Some Show"), 1)

    def test_unparseable(self):
        for value in (None, 42, "", "已添加了 0 项", "新入库通知"):
            self.assertIsNone(self.parse(value), repr(value))


class DeletedItemCountTest(unittest.TestCase):
    def parse(self, title):
        return MediaServerNotifyCore._deleted_item_count({"Title": title})

    def test_chinese_title(self):
        self.assertEqual(self.parse("家庭媒体库上已删除了 22 项到 越狱兔"), 22)
        self.assertEqual(self.parse("已删除了 1 项"), 1)

    def test_real_partial_removal_wording(self):
        # 2026-12-20 诊断日志实锤的部分移除真实措辞。
        self.assertEqual(self.parse("Z4Pro 上已移除了 越狱 中的 55 项"), 55)
        # 单季删除按同一真实措辞构造。
        self.assertEqual(self.parse("Z4Pro 上已移除了 越狱兔 中的 13 项"), 13)

    def test_english_title(self):
        self.assertEqual(self.parse("Removed 22 items from Some Show"), 22)
        self.assertEqual(self.parse("deleted 1 item from Some Show"), 1)

    def test_unparseable(self):
        for value in (None, 42, "", "已删除了 0 项", "已删除 越狱兔",
                      "已添加了 22 项到 越狱兔",
                      # 整剧删除真实 Title：无项数，不误填。
                      "已删除了 Z4Pro 中的 越狱",
                      "Z4Pro 上已移除了 越狱 中的 0 项"):
            self.assertIsNone(self.parse(value), repr(value))


class DeletedHeadingTest(unittest.TestCase):
    def render(self, raw, **overrides):
        info = make_info(raw, **overrides)
        ctx = MediaServerNotifyCore._base_context(info, "library_deleted")
        renderer = core.FieldTemplateRenderer(core.default_field_configs())
        return renderer.render("library_deleted", ctx)

    def test_heading_with_count_and_season_episode(self):
        title, text = self.render(series_added_raw(
            "S02 E01-E22", "家庭媒体库上已删除了 22 项到 越狱兔", name="越狱兔"))
        self.assertIn("已删除 22 个文件", title)
        self.assertIn("季集：S02E01-E22", text)

    def test_heading_fallback_without_count(self):
        title, text = self.render(series_added_raw("旧版本已移除", "已删除 越狱兔"))
        self.assertEqual(title.splitlines()[0], "🗑️ 已删除")
        self.assertNotIn("季集", text)

    def test_heading_cross_season_real_deletion(self):
        # 跨季删除真实样本：Description 首行与 Title 均为诊断日志原文。
        title, text = self.render(series_added_raw(
            "S01 E01-E22 / S03 E01-E13 / S04 E01, E03-E21",
            "Z4Pro 上已移除了 越狱 中的 55 项", name="越狱"))
        self.assertIn("已删除 55 个文件", title)
        self.assertIn(
            "季集：S01E01-E22 / S03E01-E13 / S04E01, E03-E21", text)

    def test_heading_whole_series_deletion(self):
        # 整剧删除：Title 为真实原文，Description 首行是剧集简介；
        # 不误填季集/数量，标题区分显示「已删除整剧」。
        title, text = self.render(series_added_raw(
            "一名男子被判入狱后策划越狱的故事简介。\n\nTmdbId: 2288",
            "已删除了 Z4Pro 中的 越狱", name="越狱"))
        self.assertEqual(title.splitlines()[0], "🗑️ 已删除整剧")
        self.assertIn("越狱", title.splitlines()[1])
        self.assertNotIn("季集", text)
        self.assertNotIn("个文件", title)

    def test_heading_whole_series_deletion_talk_show_real_sample(self):
        # 2026-12-20 16:41 真实整剧删除样本（诊断日志原文）：
        # 与《越狱》同形态，Title 整剧措辞、Description 首行简介。
        title, text = self.render(series_added_raw(
            "《脱口秀大会》是由企鹅影视、上海笑果文化传媒有限公司"
            "联合出品的脱口秀高手对战节目。",
            "已删除了 Z4Pro 中的 脱口秀大会", name="脱口秀大会", year=2017))
        self.assertEqual(title.splitlines()[0], "🗑️ 已删除整剧")
        self.assertEqual(title.splitlines()[1], "脱口秀大会 (2017)")
        self.assertNotIn("季集", text)
        self.assertNotIn("个文件", title)

    def test_heading_whole_series_without_item_type(self):
        # Item 类型缺失、宿主判定 TV 且无季集字段时同样区分。
        raw = series_added_raw(
            "剧集简介。", "已删除了 Z4Pro 中的 越狱", name="越狱")
        del raw["Item"]["Type"]
        title, _ = self.render(raw)
        self.assertEqual(title.splitlines()[0], "🗑️ 已删除整剧")

    def test_heading_movie_same_wording_not_whole_series(self):
        # 电影同措辞不得显示「整剧」，回落原标题。
        raw = {
            "Title": "已删除了 Z4Pro 中的 某电影",
            "Description": "一部电影的简介。",
            "Item": {"Id": "movie-1", "Name": "某电影", "Type": "Movie"},
        }
        title, _ = self.render(raw, item_type="MOV")
        self.assertEqual(title.splitlines()[0], "🗑️ 已删除")

    def test_heading_partial_removal_not_whole_series(self):
        # 部分移除带数量与季集，绝不能误判整剧。
        title, text = self.render(series_added_raw(
            "S02 E01-E13", "Z4Pro 上已移除了 越狱兔 中的 13 项", name="越狱兔"))
        self.assertIn("已删除 13 个文件", title)
        self.assertNotIn("整剧", title)
        self.assertIn("季集：S02E01-E13", text)

    def test_heading_unknown_deletion_falls_back(self):
        # 措辞对不上整剧形态时回落原标题，不抛错。
        for bad_title in ("已删除 越狱", "删除了 Z4Pro 中的 越狱", "", None):
            raw = series_added_raw("剧集简介。", bad_title, name="越狱")
            title, _ = self.render(raw)
            self.assertEqual(title.splitlines()[0], "🗑️ 已删除", repr(bad_title))


class BaseContextTest(unittest.TestCase):
    def context(self, raw, action="library_added", **overrides):
        return MediaServerNotifyCore._base_context(make_info(raw, **overrides), action)

    def test_series_added_fills_season_episode_and_count(self):
        ctx = self.context(series_added_raw(
            "S02 E16\n\nTmdbId: 291862", "家庭媒体库上已添加了 1 项到 背后"))
        self.assertEqual(ctx["season_episode"], "S02E16")
        self.assertEqual(ctx["file_count"], "1")
        self.assertEqual(ctx["_added_count"], 1)

    def test_series_added_range_count(self):
        ctx = self.context(series_added_raw(
            "S01 E13-E25", "家庭媒体库上已添加了 13 项到 某剧"))
        self.assertEqual(ctx["season_episode"], "S01E13-E25")
        self.assertEqual(ctx["file_count"], "13")

    def test_movie_added_not_filled(self):
        raw = {
            "Title": "家庭媒体库上已添加了 1 项到 某电影",
            "Description": "TmdbId: 999",
            "Item": {"Id": "movie-1", "Name": "某电影", "Type": "Movie"},
        }
        ctx = self.context(raw, item_type="MOV")
        self.assertEqual(ctx["season_episode"], "")
        self.assertEqual(ctx["file_count"], "1")

    def test_deleted_uses_description_fallback(self):
        # v3.1.10 起删除事件同样套 Description 兜底（严格整行锚定，
        # 格式对不上保持为空；v3.1.11 按诊断日志实锤扩斜杠分隔）。
        ctx = self.context(
            series_added_raw("S02 E16", "已删除"), action="library_deleted")
        self.assertEqual(ctx["season_episode"], "S02E16")

    def test_deleted_range_and_count(self):
        ctx = self.context(
            series_added_raw("S02 E01-E22\n\nTmdbId: 1",
                             "家庭媒体库上已删除了 22 项到 越狱兔", name="越狱兔"),
            action="library_deleted")
        self.assertEqual(ctx["season_episode"], "S02E01-E22")
        self.assertEqual(ctx["file_count"], "22")

    def test_cross_season_added_real_sample(self):
        # 跨季入库 78 项：Description 首行为诊断日志原文。
        ctx = self.context(series_added_raw(
            "S01 E01-E22 / S02 E01-E22 / S03 E01-E13 / S04 E01, E03-E22",
            "家庭媒体库上已添加了 78 项到 越狱", name="越狱"))
        self.assertEqual(
            ctx["season_episode"],
            "S01E01-E22 / S02E01-E22 / S03E01-E13 / S04E01, E03-E22")
        self.assertEqual(ctx["file_count"], "78")

    def test_cross_season_deleted_real_sample(self):
        ctx = self.context(
            series_added_raw(
                "S01 E01-E22 / S03 E01-E13 / S04 E01, E03-E21",
                "Z4Pro 上已移除了 越狱 中的 55 项", name="越狱"),
            action="library_deleted")
        self.assertEqual(
            ctx["season_episode"],
            "S01E01-E22 / S03E01-E13 / S04E01, E03-E21")
        self.assertEqual(ctx["file_count"], "55")

    def test_single_season_deleted_real_wording(self):
        ctx = self.context(
            series_added_raw("S02 E01-E13",
                             "Z4Pro 上已移除了 越狱兔 中的 13 项", name="越狱兔"),
            action="library_deleted")
        self.assertEqual(ctx["season_episode"], "S02E01-E13")
        self.assertEqual(ctx["file_count"], "13")

    def test_whole_series_deleted_not_filled(self):
        ctx = self.context(
            series_added_raw("一名男子被判入狱后策划越狱的故事简介。",
                             "已删除了 Z4Pro 中的 越狱", name="越狱"),
            action="library_deleted")
        self.assertEqual(ctx["season_episode"], "")
        self.assertEqual(ctx["file_count"], "")
        self.assertTrue(ctx["_whole_series_deleted"])

    def test_deleted_unparseable_falls_back(self):
        ctx = self.context(
            series_added_raw("旧版本已移除", "家庭媒体库上删除了 越狱兔"),
            action="library_deleted")
        self.assertEqual(ctx["season_episode"], "")
        self.assertEqual(ctx["file_count"], "")

    def test_episode_playback_regression(self):
        raw = {
            "Item": {
                "Id": "ep-1", "Name": "老爷子，我要筑基了", "Type": "Episode",
                "SeriesName": "光阴之外", "ParentIndexNumber": 1, "IndexNumber": 22,
            },
        }
        ctx = self.context(raw, action="playback_started",
                           item_id="ep-1", season_id=1, episode_id=22)
        self.assertEqual(ctx["season_episode"], "S01E22 - 老爷子，我要筑基了")
        self.assertEqual(ctx["title"], "光阴之外")


class DedupeKeyTest(unittest.TestCase):
    def setUp(self):
        self.plugin = MediaServerNotifyCore()
        self.plugin._initialize_core()

    def key(self, raw, action="library_added", **overrides):
        info = make_info(raw, **overrides)
        ctx = MediaServerNotifyCore._base_context(info, action)
        return self.plugin._dedupe_key(info, action, ctx)

    def test_different_series_do_not_collide(self):
        a = self.key(series_added_raw("S02 E16", "已添加了 1 项", item_id="s1"))
        b = self.key(series_added_raw("S02 E16", "已添加了 1 项", item_id="s2", name="另一部"))
        self.assertNotEqual(a, b)

    def test_same_series_different_episode_do_not_collide(self):
        a = self.key(series_added_raw("S02 E16", "已添加了 1 项"))
        b = self.key(series_added_raw("S02 E17", "已添加了 1 项"))
        self.assertNotEqual(a, b)

    def test_identical_webhook_still_dedupes(self):
        raw = series_added_raw("S02 E16", "已添加了 1 项")
        self.assertEqual(self.key(raw), self.key(dict(raw)))

    def test_playback_key_unchanged(self):
        raw = {"Item": {"Id": "ep-1", "Name": "集", "Type": "Episode",
                        "SeriesName": "剧", "ParentIndexNumber": 1, "IndexNumber": 2},
               "Session": {"Id": "sess-1"}}
        info = make_info(raw, item_id="ep-1", season_id=1, episode_id=2,
                         session_id="sess-1", user_name="u")
        ctx = MediaServerNotifyCore._base_context(info, "playback_started")
        ctx["user"] = "u"
        self.assertEqual(
            self.plugin._dedupe_key(info, "playback_started", ctx),
            "家庭媒体库|emby|playback_started|ep-1|sess-1|u||",
        )


class AggregateFlushTest(unittest.TestCase):
    def setUp(self):
        self.plugin = MediaServerNotifyCore()
        self.plugin._initialize_core()
        self.plugin._notification_type = "test"
        self.sent = []
        self.plugin.post_message = lambda **kwargs: self.sent.append(kwargs)

    def queue(self, raw):
        info = make_info(raw)
        ctx = MediaServerNotifyCore._base_context(info, "library_added")
        self.plugin._pending_messages.setdefault("k", []).append(ctx)

    def test_flush_sums_added_counts_and_renders_season_episode(self):
        self.queue(series_added_raw("S01 E13-E25", "已添加了 13 项到 某剧"))
        self.queue(series_added_raw("S01 E26", "已添加了 1 项到 某剧"))
        self.plugin._flush_aggregate("k")
        self.assertEqual(len(self.sent), 1)
        self.assertIn("已入库 14 个文件", self.sent[0]["title"])
        self.assertIn("季集：S01E13-E25、S01E26", self.sent[0]["text"])

    def test_flush_without_counts_falls_back_to_message_count(self):
        self.queue(series_added_raw("", "新入库"))
        self.queue(series_added_raw("", "新入库"))
        self.plugin._flush_aggregate("k")
        self.assertIn("已入库 2 个文件", self.sent[0]["title"])


class StubPlugin(MediaServerNotifyCore):
    _notification_type = "test"

    def __init__(self):
        self._initialize_core()
        self._enabled = True
        self._accepting_events = True
        self._types = ["library_added", "library_deleted", "playback_started"]
        self._aggregate_enabled = False
        self._dedupe_library = 30
        self._dedupe_playback = 30
        self.sent = []
        self.infos = []

    def _service_allowed(self, info):
        return True

    def _enrich_context(self, info, context):
        return None

    def _log_info(self, message):
        self.infos.append(message)

    def _log_debug(self, message):
        pass

    def _log_error(self, message):
        raise AssertionError(message)

    def post_message(self, **kwargs):
        self.sent.append(kwargs)

    def fire(self, raw, event, **overrides):
        info = make_info(raw, event=event, **overrides)
        self.handle_webhook(SimpleNamespace(event_data=info))


class DiagnosticLogTest(unittest.TestCase):
    def test_deleted_empty_season_episode_logs_once(self):
        plugin = StubPlugin()
        raw = series_added_raw("旧版本已移除\n第二行", "家庭媒体库上删除了 越狱兔",
                               name="越狱兔")
        plugin.fire(raw, "library.deleted")
        plugin.fire(dict(raw), "library.deleted")  # 重复事件被去重，不刷屏
        self.assertEqual(len(plugin.infos), 1)
        self.assertIn("action=library_deleted", plugin.infos[0])
        self.assertIn("家庭媒体库上删除了 越狱兔", plugin.infos[0])
        self.assertIn("旧版本已移除", plugin.infos[0])
        self.assertNotIn("第二行", plugin.infos[0])
        self.assertEqual(len(plugin.sent), 1)
        self.assertIn("🗑️ 已删除", plugin.sent[0]["title"])

    def test_deleted_with_season_episode_does_not_log(self):
        plugin = StubPlugin()
        plugin.fire(series_added_raw("S02 E01-E22", "已删除了 22 项到 越狱兔",
                                     name="越狱兔"), "library.deleted")
        self.assertEqual(plugin.infos, [])
        self.assertIn("已删除 22 个文件", plugin.sent[0]["title"])
        self.assertIn("季集：S02E01-E22", plugin.sent[0]["text"])

    def test_added_empty_season_episode_series_logs(self):
        plugin = StubPlugin()
        plugin.fire(series_added_raw("旧版本已移除", "已添加了 1 项到 某剧",
                                     name="某剧"),
                    "library.new")
        self.assertEqual(len(plugin.infos), 1)
        self.assertIn("action=library_added", plugin.infos[0])

    def test_movie_empty_season_episode_does_not_log(self):
        # v3.1.11 收窄：电影季集天然为空，不记诊断日志刷屏。
        plugin = StubPlugin()
        raw = {
            "Title": "已添加了 1 项到 某电影",
            "Description": "TmdbId: 999",
            "Event": "library.new",
            "Item": {"Id": "movie-1", "Name": "某电影", "Type": "Movie"},
        }
        plugin.fire(raw, "library.new", item_type="MOV")
        self.assertEqual(plugin.infos, [])
        self.assertEqual(len(plugin.sent), 1)

    def test_unknown_type_with_season_trace_logs(self):
        # 类型未知但 Description 带季集痕迹且解析失败，仍记诊断。
        plugin = StubPlugin()
        raw = {
            "Title": "已添加了 1 项到 某剧",
            "Description": "S02 E16 完",
            "Event": "library.new",
            "Item": {"Id": "x-1", "Name": "某剧"},
        }
        plugin.fire(raw, "library.new", item_type="")
        self.assertEqual(len(plugin.infos), 1)
        self.assertIn("S02 E16 完", plugin.infos[0])

    def test_unknown_type_without_trace_does_not_log(self):
        plugin = StubPlugin()
        raw = {
            "Title": "已添加了 1 项到 某片",
            "Description": "TmdbId: 999",
            "Event": "library.new",
            "Item": {"Id": "x-2", "Name": "某片"},
        }
        plugin.fire(raw, "library.new", item_type="")
        self.assertEqual(plugin.infos, [])

    def test_cross_season_deleted_real_sample_no_log(self):
        plugin = StubPlugin()
        plugin.fire(series_added_raw(
            "S01 E01-E22 / S03 E01-E13 / S04 E01, E03-E21",
            "Z4Pro 上已移除了 越狱 中的 55 项", name="越狱"),
            "library.deleted")
        self.assertEqual(plugin.infos, [])
        self.assertIn("已删除 55 个文件", plugin.sent[0]["title"])
        self.assertIn(
            "季集：S01E01-E22 / S03E01-E13 / S04E01, E03-E21",
            plugin.sent[0]["text"])

    def test_whole_series_deleted_logs_but_falls_back(self):
        # 整剧删除是剧集类事件，季集为空仍记一条诊断；通知不误填。
        plugin = StubPlugin()
        plugin.fire(series_added_raw(
            "一名男子被判入狱后策划越狱的故事简介。",
            "已删除了 Z4Pro 中的 越狱", name="越狱"),
            "library.deleted")
        self.assertEqual(len(plugin.infos), 1)
        self.assertIn("已删除了 Z4Pro 中的 越狱", plugin.infos[0])
        self.assertIn("🗑️ 已删除", plugin.sent[0]["title"])
        self.assertNotIn("季集", plugin.sent[0]["text"])

    def test_playback_does_not_log(self):
        plugin = StubPlugin()
        raw = {"Item": {"Id": "ep-1", "Name": "集", "Type": "Episode",
                        "SeriesName": "剧", "ParentIndexNumber": 1,
                        "IndexNumber": 2}}
        plugin.fire(raw, "playback.start", item_id="ep-1",
                    season_id=1, episode_id=2)
        self.assertEqual(plugin.infos, [])

    def test_diagnostic_truncates_long_fields(self):
        plugin = StubPlugin()
        plugin.fire(series_added_raw("x" * 300, "y" * 300), "library.deleted")
        self.assertEqual(len(plugin.infos), 1)
        self.assertNotIn("x" * 201, plugin.infos[0])
        self.assertNotIn("y" * 201, plugin.infos[0])

    def test_log_info_fallback_without_adapter(self):
        # 宿主未提供 _log_info/_log_debug 时静默回落，不抛错。
        MediaServerNotifyCore()._log_info("诊断")
        captured = []

        class DebugOnly(MediaServerNotifyCore):
            def _log_debug(self, message):
                captured.append(message)

        DebugOnly()._log_info("诊断")
        self.assertEqual(captured, ["诊断"])


class FolderDeletedFilterTest(unittest.TestCase):
    """v3.1.15：Folder 条目删除事件过滤。

    背景：深度删除先移除 Movie 条目发 library.deleted，目录非空时
    Folder 条目残留，全库校验再移除 Folder 又发同名事件，插件渲染
    成第二次「已删除」。Folder 是目录容器，其删除事件应丢弃；
    其它类型与入库事件行为不变。
    """

    def folder_deleted_raw(self, item_type="Folder", item_id="folder-1"):
        return {
            "Title": "已删除了 Z4Pro 中的 某电影",
            "Description": "某电影简介。",
            "Event": "library.deleted",
            "Item": {"Id": item_id, "Name": "某电影", "Type": item_type},
        }

    def test_folder_deleted_not_sent_no_diagnostic(self):
        plugin = StubPlugin()
        debugs = []
        plugin._log_debug = debugs.append
        plugin.fire(self.folder_deleted_raw(), "library.deleted",
                    item_type="MOV")
        self.assertEqual(plugin.sent, [])
        # 不记诊断日志（info 级），只留一条 debug 痕迹。
        self.assertEqual(plugin.infos, [])
        self.assertEqual(len(debugs), 1)
        self.assertIn("Folder", debugs[0])

    def test_folder_deleted_does_not_occupy_dedupe(self):
        # 被过滤事件不占去重键：同 Id 的 Movie 删除紧随其后照常发送。
        plugin = StubPlugin()
        plugin.fire(self.folder_deleted_raw(item_id="same-1"),
                    "library.deleted", item_type="MOV")
        plugin.fire(self.folder_deleted_raw(item_type="Movie",
                                            item_id="same-1"),
                    "library.deleted", item_type="MOV")
        self.assertEqual(len(plugin.sent), 1)
        self.assertIn("🗑️ 已删除", plugin.sent[0]["title"])

    def test_movie_deleted_still_sent(self):
        plugin = StubPlugin()
        plugin.fire(self.folder_deleted_raw(item_type="Movie"),
                    "library.deleted", item_type="MOV")
        self.assertEqual(len(plugin.sent), 1)
        self.assertIn("🗑️ 已删除", plugin.sent[0]["title"])

    def test_series_deleted_still_sent(self):
        plugin = StubPlugin()
        plugin.fire(series_added_raw(
            "一名男子被判入狱后策划越狱的故事简介。",
            "已删除了 Z4Pro 中的 越狱", name="越狱"),
            "library.deleted")
        self.assertEqual(len(plugin.sent), 1)
        self.assertIn("已删除整剧", plugin.sent[0]["title"])

    def test_season_episode_deleted_still_sent(self):
        for item_type in ("Season", "Episode"):
            with self.subTest(item_type=item_type):
                plugin = StubPlugin()
                plugin.fire(self.folder_deleted_raw(item_type=item_type),
                            "library.deleted")
                self.assertEqual(len(plugin.sent), 1)

    def test_missing_type_deleted_still_sent(self):
        # 类型缺失不凭标题猜测过滤，按原流程发送。
        plugin = StubPlugin()
        raw = self.folder_deleted_raw()
        del raw["Item"]["Type"]
        plugin.fire(raw, "library.deleted", item_type="")
        self.assertEqual(len(plugin.sent), 1)

    def test_folder_added_unchanged(self):
        # 本次只过滤删除事件；Folder 入库保持原行为（照常发送）。
        plugin = StubPlugin()
        raw = self.folder_deleted_raw()
        raw["Event"] = "library.new"
        plugin.fire(raw, "library.new", item_type="MOV")
        self.assertEqual(len(plugin.sent), 1)

    def test_folder_type_variants_filtered(self):
        # 大小写不敏感；Plex 形状（Metadata 代替 Item）同样过滤。
        plugin = StubPlugin()
        plugin.fire(self.folder_deleted_raw(item_type="folder"),
                    "library.deleted", item_type="MOV")
        raw = self.folder_deleted_raw()
        raw["Metadata"] = raw.pop("Item")
        plugin.fire(raw, "library.deleted", item_type="MOV")
        self.assertEqual(plugin.sent, [])


class RouteStubPlugin(StubPlugin):
    """模拟宿主 MessageType：场景值即中文名，解析为同名字符串。"""

    _notification_type = "媒体服务器"
    _ROUTE_VALUES = ["资源下载", "整理入库", "订阅", "站点", "媒体服务器",
                     "手动处理", "插件", "智能体", "其它"]

    def __init__(self):
        super().__init__()
        self._types = list(core.ACTION_LABELS)
        self.debugs = []

    def _mtype_options(self):
        return [{"title": value, "value": value} for value in self._ROUTE_VALUES]

    def _resolve_notification_type(self, value):
        return value if value in self._ROUTE_VALUES else None

    def _log_debug(self, message):
        self.debugs.append(message)

    def _server_options(self):
        return []

    def update_config(self, config):
        self.saved_config = config


class RouteTypeTest(unittest.TestCase):
    def make_plugin(self, config=None):
        plugin = RouteStubPlugin()
        plugin.init_plugin(config or {"enabled": True})
        plugin._aggregate_enabled = False
        return plugin

    def test_default_all_media_server(self):
        # 旧配置无 route_types 键：全部回落媒体服务器，行为不变。
        plugin = self.make_plugin()
        plugin.fire(series_added_raw("S02 E01-E13", "已添加了 13 项到 某剧"),
                    "library.new")
        plugin.fire(series_added_raw("S02 E01-E13", "已移除了 某剧 中的 13 项"),
                    "library.deleted")
        self.assertEqual([m["mtype"] for m in plugin.sent],
                         ["媒体服务器", "媒体服务器"])

    def test_per_action_route_lookup(self):
        plugin = self.make_plugin({
            "enabled": True,
            "route_types": {
                "library_added": "整理入库",
                "library_deleted": "插件",
                "playback_started": "其它",
                "auth_failed": "手动处理",
            },
        })
        plugin.fire(series_added_raw("S02 E01-E13", "已添加了 13 项到 某剧"),
                    "library.new")
        plugin.fire(series_added_raw("S02 E01-E13", "已移除了 某剧 中的 13 项"),
                    "library.deleted")
        raw = {"Item": {"Id": "ep-1", "Name": "集", "Type": "Episode",
                        "SeriesName": "剧", "ParentIndexNumber": 1,
                        "IndexNumber": 2}}
        plugin.fire(raw, "playback.start", item_id="ep-1",
                    season_id=1, episode_id=2)
        plugin.fire({"Title": "登录失败", "Description": "说明"},
                    "user.authenticationfailed")
        self.assertEqual([m["mtype"] for m in plugin.sent],
                         ["整理入库", "插件", "其它", "手动处理"])

    def test_invalid_route_falls_back_and_logs(self):
        plugin = self.make_plugin({
            "enabled": True,
            "route_types": {"library_added": "不存在的场景",
                            "unknown_action": "插件",
                            "library_deleted": " 插件 "},
        })
        self.assertEqual(plugin._route_types, {"library_deleted": "插件"})
        self.assertTrue(any("不存在的场景" in line for line in plugin.debugs))
        self.assertTrue(any("unknown_action" in line for line in plugin.debugs))
        plugin.fire(series_added_raw("S02 E01-E13", "已添加了 13 项到 某剧"),
                    "library.new")
        self.assertEqual(plugin.sent[0]["mtype"], "媒体服务器")

    def test_non_dict_route_types_ignored(self):
        plugin = self.make_plugin({"enabled": True, "route_types": "插件"})
        self.assertEqual(plugin._route_types, {})
        plugin.fire(series_added_raw("S02 E01-E13", "已添加了 13 项到 某剧"),
                    "library.new")
        self.assertEqual(plugin.sent[0]["mtype"], "媒体服务器")

    def test_template_test_follows_action_route(self):
        plugin = self.make_plugin({
            "enabled": True,
            "route_types": {"library_added": "整理入库", "test": "插件"},
        })
        plugin._send_template_test("library_added")
        plugin._send_template_test("test")
        self.assertEqual([m["mtype"] for m in plugin.sent],
                         ["整理入库", "插件"])

    def test_aggregate_flush_uses_library_added_route(self):
        plugin = self.make_plugin({
            "enabled": True,
            "route_types": {"library_added": "整理入库"},
        })
        for raw in (series_added_raw("S01 E13-E25", "已添加了 13 项到 某剧"),
                    series_added_raw("S01 E26", "已添加了 1 项到 某剧")):
            ctx = MediaServerNotifyCore._base_context(
                make_info(raw), "library_added")
            plugin._pending_messages.setdefault("k", []).append(ctx)
        plugin._flush_aggregate("k")
        self.assertEqual(len(plugin.sent), 1)
        self.assertEqual(plugin.sent[0]["mtype"], "整理入库")

    def test_get_form_route_defaults_and_options(self):
        plugin = RouteStubPlugin()
        _, defaults = plugin.get_form()
        self.assertEqual(defaults["route_types"], {})
        self.assertEqual(
            [option["value"] for option in defaults["_mtype_options"]],
            RouteStubPlugin._ROUTE_VALUES)

    def test_save_roundtrip_preserves_route_types(self):
        # 契约：前端 cleanPayload 只删 _ 前缀键，route_types 整表保留；
        # 保存后的 payload 重新 init 读回一致，老配置保存不丢键。
        routes = {"library_added": "整理入库", "auth_failed": "手动处理"}
        draft = {"enabled": True, "route_types": dict(routes),
                 "_mtype_options": [{"title": "插件", "value": "插件"}],
                 "_action_meta": {}}
        payload = {key: value for key, value in draft.items()
                   if not key.startswith("_")}
        self.assertEqual(payload["route_types"], routes)
        plugin = self.make_plugin(payload)
        self.assertEqual(plugin._route_types, routes)
        # src 与 dist 都必须带 route_types 读写逻辑，防止只改一处。
        plugin_dir = pathlib.Path(__file__).resolve().parent.parent
        for relative in ("src/notificationModel.js",
                         "src/components/Config.vue",
                         "dist/assets/__federation_expose_Config-BBQeJgXs.js"):
            text = (plugin_dir / relative).read_text(encoding="utf-8")
            self.assertIn("route_types", text, relative)
            self.assertIn("通知场景", text, relative)


def wash_item(item_id="ep-1", path="/media/剧/S01E01.mkv", size=1000,
              modified="2026-12-22T01:00:00.000Z", source_id="src-1",
              episode=1, series_id="series-1"):
    return {
        "Id": item_id, "Name": f"第 {episode} 集", "Type": "Episode",
        "SeriesName": "某剧", "SeriesId": series_id,
        "ParentIndexNumber": 1, "IndexNumber": episode,
        "Path": path, "DateCreated": "2026-12-01T00:00:00.000Z",
        "DateModified": modified,
        "MediaSources": [{"Id": source_id, "Path": path, "Size": size}],
    }


class WashStubPlugin(RouteStubPlugin):
    """洗版对账 mock：内存快照 + 脚本化 Emby 分页响应。"""

    def __init__(self, pages):
        super().__init__()
        self.pages = pages  # list of item lists, consumed per fetch round
        self.fetch_calls = []
        self.saved_state = None

    def _wash_servers(self):
        return ["家庭媒体库"]

    def _wash_fetch_items(self, server_name, since_iso, start, limit):
        self.fetch_calls.append((server_name, since_iso, start, limit))
        items = self.pages[0] if self.pages else []
        return len(items), items[start:start + limit]

    def _wash_state_load(self):
        return self.saved_state

    def _wash_state_save(self, state):
        self.saved_state = state

    def run_round(self):
        self._accepting_events = True
        self._run_wash_reconcile(self._generation)
        if self.pages:
            self.pages.pop(0)


class WashReconcileTest(unittest.TestCase):
    def make_plugin(self, pages, config=None):
        plugin = WashStubPlugin(pages)
        # 3.1.21 起 [wash-reconcile] 日志跟随 wash_notify_enabled，
        # 断言日志的对账用例默认开开关（candidate 时会发汇总通知）。
        plugin.init_plugin(config or {"enabled": True,
                                      "wash_reconcile_enabled": False,
                                      "wash_notify_enabled": True})
        plugin.infos = []
        return plugin

    def test_classify_three_kinds(self):
        old = core.wash_snapshot_entry(wash_item())
        self.assertEqual(core.wash_classify(None, old), ("new", []))
        washed = core.wash_snapshot_entry(
            wash_item(path="/media/剧/S01E01.2160p.mkv", size=2000,
                      modified="2026-12-22T02:00:00.000Z", source_id="src-2"))
        kind, changes = core.wash_classify(old, washed)
        self.assertEqual(kind, "candidate")
        self.assertEqual(changes, ["file", "size"])
        refreshed = core.wash_snapshot_entry(
            wash_item(modified="2026-12-22T03:00:00.000Z"))
        self.assertEqual(core.wash_classify(old, refreshed), ("noise", []))
        self.assertEqual(core.wash_classify(old, dict(old)), ("unchanged", []))

    def test_classify_zero_size_not_candidate(self):
        # 3.1.17 收紧：大小任一侧为 0 不算候选（130 轮 29 条误报形态）。
        zero = core.wash_snapshot_entry(wash_item(size=0))
        real = core.wash_snapshot_entry(wash_item(size=1000))
        later = "2026-12-22T02:00:00.000Z"
        self.assertEqual(core.wash_classify(
            zero, core.wash_snapshot_entry(
                wash_item(size=1000, modified=later))), ("noise", []))
        self.assertEqual(core.wash_classify(
            real, core.wash_snapshot_entry(
                wash_item(size=0, modified=later))), ("noise", []))
        self.assertEqual(core.wash_classify(zero, dict(zero)),
                         ("unchanged", []))
        # 双侧非零大小不同仍是候选；相同不报。
        self.assertEqual(core.wash_classify(
            real, core.wash_snapshot_entry(wash_item(size=2000))),
            ("candidate", ["size"]))
        self.assertEqual(core.wash_classify(real, dict(real)),
                         ("unchanged", []))
        # 文件名变更单独触发（大小一侧为 0 也算）。
        self.assertEqual(core.wash_classify(
            zero, core.wash_snapshot_entry(
                wash_item(path="/media/剧/S01E01.2160p.mkv", size=0))),
            ("candidate", ["file"]))
        # 仅目录移动/媒体源变化不再触发。
        self.assertEqual(core.wash_classify(
            real, core.wash_snapshot_entry(
                wash_item(path="/media/新目录/S01E01.mkv",
                          modified=later, source_id="src-9"))),
            ("noise", []))

    def test_zero_size_round_silent_and_noise_detail_logged(self):
        plugin = self.make_plugin([
            [wash_item(size=0), wash_item("ep-2", episode=2, path="/media/剧/S01E02.mkv")],
            [wash_item(size=1000, modified="2026-12-22T05:00:00.000Z")],
        ])
        plugin.run_round()
        plugin.run_round()
        self.assertEqual(plugin.sent, [])
        summary = [line for line in plugin.infos if " 汇总 candidate=" in line]
        self.assertIn("candidate=0 noise=1", summary[0])
        noise = [line for line in plugin.infos if "noise server=" in line]
        self.assertEqual(len(noise), 1)
        self.assertIn("size=0->1000", noise[0])
        state = plugin.saved_state["servers"]["家庭媒体库"]
        self.assertEqual(state["items"]["ep-1"]["s"], 1000)  # 快照已更新

    def test_baseline_first_run_no_candidates_no_notify(self):
        plugin = self.make_plugin([[wash_item(), wash_item("ep-2")]])
        plugin.run_round()
        self.assertEqual(plugin.sent, [])
        self.assertTrue(any("基线建立 items=2" in line for line in plugin.infos))
        state = plugin.saved_state["servers"]["家庭媒体库"]
        self.assertEqual(len(state["items"]), 2)
        self.assertTrue(state["watermark"])
        # 快照不存完整路径，只存哈希与文件名。
        entry = state["items"]["ep-1"]
        self.assertNotIn("/media/", str(entry))
        self.assertEqual(entry["f"], "S01E01.mkv")

    def test_incremental_counts_and_watermark_advance(self):
        plugin = self.make_plugin([
            [wash_item(), wash_item("ep-2", episode=2, path="/media/剧/S01E02.mkv"), wash_item("ep-3", episode=3, path="/media/剧/S01E03.mkv")],
            [wash_item(path="/media/剧/S01E01.2160p.mkv", size=2000,
                       modified="2026-12-22T05:00:00.000Z", source_id="src-9"),
             wash_item("ep-2", episode=2, path="/media/剧/S01E02.mkv", modified="2026-12-22T05:01:00.000Z"),
             wash_item("ep-4", episode=4, path="/media/剧/S01E04.mkv", modified="2026-12-22T05:02:00.000Z")],
        ])
        plugin.run_round()
        first_watermark = plugin.saved_state["servers"]["家庭媒体库"]["watermark"]
        plugin.run_round()
        self.assertEqual(len(plugin.sent), 1)  # candidate=1 发汇总
        summary = [line for line in plugin.infos if " 汇总 candidate=" in line]
        self.assertEqual(len(summary), 1)
        self.assertIn("candidate=1 noise=1 new=1", summary[0])
        candidate = [line for line in plugin.infos if "candidate server=" in line]
        self.assertEqual(len(candidate), 1)
        self.assertIn("某剧 S01E01", candidate[0])
        self.assertIn("size=1000->2000", candidate[0])
        self.assertNotIn("/media/", candidate[0])
        state = plugin.saved_state["servers"]["家庭媒体库"]
        self.assertGreaterEqual(state["watermark"], first_watermark)
        self.assertEqual(len(state["items"]), 4)  # ep-3 未出现不判删除、保留
        # 第二轮增量查询带 since（watermark 减重叠窗口）。
        self.assertIsNotNone(plugin.fetch_calls[-1][1])

    def test_corrupt_state_rebuilds_baseline(self):
        plugin = self.make_plugin([[wash_item()]])
        plugin.saved_state = {"corrupt": True}
        plugin.run_round()
        self.assertTrue(any("重建基线" in line for line in plugin.infos))
        self.assertTrue(any("基线建立" in line for line in plugin.infos))

    def test_field_coverage_insufficient_aborts_baseline(self):
        bare = {"Id": "x", "Name": "无路径", "Type": "Movie",
                "DateModified": "2026-12-22T01:00:00.000Z"}
        plugin = self.make_plugin([[bare]])
        plugin.run_round()
        self.assertTrue(any("字段覆盖不足" in line for line in plugin.infos))
        self.assertIsNone(plugin.saved_state)

    def test_second_key_whole_season_wash_new_ids_candidate(self):
        # 3.1.18：删旧建新整季洗版，新 Id 靠第二键判 candidate。
        baseline = [wash_item(f"old-{n}", episode=n,
                              path=f"/media/剧/S01E{n:02d}.1080p.mkv")
                    for n in (1, 2, 3)]
        washed = [wash_item(f"new-{n}", episode=n, size=2000,
                            path=f"/media/剧/S01E{n:02d}.2160p.mkv",
                            modified="2026-12-28T06:05:00.000Z")
                  for n in (1, 2, 3)]
        plugin = self.make_plugin([baseline, washed])
        plugin.run_round()
        plugin.run_round()
        summary = [line for line in plugin.infos if " 汇总 candidate=" in line]
        self.assertIn("candidate=3 noise=0 new=0", summary[0])
        candidate = [line for line in plugin.infos if "candidate server=" in line]
        self.assertEqual(len(candidate), 3)
        self.assertIn("via=key", candidate[0])
        self.assertIn("S01E01.1080p.mkv->S01E01.2160p.mkv", candidate[0])
        self.assertEqual(len(plugin.sent), 1)  # candidate=3 发汇总
        state = plugin.saved_state["servers"]["家庭媒体库"]
        self.assertTrue(state["items"]["old-1"].get("x"))  # superseded 宽限
        self.assertEqual(plugin.saved_state["version"], 2)

    def test_second_key_true_new_and_same_file_readd_not_candidate(self):
        plugin = self.make_plugin([
            [wash_item()],
            # 真新增集（集键不存在）计 new；同集同名同大小新 Id
            # （删后重加同文件）不误判。
            [wash_item("ep-2", episode=2, path="/media/剧/S01E02.mkv",
                       modified="2026-12-28T06:05:00.000Z"),
             wash_item("ep-1b", modified="2026-12-28T06:06:00.000Z")],
        ])
        plugin.run_round()
        plugin.run_round()
        summary = [line for line in plugin.infos if " 汇总 candidate=" in line]
        self.assertIn("candidate=0 noise=0 new=2", summary[0])

    def test_second_key_multi_version_coexist_not_candidate(self):
        # 多版本并存（基线已有 2 个活跃同集条目）再加版本不误判。
        plugin = self.make_plugin([
            [wash_item("v1", path="/media/剧/S01E01.1080p.mkv"),
             wash_item("v2", path="/media/剧/S01E01.2160p.mkv", size=2000)],
            [wash_item("v3", path="/media/剧/S01E01.720p.mkv", size=500,
                       modified="2026-12-28T06:05:00.000Z")],
        ])
        plugin.run_round()
        plugin.run_round()
        summary = [line for line in plugin.infos if " 汇总 candidate=" in line]
        self.assertIn("candidate=0 noise=0 new=1", summary[0])

    def test_superseded_grace_readd_old_file_not_candidate(self):
        # 洗版后 48h 内旧文件以新 Id 重加（反向操作）不重复报；
        # 宽限期满 superseded 条目被剪除。
        plugin = self.make_plugin([
            [wash_item("old-1", path="/media/剧/S01E01.1080p.mkv")],
            [wash_item("new-1", path="/media/剧/S01E01.2160p.mkv", size=2000,
                       modified="2026-12-28T06:05:00.000Z")],
            [wash_item("old-1b", path="/media/剧/S01E01.1080p.mkv",
                       modified="2026-12-28T07:05:00.000Z")],
        ])
        plugin.run_round()
        plugin.run_round()
        plugin.run_round()
        summaries = [line for line in plugin.infos if " 汇总 candidate=" in line]
        self.assertIn("candidate=1", summaries[0])
        self.assertIn("candidate=0", summaries[1])
        state = plugin.saved_state["servers"]["家庭媒体库"]
        # 手工把 superseded 标记拨到 49 小时前，下一轮应剪除。
        from datetime import datetime, timedelta, timezone
        state["items"]["old-1"]["x"] = (
            datetime.now(timezone.utc) - timedelta(hours=49)).isoformat()
        plugin.pages.append([wash_item(
            "ep-9", episode=9, path="/media/剧/S01E09.mkv",
            modified="2026-12-30T08:00:00.000Z")])
        plugin.run_round()
        state = plugin.saved_state["servers"]["家庭媒体库"]
        self.assertNotIn("old-1", state["items"])

    def test_zero_size_pending_restore_differs_candidate_same_noise(self):
        # 同名清零保留非零待定：恢复不同判 candidate、相同归 noise。
        plugin = self.make_plugin([
            [wash_item(size=1000)],
            [wash_item(size=0, modified="2026-12-28T06:05:00.000Z")],
            [wash_item(size=2000, modified="2026-12-28T06:35:00.000Z")],
        ])
        plugin.run_round()
        plugin.run_round()
        state = plugin.saved_state["servers"]["家庭媒体库"]
        self.assertEqual(state["items"]["ep-1"]["s"], 1000)  # 待定保留
        self.assertEqual(state["items"]["ep-1"].get("pz"), 1)
        plugin.run_round()
        summaries = [line for line in plugin.infos if " 汇总 candidate=" in line]
        self.assertIn("candidate=0 noise=1", summaries[0])
        self.assertIn("candidate=1", summaries[1])
        candidate = [line for line in plugin.infos if "candidate server=" in line]
        self.assertIn("size=1000->2000", candidate[0])

        plugin2 = self.make_plugin([
            [wash_item(size=1000)],
            [wash_item(size=0, modified="2026-12-28T06:05:00.000Z")],
            [wash_item(size=1000, modified="2026-12-28T06:35:00.000Z")],
        ])
        plugin2.run_round()
        plugin2.run_round()
        plugin2.run_round()
        summaries2 = [line for line in plugin2.infos if " 汇总 candidate=" in line]
        self.assertIn("candidate=0 noise=1", summaries2[1])

    def test_movie_second_key_tmdb(self):
        movie = {"Id": "m1", "Name": "某电影", "Type": "Movie",
                 "ProductionYear": 2026, "ProviderIds": {"Tmdb": "12345"},
                 "Path": "/media/某电影.1080p.mkv",
                 "DateCreated": "2026-12-01T00:00:00.000Z",
                 "DateModified": "2026-12-22T01:00:00.000Z",
                 "MediaSources": [{"Id": "s1", "Size": 1000,
                                   "Path": "/media/某电影.1080p.mkv"}]}
        washed = dict(movie, Id="m2", Path="/media/某电影.2160p.mkv",
                      DateModified="2026-12-28T06:05:00.000Z",
                      MediaSources=[{"Id": "s2", "Size": 3000,
                                     "Path": "/media/某电影.2160p.mkv"}])
        plugin = self.make_plugin([[movie], [washed]])
        plugin.run_round()
        plugin.run_round()
        summary = [line for line in plugin.infos if " 汇总 candidate=" in line]
        self.assertIn("candidate=1 noise=0 new=0", summary[0])

    def test_old_snapshot_version_rebuilds_baseline(self):
        plugin = self.make_plugin([[wash_item()]])
        plugin.saved_state = {"version": 1, "servers": {"家庭媒体库": {
            "items": {"ep-1": {"f": "S01E01.mkv", "s": 1000}},
            "watermark": "2026-12-22T01:00:00.000Z"}}}
        plugin.run_round()
        self.assertTrue(any("补第二键" in line for line in plugin.infos))
        self.assertTrue(any("基线建立" in line for line in plugin.infos))
        self.assertEqual(plugin.saved_state["version"], 2)
        entry = plugin.saved_state["servers"]["家庭媒体库"]["items"]["ep-1"]
        self.assertTrue(entry["k"].startswith("ep:series-1:"))

    # ---- 3.1.19 洗版汇总通知 ----
    def _wash_notify_plugin(self, pages, notify=True):
        return self.make_plugin(pages, {
            "enabled": True, "wash_reconcile_enabled": False,
            "wash_notify_enabled": notify,
            "route_types": {"library_added": "整理入库"}})

    def _baseline_and_wash(self):
        baseline = [wash_item("old-1", episode=1),
                    wash_item("old-2", episode=2, path="/media/剧/S01E02.mkv")]
        washed = [wash_item("new-1", episode=1, size=2000,
                            path="/media/剧/S01E01.2160p.mkv",
                            modified="2026-12-28T06:00:00.000Z"),
                  wash_item("new-2", episode=2, size=3000,
                            path="/media/剧/S01E02.2160p.mkv",
                            modified="2026-12-28T06:01:00.000Z")]
        return baseline, washed

    def test_wash_notify_off_by_default_no_send(self):
        baseline, washed = self._baseline_and_wash()
        plugin = self._wash_notify_plugin([baseline, washed], notify=False)
        plugin.run_round(); plugin.run_round()
        self.assertEqual(plugin.sent, [])
        # 3.1.21：开关关时 [wash-reconcile] 日志一并关闭。
        self.assertEqual(
            [line for line in plugin.infos if "[wash-reconcile]" in line], [])

    def test_wash_notify_on_sends_one_summary_via_library_added_route(self):
        baseline, washed = self._baseline_and_wash()
        # 第三轮 overlap 重抓同一批 washed：不应重发。
        plugin = self._wash_notify_plugin([baseline, washed, list(washed)])
        plugin.run_round(); plugin.run_round(); plugin.run_round()
        self.assertEqual(len(plugin.sent), 1)
        msg = plugin.sent[0]
        self.assertEqual(msg["mtype"], "整理入库")
        self.assertIn("洗版汇总（2 项）", msg["title"])
        self.assertIn("S01E01.mkv → S01E01.2160p.mkv", msg["text"])
        self.assertIn("1000 B → 1.95 KB", msg["text"])

    def test_wash_notify_no_candidate_no_send(self):
        plugin = self._wash_notify_plugin(
            [[wash_item()], [wash_item("ep-9", episode=9,
                                       path="/media/剧/S01E09.mkv")]])
        plugin.run_round(); plugin.run_round()
        self.assertEqual(plugin.sent, [])

    def test_wash_notify_send_failure_does_not_crash(self):
        baseline, washed = self._baseline_and_wash()
        plugin = self._wash_notify_plugin([baseline, washed])
        def boom(**kwargs):
            raise RuntimeError("channel down")
        plugin.post_message = boom
        plugin.run_round(); plugin.run_round()  # 不抛
        self.assertTrue(any("洗版汇总通知发送失败" in line
                            for line in plugin.infos))
        self.assertIsNotNone(plugin.saved_state)

    # ---- 3.1.21 洗版日志跟随通知开关 ----
    def test_wash_log_off_silent_but_snapshot_updates(self):
        baseline, washed = self._baseline_and_wash()
        plugin = self._wash_notify_plugin([baseline, washed], notify=False)
        plugin.run_round(); plugin.run_round()
        self.assertEqual(plugin.sent, [])
        self.assertEqual(
            [line for line in plugin.infos if "[wash-reconcile]" in line], [])
        # 对账照常维护快照：洗版新条目已入快照、水位已推进。
        state = plugin.saved_state["servers"]["家庭媒体库"]
        self.assertIn("new-1", state["items"])
        self.assertIn("new-2", state["items"])
        self.assertTrue(state["items"]["old-1"].get("x"))  # superseded
        self.assertTrue(state["watermark"])

    def test_wash_log_on_logs_as_before(self):
        baseline, washed = self._baseline_and_wash()
        plugin = self._wash_notify_plugin([baseline, washed], notify=True)
        plugin.run_round(); plugin.run_round()
        wash_lines = [line for line in plugin.infos
                      if "[wash-reconcile]" in line]
        self.assertTrue(any("基线建立" in line for line in wash_lines))
        self.assertTrue(any("candidate=2" in line for line in wash_lines))
        self.assertTrue(any("洗版汇总通知已发送" in line
                            for line in wash_lines))
        self.assertEqual(len(plugin.sent), 1)

    def test_wash_log_hot_toggle_follows_switch(self):
        baseline, washed = self._baseline_and_wash()
        plugin = self._wash_notify_plugin([baseline], notify=True)
        plugin.run_round()
        self.assertTrue(any("[wash-reconcile]" in line
                            for line in plugin.infos))
        # 热关：init_plugin 更新开关后下一轮零日志、不发通知。
        plugin.init_plugin({"enabled": True,
                            "wash_reconcile_enabled": False,
                            "wash_notify_enabled": False})
        plugin.infos = []; plugin.sent = []
        plugin.pages.append(washed)
        plugin.run_round()
        self.assertEqual(plugin.sent, [])
        self.assertEqual(
            [line for line in plugin.infos if "[wash-reconcile]" in line], [])
        # 热开：日志恢复（overlap 重抓同批判 noise/unchanged 仍记汇总）。
        plugin.init_plugin({"enabled": True,
                            "wash_reconcile_enabled": False,
                            "wash_notify_enabled": True})
        plugin.infos = []
        plugin.pages.append(list(washed))
        plugin.run_round()
        self.assertTrue(any("[wash-reconcile]" in line and " 汇总 candidate=" in line
                            for line in plugin.infos))

    def test_wash_notify_config_roundtrip(self):
        plugin = WashStubPlugin([])
        plugin.init_plugin({"enabled": True, "wash_reconcile_enabled": False,
                            "wash_notify_enabled": True})
        self.assertTrue(plugin._wash_notify_enabled)
        payload = {"enabled": True, "wash_notify_enabled": True,
                   "_mtype_options": []}
        clean = {k: v for k, v in payload.items() if not k.startswith("_")}
        self.assertEqual(clean["wash_notify_enabled"], True)


    def test_config_defaults_floor_and_roundtrip(self):
        plugin = WashStubPlugin([])
        plugin.init_plugin({"enabled": True, "wash_reconcile_enabled": False,
                            "wash_reconcile_interval_minutes": 1,
                            "route_types": {"library_added": "整理入库"}})
        self.assertFalse(plugin._wash_enabled)
        self.assertEqual(plugin._wash_interval_minutes, 5)
        self.assertEqual(plugin._route_types, {"library_added": "整理入库"})
        _, defaults = plugin.get_form()
        self.assertTrue(defaults["wash_reconcile_enabled"])
        self.assertFalse(defaults["wash_notify_enabled"])
        self.assertEqual(defaults["wash_reconcile_interval_minutes"], 30)
        # src 与 dist 都带洗版对账开关，防止只改一处。
        plugin_dir = pathlib.Path(__file__).resolve().parent.parent
        for relative in ("src/notificationModel.js",
                         "src/components/Config.vue",
                         "dist/assets/__federation_expose_Config-BBQeJgXs.js"):
            text = (plugin_dir / relative).read_text(encoding="utf-8")
            self.assertIn("wash_reconcile_enabled", text, relative)
            self.assertIn("洗版", text, relative)
            self.assertIn("wash_notify_enabled", text, relative)


if __name__ == "__main__":
    unittest.main()
