"""Обложки статей: python -m app.covers [--force]

Рисует content/articles/covers/<id>.png (1280×640) для статей без обложки; --force — перерисовать все.
Любую картинку можно заменить своей: положить файл с тем же именем или указать cover: в статье.
Нужен Pillow (requirements-dev.txt) и шрифты macOS; самому боту Pillow не нужен — он отправляет готовые файлы.
"""

import hashlib
import random
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .config import Settings
from .content import Article, load_articles

W, H = 1280, 640
FONT = "/System/Library/Fonts/Supplemental/Arial Bold.ttf"
EMOJI_FONT = "/System/Library/Fonts/Apple Color Emoji.ttc"

PALETTES = {  # (цвет слева сверху, цвет справа снизу)
    "first": ("#6a5af9", "#d16ba5"),
    "obby": ("#ff512f", "#f09819"),
    "tycoon": ("#0f9b0f", "#56c596"),
    "simulator": ("#1fa2ff", "#12d8fa"),
    "code": ("#141e30", "#35577d"),
    "design": ("#e65c00", "#f9d423"),
}
EXTRA = [("#8e2de2", "#4a00e0"), ("#fc466b", "#3f5efb"), ("#11998e", "#38ef7d"), ("#ee0979", "#ff6a00")]


def _rgb(h: str) -> tuple[int, int, int]:
    return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))


def palette(article: Article) -> tuple[tuple, tuple]:
    if article.id in PALETTES:
        a, b = PALETTES[article.id]
    else:
        a, b = EXTRA[int(hashlib.md5(article.id.encode()).hexdigest(), 16) % len(EXTRA)]
    return _rgb(a), _rgb(b)


def gradient(c1, c2) -> Image.Image:
    """Диагональный градиент: маленькая картинка, растянутая на весь размер, — быстро и гладко."""
    small = Image.new("RGB", (64, 32))
    for x in range(64):
        for y in range(32):
            t = (x / 63 * 0.7 + y / 31 * 0.3)
            small.putpixel((x, y), tuple(round(c1[i] + (c2[i] - c1[i]) * t) for i in range(3)))
    return small.resize((W, H), Image.BICUBIC)


def blocks(img: Image.Image, seed: str) -> None:
    """Полупрозрачные кубики — как детали в Roblox Studio."""
    rnd = random.Random(seed)
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    for _ in range(14):
        size = rnd.randint(40, 150)
        x = rnd.randint(620, W - 20)
        y = rnd.randint(-40, H - 20)
        alpha = rnd.randint(20, 55)
        d.rounded_rectangle((x, y, x + size, y + size), radius=size // 6, fill=(255, 255, 255, alpha))
        d.rounded_rectangle((x + size // 5, y + size // 5, x + size // 2, y + size // 2),
                            radius=size // 12, fill=(255, 255, 255, alpha // 2))
    img.alpha_composite(layer)


def emoji_image(emoji: str, size: int) -> Image.Image | None:
    char = emoji.replace("️", "")
    try:
        font = ImageFont.truetype(EMOJI_FONT, 160)  # цветной шрифт Apple рисуется только в размере 160
    except OSError:
        return None
    im = Image.new("RGBA", (200, 200), (0, 0, 0, 0))
    ImageDraw.Draw(im).text((100, 100), char, font=font, embedded_color=True, anchor="mm")
    box = im.getbbox()
    if not box:
        return None
    return im.crop(box).resize((size, size), Image.LANCZOS)


def wrap(text: str, font: ImageFont.FreeTypeFont, width: int) -> list[str]:
    lines, cur = [], ""
    for word in text.split():
        test = f"{cur} {word}".strip()
        if font.getlength(test) <= width or not cur:
            cur = test
        else:
            lines.append(cur)
            cur = word
    if cur:
        lines.append(cur)
    return lines


def shadow_text(img: Image.Image, xy, text, font, fill=(255, 255, 255, 255)) -> None:
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(layer).text((xy[0] + 3, xy[1] + 4), text, font=font, fill=(0, 0, 0, 90))
    img.alpha_composite(layer.filter(ImageFilter.GaussianBlur(4)))
    ImageDraw.Draw(img).text(xy, text, font=font, fill=fill)


def make_cover(article: Article) -> Image.Image:
    c1, c2 = palette(article)
    img = gradient(c1, c2).convert("RGBA")
    blocks(img, article.id)

    # большой эмодзи справа на светлом круге
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse((830, 150, 1170, 490), fill=(255, 255, 255, 70))
    img.alpha_composite(glow.filter(ImageFilter.GaussianBlur(6)))
    em = emoji_image(article.emoji, 250)
    if em:
        img.alpha_composite(em, (1000 - 125, 320 - 125))

    draw = ImageDraw.Draw(img)
    label = ImageFont.truetype(FONT, 26)
    draw.text((72, 70), "КУРС LUAU  ·  ПОЧИТАТЬ", font=label, fill=(255, 255, 255, 210))

    # заголовок: самый крупный шрифт, при котором влезает в 3 строки
    for size in range(78, 40, -4):
        font = ImageFont.truetype(FONT, size)
        lines = wrap(article.title, font, 700)
        if len(lines) <= 3:
            break
    y = 130 + (3 - len(lines)) * size // 2
    for line in lines:
        shadow_text(img, (72, y), line, font)
        y += int(size * 1.18)

    # плашка «N мин чтения»
    pill = ImageFont.truetype(FONT, 28)
    text = f"{article.minutes()} мин чтения  ·  {len(article.pages)} стр."
    tw = pill.getlength(text)
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))  # полупрозрачное — только через отдельный слой
    ImageDraw.Draw(layer).rounded_rectangle((72, 520, 72 + tw + 48, 576), radius=28, fill=(0, 0, 0, 70))
    img.alpha_composite(layer)
    ImageDraw.Draw(img).text((96, 531), text, font=pill, fill=(255, 255, 255, 255))
    return img.convert("RGB")


def main(force: bool = False) -> None:
    settings = Settings()
    folder = settings.content_dir / "articles" / "covers"
    folder.mkdir(parents=True, exist_ok=True)
    for a in load_articles(settings.content_dir):
        path = folder / f"{a.id}.png"
        if path.exists() and not force:
            print(f"есть: {path}")
            continue
        make_cover(a).save(path, optimize=True)
        print(f"нарисовал: {path}")


if __name__ == "__main__":
    main(force="--force" in sys.argv)
