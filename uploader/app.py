"""Uploader: генерирует PNG и отправляет его на узел."""

from __future__ import annotations

import io
import os

import httpx
from fastapi import FastAPI, HTTPException
from PIL import Image, ImageDraw

NODE_URL = os.getenv("NODE_URL", "http://ipfs-node-1:8000").rstrip("/")
app = FastAPI(title="mini-IPFS uploader")


def make_png() -> bytes:
    """Простая картинка: небо, солнце и две горы."""
    image = Image.new("RGB", (640, 400), "#18283b")
    draw = ImageDraw.Draw(image)
    draw.ellipse((430, 50, 540, 160), fill="#ffd17f")
    draw.polygon([(0, 380), (200, 120), (470, 400), (0, 400)], fill="#6386a0")
    draw.polygon([(200, 400), (470, 200), (640, 340), (640, 400)], fill="#3b9f8d")
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


@app.get("/health")
async def health() -> dict:
    return {"status": "ok", "node_url": NODE_URL}


@app.post("/upload", status_code=201)
async def upload() -> dict:
    data = make_png()
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.put(
                f"{NODE_URL}/files",
                files={"file": ("image.png", data, "image/png")},
            )
            response.raise_for_status()
    except httpx.HTTPError as exc:
        raise HTTPException(502, "узел недоступен") from exc
    return response.json()
