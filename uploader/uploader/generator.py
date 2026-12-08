"""Генерация файлов без внешних источников: PNG и WAV.

PALETTE — палитра блоков на картинке. Результат детерминирован:
одинаковый seed даёт одинаковый файл.
"""

from __future__ import annotations

import io
import math
import random
import sys
import wave
from array import array
from dataclasses import dataclass
from typing import Literal

from PIL import Image, ImageDraw, ImageFilter

#: Поддерживаемые виды генерируемых файлов.
ArtifactKind = Literal["image", "audio"]

#: Палитра «блоков» на картинке.
PALETTE: tuple[tuple[int, int, int], ...] = (
    (88, 166, 255),
    (120, 220, 200),
    (180, 140, 255),
    (255, 170, 120),
    (255, 120, 170),
    (140, 255, 140),
)


@dataclass(frozen=True, slots=True)
class GeneratedArtifact:
    """Сгенерированный файл, готовый к отправке на узел."""

    kind: str
    file_name: str
    content: bytes
    content_type: str

    @property
    def size(self) -> int:
        return len(self.content)


def _shade(color: tuple[int, int, int], factor: float) -> tuple[int, int, int]:
    """Затемнить/осветлить цвет."""
    return tuple(max(0, min(255, int(channel * factor))) for channel in color)  # type: ignore[return-value]


def _draw_cube(
    draw: ImageDraw.ImageDraw,
    x: float,
    y: float,
    size: float,
    color: tuple[int, int, int],
) -> None:
    """Нарисовать изометрический «блок» — визуальная метафора чанка."""
    half = size / 2
    quarter = size / 4
    body = size * 0.55
    top = [(x, y), (x + half, y - quarter), (x + size, y), (x + half, y + quarter)]
    left = [
        (x, y),
        (x + half, y + quarter),
        (x + half, y + quarter + body),
        (x, y + body),
    ]
    right = [
        (x + size, y),
        (x + half, y + quarter),
        (x + half, y + quarter + body),
        (x + size, y + body),
    ]
    draw.polygon(left, fill=_shade(color, 0.65))
    draw.polygon(right, fill=_shade(color, 0.45))
    draw.polygon(top, fill=color)


def generate_image(width: int = 800, height: int = 600, seed: int = 0) -> bytes:
    """Сгенерировать PNG-картинку с «сетью блоков»."""
    rng = random.Random(seed)
    image = Image.new("RGB", (width, height))
    draw = ImageDraw.Draw(image)

    # 1. Вертикальный градиент фона.
    for y in range(height):
        t = y / max(height - 1, 1)
        color = (
            int(12 + 34 * t),
            int(18 + 12 * t),
            int(38 + 44 * t),
        )
        draw.line([(0, y), (width, y)], fill=color)

    # 2. Сетка — «координатная плоскость» хранилища.
    step = max(width // 14, 16)
    grid_color = (34, 46, 74)
    for x in range(0, width, step):
        draw.line([(x, 0), (x, height)], fill=grid_color)
    for y in range(0, height, step):
        draw.line([(0, y), (width, y)], fill=grid_color)

    # 3. Несколько «блоков» разного размера, снизу вверх (для перекрытия).
    cubes: list[tuple[float, float, float, tuple[int, int, int]]] = []
    count = 14
    for _ in range(count):
        size = rng.uniform(width * 0.05, width * 0.13)
        x = rng.uniform(width * 0.05, width * 0.85)
        y = rng.uniform(height * 0.25, height * 0.8)
        cubes.append((x, y, size, rng.choice(PALETTE)))
    cubes.sort(key=lambda item: item[1])

    # 4. Связи между центрами блоков — «сеть реплик».
    for index, (x, y, size, _) in enumerate(cubes[:-1]):
        next_x, next_y, next_size, _ = cubes[index + 1]
        draw.line(
            [(x + size / 2, y + size / 2), (next_x + next_size / 2, next_y + next_size / 2)],
            fill=(52, 70, 110),
            width=2,
        )

    for x, y, size, color in cubes:
        _draw_cube(draw, x, y, size, color)

    # 5. Полукольца вокруг нескольких блоков.
    for _ in range(5):
        x, y, size, color = rng.choice(cubes)
        radius = size * rng.uniform(1.2, 1.8)
        draw.ellipse(
            [x - radius, y - radius, x + size + radius, y + size + radius],
            outline=_shade(color, 0.5),
            width=2,
        )

    # 6. Виньетка: затемняем края, чтобы центр композиции читался.
    overlay = Image.new("L", (width, height), 0)
    overlay_draw = ImageDraw.Draw(overlay)
    inset = int(min(width, height) * 0.06)
    overlay_draw.rectangle([inset, inset, width - inset, height - inset], fill=255)
    overlay = overlay.filter(ImageFilter.GaussianBlur(radius=int(min(width, height) * 0.08)))
    image = Image.composite(image, Image.new("RGB", (width, height), (5, 8, 18)), overlay)

    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def generate_audio(duration: float = 2.0, sample_rate: int = 22050, seed: int = 0) -> bytes:
    """Сгенерировать короткое WAV-арпеджио."""
    notes = [220.00, 246.94, 293.66, 349.23, 392.00, 440.00]
    rng = random.Random(seed)
    rng.shuffle(notes)

    total_samples = int(duration * sample_rate)
    samples = array("h")
    for index in range(total_samples):
        t = index / sample_rate
        # 4 ноты в секунду: у каждой свои атака и затухание.
        position = t * 4.0
        note = notes[int(position) % len(notes)]
        local = position % 1.0
        envelope = min(local * 12.0, 1.0) * max(0.0, 1.0 - local) ** 1.5
        value = 0.35 * envelope * (
            math.sin(2 * math.pi * note * t) + 0.4 * math.sin(4 * math.pi * note * t)
        )
        value += 0.10 * math.sin(2 * math.pi * 55.0 * t)  # мягкий бас
        value = max(-1.0, min(1.0, value))
        samples.append(int(value * 32767))

    if sys.byteorder == "big":  # WAV требует little-endian
        samples.byteswap()

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(samples.tobytes())
    return buffer.getvalue()


def _format_duration(duration: float) -> str:
    """2.0 -> '2', 1.5 -> '1.5' (для имени файла)."""
    return f"{duration:.2f}".rstrip("0").rstrip(".")


def generate_artifact(
    kind: ArtifactKind = "image",
    *,
    width: int = 800,
    height: int = 600,
    duration: float = 2.0,
    seed: int = 0,
) -> GeneratedArtifact:
    """Сгенерировать файл нужного вида с проверкой параметров."""
    if kind == "image":
        if not 16 <= width <= 4096 or not 16 <= height <= 4096:
            raise ValueError("width и height должны быть в диапазоне 16..4096")
        content = generate_image(width=width, height=height, seed=seed)
        return GeneratedArtifact(
            kind="image",
            file_name=f"ipfs-art-{width}x{height}-seed{seed}.png",
            content=content,
            content_type="image/png",
        )
    if kind == "audio":
        if not 0.1 <= duration <= 30:
            raise ValueError("duration должен быть в диапазоне 0.1..30 секунд")
        content = generate_audio(duration=duration, seed=seed)
        return GeneratedArtifact(
            kind="audio",
            file_name=f"ipfs-tone-{_format_duration(duration)}s-seed{seed}.wav",
            content=content,
            content_type="audio/wav",
        )
    raise ValueError(f"Неизвестный вид файла: {kind!r} (ожидается 'image' или 'audio')")
