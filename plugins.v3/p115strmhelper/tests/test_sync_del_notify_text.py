"""
同步删除通知文案测试：各分支标题/计数行、零类别抑制、细分计数透传
"""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase

PLUGIN = Path(__file__).resolve().parents[1]


def _load(name, relpath):
    spec = importlib.util.spec_from_file_location(name, PLUGIN / relpath)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


notify = _load(
    "notify_text_under_test", "helper/mediasyncdel/notify_text.py"
)
binding = _load(
    "storage_binding_notify_test", "helper/mediasyncdel/storage_binding.py"
)


def _locale(name):
    data = json.loads((PLUGIN / "locales" / f"{name}.json").read_text("utf-8"))

    def find(d):
        if isinstance(d, dict):
            if "sync_del_files_deleted" in d:
                return d
            for v in d.values():
                r = find(v)
                if r:
                    return r

    return find(data)


ZH = _locale("zh_CN")


def translate(key, **kwargs):
    return ZH[key].format(**kwargs)


def outcome(status="deleted", media=0, sub=0, left=0, dirs=0, ok=True):
    return SimpleNamespace(
        ok=ok,
        status=status,
        media_files=media,
        subtitles=sub,
        leftovers=left,
        dirs=dirs,
    )


def build(**overrides):
    kwargs = dict(
        msg="DLDSS-583 (2026)",
        outcomes=[outcome(media=1, sub=1, left=14, dirs=3)],
        transfer_record_total=0,
        transfer_record_deleted=0,
        forced=True,
        storage_name="115网盘-jax",
        storage_bound=True,
        time_str="2026-12-19 07:57:37",
    )
    kwargs.update(overrides)
    return notify.build_sync_del_notification(translate, **kwargs)


class TestSyncDelNotifyText(TestCase):
    def test_forced_delete_example(self):
        title, text = build()
        self.assertEqual(title, "媒体库同步删除任务完成")
        self.assertEqual(
            text.splitlines(),
            [
                "DLDSS-583 (2026)",
                "网盘文件已删除：文件1个、字幕1个、残留文件14个、空目录3个",
                "存储：115网盘-jax",
                "整理记录：无（按路径强制删除）",
                "时间 2026-12-19 07:57:37",
            ],
        )

    def test_zero_categories_suppressed(self):
        _title, text = build(outcomes=[outcome(media=2)])
        self.assertIn("网盘文件已删除：文件2个", text)
        self.assertNotIn("字幕", text)
        self.assertNotIn("残留", text)
        self.assertNotIn("空目录", text)

    def test_record_branch_shows_deleted_count(self):
        _title, text = build(
            outcomes=[outcome(media=2, sub=2)],
            transfer_record_total=2,
            transfer_record_deleted=2,
            forced=False,
        )
        self.assertIn("整理记录：删除2条", text)
        self.assertNotIn("强制删除", text)

    def test_unbound_storage_not_shown(self):
        _title, text = build(storage_bound=False, storage_name="u115")
        self.assertNotIn("存储：", text)

    def test_already_absent_distinguished(self):
        title, text = build(
            outcomes=[outcome(status="already_absent")],
        )
        self.assertEqual(title, "媒体库同步删除任务完成")
        self.assertIn("未删除文件", text)
        self.assertNotIn("网盘文件已删除", text)

    def test_unverified_title_and_no_record_line(self):
        title, text = build(
            outcomes=[outcome(status="unverified_absent")],
            warning_cnt=1,
            unverified_paths=["/1已归档媒体库/NSFW/DLDSS-583"],
        )
        self.assertEqual(title, "媒体库同步删除未确认")
        self.assertIn("未能确认源文件是否已删除", text)
        self.assertIn("/1已归档媒体库/NSFW/DLDSS-583", text)
        self.assertNotIn("整理记录", text)
        self.assertNotIn("记录0", text)

    def test_failure_title_and_generic_error(self):
        title, text = build(
            outcomes=[outcome(status="failed", ok=False)],
            error_cnt=1,
        )
        self.assertEqual(title, "媒体库同步删除未完成")
        self.assertIn("同步删除失败1项", text)
        self.assertNotIn("删种失败", text)

    def test_torrent_error_only_for_torrent(self):
        title, text = build(
            outcomes=[outcome(media=1)],
            transfer_record_total=1,
            transfer_record_deleted=1,
            forced=False,
            del_torrent_cnt=1,
            torrent_error_cnt=1,
            error_cnt=1,
        )
        self.assertEqual(title, "媒体库同步删除未完成")
        self.assertIn("删除种子1个", text)
        self.assertIn("删种失败1个", text)
        self.assertNotIn("同步删除失败", text)

    def test_counts_aggregate_across_outcomes(self):
        _title, text = build(
            outcomes=[outcome(media=1, sub=1), outcome(media=1, dirs=2)],
            transfer_record_total=2,
            transfer_record_deleted=2,
            forced=False,
        )
        self.assertIn("文件2个、字幕1个、空目录2个", text)

    def test_classify_fills_detail_counts(self):
        res = SimpleNamespace(
            ok=True,
            files_deleted=["/a/DLDSS-583.mp4"],
            leftovers_deleted=["/a/x.nfo"] * 14,
            subtitles_deleted=["/a/DLDSS-583.srt"],
            dirs_deleted=["/a", "/b", "/c"],
            absent_scope="",
            video_deleted=True,
            video_already_absent=False,
        )
        result = binding.classify_cleanup_result(res)
        self.assertEqual(result.status, "deleted")
        self.assertEqual(
            (result.media_files, result.subtitles, result.leftovers, result.dirs),
            (1, 1, 14, 3),
        )
        self.assertEqual(result.files_deleted, 16)

    def test_all_locales_have_new_keys(self):
        keys = [
            "media_sync_del_failed_title",
            "sync_del_files_deleted",
            "sync_del_count_media",
            "sync_del_count_subtitle",
            "sync_del_count_leftover",
            "sync_del_count_dir",
            "sync_del_storage_name",
            "sync_del_record_deleted",
            "sync_del_record_none_forced",
            "sync_del_already_absent",
            "sync_del_failed_count",
            "sync_del_unverified_count",
        ]
        for name in (
            "zh_CN",
            "zh_CN_catgirl",
            "zh_CN_dong",
            "zh_HK",
            "zh_TW",
            "zh_yue",
        ):
            locale = _locale(name)
            self.assertIsNotNone(locale, name)
            for key in keys:
                self.assertIn(key, locale, f"{name}:{key}")
