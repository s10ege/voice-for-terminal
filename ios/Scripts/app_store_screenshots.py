"""Makes the pictures for the App Store page and the README from those AppStoreScreenshotTests took.

Usage: app_store_screenshots.py RAW_DIR OUT_DIR [--font FILE] [--mono-font FILE]
       app_store_screenshots.py --sentence

RAW_DIR holds one folder per display size. OUT_DIR gets the same folders with the App Store pictures:
the size of the raw picture, one short line of text, one plain background, no device frame.
OUT_DIR/readme gets small plain ones and the Markdown to show them with alt text.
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
COMPUTER = "3-computer"  # drawn here, the others come from the Simulator
LINES = {
    "1-main-screen": "Speak, and it lands at your cursor",
    "2-lock-screen": "Record from the Lock Screen",
    COMPUTER: "In a document or your terminal",
    "4-transcript": "See the Transcript here too",
    "5-connection-choice": "Same Wi-Fi or Anywhere",
    "6-pairing": "Pair once with a QR code",
}
# The made-up Transcript, on the iPhone and on the computer.
SENTENCE = "Let us move the meeting to Thursday and send the new plan today."
# Caption and alt text in the README, which shows only these.
README = {
    "1-main-screen": (
        "Main screen",
        "Main screen of the iPhone app with the paired Receiver and the button that starts a Dictation",
    ),
    "2-lock-screen": (
        "Lock Screen",
        "iPhone Lock Screen while a Dictation is listening, with the running time and a Stop button",
    ),
    COMPUTER: (
        "On your computer",
        "Drawing of a document window and a terminal window, each with the Transcript at the cursor",
    ),
    "6-pairing": (
        "Pairing",
        "The iPhone app asks whether to pair with the Receiver whose QR code was scanned",
    ),
}
README_WIDTH = 600
README_MAX_BYTES = 200_000
BACKGROUND = (13, 15, 20)  # the background of the app icon
TEXT = (255, 255, 255)
BORDER = (128, 134, 146)  # visible on a light and on a dark page


def load_font(path: str, size: int, weight: str = "Regular") -> ImageFont.FreeTypeFont:
    font = ImageFont.truetype(path, size)
    try:
        font.set_variation_by_name(weight)
    except (OSError, ValueError):
        pass  # not a variable font
    return font


def rounded(image: Image.Image) -> Image.Image:
    """A mask with round corners, drawn larger first so that the edge is smooth."""
    width, height = image.size
    mask = Image.new("L", (width * 2, height * 2), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, width * 2 - 1, height * 2 - 1), radius=round(width * 0.12), fill=255)
    return mask.resize(image.size, Image.Resampling.LANCZOS)


def wrap(text: str, font: ImageFont.FreeTypeFont, width: float) -> list[str]:
    lines = [""]
    for word in text.split():
        longer = f"{lines[-1]} {word}".strip()
        if font.getlength(longer) <= width:
            lines[-1] = longer
        else:
            lines.append(word)
    return lines


def draw_computer(size: tuple[int, int], font_path: str, mono_path: str) -> Image.Image:
    """Two plain made-up windows that belong to no real system or program."""
    width, height = size
    unit = width / 100
    screen = Image.new("RGB", size, (205, 212, 224))
    draw = ImageDraw.Draw(screen)

    def window(top: float, bottom: float, title: str, colours: tuple, prompt: str, path: str) -> None:
        body, bar, ink, faint = colours
        box = (5 * unit, top, 95 * unit, bottom)
        bar_bottom = top + 11 * unit
        draw.rounded_rectangle(box, radius=3 * unit, fill=body, outline=faint, width=3)
        draw.rounded_rectangle((box[0], top, box[2], bar_bottom), radius=3 * unit, fill=bar, corners=(True, True, False, False))
        draw.text(((box[0] + box[2]) / 2, (top + bar_bottom) / 2), title, font=load_font(font_path, round(4.4 * unit), "Semibold"), fill=ink, anchor="mm")
        font = load_font(path, round(6 * unit))
        left, y, step = 11 * unit, bar_bottom + 9 * unit, 9.5 * unit
        lines = wrap(prompt + SENTENCE, font, 78 * unit)
        for line in lines:
            draw.text((left, y), line, font=font, fill=ink, anchor="ls")
            y += step
        cursor = left + font.getlength(lines[-1]) + 0.8 * unit
        draw.rectangle((cursor, y - step - 5.2 * unit, cursor + 0.6 * unit, y - step + 1.2 * unit), fill=(59, 125, 242))

    middle = height / 2
    window(7 * unit, middle - 4 * unit, "Document", ((255, 255, 255), (236, 238, 243), (28, 30, 36), (170, 176, 188)), "", font_path)
    window(middle + 4 * unit, height - 7 * unit, "Terminal", ((24, 27, 35), (44, 48, 60), (232, 235, 241), (90, 96, 110)), "> ", mono_path)
    return screen


def app_store_picture(screen: Image.Image, line: str, font_path: str) -> Image.Image:
    width, height = screen.size
    header = round(height * 0.115)
    margin = round(height * 0.025)
    screen_height = height - header - margin
    screen_width = round(width * screen_height / height)

    # One text size for all pictures, so the longest line decides.
    longest = max(load_font(font_path, 100, "Semibold").getlength(text) for text in LINES.values())
    size = int(100 * width * 0.88 / longest)

    picture = Image.new("RGB", screen.size, BACKGROUND)
    small = screen.resize((screen_width, screen_height), Image.Resampling.LANCZOS)
    picture.paste(small, ((width - screen_width) // 2, header), rounded(small))
    ImageDraw.Draw(picture).text(
        (width / 2, header / 2), line, font=load_font(font_path, size, "Semibold"), fill=TEXT, anchor="mm"
    )
    return picture


def readme_picture(screen: Image.Image) -> Image.Image:
    small = screen.resize((README_WIDTH, round(screen.height * README_WIDTH / screen.width)), Image.Resampling.LANCZOS)
    mask = rounded(small)
    ImageDraw.Draw(small).rounded_rectangle(
        (0, 0, small.width - 1, small.height - 1), radius=round(small.width * 0.06), outline=BORDER, width=3
    )
    small.putalpha(mask)
    return small.quantize(256, method=Image.Quantize.FASTOCTREE)


def readme_markdown() -> str:
    cells = [
        f'<td align="center" width="25%"><img src="docs/images/{name}.png" alt="{alt}" width="220"><br>{caption}</td>'
        for name, (caption, alt) in README.items()
    ]
    return "<table><tr>\n" + "\n".join(cells) + "\n</tr></table>\n"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("raw", type=pathlib.Path, nargs="?")
    parser.add_argument("out", type=pathlib.Path, nargs="?")
    parser.add_argument("--sentence", action="store_true")
    parser.add_argument("--font", default="/System/Library/Fonts/SFNS.ttf")
    parser.add_argument("--mono-font", default="/System/Library/Fonts/SFNSMono.ttf")
    options = parser.parse_args()
    if options.sentence:
        print(SENTENCE)
        return
    if not options.raw or not options.out:
        parser.error("RAW_DIR and OUT_DIR are required")

    readme = options.out / "readme"
    readme.mkdir(parents=True, exist_ok=True)
    for display, sizes in SIZES.items():
        (options.out / display).mkdir(parents=True, exist_ok=True)
        screens = {}
        for name in LINES:
            if name == COMPUTER:
                continue
            source = options.raw / display / f"{name}.png"
            if not source.is_file():
                sys.exit(f"Missing picture: {source}")
            screens[name] = Image.open(source).convert("RGB")
            if screens[name].size not in sizes:
                sys.exit(f"{source} is {screens[name].size}, Apple accepts {sorted(sizes)} for the {display} display")
        screens[COMPUTER] = draw_computer(screens["1-main-screen"].size, options.font, options.mono_font)

        for name, line in LINES.items():
            app_store_picture(screens[name], line, options.font).save(options.out / display / f"{name}.png")
            print(f"{display}/{name}.png")
        if display == "large":
            for name in README:
                target = readme / f"{name}.png"
                readme_picture(screens[name]).save(target, optimize=True)
                if target.stat().st_size > README_MAX_BYTES:
                    sys.exit(f"{target} has {target.stat().st_size} bytes, more than {README_MAX_BYTES}")
                print(f"readme/{name}.png {target.stat().st_size} bytes")
    (readme / "pictures.md").write_text(readme_markdown())


if __name__ == "__main__":
    main()
