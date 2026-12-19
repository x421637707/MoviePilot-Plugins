from datetime import datetime, timedelta
from typing import Optional

from pytz import timezone as pytz_timezone

from app.sdk.logging import logger
from app.sdk.config import settings

from ...core.config import configer
from ..checkin_window import next_run_decision, random_epoch_for_date

_KEY_NEXT_RUN = "hdhive_checkin_next_run_ts"
_KEY_LAST_DONE = "hdhive_checkin_last_done_date"
_KEY_LAST_ATTEMPT = "hdhive_checkin_last_attempt_date"


def _tz():
    return pytz_timezone(settings.TZ)


def _should_schedule() -> bool:
    if not configer.enabled:
        return False
    user = (configer.hdhive_checkin_username or "").strip()
    pwd = (configer.hdhive_checkin_password or "").strip()
    if not user or not pwd:
        return False
    if (
        not configer.hdhive_checkin_daily_enabled
        and not configer.hdhive_checkin_gamble_enabled
    ):
        return False
    return True


def hdhive_checkin_scheduler_tick() -> None:
    """
    由 cron（如每 5 分钟）调用：维护 next_run 并在到期时执行签到

    每次 tick 先校验已排时刻是否仍落在当前窗口内：改窗口后遗留的
    旧排期会被重排（窗口未到）或立即补签（窗口已开始/已过），
    不再静默跳过整窗。
    """
    if not _should_schedule():
        return

    tz = _tz()
    now = datetime.now(tz=tz)
    today_str = now.strftime("%Y-%m-%d")
    range_str = configer.hdhive_checkin_time_range

    last_done = configer.get_plugin_data(_KEY_LAST_DONE)
    if isinstance(last_done, str):
        last_done = last_done.strip()
    else:
        last_done = None

    raw_next = configer.get_plugin_data(_KEY_NEXT_RUN)
    next_ts: Optional[float]
    try:
        if raw_next is None:
            next_ts = None
        elif isinstance(raw_next, (int, float)):
            next_ts = float(raw_next)
        else:
            next_ts = float(str(raw_next).strip())
    except (TypeError, ValueError):
        next_ts = None

    last_attempt = configer.get_plugin_data(_KEY_LAST_ATTEMPT)
    if isinstance(last_attempt, str):
        last_attempt = last_attempt.strip()
    else:
        last_attempt = None

    action, epoch = next_run_decision(
        now,
        tz,
        range_str,
        next_ts,
        last_done == today_str,
        attempted_today=last_attempt == today_str,
    )
    if action == "keep":
        return
    if action == "reschedule":
        configer.save_plugin_data(_KEY_NEXT_RUN, epoch)
        logger.info(
            "【RE0 签到】排期不在当前窗口 %s 内，已重排下次执行时间戳 %s",
            range_str,
            epoch,
        )
        return

    # 执行前先记 attempt：失败后决策靠它识别「今日已尝试」，
    # 只 keep/reschedule 到明日，不再每个 tick 重跑整轮刷通知
    configer.save_plugin_data(_KEY_LAST_ATTEMPT, today_str)

    from .job import run_hdhive_checkin_once

    ok, _detail = run_hdhive_checkin_once(manual=False, send_notify=True)
    tomorrow_d = (now + timedelta(days=1)).date()
    if ok:
        configer.save_plugin_data(_KEY_LAST_DONE, today_str)
    # 失败也直接排明日窗口，不再清成 None；配合 last_attempt，
    # 后续 tick 决策为 keep 等明日到点，不会每 5 分钟重试刷通知
    configer.save_plugin_data(
        _KEY_NEXT_RUN,
        random_epoch_for_date(range_str, tomorrow_d, tz),
    )
