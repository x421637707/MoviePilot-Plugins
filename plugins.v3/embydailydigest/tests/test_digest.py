"""入库日报核心逻辑单测：窗口/去重/聚合/折叠/阈值/头图/投送。"""

import random
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import digest  # noqa: E402


def movie(name, tmdb, year=2026, item_id=None, created="2027-01-02T10:00:00Z"):
    return {"Type": "Movie", "Id": item_id or f"m{tmdb}", "Name": name,
            "ProductionYear": year, "ProviderIds": {"Tmdb": str(tmdb)},
            "DateCreated": created, "_library_id": "lib1"}


def episode(series, series_id, season, ep, ep_end=None, item_id=None):
    item = {"Type": "Episode", "Id": item_id or f"e{series_id}-{season}-{ep}",
            "Name": f"第{ep}集", "SeriesId": series_id, "SeriesName": series,
            "ParentIndexNumber": season, "IndexNumber": ep,
            "ProviderIds": {}, "DateCreated": "2027-01-02T11:00:00Z",
            "_library_id": "lib1"}
    if ep_end:
        item["IndexNumberEnd"] = ep_end
    return item


SERIES_TMDB = {"s1": "1001", "s2": "1002"}


class ConfigTest(unittest.TestCase):
    def test_push_time_custom_and_fallback(self):
        self.assertEqual(digest.parse_push_time("21:30"), (21, 30))
        self.assertEqual(digest.parse_push_time("9:05"), (9, 5))
        self.assertEqual(digest.parse_push_time("25:99"), (22, 0))
        self.assertEqual(digest.parse_push_time(""), (22, 0))
        cfg = digest.normalize_config({"push_time": "8:00"})
        self.assertEqual(cfg["push_time"], "08:00")

    def test_defaults(self):
        cfg = digest.normalize_config(None)
        self.assertFalse(cfg["enabled"])
        self.assertEqual(cfg["fold_limit"], 50)
        self.assertEqual(cfg["anomaly_limit"], 200)

    def test_suggest_libraries_excludes_special(self):
        libs = [{"id": "1", "name": "电影"}, {"id": "2", "name": "NSFW"},
                {"id": "3", "name": "合集"}, {"id": "4", "name": "泡泡专享"},
                {"id": "5", "name": "FRDS电影"}, {"id": "6", "name": "SGNB特效"},
                {"id": "7", "name": "beAst兽"}, {"id": "8", "name": "国产剧集"}]
        self.assertEqual(digest.suggest_library_ids(libs), ["1", "8"])

    def test_new_library_detection(self):
        libs = [{"id": "1", "name": "电影"}, {"id": "2", "name": "新库"}]
        self.assertEqual(digest.new_library_ids(libs, []), [])
        self.assertEqual(digest.new_library_ids(libs, ["1"]), ["2"])


class WindowTest(unittest.TestCase):
    def test_window_start(self):
        now = datetime(2027, 1, 2, 22, 0)
        last = datetime(2027, 1, 1, 22, 0)
        self.assertEqual(digest.window_start(last, now), last)
        self.assertEqual(digest.window_start(None, now), now - timedelta(hours=24))

    def test_parse_emby_datetime(self):
        parsed = digest.parse_emby_datetime("2027-01-02T10:00:00.1234567Z")
        self.assertIsNotNone(parsed)
        self.assertEqual(digest.parse_emby_datetime(""), None)
        self.assertEqual(digest.parse_emby_datetime("junk"), None)


class DedupeTest(unittest.TestCase):
    def test_wash_and_multiversion_not_reported(self):
        # 基线已有电影 tmdb:1 与剧 S01E01；洗版换 ItemId、多版本同 TMDB
        ledger = {"tmdb:1", "tv:1001:S1E1"}
        items = [movie("旧片洗版", 1, item_id="new-id-1"),
                 movie("旧片4K版", 1, item_id="new-id-2"),
                 episode("剧A", "s1", 1, 1, item_id="wash-ep"),
                 movie("真新片", 2),
                 episode("剧A", "s1", 1, 2)]
        entries = digest.normalize_items(items, SERIES_TMDB)
        fresh = digest.filter_new_entries(entries, ledger)
        self.assertEqual([e["title"] for e in fresh], ["真新片", "剧A"])

    def test_same_batch_duplicate_once(self):
        items = [movie("片", 5, item_id="a"), movie("片", 5, item_id="b")]
        fresh = digest.filter_new_entries(
            digest.normalize_items(items, SERIES_TMDB), set())
        self.assertEqual(len(fresh), 1)

    def test_multi_episode_file_partial_known(self):
        ledger = {"tv:1001:S2E5"}
        items = [episode("剧A", "s1", 2, 5, ep_end=6)]
        fresh = digest.filter_new_entries(
            digest.normalize_items(items, SERIES_TMDB), ledger)
        self.assertEqual(fresh[0]["episodes"], [6])
        self.assertEqual(fresh[0]["keys"], ["tv:1001:S2E6"])

    def test_no_tmdb_fallback_emby_id(self):
        item = movie("无TMDB片", "", item_id="xyz")
        item["ProviderIds"] = {}
        entries = digest.normalize_items([item], SERIES_TMDB)
        self.assertEqual(entries[0]["keys"], ["emby:xyz"])


class AggregateRenderTest(unittest.TestCase):
    def _agg(self):
        items = [movie("电影甲", 1, 2025), movie("电影乙", 2, 2026),
                 episode("剧A", "s1", 2, 5), episode("剧A", "s1", 2, 6),
                 episode("剧A", "s1", 2, 7), episode("剧A", "s1", 2, 9),
                 episode("剧B", "s2", 1, 1)]
        return digest.aggregate(digest.normalize_items(items, SERIES_TMDB))

    def test_aggregate_counts(self):
        agg = self._agg()
        self.assertEqual(agg["movie_count"], 2)
        self.assertEqual(agg["series_count"], 2)
        self.assertEqual(agg["episode_count"], 5)

    def test_render_format_no_link(self):
        rendered = digest.render_digest(
            self._agg(), datetime(2027, 1, 2, 22, 0),
            backdrop_url="https://image.tmdb.org/t/p/w1280/x.jpg",
            backdrop_title="电影甲")
        self.assertIn("今日入库 · 1月2日（2 部电影、2 部剧（5 集））",
                      rendered["title"])
        content = rendered["content"]
        self.assertTrue(content.startswith("![电影甲](https://image.tmdb.org"))
        self.assertIn("- 《电影甲》（2025）", content)
        self.assertIn("- 《剧A》 S02 E05–E07、E09（4集）", content)
        self.assertIn("- 《剧B》 S01 E01（1集）", content)
        self.assertNotIn("http", content.split("\n", 1)[1])  # 正文无链接

    def test_fold_limit(self):
        items = [movie(f"片{i:02d}", 100 + i) for i in range(60)]
        agg = digest.aggregate(digest.normalize_items(items, SERIES_TMDB))
        content = digest.render_digest(
            agg, datetime(2027, 1, 2), fold_limit=50)["content"]
        self.assertIn("…等共 60 部（完整清单见插件页）", content)
        self.assertEqual(content.count("- 《片"), 50)
        unfolded = digest.render_digest(
            agg, datetime(2027, 1, 2), fold_limit=0)["content"]
        self.assertEqual(unfolded.count("- 《片"), 60)
        self.assertEqual(len(digest.full_listing(agg)), 60)

    def test_empty_digest(self):
        agg = digest.aggregate([])
        rendered = digest.render_digest(agg, datetime(2027, 1, 2))
        self.assertIn("无新增", rendered["title"])


class BackdropTest(unittest.TestCase):
    def test_pick_random_with_fallback(self):
        candidates = [{"tmdb_id": "1", "media_type": "movie", "title": "甲"},
                      {"tmdb_id": "2", "media_type": "tv", "title": "乙"}]
        fetch = lambda tid, mt: "/b.jpg" if tid == "2" else ""  # noqa: E731
        picked = digest.pick_backdrop(candidates, fetch, rng=random.Random(0))
        self.assertEqual(picked["url"],
                         "https://image.tmdb.org/t/p/w1280/b.jpg")
        self.assertEqual(picked["title"], "乙")

    def test_pick_none(self):
        self.assertEqual(digest.pick_backdrop([], lambda a, b: "/x.jpg")["url"], "")
        candidates = [{"tmdb_id": "1", "media_type": "movie", "title": "甲"}]
        self.assertEqual(
            digest.pick_backdrop(candidates, lambda a, b: "")["url"], "")

    def test_backdrop_url_sizes(self):
        self.assertEqual(digest.backdrop_url("/a.jpg"),
                         "https://image.tmdb.org/t/p/w1280/a.jpg")
        self.assertEqual(
            digest.backdrop_url("https://image.tmdb.org/t/p/w500/a.jpg"),
            "https://image.tmdb.org/t/p/w1280/a.jpg")
        self.assertEqual(digest.backdrop_url(""), "")


class FakeResponse:
    def __init__(self, data):
        self._data = data

    def json(self):
        return self._data


class PushPlusTest(unittest.TestCase):
    def test_send_payload_group_markdown(self):
        captured = {}

        def fake_post(url, payload):
            captured["url"] = url
            captured["payload"] = payload
            return FakeResponse({"code": 200, "msg": "ok"})

        channel = digest.PushPlusChannel("tok", "topic1", post_fn=fake_post)
        ok, _ = channel.send("标题", "正文")
        self.assertTrue(ok)
        self.assertEqual(captured["url"], "https://www.pushplus.plus/send")
        self.assertEqual(captured["payload"]["topic"], "topic1")
        self.assertEqual(captured["payload"]["template"], "markdown")
        self.assertEqual(captured["payload"]["channel"], "wechat")

    def test_send_failure_no_token_leak(self):
        channel = digest.PushPlusChannel(
            "secret-token", "", post_fn=lambda u, p: FakeResponse(
                {"code": 500, "msg": "bad"}))
        ok, message = channel.send("t", "c")
        self.assertFalse(ok)
        self.assertNotIn("secret-token", message)

    def test_retry_then_success(self):
        calls = {"n": 0}

        def flaky(url, payload):
            calls["n"] += 1
            if calls["n"] < 3:
                return FakeResponse({"code": 500, "msg": "err"})
            return FakeResponse({"code": 200})

        channel = digest.PushPlusChannel("tok", post_fn=flaky)
        ok, _, attempts = digest.send_with_retry(
            channel, "t", "c", sleep_fn=lambda s: None)
        self.assertTrue(ok)
        self.assertEqual(attempts, 3)


if __name__ == "__main__":
    unittest.main()


class DecideActionTest(unittest.TestCase):
    def test_empty_silent(self):
        self.assertEqual(digest.decide_action(0, 200), "empty")

    def test_anomaly_blocked_and_disabled(self):
        self.assertEqual(digest.decide_action(201, 200), "blocked")
        self.assertEqual(digest.decide_action(201, 0), "send")
        self.assertEqual(digest.decide_action(200, 200), "send")
