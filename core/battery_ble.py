"""通用蓝牙 BLE 电量读取。

标准 BLE 设备通过 GATT 暴露电池信息：
  服务 0000180F（Battery Service）
  特征 00002A19（Battery Level，单字节 0-100）

只对 BLE 设备有效。经典蓝牙（BTHENUM，例如走 HFP 的耳机）没有这个服务，
需要厂商私有协议，不在本模块范围内。
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field

BATTERY_SERVICE = "0000180f"
BATTERY_LEVEL_CHAR = "00002a19"

# 连接已配对设备会唤醒它，所以结果要缓存
CACHE_TTL = 300.0
_connect_timeout = 5.0

# 只尝试最可能的几个，避免扫描一次拖太久
MAX_PROBES = 3


@dataclass
class BleBattery:
    address: str
    name: str
    pct: int
    charging: bool | None = None
    read_at: float = field(default_factory=time.time)


_cache: dict[str, tuple[float, BleBattery | None]] = {}


def paired_ble_addresses(timeout_s: float = 8.0) -> list[tuple[str, str]]:
    """从 PnP 取已配对的 BLE 设备，返回 (MAC, 名称)。

    只探测已配对的设备 —— 未配对的连上去必然失败，白白等超时。
    """
    import re
    import subprocess

    ps = (
        "Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue |"
        "Where-Object { $_.InstanceId -like 'BTHLE\\DEV_*' } |"
        "ForEach-Object { \"$($_.FriendlyName)`t$($_.InstanceId)\" }"
    )
    out: list[tuple[str, str]] = []
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True,
            text=True,
            encoding="gbk",
            errors="replace",
            timeout=timeout_s,
            creationflags=0x08000000,
        )
        for line in (res.stdout or "").splitlines():
            if "\t" not in line:
                continue
            name, _, inst = line.partition("\t")
            m = re.search(r"DEV_([0-9A-Fa-f]{12})", inst)
            if not m:
                continue
            raw = m.group(1).upper()
            mac = ":".join(raw[i : i + 2] for i in range(0, 12, 2))
            nm = name.strip() or mac
            if (mac, nm) not in out:
                out.append((mac, nm))
    except Exception:
        return []
    return out


async def _read_one(address: str, name: str) -> BleBattery | None:
    from bleak import BleakClient

    try:
        async with BleakClient(address, timeout=_connect_timeout) as client:
            for svc in client.services:
                if not svc.uuid.lower().startswith(BATTERY_SERVICE):
                    continue
                for ch in svc.characteristics:
                    if not ch.uuid.lower().startswith(BATTERY_LEVEL_CHAR):
                        continue
                    raw = await client.read_gatt_char(ch)
                    if not raw:
                        continue
                    pct = int(raw[0])
                    if 0 <= pct <= 100:
                        return BleBattery(address=address, name=name, pct=pct)
    except Exception:
        return None
    return None


async def scan(timeout: float = 6.0) -> list[tuple[str, str]]:
    """扫描当前在广播的 BLE 设备，返回 (address, name)。"""
    from bleak import BleakScanner

    found: dict[str, str] = {}

    def on_detect(dev, adv) -> None:
        nm = dev.name or (adv.local_name if adv else None)
        if nm:
            found[dev.address] = nm

    async with BleakScanner(on_detect):
        await asyncio.sleep(timeout)

    return list(found.items())


async def read_all(timeout: float = 5.0, limit: int = MAX_PROBES) -> list[BleBattery]:
    """读已配对且当前在广播的 BLE 设备的电量。

    已配对但关机的设备连不上，白白等超时，所以先扫描取交集。
    """
    paired = paired_ble_addresses()
    if not paired:
        return []

    broadcasting = {addr.upper(): name for addr, name in await scan(timeout)}
    now = time.time()
    out: list[BleBattery] = []
    todo: list[tuple[str, str]] = []

    for mac, name in paired:
        hit = _cache.get(mac)
        if hit and now - hit[0] < CACHE_TTL:
            if hit[1] is not None:
                out.append(hit[1])
            continue
        if mac.upper() in broadcasting:
            todo.append((mac, broadcasting[mac.upper()] or name))

    for mac, name in todo[:limit]:
        bat = await _read_one(mac, name)
        _cache[mac] = (now, bat)
        if bat is not None:
            out.append(bat)

    out.sort(key=lambda b: b.pct, reverse=True)
    return out


def read_all_sync(timeout: float = 6.0, limit: int = 8) -> list[BleBattery]:
    """同步封装，方便在非 async 环境调用。"""
    try:
        return asyncio.run(read_all(timeout, limit))
    except Exception:
        return []
