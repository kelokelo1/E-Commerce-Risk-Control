"""时间工具：内部统一 UTC，接口输出 ISO8601（带时区）。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

CST = timezone(timedelta(hours=8))


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def to_utc(dt: datetime) -> datetime:
    """把任意 datetime 归一化为带 UTC 时区的 datetime。"""
    if dt.tzinfo is None:
        # 无时区信息一律按 UTC 解释，避免静默偏移
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return to_utc(dt).isoformat()


def epoch_ms(dt: datetime) -> int:
    return int(to_utc(dt).timestamp() * 1000)


def epoch_seconds(dt: datetime) -> float:
    return to_utc(dt).timestamp()


def parse_window(window: str) -> timedelta:
    """解析 '1h' / '24h' / '30d' / '10m' / '7d' 形式的窗口。"""
    if not window or len(window) < 2:
        raise ValueError(f"非法窗口表达式: {window!r}")
    unit = window[-1].lower()
    try:
        value = int(window[:-1])
    except ValueError as exc:
        raise ValueError(f"非法窗口数值: {window!r}") from exc
    if value <= 0:
        raise ValueError(f"窗口必须为正数: {window!r}")
    if unit == "m":
        return timedelta(minutes=value)
    if unit == "h":
        return timedelta(hours=value)
    if unit == "d":
        return timedelta(days=value)
    raise ValueError(f"不支持的窗口单位: {window!r}")
