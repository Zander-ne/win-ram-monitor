"""Zero-dependency Windows floating RAM, CPU, and network monitor.

Designed for 7x24 Windows desktops and lab PCs (with a configurable 90%
high-memory threshold line). Uses only Python 3.10+ standard library and
native Windows APIs via ``ctypes`` (no pip packages required).

Features:
- Obsidian dark floating bar with 3 adaptive stretch morphologies:
  slim bar / standard capsule / large card with 60s RAM trend sparkline
- Free edge/corner resizing, magnetic edge snapping across multi-monitor setups
- Adjustable transparency via right-click menu or Ctrl + MouseWheel
- Clickable mode toggle (RAM <-> CPU + real-time network speed)
- Hover detail card with physical/commit RAM, CPU, network, and Top 3 process bars
- Dynamic DPI-aware Win32 GDI system tray icon with 85% auto-popup & alert log

Run normally with ``pythonw.exe ram_monitor.pyw``, or run offline/live checks
with ``python ram_monitor.pyw --selftest``.
"""

from __future__ import annotations

from collections import deque
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from typing import Callable


# ---------------------------------------------------------------------------
# Constants & Configuration Defaults
# ---------------------------------------------------------------------------

APP_NAME = "WinRamMonitor"
MUTEX_NAME = "Local\\WinRamMonitorSingleInstanceMutex"
STARTUP_VBS_NAME = "WinRamMonitor.vbs"

WARN_THRESHOLD_PCT = 75.0
CRITICAL_THRESHOLD_PCT = 85.0
STOP_LINE_PCT = 90.0

POLL_INTERVAL_MS = 1500
HISTORY_MAX_POINTS = 40  # ~60s at 1.5s interval
TOP_PROC_REFRESH_SEC = 2.5
ALERT_LOG_COOLDOWN_SEC = 30.0
ALERT_LOG_MAX_BYTES = 1024 * 1024  # 1 MB simple rotation guard

EDGE_SNAP_PX = 14
RESIZE_BORDER_BASE_PX = 6
RESIZE_CORNER_BASE_PX = 14
MIN_ALPHA = 0.25
MAX_ALPHA = 1.0
DEFAULT_ALPHA = 0.94

MIN_LOGICAL_W = 210
MAX_LOGICAL_W = 540
MIN_LOGICAL_H = 34
MAX_LOGICAL_H = 260
DEFAULT_LOGICAL_W = 296
DEFAULT_LOGICAL_H = 74

MODE_RAM = "ram"
MODE_CPU_NET = "cpu_net"

MORPH_SLIM = "slim"
MORPH_STANDARD = "standard"
MORPH_CARD = "card"

# Win32 constants
ERROR_ALREADY_EXISTS = 183
GA_ROOT = 2
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWCP_ROUND = 2
SPI_GETWORKAREA = 48
MONITOR_DEFAULTTONEAREST = 2

SM_CXSMICON = 49
SM_CYSMICON = 50
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004

WM_DESTROY = 0x0002
WM_COMMAND = 0x0111
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205
WM_USER = 0x0400
WM_TRAYICON = WM_USER + 1

MF_STRING = 0x00000000
MF_CHECKED = 0x00000008
MF_POPUP = 0x00000010
MF_SEPARATOR = 0x00000800
TPM_RIGHTBUTTON = 0x0002

TH32CS_SNAPPROCESS = 0x00000002
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

IF_TYPE_SOFTWARE_LOOPBACK = 24
IF_TYPE_TUNNEL = 131
IF_OPER_STATUS_UP = 1
FLAG_HARDWARE_INTERFACE = 0x01
FLAG_FILTER_INTERFACE = 0x02

IDM_TOGGLE_MODE = 1001
IDM_TOGGLE_VISIBLE = 1002
IDM_TOGGLE_TOPMOST = 1003
IDM_TOGGLE_AUTOSTART = 1004
IDM_OPEN_TASKMGR = 1005
IDM_RESET_SIZE = 1006
IDM_EXIT = 1007
IDM_ALPHA_BASE = 1100
ALPHA_PRESETS = (100, 90, 75, 60, 45)

LRESULT = ctypes.c_ssize_t


# ---------------------------------------------------------------------------
# Win32 Structures & API Bindings
# ---------------------------------------------------------------------------

class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", wintypes.DWORD),
        ("dwMemoryLoad", wintypes.DWORD),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


class FILETIME(ctypes.Structure):
    _fields_ = [
        ("dwLowDateTime", wintypes.DWORD),
        ("dwHighDateTime", wintypes.DWORD),
    ]


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


class MIB_IF_ROW2(ctypes.Structure):
    _fields_ = [
        ("InterfaceLuid", ctypes.c_ulonglong),
        ("InterfaceIndex", wintypes.ULONG),
        ("InterfaceGuid", GUID),
        ("Alias", wintypes.WCHAR * 257),
        ("Description", wintypes.WCHAR * 257),
        ("PhysicalAddressLength", wintypes.ULONG),
        ("PhysicalAddress", ctypes.c_ubyte * 32),
        ("PermanentPhysicalAddress", ctypes.c_ubyte * 32),
        ("Mtu", wintypes.ULONG),
        ("Type", wintypes.ULONG),
        ("TunnelType", ctypes.c_int),
        ("MediaType", ctypes.c_int),
        ("PhysicalMediumType", ctypes.c_int),
        ("AccessType", ctypes.c_int),
        ("DirectionType", ctypes.c_int),
        ("InterfaceAndOperStatusFlags", ctypes.c_ubyte),
        ("OperStatus", ctypes.c_int),
        ("AdminStatus", ctypes.c_int),
        ("MediaConnectState", ctypes.c_int),
        ("NetworkGuid", GUID),
        ("ConnectionType", ctypes.c_int),
        ("TransmitLinkSpeed", ctypes.c_ulonglong),
        ("ReceiveLinkSpeed", ctypes.c_ulonglong),
        ("InOctets", ctypes.c_ulonglong),
        ("InUcastPkts", ctypes.c_ulonglong),
        ("InNUcastPkts", ctypes.c_ulonglong),
        ("InDiscards", ctypes.c_ulonglong),
        ("InErrors", ctypes.c_ulonglong),
        ("InUnknownProtos", ctypes.c_ulonglong),
        ("InUcastOctets", ctypes.c_ulonglong),
        ("InMulticastOctets", ctypes.c_ulonglong),
        ("InBroadcastOctets", ctypes.c_ulonglong),
        ("OutOctets", ctypes.c_ulonglong),
        ("OutUcastPkts", ctypes.c_ulonglong),
        ("OutNUcastPkts", ctypes.c_ulonglong),
        ("OutDiscards", ctypes.c_ulonglong),
        ("OutErrors", ctypes.c_ulonglong),
        ("OutUcastOctets", ctypes.c_ulonglong),
        ("OutMulticastOctets", ctypes.c_ulonglong),
        ("OutBroadcastOctets", ctypes.c_ulonglong),
        ("OutQLen", ctypes.c_ulonglong),
    ]


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


class ICONINFO(ctypes.Structure):
    _fields_ = [
        ("fIcon", wintypes.BOOL),
        ("xHotspot", wintypes.DWORD),
        ("yHotspot", wintypes.DWORD),
        ("hbmMask", wintypes.HBITMAP),
        ("hbmColor", wintypes.HBITMAP),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", wintypes.HICON),
    ]


WNDPROC = ctypes.WINFUNCTYPE(
    LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


def _setup_win32_prototypes() -> None:
    """Configures critical 64-bit safe argtypes and restypes once."""
    k32 = ctypes.windll.kernel32
    u32 = ctypes.windll.user32
    s32 = ctypes.windll.shell32
    iphlp = ctypes.windll.iphlpapi

    k32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    k32.CreateMutexW.restype = wintypes.HANDLE
    k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    k32.GetModuleHandleW.restype = wintypes.HMODULE
    k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL

    u32.DefWindowProcW.argtypes = [
        wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
    ]
    u32.DefWindowProcW.restype = LRESULT
    u32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    ]
    u32.CreateWindowExW.restype = wintypes.HWND
    u32.DestroyWindow.argtypes = [wintypes.HWND]
    u32.DestroyWindow.restype = wintypes.BOOL
    u32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    u32.GetAncestor.restype = wintypes.HWND
    u32.DestroyIcon.argtypes = [wintypes.HICON]
    u32.DestroyIcon.restype = wintypes.BOOL
    u32.CreateIconIndirect.argtypes = [ctypes.POINTER(ICONINFO)]
    u32.CreateIconIndirect.restype = wintypes.HICON
    u32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
    u32.RegisterWindowMessageW.restype = wintypes.UINT
    u32.PostMessageW.argtypes = [
        wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
    ]
    u32.PostMessageW.restype = wintypes.BOOL
    u32.SetForegroundWindow.argtypes = [wintypes.HWND]
    u32.SetForegroundWindow.restype = wintypes.BOOL
    u32.TrackPopupMenu.argtypes = [
        wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, wintypes.HWND, wintypes.LPVOID,
    ]
    u32.TrackPopupMenu.restype = wintypes.BOOL
    u32.MonitorFromRect.argtypes = [ctypes.POINTER(wintypes.RECT), wintypes.DWORD]
    u32.MonitorFromRect.restype = wintypes.HMONITOR
    u32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)]
    u32.GetMonitorInfoW.restype = wintypes.BOOL

    s32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    s32.Shell_NotifyIconW.restype = wintypes.BOOL

    iphlp.GetIfTable2.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
    iphlp.GetIfTable2.restype = wintypes.ULONG
    iphlp.FreeMibTable.argtypes = [ctypes.c_void_p]
    iphlp.FreeMibTable.restype = None


if os.name == "nt":
    _setup_win32_prototypes()


# ---------------------------------------------------------------------------
# Pure Helpers (Layout, Formatting, Geometry, Telemetry Math)
# ---------------------------------------------------------------------------

def format_rate(bytes_per_sec: float) -> str:
    """Formats a byte/sec rate compactly (e.g. ``120K`` or ``8.4M``)."""
    bps = max(0.0, float(bytes_per_sec))
    if bps < 1024:
        return f"{int(bps)}B"
    kbps = bps / 1024.0
    if kbps < 1000.0:
        return f"{kbps:.0f}K" if kbps >= 10 else f"{kbps:.1f}K"
    mbps = kbps / 1024.0
    if mbps < 1000.0:
        return f"{mbps:.1f}M" if mbps < 100 else f"{mbps:.0f}M"
    gbps = mbps / 1024.0
    return f"{gbps:.2f}G"


def format_gb(byte_count: int) -> str:
    """Formats bytes as GB with one decimal place."""
    return f"{max(0, byte_count) / (1024 ** 3):.1f}"


def classify_memory_level(percent: float) -> str:
    """Returns ``normal``, ``warn``, or ``critical`` based on thresholds."""
    if percent >= CRITICAL_THRESHOLD_PCT:
        return "critical"
    if percent >= WARN_THRESHOLD_PCT:
        return "warn"
    return "normal"


def clamp_alpha(alpha: float) -> float:
    """Clamps window opacity within [MIN_ALPHA, MAX_ALPHA]."""
    return round(min(MAX_ALPHA, max(MIN_ALPHA, float(alpha))), 2)


def choose_morphology(height_px: int, dpi_scale: float = 1.0) -> str:
    """Maps physical pixel height + DPI scale to slim/standard/card layout."""
    logical_h = height_px / max(1.0, float(dpi_scale))
    if logical_h < 54:
        return MORPH_SLIM
    if logical_h < 118:
        return MORPH_STANDARD
    return MORPH_CARD


def compute_slope_gb_per_min(samples: list[tuple[float, int]]) -> float | None:
    """Computes recent memory growth rate in GB/min from (timestamp, used_bytes)."""
    if len(samples) < 4:
        return None
    t0, _ = samples[0]
    t1, _ = samples[-1]
    span = t1 - t0
    if span < 12.0:
        return None
    # Compare average of first 3 samples vs last 3 samples to reject single-tick noise
    k = min(3, len(samples) // 2)
    early_avg = sum(b for _, b in samples[:k]) / k
    late_avg = sum(b for _, b in samples[-k:]) / k
    mid_span = (
        sum(t for t, _ in samples[-k:]) / k - sum(t for t, _ in samples[:k]) / k
    )
    if mid_span <= 1.0:
        return None
    gb_per_min = ((late_avg - early_avg) / (1024 ** 3)) / (mid_span / 60.0)
    return round(gb_per_min, 2)


def clamp_position(
    x: int,
    y: int,
    width: int,
    height: int,
    bounds: tuple[int, int, int, int],
    margin: int = 4,
) -> tuple[int, int]:
    """Keeps the floating bar inside the given (left, top, right, bottom) bounds."""
    left, top, right, bottom = bounds
    min_x = left + margin
    min_y = top + margin
    max_x = max(min_x, right - width - margin)
    max_y = max(min_y, bottom - height - margin)
    return min(max(min_x, x), max_x), min(max(min_y, y), max_y)


def snap_to_edges(
    x: int,
    y: int,
    width: int,
    height: int,
    work_bounds: tuple[int, int, int, int],
    threshold: int = EDGE_SNAP_PX,
) -> tuple[int, int]:
    """Magnetically snaps window edges to the monitor workarea edges."""
    left, top, right, bottom = work_bounds
    if abs(x - left) <= threshold:
        x = left
    elif abs((x + width) - right) <= threshold:
        x = right - width

    if abs(y - top) <= threshold:
        y = top
    elif abs((y + height) - bottom) <= threshold:
        y = bottom - height
    return x, y


def detect_resize_edge(
    lx: int,
    ly: int,
    w: int,
    h: int,
    border: int = 6,
    corner: int = 14,
) -> str | None:
    """Returns resize edge code ('n','s','e','w','nw','ne','sw','se') or None."""
    if lx < 0 or ly < 0 or lx > w or ly > h:
        return None
    # Explicit bottom-right grip area gets priority
    if lx >= w - corner and ly >= h - corner:
        return "se"
    left = lx < border
    right = lx >= w - border
    top = ly < border
    bottom = ly >= h - border

    vert = "n" if top else ("s" if bottom else "")
    horiz = "w" if left else ("e" if right else "")
    edge = vert + horiz
    return edge or None


def compute_resized_geometry(
    edge: str,
    dx: int,
    dy: int,
    start_geom: tuple[int, int, int, int],
    min_w: int,
    min_h: int,
    max_w: int,
    max_h: int,
) -> tuple[int, int, int, int]:
    """Computes clamped (x, y, w, h) while dragging any edge or corner."""
    sx, sy, sw, sh = start_geom
    nx, ny, nw, nh = sx, sy, sw, sh

    if "e" in edge:
        nw = min(max_w, max(min_w, sw + dx))
    if "s" in edge:
        nh = min(max_h, max(min_h, sh + dy))
    if "w" in edge:
        nw = min(max_w, max(min_w, sw - dx))
        nx = sx + (sw - nw)
    if "n" in edge:
        nh = min(max_h, max(min_h, sh - dy))
        ny = sy + (sh - nh)

    return nx, ny, nw, nh


def select_network_octets(rows: list[dict]) -> tuple[int, int]:
    """Sums (InOctets, OutOctets) without double-counting NDIS filter layers."""
    up_rows = [
        r for r in rows
        if r["oper_status"] == IF_OPER_STATUS_UP
        and r["if_type"] != IF_TYPE_SOFTWARE_LOOPBACK
        and (r["flags"] & FLAG_FILTER_INTERFACE) == 0
    ]
    hw_rows = [r for r in up_rows if (r["flags"] & FLAG_HARDWARE_INTERFACE) != 0]
    chosen = hw_rows if hw_rows else [
        r for r in up_rows if r["if_type"] != IF_TYPE_TUNNEL
    ]
    return (
        sum(r["in_octets"] for r in chosen),
        sum(r["out_octets"] for r in chosen),
    )


# ---------------------------------------------------------------------------
# Win32 Screen & System Telemetry Collectors
# ---------------------------------------------------------------------------

def get_virtual_bounds() -> tuple[int, int, int, int]:
    """Returns Windows virtual desktop (left, top, right, bottom) across monitors."""
    u32 = ctypes.windll.user32
    vx = u32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    vy = u32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    vw = u32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
    vh = u32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
    if vw <= 0 or vh <= 0:
        return (0, 0, u32.GetSystemMetrics(0), u32.GetSystemMetrics(1))
    return (vx, vy, vx + vw, vy + vh)


def get_primary_workarea() -> tuple[int, int, int, int]:
    """Returns primary monitor work area excluding taskbar."""
    rect = wintypes.RECT()
    if ctypes.windll.user32.SystemParametersInfoW(SPI_GETWORKAREA, 0, ctypes.byref(rect), 0):
        return (rect.left, rect.top, rect.right, rect.bottom)
    return get_virtual_bounds()


def get_monitor_workarea_for_rect(
    x: int, y: int, w: int, h: int
) -> tuple[int, int, int, int]:
    """Returns workarea of the monitor closest to the given window rectangle."""
    u32 = ctypes.windll.user32
    rect = wintypes.RECT(x, y, x + w, y + h)
    hmon = u32.MonitorFromRect(ctypes.byref(rect), MONITOR_DEFAULTTONEAREST)
    if hmon:
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        if u32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            r = mi.rcWork
            return (r.left, r.top, r.right, r.bottom)
    return get_primary_workarea()


def _filetime_to_int(ft: FILETIME) -> int:
    return (ft.dwHighDateTime << 32) | ft.dwLowDateTime


class SystemTelemetry:
    """Samples Windows memory, CPU, network speeds, and top processes."""

    def __init__(self) -> None:
        self._mem_stat = MEMORYSTATUSEX()
        self._mem_stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        self._prev_cpu: tuple[int, int, int] | None = None
        self._prev_net: tuple[float, int, int] | None = None
        self._last_cpu_pct: float = 0.0
        self._last_net_rate: tuple[float, float] = (0.0, 0.0)
        self.mem_history: deque[tuple[float, int, float]] = deque(maxlen=HISTORY_MAX_POINTS)

    def read_memory(self) -> dict:
        """Queries physical and commit memory via ``GlobalMemoryStatusEx``."""
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(self._mem_stat)):
            return {
                "percent": 0.0,
                "used_bytes": 0,
                "avail_bytes": 0,
                "total_bytes": 1,
                "commit_used_bytes": 0,
                "commit_total_bytes": 1,
            }
        total = max(1, self._mem_stat.ullTotalPhys)
        avail = min(total, self._mem_stat.ullAvailPhys)
        used = total - avail
        pct = round((used / total) * 100.0, 1)

        commit_total = max(1, self._mem_stat.ullTotalPageFile)
        commit_avail = min(commit_total, self._mem_stat.ullAvailPageFile)
        commit_used = commit_total - commit_avail

        self.mem_history.append((time.monotonic(), used, pct))
        return {
            "percent": pct,
            "used_bytes": used,
            "avail_bytes": avail,
            "total_bytes": total,
            "commit_used_bytes": commit_used,
            "commit_total_bytes": commit_total,
        }

    def get_recent_slope(self) -> float | None:
        return compute_slope_gb_per_min([(t, u) for t, u, _ in self.mem_history])

    def read_cpu_percent(self) -> float:
        """Computes CPU utilization % from delta of ``GetSystemTimes``."""
        idle_ft, kernel_ft, user_ft = FILETIME(), FILETIME(), FILETIME()
        ok = ctypes.windll.kernel32.GetSystemTimes(
            ctypes.byref(idle_ft), ctypes.byref(kernel_ft), ctypes.byref(user_ft)
        )
        if not ok:
            return self._last_cpu_pct

        idle = _filetime_to_int(idle_ft)
        kernel = _filetime_to_int(kernel_ft)
        user = _filetime_to_int(user_ft)

        if self._prev_cpu is not None:
            p_idle, p_kernel, p_user = self._prev_cpu
            d_idle = max(0, idle - p_idle)
            d_total = max(0, (kernel - p_kernel) + (user - p_user))
            if d_total > 0:
                busy = max(0, d_total - d_idle)
                self._last_cpu_pct = round(min(100.0, (busy / d_total) * 100.0), 1)

        self._prev_cpu = (idle, kernel, user)
        return self._last_cpu_pct

    def read_network_rates(self) -> tuple[float, float]:
        """Returns (up_bytes_per_sec, down_bytes_per_sec) using ``GetIfTable2``."""
        tbl_ptr = ctypes.c_void_p()
        rc = ctypes.windll.iphlpapi.GetIfTable2(ctypes.byref(tbl_ptr))
        if rc != 0 or not tbl_ptr.value:
            return self._last_net_rate

        try:
            num_entries = ctypes.c_ulong.from_address(tbl_ptr.value).value
            base = tbl_ptr.value + 8
            row_size = ctypes.sizeof(MIB_IF_ROW2)
            rows = []
            for idx in range(num_entries):
                row = MIB_IF_ROW2.from_address(base + idx * row_size)
                rows.append({
                    "oper_status": row.OperStatus,
                    "if_type": row.Type,
                    "flags": row.InterfaceAndOperStatusFlags,
                    "in_octets": row.InOctets,
                    "out_octets": row.OutOctets,
                })
        finally:
            ctypes.windll.iphlpapi.FreeMibTable(tbl_ptr)

        in_total, out_total = select_network_octets(rows)
        now = time.monotonic()
        if self._prev_net is not None:
            p_time, p_in, p_out = self._prev_net
            dt = now - p_time
            if dt >= 0.2 and in_total >= p_in and out_total >= p_out:
                down_bps = (in_total - p_in) / dt
                up_bps = (out_total - p_out) / dt
                self._last_net_rate = (up_bps, down_bps)

        self._prev_net = (now, in_total, out_total)
        return self._last_net_rate

    def read_top_processes(self, limit: int = 3) -> list[tuple[str, int]]:
        """Returns top memory-consuming processes as ``[(exe_name, bytes), ...]``."""
        k32 = ctypes.windll.kernel32
        snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if not snap or snap == wintypes.HANDLE(-1).value:
            return []

        totals: dict[str, int] = {}
        pe = PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        try:
            if k32.Process32FirstW(snap, ctypes.byref(pe)):
                while True:
                    pid = pe.th32ProcessID
                    if pid > 4:
                        h_proc = k32.OpenProcess(
                            PROCESS_QUERY_LIMITED_INFORMATION, False, pid
                        )
                        if h_proc:
                            try:
                                pmc = PROCESS_MEMORY_COUNTERS()
                                pmc.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
                                if k32.K32GetProcessMemoryInfo(
                                    h_proc, ctypes.byref(pmc), pmc.cb
                                ):
                                    name = pe.szExeFile
                                    totals[name] = totals.get(name, 0) + pmc.WorkingSetSize
                            finally:
                                k32.CloseHandle(h_proc)
                    if not k32.Process32NextW(snap, ctypes.byref(pe)):
                        break
        finally:
            k32.CloseHandle(snap)

        return sorted(totals.items(), key=lambda item: item[1], reverse=True)[:limit]


# ---------------------------------------------------------------------------
# Persistence & Startup Helpers
# ---------------------------------------------------------------------------

def get_data_dir() -> Path:
    """Chooses writable directory beside script, falling back to LocalAppData."""
    script_dir = Path(__file__).resolve().parent
    probe = script_dir / ".write_probe"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return script_dir
    except OSError:
        fallback = Path(os.environ.get("LOCALAPPDATA", Path.home())) / APP_NAME
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def get_startup_vbs_path() -> Path:
    appdata = os.environ.get("APPDATA")
    if appdata:
        return (
            Path(appdata)
            / "Microsoft"
            / "Windows"
            / "Start Menu"
            / "Programs"
            / "Startup"
            / STARTUP_VBS_NAME
        )
    return Path.home() / STARTUP_VBS_NAME


def is_autostart_enabled() -> bool:
    return get_startup_vbs_path().exists()


def set_autostart_enabled(enable: bool) -> bool:
    """Creates or removes a silent VBScript launcher in the user Startup folder."""
    vbs_path = get_startup_vbs_path()
    if not enable:
        vbs_path.unlink(missing_ok=True)
        return False

    exe_dir = Path(sys.executable).resolve().parent
    pythonw = exe_dir / "pythonw.exe"
    runner = str(pythonw if pythonw.exists() else Path(sys.executable).resolve())
    script = str(Path(__file__).resolve())
    vbs_path.parent.mkdir(parents=True, exist_ok=True)
    escaped = f'""{runner}"" ""{script}""'
    content = f'CreateObject("WScript.Shell").Run "{escaped}", 0, False\r\n'
    vbs_path.write_text(content, encoding="utf-8")
    return True


def load_config(path: Path) -> dict:
    defaults = {
        "x": None,
        "y": None,
        "w": None,
        "h": None,
        "mode": MODE_RAM,
        "topmost": True,
        "alpha": DEFAULT_ALPHA,
    }
    if not path.exists():
        return defaults
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            defaults.update({
                "x": data.get("x") if isinstance(data.get("x"), int) else None,
                "y": data.get("y") if isinstance(data.get("y"), int) else None,
                "w": data.get("w") if isinstance(data.get("w"), int) else None,
                "h": data.get("h") if isinstance(data.get("h"), int) else None,
                "mode": data.get("mode") if data.get("mode") in (MODE_RAM, MODE_CPU_NET) else MODE_RAM,
                "topmost": bool(data.get("topmost", True)),
                "alpha": clamp_alpha(data.get("alpha", DEFAULT_ALPHA)),
            })
    except (OSError, ValueError, TypeError):
        pass
    return defaults


def save_config(path: Path, cfg: dict) -> None:
    try:
        path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def append_alert_log(log_path: Path, line: str) -> None:
    """Appends one high-memory event line, rotating if file exceeds 1 MB."""
    try:
        if log_path.exists() and log_path.stat().st_size > ALERT_LOG_MAX_BYTES:
            backup = log_path.with_suffix(".log.old")
            backup.unlink(missing_ok=True)
            log_path.rename(backup)
        with log_path.open("a", encoding="utf-8") as fh:
            fh.write(line.rstrip() + "\n")
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Dynamic GDI Tray Icon & Background Message Window
# ---------------------------------------------------------------------------

def create_dynamic_tray_icon(percent: int, level: str) -> wintypes.HICON:
    """Draws a crisp DPI-matched Win32 GDI icon displaying the memory percentage."""
    u32 = ctypes.windll.user32
    g32 = ctypes.windll.gdi32

    icon_w = min(64, max(16, u32.GetSystemMetrics(SM_CXSMICON)))
    icon_h = min(64, max(16, u32.GetSystemMetrics(SM_CYSMICON)))

    hdc = u32.GetDC(None)
    mem_dc = g32.CreateCompatibleDC(hdc)

    bmi = BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = icon_w
    bmi.bmiHeader.biHeight = icon_h
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = 0

    bits = ctypes.c_void_p()
    h_bmp = g32.CreateDIBSection(hdc, ctypes.byref(bmi), 0, ctypes.byref(bits), None, 0)
    old_bmp = g32.SelectObject(mem_dc, h_bmp)

    if level == "critical":
        bg_bgr = 0x002B2BD9
    elif level == "warn":
        bg_bgr = 0x000B78D9
    else:
        bg_bgr = 0x005A8C12

    h_brush = g32.CreateSolidBrush(bg_bgr)
    rect = wintypes.RECT(0, 0, icon_w, icon_h)
    u32.FillRect(mem_dc, ctypes.byref(rect), h_brush)
    g32.DeleteObject(h_brush)

    g32.SetTextColor(mem_dc, 0x00FFFFFF)
    g32.SetBkMode(mem_dc, 1)
    font_px = max(11, int(icon_h * 0.72))
    font = g32.CreateFontW(
        font_px, 0, 0, 0, 700, False, False, False, 1, 0, 0, 0, 0, "Segoe UI"
    )
    old_font = g32.SelectObject(mem_dc, font)

    text = str(min(99, max(0, int(percent))))
    u32.DrawTextW(mem_dc, text, -1, ctypes.byref(rect), 0x00000020 | 0x00000004 | 0x00000001)

    g32.SelectObject(mem_dc, old_font)
    g32.DeleteObject(font)

    h_mask = g32.CreateBitmap(icon_w, icon_h, 1, 1, None)
    icon_info = ICONINFO()
    icon_info.fIcon = True
    icon_info.xHotspot = 0
    icon_info.yHotspot = 0
    icon_info.hbmMask = h_mask
    icon_info.hbmColor = h_bmp

    h_icon = u32.CreateIconIndirect(ctypes.byref(icon_info))

    g32.SelectObject(mem_dc, old_bmp)
    g32.DeleteObject(h_bmp)
    g32.DeleteObject(h_mask)
    g32.DeleteDC(mem_dc)
    u32.ReleaseDC(None, hdc)
    return h_icon


class TrayIconController:
    """Runs a native Win32 system tray icon in a dedicated message-loop thread."""

    def __init__(
        self,
        cmd_queue: queue.Queue[tuple[str, object]],
        state_provider: Callable[[], dict],
    ) -> None:
        self._cmd_queue = cmd_queue
        self._state_provider = state_provider
        self._hwnd: wintypes.HWND | None = None
        self._h_icon: wintypes.HICON | None = None
        self._nid = NOTIFYICONDATAW()
        self._wp_ref = None
        self._taskbar_created_msg = ctypes.windll.user32.RegisterWindowMessageW("TaskbarCreated")
        self._last_drawn_key: tuple[int, str] | None = None
        self._pending_state: tuple[int, str, str] = (0, "normal", "内存监控初始化中...")
        self._thread = threading.Thread(target=self._run_loop, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def update(self, percent: int, level: str, tooltip: str) -> None:
        self._pending_state = (int(percent), level, tooltip)
        if not self._hwnd:
            return
        self._apply_icon_state(int(percent), level, tooltip)

    def _apply_icon_state(self, percent: int, level: str, tooltip: str) -> None:
        key = (percent, level)
        if key != self._last_drawn_key:
            new_icon = create_dynamic_tray_icon(percent, level)
            old_icon = self._h_icon
            self._h_icon = new_icon
            self._nid.hIcon = new_icon
            if old_icon:
                ctypes.windll.user32.DestroyIcon(old_icon)
            self._last_drawn_key = key

        self._nid.szTip = tooltip[:127]
        ctypes.windll.shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(self._nid))

    def stop(self) -> None:
        if self._hwnd:
            ctypes.windll.user32.PostMessageW(self._hwnd, WM_DESTROY, 0, 0)

    def _add_icon(self) -> None:
        pct, level, tip = self._pending_state
        if self._h_icon is None:
            self._h_icon = create_dynamic_tray_icon(pct, level)
            self._last_drawn_key = (pct, level)
        self._nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        self._nid.hWnd = self._hwnd
        self._nid.uID = 1
        self._nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        self._nid.uCallbackMessage = WM_TRAYICON
        self._nid.hIcon = self._h_icon
        self._nid.szTip = tip[:127]
        ctypes.windll.shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(self._nid))

    def _show_context_menu(self, hwnd: wintypes.HWND) -> None:
        u32 = ctypes.windll.user32
        state = self._state_provider()
        h_menu = u32.CreatePopupMenu()
        h_alpha_menu = u32.CreatePopupMenu()

        cur_alpha_pct = round(state["alpha"] * 100)
        for idx, pct_val in enumerate(ALPHA_PRESETS):
            checked = MF_CHECKED if abs(cur_alpha_pct - pct_val) <= 4 else 0
            u32.AppendMenuW(h_alpha_menu, MF_STRING | checked, IDM_ALPHA_BASE + idx, f"{pct_val}%")

        mode_label = (
            "切换到：CPU + 实时网速"
            if state["mode"] == MODE_RAM
            else "切换到：内存监控视图"
        )
        vis_label = "隐藏浮窗到托盘" if state["visible"] else "显示悬浮监控条"

        u32.AppendMenuW(h_menu, MF_STRING, IDM_TOGGLE_MODE, mode_label)
        u32.AppendMenuW(h_menu, MF_STRING, IDM_TOGGLE_VISIBLE, vis_label)
        u32.AppendMenuW(h_menu, MF_POPUP, h_alpha_menu, "透明度")
        u32.AppendMenuW(h_menu, MF_STRING, IDM_RESET_SIZE, "恢复默认大小")
        u32.AppendMenuW(h_menu, MF_SEPARATOR, 0, None)
        u32.AppendMenuW(
            h_menu,
            MF_STRING | (MF_CHECKED if state["topmost"] else 0),
            IDM_TOGGLE_TOPMOST,
            "始终置顶",
        )
        u32.AppendMenuW(
            h_menu,
            MF_STRING | (MF_CHECKED if state["autostart"] else 0),
            IDM_TOGGLE_AUTOSTART,
            "开机自动启动",
        )
        u32.AppendMenuW(h_menu, MF_STRING, IDM_OPEN_TASKMGR, "打开任务管理器")
        u32.AppendMenuW(h_menu, MF_SEPARATOR, 0, None)
        u32.AppendMenuW(h_menu, MF_STRING, IDM_EXIT, "退出监控")

        pt = wintypes.POINT()
        u32.GetCursorPos(ctypes.byref(pt))
        u32.SetForegroundWindow(hwnd)
        u32.TrackPopupMenu(h_menu, TPM_RIGHTBUTTON, pt.x, pt.y, 0, hwnd, None)
        u32.PostMessageW(hwnd, 0, 0, 0)
        u32.DestroyMenu(h_alpha_menu)
        u32.DestroyMenu(h_menu)

    def _wnd_proc(self, hwnd, msg, wparam, lparam) -> int:
        if msg == self._taskbar_created_msg and self._taskbar_created_msg != 0:
            self._add_icon()
            return 0
        if msg == WM_TRAYICON:
            if lparam == WM_LBUTTONUP:
                self._cmd_queue.put(("toggle_visible", None))
            elif lparam == WM_RBUTTONUP:
                self._show_context_menu(hwnd)
            return 0
        if msg == WM_COMMAND:
            cmd_id = wparam & 0xFFFF
            if IDM_ALPHA_BASE <= cmd_id < IDM_ALPHA_BASE + len(ALPHA_PRESETS):
                pct = ALPHA_PRESETS[cmd_id - IDM_ALPHA_BASE]
                self._cmd_queue.put(("set_alpha", pct / 100.0))
                return 0
            mapping = {
                IDM_TOGGLE_MODE: "toggle_mode",
                IDM_TOGGLE_VISIBLE: "toggle_visible",
                IDM_TOGGLE_TOPMOST: "toggle_topmost",
                IDM_TOGGLE_AUTOSTART: "toggle_autostart",
                IDM_OPEN_TASKMGR: "open_taskmgr",
                IDM_RESET_SIZE: "reset_size",
                IDM_EXIT: "quit",
            }
            action = mapping.get(cmd_id)
            if action:
                self._cmd_queue.put((action, None))
            return 0
        if msg == WM_DESTROY:
            ctypes.windll.shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid))
            if self._h_icon:
                ctypes.windll.user32.DestroyIcon(self._h_icon)
                self._h_icon = None
            ctypes.windll.user32.PostQuitMessage(0)
            return 0
        return ctypes.windll.user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _run_loop(self) -> None:
        u32 = ctypes.windll.user32
        h_inst = ctypes.windll.kernel32.GetModuleHandleW(None)
        self._wp_ref = WNDPROC(self._wnd_proc)

        wc = WNDCLASSW()
        wc.lpfnWndProc = self._wp_ref
        wc.hInstance = h_inst
        wc.lpszClassName = "WinRamMonitorTrayClass"
        u32.RegisterClassW(ctypes.byref(wc))

        self._hwnd = u32.CreateWindowExW(
            0, wc.lpszClassName, "WinRamMonitorTrayHost",
            0, 0, 0, 0, 0, None, None, h_inst, None,
        )
        self._add_icon()

        msg = wintypes.MSG()
        while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            u32.TranslateMessage(ctypes.byref(msg))
            u32.DispatchMessageW(ctypes.byref(msg))


# ---------------------------------------------------------------------------
# Obsidian Theme Palette & Visual Helpers
# ---------------------------------------------------------------------------

OBSIDIAN_BG = "#101319"
OBSIDIAN_SURFACE = "#171B24"
OBSIDIAN_MUTED = "#8B949E"
OBSIDIAN_TEXT = "#F3F4F6"
OBSIDIAN_TRACK = "#232936"
OBSIDIAN_DIVIDER = "#222834"

ACCENT_THEME = {
    "normal": {
        "accent": "#10B981",
        "fill_tint": "#12322B",
        "border": "#262C38",
        "pill_bg": "#112D24",
        "pill_fg": "#6EE7B7",
        "pill_text": "正常",
    },
    "warn": {
        "accent": "#F59E0B",
        "fill_tint": "#332611",
        "border": "#854D0E",
        "pill_bg": "#32240E",
        "pill_fg": "#FCD34D",
        "pill_text": "偏高",
    },
    "critical": {
        "accent": "#EF4444",
        "fill_tint": "#38151B",
        "border": "#B91C1C",
        "pill_bg": "#3B151A",
        "pill_fg": "#FCA5A5",
        "pill_text": "临近强停",
    },
}

EDGE_CURSORS = {
    "n": "size_ns",
    "s": "size_ns",
    "e": "size_we",
    "w": "size_we",
    "nw": "size_nw_se",
    "se": "size_nw_se",
    "ne": "size_ne_sw",
    "sw": "size_ne_sw",
}


def apply_win11_rounded_corners(tk_window: tk.Misc) -> None:
    """Requests rounded window corners on Windows 11; no-op on older Windows."""
    try:
        tk_window.update_idletasks()
        hwnd = ctypes.windll.user32.GetAncestor(tk_window.winfo_id(), GA_ROOT)
        if not hwnd:
            hwnd = tk_window.winfo_id()
        pref = ctypes.c_int(DWMWCP_ROUND)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, ctypes.byref(pref), ctypes.sizeof(pref)
        )
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Main Floating Application
# ---------------------------------------------------------------------------

class RamMonitorApp:
    """Obsidian floating widget supporting 3 stretch morphologies, snap, and tray."""

    def __init__(self) -> None:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass

        self.data_dir = get_data_dir()
        self.cfg_path = self.data_dir / "ram_monitor_config.json"
        self.log_path = self.data_dir / "ram_alerts.log"
        self.cfg = load_config(self.cfg_path)

        self.mode: str = self.cfg["mode"]
        self.topmost: bool = self.cfg["topmost"]
        self.alpha: float = self.cfg["alpha"]
        self.visible: bool = True

        self.telemetry = SystemTelemetry()
        self.cmd_queue: queue.Queue[tuple[str, object]] = queue.Queue()

        self._last_mem = self.telemetry.read_memory()
        self._last_cpu = self.telemetry.read_cpu_percent()
        self._last_net = self.telemetry.read_network_rates()
        self._last_procs: list[tuple[str, int]] = []
        self._last_proc_ts = 0.0
        self._last_alert_log_ts = 0.0
        self._critical_auto_popped = False

        # Transient OSD notice in sub-bar (e.g. while adjusting alpha via scroll)
        self._osd_text: str | None = None
        self._osd_after: str | None = None

        # Interaction state (drag vs click vs edge resize)
        self._drag_start_x = 0
        self._drag_start_y = 0
        self._start_geom = (0, 0, 0, 0)
        self._moved_during_drag = False
        self._active_resize_edge: str | None = None
        self._cur_morph: str | None = None

        # Hover popup timers
        self._hover_open_after: str | None = None
        self._hover_close_after: str | None = None
        self._popup_visible = False

        self.root = tk.Tk()
        try:
            self.dpi_scale = max(1.0, float(self.root.winfo_fpixels("1i")) / 96.0)
        except tk.TclError:
            self.dpi_scale = 1.0

        self.min_w = self._s(MIN_LOGICAL_W)
        self.max_w = self._s(MAX_LOGICAL_W)
        self.min_h = self._s(MIN_LOGICAL_H)
        self.max_h = self._s(MAX_LOGICAL_H)

        init_w = self.cfg["w"] if isinstance(self.cfg["w"], int) else self._s(DEFAULT_LOGICAL_W)
        init_h = self.cfg["h"] if isinstance(self.cfg["h"], int) else self._s(DEFAULT_LOGICAL_H)
        self.bar_w = min(self.max_w, max(self.min_w, init_w))
        self.bar_h = min(self.max_h, max(self.min_h, init_h))

        self._init_fonts()
        self._build_main_bar()
        self._build_hover_popup()
        self._build_tk_context_menu()

        self.tray = TrayIconController(self.cmd_queue, self._get_tray_state)
        self.tray.start()

        self._apply_morphology(force=True)
        self._refresh_telemetry()
        self._poll_commands()

    def _s(self, px: int) -> int:
        return max(1, int(round(px * self.dpi_scale)))

    def _init_fonts(self) -> None:
        self.font_tag = tkfont.Font(family="Segoe UI", size=9, weight="bold")
        self.font_pct = tkfont.Font(family="Consolas", size=12, weight="bold")
        self.font_gb = tkfont.Font(family="Consolas", size=9)
        self.font_sub = tkfont.Font(family="Segoe UI", size=8)
        self.font_pill = tkfont.Font(family="Segoe UI", size=8, weight="bold")
        self.font_btn = tkfont.Font(family="Segoe UI", size=9, weight="bold")
        self.font_card_foot = tkfont.Font(family="Consolas", size=9)

    def _get_tray_state(self) -> dict:
        return {
            "mode": self.mode,
            "visible": self.visible,
            "topmost": self.topmost,
            "autostart": is_autostart_enabled(),
            "alpha": self.alpha,
        }

    def _build_main_bar(self) -> None:
        self.root.title("RAM Monitor")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", self.topmost)
        self.root.attributes("-alpha", self.alpha)

        self.outer = tk.Frame(
            self.root, bg=OBSIDIAN_BG, highlightthickness=1, highlightbackground="#262C38"
        )
        self.outer.pack(fill="both", expand=True)

        # Left 4px status accent bar
        self.accent_strip = tk.Frame(self.outer, bg="#10B981", width=max(3, self._s(4)))
        self.accent_strip.pack(side="left", fill="y")

        # Main inner container
        self.body = tk.Frame(self.outer, bg=OBSIDIAN_BG)
        self.body.pack(side="left", fill="both", expand=True)

        # Row 1: Tag + Main % + GB + Action buttons
        self.top_row = tk.Frame(self.body, bg=OBSIDIAN_BG)
        self.top_row.pack(fill="x", padx=self._s(9), pady=(self._s(5), self._s(1)))

        self.btn_hide = tk.Label(
            self.top_row, text="—", fg=OBSIDIAN_MUTED, bg=OBSIDIAN_BG,
            font=self.font_btn, cursor="hand2", padx=self._s(5), pady=self._s(1)
        )
        self.btn_hide.pack(side="right", padx=(self._s(2), 0))
        self._bind_button_hover(self.btn_hide, self.hide_to_tray)

        self.btn_switch = tk.Label(
            self.top_row, text="⇄", fg=OBSIDIAN_MUTED, bg=OBSIDIAN_BG,
            font=self.font_btn, cursor="hand2", padx=self._s(5), pady=self._s(1)
        )
        self.btn_switch.pack(side="right")
        self._bind_button_hover(self.btn_switch, self.toggle_mode)

        self.lbl_tag = tk.Label(
            self.top_row, text="RAM", fg=OBSIDIAN_MUTED, bg=OBSIDIAN_BG, font=self.font_tag
        )
        self.lbl_tag.pack(side="left", padx=(0, self._s(5)))

        self.lbl_primary = tk.Label(
            self.top_row, text="0.0%", fg=OBSIDIAN_TEXT, bg=OBSIDIAN_BG, font=self.font_pct
        )
        self.lbl_primary.pack(side="left")

        self.lbl_secondary = tk.Label(
            self.top_row, text="", fg="#9CA3AF", bg=OBSIDIAN_BG, font=self.font_gb
        )
        self.lbl_secondary.pack(side="left", padx=(self._s(6), self._s(4)))

        # Optional 60s Sparkline (shown only in card morphology)
        self.spark_canvas = tk.Canvas(
            self.body, height=self._s(42), bg="#141820", highlightthickness=0
        )

        # Slim pill progress bar with 90% threshold marker
        self.bar_canvas = tk.Canvas(
            self.body, height=max(6, self._s(6)), bg=OBSIDIAN_BG, highlightthickness=0
        )
        self.bar_canvas.pack(fill="x", padx=self._s(9), pady=(self._s(2), self._s(2)))

        # Sub-row: restrained micro-text + compact status pill badge
        self.sub_row = tk.Frame(self.body, bg=OBSIDIAN_BG)
        self.lbl_sub = tk.Label(
            self.sub_row, text="", fg=OBSIDIAN_MUTED, bg=OBSIDIAN_BG,
            font=self.font_sub, anchor="w"
        )
        self.lbl_sub.pack(side="left", fill="x", expand=True)

        self.lbl_pill = tk.Label(
            self.sub_row, text="正常", fg="#6EE7B7", bg="#112D24",
            font=self.font_pill, padx=self._s(5), pady=0
        )
        self.lbl_pill.pack(side="right", padx=(self._s(4), 0))

        # Card footer: CPU & Net speed (shown only in card morphology)
        self.card_footer = tk.Frame(self.body, bg=OBSIDIAN_BG)
        self.card_divider = tk.Frame(self.card_footer, bg=OBSIDIAN_DIVIDER, height=1)
        self.card_divider.pack(fill="x", pady=(0, self._s(4)))
        self.lbl_card_cpu = tk.Label(
            self.card_footer, text="CPU 0.0%", fg="#D1D5DB", bg=OBSIDIAN_BG,
            font=self.font_card_foot
        )
        self.lbl_card_cpu.pack(side="left")
        self.lbl_card_net = tk.Label(
            self.card_footer, text="↑0B ↓0B/s", fg="#9CA3AF", bg=OBSIDIAN_BG,
            font=self.font_card_foot
        )
        self.lbl_card_net.pack(side="right", padx=(0, self._s(10)))

        # Subtle bottom-right corner grip cue
        self.grip_label = tk.Label(
            self.outer, text="⌟", fg="#4B5563", bg=OBSIDIAN_BG,
            font=("Segoe UI", 8), cursor="size_nw_se"
        )
        self.grip_label.place(relx=1.0, rely=1.0, anchor="se", x=-1, y=1)

        # Initial placement above primary taskbar (or saved position)
        wa_left, wa_top, wa_right, wa_bottom = get_primary_workarea()
        default_x = wa_right - self.bar_w - self._s(12)
        default_y = wa_bottom - self.bar_h - self._s(10)
        x = self.cfg["x"] if isinstance(self.cfg["x"], int) else default_x
        y = self.cfg["y"] if isinstance(self.cfg["y"], int) else default_y
        x, y = clamp_position(x, y, self.bar_w, self.bar_h, get_virtual_bounds())
        self.root.geometry(f"{self.bar_w}x{self.bar_h}+{x}+{y}")

        # Event bindings across interactive surfaces
        self._interactive_widgets = [
            self.outer, self.accent_strip, self.body, self.top_row,
            self.lbl_tag, self.lbl_primary, self.lbl_secondary,
            self.spark_canvas, self.bar_canvas, self.sub_row,
            self.lbl_sub, self.lbl_pill, self.card_footer,
            self.card_divider, self.lbl_card_cpu, self.lbl_card_net,
            self.grip_label,
        ]
        for w in self._interactive_widgets:
            w.bind("<Motion>", self._on_motion)
            w.bind("<ButtonPress-1>", self._on_press)
            w.bind("<B1-Motion>", self._on_drag)
            w.bind("<ButtonRelease-1>", self._on_release)
            w.bind("<Double-Button-1>", lambda e: self.open_task_manager())

        for w in self._interactive_widgets + [self.btn_switch, self.btn_hide]:
            w.bind("<Button-3>", self._on_right_click)
            w.bind("<MouseWheel>", self._on_mouse_wheel)

        self.root.bind("<Enter>", self._on_bar_enter)
        self.root.bind("<Leave>", self._on_bar_leave)

        apply_win11_rounded_corners(self.root)

    def _bind_button_hover(self, widget: tk.Label, command: Callable[[], None]) -> None:
        widget.bind("<Enter>", lambda e: widget.config(bg="#222836", fg="#FFFFFF"))
        widget.bind("<Leave>", lambda e: widget.config(bg=OBSIDIAN_BG, fg=OBSIDIAN_MUTED))
        widget.bind("<Button-1>", lambda e: command())

    def _build_hover_popup(self) -> None:
        self.popup = tk.Toplevel(self.root)
        self.popup.withdraw()
        self.popup.overrideredirect(True)
        self.popup.attributes("-topmost", True)
        self.popup.attributes("-alpha", 0.96)

        frame = tk.Frame(
            self.popup, bg=OBSIDIAN_BG, highlightthickness=1, highlightbackground="#2D3545"
        )
        frame.pack(fill="both", expand=True)

        pad = self._s(10)
        hdr = tk.Frame(frame, bg=OBSIDIAN_BG)
        hdr.pack(fill="x", padx=pad, pady=(self._s(8), self._s(4)))
        tk.Label(
            hdr, text="系统详情", fg=OBSIDIAN_TEXT, bg=OBSIDIAN_BG,
            font=("Segoe UI", 9, "bold")
        ).pack(side="left")
        self.lbl_pop_commit = tk.Label(
            hdr, text="", fg=OBSIDIAN_MUTED, bg=OBSIDIAN_BG, font=("Consolas", 8)
        )
        self.lbl_pop_commit.pack(side="right")

        tk.Frame(frame, bg=OBSIDIAN_DIVIDER, height=1).pack(fill="x", padx=pad)

        stats = tk.Frame(frame, bg=OBSIDIAN_BG)
        stats.pack(fill="x", padx=pad, pady=self._s(5))
        self.lbl_pop_mem = tk.Label(
            stats, text="", fg="#D1D5DB", bg=OBSIDIAN_BG, font=("Consolas", 9), anchor="w"
        )
        self.lbl_pop_mem.pack(fill="x")
        self.lbl_pop_cpunet = tk.Label(
            stats, text="", fg="#9CA3AF", bg=OBSIDIAN_BG, font=("Consolas", 9), anchor="w"
        )
        self.lbl_pop_cpunet.pack(fill="x", pady=(self._s(2), 0))

        tk.Frame(frame, bg=OBSIDIAN_DIVIDER, height=1).pack(fill="x", padx=pad)

        proc_hdr = tk.Frame(frame, bg=OBSIDIAN_BG)
        proc_hdr.pack(fill="x", padx=pad, pady=(self._s(5), self._s(2)))
        tk.Label(
            proc_hdr, text="内存 Top 3 进程", fg=OBSIDIAN_MUTED, bg=OBSIDIAN_BG,
            font=("Segoe UI", 8)
        ).pack(side="left")

        self.proc_rows: list[tuple[tk.Label, tk.Canvas, tk.Label]] = []
        bar_w = self._s(64)
        bar_h = max(5, self._s(5))
        for _ in range(3):
            row = tk.Frame(frame, bg=OBSIDIAN_BG)
            row.pack(fill="x", padx=pad, pady=self._s(1))
            lbl_n = tk.Label(
                row, text="--", fg="#E5E7EB", bg=OBSIDIAN_BG,
                font=("Consolas", 9), width=16, anchor="w"
            )
            lbl_n.pack(side="left")
            cvs = tk.Canvas(
                row, width=bar_w, height=bar_h, bg=OBSIDIAN_BG, highlightthickness=0
            )
            cvs.pack(side="left", padx=self._s(6))
            lbl_v = tk.Label(
                row, text="--", fg="#9CA3AF", bg=OBSIDIAN_BG,
                font=("Consolas", 9), width=7, anchor="e"
            )
            lbl_v.pack(side="right")
            self.proc_rows.append((lbl_n, cvs, lbl_v))

        tk.Label(
            frame,
            text="Ctrl+滚轮调透明 · 双击打开任务管理器",
            fg="#6B7280",
            bg=OBSIDIAN_BG,
            font=("Segoe UI", 8),
            anchor="w",
        ).pack(fill="x", padx=pad, pady=(self._s(5), self._s(7)))

        self.popup.bind("<Enter>", self._on_popup_enter)
        self.popup.bind("<Leave>", self._on_popup_leave)
        apply_win11_rounded_corners(self.popup)

    def _build_tk_context_menu(self) -> None:
        self.ctx_menu = tk.Menu(self.root, tearoff=0)

    def _on_right_click(self, event: tk.Event) -> None:
        self.ctx_menu.delete(0, "end")
        mode_text = "切换到：CPU + 实时网速" if self.mode == MODE_RAM else "切换到：内存监控视图"
        self.ctx_menu.add_command(label=mode_text, command=self.toggle_mode)
        self.ctx_menu.add_command(label="隐藏浮窗到托盘", command=self.hide_to_tray)

        alpha_menu = tk.Menu(self.ctx_menu, tearoff=0)
        cur_alpha_pct = round(self.alpha * 100)
        for pct_val in ALPHA_PRESETS:
            mark = "✓ " if abs(cur_alpha_pct - pct_val) <= 4 else "   "
            alpha_menu.add_command(
                label=f"{mark}{pct_val}%",
                command=lambda v=pct_val / 100.0: self.set_alpha(v),
            )
        self.ctx_menu.add_cascade(label="透明度", menu=alpha_menu)
        self.ctx_menu.add_command(label="恢复默认大小", command=self.reset_size)
        self.ctx_menu.add_separator()
        self.ctx_menu.add_command(
            label=f"{'✓ ' if self.topmost else '   '}始终置顶",
            command=self.toggle_topmost,
        )
        self.ctx_menu.add_command(
            label=f"{'✓ ' if is_autostart_enabled() else '   '}开机自动启动",
            command=self.toggle_autostart,
        )
        self.ctx_menu.add_command(label="打开任务管理器", command=self.open_task_manager)
        self.ctx_menu.add_separator()
        self.ctx_menu.add_command(label="退出监控", command=self.quit_app)
        try:
            self.ctx_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.ctx_menu.grab_release()

    def _local_pointer(self) -> tuple[int, int]:
        px, py = self.root.winfo_pointerxy()
        return px - self.root.winfo_x(), py - self.root.winfo_y()

    def _detect_edge_now(self) -> str | None:
        lx, ly = self._local_pointer()
        return detect_resize_edge(
            lx,
            ly,
            self.bar_w,
            self.bar_h,
            border=self._s(RESIZE_BORDER_BASE_PX),
            corner=self._s(RESIZE_CORNER_BASE_PX),
        )

    def _on_motion(self, event: tk.Event) -> None:
        if self._active_resize_edge:
            return
        edge = self._detect_edge_now()
        cursor = EDGE_CURSORS.get(edge, "") if edge else ""
        if event.widget is self.grip_label and not edge:
            cursor = "size_nw_se"
        try:
            self.root.config(cursor=cursor)
        except tk.TclError:
            pass

    def _on_press(self, event: tk.Event) -> None:
        self._drag_start_x = event.x_root
        self._drag_start_y = event.y_root
        self._start_geom = (
            self.root.winfo_x(),
            self.root.winfo_y(),
            self.bar_w,
            self.bar_h,
        )
        self._moved_during_drag = False
        self._active_resize_edge = self._detect_edge_now()
        if event.widget is self.grip_label and not self._active_resize_edge:
            self._active_resize_edge = "se"
        if self._active_resize_edge:
            self._hide_popup_now()

    def _on_drag(self, event: tk.Event) -> None:
        dx = event.x_root - self._drag_start_x
        dy = event.y_root - self._drag_start_y

        if self._active_resize_edge:
            self._moved_during_drag = True
            nx, ny, nw, nh = compute_resized_geometry(
                self._active_resize_edge,
                dx,
                dy,
                self._start_geom,
                self.min_w,
                self.min_h,
                self.max_w,
                self.max_h,
            )
            self.bar_w, self.bar_h = nw, nh
            self.root.geometry(f"{nw}x{nh}+{nx}+{ny}")
            self._apply_morphology(force=False)
            self._render_ui()
            return

        if abs(dx) > 4 or abs(dy) > 4:
            self._moved_during_drag = True
            self._hide_popup_now()
        if self._moved_during_drag:
            sx, sy, sw, sh = self._start_geom
            nx, ny = clamp_position(
                sx + dx, sy + dy, sw, sh, get_virtual_bounds(), margin=0
            )
            work = get_monitor_workarea_for_rect(nx, ny, sw, sh)
            nx, ny = snap_to_edges(nx, ny, sw, sh, work, threshold=self._s(EDGE_SNAP_PX))
            self.root.geometry(f"+{nx}+{ny}")

    def _on_release(self, _event: tk.Event) -> None:
        was_resizing = self._active_resize_edge is not None
        self._active_resize_edge = None
        if self._moved_during_drag or was_resizing:
            self.cfg["x"] = self.root.winfo_x()
            self.cfg["y"] = self.root.winfo_y()
            self.cfg["w"] = self.bar_w
            self.cfg["h"] = self.bar_h
            save_config(self.cfg_path, self.cfg)
        else:
            self.toggle_mode()

    def _on_mouse_wheel(self, event: tk.Event) -> None:
        # Require Ctrl key (state bit 0x4) so accidental wheel scrolls don't fade window
        if (event.state & 0x0004) == 0:
            return
        step = 0.05 if event.delta > 0 else -0.05
        self.set_alpha(self.alpha + step, show_osd=True)

    def _apply_morphology(self, force: bool = False) -> None:
        morph = choose_morphology(self.bar_h, self.dpi_scale)
        # Scale primary % font smoothly with available height
        logical_h = self.bar_h / max(1.0, self.dpi_scale)
        if morph == MORPH_SLIM:
            pct_pt = 10
            gb_pt = 8
        elif morph == MORPH_CARD:
            pct_pt = min(18, max(13, int(round(logical_h * 0.115))))
            gb_pt = 10
        else:
            pct_pt = min(14, max(11, int(round(logical_h * 0.16))))
            gb_pt = 9

        self.font_pct.configure(size=pct_pt)
        self.font_gb.configure(size=gb_pt)

        if morph == self._cur_morph and not force:
            return
        self._cur_morph = morph

        self.spark_canvas.pack_forget()
        self.bar_canvas.pack_forget()
        self.sub_row.pack_forget()
        self.card_footer.pack_forget()

        pad_x = self._s(9)
        if morph == MORPH_SLIM:
            self.top_row.pack_configure(pady=(self._s(3), self._s(1)))
            self.bar_canvas.configure(height=max(4, self._s(4)))
            self.bar_canvas.pack(fill="x", padx=pad_x, pady=(self._s(1), self._s(3)))
        elif morph == MORPH_STANDARD:
            self.top_row.pack_configure(pady=(self._s(5), self._s(1)))
            self.bar_canvas.configure(height=max(6, self._s(6)))
            self.bar_canvas.pack(fill="x", padx=pad_x, pady=(self._s(2), self._s(2)))
            self.sub_row.pack(fill="x", padx=pad_x, pady=(0, self._s(5)))
        else:
            self.top_row.pack_configure(pady=(self._s(6), self._s(2)))
            spark_h = max(self._s(36), min(self._s(80), int(self.bar_h * 0.34)))
            self.spark_canvas.configure(height=spark_h)
            self.spark_canvas.pack(fill="both", expand=True, padx=pad_x, pady=(self._s(2), self._s(3)))
            self.bar_canvas.configure(height=max(6, self._s(6)))
            self.bar_canvas.pack(fill="x", padx=pad_x, pady=(0, self._s(3)))
            self.sub_row.pack(fill="x", padx=pad_x, pady=(0, self._s(3)))
            self.card_footer.pack(fill="x", padx=pad_x, pady=(0, self._s(5)))

    def _pointer_in_widget(self, widget: tk.Misc) -> bool:
        try:
            if not widget.winfo_viewable():
                return False
            px, py = widget.winfo_pointerxy()
            wx = widget.winfo_rootx()
            wy = widget.winfo_rooty()
            ww = widget.winfo_width()
            wh = widget.winfo_height()
            return wx <= px <= wx + ww and wy <= py <= wy + wh
        except tk.TclError:
            return False

    def _on_bar_enter(self, _event: tk.Event) -> None:
        if self._active_resize_edge:
            return
        if self._hover_close_after:
            self.root.after_cancel(self._hover_close_after)
            self._hover_close_after = None
        if not self._popup_visible and not self._hover_open_after:
            self._hover_open_after = self.root.after(280, self._show_hover_popup)

    def _on_bar_leave(self, _event: tk.Event) -> None:
        if not self._pointer_in_widget(self.root):
            try:
                self.root.config(cursor="")
            except tk.TclError:
                pass
        else:
            return
        if self._hover_open_after:
            self.root.after_cancel(self._hover_open_after)
            self._hover_open_after = None
        self._schedule_popup_close()

    def _on_popup_enter(self, _event: tk.Event) -> None:
        if self._hover_close_after:
            self.root.after_cancel(self._hover_close_after)
            self._hover_close_after = None

    def _on_popup_leave(self, _event: tk.Event) -> None:
        if self._pointer_in_widget(self.popup):
            return
        self._schedule_popup_close()

    def _schedule_popup_close(self) -> None:
        if self._hover_close_after:
            self.root.after_cancel(self._hover_close_after)
        self._hover_close_after = self.root.after(180, self._close_popup_if_outside)

    def _close_popup_if_outside(self) -> None:
        self._hover_close_after = None
        if not self._pointer_in_widget(self.root) and not self._pointer_in_widget(self.popup):
            self._hide_popup_now()

    def _hide_popup_now(self) -> None:
        if self._hover_open_after:
            self.root.after_cancel(self._hover_open_after)
            self._hover_open_after = None
        self._popup_visible = False
        self.popup.withdraw()

    def _show_hover_popup(self) -> None:
        self._hover_open_after = None
        if not self.visible or self._active_resize_edge or not self._pointer_in_widget(self.root):
            return
        self._update_hover_card(force_proc_refresh=True)
        self.popup.update_idletasks()
        pw = max(self.bar_w, self.popup.winfo_reqwidth())
        ph = self.popup.winfo_reqheight()
        bx = self.root.winfo_x()
        by = self.root.winfo_y()
        v_left, v_top, v_right, v_bottom = get_virtual_bounds()

        px = min(max(v_left + 8, bx), max(v_left + 8, v_right - pw - 8))
        above_y = by - ph - self._s(6)
        below_y = by + self.bar_h + self._s(6)
        py = above_y if above_y >= v_top + 8 else min(v_bottom - ph - 8, below_y)
        self.popup.geometry(f"{pw}x{ph}+{px}+{py}")
        self.popup.deiconify()
        self.popup.lift()
        self._popup_visible = True

    def _update_hover_card(self, force_proc_refresh: bool = False) -> None:
        now = time.monotonic()
        if force_proc_refresh or (now - self._last_proc_ts >= TOP_PROC_REFRESH_SEC):
            self._last_procs = self.telemetry.read_top_processes(limit=3)
            self._last_proc_ts = now

        mem = self._last_mem
        up_bps, down_bps = self._last_net
        self.lbl_pop_commit.config(
            text=f"提交 {format_gb(mem['commit_used_bytes'])}/{format_gb(mem['commit_total_bytes'])}G"
        )
        self.lbl_pop_mem.config(
            text=f"物理 {format_gb(mem['used_bytes'])}/{format_gb(mem['total_bytes'])}G ({mem['percent']:.1f}%)  余 {format_gb(mem['avail_bytes'])}G"
        )
        self.lbl_pop_cpunet.config(
            text=f"CPU {self._last_cpu:.1f}%   ↑{format_rate(up_bps)}/s ↓{format_rate(down_bps)}/s"
        )

        total_phys = max(1, mem["total_bytes"])
        proc_colors = ("#38BDF8", "#F59E0B", "#10B981")
        for idx, (lbl_n, cvs, lbl_v) in enumerate(self.proc_rows):
            cvs.delete("all")
            self.popup.update_idletasks()
            cw = max(40, cvs.winfo_width() or self._s(64))
            ch = max(5, cvs.winfo_height() or self._s(5))
            cvs.create_rectangle(0, 0, cw, ch, fill=OBSIDIAN_TRACK, outline="")

            if idx < len(self._last_procs):
                name, rss = self._last_procs[idx]
                short = name[:-4] if name.lower().endswith(".exe") else name
                lbl_n.config(text=short[:16])
                lbl_v.config(text=f"{rss / (1024 ** 3):.2f}G")
                ratio = min(1.0, max(0.04, (rss / total_phys) * 2.2))
                cvs.create_rectangle(
                    0, 0, max(2, int(cw * ratio)), ch, fill=proc_colors[idx], outline=""
                )
            else:
                lbl_n.config(text="--")
                lbl_v.config(text="--")

    def toggle_mode(self) -> None:
        self.mode = MODE_CPU_NET if self.mode == MODE_RAM else MODE_RAM
        self.cfg["mode"] = self.mode
        save_config(self.cfg_path, self.cfg)
        self._render_ui()

    def set_alpha(self, alpha: float, show_osd: bool = False) -> None:
        self.alpha = clamp_alpha(alpha)
        self.root.attributes("-alpha", self.alpha)
        self.cfg["alpha"] = self.alpha
        save_config(self.cfg_path, self.cfg)
        if show_osd:
            self._osd_text = f"透明度 {round(self.alpha * 100)}%"
            if self._osd_after:
                self.root.after_cancel(self._osd_after)
            self._osd_after = self.root.after(1200, self._clear_osd)
            self._render_ui()

    def _clear_osd(self) -> None:
        self._osd_after = None
        self._osd_text = None
        self._render_ui()

    def reset_size(self) -> None:
        self.bar_w = self._s(DEFAULT_LOGICAL_W)
        self.bar_h = self._s(DEFAULT_LOGICAL_H)
        cx, cy = clamp_position(
            self.root.winfo_x(), self.root.winfo_y(),
            self.bar_w, self.bar_h, get_virtual_bounds(),
        )
        self.root.geometry(f"{self.bar_w}x{self.bar_h}+{cx}+{cy}")
        self._apply_morphology(force=True)
        self._render_ui()
        self.cfg.update({"x": cx, "y": cy, "w": self.bar_w, "h": self.bar_h})
        save_config(self.cfg_path, self.cfg)

    def hide_to_tray(self) -> None:
        self.visible = False
        self._hide_popup_now()
        self.root.withdraw()

    def show_from_tray(self) -> None:
        self.visible = True
        self.root.deiconify()
        if self.topmost:
            self.root.attributes("-topmost", True)
        self.root.lift()

    def toggle_visible(self) -> None:
        if self.visible:
            self.hide_to_tray()
        else:
            self.show_from_tray()

    def toggle_topmost(self) -> None:
        self.topmost = not self.topmost
        self.root.attributes("-topmost", self.topmost)
        self.cfg["topmost"] = self.topmost
        save_config(self.cfg_path, self.cfg)

    def toggle_autostart(self) -> None:
        set_autostart_enabled(not is_autostart_enabled())

    def open_task_manager(self) -> None:
        try:
            subprocess.Popen(["taskmgr.exe"])
        except OSError:
            pass

    def quit_app(self) -> None:
        self.tray.stop()
        self.root.after(80, self.root.destroy)

    def _poll_commands(self) -> None:
        try:
            while True:
                cmd, arg = self.cmd_queue.get_nowait()
                if cmd == "toggle_mode":
                    self.toggle_mode()
                elif cmd == "toggle_visible":
                    self.toggle_visible()
                elif cmd == "toggle_topmost":
                    self.toggle_topmost()
                elif cmd == "toggle_autostart":
                    self.toggle_autostart()
                elif cmd == "set_alpha" and isinstance(arg, (int, float)):
                    self.set_alpha(float(arg), show_osd=True)
                elif cmd == "reset_size":
                    self.reset_size()
                elif cmd == "open_taskmgr":
                    self.open_task_manager()
                elif cmd == "quit":
                    self.quit_app()
                    return
        except queue.Empty:
            pass
        self.root.after(120, self._poll_commands)

    def _refresh_telemetry(self) -> None:
        self._last_mem = self.telemetry.read_memory()
        self._last_cpu = self.telemetry.read_cpu_percent()
        self._last_net = self.telemetry.read_network_rates()

        pct = self._last_mem["percent"]
        level = classify_memory_level(pct)

        if level == "critical":
            if not self.visible and not self._critical_auto_popped:
                self.show_from_tray()
                self._critical_auto_popped = True
            if self.mode != MODE_RAM:
                self.mode = MODE_RAM
            self._maybe_log_alert()
        else:
            self._critical_auto_popped = False

        self._render_ui()

        if self._popup_visible:
            self._update_hover_card(force_proc_refresh=False)

        up_bps, down_bps = self._last_net
        tooltip = (
            f"RAM: {pct:.1f}% ({format_gb(self._last_mem['used_bytes'])}/"
            f"{format_gb(self._last_mem['total_bytes'])}GB)\n"
            f"CPU: {self._last_cpu:.0f}% | ↑{format_rate(up_bps)}/s ↓{format_rate(down_bps)}/s"
        )
        self.tray.update(int(round(pct)), level, tooltip)
        self.root.after(POLL_INTERVAL_MS, self._refresh_telemetry)

    def _maybe_log_alert(self) -> None:
        now = time.monotonic()
        if now - self._last_alert_log_ts < ALERT_LOG_COOLDOWN_SEC:
            return
        self._last_alert_log_ts = now
        procs = self.telemetry.read_top_processes(limit=3)
        self._last_procs = procs
        self._last_proc_ts = now
        proc_str = ", ".join(
            f"{name}={rss / (1024 ** 3):.2f}G" for name, rss in procs
        ) or "none"
        mem = self._last_mem
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        append_alert_log(
            self.log_path,
            f"{stamp} | RAM {mem['percent']:.1f}% "
            f"({format_gb(mem['used_bytes'])}/{format_gb(mem['total_bytes'])} GB) | "
            f"Top: {proc_str}",
        )

    def _render_ui(self) -> None:
        mem = self._last_mem
        pct = mem["percent"]
        level = classify_memory_level(pct)
        theme = ACCENT_THEME[level]
        morph = self._cur_morph or MORPH_STANDARD

        self.outer.config(highlightbackground=theme["border"])
        self.accent_strip.config(bg=theme["accent"])

        # Hide tag on very narrow slim bar to save horizontal breathing room
        show_tag = not (morph == MORPH_SLIM and self.bar_w < self._s(245))
        if show_tag:
            if not self.lbl_tag.winfo_ismapped():
                self.lbl_tag.pack(
                    side="left", before=self.lbl_primary, padx=(0, self._s(5))
                )
        else:
            self.lbl_tag.pack_forget()

        if self.mode == MODE_RAM:
            self.lbl_tag.config(text="RAM")
            self.lbl_primary.config(text=f"{pct:.1f}%")
            self.lbl_secondary.config(
                text=f"{format_gb(mem['used_bytes'])}/{format_gb(mem['total_bytes'])}G"
            )
            bar_ratio = min(1.0, max(0.0, pct / 100.0))
        else:
            up_bps, down_bps = self._last_net
            self.lbl_tag.config(text="CPU")
            self.lbl_primary.config(text=f"{self._last_cpu:.0f}%")
            self.lbl_secondary.config(
                text=f"↑{format_rate(up_bps)} ↓{format_rate(down_bps)}"
            )
            bar_ratio = min(1.0, max(0.0, self._last_cpu / 100.0))

        # Restrained micro-text (slope warning above 80%, or compact free+CPU)
        if self._osd_text:
            sub_text = self._osd_text
        elif self.mode == MODE_CPU_NET:
            sub_text = f"RAM {pct:.1f}% · 余 {format_gb(mem['avail_bytes'])}G"
        else:
            slope = self.telemetry.get_recent_slope()
            free_str = format_gb(mem["avail_bytes"])
            if pct >= 80.0 and slope is not None and slope >= 0.10:
                sub_text = f"余 {free_str}G · ↑+{slope:.1f}G/分"
            elif pct >= CRITICAL_THRESHOLD_PCT:
                stop_bytes = int(mem["total_bytes"] * (STOP_LINE_PCT / 100.0))
                gap_gb = max(0.0, (stop_bytes - mem["used_bytes"]) / (1024 ** 3))
                sub_text = f"余 {free_str}G · 距90% {gap_gb:.1f}G"
            else:
                sub_text = f"余 {free_str}G · CPU {self._last_cpu:.0f}%"

        self.lbl_sub.config(text=sub_text)
        self.lbl_pill.config(
            text="已达90%" if pct >= STOP_LINE_PCT else theme["pill_text"],
            fg=theme["pill_fg"],
            bg=theme["pill_bg"],
        )

        # Card footer update
        if morph == MORPH_CARD:
            up_bps, down_bps = self._last_net
            self.lbl_card_cpu.config(text=f"CPU {self._last_cpu:.1f}%")
            self.lbl_card_net.config(text=f"↑{format_rate(up_bps)}/s ↓{format_rate(down_bps)}/s")

        self.root.update_idletasks()
        self._draw_progress_bar(bar_ratio, theme["accent"])
        if morph == MORPH_CARD:
            self._draw_sparkline(theme)

    def _draw_progress_bar(self, bar_ratio: float, accent: str) -> None:
        self.bar_canvas.delete("all")
        cw = self.bar_canvas.winfo_width()
        w = cw if cw > 10 else max(120, self.bar_w - self._s(24))
        ch = self.bar_canvas.winfo_height()
        h = ch if ch > 2 else max(5, self._s(5))
        y0, y1 = 1, max(3, h - 1)

        self.bar_canvas.create_rectangle(0, y0, w, y1, fill=OBSIDIAN_TRACK, outline="")
        fill_w = int(w * bar_ratio)
        if fill_w > 0:
            self.bar_canvas.create_rectangle(0, y0, fill_w, y1, fill=accent, outline="")
        if self.mode == MODE_RAM:
            stop_x = int(w * (STOP_LINE_PCT / 100.0))
            tick_w = max(2, self._s(2))
            self.bar_canvas.create_rectangle(
                stop_x, 0, stop_x + tick_w, h, fill="#F87171", outline=""
            )

    def _draw_sparkline(self, theme: dict) -> None:
        self.spark_canvas.delete("all")
        sw = self.spark_canvas.winfo_width()
        sh = self.spark_canvas.winfo_height()
        w = sw if sw > 20 else max(150, self.bar_w - self._s(24))
        h = sh if sh > 14 else self._s(42)

        # 90% red dashed stop line
        y90 = max(2, int(h * (1.0 - STOP_LINE_PCT / 100.0)))
        self.spark_canvas.create_line(
            0, y90, w, y90, fill="#F87171", dash=(3, 3), width=1
        )

        pts_raw = [pct for _, _, pct in self.telemetry.mem_history]
        if len(pts_raw) < 2:
            pts_raw = [self._last_mem["percent"], self._last_mem["percent"]]

        coords: list[tuple[float, float]] = []
        n = len(pts_raw)
        for idx, val in enumerate(pts_raw):
            px = (idx / max(1, n - 1)) * (w - 4) + 2
            py = max(2.0, min(float(h - 2), h - (val / 100.0) * (h - 4) - 2))
            coords.append((px, py))

        poly_pts = [coords[0][0], float(h)]
        for px, py in coords:
            poly_pts.extend([px, py])
        poly_pts.extend([coords[-1][0], float(h)])
        self.spark_canvas.create_polygon(*poly_pts, fill=theme["fill_tint"], outline="")

        line_pts: list[float] = []
        for px, py in coords:
            line_pts.extend([px, py])
        self.spark_canvas.create_line(
            *line_pts, fill=theme["accent"], width=max(1.5, self._s(2)), smooth=False
        )

        lx, ly = coords[-1]
        r = max(2, self._s(3))
        self.spark_canvas.create_oval(
            lx - r, ly - r, lx + r, ly + r, fill=theme["accent"], outline=OBSIDIAN_BG
        )

    def run(self) -> None:
        self.root.mainloop()


# ---------------------------------------------------------------------------
# Entry Point & Built-in Self-Test
# ---------------------------------------------------------------------------

def acquire_single_instance_mutex():
    """Returns mutex handle if first instance, or None if already running."""
    h = ctypes.windll.kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if ctypes.windll.kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        if h:
            ctypes.windll.kernel32.CloseHandle(h)
        return None
    return h


def run_selftest() -> int:
    """Runs fast built-in checks covering formatting, geometry, NIC filter, and Win32 APIs."""
    checks: list[tuple[str, bool, str]] = []

    def check(name: str, cond: bool, detail: str = "") -> None:
        checks.append((name, bool(cond), detail))

    check("format_rate_bytes", format_rate(512) == "512B")
    check("format_rate_kb", format_rate(15360) == "15K")
    check("format_rate_mb", format_rate(8.4 * 1024 * 1024) == "8.4M")
    check("classify_normal", classify_memory_level(62.0) == "normal")
    check("classify_warn", classify_memory_level(75.0) == "warn")
    check("classify_critical", classify_memory_level(85.0) == "critical")
    check("clamp_alpha", clamp_alpha(0.1) == 0.25 and clamp_alpha(1.4) == 1.0)
    check("morph_slim", choose_morphology(40, 1.0) == MORPH_SLIM)
    check("morph_standard", choose_morphology(110, 1.5) == MORPH_STANDARD)
    check("morph_card", choose_morphology(200, 1.5) == MORPH_CARD)
    check("snap_edges", snap_to_edges(1912, 100, 300, 80, (0, 0, 2200, 1200), 14) == (1900, 100))
    check("resize_edge_se", detect_resize_edge(295, 72, 300, 80) == "se")
    check(
        "resized_geom_clamp",
        compute_resized_geometry("se", -500, -500, (100, 100, 300, 80), 210, 34, 540, 260)
        == (100, 100, 210, 34),
    )
    check(
        "slope_growth",
        compute_slope_gb_per_min([
            (0.0, 30 * 1024 ** 3),
            (5.0, 30 * 1024 ** 3),
            (10.0, 30 * 1024 ** 3),
            (30.0, int(30.5 * 1024 ** 3)),
            (35.0, int(30.5 * 1024 ** 3)),
            (40.0, int(30.5 * 1024 ** 3)),
        ]) == 1.0,
    )
    check(
        "clamp_position",
        clamp_position(2500, 1400, 264, 60, (0, 0, 1920, 1080)) == (1652, 1016),
    )
    check(
        "clamp_position_dual_monitor",
        clamp_position(-800, 200, 264, 60, (-1920, 0, 3840, 2160)) == (-800, 200),
    )

    sample_rows = [
        {"oper_status": 1, "if_type": 71, "flags": 0x05, "in_octets": 1000, "out_octets": 500},
        {"oper_status": 1, "if_type": 71, "flags": 0x02, "in_octets": 1000, "out_octets": 500},
        {"oper_status": 1, "if_type": 24, "flags": 0x00, "in_octets": 9999, "out_octets": 9999},
    ]
    check("nic_dedup", select_network_octets(sample_rows) == (1000, 500))

    if os.name == "nt":
        tel = SystemTelemetry()
        mem = tel.read_memory()
        check(
            "win32_memory_read",
            mem["total_bytes"] > 0 and 0.0 <= mem["percent"] <= 100.0,
            f"{mem['percent']}% / {format_gb(mem['total_bytes'])}GB",
        )
        cpu = tel.read_cpu_percent()
        check("win32_cpu_read", 0.0 <= cpu <= 100.0, f"{cpu}%")
        up, down = tel.read_network_rates()
        check("win32_net_read", up >= 0.0 and down >= 0.0)
        procs = tel.read_top_processes(limit=3)
        check("win32_top_procs", len(procs) > 0, str(procs[0][0] if procs else ""))
        h_icon = create_dynamic_tray_icon(62, "normal")
        check("win32_gdi_tray_icon", bool(h_icon))
        if h_icon:
            ctypes.windll.user32.DestroyIcon(h_icon)

    failed = [c for c in checks if not c[1]]
    for name, ok, detail in checks:
        status = "PASS" if ok else "FAIL"
        suffix = f" ({detail})" if detail else ""
        print(f"[{status}] {name}{suffix}")
    print(f"\nTotal: {len(checks)} checks, {len(failed)} failed.")
    return 1 if failed else 0


def main() -> int:
    if "--selftest" in sys.argv:
        return run_selftest()
    if os.name != "nt":
        print("This monitor only runs on Windows.", file=sys.stderr)
        return 1

    mutex = acquire_single_instance_mutex()
    if mutex is None:
        return 0
    try:
        app = RamMonitorApp()
        app.run()
    finally:
        ctypes.windll.kernel32.CloseHandle(mutex)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
