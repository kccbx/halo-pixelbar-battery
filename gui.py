"""Halo PixelBar 电量小工具（桌面 GUI）。

置顶小窗：实时显示两台设备电量、屏幕预览、手动兜底、一键还原。
"""

from __future__ import annotations

import ctypes
import os
import queue
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

def _init_dpi() -> None:
    """开启 DPI 感知，保证点阵与文字不被系统拉伸模糊。"""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _compute_scale(root: tk.Tk) -> float:
    """按系统 DPI 与屏幕宽度推算缩放系数。

    4K 屏若按 100% 缩放，DPI 仍是 96，窗口会小到看不清，
    这种情况按屏幕宽度补一个系数。
    """
    try:
        dpi = ctypes.windll.user32.GetDpiForSystem()
    except Exception:
        dpi = 96
    s = dpi / 96.0
    if s < 1.25:
        # 打包成 exe 后进程可能是 DPI unaware，屏幕宽度会被虚拟化成逻辑值
        sw = root.winfo_screenwidth()
        if sw > 1920:
            s = min(sw / 1920.0, 1.6)
    if getattr(sys, "frozen", False) and s < 1.35:
        # 打包环境拿不到可靠 DPI，兜底放大到可用尺寸
        s = 1.35
    return max(1.0, min(s, 2.4))


_init_dpi()

from PIL import ImageTk  # noqa: E402

from core import battery_logitech, battery_xbox, pixelbar  # noqa: E402
from core.render import layout_dual  # noqa: E402

BG = "#080b10"
PANEL = "#0f1620"
PANEL2 = "#141d28"
FG = "#d9f6ff"
MUTED = "#547585"
ACCENT = "#2fb6d9"
DIM = "#2a3d49"
WARN = "#ff6b5e"
OK = "#3ddc97"


def state_word(pct: int | None, charging: bool = False) -> str:
    if pct is None:
        return "OFF"
    if charging:
        return "CHG"
    if pct < 10:
        return "CRIT"
    if pct < 30:
        return "LOW"
    if pct < 70:
        return "GOOD"
    return "FULL"


AUTOSTART_NAME = "HaloPixelBar.cmd"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "HaloPixelBarBattery"


def _startup_dir() -> Path | None:
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return None
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"


def autostart_file() -> Path | None:
    d = _startup_dir()
    return (d / AUTOSTART_NAME) if d else None


def autostart_enabled() -> bool:
    """注册表 Run 里有没有我们的项。"""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, RUN_VALUE)
        return True
    except Exception:
        pass

    # 兼容早期版本：启动文件夹里还留着 .cmd 就自动迁到注册表
    p = autostart_file()
    if p and p.exists():
        return set_autostart(True)
    return False


def _remove_legacy_cmd() -> None:
    """清理早期版本写在启动文件夹里的 .cmd，避免重复启动。"""
    p = autostart_file()
    if p and p.exists():
        try:
            p.unlink()
        except Exception:
            pass


def current_autostart_value() -> str | None:
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            val, _ = winreg.QueryValueEx(k, RUN_VALUE)
            return str(val)
    except Exception:
        return None


def sync_autostart_path() -> bool:
    """自启项存在但指向别的文件时，改指当前 exe。

    发布包文件名带版本号，换版本后旧路径会失效（要么找不到文件，要么启动旧版），
    这里在每次启动时自动纠正，用户不需要重新点按钮。
    """
    if not getattr(sys, "frozen", False):
        return False
    old = current_autostart_value()
    if old is None:
        return False
    expected = f'"{Path(sys.executable)}" --tray'
    if old.strip() == expected:
        return False
    return set_autostart(True)


def set_autostart(on: bool) -> bool:
    """写/删 HKCU 的 Run 键，和微信 QQ 同一机制，无需管理员权限。"""
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE
        ) as k:
            if on:
                if not getattr(sys, "frozen", False):
                    return False
                exe = Path(sys.executable)
                winreg.SetValueEx(k, RUN_VALUE, 0, winreg.REG_SZ, f'"{exe}" --tray')
                _remove_legacy_cmd()
            else:
                try:
                    winreg.DeleteValue(k, RUN_VALUE)
                except FileNotFoundError:
                    pass
        return True
    except Exception:
        return False


WINDOW_TITLE = "Halo PixelBar 电量"
APP_VERSION = "1.0.7"
# 版本检查走 releases/latest 跳转，不用 API
RELEASE_PAGE = "https://github.com/kccbx/halo-pixelbar-battery/releases/latest"


def fetch_latest_version(timeout_s: float = 10.0) -> str | None:
    """取仓库最新 release 的版本号，失败返回 None。

    走 releases/latest 的 302 跳转，从最终地址里读 tag，不消耗 API 配额
    （匿名调用 GitHub API 每小时只有 60 次，很容易被限流）。
    """
    import urllib.request

    req = urllib.request.Request(
        RELEASE_PAGE,
        method="HEAD",
        headers={"User-Agent": "HaloPixelBarBattery"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            final = resp.geturl()
        tag = final.rstrip("/").rsplit("/", 1)[-1]
        tag = tag.lstrip("vV")
        return tag or None
    except Exception:
        return None
_MUTEX_NAME = "Local\\HaloPixelBarBattery_SingleInstance"
_mutex_handle = None


def acquire_single_instance() -> bool:
    """抢占命名互斥量。返回 True 表示当前是唯一实例。

    句柄存到模块级变量，避免被回收导致互斥量提前释放。
    """
    global _mutex_handle
    try:
        k32 = ctypes.windll.kernel32
        _mutex_handle = k32.CreateMutexW(None, False, _MUTEX_NAME)
        if not _mutex_handle:
            return True
        if k32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            k32.CloseHandle(_mutex_handle)
            _mutex_handle = None
            return False
        return True
    except Exception:
        return True


def activate_existing() -> bool:
    """把已有实例的窗口拎到最前。"""
    try:
        u = ctypes.windll.user32
        hwnd = u.FindWindowW(None, WINDOW_TITLE)
        if not hwnd:
            return False
        u.ShowWindow(hwnd, 9)        # SW_RESTORE
        u.BringWindowToTop(hwnd)
        u.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


class App:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.scale = 1.0
        self.k = 1.0
        self.tray_mode = False
        self.tray_icon = None
        self.q: queue.Queue = queue.Queue()
        self.running = True
        self.interval = 30
        self.spk = Speaker()
        self.logi = battery_logitech.LogiReader()
        self.last_line: str | None = None
        self.last_bitmap: tuple[int | None, int | None, bool, bool] | None = None
        self.last_upload: float = 0.0
        self._uploading = False
        self.force_push = threading.Event()
        self.force_restore = threading.Event()
        self.photo = None

        self._build_ui()
        # 换版本后文件名会变，先把自启项指回当前 exe
        try:
            if sync_autostart_path():
                self.autostart_on = True
                self._refresh_autostart_btn()
                self._log("已更新开机自启路径")
        except Exception:
            pass
        self.thread = threading.Thread(target=self.worker, daemon=True)
        self.thread.start()
        threading.Thread(target=self._ble_probe_once, daemon=True).start()
        self.root.after(200, self.poll)

    # ---------------- UI

    def _build_ui(self) -> None:
        r = self.root
        # 打包成 exe 后进程常是 DPI unaware，geometry 用的是虚拟坐标，
        # 按虚拟屏幕宽度补偿，避免 150%/200% 缩放下窗口过小
        sw = r.winfo_screenwidth()
        k = max(1.0, min(sw / 1920.0, 1.45))
        self.k = k
        r.tk.call("tk", "scaling", 1.2 * k)
        r.title(f"{WINDOW_TITLE}  v{APP_VERSION}")
        r.configure(bg=BG)
        r.minsize(int(780 * k), int(380 * k))
        # 不再置顶，避免遮挡其他窗口
        r.attributes("-topmost", False)

        head = tk.Frame(r, bg=BG)
        head.pack(fill="x", padx=18, pady=(14, 6))
        tk.Label(head, text="HALO PIXELBAR", bg=BG, fg=FG,
                 font=("Segoe UI Semibold", 13)).pack(side="left")
        tk.Label(head, text=f"v{APP_VERSION}", bg=BG, fg=DIM,
                 font=("Consolas", 9)).pack(side="left", padx=(8, 0))
        self.lbl_link = tk.Label(head, text="● 连接中", bg=BG, fg=MUTED,
                                 font=("Microsoft YaHei UI", 9))
        self.lbl_link.pack(side="right")

        cards = tk.Frame(r, bg=BG)
        cards.pack(fill="x", padx=14, pady=6)
        self.card_x = self._card(cards, "XBOX", "ELITE 2")
        self.card_g = self._card(cards, "G502", "LIGHTSPEED")
        self.card_x["frame"].pack(side="left", expand=True, fill="both", padx=(0, 6))
        self.card_g["frame"].pack(side="left", expand=True, fill="both", padx=(6, 0))

        pv = tk.Frame(r, bg=BG)
        pv.pack(fill="x", padx=14, pady=(10, 4))
        tk.Label(pv, text="屏幕预览  256 × 32", bg=BG, fg=MUTED,
                 font=("Microsoft YaHei UI", 9)).pack(anchor="w")

        wrap = tk.Frame(r, bg=PANEL2, highlightthickness=1,
                        highlightbackground=DIM)
        wrap.pack(padx=14, pady=6)
        self.canvas = tk.Canvas(wrap, width=int(768 * k), height=int(96 * k),
                                bg="#04070a", highlightthickness=0)
        self.canvas.pack(padx=10, pady=10)

        bar = tk.Frame(r, bg=BG)
        bar.pack(fill="x", padx=14, pady=10)

        tk.Label(bar, text="刷新", bg=BG, fg=MUTED,
                 font=("Microsoft YaHei UI", 9)).pack(side="left")
        self.cmb = ttk.Combobox(bar, values=["15", "30", "60", "120"],
                                width=5, state="readonly")
        self.cmb.set("30")
        self.cmb.pack(side="left", padx=(6, 14))
        self.cmb.bind("<<ComboboxSelected>>", self._on_interval)

        tk.Button(bar, text="立即推送", command=self._push_now, bg=PANEL2, fg=FG,
                  activebackground=DIM, activeforeground=FG, relief="flat",
                  font=("Microsoft YaHei UI", 9), padx=12, pady=4).pack(side="right")
        tk.Button(bar, text="还原时钟", command=self._restore, bg=PANEL2, fg=MUTED,
                  activebackground=DIM, activeforeground=FG, relief="flat",
                  font=("Microsoft YaHei UI", 9), padx=12, pady=4).pack(side="right", padx=8)

        self.autostart_on = autostart_enabled()
        self.btn_auto = tk.Button(
            bar, text="开机自启", command=self._toggle_autostart,
            bg=PANEL2, fg=MUTED, activebackground=DIM, activeforeground=FG,
            relief="flat", font=("Microsoft YaHei UI", 9), padx=12, pady=4,
        )
        self.btn_auto.pack(side="left", padx=(14, 0))
        self._refresh_autostart_btn()

        self.btn_update = tk.Button(
            bar, text="检查更新", command=self._check_update,
            bg=PANEL2, fg=MUTED, activebackground=DIM, activeforeground=FG,
            relief="flat", font=("Microsoft YaHei UI", 9), padx=12, pady=4,
        )
        self.btn_update.pack(side="left", padx=(8, 0))

        self.lbl_log = tk.Label(r, text="", bg=BG, fg=MUTED, anchor="w",
                                font=("Consolas", 8))
        self.lbl_log.pack(fill="x", padx=16, pady=(0, 10))

        # 宽度固定，高度跟随内容，避免底部出现大片空白
        r.update_idletasks()
        r.geometry(f"{int(820 * k)}x{r.winfo_reqheight()}")

    def _card(self, parent: tk.Frame, name: str, sub: str) -> dict:
        f = tk.Frame(parent, bg=PANEL, highlightthickness=1,
                     highlightbackground=DIM)
        top = tk.Frame(f, bg=PANEL)
        top.pack(fill="x", padx=12, pady=(10, 0))
        tk.Label(top, text=name, bg=PANEL, fg=MUTED,
                 font=("Segoe UI Semibold", 9)).pack(side="left")
        tk.Label(top, text=sub, bg=PANEL, fg=DIM,
                 font=("Segoe UI", 7)).pack(side="left", padx=(6, 0))

        mid = tk.Frame(f, bg=PANEL)
        mid.pack(fill="x", padx=12)
        val = tk.Label(mid, text="--", bg=PANEL, fg=FG,
                       font=("Segoe UI Semibold", 30))
        val.pack(side="left")
        pct = tk.Label(mid, text="%", bg=PANEL, fg=MUTED,
                       font=("Segoe UI", 12))
        pct.pack(side="left", anchor="n", pady=(8, 0))

        st = tk.Label(f, text="OFF", bg=PANEL, fg=MUTED,
                      font=("Consolas", 8))
        st.pack(anchor="w", padx=12)

        bot = tk.Frame(f, bg=PANEL)
        bot.pack(fill="x", padx=12, pady=(2, 10))
        tk.Label(bot, text="手动", bg=PANEL, fg=DIM,
                 font=("Microsoft YaHei UI", 8)).pack(side="left")
        mv = tk.StringVar()
        e = tk.Entry(bot, textvariable=mv, width=4, bg=PANEL2, fg=ACCENT,
                     insertbackground=ACCENT, relief="flat",
                     font=("Consolas", 9), justify="center")
        e.pack(side="left", padx=(4, 0), ipady=1)

        return {"frame": f, "val": val, "state": st, "manual": mv}

    def _check_update(self) -> None:
        self.btn_update.config(text="检查中…", state="disabled")
        self._log(f"当前版本 v{APP_VERSION}，正在检查更新…")

        def run() -> None:
            latest = fetch_latest_version()
            self.q.put(("update_result", latest))

        threading.Thread(target=run, daemon=True).start()

    def _on_update_result(self, latest: str | None) -> None:
        self.btn_update.config(text="检查更新", state="normal")
        if latest is None:
            self._log("检查更新失败，网络不通或接口限流")
            return
        if latest == APP_VERSION:
            self._log(f"已是最新版本 v{APP_VERSION}")
            return

        self._log(f"发现新版本 v{latest}（当前 v{APP_VERSION}），已打开下载页")
        try:
            import webbrowser

            webbrowser.open(RELEASE_PAGE)
        except Exception:
            pass

    def _refresh_autostart_btn(self) -> None:
        if self.autostart_on:
            self.btn_auto.config(text="开机自启 开", fg=ACCENT)
        else:
            self.btn_auto.config(text="开机自启 关", fg=MUTED)

    def _toggle_autostart(self) -> None:
        want = not self.autostart_on
        if set_autostart(want):
            self.autostart_on = want
            self._refresh_autostart_btn()
            self._log("已开启开机自启（静默到托盘）" if want else "已关闭开机自启")
            return

        if not getattr(sys, "frozen", False):
            self._log("源码模式不支持自启，请用打包后的 exe")
        else:
            self._log("设置失败，检查注册表权限")

    def _on_interval(self, _evt=None) -> None:
        try:
            self.interval = max(5, int(self.cmb.get()))
        except ValueError:
            self.interval = 30

    # ---------------- 后台

    def _resolve(self, card: dict, auto: int | None) -> int | None:
        s = card["manual"].get().strip()
        if s.isdigit():
            v = int(s)
            if 0 <= v <= 100:
                return v
        return auto

    def worker(self) -> None:
        while self.running:
            started = time.time()
            try:
                x = battery_xbox.read()
                g = self.logi.read()
                x_pct = x.pct if x else None
                g_pct = g.pct if g else None
                self.q.put(("data", x_pct, g_pct, x, g))
            except Exception as exc:
                self.q.put(("err", str(exc)))

            while time.time() - started < self.interval and self.running:
                if self.force_push.is_set() or self.force_restore.is_set():
                    break
                time.sleep(0.2)

    def poll(self) -> None:
        try:
            while True:
                item = self.q.get_nowait()
                if item[0] == "data":
                    self._on_data(*item[1:])
                elif item[0] == "uploaded":
                    self._uploading = False
                    ok = item[1]
                    ux, ug, uxc, ugc = item[2], item[3], item[4], item[5]
                    if ok:
                        self.last_bitmap = (ux, ug, uxc, ugc)
                        self.last_upload = time.monotonic()
                        f = lambda v: "--" if v is None else f"{v}%"
                        self._log(f"位图已上屏  {f(ux)} / {f(ug)}")
                        self.lbl_link.config(text="● 已连接", fg=OK)
                    else:
                        self._log("位图上传失败，稍后重试")
                        self.lbl_link.config(text="● 未连接", fg=WARN)
                elif item[0] == "err":
                    self._log(f"读取异常: {item[1]}")
                elif item[0] == "log":
                    self._log(str(item[1]))
                elif item[0] == "update_result":
                    self._on_update_result(item[1])
        except queue.Empty:
            pass
        if self.running:
            self.root.after(150, self.poll)

    def _ble_probe_once(self) -> None:
        """启动后探测一次其他外设：第三方 HID（雷柏/英菲克/北通）和 BLE。

        只读不改，结果写日志与本地文件，便于排查。
        """
        lines: list[str] = []

        try:
            from core import peripheral_hid

            hid_res = peripheral_hid.read_all(1.2)
            if hid_res:
                lines.append(
                    "外设：" + "  ".join(f"{b.name} {b.pct}%" for b in hid_res)
                )
        except Exception as ex:
            lines.append(f"外设读取失败({type(ex).__name__})")

        try:
            from core import battery_ble

            ble_res = battery_ble.read_all_sync(timeout=5.0, limit=3)
            if ble_res:
                lines.append("BLE：" + "  ".join(f"{b.name} {b.pct}%" for b in ble_res))
        except Exception as ex:
            lines.append(f"BLE 失败({type(ex).__name__})")

        txt = " | ".join(lines) if lines else "未发现其他可读电量的外设"

        # 顺带记录手柄读取链路，排查打包环境下的取值来源
        try:
            from core import battery_xbox as _bx

            _items = _bx.read_all()
            if _items:
                _bt = _items[0].battery_type
                _ble, _ = _bx.read_ble_pct()
                txt += f"  [xbox type=0x{_bt:02x} ble={_ble}]"
            else:
                txt += "  [xbox 无槽位]"
        except Exception as ex:
            txt += f"  [xbox 诊断失败 {type(ex).__name__}]"

        try:
            d = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "HaloPixelBar"
            d.mkdir(parents=True, exist_ok=True)
            (d / "ble_last.log").write_text(
                f"{time.strftime('%Y-%m-%d %H:%M:%S')}  {txt}\n", encoding="utf-8"
            )
        except Exception:
            pass

        self.q.put(("log", txt))

    def _on_data(self, x_pct, g_pct, x, g) -> None:
        x_eff = self._resolve(self.card_x, x_pct)
        g_eff = self._resolve(self.card_g, g_pct)
        x_chg = bool(getattr(x, "charging", False))
        g_chg = bool(getattr(g, "charging", False))

        for card, pct, chg in (
            (self.card_x, x_eff, x_chg),
            (self.card_g, g_eff, g_chg),
        ):
            card["val"].config(text=f"{pct}" if pct is not None else "--")
            word = state_word(pct, chg)
            card["state"].config(
                text=word,
                fg=ACCENT if chg else (WARN if (pct is not None and pct < 20) else MUTED),
            )
            card["val"].config(
                fg=WARN if (pct is not None and pct < 20) else FG
            )

        self._draw_preview(x_eff, g_eff, x_chg, g_chg)

        src = []
        if x:
            src.append(f"XBOX {x.pct}%/{x.source}")
        if g:
            extra = f" {g.voltage_mv}mV" if g.voltage_mv else ""
            src.append(f"G502 {g.pct}%/{g.source}{extra}")
        if src:
            self._log("  ".join(src))

        if self.force_push.is_set() or self._bitmap_due(x_eff, g_eff, x_chg, g_chg):
            self.force_push.clear()
            self._log("位图上传中…")
            self._start_upload(x_eff, g_eff, x_chg, g_chg)

        if self.force_restore.is_set():
            self.force_restore.clear()
            if self.spk.restore():
                self.last_bitmap = None
                self._log("已还原时钟")

        connected = self.spk.dev is not None
        self.lbl_link.config(text="● 已连接" if connected else "● 未连接",
                             fg=OK if connected else WARN)

    def _start_upload(self, x_pct, g_pct, x_chg=False, g_chg=False) -> None:
        """位图上传要 5~6 秒，放后台线程，避免冻结界面。"""
        if self._uploading:
            return
        self._uploading = True

        def run() -> None:
            ok = self.spk.push_bitmap(x_pct, g_pct, x_chg, g_chg)
            self.q.put(("uploaded", ok, x_pct, g_pct, x_chg, g_chg))

        threading.Thread(target=run, daemon=True).start()

    def _bitmap_due(self, x_pct, g_pct, x_chg=False, g_chg=False) -> bool:
        """位图写入会磨损 flash，只在电量或充电状态明显变化时才重传。"""
        if self.last_bitmap is None:
            return True
        if time.monotonic() - self.last_upload < 90:
            return False
        lx, lg, lxc, lgc = self.last_bitmap
        if x_chg != lxc or g_chg != lgc:
            return True
        if (lx is None) != (x_pct is None) or (lg is None) != (g_pct is None):
            return True
        if x_pct is not None and lx is not None and abs(x_pct - lx) >= 3:
            return True
        if g_pct is not None and lg is not None and abs(g_pct - lg) >= 3:
            return True
        return False

    @staticmethod
    def _line_of(x_pct, g_pct) -> tuple[str, list]:
        def part(label, pct):
            if pct is None:
                return f"{label} --"
            return f"{label} {pct:>2}{'!' if pct < 20 else ''}"
        return f"{part('XB', x_pct)} {part('MS', g_pct)}", []

    def _draw_preview(self, x_pct, g_pct, x_chg=False, g_chg=False) -> None:
        f = layout_dual(
            x_pct, g_pct,
            state_word(x_pct, x_chg), state_word(g_pct, g_chg),
        )
        img = f.to_image(scale=max(2, int(round(3 * self.k))))
        self.photo = ImageTk.PhotoImage(img)
        self.canvas.delete("all")
        self.canvas.create_image(0, 0, anchor="nw", image=self.photo)

    def _log(self, text: str) -> None:
        self.lbl_log.config(text=text[:90])

    def _push_now(self) -> None:
        self.force_push.set()

    def _restore(self) -> None:
        self.force_restore.set()

    def on_close(self) -> None:
        """有托盘图标就收进托盘，没有则直接退出。"""
        if self.tray_icon is not None:
            self.root.withdraw()
        else:
            self.shutdown()

    def show_window(self) -> None:
        self.root.deiconify()
        self.root.lift()
        # 只在唤起时短暂置顶，随后恢复普通层级
        self.root.attributes("-topmost", True)
        self.root.focus_force()
        self.root.after(900, lambda: self.root.attributes("-topmost", False))

    def shutdown(self) -> None:
        if self.tray_icon is not None:
            try:
                self.tray_icon.stop()
            except Exception:
                pass
            self.tray_icon = None
        self.running = False
        self.logi.close()
        self.spk.close()
        self.root.destroy()


class Speaker:
    """音箱控制口的持有者。"""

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
        st = pixelbar.query_state(ctrl)
        if st and len(st) >= 4:
            self.rgb = (st[1], st[2], st[3])
        return True

    def push(self, line: str, x_pct, g_pct) -> bool:
        if self.dev is None and not self.connect():
            return False
        raw = line.encode("utf-8")
        if len(line) > 48 or len(raw) > 48:
            return False
        try:
            assert self.dev is not None
            self.dev.send(pixelbar.CMD_TEXT, bytes([0x00, len(line)]) + raw)
            time.sleep(0.05)
            self.dev.send(
                pixelbar.CMD_DISPLAY,
                bytes([0x01, *self.rgb, 0x00, 0x02, 0x00, 0x01, 0xFF]),
            )
            return True
        except Exception:
            self.dev = None
            return False

    def push_bitmap(self, x_pct, g_pct, x_chg=False, g_chg=False) -> bool:
        """上传 256x32 位图并切到该类别。会写 flash，需调用方节流。"""
        if self.dev is None and not self.connect():
            return False
        try:
            from core.render import layout_dual
            frame = layout_dual(
                x_pct, g_pct,
                state_word(x_pct, x_chg), state_word(g_pct, g_chg),
            )
            assert self.dev is not None
            ok = pixelbar.upload_bitmap(
                self.dev, frame.to_bytes(), category=2, option=0
            )
            if not ok:
                self.dev = None
            return ok
        except Exception:
            self.dev = None
            return False

    def restore(self) -> bool:
        if self.dev is None and not self.connect():
            return False
        try:
            assert self.dev is not None
            self.dev.send(
                pixelbar.CMD_DISPLAY,
                bytes([0x02, *self.rgb, 0x00, 0x01, 0x00, 0xFF, 0xFF]),
            )
            return True
        except Exception:
            self.dev = None
            return False

    def close(self) -> None:
        if self.dev is not None:
            try:
                self.dev.close()
            except Exception:
                pass
        self.dev = None


def setup_tray(root: tk.Tk, app: "App") -> None:
    """建托盘图标。菜单回调跑在托盘线程，必须转回主线程操作 tk。"""
    try:
        import pystray
        from PIL import Image, ImageDraw
    except Exception:
        return

    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([5, 19, 49, 45], radius=5, fill=(47, 182, 217, 255))
    d.rectangle([49, 26, 57, 38], fill=(47, 182, 217, 255))
    d.rectangle([11, 26, 30, 38], fill=(8, 11, 16, 255))

    def show(icon, item):
        root.after(0, app.show_window)

    def do_push(icon, item):
        app.force_push.set()

    def do_restore(icon, item):
        app.force_restore.set()

    def quit_(icon, item):
        root.after(0, app.shutdown)

    menu = pystray.Menu(
        pystray.MenuItem("显示窗口", show, default=True),
        pystray.MenuItem("立即推送", do_push),
        pystray.MenuItem("还原时钟", do_restore),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("退出", quit_),
    )

    icon = pystray.Icon("halo_pixelbar", img, "Halo PixelBar 电量", menu)
    app.tray_icon = icon
    threading.Thread(target=icon.run, daemon=True).start()


def main() -> None:
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--tray", action="store_true", help="启动后隐藏到托盘")
    args, _ = ap.parse_known_args()

    if not acquire_single_instance():
        # 已有实例在跑：手动双击就把它的窗口拎出来，开机自启场景直接安静退出
        if not args.tray:
            activate_existing()
        return

    root = tk.Tk()
    app = App(root)
    app.tray_mode = args.tray
    root.protocol("WM_DELETE_WINDOW", app.on_close)

    setup_tray(root, app)
    if args.tray:
        root.withdraw()

    root.mainloop()


if __name__ == "__main__":
    main()
