"""向音箱推送一帧文本，并支持还原。

文本帧 (0xE8) 走显示缓冲区，不写 flash，可任意高频调用。

用法：
    python tools/push_text.py "XBOX 81 G502 81"
    python tools/push_text.py --restore      # 还原到时钟场景
    python tools/push_text.py --state        # 只读当前状态
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from core import pixelbar  # noqa: E402

MAX_CHARS = 16


def push_text(dev: pixelbar.Device, text: str, rgb: tuple[int, int, int], align: int = 1) -> None:
    raw = text.encode("utf-8")
    if len(text) > MAX_CHARS:
        raise ValueError(f"文本 {len(text)} 字符，超过上限 {MAX_CHARS}")
    if len(raw) > 48:
        raise ValueError(f"UTF-8 共 {len(raw)} 字节，超过上限 48")

    # payload = 00 <n> <utf8>，首字节必须为 00
    dev.send(pixelbar.CMD_TEXT, bytes([0x00, len(text)]) + raw)
    time.sleep(0.08)

    # 静态对齐：01 <RGB> 00 02 00 <align> FF
    dev.send(
        pixelbar.CMD_DISPLAY,
        bytes([0x01, *rgb, 0x00, 0x02, 0x00, align, 0xFF]),
    )


def restore_clock(dev: pixelbar.Device, rgb: tuple[int, int, int]) -> None:
    """切回时钟场景：0xEF 02 <RGB> 00 01 00 FF FF"""
    dev.send(
        pixelbar.CMD_DISPLAY,
        bytes([0x02, *rgb, 0x00, 0x01, 0x00, 0xFF, 0xFF]),
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("text", nargs="?", default="XBOX 81 G502 81")
    ap.add_argument("--restore", action="store_true", help="还原到时钟场景")
    ap.add_argument("--state", action="store_true", help="只读当前状态")
    ap.add_argument("--align", type=int, default=1, choices=[0, 1, 2, 3])
    ap.add_argument("--dry", action="store_true", help="只打印，不发送")
    args = ap.parse_args()

    ctrl = pixelbar.find_control_interface()
    if ctrl is None:
        print("[FAIL] 没找到控制接口")
        return

    print(f"设备: {ctrl.model}  if={ctrl.interface}")

    with ctrl as dev:
        before = pixelbar.query_state(dev)
        print(f"推送前状态: {pixelbar.describe_state(before)}")

        if args.state:
            return

        rgb = (before[1], before[2], before[3]) if before and len(before) >= 4 else (0xF0, 0xB4, 0xC8)

        if args.restore:
            if args.dry:
                print(f"[dry] 还原时钟, rgb=#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}")
            else:
                restore_clock(dev, rgb)
                print("[ok] 已切回时钟场景")
            return

        text = args.text
        print(f"待推送: {text!r}  {len(text)} 字符 / {len(text.encode('utf-8'))} 字节")
        print(f"主题色: #{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}  align={args.align}")

        if args.dry:
            payload = bytes([0x00, len(text)]) + text.encode("utf-8")
            print(f"[dry] 0xE8 payload = {payload.hex(' ')}")
            return

        push_text(dev, text, rgb, args.align)
        time.sleep(0.2)
        after = pixelbar.query_state(dev)
        print(f"推送后状态: {pixelbar.describe_state(after)}")
        print("[ok] 已推送，看一眼音箱屏幕")


if __name__ == "__main__":
    main()
