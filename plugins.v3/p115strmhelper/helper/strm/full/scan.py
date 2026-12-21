from itertools import batched
from typing import Any, Callable, Dict, Iterator, List, Set, Tuple


# 缺失目录占位节点名前缀：重启迭代时预置到 id_to_dirnode，
# 使 p115client 能为受影响文件拼出带占位段的路径，随后按占位段过滤跳过。
_PLACEHOLDER_PREFIX = "__p115_missing_dir_"
_PLACEHOLDER_SUFFIX = "__"
# 单次扫描最多跳过的缺失目录数，超过则判定目录树大面积损坏并停止
_MAX_MISSING_DIRECTORIES = 32


def _placeholder_name(directory_id: int) -> str:
    return f"{_PLACEHOLDER_PREFIX}{directory_id}{_PLACEHOLDER_SUFFIX}"


def _is_missing_directory(error: Exception) -> bool:
    if (
        not isinstance(error, KeyError)
        or len(error.args) != 1
        or not str(error.args[0]).isdigit()
    ):
        return False
    traceback = error.__traceback__
    while traceback is not None:
        frame = traceback.tb_frame
        module_name = frame.f_globals.get("__name__")
        if module_name == "p115client.tool.iterdir" and frame.f_code.co_name in (
            "get_ancestors",
            "get_path",
        ):
            return True
        traceback = traceback.tb_next
    return False


class DirectoryScanError(RuntimeError):
    """
    目录扫描无法继续，携带可直接展示的错误说明
    """


class FullScanIterator:
    """
    分批扫描网盘文件，目录节点缺失时跳过受影响文件并继续扫描其余部分

    p115client 的迭代器在祖先链缺节点时抛 KeyError 且生成器随之结束，
    无法原地续扫。因此记录缺失目录 ID 后重启迭代：重启时把缺失 ID
    以占位节点预置进 id_to_dirnode，受影响文件会带占位路径产出，
    在此过滤跳过并计数；已交付文件按 ID 去重，不会重复处理。
    不再做旧版「清缓存整批重试一次」——同一缺失节点重试必然再失败，
    只会重复覆盖已生成文件。

    Attributes:
        retried: 是否因缺失目录重启过迭代（兼容旧调用方）
        missing_directory_ids: 本次扫描跳过的缺失目录 ID（按发现顺序）
        skipped_count: 因缺失目录被跳过的文件数（按文件 ID 去重）
        incomplete: 是否存在跳过，扫描结果不完整、禁止失效清理
    """

    def __init__(
        self,
        client: Any,
        iter_func: Callable[..., Iterator[Dict[str, Any]]],
        iter_kwargs: Dict[str, Any],
        batch_size: int,
        path: str,
        warn: Callable[[str], None],
    ) -> None:
        """
        保存扫描参数与用户提示回调
        """
        self._client = client
        self._iter_func = iter_func
        self._kwargs = dict(iter_kwargs)
        self._batch_size = batch_size
        self._path = path
        self._warn = warn
        self.retried = False
        self.missing_directory_ids: List[int] = []
        self.skipped_count = 0

    @property
    def incomplete(self) -> bool:
        return bool(self.missing_directory_ids)

    def _is_affected(self, item: Dict[str, Any]) -> bool:
        """
        文件路径或祖先链含缺失目录占位段时判定为受影响文件
        """
        if not self.missing_directory_ids:
            return False
        path = str(item.get("path") or "")
        if _PLACEHOLDER_PREFIX in path:
            return True
        for ancestor in item.get("ancestors") or ():
            if isinstance(ancestor, dict) and str(
                ancestor.get("name") or ""
            ).startswith(_PLACEHOLDER_PREFIX):
                return True
        return False

    def __iter__(self) -> Iterator[Tuple[Dict[str, Any], ...]]:
        """
        交付完整读取的批次；缺失目录下的文件跳过计数，其余继续交付

        :raises DirectoryScanError: 缺失目录过多或同一目录占位后仍失败
        :raises Exception: 非缺失目录类错误原样抛出

        :yields Tuple: 待处理的文件批次
        """
        delivered: Set[str] = set()
        skipped: Set[str] = set()
        placeholders: Dict[int, Tuple[str, int]] = {}
        while True:
            # 每轮使用新的任务缓存并预置占位节点，避免共享缓存污染
            kwargs = dict(self._kwargs, id_to_dirnode=dict(placeholders))
            source = None
            try:
                source = iter(self._iter_func(self._client, **kwargs))
                for batch in batched(source, self._batch_size):
                    pending = []
                    for item in batch:
                        file_id = str(item["id"])
                        if file_id in delivered or file_id in skipped:
                            continue
                        if self._is_affected(item):
                            skipped.add(file_id)
                            self.skipped_count = len(skipped)
                            continue
                        pending.append(item)
                        delivered.add(file_id)
                    if pending:
                        yield tuple(pending)
                return
            except Exception as error:
                if not _is_missing_directory(error):
                    raise
                directory_id = int(error.args[0])
                if directory_id in placeholders:
                    raise DirectoryScanError(
                        f"网盘目录“{self._path}”缺失目录 ID {directory_id} "
                        "占位跳过后仍扫描失败，本次扫描已停止，"
                        "已提交的文件仍会完成处理。本次不会清理该目录的失效文件"
                    ) from error
                if len(placeholders) >= _MAX_MISSING_DIRECTORIES:
                    raise DirectoryScanError(
                        f"网盘目录“{self._path}”缺失目录已达 "
                        f"{_MAX_MISSING_DIRECTORIES} 个（最新 ID {directory_id}），"
                        "目录树可能大面积损坏，本次扫描已停止，"
                        "已提交的文件仍会完成处理。本次不会清理该目录的失效文件"
                    ) from error
                placeholders[directory_id] = (_placeholder_name(directory_id), 0)
                self.missing_directory_ids.append(directory_id)
                self.retried = True
                self._warn(
                    f"【全量STRM生成】网盘目录“{self._path}”的目录信息不完整"
                    f"（缺失目录 ID：{directory_id}），将跳过该目录下的文件"
                    "并继续扫描其余部分，本次扫描标记未完成且不清理失效文件"
                )
            finally:
                close = getattr(source, "close", None)
                if close is not None:
                    close()
