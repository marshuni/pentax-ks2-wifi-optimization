#!/usr/bin/env python3
"""Build K-S2 1.20 Track 2 Port 8080 High-Speed Photo Download Server SD archive."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

PATCH_DIR = Path(__file__).resolve().parent
REPO_ROOT = PATCH_DIR.parent.parent
sys.path.insert(0, str(REPO_ROOT / "patches" / "ks2-ram-patch"))

from ks2_patch_lib import (  # noqa: E402
    KEY_SHA256,
    MODEL_FILE,
    REF_STAGE_SHA256,
    derive_shortlived_stage,
    wrap_k2s3,
    write_card,
)

DEFAULT_REFERENCE = REPO_ROOT / "patches" / "references"
DEFAULT_OUT = PATCH_DIR / "local" / "artifacts" / "track2-fast8080"
TEMP_CMD_NAME = "KS2_F8080"
TEMP_CMD_STUB = "0x4089b348"


def compile_pic_c(c_path: Path) -> bytes:
    """Compile freestanding C to a single relocation-free ARMv7-A binary with entry at offset 0."""
    with TemporaryDirectory(prefix="ks2-f8080-") as scratch:
        s_raw = Path(scratch) / "raw.s"
        s_flat = Path(scratch) / "flat.s"
        obj = Path(scratch) / "out.o"
        raw_bin = Path(scratch) / "out.bin"

        subprocess.run(
            [
                "clang-18",
                "--target=armv7-none-eabi",
                "-marm",
                "-mcpu=cortex-a9",
                "-Os",
                "-ffreestanding",
                "-fno-builtin",
                "-fno-stack-protector",
                "-fno-asynchronous-unwind-tables",
                "-fno-unwind-tables",
                "-fno-ident",
                "-fPIE",
                "-S",
                "-o",
                str(s_raw),
                str(c_path),
            ],
            check=True,
        )

        # Merge .text.entry first, then .text, then .rodata into one flat .text section
        # so all PC-relative branches and rodata references resolve with zero relocations!
        asm_text = s_raw.read_text(encoding="utf-8")
        # Normalize any .section .rodata... or .section .text.entry... into .text with entry first
        entry_lines: list[str] = []
        other_lines: list[str] = []
        in_entry = False
        for line in asm_text.splitlines():
            stripped = line.strip()
            if stripped.startswith(".section"):
                if ".text.entry" in stripped:
                    in_entry = True
                    continue
                in_entry = False
                if ".rodata" in stripped or ".text" in stripped:
                    other_lines.append("\t.p2align 2")
                    continue
                continue
            if stripped == ".text":
                in_entry = False
                continue
            if stripped.startswith(".eabi_attribute") or stripped.startswith(".file "):
                continue
            if in_entry:
                entry_lines.append(line)
            else:
                other_lines.append(line)

        flat_asm = "\n".join([
            "\t.syntax unified",
            "\t.arch armv7-a",
            "\t.arm",
            "\t.text",
            "\t.p2align 2",
            *entry_lines,
            "\t.p2align 2",
            *other_lines,
            "",
        ])
        s_flat.write_text(flat_asm, encoding="utf-8")

        subprocess.run(
            ["llvm-mc-18", "--triple=armv7-none-eabi", "--filetype=obj", "-o", str(obj), str(s_flat)],
            check=True,
        )

        # Verify ZERO unresolved relocations in .text!
        rel = subprocess.run(
            ["llvm-objdump-18", "-r", str(obj)],
            check=True,
            capture_output=True,
            text=True,
        )
        in_text_rel = False
        text_rels: list[str] = []
        for ln in rel.stdout.splitlines():
            if ln.startswith("RELOCATION RECORDS FOR"):
                in_text_rel = "[.text]" in ln
                continue
            if in_text_rel and "R_ARM_" in ln:
                text_rels.append(ln)
        if text_rels:
            raise ValueError("unexpected relocations in .text:\n" + "\n".join(text_rels))

        subprocess.run(
            ["llvm-objcopy-18", "-O", "binary", "--only-section=.text", str(obj), str(raw_bin)],
            check=True,
        )
        code = raw_bin.read_bytes()
    if not code or (len(code) & 3) != 0:
        raise ValueError(f"invalid compiled binary size: {len(code)}")
    return code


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

    derived_stage = derive_shortlived_stage(ref_stage)
    code = compile_pic_c(PATCH_DIR / "fast8080.c")
    fast_bin = wrap_k2s3(code)
    reg_bytes = f"{TEMP_CMD_NAME.ljust(32)},   {TEMP_CMD_STUB}\r\n".encode("ascii")
    ttl_bytes = (PATCH_DIR / "startup.ttl").read_text(encoding="ascii").replace("\n", "\r\n").encode("ascii")

    out = args.out
    out.mkdir(parents=True, exist_ok=True)

    card_files = {
        "DEVELOP.MOD": key,
        MODEL_FILE: enable,
        "script/": b"",
        "script/KS2F8080/": b"",
        "script/startup.ttl": ttl_bytes,
        "script/KS2F8080/STAGE.BIN": derived_stage,
        "script/KS2F8080/REG.TXT": reg_bytes,
        "script/KS2F8080/FAST8080.BIN": fast_bin,
    }

    produced: list[Path] = []
    main_zip = out / "ks2-v120-http-fast8080.zip"
    write_card(main_zip, card_files)
    produced.append(main_zip)

    off_zip = out / "ks2-v120-http-fast8080-script-off.zip"
    write_card(off_zip, {"DEVELOP.MOD": key, MODEL_FILE: b"[SCRIPT_EN_MODE DIS]\r\n"})
    produced.append(off_zip)

    for name, data in (
        ("startup.ttl", ttl_bytes),
        ("STAGE.BIN", derived_stage),
        ("REG.TXT", reg_bytes),
        ("FAST8080.BIN", fast_bin),
    ):
        p = out / name
        p.write_bytes(data)
        produced.append(p)

    manifest = {
        "package_name": "ks2-v120-http-fast8080",
        "firmware": "K-S2 1.20",
        "port": 8080,
        "read_buffer_bytes": 131072,
        "tcp_tuning": {"SO_SNDBUF": 12288, "SO_SNDLOWAT": 2048, "rtoMin_ms": 120, "mode": "blocking"},
        "zero_ro_page_writes": True,
        "code_size": len(code),
        "fast8080_size": len(fast_bin),
        "fast8080_sha256": hashlib.sha256(fast_bin).hexdigest(),
        "stage_sha256": hashlib.sha256(derived_stage).hexdigest(),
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
    print(f"track2-fast8080 SD card files: {out}")
    print(f"compiled ARMv7-A code_size={len(code)} B, total K2S3={len(fast_bin)} B")
    print(sums, end="")


if __name__ == "__main__":
    main()
