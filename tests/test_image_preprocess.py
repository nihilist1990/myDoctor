"""图片预处理纯函数测试。

验证隐私硬约定:删 EXIF、缩放、转 JPEG,且不依赖网络/LLM/DB。
不依赖真实照片——用 Pillow 在内存里合成测试图。
"""

from __future__ import annotations

import io

import pytest
from PIL import Image

from services.image_preprocess import (
    JPEG_QUALITY,
    MAX_LONG_EDGE,
    preprocess_image,
)


def _make_jpeg(width: int, height: int, *, with_exif: bool = False) -> bytes:
    """在内存里合成一张 JPEG,可选带 EXIF(GPS + 软件信息)。"""
    img = Image.new("RGB", (width, height), color=(120, 80, 200))
    buf = io.BytesIO()
    save_kwargs: dict = {"format": "JPEG", "quality": 90}
    if with_exif:
        # 0x010F=Make, 0x0110=Model;构造一个最小 EXIF 块模拟设备信息泄漏。
        exif = Image.Exif()
        exif[0x010F] = "TestCorp"
        exif[0x0110] = "FakeCam"
        save_kwargs["exif"] = exif.tobytes()
    img.save(buf, **save_kwargs)
    return buf.getvalue()


def test_preprocess_returns_jpeg_bytes():
    out = preprocess_image(_make_jpeg(800, 600))
    assert isinstance(out, bytes)
    # JPEG 魔数 FF D8 FF
    assert out[:3] == b"\xff\xd8\xff"


def test_exif_is_stripped():
    src = _make_jpeg(800, 600, with_exif=True)
    out = preprocess_image(src)
    with Image.open(io.BytesIO(out)) as img:
        # 处理后不应残留 EXIF 元数据
        assert not img.getexif()


def test_long_edge_scaled_down():
    out = preprocess_image(_make_jpeg(2000, 1000))
    with Image.open(io.BytesIO(out)) as img:
        assert max(img.size) == MAX_LONG_EDGE
        # 等比:2000:1000 = 2:1 → 1024:512
        assert img.size == (MAX_LONG_EDGE, MAX_LONG_EDGE // 2)


def test_small_image_not_upscaled():
    out = preprocess_image(_make_jpeg(300, 200))
    with Image.open(io.BytesIO(out)) as img:
        assert img.size == (300, 200)


def test_transparent_png_flattened_to_rgb_jpeg():
    img = Image.new("RGBA", (1200, 1200), (0, 0, 0, 0))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    out = preprocess_image(buf.getvalue())
    with Image.open(io.BytesIO(out)) as img:
        assert img.format == "JPEG"
        assert img.mode == "RGB"
        assert max(img.size) == MAX_LONG_EDGE


def test_garbage_input_raises():
    with pytest.raises(Exception):
        preprocess_image(b"this is not an image")
