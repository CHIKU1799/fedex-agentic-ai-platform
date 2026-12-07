"""
Safe handling of uploaded files (label photos, voice recordings).

An upload is the one place a caller hands the API raw bytes, so three
things are checked before anything else touches them:

- size:  the file is read in chunks and refused the moment it passes the
         cap, so an oversized upload never sits in memory in full.
- type:  an image is identified by its leading bytes, never by the file
         name or the Content-Type header, both of which the caller controls.
- shape: only the formats the scanners can read are accepted.

Uploads are processed in memory and never written to the database or logs.
"""
from typing import Optional

from fastapi import HTTPException, UploadFile

_CHUNK = 64 * 1024

# Leading bytes of the image formats the label scanner accepts.
_IMAGE_SIGNATURES = (
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
)


async def read_capped(file: UploadFile, max_bytes: int) -> bytes:
    """Read an upload, refusing it with 413 once it exceeds ``max_bytes``."""
    received = bytearray()
    while True:
        chunk = await file.read(_CHUNK)
        if not chunk:
            break
        received.extend(chunk)
        if len(received) > max_bytes:
            raise HTTPException(status_code=413,
                                detail=f"File too large. The limit is {max_bytes // (1024 * 1024)} MB.")
    if not received:
        raise HTTPException(status_code=400, detail="The file is empty.")
    return bytes(received)


def image_type(data: bytes) -> Optional[str]:
    """The media type of an image, judged by its content, or None."""
    for signature, media_type in _IMAGE_SIGNATURES:
        if data.startswith(signature):
            return media_type
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def require_image(data: bytes) -> str:
    """Return the image's media type, or refuse the upload with 415."""
    media_type = image_type(data)
    if media_type is None:
        raise HTTPException(status_code=415, detail="Please upload a JPEG, PNG or WebP photo.")
    return media_type
