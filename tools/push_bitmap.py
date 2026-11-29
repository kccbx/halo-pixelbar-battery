"""位图上传测试：把 256x32 版式推到音箱屏。

会写设备 flash，仅用于验证与低频刷新。

用法：
    python tools/push_bitmap.py --dry            # 只出预览图
    python tools/push_bitmap.py --category 2     # 真正上传
    python tools/push_bitmap.py --restore        # 还原时钟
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
from core.render import compose_sheet, layout_dual  # noqa: E402

OUT = ROOT / "out"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--xbox", type=int, default=79)
    ap.add_argument("--mouse", type=int, default=83)
    ap.add_argument("--category", type=int, default=2)
    ap.add_argument("--option", type=int, default=0)
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--restore", action="store_true")
    args = ap.parse_args()

    ctrl = pixelbar.find_control_interface()
    if ctrl is None:
        print("[FAIL] 没找到控制接口")
        return

    print(f"设备: {ctrl.model}  if={ctrl.interface}")

    with ctrl as dev:
        before = pixelbar.query_state(dev)
        print(f"当前状态: {pixelbar.describe_state(before)}")

        if args.restore:
            dev.send(pixelbar.CMD_DISPLAY, bytes([0x02, 0x00, 0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0xFF, 0xFF]))
            print("[ok] 已切回时钟")
            return

        frame = layout_dual(args.xbox, args.mouse, "FULL", "GOOD")
        bitmap = frame.to_bytes()
        print(f"位图 {len(bitmap)} 字节，点亮 {sum(bin(b).count('1') for b in bitmap)} 像素")

        OUT.mkdir(exist_ok=True)
        preview = OUT / "upload_preview.png"
        frame.to_image(scale=8).save(preview)
        print(f"预览图: {preview}")

        if args.dry:
            blob = pixelbar.build_blob(bitmap, args.category)
            print(f"[dry] 线上格式 {len(blob)} 字节，头两条: {blob[:10].hex(' ')}")
            return

        print(f"开始上传 -> category={args.category} option={args.option}")
        t0 = time.time()
        ok = pixelbar.upload_bitmap(
            dev, bitmap, category=args.category, option=args.option, verbose=True
        )
        print(f"[{'ok' if ok else 'FAIL'}] 耗时 {time.time()-t0:.1f}s")

        time.sleep(0.5)
        after = pixelbar.query_state(dev)
        print(f"上传后状态: {pixelbar.describe_state(after)}")


if __name__ == "__main__":
    main()
