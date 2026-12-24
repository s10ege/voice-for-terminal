"""Makes the pictures for the App Store page and the README from the screens AppStoreScreenshotTests took.

Usage: app_store_screenshots.py RAW_DIR OUT_DIR [--font FILE] [--mono-font FILE]
       app_store_screenshots.py --pairing-code

RAW_DIR holds one folder per display size. OUT_DIR gets these files:
- store-<size>-...: the App Store pictures, with parts that are drawn here (see SETS)
- store-real-<size>-...: another App Store set, made only from real screens of the app
- github-...: small pictures for the README without the line of text, and github-pictures.md to show them
An App Store picture has the size of the raw screen, one short line of text, one plain background and no
device frame. Accepted sizes and formats:
https://developer.apple.com/help/app-store-connect/reference/app-information/screenshot-specifications
"""

import argparse
import pathlib
import sys

import segno
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageStat

# Portrait pixels Apple accepts for "iPhone with Dynamic Island", by display.
SIZES = {
    "large": {(1260, 2736), (1290, 2796), (1320, 2868)},
    "medium": {(1179, 2556), (1206, 2622)},
}
# Made up: this address and token belong to no Receiver.
PAIRING_CODE = '{"v":1,"url":"https://example.ts.net","token":"example-token"}'
# The same sentence as in AppStoreScreenshotTests, so the iPhone and the computer show one Transcript.
MAIL = "Let us move the meeting to Thursday and send the new plan today."
DOCUMENT = "The new plan has three steps. We start on Monday with the first one."
TERMINAL = "Add a test for an empty settings file."

# The line above each App Store picture.
LINES = {
    "main-screen": "Speak, and it lands at your cursor",
    "pairing": "Pair once with a QR code",
    "lock-screen-widget": "Start from the Lock Screen",
    "lock-screen-recording": "Tap Stop, and it is sent",
    "computer": "In a mail, a document, a terminal",
    "connection-choice": "Same Wi-Fi or Anywhere",
    "pairing-question": "Pair once with a QR code",
    "install": "One line installs the Receiver",
}
SETS = {
    # pairing, lock-screen-widget and computer are partly or completely drawn.
    "store": ("main-screen", "pairing", "lock-screen-widget", "lock-screen-recording", "computer"),
    "store-real": ("main-screen", "lock-screen-recording", "connection-choice", "pairing-question", "install"),
}
# Caption and alt text in the README.
README = {
    "main-screen": (
        "Main screen",
        "Main screen of the iPhone app with a paired Receiver and the Start Dictation button",
    ),
    "pairing": (
        "Pairing",
        "A computer shows the Pairing QR code, and the iPhone app asks whether to pair with that Receiver",
    ),
    "lock-screen-widget": (
        "Round widget",
        "iPhone Lock Screen with the round Dictate widget, a microphone, below the clock",
    ),
    "lock-screen-recording": (
        "Recording",
        "iPhone Lock Screen during a Dictation: Recording, the running time and a Stop button",
    ),
    "computer": (
        "On your computer",
        "Drawing of a mail, a document and a terminal window, each with a Transcript at the cursor",
    ),
}
README_WIDTH = 600
README_MAX_BYTES = 300_000
BACKGROUND = (13, 15, 20)  # the background of the app icon
TEXT = (255, 255, 255)
BORDER = (128, 134, 146)  # visible on a light and on a dark page
CURSOR = (10, 122, 255)
LIGHT = ((255, 255, 255), (238, 238, 241), (29, 29, 31), (110, 110, 118))  # body, title bar, text, faint text
DARK = ((29, 31, 38), (52, 55, 64), (232, 235, 241), (165, 170, 182))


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


def desktop(size: tuple[int, int]) -> Image.Image:
    """A calm made-up wallpaper."""
    shade = Image.linear_gradient("L").resize(size)
    return Image.composite(Image.new("RGB", size, (126, 146, 196)), Image.new("RGB", size, (196, 206, 230)), shade)


def paste_with_shadow(screen: Image.Image, part: Image.Image, place: tuple[int, int], radius: float) -> None:
    blur = radius * 0.8
    shadow = Image.new("L", screen.size, 0)
    ImageDraw.Draw(shadow).rounded_rectangle(
        (place[0], place[1] + blur / 2, place[0] + part.width, place[1] + part.height + blur / 2), radius=radius, fill=95
    )
    screen.paste((20, 26, 44), (0, 0), shadow.filter(ImageFilter.GaussianBlur(blur)))
    screen.paste(part, place, rounded(part.size, radius))


def window(size: tuple[int, int], title: str, colours: tuple, unit: float, fonts: Fonts) -> tuple:
    """An empty window of no real program, its drawing tools and where its content starts."""
    body, bar, _, faint = colours
    image = Image.new("RGB", size, body)
    draw = ImageDraw.Draw(image)
    bar_height = 8 * unit
    draw.rectangle((0, 0, size[0], bar_height), fill=bar)
    for index, colour in enumerate(((255, 95, 87), (254, 188, 46), (40, 200, 64))):
        x, radius = (5 + index * 4.2) * unit, 1.3 * unit
        draw.ellipse((x - radius, bar_height / 2 - radius, x + radius, bar_height / 2 + radius), fill=colour)
    font = fonts.load(fonts.text, 3.6 * unit, "Semibold")
    draw.text((size[0] / 2, bar_height / 2), title, font=font, fill=faint, anchor="mm")
    return image, draw, bar_height


def write_at_cursor(draw: ImageDraw.ImageDraw, text: str, top: float, width: float, font, unit: float, ink: tuple) -> None:
    left, step = 5 * unit, 7.6 * unit
    lines = wrap(text, font, width - 2 * left)
    baseline = top
    for line in lines:
        baseline += step
        draw.text((left, baseline), line, font=font, fill=ink, anchor="ls")
    cursor = left + font.getlength(lines[-1]) + 0.6 * unit
    draw.rectangle((cursor, baseline - 4.6 * unit, cursor + 0.5 * unit, baseline + 1.1 * unit), fill=CURSOR)


def computer_screen(size: tuple[int, int], fonts: Fonts) -> Image.Image:
    unit = size[0] / 100
    screen = desktop(size)
    margin, gap = 6 * unit, 5 * unit
    part = (round(size[0] - 2 * margin), round((size[1] - 2 * margin - 2 * gap) / 3))

    mail, draw, top = window(part, "New message", LIGHT, unit, fonts)
    small = fonts.load(fonts.text, 4 * unit)
    for name, value in (("To:", "Team"), ("Subject:", "New plan")):
        draw.text((5 * unit, top + 5.6 * unit), name, font=small, fill=LIGHT[3], anchor="ls")
        draw.text((5 * unit + small.getlength(name + " "), top + 5.6 * unit), value, font=small, fill=LIGHT[2], anchor="ls")
        top += 8 * unit
        draw.line((5 * unit, top, part[0], top), fill=(222, 222, 227), width=3)
    write_at_cursor(draw, MAIL, top + 1.5 * unit, part[0], fonts.load(fonts.text, 5.2 * unit), unit, LIGHT[2])

    document, draw, top = window(part, "Document", LIGHT, unit, fonts)
    draw.text((5 * unit, top + 11 * unit), "The new plan", font=fonts.load(fonts.text, 7 * unit, "Bold"), fill=LIGHT[2], anchor="ls")
    write_at_cursor(draw, DOCUMENT, top + 13.5 * unit, part[0], fonts.load(fonts.text, 5.2 * unit), unit, LIGHT[2])

    terminal, draw, top = window(part, "Terminal", DARK, unit, fonts)
    write_at_cursor(draw, f"> {TERMINAL}", top + 1.5 * unit, part[0], fonts.load(fonts.mono, 4.8 * unit), unit, DARK[2])

    for index, image in enumerate((mail, document, terminal)):
        paste_with_shadow(screen, image, (round(margin), round(margin + index * (part[1] + gap))), 2.6 * unit)
    return screen


def qr_code(side: float) -> Image.Image:
    modules = [list(row) for row in segno.make(PAIRING_CODE, error="m").matrix]
    quiet = 4
    module = int(side // (len(modules) + 2 * quiet))
    size = module * (len(modules) + 2 * quiet)
    image = Image.new("RGB", (size, size), (255, 255, 255))
    draw = ImageDraw.Draw(image)
    for y, row in enumerate(modules):
        for x, dark in enumerate(row):
            if dark:
                left, top = (x + quiet) * module, (y + quiet) * module
                draw.rectangle((left, top, left + module - 1, top + module - 1), fill=(0, 0, 0))
    return image


def pairing_screen(question: Image.Image, fonts: Fonts) -> Image.Image:
    """The drawn computer with the QR code above the middle of the real screen, where the app asks."""
    width, height = question.size
    unit = width / 100
    screen = desktop(question.size)
    margin = 6 * unit
    split = height * 0.53

    part = (round(width - 2 * margin), round(split - margin - 2.5 * unit))
    terminal, draw, top = window(part, "Terminal", DARK, unit, fonts)
    draw.text((5 * unit, top + 7.5 * unit), "> voice-qr", font=fonts.load(fonts.mono, 4.8 * unit), fill=DARK[2], anchor="ls")
    top += 10.5 * unit
    code = qr_code(part[1] - top - 3 * unit)
    terminal.paste(code, ((part[0] - code.width) // 2, round(top)))
    paste_with_shadow(screen, terminal, (round(margin), round(margin)), 2.6 * unit)

    # The question is in the middle of the iPhone screen.
    part = (round(width - 2 * margin), round(height - split - 2.5 * unit - margin))
    cut_height = part[1] * width / part[0]
    start = (height - cut_height) / 2
    app = question.resize(part, Image.Resampling.LANCZOS, box=(0, start, width, start + cut_height))
    paste_with_shadow(screen, app, (round(margin), round(split + 2.5 * unit)), 4 * unit)
    return screen


def widget_screen(lock_screen: Image.Image, clock_bottom: float, symbol: Image.Image) -> Image.Image:
    """The upper part of the real Lock Screen with its status bar, larger, with the round widget in the row below
    the clock.

    The widget is drawn as iOS shows it on a dark wallpaper: the app's symbol on a see-through circle with a rim.
    A soft light around it makes it the first thing one sees. The brightness it prints shows whether the
    wallpaper is dark: below 100 the white symbol stands out.
    """
    width, height = lock_screen.size
    part = 0.88  # of the width and the height, from the top: wide enough to keep the status bar whole
    left, top = width * (1 - part) / 2, 0
    screen = lock_screen.resize(
        lock_screen.size, Image.Resampling.LANCZOS, box=(left, top, left + width * part, top + height * part)
    )
    # Measured in the iOS 26 Simulator: the row for widgets starts a little above the end of the clock's frame.
    side = round(width * 0.17 / part)
    place = ((width - side) // 2, round((height * clock_bottom - width * 0.05 - top) / part))

    big = side * 4  # drawn larger first so that the edges are smooth
    layer = Image.new("L", (big, big), 0)
    rim = round(big * 0.018)
    ImageDraw.Draw(layer).ellipse((0, 0, big - 1, big - 1), fill=78, outline=215, width=rim)
    microphone = symbol.getchannel("A")
    microphone = microphone.crop(microphone.getbbox())
    glyph_height = round(big * 0.44)
    microphone = microphone.resize(
        (round(microphone.width * glyph_height / microphone.height), glyph_height), Image.Resampling.LANCZOS
    )
    glyph = Image.new("L", (big, big), 0)
    glyph.paste(microphone, ((big - microphone.width) // 2, (big - glyph_height) // 2))
    layer = ImageChops.lighter(layer, glyph).resize((side, side), Image.Resampling.LANCZOS)

    around = (place[0] - side // 2, place[1], place[0] + side * 3 // 2, place[1] + side)
    brightness = ImageStat.Stat(screen.convert("L").crop(around)).mean[0]
    print(f"lock-screen-widget: brightness {brightness:.0f} of 255 around the widget")
    light = Image.new("L", screen.size, 0)
    reach = side * 0.06
    ImageDraw.Draw(light).ellipse(
        (place[0] - reach, place[1] - reach, place[0] + side + reach, place[1] + side + reach), fill=120
    )
    light = light.filter(ImageFilter.GaussianBlur(side * 0.16))
    light.paste(0, place, rounded((side, side), side / 2))  # only outside, so the symbol keeps its contrast
    screen.paste((190, 205, 255), (0, 0), light)
    screen.paste((255, 255, 255), place, layer)
    return screen


def app_store_picture(screen: Image.Image, line: str, fonts: Fonts) -> Image.Image:
    width, height = screen.size
    header = round(height * 0.115)
    margin = round(height * 0.025)
    screen_height = height - header - margin
    small = screen.resize((round(width * screen_height / height), screen_height), Image.Resampling.LANCZOS)

    # One text size for all pictures, so the longest line decides.
    longest = max(fonts.load(fonts.text, 100, "Semibold").getlength(text) for text in LINES.values())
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


def readme_markdown(names: list[str]) -> str:
    cells = [
        f'<td align="center" width="{100 // len(README)}%"><a href="docs/images/{name}">'
        f'<img src="docs/images/{name}" alt="{alt}" width="160"></a><br>{caption}</td>'
        for name, (caption, alt) in zip(names, README.values(), strict=True)
    ]
    return "<table><tr>\n" + "\n".join(cells) + "\n</tr></table>\n"


def load_screen(folder: pathlib.Path, name: str, sizes: set) -> Image.Image:
    with Image.open(folder / f"{name}.png") as image:
        if image.size not in sizes:
            raise ValueError(f"{name} is {image.size}, Apple accepts {sorted(sizes)}")
        return image.convert("RGB")


def check_token_field(screen: Image.Image, place: str) -> None:
    """iOS empties this field in some pictures. Then nothing dark is in the row, not even a dot."""
    top, bottom = (round(float(part) * screen.height) for part in place.split())
    row = screen.crop((round(screen.width * 0.08), top, round(screen.width * 0.92), bottom)).convert("L")
    if row.getextrema()[0] > 100:
        raise ValueError("the field for the bearer token is empty")


def make_screen(name: str, folder: pathlib.Path, sizes: set, fonts: Fonts) -> Image.Image:
    if name == "computer":
        return computer_screen(max(sizes), fonts)
    if name == "pairing":
        return pairing_screen(load_screen(folder, "pairing-question", sizes), fonts)
    if name == "lock-screen-widget":
        clock_bottom = float((folder / "clock-bottom.txt").read_text())
        with Image.open(folder / "microphone.png") as symbol:
            return widget_screen(load_screen(folder, "lock-screen", sizes), clock_bottom, symbol.convert("RGBA"))
    screen = load_screen(folder, name, sizes)
    if name == "main-screen":
        check_token_field(screen, (folder / "token-field.txt").read_text())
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
    options.out.mkdir(parents=True, exist_ok=True)
    problems = []

    def save(image: Image.Image, name: str) -> None:
        target = options.out / name
        image.save(target, optimize=True)
        size = target.stat().st_size
        print(f"{name} {image.width} x {image.height}, {size} bytes")
        if name.startswith("github-") and size > README_MAX_BYTES:
            problems.append(f"{name} has {size} bytes, more than {README_MAX_BYTES}")

    for display, sizes in SIZES.items():
        screens = {}
        for name in LINES:
            try:
                screens[name] = make_screen(name, options.raw / display, sizes, fonts)
            except (OSError, ValueError) as error:
                problems.append(f"{display}/{name}: {error}")
        for prefix, names in SETS.items():
            for number, name in enumerate(names, start=1):
                if name in screens:
                    picture = app_store_picture(screens[name], LINES[name], fonts)
                    save(picture, f"{prefix}-{display}-{number}-{name}.png")
        if display == "large":
            files = [f"github-{number}-{name}.png" for number, name in enumerate(README, start=1)]
            for file, name in zip(files, README, strict=True):
                if name in screens:
                    save(readme_picture(screens[name]), file)
            (options.out / "github-pictures.md").write_text(readme_markdown(files))
    if problems:
        sys.exit("\n".join(problems))


if __name__ == "__main__":
    main()
