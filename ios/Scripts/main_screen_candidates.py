"""Second candidate for the main screen: the real screen from the heading Dictation down.

Replaces the pictures of the main screen only when app_store_screenshots.py could not make them.
Usage: main_screen_candidates.py RAW_DIR OUT_DIR
"""

import pathlib
import sys

from PIL import Image, ImageDraw

import app_store_screenshots as pictures

raw, out = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
fonts = pictures.Fonts("/System/Library/Fonts/SFNS.ttf", "/System/Library/Fonts/SFNSMono.ttf")
for display, sizes in pictures.SIZES.items():
    screen = pictures.load_screen(raw / display, "main-screen-lower", sizes)
    top = round(float((raw / display / "heading.txt").read_text()) * screen.height)
    part = screen.crop((0, top, screen.width, screen.height))

    picture = pictures.app_store_picture(screen, pictures.LINES["main-screen"], fonts)
    header, margin = round(screen.height * 0.115), round(screen.height * 0.025)
    ImageDraw.Draw(picture).rectangle((0, header, screen.width, screen.height), fill=pictures.BACKGROUND)
    width = round(screen.width * (screen.height - header - margin) / screen.height)
    small = part.resize((width, round(part.height * width / part.width)), Image.Resampling.LANCZOS)
    picture.paste(small, ((screen.width - width) // 2, header), pictures.rounded(small.size, width * 0.06))

    results = {f"store-{display}-1-main-screen": picture, f"store-real-{display}-1-main-screen": picture}
    if display == "large":
        results["github-1-main-screen"] = pictures.readme_picture(part)
    for name, image in results.items():
        image.save(out / f"candidate-part-{name}.png", optimize=True)
        used = not (out / f"{name}.png").exists()
        if used:
            image.save(out / f"{name}.png", optimize=True)
        print(name, "USES THE PART" if used else "keeps the top of the page")

# The round widget: a drawn dark background only when the real wallpaper is too bright behind it.
import time

from PIL import ImageStat

for display, sizes in pictures.SIZES.items():
    folder = raw / display
    size = max(sizes)
    width, height = size
    symbol = Image.open(folder / "microphone.png").convert("RGBA")
    bottom = float((folder / "clock-bottom.txt").read_text())

    shade = Image.linear_gradient("L").resize(size)
    drawn = Image.composite(Image.new("RGB", size, (7, 9, 20)), Image.new("RGB", size, (24, 34, 72)), shade)
    draw = ImageDraw.Draw(drawn)
    date = time.strftime("%A, %B ") + str(int(time.strftime("%d")))
    draw.text((width / 2, height * 0.094), date, font=fonts.load(fonts.text, width * 0.05, "Semibold"), fill="white", anchor="mm")
    clock = fonts.load(fonts.text, width * 0.265, "Semibold")
    draw.text((width / 2, height * (bottom - 0.08)), "9:41", font=clock, fill="white", anchor="mm")

    real = pictures.load_screen(folder, "lock-screen", sizes)
    row = (round(width * 0.3), round(height * bottom - width * 0.05), round(width * 0.7), round(height * bottom + width * 0.12))
    brightness = ImageStat.Stat(real.convert("L").crop(row)).mean[0]
    whole = ImageStat.Stat(real.convert("L")).mean[0]
    spread = ImageStat.Stat(real.convert("L").crop(row)).stddev[0]
    use_drawn = brightness >= 100
    print(f"{display} widget: brightness {brightness:.0f} behind the widget, spread {spread:.0f}, whole screen {whole:.0f}:", "DRAWN BACKGROUND" if use_drawn else "real Lock Screen")

    screen = pictures.widget_screen(drawn, bottom, symbol)
    picture = pictures.app_store_picture(screen, pictures.LINES["lock-screen-widget"], fonts)
    results = {f"store-{display}-3-lock-screen-widget": picture}
    if display == "large":
        results["github-3-lock-screen-widget"] = pictures.readme_picture(screen)
    for name, image in results.items():
        image.save(out / f"candidate-drawn-{name}.png", optimize=True)
        if use_drawn:
            image.save(out / f"{name}.png", optimize=True)
