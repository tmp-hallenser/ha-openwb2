"""Draw the icon of the integration: a house with a flash and a charging cable.

It is our own drawing, not openWB's logo. Pillow comes with Home Assistant. The
script overwrites both files in ``custom_components/openwb2/brand/``:

    .venv/bin/python scripts/draw_icon.py
"""

from pathlib import Path

from PIL import Image, ImageDraw

BRAND = Path(__file__).parent.parent / "custom_components" / "openwb2" / "brand"
FILES = {"icon.png": 256, "icon@2x.png": 512}

# Everything is drawn larger and then scaled down, which smooths the edges.
SCALE = 4
SIZE = 512
CORNER = 112
TOP, BOTTOM = (15, 118, 110), (22, 163, 74)
WHITE, BLACK = 255, 0

HOUSE = ((208, 92), (316, 190), (316, 364), (100, 364), (100, 190))
HOUSE_EDGE = 32
FLASH = ((226, 176), (152, 280), (202, 280), (188, 344), (264, 238), (212, 238))
CABLE = 26


def scaled(*values: float) -> list[float]:
    """Return coordinates or lengths in the enlarged drawing."""
    return [value * SCALE for value in values]


def draw_background() -> Image.Image:
    """Return a colour gradient from top to bottom."""
    column = Image.new("RGB", (1, SIZE))
    for y in range(SIZE):
        red, green, blue = (
            round(top + (bottom - top) * y / SIZE)
            for top, bottom in zip(TOP, BOTTOM, strict=True)
        )
        column.putpixel((0, y), (red, green, blue))
    return column.resize((SIZE * SCALE, SIZE * SCALE))


def draw_symbol() -> Image.Image:
    """Return the white part: house, flash, cable and plug."""
    symbol = Image.new("L", (SIZE * SCALE, SIZE * SCALE), BLACK)
    draw = ImageDraw.Draw(symbol)

    # The house, with round corners
    corners = [(x * SCALE, y * SCALE) for x, y in HOUSE]
    draw.polygon(corners, fill=WHITE)
    draw.line(
        corners + corners[:2], fill=WHITE, width=HOUSE_EDGE * SCALE, joint="curve"
    )
    radius = HOUSE_EDGE / 2
    for x, y in HOUSE:
        draw.ellipse(scaled(x - radius, y - radius, x + radius, y + radius), fill=WHITE)
    draw.polygon([(x * SCALE, y * SCALE) for x, y in FLASH], fill=BLACK)

    # The cable: down from the house, to the right and up to the plug
    half, width = CABLE / 2, CABLE * SCALE
    draw.rectangle(scaled(208 - half, 370, 208 + half, 414), fill=WHITE)
    draw.arc(
        scaled(208 - half, 355, 306 + half, 453 + half),
        90,
        180,
        fill=WHITE,
        width=width,
    )
    draw.rectangle(scaled(250, 453 - half, 364, 453 + half), fill=WHITE)
    draw.arc(scaled(306, 355, 404 + half, 453 + half), 0, 90, fill=WHITE, width=width)
    draw.rectangle(scaled(404 - half, 300, 404 + half, 414), fill=WHITE)

    # The plug with its two pins
    draw.rounded_rectangle(scaled(362, 222, 446, 312), 20 * SCALE, fill=WHITE)
    for left in (376, 416):
        draw.rounded_rectangle(scaled(left, 176, left + 16, 236), 8 * SCALE, fill=WHITE)
    return symbol


def draw_icon() -> Image.Image:
    """Return the complete icon with transparent corners."""
    length = SIZE * SCALE
    shape = Image.new("L", (length, length), BLACK)
    ImageDraw.Draw(shape).rounded_rectangle(
        (0, 0, length - 1, length - 1), CORNER * SCALE, fill=WHITE
    )
    icon = draw_background().convert("RGBA")
    icon.paste((255, 255, 255, 255), (0, 0), draw_symbol())
    icon.putalpha(shape)
    return icon


def main() -> None:
    """Write the icon in both sizes."""
    icon = draw_icon()
    for name, size in FILES.items():
        icon.resize((size, size), Image.Resampling.LANCZOS).save(
            BRAND / name, optimize=True
        )
        print(f"{name}: {size} x {size}")


if __name__ == "__main__":
    main()
