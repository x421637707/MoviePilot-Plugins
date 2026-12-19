"""
同步删除通知文案拼装（纯函数，translate 由调用方注入）

旧文案唯一的数字是整理记录数，强制删除分支恒为 0，真删与假成功
通知逐字相同。新文案第一行数字是网盘文件删除细分计数（只显示
非零类别），整理记录单独一行且为 0 时写清分支，失败/未确认的
标题与成功明确分开，计数行中性表述不搞笑化。
"""

from typing import Any, Callable, Iterable, List, Optional, Tuple

Translate = Callable[..., str]

_COUNT_KEYS = (
    ("media_files", "sync_del_count_media"),
    ("subtitles", "sync_del_count_subtitle"),
    ("leftovers", "sync_del_count_leftover"),
    ("dirs", "sync_del_count_dir"),
)


def aggregate_counts(outcomes: Iterable[Any]) -> dict:
    """聚合多次删除的细分计数"""
    totals = {field: 0 for field, _key in _COUNT_KEYS}
    for outcome in outcomes or []:
        for field in totals:
            totals[field] += int(getattr(outcome, field, 0) or 0)
    return totals


def build_sync_del_notification(
    translate: Translate,
    *,
    msg: str,
    outcomes: Iterable[Any],
    transfer_record_total: int,
    transfer_record_deleted: int,
    forced: bool,
    storage_name: Optional[str],
    storage_bound: bool,
    del_torrent_cnt: int = 0,
    stop_torrent_cnt: int = 0,
    torrent_error_cnt: int = 0,
    error_cnt: int = 0,
    warning_cnt: int = 0,
    unverified_paths: Optional[List[str]] = None,
    time_str: str = "",
) -> Tuple[str, str]:
    """
    拼装同步删除通知标题与正文

    :param translate: i18n.translate 兼容函数
    :param msg: 条目名行
    :param outcomes: 本次全部 DeleteOutcome
    :param transfer_record_total: 查到的整理记录数
    :param transfer_record_deleted: 实际删除的整理记录数
    :param forced: 是否走了按路径强制删除分支（无整理记录）
    :param storage_name: 绑定存储显示名，未绑定时不显示
    :param storage_bound: 是否绑定了命名存储
    :param del_torrent_cnt: 删除种子数
    :param stop_torrent_cnt: 暂停种子数
    :param torrent_error_cnt: 删种环节失败数（error_cnt 的子集）
    :param error_cnt: 全部失败项数
    :param warning_cnt: 未确认项数
    :param unverified_paths: 未确认路径列表
    :param time_str: 时间行内容（不含「时间」前缀）
    :return: (标题, 正文)
    """
    outcomes = list(outcomes or [])
    counts = aggregate_counts(outcomes)
    total_deleted = sum(counts.values())
    statuses = [str(getattr(o, "status", "") or "") for o in outcomes]

    if warning_cnt:
        title = translate("media_sync_del_unverified_title")
    elif error_cnt:
        title = translate("media_sync_del_failed_title")
    else:
        title = translate("media_sync_del_done_title")

    lines = [msg]

    if total_deleted > 0:
        detail = "、".join(
            translate(key, count=counts[field])
            for field, key in _COUNT_KEYS
            if counts[field] > 0
        )
        lines.append(translate("sync_del_files_deleted", detail=detail))
    elif (
        statuses
        and all(s == "already_absent" for s in statuses)
        and not error_cnt
        and not warning_cnt
    ):
        lines.append(translate("sync_del_already_absent"))

    if storage_bound and storage_name:
        lines.append(translate("sync_del_storage_name", name=storage_name))

    # 未确认时不夹整理记录行，避免「记录 0」继续误导
    if not warning_cnt:
        if transfer_record_total > 0:
            lines.append(
                translate(
                    "sync_del_record_deleted", count=transfer_record_deleted
                )
            )
        elif forced:
            lines.append(translate("sync_del_record_none_forced"))

    if del_torrent_cnt:
        lines.append(
            translate("sync_del_torrent_count", count=del_torrent_cnt)
        )
    if stop_torrent_cnt:
        lines.append(translate("sync_del_stop_count", count=stop_torrent_cnt))
    if torrent_error_cnt:
        # 「删种失败」只在真的是删种环节失败时出现
        lines.append(
            translate("sync_del_error_count", count=torrent_error_cnt)
        )
    generic_error_cnt = error_cnt - torrent_error_cnt
    if generic_error_cnt > 0:
        lines.append(
            translate("sync_del_failed_count", count=generic_error_cnt)
        )
    if warning_cnt:
        lines.append(
            translate("sync_del_unverified_count", count=warning_cnt)
        )
        lines.extend(unverified_paths or [])
        lines.append(translate("sync_del_unverified_hint"))

    if time_str:
        lines.append(f"时间 {time_str}")
    return title, "\n".join(lines)
