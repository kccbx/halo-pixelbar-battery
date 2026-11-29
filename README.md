# Halo PixelBar 电量显示

把 Xbox 手柄和罗技 G502 的电量，实时显示到漫步者「花再」(EDIFIER Halo PixelBar) 音箱的 256×32 点阵屏上。

不依赖官方软件 —— 直接跟硬件对话。

![效果](docs/preview.png)

## 为什么做这个

这块屏本身只能显示官方 App 提供的内容：时钟、歌词、灯效。而电量这种最需要一眼看到的信息，反而得点开好几个软件才能查到。

所以反过来做：绕过官方壳子，直接往屏上写。

## 功能

- **双设备电量**：Xbox 无线手柄（蓝牙）+ 罗技 G502（LIGHTSPEED 接收器）
- **自绘位图**：5×7 点阵字体、大号数字、分段电池条、状态词（FULL / GOOD / LOW / CRIT / CHG / OFF）
- **充电检测**：手柄按 USB 连接判定，鼠标读 HID++ 的充电标志位
- **断开检测**：以 XInput 槽位为准，蓝牙残留条目不算在线
- **桌面窗口**：实时预览、手动输入兜底、立即推送、还原时钟
- **托盘常驻**：静默启动，托盘菜单控制
- **节流保护**：位图写入会磨损 flash，只在电量变化 ≥3% 或充电状态变化时重传，最短间隔 90 秒

## 使用

### 直接用

```
dist\HaloPixelBar电量.exe
```

单文件，不需要装 Python。

### 开机自启

**点窗口底部的「开机自启」按钮**，一次设置永久生效。

实现方式是把启动项写进用户级注册表：

```
HKCU\Software\Microsoft\Windows\CurrentVersion\Run
  └─ HaloPixelBarBattery = "路径\HaloPixelBar电量.exe" --tray
```

`--tray` 表示静默启动，只出托盘图标，不弹窗口。不需要管理员权限，也不会闪黑框。

再点一次按钮就删除该项。也可以在「任务管理器 → 启动应用」里禁用。

### 命令行版

```bash
python hud.py            # 常驻，按间隔刷新
python hud.py --once     # 读一次就退出
python hud.py --dry      # 只打印不推屏
python hud.py --restore  # 还原成时钟
```

## 工作原理

### 音箱：HID 直连

音箱通过 USB HID 暴露了两组接口，用 `hidapi` 直接打开：

| 用途 | 依据 |
|---|---|
| 控制接口 | VID `0x2CD6` / PID `0x0095`，`usage_page 0xFF00` |
| 屏幕内容 | 同接口下 1024 字节位图，22 个分块写入 |
| 状态回读 | 命令回包，能拿到当前模式与主题色 |

核心命令：

| 命令 | 作用 |
|---|---|
| `0xE8` | 文本帧（设备字库，单行，最多 16 字符） |
| `0x17` | 位图上传（1024 字节，256×32 单色） |
| `0xEF` | 场景/类别切换，或改主题色 |

位图上传的完整时序：

```
EF 01 <cat> <opt>          进入写入态
17 00 00 <size_be32>       声明长度
17 00 02 <seq> <data×50>   22 块，每块带序号
17 00 04                   收尾
（等 2 秒）
EF 02 <cat> <opt>          切到该图
```

全程约 5.6 秒。

**两个坑**：

1. `0xEF` 的回包会挤掉 `0x17` 的响应，必须按命令号过滤收包，不能盲读。
2. 设备字库缺 `G` 的字形，会被渲染成 `0`。文本帧里 `G502` 会变成 `0502`，所以图省事的话用 `MS` 代替。

### 手柄：XInput + BLE 属性

XInput 的坑在于：蓝牙连接时 `BATTERY_TYPE` 一律返回 `DISCONNECTED`，拿不到电量。

但 Windows 自己通过 GATT Battery Service 拿到了百分比，存在 PnP 设备属性里：

```
{104EA319-6EE2-4701-BD47-8DDBF425BBE5} 2
```

所以走两路：XInput 判断连接状态，PnP 属性取电量。

**注意**：断蓝牙后 PnP 条目还会残留一段时间，电量也是最后一次的旧值。判断在线必须看 XInput 槽位，不能看设备条目。

### 鼠标：HID++ 2.0

罗技接收器上跑 HID++ 2.0，通过 feature 索引访问：

| Feature | 内容 | G502 支持 |
|---|---|---|
| `0x1004` | 统一电量（百分比 + 充电状态） | ✗ |
| `0x1000` | 电池状态（等级 + 充电） | ✗ |
| `0x1001` | 电池电压（mV + flags） | ✓ |

G502 只回电压，百分比得自己换算。用单节锂电池放电曲线：

```python
LITHIUM_CURVE = [
    (4200, 100), (4100, 92), (4000, 82), (3900, 70),
    (3800, 58), (3700, 45), (3600, 32), (3500, 20),
    (3400, 10), (3300, 4), (3000, 0),
]
```

按 G HUB 的读数校准过 —— 4002 mV 对应 82%，两边一致。

锂电在负载下电压会抖 ±20 mV，所以连续采样 3 次取中位数。

`0x1001` 返回的第三字节是 flags，`bit7` 表示充电中。

## 构建

```bash
pip install pillow hidapi pystray pyinstaller

pyinstaller --noconfirm --clean --onefile --windowed \
  --name "HaloPixelBar电量" \
  --hidden-import hid \
  --hidden-import PIL._tkinter_finder \
  --hidden-import pystray._win32 \
  gui.py
```

⚠️ **tkinter 是必须的**。部分精简版 Python 发行包不带 tkinter，需要完整安装版。

## 项目结构

```
core/
  pixelbar.py        音箱 HID 协议（文本帧 / 位图上传 / 状态回读）
  battery_xbox.py    手柄电量（XInput + BLE 属性）
  battery_logitech.py 罗技 HID++ 2.0
  render.py          256×32 位图渲染
  font5x7.py         5×7 点阵字库

gui.py               桌面窗口（tkinter）
hud.py               命令行版
tools/               自检、诊断、协议探测脚本
```

## 诊断

出问题先跑 `tools/doctor.py`，它会逐项检查 HID 设备、XInput 槽位、PnP 属性、HID++ 通道，并说明卡在哪一步。

## 兼容性

**只在 EDIFIER Halo PixelBar（A160 强化版）上验证过。**

同一系列的音箱（CyberBlade、G2000 等带屏型号）大概率共用协议，但没实测。如果你的型号能跑，欢迎开 issue 反馈 PID。

## 许可

MIT
