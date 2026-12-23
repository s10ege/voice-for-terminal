"""Puts one short line of text above each picture that AppStoreScreenshotTests took.

Usage: app_store_screenshots.py RAW_DIR OUT_DIR [--font FILE]

RAW_DIR and OUT_DIR hold one folder per display size. Each finished picture has the size of
its raw picture, one plain background, the whole real screen and no device frame.
Accepted sizes and formats:
https://developer.apple.com/help/app-store-connect/reference/app-information/screenshot-specifications
"""

import argparse
import pathlib
import sys

from PIL import Image, ImageDraw, ImageFont

# Portrait pixels Apple accepts for "iPhone with Dynamic Island", by display.
SIZES = {
    "large": {(1260, 2736), (1290, 2796), (1320, 2868)},
    "medium": {(1179, 2556), (1206, 2622)},
}
LINES = {
    "1-main-screen": "Speak here, read in your terminal",
    "2-dictation": "One tap starts a Dictation",
    "3-lock-screen": "Keeps listening on the Lock Screen",
    "4-transcript": "See the Transcript here too",
    "5-connection-choice": "Same Wi-Fi or Anywhere",
    "6-pairing": "Pair once with a QR code",
}
BACKGROUND = (13, 15, 20)  # the background of the app icon
TEXT = (255, 255, 255)
SYSTEM_FONT = "/System/Library/Fonts/SFNS.ttf"


def load_font(path: str, size: int) -> ImageFont.FreeTypeFont:
    font = ImageFont.truetype(path, size)
    try:
        font.set_variation_by_name("Semibold")
    except (OSError, ValueError):
        pass  # not a variable font
    return font


def compose(raw: Image.Image, line: str, font_path: str) -> Image.Image:
    width, height = raw.size
    header = round(height * 0.115)
    margin = round(height * 0.025)
    screen_height = height - header - margin
    screen_width = round(width * screen_height / height)

    # One text size for all pictures, so the longest line decides.
    size = 200
    longest = max(LINES.values(), key=lambda text: load_font(font_path, 100).getlength(text))
    while load_font(font_path, size).getlength(longest) > width * 0.88:
        size -= 1

    picture = Image.new("RGB", raw.size, BACKGROUND)
    screen = raw.convert("RGB").resize((screen_width, screen_height), Image.Resampling.LANCZOS)
    corners = Image.new("L", screen.size, 0)
    ImageDraw.Draw(corners).rounded_rectangle(
        (0, 0, screen_width - 1, screen_height - 1), radius=round(screen_width * 0.06), fill=255
    )
    picture.paste(screen, ((width - screen_width) // 2, header), corners)
    ImageDraw.Draw(picture).text(
        (width / 2, header / 2), line, font=load_font(font_path, size), fill=TEXT, anchor="mm"
    )
    return picture


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("raw", type=pathlib.Path)
    parser.add_argument("out", type=pathlib.Path)
    parser.add_argument("--font", default=SYSTEM_FONT)
    options = parser.parse_args()

    for display, sizes in SIZES.items():
        (options.out / display).mkdir(parents=True, exist_ok=True)
        for name, line in LINES.items():
            source = options.raw / display / f"{name}.png"
            if not source.is_file():
                sys.exit(f"Missing picture: {source}")
            with Image.open(source) as raw:
                if raw.size not in sizes:
                    sys.exit(f"{source} is {raw.size}, Apple accepts {sorted(sizes)} for the {display} display")
                compose(raw, line, options.font).save(options.out / display / f"{name}.png")
            print(f"{display}/{name}.png")


if __name__ == "__main__":
    main()
