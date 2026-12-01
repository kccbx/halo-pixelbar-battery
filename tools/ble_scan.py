"""扫描 BLE 设备并尝试读取标准电池服务。

用法：
    python tools/ble_scan.py            # 扫描 + 读电量
    python tools/ble_scan.py --list     # 只列设备，不连接
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import battery_ble


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true", help="只列出设备")
    ap.add_argument("--timeout", type=float, default=6.0)
    args = ap.parse_args()

    print(f"扫描 {args.timeout} 秒...")
    devices = await battery_ble.scan(args.timeout)
    print(f"发现 {len(devices)} 个有名称的 BLE 设备：")
    for addr, name in devices:
        print(f"  {addr}  {name}")

    if args.list:
        return

    print("\n逐个尝试读取电池服务（可能较慢）：")
    results = await battery_ble.read_all(args.timeout, limit=8)
    if not results:
        print("  没有设备提供标准电池服务")
        return
    for b in results:
        print(f"  {b.name:<32} {b.pct:>3}%   {b.address}")


if __name__ == "__main__":
    asyncio.run(main())
