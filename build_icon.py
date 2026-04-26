from pathlib import Path

from PIL import Image, ImageDraw


BASE_DIR = Path(__file__).resolve().parent
ICON_PATH = BASE_DIR / "app_icon.ico"


def main() -> None:
    img = Image.new("RGBA", (256, 256), "#111827")
    draw = ImageDraw.Draw(img)

    draw.rounded_rectangle((22, 52, 234, 192), radius=30, outline="#38bdf8", width=10, fill="#0f172a")
    draw.rectangle((98, 198, 158, 214), fill="#22c55e")
    draw.line((44, 28, 84, 54), fill="#38bdf8", width=10)
    draw.line((212, 28, 172, 54), fill="#38bdf8", width=10)
    draw.ellipse((102, 96, 154, 148), outline="#22c55e", width=8)
    draw.polygon([(112, 92), (112, 152), (166, 122)], fill="#22c55e")

    img.save(ICON_PATH, format="ICO", sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])
    print(f"Icono generado: {ICON_PATH}")


if __name__ == "__main__":
    main()
