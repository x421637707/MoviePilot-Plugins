"""
签到随机窗口与排期校验的纯逻辑（115 / RE0 两个 scheduler 共用）

背景：旧 tick 只在签到完成后重排 next_run，从不校验已排时刻是否还落在
当前窗口内。用户把窗口从 10:00 档改到 05:00 档后，旧排期 10:00:29
仍被当作有效，05:00 窗口内每次 tick 都因未到点静默返回，整窗被跳过。

本模块只做纯判定，不依赖宿主：窗口解析（含跨午夜）、窗口内随机时刻、
以及「已排时刻是否仍有效」的决策。决策三态：

- keep：排期仍在目标窗口内（或今日已签且排期在明日窗口内），等到点
- reschedule：排期失效且目标窗口尚未开始，重排到目标窗口内随机时刻
- execute：已到点，或排期失效且窗口已开始/已过，立即执行（补签不断签）

3.1.6 修复失败后无限重试：scheduler 失败后把 next_run 排到明日窗口，
但旧决策在「今日未签」时不看 next 是否已排明日，窗口已过一律
execute，每个 tick 都重跑整轮并重复发失败通知。区分靠两层：
(1) scheduler 执行前写 last_attempt_date，今日已尝试且未签时只
keep/reschedule 到明日，绝不再 execute；(2) 存量状态无 attempt 记录
（如升级前刚失败、next 已排明日）时，今日窗口已开始/已过且 next
落在明日窗口内也 keep，部署后立即止血。改窗口遗留的旧排期是今日
时刻，不会被 (2) 误伤，仍按原逻辑补签。
"""

from datetime import date, datetime, timedelta
from random import uniform
from re import fullmatch as re_fullmatch
from typing import Optional, Tuple

_DEFAULT_RANGE = "06:00-09:00"
_RANGE_RE = r"([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]):([0-5]\d)"


def parse_window_for_date(
    range_str: Optional[str], d: date, tz
) -> Tuple[datetime, datetime]:
    """
    将配置的 HH:MM-HH:MM 转为以 d 为起始日的窗口起止时间

    结束早于开始视为跨午夜，结束时刻落在 d+1 日（如 23:00-01:00）。
    格式非法时回落默认窗口 06:00-09:00。
    """
    s = (range_str or _DEFAULT_RANGE).strip()
    m = re_fullmatch(_RANGE_RE, s)
    if not m:
        h1, m1, h2, m2 = 6, 0, 9, 0
    else:
        h1, m1, h2, m2 = (
            int(m.group(1)),
            int(m.group(2)),
            int(m.group(3)),
            int(m.group(4)),
        )
    start = tz.localize(datetime(d.year, d.month, d.day, h1, m1, 0))
    end = tz.localize(datetime(d.year, d.month, d.day, h2, m2, 0))
    if end < start:
        end = end + timedelta(days=1)
    return start, end


def random_epoch_for_date(range_str: Optional[str], d: date, tz) -> float:
    """
    在以 d 为起始日的窗口内均匀随机一个时刻（epoch 秒）
    """
    ws, we = parse_window_for_date(range_str, d, tz)
    return uniform(ws.timestamp(), we.timestamp())


def _in_window(next_ts: Optional[float], ws: datetime, we: datetime) -> bool:
    return next_ts is not None and ws.timestamp() <= next_ts <= we.timestamp()


def next_run_decision(
    now: datetime,
    tz,
    range_str: Optional[str],
    next_ts: Optional[float],
    done_today: bool,
    attempted_today: bool = False,
) -> Tuple[str, Optional[float]]:
    """
    校验已排时刻是否仍落在当前窗口内，给出 tick 的下一步动作

    :param now: 当前时刻（带 tz）
    :param tz: 本地时区
    :param range_str: 配置窗口 HH:MM-HH:MM
    :param next_ts: 已排执行时刻 epoch，None 表示无排期
    :param done_today: 今日是否已签到成功（last_done == 今日）
    :param attempted_today: 今日是否已尝试执行过（last_attempt == 今日）；
        已尝试未签说明刚失败并已排明日，绝不再 execute，否则每个
        tick 都重跑整轮并重复发失败通知（3.1.5 回归）
    :return: (action, epoch)；action 为 keep / reschedule / execute，
        reschedule 时 epoch 为新排时刻，其余为 None
    """
    today = now.date()
    ws, we = parse_window_for_date(range_str, today, tz)
    now_ts = now.timestamp()
    tomorrow = today + timedelta(days=1)
    ws_t, we_t = parse_window_for_date(range_str, tomorrow, tz)

    if done_today:
        # 今日已签：排期必须落在明日窗口内，否则重排明日，防重复签
        if _in_window(next_ts, ws_t, we_t):
            return "keep", None
        return "reschedule", uniform(ws_t.timestamp(), we_t.timestamp())

    if attempted_today:
        # 今日已尝试且未签（失败）：next 在明日窗口内就等到点，
        # 排期缺失/失效（改窗口清 next 等）重排明日，今天不再执行。
        # 跨午夜尾段失败时 scheduler 排的是「明日起始日」窗口，
        # 同样落在 ws_t/we_t 内，keep 成立。
        if _in_window(next_ts, ws_t, we_t):
            return "keep", None
        return "reschedule", uniform(ws_t.timestamp(), we_t.timestamp())

    if now >= ws and _in_window(next_ts, ws_t, we_t):
        # 存量状态兜底：无 attempt 记录（升级前刚失败）但 next 已排
        # 明日窗口、今日窗口已开始/已过——按已排明日处理，keep 止血。
        # 改窗口遗留旧排期是今日时刻，不在此列，仍走下方补签。
        # 窗口尚未开始（now < ws，含跨午夜尾段）不走此分支，保留
        # 尾段内旧排期立即补签的既有语义。
        return "keep", None

    if now < ws:
        # 今日窗口尚未开始；先看是否正处在昨日跨午夜窗口的尾段
        ws_y, we_y = parse_window_for_date(
            range_str, today - timedelta(days=1), tz
        )
        if ws_y <= now <= we_y:
            # 排期在尾段剩余时间内或今晚窗口内都有效，不提前打扰
            if next_ts is not None and (
                now_ts < next_ts <= we_y.timestamp()
                or _in_window(next_ts, ws, we)
            ):
                return "keep", None
            # 已到点、无排期或排期落在窗口外：尾段内立即签，计入今日
            return "execute", None
        if _in_window(next_ts, ws, we):
            return "keep", None
        # 旧排期落在窗口外（如改窗口前的旧时刻）：重排今日窗口内
        return "reschedule", uniform(ws.timestamp(), we.timestamp())

    if now <= we:
        # 窗口内：排期在剩余窗口内才等，其余（已到点/无排期/窗口外
        # 旧排期）立即执行，不让旧排期把整窗拖过去
        if next_ts is not None and now_ts < next_ts <= we.timestamp():
            return "keep", None
        return "execute", None

    # 窗口已过、今日未签且未尝试：立即补签。已到点的旧排期本就该
    # 执行，排在今日更晚的失效排期也不再等，避免拖到窗口外才签。
    # （next 已排明日窗口的情形已在上方 keep，不会走到这里。）
    return "execute", None
