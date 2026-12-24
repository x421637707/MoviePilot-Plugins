"""
Plus 严格查询与目录列表 modify_time 口径不一致的回归测试

真机形态（2026-12-22）：P115Disk 严格查询 modify_time 取 mtime（整理
move 时刻），目录列表取 ctime（转存创建时刻），转存后又被 move 的文件
两值必不同（机智问答差 16021 秒）。清理器 identity 逐字比对
modify_time 导致 plan fail-closed 拒绝、删除计数 0。

修复：identity 比对忽略 modify_time——path+type+fileid+storage+size+
pickcode 已唯一锁定文件，计划后被替换必换 fileid/pickcode。其余字段
不一致照旧拒绝（fail-closed），pickcode 不做缺失降级。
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
_spec = importlib.util.spec_from_file_location("p115_cleanup_mtime_under_test", _SRC)
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)

VIDEO = [".mkv", ".mp4", ".iso", ".strm"]
SUB = [".ass", ".srt"]
ROOT = "/01已归档媒体库"
M = f"{ROOT}/电影/外语电影/机智问答 (1994) {{tmdbid=11450}}"
MOVIE = "机智问答 (1994) - 1080p.iso"
SUBTITLE = "机智问答 (1994) - 1080p.zh-CN.ass"
CTIME = 1797843622.0  # 列表侧：转存创建时刻
MTIME = 1797859643.0  # 严格查询侧：整理 move 时刻


class TimeChain:
    """内存存储：严格查询 modify_time=mtime，列表 modify_time=ctime"""

    def __init__(self, files=(), storage="115网盘Plus"):
        self.storage = storage
        self.files = set(files)
        self.dirs = {ROOT}
        for f in self.files:
            for par in PurePosixPath(f).parents:
                if str(par) != "/":
                    self.dirs.add(str(par))
        self.deleted = []
        self.glue_list = True
        self.strict_time = MTIME
        self.list_time = CTIME
        self.strict_override = {}  # path -> {field: value}
        self.list_override = {}

    def _item(self, p, listed=False):
        override = (self.list_override if listed else self.strict_override).get(p, {})
        if p in self.files:
            path = (
                str(PurePosixPath(p).parent) + PurePosixPath(p).name
                if listed and self.glue_list
                else p
            )
            item = SimpleNamespace(
                storage=self.storage,
                type="file",
                path=path,
                name=PurePosixPath(p).name,
                fileid=p,
                size=100,
                modify_time=self.list_time if listed else self.strict_time,
                pickcode="fake-pickcode-" + PurePosixPath(p).name,
            )
        elif p in self.dirs:
            path = (
                str(PurePosixPath(p).parent) + PurePosixPath(p).name
                if listed and self.glue_list
                else p
            )
            item = SimpleNamespace(
                storage=self.storage,
                type="dir",
                path=path,
                name=PurePosixPath(p).name,
                fileid=p,
                size=None,
                modify_time=None,
                pickcode=None,
            )
        else:
            return None
        for k, v in override.items():
            setattr(item, k, v)
        return item

    def get_file_item_strict(self, storage, path):
        if storage != self.storage:
            raise ValueError("Unexpected storage")
        return self._item(str(path))

    def list_files(self, item, recursion=False):
        d = str(item.path).rstrip("/")
        out = []
        for f in sorted(self.files):
            if str(PurePosixPath(f).parent) == d:
                out.append(self._item(f, listed=True))
        for x in sorted(self.dirs):
            if x != d and str(PurePosixPath(x).parent) == d:
                out.append(self._item(x, listed=True))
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


class ModifyTimeIdentity(TestCase):
    def test_plus_glued_ctime_ne_mtime_video_subtitle_deleted(self):
        # 真机形态叠加：粘连 path + ctime≠mtime，视频与字幕同款，一并放行
        c = TimeChain([f"{M}/{MOVIE}", f"{M}/{SUBTITLE}", f"{M}/poster.jpg"])
        r = cleaner(c).delete_video_group("115网盘Plus", f"{M}/{MOVIE}", ROOT)
        self.assertTrue(r.ok, r)
        self.assertTrue(r.video_deleted)
        self.assertEqual(r.subtitles_deleted, [SUBTITLE])
        self.assertEqual(c.files, set())
        self.assertNotIn(M, c.dirs)
        self.assertIn(ROOT, c.dirs)

    def test_normal_path_ctime_ne_mtime_deleted(self):
        c = TimeChain([f"{M}/{MOVIE}", f"{M}/{SUBTITLE}"])
        c.glue_list = False
        r = cleaner(c).delete_video_group("115网盘Plus", f"{M}/{MOVIE}", ROOT)
        self.assertTrue(r.ok, r)
        self.assertEqual(c.files, set())
        self.assertNotIn(M, c.dirs)

    def test_time_diff_but_fileid_diff_refused(self):
        c = TimeChain([f"{M}/{MOVIE}"])
        c.list_override[f"{M}/{MOVIE}"] = {"fileid": "some-other-file"}
        r = cleaner(c).delete_video_group("115网盘Plus", f"{M}/{MOVIE}", ROOT)
        self.assertFalse(r.ok, r)
        self.assertEqual(c.deleted, [])
        self.assertIn(f"{M}/{MOVIE}", c.files)

    def test_pickcode_diff_refused(self):
        c = TimeChain([f"{M}/{MOVIE}"])
        c.list_override[f"{M}/{MOVIE}"] = {"pickcode": "fake-other-pickcode"}
        r = cleaner(c).delete_video_group("115网盘Plus", f"{M}/{MOVIE}", ROOT)
        self.assertFalse(r.ok, r)
        self.assertEqual(c.deleted, [])

    def test_pickcode_missing_one_side_refused(self):
        # pickcode 不做缺失降级：一边缺失照旧拒绝
        c = TimeChain([f"{M}/{MOVIE}"])
        c.list_override[f"{M}/{MOVIE}"] = {"pickcode": None}
        r = cleaner(c).delete_video_group("115网盘Plus", f"{M}/{MOVIE}", ROOT)
        self.assertFalse(r.ok, r)
        self.assertEqual(c.deleted, [])

    def test_size_diff_refused(self):
        c = TimeChain([f"{M}/{MOVIE}"])
        c.list_override[f"{M}/{MOVIE}"] = {"size": 200}
        r = cleaner(c).delete_video_group("115网盘Plus", f"{M}/{MOVIE}", ROOT)
        self.assertFalse(r.ok, r)
        self.assertEqual(c.deleted, [])

    def test_execute_fileid_change_after_plan_refused(self):
        c = TimeChain([f"{M}/{MOVIE}"])
        cl = cleaner(c)
        plan = cl.plan("115网盘Plus", f"{M}/{MOVIE}", ROOT)
        self.assertTrue(plan.ok, plan)
        c.strict_override[f"{M}/{MOVIE}"] = {"fileid": "replaced-file"}
        r = cl.execute("115网盘Plus", plan)
        self.assertFalse(r.ok, r)
        self.assertEqual(c.deleted, [])
        self.assertIn(f"{M}/{MOVIE}", c.files)

    def test_execute_modify_time_only_change_not_refused(self):
        c = TimeChain([f"{M}/{MOVIE}"])
        cl = cleaner(c)
        plan = cl.plan("115网盘Plus", f"{M}/{MOVIE}", ROOT)
        self.assertTrue(plan.ok, plan)
        c.strict_time = MTIME + 3600  # 计划后仅 modify_time 变化
        r = cl.execute("115网盘Plus", plan)
        self.assertTrue(r.ok, r)
        self.assertTrue(r.video_deleted)
        self.assertEqual(c.files, set())

    def test_u115_equal_times_unaffected(self):
        # u115 两路同口径：全字段相等，行为不变
        c = TimeChain([f"{M}/{MOVIE}", f"{M}/{SUBTITLE}"], storage="u115")
        c.glue_list = False
        c.list_time = MTIME
        r = cleaner(c).delete_video_group("u115", f"{M}/{MOVIE}", ROOT)
        self.assertTrue(r.ok, r)
        self.assertEqual(c.files, set())
        self.assertNotIn(M, c.dirs)

    def test_dir_mode_season_delete_with_time_diff(self):
        # 目录级删除：目录 identity 本就无 modify_time，子树文件 ctime≠mtime
        show = f"{ROOT}/电视剧/Show (2020)"
        c = TimeChain(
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
