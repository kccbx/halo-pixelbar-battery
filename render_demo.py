"""渲染演示：生成 256x32 像素屏的三种状态预览图。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from core.render import Frame, compose_sheet, layout_dual  # noqa: E402

OUT = ROOT / "out"
OUT.mkdir(exist_ok=True)


def main() -> None:
    items = [
        ("状态 1 · 双设备在线", "XBOX 87% / G502 45%", layout_dual(87, 45, "FULL", "GOOD")),
        ("状态 2 · 手柄断开 + 鼠标低电", "XBOX 无信号 / G502 12%", layout_dual(None, 12, "OFF", "LOW")),
        ("状态 3 · 双设备满电", "XBOX 100% / G502 92%", layout_dual(100, 92, "FULL", "FULL")),
    ]

    sheet = compose_sheet(items, str(OUT / "preview_sheet.png"))
    print(f"[ok] 对比板 -> {sheet}")

    for i, (label, sub, frame) in enumerate(items, 1):
        p = OUT / f"preview_{i}.png"
        frame.to_image(scale=8).save(p)
        print(f"[ok] 单张 {i} -> {p}  ({len(frame.to_bytes())} bytes payload)")

    # 校验位图打包尺寸与位序
    f = layout_dual(87, 45)
    b = f.to_bytes()
    assert len(b) == 1024, len(b)
    lit = sum(bin(x).count("1") for x in b)
    print(f"[ok] 位图 1024 字节，点亮像素 {lit} 个")


if __name__ == "__main__":
    main()
