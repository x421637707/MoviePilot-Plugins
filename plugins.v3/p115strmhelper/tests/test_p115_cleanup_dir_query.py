"""
目录路径严格查询误判不存在的回归测试

真机形态（2027-01-01）：P115Disk 的 get_file_item_strict 不传 ensure_file，
p115client 的 get_id_to_path 在 ensure_file=None 时对不带尾斜杠的目录路径
先解析出目录 id 又按文件复查，最终抛 FileNotFoundError，提供方返回 None。
清理器因此看到「视频存在但父目录查询为空，状态矛盾，拒绝」，同步删除零写入。

修复：目录项优先由子项反查父目录（get_parent_item，提供方按目录语义解析），
反查不可用或为空时回落严格路径查询；两条路径都做同样的一致性校验。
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
_spec = importlib.util.spec_from_file_location("p115_cleanup_dir_query_under_test", _SRC)
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)

VIDEO = [".mkv", ".mp4", ".iso", ".strm"]
SUB = [".ass", ".srt"]
ROOT = "/01已归档媒体库"
S = f"{ROOT}/电视剧/综艺/UNSEEN通灵者之战 (2026) {{tmdbid=339920}}/Season 01"
EP = "UNSEEN通灵者之战 - S01E01 - 2160p - Netflix WEB-DL HDR10 - H.265.mkv"


class DirQueryBugChain:
    """内存存储：目录路径严格查询恒为空，get_parent_item 按目录语义反查"""

    def __init__(self, files=(), storage="115网盘Plus", with_parent_api=True):
        self.storage = storage
        self.files = set(files)
        self.dirs = {ROOT, "/01已归档媒体库/电视剧"}
        for f in self.files:
            for par in PurePosixPath(f).parents:
                if str(par) != "/":
                    self.dirs.add(str(par))
        self.deleted = []
        self.parent_calls = 0
        self.parent_override = None
        if with_parent_api:
            self.get_parent_item = self._get_parent_item

    def _item(self, p):
        if p in self.files:
            return SimpleNamespace(
                storage=self.storage,
                type="file",
                path=p,
                name=PurePosixPath(p).name,
                fileid=p,
                size=100,
                modify_time=1,
                pickcode=None,
            )
        if p in self.dirs:
            return SimpleNamespace(
                storage=self.storage,
                type="dir",
                path=p + "/",
                name=PurePosixPath(p).name,
                fileid=p,
                size=None,
                modify_time=None,
                pickcode=None,
            )
        return None

    def get_file_item_strict(self, storage, path):
        """复现缺陷：目录路径返回 None，文件路径正常"""
        if storage != self.storage:
            raise ValueError("Unexpected storage")
        item = self._item(str(path).rstrip("/"))
        if item is not None and item.type == "dir":
            return None
        return item

    def _get_parent_item(self, fileitem):
        self.parent_calls += 1
        if self.parent_override is not None:
            return self.parent_override
        parent = str(PurePosixPath(str(fileitem.path).rstrip("/")).parent)
        return self._item(parent)

    def list_files(self, item, recursion=False):
        d = str(item.path).rstrip("/")
        out = []
        for f in sorted(self.files):
            if str(PurePosixPath(f).parent) == d:
                out.append(self._item(f))
        for x in sorted(self.dirs):
            if x != d and str(PurePosixPath(x).parent) == d:
                out.append(self._item(x))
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


class DirPathQueryFallback(TestCase):
    def test_video_delete_works_when_dir_strict_query_is_empty(self):
        """父目录严格查询为空但能反查时，视频与空目录正常清理"""
        c = DirQueryBugChain([f"{S}/{EP}", f"{S}/UNSEEN通灵者之战 - S01E01 - 2160p - Netflix WEB-DL HDR10 - H.265.zh-CN.ass"])
        r = cleaner(c).delete_video_group("115网盘Plus", f"{S}/{EP}", ROOT)
        self.assertTrue(r.ok, r)
        self.assertTrue(r.video_deleted)
        self.assertEqual(r.subtitles_deleted, ["UNSEEN通灵者之战 - S01E01 - 2160p - Netflix WEB-DL HDR10 - H.265.zh-CN.ass"])
        self.assertEqual(c.files, set())
        self.assertIn(S, r.dirs_deleted)
        self.assertNotIn(ROOT, r.dirs_deleted)
        self.assertGreater(c.parent_calls, 0)

    def test_plan_dir_works_when_dir_strict_query_is_empty(self):
        """目录级删除不再因目录严格查询为空而误判「目录已不存在」"""
        c = DirQueryBugChain([f"{S}/{EP}"])
        plan = cleaner(c).plan_dir("115网盘Plus", S, ROOT)
        self.assertTrue(plan.ok, plan.reason)
        self.assertTrue(plan.present)
        self.assertEqual(plan.videos, 1)
        r = cleaner(c).execute_dir("115网盘Plus", plan)
        self.assertTrue(r.ok, r)
        self.assertEqual(c.files, set())
        self.assertIn(S, r.dirs_deleted)

    def test_missing_parent_still_refuses_without_parent_api(self):
        """提供方无反查能力时维持原有 fail-closed：拒绝删除且零写入"""
        c = DirQueryBugChain([f"{S}/{EP}"], with_parent_api=False)
        r = cleaner(c).delete_video_group("115网盘Plus", f"{S}/{EP}", ROOT)
        self.assertFalse(r.ok)
        self.assertEqual(c.deleted, [])
        self.assertEqual(r.reason, "视频存在但父目录查询为空，状态矛盾，拒绝")

    def test_mismatched_parent_item_is_rejected(self):
        """反查返回不匹配目录项时抛错，不误删"""
        c = DirQueryBugChain([f"{S}/{EP}"])
        c.parent_override = SimpleNamespace(
            storage="115网盘Plus",
            type="dir",
            path=f"{ROOT}/电视剧/综艺/别的剧 (2026) {{tmdbid=1}}/Season 01/",
            name="Season 01",
            fileid="other",
        )
        r = cleaner(c).delete_video_group("115网盘Plus", f"{S}/{EP}", ROOT)
        self.assertFalse(r.ok)
        self.assertEqual(c.deleted, [])
        self.assertIn("不匹配的目录项", r.reason)
