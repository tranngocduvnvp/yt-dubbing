"""Vẽ icon ứng dụng (nền gradient đỏ-cam, nút play, sóng âm) → packaging/icon.png + icon.ico. Cần Pillow."""

from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).parent
N = 1024


def draw() -> Image.Image:
    grad = Image.new("RGBA", (N, N))
    px = grad.load()
    a, b = (255, 77, 77), (255, 138, 61)
    for y in range(N):
        for x in range(N):
            t = (x + y) / (2 * N - 2)
            px[x, y] = tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3)) + (255,)
    mask = Image.new("L", (N, N), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, N - 1, N - 1), radius=int(N * 0.23), fill=255)
    img = Image.new("RGBA", (N, N), (0, 0, 0, 0))
    img.paste(grad, (0, 0), mask)
    d = ImageDraw.Draw(img)
    s = N / 32
    d.polygon([(12 * s, 9.5 * s), (12 * s, 22.5 * s), (22 * s, 16 * s)], fill="white")
    w = int(1.8 * s)
    d.arc((19.5 * s, 10.5 * s, 26.5 * s, 21.5 * s), start=-55, end=55, fill=(255, 255, 255, 220), width=w)
    return img


def main() -> None:
    img = draw()
    img.resize((512, 512), Image.LANCZOS).save(HERE / "icon.png")
    img.save(HERE / "icon.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print("icon.png, icon.ico")


if __name__ == "__main__":
    main()
