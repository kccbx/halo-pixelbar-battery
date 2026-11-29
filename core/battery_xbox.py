"""Xbox 手柄电量读取（XInput 1.4）。

XInput 只提供 4 档电量：EMPTY / LOW / MEDIUM / FULL。
没有百分比接口，百分比按档位映射，仅作展示用。
"""

from __future__ import annotations

import ctypes
import subprocess
import time
from ctypes import wintypes
from dataclasses import dataclass

ERROR_SUCCESS = 0
ERROR_DEVICE_NOT_CONNECTED = 1167

BATTERY_DEVTYPE_GAMEPAD = 0x00

# Windows 蓝牙设备电池属性集，与「设置 > 蓝牙和其他设备」显示同源
PNP_BATTERY_KEY = "{104EA319-6EE2-4701-BD47-8DDBF425BBE5} 2"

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


def read_ble_pct(timeout_s: float = 8.0) -> tuple[int | None, bool]:
    """返回 (电量百分比, 设备是否还在系统里)。

    手柄真断开时 BTHLE 设备会从 PnP 列表中消失，据此区分休眠与断开：
    设备在但读不到电量 = 休眠，可以沿用缓存；设备不在 = 已断开，必须清零。
    """
    global _ble_cache

    ps = (
        f"$k='{PNP_BATTERY_KEY}';"
        "Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue |"
        "Where-Object { $_.InstanceId -like 'BTHLE*' } |"
        "ForEach-Object {"
        "  $b = Get-PnpDeviceProperty -InstanceId $_.InstanceId -KeyName $k -ErrorAction SilentlyContinue;"
        "  \"$($_.FriendlyName)`t$($b.Data)\""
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

    present = False
    for line in ((out.stdout if out else "") or "").splitlines():
        if "\t" not in line:
            continue
        name, _, val = line.partition("\t")
        nm = name.strip()
        low = nm.lower()
        if "xbox" not in low and "controller" not in low and "手柄" not in nm:
            continue
        present = True
        try:
            pct = int(val.strip())
        except ValueError:
            continue
        if 0 <= pct <= 100:
            _ble_cache = (time.monotonic(), pct)
            return pct, True

    return None, present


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
    if b.battery_type == 0x00:
        # 已连接但 XInput 拿不到电量（蓝牙典型情况），走系统电池属性补齐
        pct, _ = read_ble_pct()
        if pct is not None:
            b.pct = pct
            b.battery_level = pct_to_level(pct)
            b.level_name = BATTERY_LEVEL[b.battery_level]
            b.type_name = "BLE"
            b.source = "ble"
    return b
