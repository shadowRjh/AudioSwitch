"""生成应用图标 assets/audioswitch.ico / .png，并输出多尺寸预览 assets/icon-preview.png。

风格：**耳机小猫**（卡通贴纸风）
- 薄荷色圆角底板 + 深紫描边（贴纸感）；
- 桃色猫头 + 耳朵（粉色内耳）+ 珊瑚色耳机头梁与耳罩；
- 闭眼笑 + 腮红；
- 尺寸自适应：≥64 全细节，32–48 去掉腮红/嘴，≤24 简化为「猫头 + 耳机」剪影。

运行：python tools/make_icon.py
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"

# 配色
INK = (51, 41, 74)          # 深紫描边
PEACH = (255, 224, 204)     # 猫头
PINK = (255, 176, 176)      # 内耳 / 腮红
CORAL = (255, 122, 107)     # 耳机
CORAL_DARK = (233, 92, 78)
BG = (218, 245, 236)        # 薄荷底
BORDER = (158, 212, 194)

ICO_SIZES = [16, 20, 24, 32, 40, 48, 64, 128, 256]
SS = 4  # 超采样倍数


# --------------------------------------------------------------------- 底板


def _rounded_mask(size: int, radius: float = 0.24, inset: float = 0.03) -> Image.Image:
    ss = 4
    big = Image.new("L", (size * ss, size * ss), 0)
    d = ImageDraw.Draw(big)
    pad = size * ss * inset
    d.rounded_rectangle((pad, pad, size * ss - pad, size * ss - pad),
                        radius=size * ss * radius, fill=255)
    return big.resize((size, size), Image.LANCZOS)


def base_tile(size: int) -> Image.Image:
    tile = Image.new("RGBA", (size, size), BG + (255,))
    tile.putalpha(_rounded_mask(size))
    d = ImageDraw.Draw(tile)
    pad = size * 0.03
    d.rounded_rectangle((pad, pad, size - pad, size - pad), radius=size * 0.24,
                        outline=BORDER + (255,), width=max(1, int(size * 0.006)))
    return tile


# --------------------------------------------------------------------- 小猫


def _draw_cat(d: ImageDraw.ImageDraw, s: int, detail: int) -> None:
    """detail: 2=全细节 1=中 0=极简。s 为绘制画布尺寸。"""
    c = s * 0.5
    r = s * 0.206                      # 头半径
    w = max(2, int(s * 0.024))         # 描边宽度

    # ---- 耳朵（先画，压在后脑下）
    for sign in (-1, 1):
        ex = c + sign * r * 0.60
        tip = (ex + sign * r * 0.10, c - r * 1.30)
        d.polygon([
            (ex - sign * r * 0.34, c - r * 0.62),
            tip,
            (ex + sign * r * 0.34, c - r * 0.62),
        ], fill=PEACH + (255,), outline=INK + (255,), width=w)
        if detail >= 1:
            d.polygon([
                (ex - sign * r * 0.16, c - r * 0.72),
                (ex + sign * r * 0.05, c - r * 1.08),
                (ex + sign * r * 0.18, c - r * 0.70),
            ], fill=PINK + (255,))

    # ---- 脸
    d.ellipse((c - r, c - r * 0.98, c + r, c + r * 1.02),
              fill=PEACH + (255,), outline=INK + (255,), width=w)

    # ---- 耳机头梁（先粗描边、再细彩色 = 贴纸描边效果）
    band = (c - r * 1.06, c - r * 1.12, c + r * 1.06, c + r * 0.52)
    d.arc(band, 196, 344, fill=INK + (255,), width=int(w * 2.6))
    d.arc(band, 198, 342, fill=CORAL + (255,), width=int(w * 1.5))

    # ---- 耳罩
    cup_w, cup_h = r * 0.42, r * 0.66
    for sign in (-1, 1):
        ex = c + sign * r * 1.04
        box = (ex - cup_w / 2, c - cup_h * 0.55, ex + cup_w / 2, c + cup_h * 0.45)
        d.rounded_rectangle(box, radius=cup_w * 0.42, fill=CORAL + (255,),
                            outline=INK + (255,), width=w)

    # ---- 表情
    if detail >= 1:
        for sign in (-1, 1):  # 闭眼笑
            ex = c + sign * r * 0.36
            d.arc((ex - r * 0.16, c - r * 0.15, ex + r * 0.16, c + r * 0.09),
                  200, 340, fill=INK + (255,), width=max(2, int(w * 0.75)))
        if detail >= 2:
            d.arc((c - r * 0.08, c + r * 0.13, c + r * 0.08, c + r * 0.27),
                  20, 160, fill=INK + (255,), width=max(2, int(w * 0.7)))
            for sign in (-1, 1):  # 腮红
                bx = c + sign * r * 0.58
                d.ellipse((bx - r * 0.12, c + r * 0.14, bx + r * 0.12, c + r * 0.32),
                          fill=(255, 150, 150, 110))
    else:
        eye = r * 0.10
        for sign in (-1, 1):  # 极简：圆点眼睛
            ex = c + sign * r * 0.34
            d.ellipse((ex - eye, c - r * 0.10 - eye, ex + eye, c - r * 0.10 + eye),
                      fill=INK + (255,))


def render(size: int) -> Image.Image:
    ss = SS if size <= 128 else 2
    work = size * ss
    detail = 2 if size >= 64 else (1 if size >= 32 else 0)
    tile = base_tile(work)
    layer = Image.new("RGBA", (work, work), (0, 0, 0, 0))
    _draw_cat(ImageDraw.Draw(layer), work, detail)
    tile = Image.alpha_composite(tile, layer)
    return tile.resize((size, size), Image.LANCZOS)


def render_master(size: int = 1024) -> Image.Image:
    work = 1536
    tile = base_tile(work)
    layer = Image.new("RGBA", (work, work), (0, 0, 0, 0))
    _draw_cat(ImageDraw.Draw(layer), work, 2)
    tile = Image.alpha_composite(tile, layer)
    return tile.resize((size, size), Image.LANCZOS)


# --------------------------------------------------------------------- 预览


def make_preview(icons: dict[int, Image.Image]) -> Image.Image:
    order = sorted(icons)
    margin, gap = 18, 14
    cell = max(order)
    width = margin * 2 + sum(icons[s].width + gap for s in order)
    height = margin * 2 + cell + 20
    sheet = Image.new("RGBA", (width * 2, height), (248, 250, 249, 255))
    sheet.paste(Image.new("RGBA", (width, height), (30, 33, 38, 255)), (width, 0))
    for half in (0, 1):
        x = margin
        for s in order:
            icon = icons[s]
            sheet.alpha_composite(icon, (half * width + x, margin + cell - icon.height))
            x += icon.width + gap
    return sheet


def main() -> None:
    ASSETS.mkdir(parents=True, exist_ok=True)

    render_master(1024).save(ASSETS / "audioswitch.png")

    icons = {s: render(s) for s in ICO_SIZES}
    largest = max(ICO_SIZES)
    icons[largest].save(
        ASSETS / "audioswitch.ico",
        format="ICO",
        sizes=[(s, s) for s in ICO_SIZES],
        append_images=[icons[s] for s in ICO_SIZES if s != largest],
    )
    make_preview(icons).save(ASSETS / "icon-preview.png")

    print("已生成：")
    for name in ("audioswitch.ico", "audioswitch.png", "icon-preview.png"):
        p = ASSETS / name
        print(f"  {p}  ({p.stat().st_size} 字节)")


if __name__ == "__main__":
    main()
