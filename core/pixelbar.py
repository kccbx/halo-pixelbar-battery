"""音箱 HID 设备发现与帧编解码（只读部分，用于探活）。

协议来自社区实机校准：
  出帧 2E AA EC <cmd> <len_be16> <payload> <checksum> <pad>
  入帧 2F BB EC <cmd> <len_be16> <payload> <checksum> <pad>
  checksum = sum(帧[1:payload_end]) & 0xFF
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Iterable

import hid

VID = 0x2D99

# 已知型号。A160 是本机实测型号，A106 为社区协议文档的原型。
MODELS: dict[int, str] = {
    0xA106: "Halo PixelBar (A106)",
    0xA160: "Halo PixelBar (A160 · 强化版)",
}

VENDOR_USAGE_PAGE = 0xFF14
VENDOR_USAGE = 0x0001

REPORT_OUT = 0x2E
REPORT_IN = 0x2F

CMD_TEXT = 0xE8
CMD_DISPLAY = 0xEF
CMD_QUERY = 0xEE
CMD_UPLOAD = 0x17

MAX_PAYLOAD = 57


@dataclass
class Device:
    path: bytes
    pid: int
    usage_page: int
    usage: int
    interface: int
    product: str = ""
    _handle: object | None = field(default=None, repr=False)

    @property
    def model(self) -> str:
        return MODELS.get(self.pid, f"unknown ({self.pid:04X})")

    def open(self) -> None:
        dev = hid.device()
        dev.open_path(self.path)
        dev.set_nonblocking(0)
        self._handle = dev

    def close(self) -> None:
        if self._handle is not None:
            try:
                self._handle.close()
            finally:
                self._handle = None

    def __enter__(self) -> "Device":
        self.open()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ---- 收发 ----

    def send(self, cmd: int, payload: bytes = b"") -> None:
        if self._handle is None:
            raise RuntimeError("device not open")
        if len(payload) > MAX_PAYLOAD:
            raise ValueError(f"payload {len(payload)} > {MAX_PAYLOAD}")
        body = (
            bytes([0xAA, 0xEC, cmd])
            + bytes([(len(payload) >> 8) & 0xFF, len(payload) & 0xFF])
            + payload
        )
        frame = bytes([REPORT_OUT]) + body + bytes([sum(body) & 0xFF])
        frame += b"\x00" * (64 - len(frame))
        self._handle.write(frame)

    def recv(self, timeout_ms: int = 600) -> tuple[int, bytes] | tuple[None, None]:
        if self._handle is None:
            raise RuntimeError("device not open")
        deadline = time.monotonic() + timeout_ms / 1000.0
        while time.monotonic() < deadline:
            data = self._handle.read(64, timeout_ms=100)
            if not data:
                continue
            if data[0] != REPORT_IN:
                continue
            plen = (data[4] << 8) | data[5]
            return data[3], bytes(data[6:6 + plen])
        return None, None

    def recv_cmd(self, want: int, timeout_ms: int = 2000) -> bytes | None:
        """等待指定命令号的回包，丢弃其它命令的迟到响应。"""
        if self._handle is None:
            raise RuntimeError("device not open")
        deadline = time.monotonic() + timeout_ms / 1000.0
        while time.monotonic() < deadline:
            data = self._handle.read(64, timeout_ms=80)
            if not data:
                continue
            if data[0] != REPORT_IN or data[3] != want:
                continue
            plen = (data[4] << 8) | data[5]
            return bytes(data[6:6 + plen])
        return None


def enumerate_devices() -> list[Device]:
    """列出所有 2D99 设备接口。"""
    out: list[Device] = []
    for d in hid.enumerate(VID, 0):
        out.append(
            Device(
                path=d["path"],
                pid=d["product_id"],
                usage_page=d.get("usage_page", 0),
                usage=d.get("usage", 0),
                interface=d.get("interface_number", -1),
                product=d.get("product_string") or "",
            )
        )
    return out


def find_control_interface(devices: Iterable[Device] | None = None) -> Device | None:
    """定位像素屏控制接口：usage_page=0xFF14 且 usage=1。"""
    devs = list(devices) if devices is not None else enumerate_devices()
    for d in devs:
        if d.usage_page == VENDOR_USAGE_PAGE and d.usage == VENDOR_USAGE:
            return d
    # 退化：只要 vendor page 落在 0xFF1x 区间
    for d in devs:
        if 0xFF10 <= d.usage_page <= 0xFF1F:
            return d
    return None


def query_state(dev: Device, timeout_ms: int = 600) -> bytes | None:
    """只读查询当前显示状态（0xEE，空 payload）。不改动任何设置。"""
    dev.send(CMD_QUERY, b"")
    cmd, payload = dev.recv(timeout_ms)
    if cmd == CMD_QUERY:
        return payload
    return None


def describe_state(payload: bytes | None) -> str:
    """把 0xEE 回读翻译成人话。格式：00 <RGB 3B> 00 <mode> <param...> FF"""
    if not payload:
        return "无回读"
    if len(payload) < 6:
        return f"回读过短: {payload.hex(' ')}"
    rgb = payload[1:4]
    mode = payload[5]
    mode_name = {0x01: "场景", 0x02: "自定义文本", 0x03: "主题色"}.get(mode, f"未知({mode:02X})")
    return (
        f"mode={mode_name}  rgb=#{rgb.hex()}  "
        f"raw={payload.hex(' ')[:60]}"
    )


# ---------------------------------------------------------------- 位图上传

RECORD_HEADER = 5
RECORD_DATA = 128
RECORDS = 8
CHUNK = 50


def build_blob(bitmap: bytes, category: int, frame_gap: int = 0x0064) -> bytes:
    """1024 字节位图 -> 1064 字节线上格式。"""
    if len(bitmap) != 1024:
        raise ValueError(f"位图应为 1024 字节，实际 {len(bitmap)}")
    blob = bytearray()
    for i in range(RECORDS):
        blob += bytes(
            [category, 0x00, i, (frame_gap >> 8) & 0xFF, frame_gap & 0xFF]
        )
        blob += bitmap[i * RECORD_DATA:(i + 1) * RECORD_DATA]
    return bytes(blob)


def upload_bitmap(
    dev: "Device",
    bitmap: bytes,
    category: int = 2,
    option: int = 0,
    frame_gap: int = 0x0064,
    verbose: bool = False,
) -> bool:
    """上传单帧位图并切到该类别显示。

    注意：0x17 会写设备 SPI flash，不宜高频调用。
    """
    blob = build_blob(bitmap, category, frame_gap)

    # 1) 选上传目标，屏幕进入「图片上传中」
    dev.send(CMD_DISPLAY, bytes([0x01, 0x00, 0x00, 0x00, 0x00, 0x01, category, option, 0xFF]))
    time.sleep(0.05)

    # 2) 开始传输
    dev.send(CMD_UPLOAD, b"\x00\x00" + len(blob).to_bytes(4, "big"))
    resp = dev.recv_cmd(CMD_UPLOAD, 2000)
    if not resp or resp[0] != 0x00 or resp[1] != 0x01:
        if verbose:
            print(f"  [start 失败] resp={resp.hex(' ') if resp else None}")
        return False
    chunk_size = (resp[2] << 8) | resp[3] or CHUNK
    chunk_size = min(chunk_size, CHUNK)

    # 3) 分块传输
    seq = 0
    for off in range(0, len(blob), chunk_size):
        piece = blob[off:off + chunk_size]
        dev.send(CMD_UPLOAD, b"\x00\x02" + seq.to_bytes(2, "big") + piece)
        resp = dev.recv_cmd(CMD_UPLOAD, 2000)
        if resp is None:
            if verbose:
                print(f"  [第 {seq} 块无响应]")
            return False
        if resp[0] == 0x05:
            break
        seq += 1

    # 4) 结束
    dev.send(CMD_UPLOAD, b"\x00\x04")
    dev.recv_cmd(CMD_UPLOAD, 2000)

    # 5) 等固件提交 flash
    time.sleep(2.0)

    # 6) 显示该类别
    dev.send(CMD_DISPLAY, bytes([0x02, 0x00, 0x00, 0x00, 0x00, 0x01, category, option, 0xFF]))
    time.sleep(0.15)
    return True
