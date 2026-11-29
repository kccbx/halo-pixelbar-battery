"""三路探活。只读，不向音箱发送任何写入命令。

用法：
    python tools/doctor.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

from core import battery_logitech, battery_xbox, pixelbar  # noqa: E402


def line(ch: str = "-", n: int = 62) -> None:
    print(ch * n)


def head(title: str) -> None:
    print()
    line("=")
    print(f"  {title}")
    line("=")


def check_env() -> None:
    head("1. 环境")
    print(f"Python      {sys.version.split()[0]}")
    try:
        import hid
        print(f"hidapi      {getattr(hid, '__version__', 'unknown')}  (API {hid.__version__ if hasattr(hid,'__version__') else '?'})")
    except Exception as e:
        print(f"hidapi      [FAIL] {e}")
    try:
        import PIL
        print(f"Pillow      {PIL.__version__}")
    except Exception as e:
        print(f"Pillow      [FAIL] {e}")


def check_speaker() -> None:
    head("2. 音箱 Halo PixelBar")
    try:
        devs = pixelbar.enumerate_devices()
    except Exception as e:
        print(f"[FAIL] 枚举失败: {e}")
        return

    if not devs:
        print("[--] 没有发现 VID 2D99 设备。检查 USB-C 数据线是否插好。")
        return

    print(f"发现 {len(devs)} 个接口：")
    for d in devs:
        mark = ""
        if d.usage_page == pixelbar.VENDOR_USAGE_PAGE and d.usage == pixelbar.VENDOR_USAGE:
            mark = "  <== 控制接口"
        print(
            f"  if={d.interface:<2} pid={d.pid:04X} "
            f"usage_page=0x{d.usage_page:04X} usage=0x{d.usage:04X}"
            f"{mark}"
        )
        print(f"       {d.product}")

    ctrl = pixelbar.find_control_interface(devs)
    if ctrl is None:
        print("\n[--] 没找到 vendor 控制接口。")
        print("     常见原因：只走了蓝牙（HID 不枚举），或用了充电线。")
        return

    print(f"\n控制接口: if={ctrl.interface} pid={ctrl.pid:04X}  型号: {ctrl.model}")

    try:
        with ctrl as dev:
            payload = pixelbar.query_state(dev, timeout_ms=800)
            if payload is None:
                print("[--] 0xEE 查询无回包。TempoHub 可能占用了设备，先关掉它。")
            else:
                print(f"[ok] 0xEE 回读: {pixelbar.describe_state(payload)}")
    except Exception as e:
        print(f"[FAIL] 打开失败: {e}")
        print("       如果 TempoHub 正在运行，先退出再试。")


def check_xbox() -> None:
    head("3. Xbox 精英手柄 2")
    if not battery_xbox.available():
        print("[FAIL] 加载 XInput DLL 失败。")
        return

    b = battery_xbox.read()
    if b is None:
        print("[--] 没有连接的手柄（XInput 4 个槽位全空）。")
        print("     手柄需要开机并连上（蓝牙或 Xbox 无线适配器）。")
        return

    print(
        f"[ok] 槽位 {b.slot}: {b.type_name} / {b.level_name} "
        f"-> {b.pct}%   source={b.source}"
    )
    if b.source == "ble":
        print("     数据来自 Windows 蓝牙电池属性，与系统设置页显示一致。")
    elif b.wired:
        print("     有线连接，无电池信息。")
    else:
        print("     注意：XInput 只有 4 档，没有精确百分比。")


def check_logitech() -> None:
    head("4. 罗技 G502")
    try:
        ifaces = battery_logitech.candidate_interfaces()
    except Exception as e:
        print(f"[FAIL] 枚举失败: {e}")
        return

    if not ifaces:
        print("[--] 没有发现 046D 的 vendor 接口。接收器没插？")
        return

    print(f"发现 {len(ifaces)} 个候选接口：")
    for d in ifaces:
        print(
            f"  pid={d['product_id']:04X} usage_page=0x{d.get('usage_page',0):04X} "
            f"usage=0x{d.get('usage',0):04X} if={d.get('interface_number',-1)}"
        )

    print("\n探测中（每个可写接口 × 7 个配对槽位，约 3~6 秒）...")
    found = battery_logitech.probe()
    if not found:
        print("[--] 没读出电量。")
        print("     G HUB 可能占着设备；或鼠标处于深度休眠，动一下鼠标再试。")
        return

    for b in found:
        extra = f"  {b.voltage_mv}mV" if b.voltage_mv else ""
        name = f"  {b.device_name}" if b.device_name else ""
        print(
            f"[ok] slot={b.device_index} {b.source}: {b.pct}%{extra}"
            f"{'  charging' if b.charging else ''}{name}"
        )


def main() -> None:
    print()
    print("  花再 Halo PixelBar 电量上屏工具 · 环境自检")
    print("  只读检测，不会向任何设备写入数据")
    check_env()
    check_speaker()
    check_xbox()
    check_logitech()
    print()
    line("=")
    print("  自检结束")
    line("=")
    print()


if __name__ == "__main__":
    main()
