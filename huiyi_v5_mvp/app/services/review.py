"""遗忘曲线复习排程（固定间隔）。

间隔（天）：1 / 2 / 4 / 7 / 15 / 30。
记得 → 进阶一档（间隔变长）；忘了 → 回到第 0 档重来。
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional, Tuple

INTERVALS = [1, 2, 4, 7, 15, 30]


def _interval_days(stage: int) -> int:
    return INTERVALS[min(max(stage, 0), len(INTERVALS) - 1)]


def first_due(base: Optional[datetime] = None) -> datetime:
    """新知识点首次复习时间 = 基准 + 第 0 档间隔。"""
    base = base or datetime.utcnow()
    return base + timedelta(days=INTERVALS[0])


def advance(stage: int, remembered: bool, now: Optional[datetime] = None) -> Tuple[int, datetime]:
    """返回 (新档位, 下次复习时间)。"""
    now = now or datetime.utcnow()
    new_stage = stage + 1 if remembered else 0
    return new_stage, now + timedelta(days=_interval_days(new_stage))
