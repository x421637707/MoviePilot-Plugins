"""
Plus 父目录列表 item.path 缺斜杠（父目录名与文件名粘连）的回归测试

真机形态（2026-12-21）：list_files 返回的条目 name 正确，但 path 形如
``.../特洛伊 (2004) {tmdbid=652}特洛伊 (2004) - 2160p.mkv``，
即 path == 父目录路径 + name，中间少了 ``/``。严格查询 get_file_item
返回的 path 正常。清理器只允许在 path 恰好等于「父目录 + name」时
归一化为「父目录/name」，其余一切照旧 fail-closed。
"""

import importlib.util
import os
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from unittest import TestCase

_SRC = Path(
    os.environ.get(
        "P115_CLEANUP_SRC",
        Path(__file__).resolve().parent.parent
        / "helper/mediasyncdel/p115_cleanup.py",
    )
)
_spec = importlib.util.spec_from_file_location("p115_cleanup_glued_under_test", _SRC)
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)

VIDEO = [".mkv", ".mp4", ".iso", ".strm"]
SUB = [".ass", ".srt"]
ROOT = "/01已归档媒体库"
M = f"{ROOT}/电影/外语电影/特洛伊 (2004) {{tmdbid=652}}"
MOVIE = "特洛伊 (2004) - 2160p.mkv"


class GluedChain:
    """内存存储：严格查询 path 正常，list_files 的 path 可注入粘连/篡改"""

    def __init__(self, files=(), storage="115网盘Plus"):
        self.storage = storage
        self.files = set(files)
        self.dirs = {ROOT}
        for f in self.files:
            for par in PurePosixPath(f).parents:
                if str(par) != "/":
                    self.dirs.add(str(par))
        self.deleted = []
        self.glue_list = True  # list_files 返回 path 缺斜杠
        self.list_fileid_override = {}  # path -> 列表里伪造的 fileid
        self.extra_list_items = []  # 额外塞进列表的条目

    def _item(self, p, glued=False):
        if p in self.files:
            path = str(PurePosixPath(p).parent) + PurePosixPath(p).name if glued else p
            return SimpleNamespace(
                storage=self.storage,
                type="file",
                path=path,
                name=PurePosixPath(p).name,
                fileid=self.list_fileid_override.get(p, p) if glued else p,
                size=100,
                modify_time=1,
                pickcode=None,
            )
        if p in self.dirs:
            path = str(PurePosixPath(p).parent) + PurePosixPath(p).name if glued else p
            return SimpleNamespace(
                storage=self.storage,
                type="dir",
                path=path,
                name=PurePosixPath(p).name,
                fileid=p,
                size=None,
                modify_time=None,
                pickcode=None,
            )
        return None

    def get_file_item_strict(self, storage, path):
        if storage != self.storage:
            raise ValueError("Unexpected storage")
        return self._item(str(path))

    def list_files(self, item, recursion=False):
        d = str(item.path).rstrip("/")
        out = []
        for f in sorted(self.files):
            if str(PurePosixPath(f).parent) == d:
                out.append(self._item(f, glued=self.glue_list))
        for x in sorted(self.dirs):
            if x != d and str(PurePosixPath(x).parent) == d:
                out.append(self._item(x, glued=self.glue_list))
        out.extend(self.extra_list_items)
        return out

    def delete_file(self, item):
        p = str(item.path).rstrip("/")
        self.deleted.append(p)
        if p in self.files:
            self.files.discard(p)
            return True
        if p in self.dirs:
            self.dirs = {d for d in self.dirs if d != p and not d.startswith(p + "/")}
            self.files = {f for f in self.files if not f.startswith(p + "/")}
            return True
        return False


def cleaner(chain):
    return mod.P115Cleaner(chain, VIDEO, SUB, [], sleep=lambda _: None)


class GluedListPath(TestCase):
    def test_glued_video_subtitle_and_leftover_deleted_dir_cleaned(self):
        c = GluedChain(
            [f"{M}/{MOVIE}", f"{M}/特洛伊 (2004) - 2160p.zh-CN.ass", f"{M}/poster.jpg"]
        )
        r = cleaner(c).delete_video_group("115网盘Plus", f"{M}/{MOVIE}", ROOT)
        self.assertTrue(r.ok, r)
        self.assertTrue(r.video_deleted)
        self.assertEqual(r.subtitles_deleted, ["特洛伊 (2004) - 2160p.zh-CN.ass"])
        self.assertEqual(c.files, set())
        self.assertNotIn(M, c.dirs)
        self.assertIn(ROOT, c.dirs)

    def test_normal_list_path_unaffected(self):
        c = GluedChain([f"{M}/{MOVIE}", f"{M}/特洛伊 (2004) - 2160p.ass"])
        c.glue_list = False
        r = cleaner(c).delete_video_group("115网盘Plus", f"{M}/{MOVIE}", ROOT)
        self.assertTrue(r.ok, r)
        self.assertEqual(c.files, set())
        self.assertNotIn(M, c.dirs)

    def test_glued_but_identity_conflict_refused(self):
        # 粘连 path 归一后对得上，但列表 fileid 与严格查询不一致：仍拒绝、零删除
        c = GluedChain([f"{M}/{MOVIE}"])
        c.list_fileid_override[f"{M}/{MOVIE}"] = "some-other-file"
        r = cleaner(c).delete_video_group("115网盘Plus", f"{M}/{MOVIE}", ROOT)
        self.assertFalse(r.ok, r)
        self.assertEqual(c.deleted, [])
        self.assertIn(f"{M}/{MOVIE}", c.files)

    def test_duplicate_normal_and_glued_same_name_refused(self):
        # 同名两条（一条正常 path、一条粘连 path）归一后重复：拒绝、零删除
        c = GluedChain([f"{M}/{MOVIE}"])
        c.glue_list = False
        c.extra_list_items.append(
            SimpleNamespace(
                storage="115网盘Plus",
                type="file",
                path=M + MOVIE,
                name=MOVIE,
                fileid="duplicate",
                size=100,
                modify_time=1,
                pickcode=None,
            )
        )
        r = cleaner(c).delete_video_group("115网盘Plus", f"{M}/{MOVIE}", ROOT)
        self.assertFalse(r.ok, r)
        self.assertEqual(c.deleted, [])
        self.assertIn(f"{M}/{MOVIE}", c.files)

    def test_glued_name_mismatch_not_normalized_refused(self):
        # path 粘连但 name 与粘连后缀不一致（不是父目录+name）：不归一、拒绝
        c = GluedChain([f"{M}/{MOVIE}"])
        c.glue_list = False
        orig = c.list_files

        def tampered(item, recursion=False):
            out = orig(item, recursion)
            for it in out:
                if it.name == MOVIE:
                    it.path = M + "别的.mkv"
            return out

        c.list_files = tampered
        r = cleaner(c).delete_video_group("115网盘Plus", f"{M}/{MOVIE}", ROOT)
        self.assertFalse(r.ok, r)
        self.assertEqual(c.deleted, [])

    def test_absent_target_but_glued_listing_present_refused(self):
        # 严格查询说目标不存在、列表却有粘连的目标条目：状态矛盾，拒绝且不删字幕
        c = GluedChain([f"{M}/{MOVIE}", f"{M}/特洛伊 (2004) - 2160p.ass"])
        query = c.get_file_item_strict
        c.get_file_item_strict = lambda storage, path: (
            None if str(path) == f"{M}/{MOVIE}" else query(storage, path)
        )
        r = cleaner(c).delete_video_group("115网盘Plus", f"{M}/{MOVIE}", ROOT)
        self.assertFalse(r.ok, r)
        self.assertEqual(c.deleted, [])
        self.assertEqual(len(c.files), 2)

    def test_glued_dir_mode_season_delete(self):
        # 目录级删除：子目录与其中文件的列表 path 同样粘连，归一后整季删除
        show = f"{ROOT}/电视剧/Show (2020)"
        c = GluedChain(
            [
                f"{show}/Season 1/S01E01.mkv",
                f"{show}/Season 1/S01E01.ass",
                f"{show}/Season 2/S02E01.mkv",
            ]
        )
        r = cleaner(c).delete_group(
            "115网盘Plus", f"{show}/Season 1", ROOT, allow_dir=True
        )
        self.assertTrue(r.ok, r)
        self.assertNotIn(f"{show}/Season 1", c.dirs)
        self.assertIn(f"{show}/Season 2/S02E01.mkv", c.files)
        self.assertIn(ROOT, c.dirs)

    def test_truly_absent_target_deletes_nothing(self):
        # 目标真不存在（父目录在、只有别人的粘连视频）：不误删同目录其他文件
        other = f"{M}/别的电影.mkv"
        c = GluedChain([other])
        r = cleaner(c).delete_video_group("115网盘Plus", f"{M}/{MOVIE}", ROOT)
        self.assertFalse(r.video_deleted)
        self.assertEqual(c.deleted, [])
        self.assertIn(other, c.files)
        self.assertIn(M, c.dirs)
