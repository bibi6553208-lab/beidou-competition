"""为航迹监管提供定时日志回放和 Windows 串口 NMEA 输入。"""

from contextlib import contextmanager
import ctypes as ct
from ctypes import wintypes as win
from dataclasses import dataclass
from pathlib import Path
import re
import sys
from threading import Event
from time import monotonic

from .nmea import NmeaParser, read_nmea


@dataclass(frozen=True)
class InputUpdate:
    row: tuple | None
    bad_checksum: int
    malformed: int
    late: int = 0


def replay_updates(path: Path, speed: float, stop: Event):
    """按日志时间差回放，停止信号可立即中断等待。"""
    data = read_nmea(path)
    first = data.rows[0][0]
    start = monotonic()
    for row in data.rows:
        if stop.wait(max(0.0, start + (row[0] - first) / speed - monotonic())):
            return
        yield InputUpdate(row, data.bad_checksum, data.malformed)


def decode_serial_updates(read_chunk, stop: Event):
    """从串口字节块组帧，保留跨读取边界的报文。"""
    parser = NmeaParser()
    pending = bytearray()
    last_diagnostics = (0, 0, 0)
    while not stop.is_set():
        chunk = read_chunk()
        pending.extend(chunk)
        while (end := pending.find(b"\n")) >= 0:
            line = bytes(pending[:end]).decode("ascii", errors="replace")
            del pending[:end + 1]
            parser.feed(line)
            for row in parser.drain():
                last_diagnostics = (parser.bad_checksum, parser.malformed, parser.late)
                yield InputUpdate(row, *last_diagnostics)
        diagnostics = (parser.bad_checksum, parser.malformed, parser.late)
        if diagnostics != last_diagnostics:
            last_diagnostics = diagnostics
            yield InputUpdate(None, *diagnostics)
        # 有噪声时重新同步报文头，避免无分隔符的字节持续占用内存。
        if len(pending) > 4096:
            start = pending.rfind(b"$")
            if start < 0 or len(pending) - start > 4096:
                pending.clear()
            else:
                del pending[:start]
    for row in parser.drain(final=True):
        yield InputUpdate(row, parser.bad_checksum, parser.malformed, parser.late)


class _DCB(ct.Structure):
    _fields_ = [
        ("length", win.DWORD), ("baud_rate", win.DWORD), ("flags", win.DWORD),
        ("reserved", win.WORD), ("xon_limit", win.WORD), ("xoff_limit", win.WORD),
        ("byte_size", win.BYTE), ("parity", win.BYTE), ("stop_bits", win.BYTE),
        ("xon", ct.c_char), ("xoff", ct.c_char), ("error", ct.c_char),
        ("eof", ct.c_char), ("event", ct.c_char), ("reserved1", win.WORD),
    ]


class _Timeouts(ct.Structure):
    _fields_ = [
        ("read_interval", win.DWORD), ("read_multiplier", win.DWORD),
        ("read_constant", win.DWORD), ("write_multiplier", win.DWORD),
        ("write_constant", win.DWORD),
    ]


def _win32_serial_api():
    api = ct.WinDLL("kernel32", use_last_error=True)
    api.CreateFileW.argtypes = [win.LPCWSTR, win.DWORD, win.DWORD, ct.c_void_p,
                                win.DWORD, win.DWORD, win.HANDLE]
    api.CreateFileW.restype = win.HANDLE
    api.GetCommState.argtypes = [win.HANDLE, ct.POINTER(_DCB)]
    api.SetCommState.argtypes = [win.HANDLE, ct.POINTER(_DCB)]
    api.SetCommTimeouts.argtypes = [win.HANDLE, ct.POINTER(_Timeouts)]
    api.ReadFile.argtypes = [win.HANDLE, ct.c_void_p, win.DWORD,
                            ct.POINTER(win.DWORD), ct.c_void_p]
    api.CloseHandle.argtypes = [win.HANDLE]
    for name in ("GetCommState", "SetCommState", "SetCommTimeouts", "ReadFile", "CloseHandle"):
        getattr(api, name).restype = win.BOOL
    return api


@contextmanager
def _open_serial(port: str, baudrate: int):
    """配置 8N1 串口，提供可定期检查停止信号的读取操作。"""
    port = port.strip().upper()
    if not re.fullmatch(r"COM[1-9][0-9]*", port):
        raise ValueError("请填写 Windows 串口名，例如 COM3。")
    if not 0 < baudrate <= 0xFFFFFFFF:
        raise ValueError("波特率须为正整数。")
    if sys.platform != "win32":
        raise OSError("串口接入使用 Windows COM 端口。")
    api = _win32_serial_api()
    generic_read_write = 0x80000000 | 0x40000000
    open_existing = 3
    handle = api.CreateFileW("\\\\.\\" + port, generic_read_write, 0, None, open_existing, 0, None)
    if handle in (None, ct.c_void_p(-1).value):
        raise ct.WinError(ct.get_last_error())
    try:
        dcb = _DCB(length=ct.sizeof(_DCB))
        if not api.GetCommState(handle, ct.byref(dcb)):
            raise ct.WinError(ct.get_last_error())
        dcb.baud_rate, dcb.byte_size, dcb.parity, dcb.stop_bits = baudrate, 8, 0, 0
        binary_data, enable_dtr, enable_rts = 1, 1 << 4, 1 << 12
        dcb.flags = binary_data | enable_dtr | enable_rts
        if not api.SetCommState(handle, ct.byref(dcb)):
            raise ct.WinError(ct.get_last_error())
        # 已缓存的数据直接返回，无数据时最多等待 100 毫秒。
        timeouts = _Timeouts(0xFFFFFFFF, 0xFFFFFFFF, 100, 0, 0)
        if not api.SetCommTimeouts(handle, ct.byref(timeouts)):
            raise ct.WinError(ct.get_last_error())
        buffer = ct.create_string_buffer(4096)
        count = win.DWORD()

        def read_chunk():
            if not api.ReadFile(handle, buffer, ct.sizeof(buffer), ct.byref(count), None):
                raise ct.WinError(ct.get_last_error())
            return buffer.raw[:count.value]

        yield read_chunk
    finally:
        api.CloseHandle(handle)


def serial_updates(port: str, baudrate: int, stop: Event):
    """持续接收串口报文，并在停止或故障时释放端口。"""
    with _open_serial(port, baudrate) as read_chunk:
        yield from decode_serial_updates(read_chunk, stop)
