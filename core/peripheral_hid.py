"""第三方外设电量读取（雷柏 / 英菲克 / 北通）。

这类设备通过 2.4G 接收器的 HID 输入报告上报电量，没有统一的规范，
只能按厂商的报告格式逐个解析。匹配条件来自实测的 VID/PID/usage。

报告格式（均为输入报告，首字节可能是 Report ID）：
  雷柏    0x07 开头，byte8 = 电量，byte7 == 2 表示充电，byte18 bit7 = 连接
  英菲克  0x76 0x41 开头，byte+3 = 电量，byte+2 = 状态（1 放电 / 3 充电）
  北通    两种：0x04 开头且长度 >= 24（byte23 为原始值 0~120，80 表示断开）
               或 0x02 0x15 开头（byte+2 = 电量，byte+4 低 4 位非零表示充电）
"""

from __future__ import annotations

import time
from dataclasses import dataclass

VID_RAPOO = 9390    # 0x24AE
VID_INPHIC = 7511   # 0x1D57
VID_BETOP = 8380    # 0x20BC

BETOP_RAW_MAX = 120
BETOP_OFFLINE_RAW = 80

VENDOR_USAGE_PAGE = 0xFF00


@dataclass
class HidBattery:
    name: str
    vid: int
    pid: int
    pct: int
    charging: bool | None = None
    source: str = "hid"


def parse_rapoo(report: bytes) -> dict | None:
    for off in (0, 1):
        if len(report) < off + 19 or report[off] != 0x07:
            continue
        linked = bool(report[off + 18] & 0x80)
        pct = report[off + 8]
        if pct == 0 or pct > 100:
            return {"linked": linked}
        charging = None
        if report[off + 7] == 0x02:
            charging = True
        elif pct >= 100:
            charging = False
        return {"linked": linked, "percent": pct, "charging": charging}
    return None


def parse_inphic(report: bytes) -> dict | None:
    off = 1 if (len(report) > 0 and report[0] == 0x03) else 0
    if len(report) < off + 4 or report[off] != 0x76 or report[off + 1] != 0x41:
        return None
    pct = report[off + 3]
    if pct > 100:
        return None
    state = report[off + 2]
    charging = True if state == 0x03 else (False if state == 0x01 else None)
    return {"linked": True, "percent": pct, "charging": charging}


def parse_betop(report: bytes) -> dict | None:
    for off in (0, 1):
        if len(report) >= off + 24 and report[off] == 0x04:
            raw = report[off + 23]
            if raw == 0 or raw > BETOP_RAW_MAX:
                return None
            if raw == BETOP_OFFLINE_RAW:
                return {"linked": False}
            pct = round(raw * 100 / BETOP_RAW_MAX)
            # 该格式不含充电信息
            return {"linked": True, "percent": pct, "charging": None}
        if len(report) >= off + 5 and report[off] == 0x02 and report[off + 1] == 0x15:
            pct = report[off + 2]
            if pct == 0 or pct > 100:
                return None
            charging = True if (report[off + 4] & 0x0F) else None
            return {"linked": True, "percent": pct, "charging": charging}
    return None


# (名称, 匹配函数, 解析函数)
MATCHERS = [
    (
        "雷柏",
        lambda d: d.get("vendor_id") == VID_RAPOO
        and d.get("usage_page") == VENDOR_USAGE_PAGE
        and d.get("usage") == 1,
        parse_rapoo,
    ),
    (
        "英菲克",
        lambda d: d.get("vendor_id") == VID_INPHIC
        and d.get("usage_page") == VENDOR_USAGE_PAGE,
        parse_inphic,
    ),
    (
        "北通",
        lambda d: d.get("vendor_id") == VID_BETOP,
        parse_betop,
    ),
]


def _read_reports(path: bytes, parser, seconds: float = 1.5) -> dict | None:
    """打开设备连读若干包输入报告，直到解析出电量。"""
    import hid

    dev = hid.device()
    try:
        dev.open_path(path)
        dev.set_nonblocking(1)
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            data = dev.read(64, timeout=60)
            if not data:
                continue
            res = parser(bytes(data))
            if res is None:
                continue
            if res.get("percent") is not None:
                return res
            if res.get("linked") is False:
                return {"linked": False}
    except Exception:
        return None
    finally:
        try:
            dev.close()
        except Exception:
            pass
    return None


def read_all(seconds: float = 1.5) -> list[HidBattery]:
    """枚举所有 HID 设备，对匹配到的尝试读取电量。"""
    import hid

    out: list[HidBattery] = []
    try:
        devices = hid.enumerate()
    except Exception:
        return out

    seen: set[bytes] = set()
    for d in devices:
        for label, match, parser in MATCHERS:
            try:
                if not match(d):
                    continue
            except Exception:
                continue
            path = d.get("path")
            if not path or path in seen:
                continue
            seen.add(path)
            res = _read_reports(path, parser, seconds)
            if not res or not res.get("linked", True):
                continue
            pct = res.get("percent")
            if pct is None:
                continue
            name = d.get("product_string") or label
            out.append(
                HidBattery(
                    name=name,
                    vid=d.get("vendor_id", 0),
                    pid=d.get("product_id", 0),
                    pct=pct,
                    charging=res.get("charging"),
                    source=f"hid:{label}",
                )
            )
            break

    out.sort(key=lambda b: b.pct, reverse=True)
    return out
