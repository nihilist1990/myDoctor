"""体态照片的内存预处理(纯函数,不落地、不联网)。

为什么独立成模块
----------------
隐私硬约定(见 CLAUDE.md 体态照片功能):原图不落盘、不进 DB,只在内存里
处理后才允许出网给 VLM。这里把"删 EXIF / 缩放 / 转 JPEG"集中成一个纯函数,
方便单独测试,也保证 UI 层和状态机层用的是同一条预处理路径。

处理步骤
--------
1. Pillow 从字节解码图片;
2. 应用 ``Image.Exif`` 转置(尊重拍摄方向,但随后丢弃全部 EXIF,含 GPS/设备);
3. 长边缩放到 ``MAX_LONG_EDGE``(默认 1024),短边等比,不放大;
4. 转成 RGB(去 alpha,统一 JPEG);
5. 以 ``JPEG_QUALITY`` 输出字节。整个过程不接触磁盘。

Java 开发者注意
---------------
- ``bytes`` 是不可变的字节串,类似 Java ``byte[]`` 但不可变;这里输入输出都是 bytes。
- Pillow 的 ``Image`` 对象用完靠 GC 回收,没有显式 close;``with Image.open(...)``
  上下文会在退出时关闭底层文件句柄(这里是内存 BytesIO,无句柄泄漏)。
"""

from __future__ import annotations

import io
from typing import BinaryIO

from PIL import Image, ImageOps

# 处理后图片的长边上限(像素)。1024 对体态判断足够,又能显著减小上传体积。
MAX_LONG_EDGE = 1024

# JPEG 输出质量(1-95,越高越清晰体积越大)。85 是肉眼接近无损的常用值。
JPEG_QUALITY = 85


def preprocess_image(
    source: bytes | BinaryIO,
    *,
    max_long_edge: int = MAX_LONG_EDGE,
    jpeg_quality: int = JPEG_QUALITY,
) -> bytes:
    """把一张上传图片预处理成可安全出网的 JPEG 字节。

    参数
    ----
    source: 原始图片字节(或类文件对象),来自 Streamlit file_uploader。
    max_long_edge: 长边像素上限,默认 1024。
    jpeg_quality: JPEG 质量,默认 85。

    返回
    ----
    处理后的 JPEG 字节(已无 EXIF、已缩放)。

    异常
    ----
    PIL.UnidentifiedImageError: 不是可识别的图片格式。
    """
    # Image.open 接受类文件对象或路径,不直接接受 bytes;统一包成 BytesIO。
    if isinstance(source, (bytes, bytearray)):
        source = io.BytesIO(bytes(source))

    # Image.open 延迟解码,只读文件头;转换/缩放时才真正解码像素。
    with Image.open(source) as img:
        # exif_transpose 按 EXIF 方向标记把像素转正(否则竖拍照片可能横过来),
        # 之后我们不保留任何 EXIF,所以方向必须在丢 EXIF 前"烧"进像素。
        img = ImageOps.exif_transpose(img)

        # 等比缩长边:只缩不放(thumbnail 内置不放大语义),保持宽高比。
        img.thumbnail((max_long_edge, max_long_edge))

        # JPEG 不支持透明通道;RGBA / P 模式统一转 RGB,白底合成透明像素。
        if img.mode in ("RGBA", "LA") or (
            img.mode == "P" and "transparency" in img.info
        ):
            background = Image.new("RGB", img.size, (255, 255, 255))
            rgba = img.convert("RGBA")
            background.paste(rgba, mask=rgba.split()[-1])
            img = background
        elif img.mode != "RGB":
            img = img.convert("RGB")

        buffer = io.BytesIO()
        # 关键:不写入 exif 参数 → 输出 JPEG 不含任何元数据(GPS/设备/拍摄时间全丢)。
        img.save(buffer, format="JPEG", quality=jpeg_quality)
        return buffer.getvalue()


def preprocess_images(sources: list[bytes | BinaryIO]) -> list[bytes]:
    """批量预处理多张图片,保持输入顺序。任一张失败会向上抛错。"""
    return [preprocess_image(src) for src in sources]
