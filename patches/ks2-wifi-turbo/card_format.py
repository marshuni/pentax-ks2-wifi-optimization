"""Card archive and payload formats reused from the RAM Patch builder on dev."""
from __future__ import annotations

import struct
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

MODEL_FILE = "00077860.551"
KEY_SHA256 = "0d622b3b4e26b183a0434f876f33cf56787c9b37c9b05e850f4be4a15c8ccf2d"
REF_STAGE_SHA256 = "bb3145a144011932db4f712712ad8893b3701654fd53cce2dccaad1c5c1cad77"
FIXED_ZIP_TIME = (2026, 1, 1, 0, 0, 0)


def write_card(path: Path, files: dict[str, bytes]) -> None:
    """Write a deterministic ZIP archive with sorted entries and fixed timestamps."""
    with ZipFile(path, "w") as archive:
        for name in sorted(files):
            payload = files[name]
            info = ZipInfo(name, date_time=FIXED_ZIP_TIME)
            info.external_attr = 0x10 if name.endswith("/") else 0x20
            archive.writestr(info, payload, compress_type=ZIP_DEFLATED)


def wrap_k2s3(code: bytes, entry_offset: int = 64) -> bytes:
    if entry_offset < 64 or (entry_offset & 3) != 0:
        raise ValueError(f"invalid ARM entry_offset: {entry_offset}")
    header = bytearray(64)
    total = len(header) + len(code)
    if not code or total > 8144:
        raise ValueError(f"payload total size {total} outside launcher bounds (65..8144)")
    struct.pack_into("<4sIIII", header, 0, b"K2S3", 0x10000, total, 0, entry_offset)
    struct.pack_into("<I", header, 48, 0x2000)
    checksum = 0x811C9DC5
    for byte in header[:12] + header[16:] + code:
        checksum = ((checksum ^ byte) * 0x01000193) & 0xFFFFFFFF
    struct.pack_into("<I", header, 12, checksum)
    return bytes(header) + code
