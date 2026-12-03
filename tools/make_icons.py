"""Regenerate the favicon set from one definition.

Run when the mark changes:  .venv/bin/python tools/make_icons.py

Pillow is a BUILD-TIME tool, not an app dependency -- the outputs are committed
and the running app only ever serves static bytes. Keep it that way; adding an
imaging library to the runtime image to draw an icon that changes once a year
would be silly.

The mark is the same three bars as favicon.svg: a dashboard, rising left to
right. Drawn at 4x and downsampled so the rounded corners land smooth at 16px,
which is the size that actually appears in a browser tab.
"""

from __future__ import annotations

import os

from PIL import Image, ImageDraw

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app", "static")

BG = (79, 157, 255, 255)      # #4f9dff, the accent blue
FG = (15, 17, 21, 255)        # #0f1115, near-black so it reads on the blue

# (x, y, w, h) on a 64-unit grid, matching favicon.svg exactly.
BARS = [(15, 34, 9, 17), (27.5, 24, 9, 27), (40, 13, 9, 38)]
GRID = 64.0


def render(size: int, *, rounded: bool = True, scale: int = 4) -> Image.Image:
    big = size * scale
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    unit = big / GRID

    if rounded:
        draw.rounded_rectangle([0, 0, big - 1, big - 1], radius=14 * unit, fill=BG)
    else:
        # Apple applies its own mask and squircle, so a full-bleed square is
        # correct there -- rounding it ourselves shows as a double-rounded
        # corner with a sliver of background inside Apple's own radius.
        draw.rectangle([0, 0, big, big], fill=BG)

    for x, y, w, h in BARS:
        draw.rounded_rectangle(
            [x * unit, y * unit, (x + w) * unit, (y + h) * unit],
            radius=2.5 * unit, fill=FG,
        )
    return img.resize((size, size), Image.LANCZOS)


def write_ico(path: str, sizes: list[int]) -> None:
    """Assemble a multi-size ICO by hand.

    Pillow's ICO writer takes one image and downsamples it internally, which
    both loses the per-size render above and -- with append_images -- quietly
    wrote a single 16x16 entry. The container is a 6-byte header, a 16-byte
    directory entry per image, then the images, so writing it directly is
    less code than working around that and it is exact.

    Each entry is a PNG rather than a BMP. Every browser since IE11 reads
    PNG-in-ICO, and a BMP entry needs a bogus doubled height and a padded AND
    mask that is pure legacy ceremony.
    """
    import io
    import struct

    blobs = []
    for size in sizes:
        buf = io.BytesIO()
        render(size).save(buf, format="PNG", optimize=True)
        blobs.append(buf.getvalue())

    header = struct.pack("<HHH", 0, 1, len(sizes))          # reserved, type=icon, count
    offset = len(header) + 16 * len(sizes)
    directory = b""
    for size, blob in zip(sizes, blobs):
        # 0 means 256 in this field; every size here is smaller, but encode it
        # the standard way so a 256 entry added later is still correct.
        byte = 0 if size >= 256 else size
        directory += struct.pack(
            "<BBBBHHII", byte, byte, 0, 0, 1, 32, len(blob), offset
        )
        offset += len(blob)

    with open(path, "wb") as fh:
        fh.write(header + directory + b"".join(blobs))


def main() -> None:
    # 16 is the browser tab, 32 is the bookmark bar and Windows taskbar, 48 is
    # the Windows desktop shortcut. Anything bigger comes from the PNGs below.
    ico_sizes = [16, 32, 48]
    write_ico(os.path.join(OUT, "favicon.ico"), ico_sizes)
    print("favicon.ico", ico_sizes)

    for size, name in ((32, "favicon-32.png"), (192, "icon-192.png"), (512, "icon-512.png")):
        render(size).save(os.path.join(OUT, name), format="PNG", optimize=True)
        print(name, size)

    # Square, no transparency: iOS composites onto white and a transparent
    # corner renders as a white notch inside its mask.
    apple = render(180, rounded=False).convert("RGB")
    apple.save(os.path.join(OUT, "apple-touch-icon.png"), format="PNG", optimize=True)
    print("apple-touch-icon.png 180 (square, opaque)")


if __name__ == "__main__":
    main()
