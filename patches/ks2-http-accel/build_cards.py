#!/usr/bin/env python3
"""Build K-S2 1.20 Track 1 Resident HTTP Accelerator SD card archive."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

PATCH_DIR = Path(__file__).resolve().parent
REPO_ROOT = PATCH_DIR.parent.parent
sys.path.insert(0, str(REPO_ROOT / "patches" / "ks2-ram-patch"))

from ks2_patch_lib import (  # noqa: E402
    KEY_SHA256,
    MODEL_FILE,
    REF_STAGE_SHA256,
    assemble_arm,
    wrap_k2s3,
    write_card,
)

DEFAULT_REFERENCE = REPO_ROOT / "patches" / "references"
DEFAULT_OUT = PATCH_DIR / "local" / "artifacts" / "track1-ack-rtomin"
TEMP_CMD_NAME = "KS2_HACC"
TEMP_CMD_STUB = "0x4089b348"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path, default=DEFAULT_REFERENCE)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()

    key = (args.reference / "DEVELOP.MOD").read_bytes()
    enable = (args.reference / MODEL_FILE).read_bytes()
    ref_stage = (args.reference / "script" / "KS2R68" / "K3STAGE.BIN").read_bytes()

    if hashlib.sha256(key).hexdigest() != KEY_SHA256:
        parser.error("DEVELOP.MOD differs from inspected K-S2 reference")
    if enable != b"[SCRIPT_EN_MODE EN]\r\n":
        parser.error("00077860.551 must contain only SCRIPT_EN_MODE EN")
    if hashlib.sha256(ref_stage).hexdigest() != REF_STAGE_SHA256:
        parser.error("K3STAGE.BIN differs from inspected K-S2 reference")

    code = assemble_arm(PATCH_DIR / "http_accel.s")
    hacc_bin = wrap_k2s3(code)
    reg_bytes = f"{TEMP_CMD_NAME.ljust(32)},   {TEMP_CMD_STUB}\r\n".encode("ascii")
    ttl_bytes = (PATCH_DIR / "startup.ttl").read_text(encoding="ascii").replace("\n", "\r\n").encode("ascii")

    out = args.out
    out.mkdir(parents=True, exist_ok=True)

    card_files = {
        "DEVELOP.MOD": key,
        MODEL_FILE: enable,
        "script/": b"",
        "script/KS2HACC/": b"",
        "script/startup.ttl": ttl_bytes,
        "script/KS2HACC/STAGE.BIN": ref_stage,
        "script/KS2HACC/REG.TXT": reg_bytes,
        "script/KS2HACC/HACC.BIN": hacc_bin,
    }

    produced: list[Path] = []
    main_zip = out / "ks2-v120-http-accel.zip"
    write_card(main_zip, card_files)
    produced.append(main_zip)

    off_zip = out / "ks2-v120-http-accel-script-off.zip"
    write_card(off_zip, {"DEVELOP.MOD": key, MODEL_FILE: b"[SCRIPT_EN_MODE DIS]\r\n"})
    produced.append(off_zip)

    for name, data in (
        ("startup.ttl", ttl_bytes),
        ("STAGE.BIN", ref_stage),
        ("REG.TXT", reg_bytes),
        ("HACC.BIN", hacc_bin),
    ):
        p = out / name
        p.write_bytes(data)
        produced.append(p)

    manifest = {
        "package_name": "ks2-v120-http-accel",
        "firmware": "K-S2 1.20",
        "mode": "resident (unmodified K3STAGE.BIN retains 16 KiB alloc when payload returns r4 + 8192)",
        "features": [
            "SO_SNDBUF = 16384 (+0x58)",
            "SO_SNDLOWAT = 2048 (+0x5c)",
            "rtoMin (+0x120) adaptive reduction (1000ms -> 120ms, >= 2*tick_len)",
            "Treck native TM_CB_ACCEPT (+0x88/+0xC8=0x0002) -> child socket ACK write-ready callback (+0xC8=0x0300) -> deduplicated Control Queue 2 wakeup",
        ],
        "zero_ro_page_writes": True,
        "code_size": len(code),
        "hacc_size": len(hacc_bin),
        "hacc_sha256": hashlib.sha256(hacc_bin).hexdigest(),
        "stage_sha256": REF_STAGE_SHA256,
        "archive_sha256": hashlib.sha256(main_zip.read_bytes()).hexdigest(),
    }
    manifest_path = out / "build-manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    produced.append(manifest_path)

    sums = "".join(
        f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n"
        for p in sorted(produced, key=lambda item: item.name)
    )
    (out / "SHA256SUMS").write_text(sums, encoding="ascii")
    print(f"track1-ack-rtomin SD card files: {out}")
    print(sums, end="")


if __name__ == "__main__":
    main()
