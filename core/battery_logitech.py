"""罗技 G502 电量读取（HID++ 2.0）。

走接收器的 vendor HID 接口，长报文 report 0x11，20 字节。
电量特征按 0x1004(统一电量) -> 0x1000(电量状态) -> 0x1001(电压) 顺序降级。
G502 用的是 AA 干电池，只能走电压换算，误差约 ±8%。
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, replace
from pathlib import Path

import hid

LOGITECH_VID = 0x046D

def _cache_path() -> Path:
    """缓存写到 LOCALAPPDATA，避免打包成 exe 后落到临时解压目录。"""
    base = os.environ.get("LOCALAPPDATA")
    root = Path(base) if base else Path.home()
    d = root / "HaloPixelBar"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except Exception:
        return Path.home() / "HaloPixelBar_cache.json"
    return d / "cache_logi.json"


_CACHE_FILE = _cache_path()


def _save_cache(pct: int, source: str, mv: int | None) -> None:
    try:
        _CACHE_FILE.write_text(
            json.dumps({"pct": pct, "source": source, "mv": mv, "ts": time.time()}),
            encoding="utf-8",
        )
    except Exception:
        pass


def _load_cache(max_age: float = 3600.0) -> dict | None:
    try:
        data = json.loads(_CACHE_FILE.read_text(encoding="utf-8"))
        if time.time() - float(data.get("ts", 0)) < max_age:
            return data
    except Exception:
        pass
    return None

REPORT_LONG = 0x11
SW_ID_MIN = 0x0A
SW_ID_MAX = 0x0F

_swid = SW_ID_MIN


def _next_swid() -> int:
    """swId 逐次轮换。固定 swId 会让上一轮的迟到响应串到本轮请求上。"""
    global _swid
    cur = _swid
    _swid = SW_ID_MIN + (cur - SW_ID_MIN + 1) % (SW_ID_MAX - SW_ID_MIN + 1)
    return cur


def drain(dev: hid.device, rounds: int = 4) -> None:
    """清空接收缓冲，丢弃上一次请求的残留响应。"""
    for _ in range(rounds):
        if not dev.read(20, timeout_ms=15):
            break

FEAT_ROOT = 0x0000
FEAT_BATTERY_STATUS = 0x1000
FEAT_BATTERY_VOLTAGE = 0x1001
FEAT_UNIFIED_BATTERY = 0x1004

ERROR_CODES = {
    0x01: "未知",
    0x02: "无效参数",
    0x03: "不支持",
    0x04: "设备忙",
    0x05: "无效参数",
    0x06: "不支持",
    0x07: "无效参数",
    0x08: "槽位为空",
    0x09: "设备休眠/超出范围",
}

# 单节碱性 AA 放电曲线 (mV, %)，用于电压换算
ALKALINE_CURVE = [
    (1620, 100), (1560, 96), (1500, 88), (1450, 77),
    (1400, 63), (1350, 50), (1300, 36), (1250, 24),
    (1200, 14), (1150, 7), (1100, 2), (1000, 0),
]

# 单节镍氢曲线 (mV, %)，满电平台低、末段更陡
NIMH_CURVE = [
    (1450, 100), (1400, 95), (1350, 85), (1300, 70),
    (1250, 50), (1200, 30), (1150, 12), (1100, 3), (1000, 0),
]

# 单节锂电池曲线 (mV, %)，按 G HUB 读数校准：4000~4020mV 对应 82%
LITHIUM_CURVE = [
    (4200, 100), (4100, 92), (4000, 82), (3900, 70),
    (3800, 58), (3700, 45), (3600, 32), (3500, 20),
    (3400, 10), (3300, 4), (3000, 0),
]


def pick_curve(mv: int) -> list[tuple[int, int]]:
    """按电压量级自动判断电池体系。"""
    if mv > 3000:
        return LITHIUM_CURVE
    if mv > 1900:
        return [(v * 2, p) for v, p in ALKALINE_CURVE]
    return ALKALINE_CURVE


def voltage_to_pct(mv: int, curve: list[tuple[int, int]] | None = None) -> int:
    pts = curve or pick_curve(mv)
    if mv >= pts[0][0]:
        return pts[0][1]
    if mv <= pts[-1][0]:
        return pts[-1][1]
    for (v_hi, p_hi), (v_lo, p_lo) in zip(pts, pts[1:]):
        if v_lo <= mv <= v_hi:
            span = v_hi - v_lo
            if span <= 0:
                return p_lo
            ratio = (mv - v_lo) / span
            return int(round(p_lo + (p_hi - p_lo) * ratio))
    return 0


@dataclass
class LogiBattery:
    path: bytes
    device_index: int
    pct: int
    source: str          # unified / status / voltage
    charging: bool = False
    raw: bytes = b""
    voltage_mv: int | None = None
    status_text: str = ""
    device_name: str = ""
    usage: int = 0


def _request(
    dev: hid.device,
    device_index: int,
    feature_index: int,
    function: int,
    params: bytes = b"",
    timeout_ms: int = 400,
) -> tuple[bytes | None, int | None]:
    """发送 HID++ 请求，返回 (payload, error_code)。"""
    swid = _next_swid()
    buf = bytearray(20)
    buf[0] = REPORT_LONG
    buf[1] = device_index
    buf[2] = feature_index
    buf[3] = (function << 4) | swid
    for i, b in enumerate(params[:16]):
        buf[4 + i] = b
    if dev.write(bytes(buf)) < 0:
        return None, -1

    deadline = time.monotonic() + timeout_ms / 1000.0
    while time.monotonic() < deadline:
        resp = dev.read(20, timeout_ms=60)
        if not resp:
            continue
        if len(resp) < 4 or resp[0] != REPORT_LONG:
            continue
        if resp[1] != device_index:
            continue
        if resp[2] == 0xFF:  # 错误帧
            return None, resp[6] if len(resp) > 6 else -1
        if resp[2] != feature_index:
            continue
        if (resp[3] & 0x0F) != swid:  # 只接受本轮请求的响应
            continue
        if (resp[3] >> 4) == 0x8:
            return None, -1
        return bytes(resp[4:]), None
    return None, -2


def _feature_index(
    dev: hid.device, device_index: int, feature_id: int, attempts: int = 2
) -> int | None:
    """查询特征的索引号。G HUB 会与本进程争用通道，单次查询可能超时，需重试。"""
    params = bytes([(feature_id >> 8) & 0xFF, feature_id & 0xFF])
    for i in range(attempts):
        payload, err = _request(
            dev, device_index, FEAT_ROOT, 0x00, params, timeout_ms=600
        )
        if payload is not None:
            return payload[0] or None
        if i + 1 < attempts:
            drain(dev)
    return None


def _device_name(dev: hid.device, device_index: int) -> str:
    idx = _feature_index(dev, device_index, 0x0005)
    if not idx:
        return ""
    payload, err = _request(dev, device_index, idx, 0x00)
    if err or not payload:
        return ""
    length = payload[0]
    raw = payload[1:1 + max(0, min(length, 15))]
    try:
        return raw.decode("utf-8", errors="ignore").strip("\x00")
    except Exception:
        return ""


def read_device(
    dev: hid.device,
    path: bytes,
    device_index: int,
    curve: list[tuple[int, int]] | None = None,
) -> LogiBattery | None:
    name = _device_name(dev, device_index)

    # 1) 统一电量，直接给百分比
    idx = _feature_index(dev, device_index, FEAT_UNIFIED_BATTERY)
    if idx:
        payload, err = _request(dev, device_index, idx, 0x01)
        if not err and payload and len(payload) >= 3:
            pct = payload[0]
            if 0 <= pct <= 100:
                charging = payload[2] in (1, 2) if len(payload) > 2 else False
                return LogiBattery(
                    path=path, device_index=device_index, pct=pct,
                    source="unified", charging=charging, raw=payload,
                    device_name=name,
                )

    # 2) 电量状态
    idx = _feature_index(dev, device_index, FEAT_BATTERY_STATUS)
    if idx:
        payload, err = _request(dev, device_index, idx, 0x00)
        if not err and payload and len(payload) >= 2:
            pct = payload[0]
            level = payload[1]
            if 0 <= pct <= 100:
                text = {0: "CRIT", 1: "LOW", 2: "GOOD", 3: "FULL"}.get(level, "")
                return LogiBattery(
                    path=path, device_index=device_index, pct=pct,
                    source="status", raw=payload, status_text=text,
                    device_name=name,
                )

    # 3) 电压换算
    idx = _feature_index(dev, device_index, FEAT_BATTERY_VOLTAGE)
    if idx:
        payload, err = _request(dev, device_index, idx, 0x00)
        if not err and payload and len(payload) >= 2:
            mv = (payload[0] << 8) | payload[1]
            if 500 < mv < 5000:
                return LogiBattery(
                    path=path, device_index=device_index,
                    pct=voltage_to_pct(mv, curve), source="voltage",
                    raw=payload, voltage_mv=mv, device_name=name,
                )
    return None


def candidate_interfaces() -> list[dict]:
    """列出可能是 HID++ 通道的接口。"""
    out = []
    for d in hid.enumerate(LOGITECH_VID, 0):
        up = d.get("usage_page", 0)
        if up >= 0xFF00:
            out.append(d)
    return out


def probe(device_indexes: tuple[int, ...] = (1, 2, 0xFF), timeout_ms: int = 300) -> list[LogiBattery]:
    """遍历候选接口与配对槽位，返回所有能读出电量的设备。

    先做可写性探测：同一物理接收器有多个 vendor collection，
    只有其中一个接受 HID++ 长报文写入（实测 C539 为 usage=0x0002）。
    """
    found: list[LogiBattery] = []

    for info in candidate_interfaces():
        path = info["path"]
        dev = hid.device()
        try:
            dev.open_path(path)
        except Exception:
            continue
        try:
            hello = bytearray(20)
            hello[0] = REPORT_LONG
            hello[1] = 0xFF
            hello[2] = FEAT_ROOT
            hello[3] = _next_swid()
            if dev.write(bytes(hello)) < 0:
                continue
            drain(dev)
            for di in device_indexes:
                idx = _feature_index(dev, di, FEAT_BATTERY_VOLTAGE)
                if not idx:
                    idx = _feature_index(dev, di, FEAT_BATTERY_STATUS)
                if not idx:
                    continue
                result = read_device(dev, path, di)
                if result:
                    result.usage = info.get("usage", 0)
                    found.append(result)
                    break
        finally:
            try:
                dev.close()
            except Exception:
                pass
    return found


def read() -> LogiBattery | None:
    items = probe()
    return items[0] if items else None


class LogiReader:
    """保持句柄与特征索引的连接器，适合定时轮询。

    首次 connect 需要几秒（遍历接口与槽位），之后每次 read 在百毫秒内。
    """

    def __init__(self) -> None:
        self.dev: hid.device | None = None
        self.slot: int = 1
        self.path: bytes | None = None
        self.unified_feat: int | None = None
        self.status_feat: int | None = None
        self.voltage_feat: int | None = None
        self.device_name: str = ""
        self._cache: tuple[float, LogiBattery] | None = None
        self.cache_ttl: float = 600.0

    def close(self) -> None:
        if self.dev is not None:
            try:
                self.dev.close()
            except Exception:
                pass
        self.dev = None

    def connect(self) -> bool:
        self.close()
        for info in candidate_interfaces():
            dev = hid.device()
            try:
                dev.open_path(info["path"])
            except Exception:
                continue

            hello = bytearray(20)
            hello[0] = REPORT_LONG
            hello[1] = 0xFF
            hello[2] = FEAT_ROOT
            hello[3] = _next_swid()
            if dev.write(bytes(hello)) < 0:
                try:
                    dev.close()
                except Exception:
                    pass
                continue
            drain(dev)

            for di in (1, 2, 0xFF):
                unified = _feature_index(dev, di, FEAT_UNIFIED_BATTERY, attempts=1)
                status = _feature_index(dev, di, FEAT_BATTERY_STATUS, attempts=1)
                voltage = _feature_index(dev, di, FEAT_BATTERY_VOLTAGE, attempts=1)
                if unified or status or voltage:
                    self.dev = dev
                    self.slot = di
                    self.path = info["path"]
                    self.unified_feat = unified
                    self.status_feat = status
                    self.voltage_feat = voltage
                    self.device_name = _device_name(dev, di)
                    return True
            try:
                dev.close()
            except Exception:
                pass
        return False

    def _read_once(self) -> LogiBattery | None:
        assert self.dev is not None
        if self.unified_feat:
            payload, err = _request(self.dev, self.slot, self.unified_feat, 0x01)
            if not err and payload and len(payload) >= 3 and 0 <= payload[0] <= 100:
                return LogiBattery(
                    path=self.path or b"", device_index=self.slot, pct=payload[0],
                    source="unified", charging=payload[2] in (1, 2),
                    raw=payload, device_name=self.device_name,
                )
        if self.status_feat:
            payload, err = _request(self.dev, self.slot, self.status_feat, 0x00)
            if not err and payload and len(payload) >= 2 and 0 <= payload[0] <= 100:
                return LogiBattery(
                    path=self.path or b"", device_index=self.slot, pct=payload[0],
                    source="status", raw=payload,
                    status_text={0: "CRIT", 1: "LOW", 2: "GOOD", 3: "FULL"}.get(payload[1], ""),
                    device_name=self.device_name,
                )
        if self.voltage_feat:
            # 锂电在负载下电压会抖动 ±20mV，多次采样取中位数
            samples: list[tuple[int, int]] = []
            for _ in range(3):
                payload, err = _request(self.dev, self.slot, self.voltage_feat, 0x00)
                if not err and payload and len(payload) >= 2:
                    mv = (payload[0] << 8) | payload[1]
                    if 500 < mv < 5000:
                        # 第三字节 flags：bit7 = 充电中
                        flags = payload[2] if len(payload) > 2 else 0
                        samples.append((mv, flags))
                time.sleep(0.02)
            if samples:
                samples.sort(key=lambda x: x[0])
                mv, flags = samples[len(samples) // 2]
                return LogiBattery(
                    path=self.path or b"", device_index=self.slot,
                    pct=voltage_to_pct(mv), source="voltage",
                    charging=bool(flags & 0x80),
                    raw=bytes([(mv >> 8) & 0xFF, mv & 0xFF, flags]),
                    voltage_mv=mv, device_name=self.device_name,
                )
        return None

    def read(self) -> LogiBattery | None:
        for _ in range(2):
            if self.dev is None and not self.connect():
                break
            try:
                result = self._read_once()
            except Exception:
                result = None
            if result:
                self._cache = (time.monotonic(), result)
                _save_cache(result.pct, result.source, result.voltage_mv)
                return result
            self.close()

        # 鼠标深度休眠时查询会超时，沿用最后一次已知值
        if self._cache and time.monotonic() - self._cache[0] < self.cache_ttl:
            return replace(self._cache[1], source=self._cache[1].source + "+cached")

        disk = _load_cache()
        if disk:
            return LogiBattery(
                path=b"", device_index=0, pct=int(disk["pct"]),
                source=str(disk.get("source", "voltage")) + "+disk",
                voltage_mv=disk.get("mv"),
            )
        return None
