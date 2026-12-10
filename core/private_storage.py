"""Uploaded private files (KYC documents, company papers, partner proof files) are kept encrypted on disk.

Each file is locked with the same key as bank details (CRM_FIELD_KEY, see core/crypto.py) before it is written, and unlocked
only in memory when the CRM opens it for an allowed person. A file copied off the server cannot be read without that key.
Files written before encryption was switched on are still read as they are; `manage.py encrypt_uploads` locks them.
"""

from __future__ import annotations

from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from django.utils.deconstruct import deconstructible

MAGIC = b"CRMENC1\n"


def _fernet():
    from .crypto import _fernet as key
    return key()


def lock(data: bytes) -> bytes:
    return MAGIC + _fernet().encrypt(data)


def unlock(data: bytes) -> bytes:
    if not data.startswith(MAGIC):
        return data                                   # an older file, written before encryption
    return _fernet().decrypt(data[len(MAGIC):])


def is_locked(data: bytes) -> bool:
    return data.startswith(MAGIC)


@deconstructible
class EncryptedFileSystemStorage(FileSystemStorage):
    """Like the normal media storage, but the bytes on disk are encrypted."""

    def _save(self, name, content):
        content.seek(0) if hasattr(content, "seek") else None
        data = content.read()
        if isinstance(data, str):
            data = data.encode()
        return super()._save(name, ContentFile(lock(data)))

    def _open(self, name, mode="rb"):
        with super()._open(name, "rb") as handle:
            data = handle.read()
        f = ContentFile(unlock(data), name=name)
        f.mode = "rb"
        return f

    def plain_size(self, name) -> int:
        with self.open(name) as f:
            return len(f.read())


private_storage = EncryptedFileSystemStorage()


def get_private_storage():
    return private_storage
