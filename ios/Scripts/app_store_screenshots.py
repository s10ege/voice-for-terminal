"""Makes the pictures for the App Store page and the README from the screens AppStoreScreenshotTests took.

Usage: app_store_screenshots.py RAW_DIR OUT_DIR [--font FILE] [--mono-font FILE]
       app_store_screenshots.py --pairing-code

RAW_DIR holds one folder per display size. OUT_DIR gets the same folders with the App Store pictures:
the size of the raw screen, one short line of text, one plain background, no device frame.
OUT_DIR/readme gets small ones without that line and the Markdown to show them with alt text.
Accepted sizes and formats:
https://developer.apple.com/help/app-store-connect/reference/app-information/screenshot-specifications
"""

import argparse
import pathlib
import sys

import segno
from PIL import Image, ImageDraw, ImageFont

# Portrait pixels Apple accepts for "iPhone with Dynamic Island", by display.
SIZES = {
    "large": {(1260, 2736), (1290, 2796), (1320, 2868)},
    "medium": {(1179, 2556), (1206, 2622)},
}
# Made up: this address and token belong to no Receiver.
PAIRING_CODE = '{"v":1,"url":"https://example.ts.net","token":"example-token"}'
SENTENCE = "Let us move the meeting to Thursday and send the new plan today."
# Each picture: the line above it in the App Store, its caption and its alt text in the README.
PICTURES = {
    "1-main-screen": (
        "Speak, and it lands at your cursor",
        "Main screen",
        "Main screen of the iPhone app with a paired Receiver and the Start Dictation button",
    ),
    "2-pairing": (
        "Pair once with a QR code",
        "Pairing",
        "A computer shows the Pairing QR code, and the iPhone app asks whether to pair with that Receiver",
    ),
    "3-lock-screen-widget": (
        "Start from the Lock Screen",
        "Round widget",
        "iPhone Lock Screen with the round Dictate widget, a microphone, below the clock",
    ),
    "4-lock-screen-recording": (
        "Tap Stop, and it is sent",
        "Recording",
        "iPhone Lock Screen during a Dictation: Recording, the running time and a Stop button",
    ),
    "5-computer": (
        "In a document or your terminal",
        "On your computer",
        "Drawing of a document window and a terminal window, each with the Transcript at the cursor",
    ),
}
README_WIDTH = 600
README_MAX_BYTES = 300_000
BACKGROUND = (13, 15, 20)  # the background of the app icon
TEXT = (255, 255, 255)
BORDER = (128, 134, 146)  # visible on a light and on a dark page
DESKTOP = (205, 212, 224)
LIGHT = ((255, 255, 255), (236, 238, 243), (28, 30, 36), (170, 176, 188))  # body, title bar, text, outline
DARK = ((24, 27, 35), (44, 48, 60), (232, 235, 241), (90, 96, 110))


class Fonts:
    def __init__(self, text: str, mono: str) -> None:
        self.text = text
        self.mono = mono

    @staticmethod
    def load(path: str, size: float, weight: str = "Regular") -> ImageFont.FreeTypeFont:
        font = ImageFont.truetype(path, round(size))
        try:
            font.set_variation_by_name(weight)
        except (OSError, ValueError):
            pass  # not a variable font
        return font


def rounded(size: tuple[int, int], radius: float) -> Image.Image:
    """A mask with round corners, drawn larger first so that the edge is smooth."""
    mask = Image.new("L", (size[0] * 2, size[1] * 2), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size[0] * 2 - 1, size[1] * 2 - 1), radius=radius * 2, fill=255)
    return mask.resize(size, Image.Resampling.LANCZOS)


def wrap(text: str, font: ImageFont.FreeTypeFont, width: float) -> list[str]:
    lines = [""]
    for word in text.split():
        longer = f"{lines[-1]} {word}".strip()
        if font.getlength(longer) <= width:
            lines[-1] = longer
        else:
            lines.append(word)
    return lines


def draw_window(draw: ImageDraw.ImageDraw, box: tuple, title: str, colours: tuple, unit: float, fonts: Fonts) -> float:
    """A plain made-up window that belongs to no real system or program. Returns where its content starts."""
    body, bar, ink, outline = colours
    left, top, right, _ = box
    bar_bottom = top + 11 * unit
    draw.rounded_rectangle(box, radius=3 * unit, fill=body, outline=outline, width=3)
    draw.rounded_rectangle((left, top, right, bar_bottom), radius=3 * unit, fill=bar, corners=(True, True, False, False))
    font = fonts.load(fonts.text, 4.4 * unit, "Semibold")
    draw.text(((left + right) / 2, (top + bar_bottom) / 2), title, font=font, fill=ink, anchor="mm")
    return bar_bottom


def computer_screen(size: tuple[int, int], fonts: Fonts) -> Image.Image:
    width, height = size
    unit = width / 100
    screen = Image.new("RGB", size, DESKTOP)
    draw = ImageDraw.Draw(screen)
    middle = height / 2
    for top, bottom, title, colours, prompt, path in (
        (7 * unit, middle - 4 * unit, "Document", LIGHT, "", fonts.text),
        (middle + 4 * unit, height - 7 * unit, "Terminal", DARK, "> ", fonts.mono),
    ):
        y = draw_window(draw, (5 * unit, top, 95 * unit, bottom), title, colours, unit, fonts) + 9 * unit
        font = fonts.load(path, 6 * unit)
        lines = wrap(prompt + SENTENCE, font, 78 * unit)
        for line in lines:
            draw.text((11 * unit, y), line, font=font, fill=colours[2], anchor="ls")
            y += 9.5 * unit
        baseline = y - 9.5 * unit
        cursor = 11 * unit + font.getlength(lines[-1]) + 0.8 * unit
        draw.rectangle((cursor, baseline - 5.2 * unit, cursor + 0.6 * unit, baseline + 1.2 * unit), fill=(59, 125, 242))
    return screen


def pairing_screen(question: Image.Image, fonts: Fonts) -> Image.Image:
    """The drawn computer with the QR code above the middle of the real screen, where the app asks."""
    width, height = question.size
    unit = width / 100
    split = round(height * 0.52)
    screen = Image.new("RGB", question.size, DESKTOP)
    draw = ImageDraw.Draw(screen)
    box = (5 * unit, 5 * unit, 95 * unit, split - 5 * unit)
    top = draw_window(draw, box, "Terminal", DARK, unit, fonts)
    draw.text((11 * unit, top + 9 * unit), "> voice-qr", font=fonts.load(fonts.mono, 5 * unit), fill=DARK[2], anchor="ls")

    modules = [list(row) for row in segno.make(PAIRING_CODE, error="m").matrix]
    quiet = 4
    top += 13 * unit
    module = int((box[3] - 4 * unit - top) // (len(modules) + 2 * quiet))
    side = module * (len(modules) + 2 * quiet)
    left = round((width - side) / 2)
    top = round(top)
    draw.rectangle((left, top, left + side - 1, top + side - 1), fill=(255, 255, 255))
    for y, row in enumerate(modules):
        for x, dark in enumerate(row):
            if dark:
                corner = (left + (x + quiet) * module, top + (y + quiet) * module)
                draw.rectangle((*corner, corner[0] + module - 1, corner[1] + module - 1), fill=(0, 0, 0))

    part_height = height - split
    start = (height - part_height) // 2
    screen.paste(question.crop((0, start, width, start + part_height)), (0, split))
    return screen


def widget_screen(lock_screen: Image.Image, clock_bottom: float) -> Image.Image:
    """The round widget as iOS shows it: a microphone on a light, see-through circle below the clock."""
    width, height = lock_screen.size
    # Measured in the iOS 26 Simulator: the row for widgets starts a little above the end of the clock's frame.
    scale = 4  # drawn larger first so that the edges are smooth
    side = round(width * 0.17)
    big = side * scale
    circle = Image.new("L", (big, big), 0)
    ImageDraw.Draw(circle).ellipse((0, 0, big - 1, big - 1), fill=70)
    microphone = Image.new("L", (big, big), 0)
    draw = ImageDraw.Draw(microphone)

    def at(*values: float) -> tuple:
        return tuple(value * big for value in values)

    line = round(big * 0.042)
    draw.rounded_rectangle(at(0.41, 0.24, 0.59, 0.56), radius=big * 0.09, fill=255)
    draw.arc(at(0.335, 0.33, 0.665, 0.65), 0, 180, fill=255, width=line)
    draw.line(at(0.5, 0.64, 0.5, 0.74), fill=255, width=line)
    draw.rounded_rectangle(at(0.41, 0.725, 0.59, 0.767), radius=line / 2, fill=255)

    screen = lock_screen.copy()
    place = ((width - side) // 2, round(height * clock_bottom - width * 0.05))
    for layer in (circle, microphone):
        screen.paste((255, 255, 255), place, layer.resize((side, side), Image.Resampling.LANCZOS))
    return screen


def app_store_picture(screen: Image.Image, line: str, fonts: Fonts) -> Image.Image:
    width, height = screen.size
    header = round(height * 0.115)
    margin = round(height * 0.025)
    screen_height = height - header - margin
    small = screen.resize((round(width * screen_height / height), screen_height), Image.Resampling.LANCZOS)

    # One text size for all pictures, so the longest line decides.
    longest = max(fonts.load(fonts.text, 100, "Semibold").getlength(texts[0]) for texts in PICTURES.values())
    font = fonts.load(fonts.text, int(100 * width * 0.88 / longest), "Semibold")

    picture = Image.new("RGB", screen.size, BACKGROUND)
    picture.paste(small, ((width - small.width) // 2, header), rounded(small.size, small.width * 0.06))
    ImageDraw.Draw(picture).text((width / 2, header / 2), line, font=font, fill=TEXT, anchor="mm")
    return picture


def readme_picture(screen: Image.Image) -> Image.Image:
    small = screen.resize((README_WIDTH, round(screen.height * README_WIDTH / screen.width)), Image.Resampling.LANCZOS)
    radius = small.width * 0.06
    ImageDraw.Draw(small).rounded_rectangle(
        (0, 0, small.width - 1, small.height - 1), radius=radius, outline=BORDER, width=3
    )
    small.putalpha(rounded(small.size, radius))
    return small.quantize(256, method=Image.Quantize.FASTOCTREE)


def readme_markdown() -> str:
    share = 100 // len(PICTURES)
    cells = [
        f'<td align="center" width="{share}%"><a href="docs/images/{name}.png">'
        f'<img src="docs/images/{name}.png" alt="{alt}" width="160"></a><br>{caption}</td>'
        for name, (_, caption, alt) in PICTURES.items()
    ]
    return "<table><tr>\n" + "\n".join(cells) + "\n</tr></table>\n"


def load_screen(folder: pathlib.Path, name: str, sizes: set) -> Image.Image:
    with Image.open(folder / f"{name}.png") as image:
        if image.size not in sizes:
            raise ValueError(f"{name} is {image.size}, Apple accepts {sorted(sizes)}")
        return image.convert("RGB")


def make_screen(name: str, folder: pathlib.Path, sizes: set, fonts: Fonts) -> Image.Image:
    if name == "5-computer":
        return computer_screen(max(sizes), fonts)
    screen = load_screen(folder, name, sizes)
    if name == "2-pairing":
        return pairing_screen(screen, fonts)
    if name == "3-lock-screen-widget":
        return widget_screen(screen, float((folder / "clock-bottom.txt").read_text()))
    return screen


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("raw", type=pathlib.Path, nargs="?")
    parser.add_argument("out", type=pathlib.Path, nargs="?")
    parser.add_argument("--pairing-code", action="store_true")
    parser.add_argument("--font", default="/System/Library/Fonts/SFNS.ttf")
    parser.add_argument("--mono-font", default="/System/Library/Fonts/SFNSMono.ttf")
    options = parser.parse_args()
    if options.pairing_code:
        print(PAIRING_CODE)
        return
    if not options.raw or not options.out:
        parser.error("RAW_DIR and OUT_DIR are required")

    fonts = Fonts(options.font, options.mono_font)
    readme = options.out / "readme"
    readme.mkdir(parents=True, exist_ok=True)
    problems = []
    for display, sizes in SIZES.items():
        (options.out / display).mkdir(parents=True, exist_ok=True)
        for name, (line, _, _) in PICTURES.items():
            try:
                screen = make_screen(name, options.raw / display, sizes, fonts)
            except (OSError, ValueError) as error:
                problems.append(f"{display}/{name}: {error}")
                continue
            app_store_picture(screen, line, fonts).save(options.out / display / f"{name}.png")
            print(f"{display}/{name}.png {screen.size}")
            if display == "large":
                target = readme / f"{name}.png"
                readme_picture(screen).save(target, optimize=True)
                size = target.stat().st_size
                print(f"readme/{name}.png {size} bytes")
                if size > README_MAX_BYTES:
                    problems.append(f"{target} has {size} bytes, more than {README_MAX_BYTES}")
    (readme / "pictures.md").write_text(readme_markdown())
    if problems:
        sys.exit("\n".join(problems))


if __name__ == "__main__":
    main()
