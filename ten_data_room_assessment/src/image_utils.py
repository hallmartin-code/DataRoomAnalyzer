"""Image normalization for vision analysis: bounded size, JPEG-compressed, base64-encoded."""
from __future__ import annotations

import base64
import io

from PIL import Image

# Claude downsizes anything with a long edge above ~1568 px, so larger images only cost upload bytes.
MAX_IMAGE_EDGE = 1568
JPEG_QUALITY = 78


def encode_for_vision(img: Image.Image) -> str:
    """Return a base64 JPEG of ``img``, flattened onto white and scaled to at most MAX_IMAGE_EDGE."""
    if img.mode in ("RGBA", "LA", "P"):
        rgba = img.convert("RGBA")
        background = Image.new("RGB", rgba.size, "white")
        background.paste(rgba, mask=rgba.getchannel("A"))
        img = background
    elif img.mode != "RGB":
        img = img.convert("RGB")
    if max(img.size) > MAX_IMAGE_EDGE:
        img = img.copy()
        img.thumbnail((MAX_IMAGE_EDGE, MAX_IMAGE_EDGE))
    buffer = io.BytesIO()
    img.save(buffer, format="JPEG", quality=JPEG_QUALITY, optimize=True)
    return base64.standard_b64encode(buffer.getvalue()).decode("ascii")


def encode_bytes_for_vision(blob: bytes) -> str | None:
    """Normalize an embedded picture. Returns None if unreadable (e.g. EMF/WMF vector formats)."""
    try:
        with Image.open(io.BytesIO(blob)) as img:
            img.load()
            return encode_for_vision(img)
    except Exception:  # noqa: BLE001 - unsupported or vector formats are skipped
        return None
