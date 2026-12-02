"""Xbox 手柄电量读取（XInput 1.4）。

XInput 只提供 4 档电量：EMPTY / LOW / MEDIUM / FULL。
没有百分比接口，百分比按档位映射，仅作展示用。
"""

from __future__ import annotations

import ctypes
import re
import subprocess
import time
from ctypes import wintypes
from dataclasses import dataclass

ERROR_SUCCESS = 0
ERROR_DEVICE_NOT_CONNECTED = 1167

BATTERY_DEVTYPE_GAMEPAD = 0x00

# Windows 蓝牙设备电池属性集，与「设置 > 蓝牙和其他设备」显示同源
PNP_BATTERY_KEY = "{104EA319-6EE2-4701-BD47-8DDBF425BBE5} 2"
PNP_LAST_UPDATE_KEY = "{104EA319-6EE2-4701-BD47-8DDBF425BBE5} 7"

# 电池属性的最后更新时间超过这个秒数，就认为设备已经不在线。
#
# 注意 Windows 并不会定期刷新这个属性，只在设备重连、打开系统蓝牙设置页
# 这类事件时写一次。取太短会把「好好连着但属性没动」误判成断开，所以放到
# 2 小时 —— 仍能拦住关机后残留几十小时的旧值。
BLE_STALE_SECONDS = 7200.0

# Xbox One / Series / Elite 的真实 USB PID。
# 0x028E 是 Xbox 360 手柄，也是各类虚拟手柄驱动（Steam、ViGEm）惯用的模拟 ID，
# 不能据此认为实体手柄插着 USB。
REAL_XBOX_USB_PIDS = frozenset({
    "02D1", "02DD", "02E0", "02E3", "02EA", "02FD",
    "0B00", "0B01", "0B02", "0B05", "0B0A", "0B0B", "0B12", "0B13", "0B20",
})

_usb_cache: tuple[float, bool] | None = None
_USB_CACHE_TTL = 20.0

# read_ble_pct 每次要起一次 PowerShell，开销 3 秒以上，缓存一下
_ble_read_cache: tuple[float, tuple[int | None, bool]] | None = None
_BLE_READ_TTL = 60.0

BATTERY_TYPE = {
    0x00: "DISCONNECTED",
    0x01: "WIRED",
    0x02: "ALKALINE",
    0x03: "NIMH",
}

BATTERY_LEVEL = {
    0x00: "EMPTY",
    0x01: "LOW",
    0x02: "MEDIUM",
    0x03: "FULL",
}

# 档位 -> 展示百分比。区间取各档中位，FULL 计 100。
LEVEL_TO_PCT = {
    0x00: 5,
    0x01: 25,
    0x02: 60,
    0x03: 100,
}


class XINPUT_GAMEPAD(ctypes.Structure):
    _fields_ = [
        ("wButtons", wintypes.WORD),
        ("bLeftTrigger", ctypes.c_ubyte),
        ("bRightTrigger", ctypes.c_ubyte),
        ("sThumbLX", ctypes.c_short),
        ("sThumbLY", ctypes.c_short),
        ("sThumbRX", ctypes.c_short),
        ("sThumbRY", ctypes.c_short),
    ]


class XINPUT_STATE(ctypes.Structure):
    _fields_ = [
        ("dwPacketNumber", wintypes.DWORD),
        ("Gamepad", XINPUT_GAMEPAD),
    ]


class XINPUT_BATTERY_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BatteryType", ctypes.c_ubyte),
        ("BatteryLevel", ctypes.c_ubyte),
    ]


@dataclass
class XboxBattery:
    slot: int
    battery_type: int
    battery_level: int
    type_name: str
    level_name: str
    pct: int
    wired: bool
    source: str = "xinput"
    charging: bool = False

    @property
    def connected(self) -> bool:
        return True


def pct_to_level(pct: int) -> int:
    if pct <= 10:
        return 0
    if pct <= 30:
        return 1
    if pct <= 70:
        return 2
    return 3


_ble_cache: tuple[float, int] | None = None
BLE_CACHE_TTL = 180.0


def _parse_pnp_time(text: str) -> float | None:
    """解析 PnP 属性里的时间字符串，返回 Unix 时间戳。"""
    from datetime import datetime

    for fmt in ("%m/%d/%Y %H:%M:%S", "%Y/%m/%d %H:%M:%S", "%m/%d/%Y %H:%M"):
        try:
            return datetime.strptime(text, fmt).timestamp()
        except ValueError:
            continue
    return None


def usb_xbox_connected(timeout_s: float = 8.0) -> bool:
    """USB 上有没有真实的 Xbox 手柄（排除虚拟驱动模拟出来的 360 手柄）。

    XInput 会被 Steam / ViGEm 之类的虚拟设备占用并谎报 WIRED，
    必须回到 USB 设备列表验证，否则一直接着一个假手柄。
    """
    global _usb_cache
    if _usb_cache and time.monotonic() - _usb_cache[0] < _USB_CACHE_TTL:
        return _usb_cache[1]

    ps = (
        "Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue |"
        "Where-Object { $_.InstanceId -like 'USB\\VID_045E&PID_*' } |"
        "ForEach-Object { $_.InstanceId }"
    )
    result = False
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True,
            text=True,
            encoding="gbk",
            errors="replace",
            timeout=timeout_s,
            creationflags=0x08000000,
        )
        for line in (out.stdout or "").splitlines():
            m = re.search(r"PID_([0-9A-Fa-f]{4})", line)
            if m and m.group(1).upper() in REAL_XBOX_USB_PIDS:
                result = True
                break
    except Exception:
        # 查询失败时宁可相信 XInput，避免误判成断开
        return True

    _usb_cache = (time.monotonic(), result)
    return result


def read_ble_pct(timeout_s: float = 20.0) -> tuple[int | None, bool]:
    """返回 (电量百分比, 设备是否还在系统里)。

    手柄真断开时 BTHLE 设备会从 PnP 列表中消失，据此区分休眠与断开：
    设备在但读不到电量 = 休眠，可以沿用缓存；设备不在 = 已断开，必须清零。

    查询前先按名称过滤，只对 Xbox/手柄设备取属性 —— 逐个遍历所有 BTHLE
    子服务会让 PowerShell 跑十几秒，直接撞上超时。
    """
    global _ble_cache, _ble_read_cache

    if _ble_read_cache and time.monotonic() - _ble_read_cache[0] < _BLE_READ_TTL:
        return _ble_read_cache[1]

    ps = (
        f"$k='{PNP_BATTERY_KEY}';$t='{PNP_LAST_UPDATE_KEY}';"
        "Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue |"
        "Where-Object { $_.InstanceId -like 'BTHLE\\DEV_*' -and "
        "$_.FriendlyName -match 'Xbox|手柄|Controller' } |"
        "ForEach-Object {"
        "  $b = Get-PnpDeviceProperty -InstanceId $_.InstanceId -KeyName $k -ErrorAction SilentlyContinue;"
        "  $u = Get-PnpDeviceProperty -InstanceId $_.InstanceId -KeyName $t -ErrorAction SilentlyContinue;"
        "  \"$($_.FriendlyName)`t$($b.Data)`t$($u.Data)\""
        "}"
    )
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True,
            text=True,
            encoding="gbk",
            errors="replace",
            timeout=timeout_s,
            creationflags=0x08000000,
        )
    except Exception:
        out = None

    now = time.time()
    present = False
    for line in ((out.stdout if out else "") or "").splitlines():
        if "\t" not in line:
            continue
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        nm = parts[0].strip()
        low = nm.lower()
        if "xbox" not in low and "controller" not in low and "手柄" not in nm:
            continue

        # 第三列是电池属性的最后更新时间，太久没动说明设备已离线
        if len(parts) >= 3 and parts[2].strip():
            stamp = _parse_pnp_time(parts[2].strip())
            if stamp is not None and now - stamp > BLE_STALE_SECONDS:
                continue

        present = True
        try:
            pct = int(parts[1].strip())
        except ValueError:
            continue
        if 0 <= pct <= 100:
            _ble_cache = (time.monotonic(), pct)
            result = (pct, True)
            _ble_read_cache = (time.monotonic(), result)
            return result

    result = (None, present)
    _ble_read_cache = (time.monotonic(), result)
    return result


_dll = None
_loaded = False


def _load() -> ctypes.WinDLL | None:
    global _dll, _loaded
    if _loaded:
        return _dll
    _loaded = True
    for name in ("xinput1_4.dll", "xinput1_3.dll", "xinput9_1_0.dll"):
        try:
            lib = ctypes.WinDLL(name)
        except OSError:
            continue
        try:
            lib.XInputGetState.argtypes = [wintypes.DWORD, ctypes.POINTER(XINPUT_STATE)]
            lib.XInputGetState.restype = wintypes.DWORD
            if hasattr(lib, "XInputGetBatteryInformation"):
                lib.XInputGetBatteryInformation.argtypes = [
                    wintypes.DWORD,
                    ctypes.c_ubyte,
                    ctypes.POINTER(XINPUT_BATTERY_INFORMATION),
                ]
                lib.XInputGetBatteryInformation.restype = wintypes.DWORD
        except AttributeError:
            continue
        _dll = lib
        break
    return _dll


def available() -> bool:
    return _load() is not None


def read_all() -> list[XboxBattery]:
    """扫描 4 个 XInput 槽位，返回已连接手柄的电量。"""
    lib = _load()
    if lib is None:
        return []

    out: list[XboxBattery] = []
    for slot in range(4):
        state = XINPUT_STATE()
        if lib.XInputGetState(slot, ctypes.byref(state)) != ERROR_SUCCESS:
            continue

        info = XINPUT_BATTERY_INFORMATION()
        rc = ERROR_DEVICE_NOT_CONNECTED
        if hasattr(lib, "XInputGetBatteryInformation"):
            rc = lib.XInputGetBatteryInformation(
                slot, BATTERY_DEVTYPE_GAMEPAD, ctypes.byref(info)
            )
        if rc != ERROR_SUCCESS:
            # 连上了但读不到电量，按有线处理
            info.BatteryType = 0x01
            info.BatteryLevel = 0x03

        out.append(
            XboxBattery(
                slot=slot,
                battery_type=info.BatteryType,
                battery_level=info.BatteryLevel,
                type_name=BATTERY_TYPE.get(info.BatteryType, "?"),
                level_name=BATTERY_LEVEL.get(info.BatteryLevel, "?"),
                pct=LEVEL_TO_PCT.get(info.BatteryLevel, 0) if info.BatteryType else 0,
                wired=info.BatteryType == 0x01,
                # XInput 的 WIRED 表示走 USB，精英 2 接 USB 即在充电
                charging=info.BatteryType == 0x01,
            )
        )
    return out


def read() -> XboxBattery | None:
    """读手柄电量。以 XInput 槽位有无判定连接状态。

    Windows 断蓝牙后 PnP 里还会残留设备条目和最后一次电量，
    不能据此认为手柄在线，否则关了手柄还会一直显示旧值。
    """
    items = read_all()
    if not items:
        _ble_cache = None
        return None

    b = items[0]

    # 先看蓝牙属性里有没有新鲜数据。
    #
    # 只要蓝牙数据在有效期内，就说明手柄确实是蓝牙连着的，此时 XInput 报的
    # WIRED 必定来自虚拟手柄（Steam / ViGEm 挂的 360 模拟器）。这条判断不依赖
    # PowerShell 查询 USB，打包环境下更可靠。
    pct, _present = read_ble_pct()
    if pct is not None:
        b.pct = pct
        b.battery_level = pct_to_level(pct)
        b.level_name = BATTERY_LEVEL[b.battery_level]
        b.type_name = "BLE"
        b.wired = False
        b.charging = False
        b.source = "ble"
        return b

    # 蓝牙没有新鲜数据，按 XInput 自身的报告判断
    if b.battery_type == 0x01:
        if not usb_xbox_connected():
            return None
        return b

    if b.battery_type == 0x00:
        # 连上了但两边都拿不到电量
        b.pct = None
        b.charging = False
    return b
