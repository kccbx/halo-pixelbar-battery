"""遍历罗技接收器的全部配对槽位，确认 slot 1 到底是哪个设备。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8")

import hid  # noqa: E402

from core import battery_logitech as L  # noqa: E402


def main() -> None:
    target = None
    for d in hid.enumerate(L.LOGITECH_VID, 0):
        if d.get("usage_page") == 0xFF00 and d.get("usage") == 0x0002:
            target = d
            break
    if not target:
        print("未找到可写接口")
        return

    dev = hid.device()
    dev.open_path(target["path"])
    try:
        for slot in (1, 2, 3, 4, 5, 6, 0xFF):
            line = [f"slot {slot:>3}:"]
            has_any = False
            for feat, name in (
                (L.FEAT_UNIFIED_BATTERY, "0x1004"),
                (L.FEAT_BATTERY_STATUS, "0x1000"),
                (L.FEAT_BATTERY_VOLTAGE, "0x1001"),
            ):
                idx = L._feature_index(dev, slot, feat, attempts=1)
                if idx:
                    has_any = True
                    payload, err = L._request(
                        dev, slot, idx,
                        0x01 if feat == L.FEAT_UNIFIED_BATTERY else 0x00,
                    )
                    val = payload.hex(" ") if payload else f"err={err}"
                    line.append(f"{name}(idx={idx})->[{val}]")
            # 设备名特征
            nidx = L._feature_index(dev, slot, 0x0005, attempts=1)
            if nidx:
                payload, err = L._request(dev, slot, nidx, 0x00)
                if payload:
                    line.append(f"name_raw={payload[:8].hex(' ')}")
            if has_any or nidx:
                print("  ".join(line))
    finally:
        dev.close()


if __name__ == "__main__":
    main()
