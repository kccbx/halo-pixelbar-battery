"""电量上屏主程序（命令行版）。

读 Xbox 手柄 + G502 电量，格式化成一行文本，推到 Halo PixelBar 像素屏。
文本帧不写 flash，可长期高频运行。

用法：
    python hud.py                # 常驻，每 30 秒刷新
    python hud.py --once         # 推一次就退出
    python hud.py --restore      # 还原到时钟场景
    python hud.py --dry          # 只看读数，不推屏
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from core import battery_logitech, battery_xbox, pixelbar  # noqa: E402

MAX_CHARS = 16


def format_line(xbox_pct: int | None, logi_pct: int | None) -> str:
    """拼成 16 字符以内的单行文本。

    设备字库里字母 G 没有正确字形（会渲染成 0），所以 G502 用 MS 表示。
    """
    def part(label: str, pct: int | None) -> str:
        if pct is None:
            return f"{label} --"
        mark = "!" if pct < 20 else ""
        return f"{label} {pct:>2}{mark}"

    line = f"{part('XB', xbox_pct)} {part('MS', logi_pct)}"
    return line[:MAX_CHARS]


def push_text(dev: pixelbar.Device, text: str, rgb: tuple[int, int, int], align: int = 1) -> None:
    raw = text.encode("utf-8")
    if len(text) > MAX_CHARS or len(raw) > 48:
        raise ValueError(f"文本超限: {len(text)} 字符 / {len(raw)} 字节")
    dev.send(pixelbar.CMD_TEXT, bytes([0x00, len(text)]) + raw)
    time.sleep(0.06)
    dev.send(pixelbar.CMD_DISPLAY, bytes([0x01, *rgb, 0x00, 0x02, 0x00, align, 0xFF]))


def restore_clock(dev: pixelbar.Device, rgb: tuple[int, int, int]) -> None:
    dev.send(pixelbar.CMD_DISPLAY, bytes([0x02, *rgb, 0x00, 0x01, 0x00, 0xFF, 0xFF]))


class Speaker:
    """保持控制接口句柄，掉线自动重连。"""

    def __init__(self) -> None:
        self.dev: pixelbar.Device | None = None
        self.rgb: tuple[int, int, int] = (0xF0, 0xB4, 0xC8)

    def connect(self) -> bool:
        ctrl = pixelbar.find_control_interface()
        if ctrl is None:
            self.dev = None
            return False
        try:
            ctrl.open()
        except Exception:
            self.dev = None
            return False
        self.dev = ctrl
        state = pixelbar.query_state(ctrl)
        if state and len(state) >= 4:
            self.rgb = (state[1], state[2], state[3])
        return True

    def push(self, text: str) -> bool:
        for _ in range(2):
            if self.dev is None and not self.connect():
                return False
            try:
                assert self.dev is not None
                push_text(self.dev, text, self.rgb)
                return True
            except Exception:
                self.close()
        return False

    def restore(self) -> bool:
        if self.dev is None and not self.connect():
            return False
        try:
            assert self.dev is not None
            restore_clock(self.dev, self.rgb)
            return True
        except Exception:
            self.close()
            return False

    def close(self) -> None:
        if self.dev is not None:
            try:
                self.dev.close()
            except Exception:
                pass
        self.dev = None


def snapshot(spk: Speaker, logi: battery_logitech.LogiReader) -> tuple[str, str]:
    x = battery_xbox.read()
    g = logi.read()

    x_pct = x.pct if x else None
    g_pct = g.pct if g else None

    line = format_line(x_pct, g_pct)

    x_src = f"{x.pct}% ({x.source})" if x else "无信号"
    if g:
        extra = f" {g.voltage_mv}mV" if g.voltage_mv else ""
        g_src = f"{g.pct}% ({g.source}){extra}"
    else:
        g_src = "无信号"

    return line, f"XBOX {x_src}   G502 {g_src}"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true", help="推一次就退出")
    ap.add_argument("--restore", action="store_true", help="还原到时钟场景")
    ap.add_argument("--dry", action="store_true", help="只打印，不推屏")
    ap.add_argument("--interval", type=int, default=30, help="刷新间隔（秒）")
    args = ap.parse_args()

    spk = Speaker()
    logi = battery_logitech.LogiReader()

    if not spk.connect():
        print("[FAIL] 没找到音箱控制接口")
        return
    print(f"[ok] 音箱已连接  主题色 #{spk.rgb[0]:02x}{spk.rgb[1]:02x}{spk.rgb[2]:02x}")

    if args.restore:
        print("[ok] 已还原时钟" if spk.restore() else "[FAIL] 还原失败")
        return

    last_line: str | None = None
    try:
        while True:
            line, detail = snapshot(spk, logi)
            stamp = time.strftime("%H:%M:%S")
            changed = line != last_line
            print(f"[{stamp}] {detail}")
            print(f"          屏内容: {line!r}  ({len(line)} 字符)")

            if args.dry:
                pass
            elif changed:
                ok = spk.push(line)
                print(f"          {'[ok] 已推送' if ok else '[FAIL] 推送失败'}")
                if ok:
                    last_line = line
            else:
                print("          无变化，跳过推送")

            if args.once:
                break
            time.sleep(max(3, args.interval))
    except KeyboardInterrupt:
        print("\n[--] 中断")
    finally:
        logi.close()
        spk.close()


if __name__ == "__main__":
    main()
