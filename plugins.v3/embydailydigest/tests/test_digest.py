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
        self.assertIn("🎬 今日入库｜1月2日 · 2 部电影 · 2 部剧 5 集",
                      rendered["title"])
        # 卡片正文不重复标题计数
        self.assertNotIn("部电影", rendered["card_description"])
        self.assertNotIn("共 ", rendered["card_description"])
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



class DecideActionTest(unittest.TestCase):
    def test_empty_silent(self):
        self.assertEqual(digest.decide_action(0, 200), "empty")

    def test_anomaly_blocked_and_disabled(self):
        self.assertEqual(digest.decide_action(201, 200), "blocked")
        self.assertEqual(digest.decide_action(201, 0), "send")
        self.assertEqual(digest.decide_action(200, 200), "send")


class WeComConfigTest(unittest.TestCase):
    def test_default_channel_wecom_app(self):
        cfg = digest.normalize_config(None)
        self.assertEqual(cfg["channel"], "wecom_app")
        self.assertEqual(cfg["wecom_webhook"], "")
        self.assertEqual(cfg["wecom_touser"], "@all")
        self.assertEqual(cfg["wecom_secret"], "")

    def test_channel_switch_and_invalid_fallback(self):
        self.assertEqual(
            digest.normalize_config({"channel": "pushplus"})["channel"],
            "pushplus")
        self.assertEqual(
            digest.normalize_config({"channel": "bogus"})["channel"], "wecom_app")
        # 旧配置（无 channel 字段）默认独立企微应用，PushPlus 字段保留
        cfg = digest.normalize_config({"pushplus_token": "t"})
        self.assertEqual(cfg["channel"], "wecom_app")
        # 开发期旧值 wecom 映射群机器人
        self.assertEqual(
            digest.normalize_config({"channel": "wecom"})["channel"],
            "wecom_bot")
        self.assertEqual(cfg["pushplus_token"], "t")

    def test_make_channel(self):
        self.assertIsInstance(
            digest.make_channel({"channel": "wecom_bot",
                                 "wecom_webhook": "k"}),
            digest.WeComChannel)
        self.assertIsInstance(
            digest.make_channel({"channel": "wecom_app"}),
            digest.WeComAppChannel)
        self.assertIsInstance(
            digest.make_channel({"channel": "mp_wechat"},
                                mp_post_fn=lambda **kw: None),
            digest.MpWechatChannel)
        self.assertIsInstance(
            digest.make_channel({"channel": "pushplus",
                                 "pushplus_token": "t"}),
            digest.PushPlusChannel)


class WeComRenderTest(unittest.TestCase):
    def test_wecom_fold_omits_rest_with_count(self):
        items = [movie(f"片{i:02d}", 100 + i) for i in range(60)]
        agg = digest.aggregate(digest.normalize_items(items, SERIES_TMDB))
        content = digest.render_digest(
            agg, datetime(2027, 1, 2), fold_limit=50, channel="wecom_bot",
            backdrop_url="https://image.tmdb.org/t/p/w1280/x.jpg",
            backdrop_title="片00")["content"]
        self.assertTrue(content.startswith(
            "![片00](https://image.tmdb.org/t/p/w1280/x.jpg)"))
        self.assertIn("…其余 10 部未列出", content)
        self.assertEqual(content.count("- 《片"), 50)
        # PushPlus 口径不变
        pp = digest.render_digest(agg, datetime(2027, 1, 2), fold_limit=50,
                                  channel="pushplus")["content"]
        self.assertIn("…等共 60 部", pp)


class SplitMarkdownTest(unittest.TestCase):
    def test_short_content_single_chunk(self):
        self.assertEqual(digest.split_markdown("## 标题\n- 《甲》"),
                         ["## 标题\n- 《甲》"])

    def test_split_by_bytes_chinese(self):
        lines = [f"- 《中文电影标题{i:03d}》 （2026）" for i in range(300)]
        content = "## 🎬 今日入库\n" + "\n".join(lines)
        chunks = digest.split_markdown(content)
        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            self.assertLessEqual(len(chunk.encode("utf-8")), 4096)
        # 续片带小标题，首片不带；不截断单行（每行完整出现）
        self.assertNotIn("（续", chunks[0])
        for i, chunk in enumerate(chunks[1:], start=2):
            self.assertTrue(chunk.startswith(
                f"### 🎬 今日入库（续 {i}/{len(chunks)}）\n"))
        joined = "\n".join(chunks)
        for line in lines:
            self.assertIn(line, joined)

    def test_boundary_exact_4096(self):
        content = "汉" * 1365 + "a"          # 1365*3+1 = 4096 字节
        self.assertEqual(len(content.encode("utf-8")), 4096)
        self.assertEqual(len(digest.split_markdown(content)), 1)
        over = content + "\n- 《乙》"
        chunks = digest.split_markdown(over)
        self.assertEqual(len(chunks), 2)
        for chunk in chunks:
            self.assertLessEqual(len(chunk.encode("utf-8")), 4096)

    def test_preview_channel_info(self):
        info = digest.preview_channel_info("wecom_bot", "汉" * 2000)
        self.assertGreaterEqual(info["chunk_count"], 2)
        self.assertTrue(all(b <= 4096 for b in info["chunk_bytes"]))
        info = digest.preview_channel_info("wecom_app", "汉" * 2000,
                                           card_description="汉" * 100)
        self.assertEqual(info["chunk_count"], 1)
        self.assertEqual(info["chunk_bytes"], [300])
        info = digest.preview_channel_info("pushplus", "正文")
        self.assertEqual(info["chunk_count"], 1)


class WeComChannelTest(unittest.TestCase):
    WEBHOOK = ("https://qyapi.weixin.qq.com/cgi-bin/webhook/send"
               "?key=SECRET-KEY-123")

    def test_send_markdown_v2_payload(self):
        captured = {}

        def fake_post(url, payload):
            captured["url"] = url
            captured["payload"] = payload
            return FakeResponse({"errcode": 0, "errmsg": "ok"})

        channel = digest.WeComChannel(self.WEBHOOK, post_fn=fake_post,
                                      sleep_fn=lambda s: None)
        ok, message = channel.send("标题", "## 正文\n- 《甲》")
        self.assertTrue(ok)
        self.assertEqual(captured["url"], self.WEBHOOK)
        self.assertEqual(captured["payload"]["msgtype"], "markdown_v2")
        self.assertEqual(
            captured["payload"]["markdown_v2"]["content"], "## 正文\n- 《甲》")
        self.assertNotIn("SECRET-KEY-123", message)

    def test_bare_key_accepted(self):
        captured = {}
        channel = digest.WeComChannel(
            "onlykey",
            post_fn=lambda u, p: captured.update(url=u) or FakeResponse(
                {"errcode": 0}),
            sleep_fn=lambda s: None)
        ok, _ = channel.send("t", "c")
        self.assertTrue(ok)
        self.assertEqual(
            captured["url"],
            "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=onlykey")

    def test_failure_no_webhook_leak(self):
        channel = digest.WeComChannel(
            self.WEBHOOK,
            post_fn=lambda u, p: FakeResponse(
                {"errcode": 93000, "errmsg": "invalid webhook url"}),
            sleep_fn=lambda s: None)
        ok, message = channel.send("t", "c")
        self.assertFalse(ok)
        self.assertIn("93000", message)
        self.assertNotIn("SECRET-KEY-123", message)
        self.assertNotIn("qyapi", message)

    def test_exception_no_webhook_leak(self):
        def boom(url, payload):
            raise ConnectionError(f"failed {url}")

        channel = digest.WeComChannel(self.WEBHOOK, post_fn=boom,
                                      sleep_fn=lambda s: None)
        ok, message = channel.send("t", "c")
        self.assertFalse(ok)
        self.assertNotIn("SECRET-KEY-123", message)
        self.assertNotIn("qyapi", message)

    def test_unconfigured_and_http_rejected(self):
        ok, message = digest.WeComChannel("").send("t", "c")
        self.assertFalse(ok)
        self.assertIn("未配置", message)
        ok, _ = digest.WeComChannel(
            "http://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=x",
            post_fn=lambda u, p: FakeResponse({"errcode": 0})).send("t", "c")
        self.assertFalse(ok)

    def test_multi_chunk_pace_and_retry_per_chunk(self):
        calls = {"n": 0}
        sleeps = []

        def flaky(url, payload):
            calls["n"] += 1
            if calls["n"] == 2:      # 第二片首次失败，重试后成功
                return FakeResponse({"errcode": 45009, "errmsg": "freq"})
            return FakeResponse({"errcode": 0})

        channel = digest.WeComChannel(self.WEBHOOK, post_fn=flaky,
                                      sleep_fn=sleeps.append)
        content = "\n".join(f"- 《中文电影{i:03d}》" for i in range(300))
        ok, message = channel.send("t", content)
        self.assertTrue(ok)
        chunks = digest.split_markdown(content)
        self.assertEqual(calls["n"], len(chunks) + 1)   # 多一次重试
        self.assertIn(3.1, sleeps)                      # 片间隔守限频
        self.assertIn(f"{len(chunks)} 片", message)

    def test_chunk_failure_stops_and_reports(self):
        calls = {"n": 0}

        def fail_second(url, payload):
            calls["n"] += 1
            if calls["n"] == 1:
                return FakeResponse({"errcode": 0})
            return FakeResponse({"errcode": 93000, "errmsg": "bad"})

        channel = digest.WeComChannel(self.WEBHOOK, post_fn=fail_second,
                                      sleep_fn=lambda s: None)
        content = "\n".join(f"- 《中文电影{i:03d}》" for i in range(300))
        ok, message = channel.send("t", content)
        self.assertFalse(ok)
        self.assertIn("第 2/", message)
        # 第二片重试 3 次后停，不再发后续片
        self.assertEqual(calls["n"], 1 + 3)

    def test_send_digest_no_whole_retry_for_wecom(self):
        calls = {"n": 0}

        def always_fail(url, payload):
            calls["n"] += 1
            return FakeResponse({"errcode": 93000, "errmsg": "bad"})

        channel = digest.WeComChannel(self.WEBHOOK, post_fn=always_fail,
                                      sleep_fn=lambda s: None)
        ok, _, attempts = digest.send_digest(
            channel, "t", "c", sleep_fn=lambda s: None)
        self.assertFalse(ok)
        self.assertEqual(attempts, 1)
        self.assertEqual(calls["n"], 3)     # 只有片内 3 次，不整包重发



class PlainRenderTest(unittest.TestCase):
    def test_wecom_app_plain_no_markdown_no_image_embed(self):
        items = [movie("电影甲", 1, 2025), episode("剧A", "s1", 2, 5)]
        agg = digest.aggregate(digest.normalize_items(items, SERIES_TMDB))
        content = digest.render_digest(
            agg, datetime(2027, 1, 2), channel="wecom_app",
            backdrop_url="https://image.tmdb.org/t/p/w1280/x.jpg",
            backdrop_title="电影甲")["content"]
        self.assertNotIn("![", content)
        self.assertNotIn("##", content)
        self.assertIn("【🎞 电影】", content)
        self.assertIn("《电影甲》（2025）", content)
        self.assertIn("《剧A》 S02 E05（1集）", content)


class WeComAppChannelTest(unittest.TestCase):
    def setUp(self):
        digest.WeComAppChannel._token_cache.clear()

    def _channel(self, post_fn, get_fn=None):
        return digest.WeComAppChannel(
            "corpX", "1000002", "SECRET-VALUE", "@all",
            get_fn=get_fn or (lambda u, p: FakeResponse(
                {"errcode": 0, "access_token": "TOK", "expires_in": 7200})),
            post_fn=post_fn, sleep_fn=lambda s: None)

    def test_single_news_card_with_description(self):
        sent = []

        def fake_post(url, payload):
            sent.append((url, payload))
            return FakeResponse({"errcode": 0, "invaliduser": ""})

        channel = self._channel(fake_post)
        content = "🎬 今日入库 · 1月2日\n共 1 部电影\n\n【🎞 电影】\n《甲》"
        ok, message = channel.send(
            "🎬 今日入库 · 1月2日（1 部电影）", content,
            image_url="https://image.tmdb.org/x.jpg",
            description="共 1 部电影\n《甲》（2026）")
        self.assertTrue(ok)
        self.assertEqual([p["msgtype"] for _, p in sent], ["news"])
        article = sent[0][1]["news"]["articles"][0]
        self.assertEqual(article["picurl"], "https://image.tmdb.org/x.jpg")
        self.assertEqual(article["url"], "https://image.tmdb.org/x.jpg")
        self.assertEqual(article["description"], "共 1 部电影\n《甲》（2026）")
        self.assertEqual(sent[0][1]["touser"], "@all")
        self.assertEqual(sent[0][1]["agentid"], 1000002)
        self.assertNotIn("SECRET-VALUE", message)
        self.assertNotIn("TOK", message)

    def test_single_card_without_image(self):
        sent = []
        channel = self._channel(
            lambda u, p: sent.append(p) or FakeResponse({"errcode": 0}))
        ok, _ = channel.send("标题", "共 1 部电影", description="共 1 部电影")
        self.assertTrue(ok)
        self.assertEqual(len(sent), 1)
        article = sent[0]["news"]["articles"][0]
        self.assertNotIn("picurl", article)
        self.assertTrue(article["url"].startswith("https://"))

    def test_token_cached_across_sends(self):
        gets = {"n": 0}

        def fake_get(url, params):
            gets["n"] += 1
            self.assertEqual(params["corpid"], "corpX")
            return FakeResponse({"errcode": 0, "access_token": "TOK",
                                 "expires_in": 7200})

        channel = self._channel(
            lambda u, p: FakeResponse({"errcode": 0}), get_fn=fake_get)
        self.assertTrue(channel.send("t", "c")[0])
        self.assertTrue(channel.send("t", "c")[0])
        self.assertEqual(gets["n"], 1)

    def test_trusted_ip_60020_hint_no_retry_no_leak(self):
        calls = {"n": 0}

        def fake_post(url, payload):
            calls["n"] += 1
            return FakeResponse(
                {"errcode": 60020,
                 "errmsg": "not allow to access from your ip, "
                           "hint: [1.2.3.4]"})

        ok, message = self._channel(fake_post).send("t", "c")
        self.assertFalse(ok)
        self.assertIn("60020", message)
        self.assertIn("企业可信 IP", message)
        self.assertEqual(calls["n"], 1)
        self.assertNotIn("SECRET-VALUE", message)

    def test_token_expired_refetch(self):
        gets = {"n": 0}
        posts = {"n": 0}

        def fake_get(url, params):
            gets["n"] += 1
            return FakeResponse({"errcode": 0,
                                 "access_token": f"TOK{gets['n']}",
                                 "expires_in": 7200})

        def fake_post(url, payload):
            posts["n"] += 1
            if posts["n"] == 1:
                return FakeResponse({"errcode": 42001,
                                     "errmsg": "access_token expired"})
            return FakeResponse({"errcode": 0})

        ok, _ = self._channel(fake_post, get_fn=fake_get).send("t", "c")
        self.assertTrue(ok)
        self.assertEqual(gets["n"], 2)
        self.assertEqual(posts["n"], 2)

    def test_invaliduser_is_failure(self):
        channel = self._channel(lambda u, p: FakeResponse(
            {"errcode": 0, "invaliduser": "zhangsan"}))
        ok, message = channel.send("t", "c")
        self.assertFalse(ok)
        self.assertIn("zhangsan", message)

    def test_unconfigured_and_bad_agent(self):
        ok, message = digest.WeComAppChannel("", "", "").send("t", "c")
        self.assertFalse(ok)
        self.assertIn("未配置", message)
        ok, _ = digest.WeComAppChannel("c", "abc", "s").send("t", "c")
        self.assertFalse(ok)

    def test_exception_no_secret_leak(self):
        def boom(url, payload):
            raise ConnectionError(f"failed {url} SECRET-VALUE")

        ok, message = self._channel(boom).send("t", "c")
        self.assertFalse(ok)
        self.assertNotIn("SECRET-VALUE", message)
        self.assertNotIn("TOK", message)


class MpWechatChannelTest(unittest.TestCase):
    def test_post_fn_called_with_image(self):
        captured = {}
        channel = digest.MpWechatChannel(
            post_fn=lambda **kw: captured.update(kw))
        ok, message = channel.send("标题", "正文",
                                   image_url="https://image.tmdb.org/x.jpg")
        self.assertTrue(ok)
        self.assertEqual(captured["title"], "标题")
        self.assertTrue(captured["native_image"])
        self.assertIn("无投递确认", message)

    def test_unavailable(self):
        ok, _ = digest.MpWechatChannel(None).send("t", "c")
        self.assertFalse(ok)


class CardDescriptionTest(unittest.TestCase):
    def _agg(self, items):
        return digest.aggregate(digest.normalize_items(items, SERIES_TMDB))

    def test_compact_lines_icons_no_summary(self):
        items = [movie("电影甲", 1, 2025),
                 episode("一年一度笑声大会", "s1", 1, 4, ep_end=6)]
        card = digest.render_card_description(self._agg(items))
        # 正文无汇总行（计数只在标题），直接明细行开始、带类型图标
        self.assertNotIn("共 ", card["description"])
        self.assertTrue(card["description"].startswith("🍿 《电影甲》（2025）"))
        self.assertIn("📺 《一年一度笑声大会》 S1 E4-6", card["description"])
        self.assertEqual(card["included"], 2)
        self.assertEqual(card["omitted"], 0)
        self.assertLessEqual(card["bytes"], 512)

    def test_packing_512_bytes_chinese_omits_rest(self):
        items = [movie(f"中文电影标题第{i:02d}部", 100 + i) for i in range(40)]
        card = digest.render_card_description(self._agg(items))
        self.assertLessEqual(card["bytes"], 512)
        self.assertEqual(card["bytes"],
                         len(card["description"].encode("utf-8")))
        self.assertGreater(card["omitted"], 0)
        self.assertEqual(card["included"] + card["omitted"], 40)
        self.assertIn(f"📌 …其余 {card['omitted']} 部，完整明细见插件数据页",
                      card["description"])
        # 图标字节计入预算：每装入行都带图标且总字节不超限
        self.assertEqual(card["description"].count("🍿"), card["included"])
        # 不截断多字节字符：每行完整可解码且无替换符
        self.assertNotIn("\ufffd", card["description"])

    def test_scattered_episodes_fallback_count(self):
        items = [episode("散集剧", "s1", 2, ep) for ep in range(1, 60, 3)]
        card = digest.render_card_description(self._agg(items))
        self.assertIn("📺 《散集剧》 S2 共20集", card["description"])

    def test_render_digest_carries_card_fields(self):
        agg = self._agg([movie("电影甲", 1, 2025)])
        rendered = digest.render_digest(agg, datetime(2027, 1, 2),
                                        channel="wecom_app")
        self.assertIn("🍿 《电影甲》（2025）", rendered["card_description"])
        self.assertLessEqual(rendered["card_bytes"], 512)
        self.assertEqual(rendered["card_omitted"], 0)


if __name__ == "__main__":
    unittest.main()
