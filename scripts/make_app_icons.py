"""Make the home-screen app icons (static/img/app-icon-*.png) from the party robot.

Run with any Python that has Pillow (the app itself doesn't need it):
    python3 scripts/make_app_icons.py
"""

from pathlib import Path

from PIL import Image

IMG = Path(__file__).resolve().parent.parent / "src" / "bartendro" / "web" / "static" / "img"
SIZES = (180, 192, 512)  # 180: Apple touch icon; 192 and 512: the web app manifest
BACKGROUND = (255, 255, 255, 255)
FILL = 0.8  # the robot's share of the icon (Apple rounds the corners; Android may crop to a circle)

robot = Image.open(IMG / "partyrobot.png").convert("RGBA")
for size in SIZES:
    icon = Image.new("RGBA", (size, size), BACKGROUND)
    scale = size * FILL / max(robot.size)
    r = robot.resize((round(robot.width * scale), round(robot.height * scale)), Image.LANCZOS)
    icon.alpha_composite(r, ((size - r.width) // 2, (size - r.height) // 2))
    icon.convert("RGB").save(IMG / f"app-icon-{size}.png", optimize=True)
    print(IMG / f"app-icon-{size}.png")
