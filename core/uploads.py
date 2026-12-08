"""Checking and serving uploaded documents.

The file type is decided from the first bytes of the file, never from its name or from what the browser says,
so a web page renamed to look like a photo can never be stored or shown to staff.
"""

import logging
from pathlib import Path

from django.core.exceptions import ValidationError
from django.http import FileResponse, Http404

MAX_UPLOAD_MB = 10
SIGNATURES = ((b"\xff\xd8\xff", "image/jpeg", ".jpg"), (b"\x89PNG\r\n\x1a\n", "image/png", ".png"), (b"%PDF-", "application/pdf", ".pdf"))


def sniff(f) -> tuple[str, str] | None:
    """(content type, extension) from the file's own bytes, or None when it is not a JPEG, PNG or PDF."""
    f.seek(0)
    head = f.read(8)
    f.seek(0)
    for start, content_type, ext in SIGNATURES:
        if head.startswith(start):
            return content_type, ext
    return None


def check_upload(f):
    if f.size > MAX_UPLOAD_MB * 1024 * 1024:
        raise ValidationError(f"File is larger than {MAX_UPLOAD_MB} MB.")
    kind = sniff(f)
    if kind is None:
        raise ValidationError("Upload a JPEG, PNG or PDF.")
    stem = Path(f.name).stem[:60] or "document"
    f.name = stem + kind[1]
    return f


def serve_upload(fieldfile, name: str) -> FileResponse:
    """Send a stored upload with a type taken from its bytes; anything else is offered as a download only."""
    try:
        f = fieldfile.open("rb")
    except FileNotFoundError:
        raise Http404("File missing on disk")
    kind = sniff(f)
    stem = Path(name or "document").stem[:60] or "document"
    if kind is None:
        return FileResponse(f, as_attachment=True, filename=stem + ".bin", content_type="application/octet-stream")
    return FileResponse(f, as_attachment=False, filename=stem + kind[1], content_type=kind[0])


def remove_file(storage, name: str) -> None:
    """Delete a stored upload. Windows refuses while somebody is still downloading it: leave it, never fail the page."""
    try:
        storage.delete(name)
    except OSError:
        logging.getLogger(__name__).warning("could not delete an upload still in use")
