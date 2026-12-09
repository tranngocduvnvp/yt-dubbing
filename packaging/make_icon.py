"""Logo dubAvid (dubbing any video): nền gradient tím → hồng → cam, bong bóng lời thoại trắng (lồng tiếng) chứa nút
play (video) và hai vòng sóng âm. Vẽ bằng Pillow ở 1024 px rồi thu nhỏ → packaging/icon.png (512), icon.ico (Windows,
16–256), icon-*.png cho extension Chrome. Cùng hình học với LOGO_SVG (giao diện app / popup dùng bản SVG).

    python packaging/make_icon.py
"""

from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).parent
ROOT = HERE.parent
N = 1024
S = N / 32  # lưới 32 đơn vị, giống viewBox của SVG
C1, C2, C3 = (124, 92, 255), (236, 72, 153), (255, 138, 61)  # tím, hồng, cam
INK = (168, 72, 214)  # màu nút play / sóng (giữa tím và hồng)

LOGO_SVG = """<svg viewBox="0 0 32 32" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
<defs><linearGradient id="dv" x1="0" y1="0" x2="32" y2="32" gradientUnits="userSpaceOnUse">
<stop stop-color="#7c5cff"/><stop offset=".55" stop-color="#ec4899"/><stop offset="1" stop-color="#ff8a3d"/></linearGradient></defs>
<rect width="32" height="32" rx="7.5" fill="url(#dv)"/>
<path d="M10 6h12a5 5 0 0 1 5 5v7a5 5 0 0 1-5 5h-7.5L9 27.5V23a5 5 0 0 1-4-4.9V11a5 5 0 0 1 5-5z" fill="#fff"/>
<path d="M11.5 10.6v7.8l6.3-3.9z" fill="#a848d6"/>
<path d="M20.2 12.2a3.4 3.4 0 0 1 0 4.6M22.6 10.2a6.4 6.4 0 0 1 0 8.6" stroke="#a848d6" stroke-width="1.7" fill="none" stroke-linecap="round"/>
</svg>"""


def lerp(a, b, t):
    return tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3))


def draw() -> Image.Image:
    grad = Image.new("RGB", (N, N))
    px = grad.load()
    for y in range(N):
        for x in range(N):
            t = (x + y) / (2 * N - 2)
            px[x, y] = lerp(C1, C2, t / 0.55) if t < 0.55 else lerp(C2, C3, (t - 0.55) / 0.45)
    mask = Image.new("L", (N, N), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, N - 1, N - 1), radius=int(7.5 * S), fill=255)
    img = Image.new("RGBA", (N, N), (0, 0, 0, 0))
    img.paste(grad, (0, 0), mask)
    d = ImageDraw.Draw(img)
    p = lambda x, y: (x * S, y * S)  # noqa: E731
    # bong bóng: hình chữ nhật bo góc 5..27 × 6..23 + đuôi về góc dưới trái
    d.rounded_rectangle((*p(5, 6), *p(27, 23)), radius=int(5 * S), fill="white")
    d.polygon([p(9, 21), p(9, 27.5), p(14.5, 23), p(14.5, 21)], fill="white")
    d.polygon([p(11.5, 10.6), p(11.5, 18.4), p(17.8, 14.5)], fill=INK)  # nút play
    w = int(1.7 * S)
    for cx, r in ((17.9, 3.3), (17.9, 6.3)):  # sóng âm, tâm ở mũi nút play
        d.arc((*p(cx - r, 14.5 - r), *p(cx + r, 14.5 + r)), start=-42, end=42, fill=INK, width=w)
    return img


def main() -> None:
    img = draw()
    img.resize((512, 512), Image.LANCZOS).save(HERE / "icon.png")
    img.save(HERE / "icon.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    ext = ROOT / "extension" / "icons"
    ext.mkdir(exist_ok=True)
    for n in (16, 32, 48, 128):
        img.resize((n, n), Image.LANCZOS).save(ext / f"icon-{n}.png")
    (HERE / "logo.svg").write_text(LOGO_SVG, "utf-8")
    print("icon.png, icon.ico, logo.svg, extension/icons/icon-*.png")


if __name__ == "__main__":
    main()
