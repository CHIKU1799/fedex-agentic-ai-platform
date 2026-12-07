"""
Label reader: find the tracking number in a photo of a shipping label.

Three readers are tried in order, cheapest and most private first:

1. barcode   decode the barcode or QR code on the label (on this server)
2. ocr       read the printed text with Tesseract (on this server)
3. vision    ask the AI provider to read the label, only when the first
             two found nothing and ``OCR_VISION_FALLBACK`` is on

Whatever a reader returns is untrusted: a label, a barcode or a photo can
carry any text, including instructions aimed at the assistant. So the only
thing that ever leaves this module is a string that looks exactly like a
tracking number. Names, addresses and any other text on the label are
discarded here and are never stored, logged or passed to the planner.
"""
import io
import re
from typing import Optional

from app.core.config import settings
from app.core.logger import get_logger
from app.services import llm_service

logger = get_logger()

try:  # barcode reader (needs the zbar native library)
    import cv2
    import numpy as np
    from pyzbar.pyzbar import decode as _pyzbar_decode
    _BARCODE_AVAILABLE = True
except Exception:
    _BARCODE_AVAILABLE = False

try:  # OCR (needs the tesseract binary)
    import pytesseract
    from PIL import Image, ImageOps
    # Refuse decompression bombs: a small file that expands to a huge bitmap.
    Image.MAX_IMAGE_PIXELS = 40_000_000
    _OCR_AVAILABLE = True
except Exception:
    _OCR_AVAILABLE = False

# FX followed by digits, tolerating what cameras and OCR do to it: spaces
# or a dash after the prefix, and letters that look like digits.
_PRINTED_ID_RE = re.compile(r"\bF\s?X[\s:\-]{0,2}([0-9OoIl|]{4,12})\b")
_LOOKALIKES = str.maketrans({"O": "0", "o": "0", "I": "1", "l": "1", "|": "1"})
# A complete, clean tracking number and nothing else.
_EXACT_ID_RE = re.compile(r"^FX\d{4,12}$")
_BARE_DIGITS_RE = re.compile(r"^\d{4,12}$")
_OCR_MAX_SIDE = 2000


def _clean(candidate: str) -> str:
    """A tracking number in canonical form, or "" when it is not one."""
    value = (candidate or "").strip().upper().replace(" ", "")
    if _BARE_DIGITS_RE.match(value):
        value = "FX" + value
    return value if _EXACT_ID_RE.match(value) else ""


def find_tracking_id(text: str) -> str:
    """The first tracking number printed in a block of text, or ""."""
    match = _PRINTED_ID_RE.search(text or "")
    if not match:
        return ""
    return _clean("FX" + match.group(1).translate(_LOOKALIKES))


def _from_barcode(image_bytes: bytes) -> str:
    if not _BARCODE_AVAILABLE:
        return ""
    image = cv2.imdecode(np.frombuffer(image_bytes, np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        return ""
    for barcode in _pyzbar_decode(image):
        # A code can hold anything (a URL, a sentence). Keep it only when
        # the whole payload is a tracking number.
        payload = barcode.data.decode("utf-8", errors="ignore")
        found = _clean(payload) or find_tracking_id(payload)
        if found:
            return found
    return ""


def _from_ocr(image_bytes: bytes) -> str:
    if not _OCR_AVAILABLE:
        return ""
    with Image.open(io.BytesIO(image_bytes)) as image:
        image = ImageOps.exif_transpose(image)       # phone photos are often rotated
        image = ImageOps.grayscale(image)
        image.thumbnail((_OCR_MAX_SIDE, _OCR_MAX_SIDE))  # bound the work per upload
        image = ImageOps.autocontrast(image)
        text = pytesseract.image_to_string(image, timeout=15)
    return find_tracking_id(text)


def _from_vision(image_bytes: bytes, media_type: str) -> str:
    if not settings.OCR_VISION_FALLBACK:
        return ""
    return _clean(llm_service.read_tracking_id_from_image(image_bytes, media_type))


def available_readers() -> list:
    """Which readers this deployment can use, for /health and the UI."""
    readers = []
    if _BARCODE_AVAILABLE:
        readers.append("barcode")
    if _OCR_AVAILABLE:
        readers.append("ocr")
    if settings.OCR_VISION_FALLBACK and llm_service.vision_available():
        readers.append("vision")
    return readers


def read_label(image_bytes: bytes, media_type: str) -> Optional[dict]:
    """Return ``{"tracking_number", "method"}`` or None when nothing was found.

    A reader that fails is skipped, so one missing native library or a
    provider outage never breaks the scan.
    """
    readers = (
        ("barcode", lambda: _from_barcode(image_bytes)),
        ("ocr", lambda: _from_ocr(image_bytes)),
        ("vision", lambda: _from_vision(image_bytes, media_type)),
    )
    for method, reader in readers:
        try:
            found = reader()
        except Exception as exc:
            # The type only: label text may hold a name and an address.
            logger.warning(f"Label reader '{method}' failed: {type(exc).__name__}")
            continue
        if found:
            logger.info(f"Label read by {method}")
            return {"tracking_number": found, "method": method}
    return None
