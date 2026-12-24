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
