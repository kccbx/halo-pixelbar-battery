"""扫描第三方外设（雷柏 / 英菲克 / 北通）的电量。

用法：
    python tools/peripheral_scan.py
    python tools/peripheral_scan.py --list    # 列出所有 HID 设备，便于补适配
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import peripheral_hid


def list_hid() -> None:
    import hid

    devs = hid.enumerate()
    print(f"共 {len(devs)} 个 HID 接口\n")
    rows = []
    for d in devs:
        rows.append(
            (
                d.get("vendor_id", 0),
                d.get("product_id", 0),
                d.get("usage_page", 0),
                d.get("usage", 0),
                (d.get("product_string") or "")[:28],
                (d.get("manufacturer_string") or "")[:20],
            )
        )
    rows.sort()
    print(f"{'VID':>6} {'PID':>6} {'UP':>6} {'USG':>4}  {'产品':<30} 厂商")
    for vid, pid, up, usg, prod, man in rows:
        print(f"0x{vid:04X} 0x{pid:04X} 0x{up:04X} {usg:>4}  {prod:<30} {man}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true", help="列出所有 HID 设备")
    ap.add_argument("--seconds", type=float, default=1.5, help="每个设备最多读多久")
    args = ap.parse_args()

    if args.list:
        list_hid()
        return

    print("扫描第三方外设电量...")
    res = peripheral_hid.read_all(args.seconds)
    if not res:
        print("  未发现受支持的设备（雷柏 / 英菲克 / 北通）")
        print("  用 --list 查看全部 HID 设备，便于补充适配")
        return
    for b in res:
        chg = "" if b.charging is None else ("  充电中" if b.charging else "  放电中")
        print(f"  {b.name:<28} {b.pct:>3}%  {b.source}{chg}")


if __name__ == "__main__":
    main()
