"""256x32 单色位图渲染层。

Frame        点阵画布，输出 1024 字节设备位图
to_image     位图 -> 放大后的 PNG 预览（带 LED 点阵间隙与微辉光）
compose_sheet 多状态拼版，用于设计稿对比
"""

from __future__ import annotations

import os
from typing import Iterable, Sequence

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

from core.font5x7 import ADVANCE, CHAR_H, CHAR_W, FONT


class Frame:
    """256x32 单位的 1bit 画布。坐标原点在左上角。"""

    W = 256
    H = 32

    def __init__(self) -> None:
        self.buf = bytearray(self.W * self.H)

    # ---- 基础图元 ----

    def clear(self) -> None:
        self.buf = bytearray(self.W * self.H)

    def px(self, x: int, y: int, on: bool = True) -> None:
        if 0 <= x < self.W and 0 <= y < self.H:
            self.buf[y * self.W + x] = 1 if on else 0

    def hline(self, x: int, y: int, w: int, on: bool = True) -> None:
        for i in range(w):
            self.px(x + i, y, on)

    def vline(self, x: int, y: int, h: int, on: bool = True) -> None:
        for j in range(h):
            self.px(x, y + j, on)

    def rect(self, x: int, y: int, w: int, h: int, on: bool = True) -> None:
        for j in range(h):
            for i in range(w):
                self.px(x + i, y + j, on)

    def box(self, x: int, y: int, w: int, h: int, on: bool = True) -> None:
        self.hline(x, y, w, on)
        self.hline(x, y + h - 1, w, on)
        self.vline(x, y, h, on)
        self.vline(x + w - 1, y, h, on)

    def dashbox(self, x: int, y: int, w: int, h: int, step: int = 2, on: bool = True) -> None:
        for i in range(0, w, step * 2):
            self.px(x + i, y, on)
            self.px(x + i, y + h - 1, on)
        for j in range(0, h, step * 2):
            self.px(x, y + j, on)
            self.px(x + w - 1, y + j, on)

    # ---- 文本 ----

    def text(self, s: str, x: int, y: int, scale: int = 1, on: bool = True) -> int:
        """绘制 ASCII 文本，返回结束后下一个字符的 x 坐标。"""
        for ch in s:
            glyph = FONT.get(ch, FONT[" "])
            for col in range(CHAR_W):
                bits = glyph[col]
                for row in range(CHAR_H):
                    if bits >> row & 1:
                        for a in range(scale):
                            for b in range(scale):
                                self.px(x + col * scale + a, y + row * scale + b, on)
            x += ADVANCE * scale
        return x

    @staticmethod
    def text_width(s: str, scale: int = 1) -> int:
        return len(s) * ADVANCE * scale - scale

    # ---- 电池图标 ----

    def battery(
        self,
        x: int,
        y: int,
        pct: float,
        w: int = 60,
        h: int = 12,
        cells: int = 6,
        charging: bool = False,
        on: bool = True,
    ) -> None:
        """电池图标：轮廓 + 正极触点 + 分段电量格。

        已充电的格子填实，未充电的格子用棋盘点阵表示"熄灭的灯"，
        在 1bit 屏上用密度差做出层次。
        """
        pct = max(0.0, min(100.0, float(pct)))
        self.box(x, y, w, h, on)

        tip_h = max(2, h // 2)
        self.rect(x + w, y + (h - tip_h) // 2, 2, tip_h, on)

        inner_w = w - 4
        if cells <= 0 or inner_w <= cells * 2:
            fill_w = int(round(inner_w * pct / 100.0))
            if fill_w > 0:
                self.rect(x + 2, y + 2, fill_w, h - 4, on)
            return

        cell_w = (inner_w - (cells - 1)) // cells
        if cell_w <= 0:
            return
        filled = int(round(pct / 100.0 * cells))

        for i in range(cells):
            cx = x + 2 + i * (cell_w + 1)
            if i < filled:
                self.rect(cx, y + 2, cell_w, h - 4, on)
            else:
                for j in range(2, h - 2, 2):
                    for k in range(0, cell_w, 2):
                        self.px(cx + k, y + j, on)

        if charging:
            mid = x + w // 2
            for j in range(2, h - 2):
                self.px(mid, y + j, not on)

    # ---- 导出 ----

    def to_bytes(self) -> bytes:
        """打包成设备位图格式：payload[(row//8)*256 + col] |= 1 << (row%8)。"""
        out = bytearray(1024)
        for col in range(self.W):
            for row in range(self.H):
                if self.buf[row * self.W + col]:
                    out[(row // 8) * 256 + col] |= 1 << (row % 8)
        return bytes(out)

    def to_image(
        self,
        scale: int = 6,
        fg: tuple[int, int, int] = (214, 244, 255),
        bg: tuple[int, int, int] = (6, 9, 12),
        gap: float = 0.22,
        glow: float = 0.5,
    ) -> Image.Image:
        img = Image.new("RGB", (self.W * scale, self.H * scale), bg)
        d = ImageDraw.Draw(img)
        # 间隙不能吃掉整个像素单元，否则小倍率下矩形宽高会变成 0 或负数
        g = max(0, min(int(scale * gap), (scale - 1) // 2))
        for y in range(self.H):
            row = y * self.W
            for x in range(self.W):
                if self.buf[row + x]:
                    d.rectangle(
                        [x * scale + g, y * scale + g,
                         x * scale + scale - g - 1, y * scale + scale - g - 1],
                        fill=fg,
                    )
        if glow > 0:
            halo = img.filter(ImageFilter.GaussianBlur(scale * 0.7))
            halo = halo.point(lambda v: int(v * glow))
            img = ImageChops.lighter(img, halo)
        return img


# ---------------------------------------------------------------- 版式


LEFT_X = 12
RIGHT_X = 144
SEAM_X = 127


def _pct_text(f: Frame, pct: int, x: int) -> None:
    s = str(pct)
    if len(s) <= 2:
        f.text(s, x, 11, 3)
    else:
        # 三位数降到 2 倍高，垂直居中于两位数的视觉中线
        f.text(s, x, 14, 2)


def layout_dual(
    xbox_pct: int | None,
    mouse_pct: int | None,
    xbox_state: str = "FULL",
    mouse_state: str = "GOOD",
) -> Frame:
    """双设备版式。pct 为 None 表示未连接。"""
    f = Frame()
    f.vline(SEAM_X, 2, 28)

    # 左：Xbox
    f.text("XBOX", LEFT_X, 1)
    if xbox_pct is None:
        f.text("--", LEFT_X, 11, 3)
        f.dashbox(52, 11, 60, 12)
    else:
        _pct_text(f, xbox_pct, LEFT_X)
        f.battery(52, 11, xbox_pct)
    f.text(xbox_state, 52, 24)

    # 右：G502
    f.text("G502", RIGHT_X, 1)
    if mouse_pct is None:
        f.text("--", RIGHT_X, 11, 3)
        f.dashbox(184, 11, 60, 12)
    else:
        _pct_text(f, mouse_pct, RIGHT_X)
        f.battery(184, 11, mouse_pct)
    f.text(mouse_state, 184, 24)

    return f


# ---------------------------------------------------------------- 拼版


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for p in (
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\msyhl.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
    ):
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except OSError:
                continue
    return ImageFont.load_default()


def compose_sheet(
    items: Sequence[tuple[str, str, Frame]],
    path: str,
    scale: int = 6,
    title: str = "Halo PixelBar 256x32",
) -> str:
    """把多个状态渲染成一张对比板。items = [(标题, 副标题, Frame)]。"""
    pad = 48
    sw, sh = Frame.W * scale, Frame.H * scale
    bezel = 14
    band = 5
    block_h = 26 + bezel + sh + band + 40

    width = sw + bezel * 2 + pad * 2
    height = pad + 52 + block_h * len(items) + pad

    sheet = Image.new("RGB", (width, height), (245, 246, 249))
    d = ImageDraw.Draw(sheet)

    d.text((pad, pad - 6), title, fill=(28, 30, 36), font=_load_font(22))
    d.text((pad, pad + 22), "单色 1bit 点阵 · 预览按 6 倍放大", fill=(122, 126, 136), font=_load_font(14))

    y = pad + 52
    for label, sub, frame in items:
        d.text((pad, y), label, fill=(40, 44, 52), font=_load_font(16))
        d.text((width - pad, y + 2), sub, fill=(130, 134, 145), font=_load_font(13), anchor="ra")
        y += 26

        # 机身底板
        d.rounded_rectangle(
            [pad, y, pad + sw + bezel * 2, y + sh + bezel * 2 - 2],
            radius=10, fill=(16, 18, 22),
        )
        screen = frame.to_image(scale=scale)
        sheet.paste(screen, (pad + bezel, y + bezel))

        # 深渊灯带
        by = y + sh + bezel * 2 + 4
        for i in range(sw + bezel * 2):
            t = i / max(1, sw + bezel * 2 - 1)
            c = (int(10 + 20 * t), int(120 + 70 * t), int(150 + 60 * t))
            d.line([(pad + i, by), (pad + i, by + band)], fill=c)

        y += sh + bezel * 2 + band + 34

    sheet.save(path)
    return path
