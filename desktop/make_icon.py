"""生成 DK 影片快筛 Windows 多分辨率图标 desktop/icon.ico。"""

from __future__ import annotations

from pathlib import Path
from PIL import Image, ImageDraw


def main() -> None:
    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # 深色圆角底板 + 翡翠绿微亮描边
    draw.rounded_rectangle(
        (12, 12, size - 12, size - 12),
        radius=52,
        fill=(14, 20, 31, 255),
        outline=(56, 217, 169, 235),
        width=8,
    )

    # 胶片齿孔（左侧与右侧）
    hole_color = (34, 46, 66, 255)
    for y in (54, 98, 142, 186):
        draw.rounded_rectangle((34, y, 52, y + 18), radius=4, fill=hole_color)
        draw.rounded_rectangle((size - 52, y, size - 34, y + 18), radius=4, fill=hole_color)

    # 中央高亮播放三角（翡翠绿渐变近似双层）
    draw.polygon([(94, 72), (190, 128), (94, 184)], fill=(56, 217, 169, 255))
    draw.polygon([(104, 88), (170, 128), (104, 168)], fill=(116, 240, 200, 255))

    out_path = Path(__file__).resolve().parent / "icon.ico"
    img.save(
        out_path,
        format="ICO",
        sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)],
    )
    print(f"Generated {out_path} ({out_path.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
