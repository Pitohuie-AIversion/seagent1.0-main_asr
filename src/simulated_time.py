"""
simulated_time.py — 模拟时间管理器（无线程版）
所有时间计算基于基准时间 + 实时偏移，无需后台线程。
"""
import os
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from typing import Optional


def get_business_timezone() -> ZoneInfo:
    """获取系统项目配置的业务时区。环境变量 SEAGENT_TIMEZONE 为空时默认为 Asia/Shanghai。

    配置非法时抛出 ValueError (Fail-Closed)。
    """
    tz_env = os.getenv("SEAGENT_TIMEZONE", "Asia/Shanghai")
    if not tz_env or not tz_env.strip():
        tz_str = "Asia/Shanghai"
    else:
        tz_str = tz_env.strip()
    try:
        return ZoneInfo(tz_str)
    except Exception as exc:
        raise ValueError(f"Invalid timezone configuration in SEAGENT_TIMEZONE: {tz_env!r}") from exc


class SimulatedTime:
    def __init__(self):
        self._lock = threading.Lock()          # 仍需导入 threading
        self._base_monotonic: Optional[float] = None
        self._simulated_start: Optional[datetime] = None

    def start(self):
        """初始化模拟时间（若未设置则使用系统时间）"""
        tz = ZoneInfo("Asia/Shanghai")
        with self._lock:
            if self._simulated_start is None:
                self._simulated_start = datetime.now(tz)
                self._base_monotonic = time.monotonic()

    def stop(self):
        """兼容接口，无实际作用"""
        pass

    def reset(self):
        """重置模拟时间，恢复使用系统真实时间"""
        with self._lock:
            self._simulated_start = None
            self._base_monotonic = None

    def set_current_time(self, dt: datetime):
        """设置模拟当前时间"""
        tz = ZoneInfo("Asia/Shanghai")
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz)
        else:
            dt = dt.astimezone(tz)
        with self._lock:
            self._simulated_start = dt
            self._base_monotonic = time.monotonic()

    def get_current_time(self) -> datetime:
        """获取当前模拟时间"""
        tz = ZoneInfo("Asia/Shanghai")
        with self._lock:
            if self._simulated_start is None or self._base_monotonic is None:
                return datetime.now(tz)
            elapsed = time.monotonic() - self._base_monotonic
            dt = self._simulated_start + timedelta(seconds=elapsed)
            return dt.astimezone(tz)

    def get_current_timestamp(self) -> float:
        return self.get_current_time().timestamp()

    def get_current_date(self) -> date:
        return self.get_current_time().date()


# 全局单例及快捷函数保持不变
_simulated_time = SimulatedTime()
_wall_clock = ContextVar("seagent_wall_clock", default=False)
_evaluation_time = ContextVar("seagent_evaluation_time", default=None)
_turn_reference_clock = ContextVar("seagent_turn_reference_clock", default=False)


def use_system_clock():
    return _wall_clock.set(True)


def reset_system_clock(token) -> None:
    _wall_clock.reset(token)


def uses_system_clock() -> bool:
    return _wall_clock.get()


@contextmanager
def system_clock_scope(enabled: bool):
    token = use_system_clock() if enabled else None
    try:
        yield
    finally:
        if token is not None:
            reset_system_clock(token)


@contextmanager
def evaluate_at(now: datetime):
    token = _evaluation_time.set(now)
    try:
        yield
    finally:
        _evaluation_time.reset(token)


@contextmanager
def evaluate_turn_at(now: datetime):
    """Freeze business turn reference time without freezing live telemetry chronology checks."""
    t_eval = _evaluation_time.set(now)
    t_ref = _turn_reference_clock.set(True)
    try:
        yield
    finally:
        _turn_reference_clock.reset(t_ref)
        _evaluation_time.reset(t_eval)


def get_simulated_time() -> SimulatedTime: return _simulated_time
def get_current_datetime() -> datetime:
    if (now := _evaluation_time.get()) is not None:
        return now
    if _wall_clock.get():
        return datetime.now(get_business_timezone())
    return _simulated_time.get_current_time()


def get_telemetry_clock() -> datetime:
    """Use the live clock during turn-pinned evaluation so background writes never appear in the future."""
    if _turn_reference_clock.get():
        if _wall_clock.get():
            return datetime.now(get_business_timezone())
        return _simulated_time.get_current_time()
    return get_current_datetime()


def get_current_timestamp() -> float: return get_current_datetime().timestamp()
def get_current_date() -> date: return get_current_datetime().date()
def get_business_datetime() -> datetime: return get_current_datetime().astimezone(get_business_timezone())
def get_business_date() -> date: return get_business_datetime().date()
