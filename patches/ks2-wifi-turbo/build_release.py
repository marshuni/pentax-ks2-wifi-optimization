#!/usr/bin/env python3
"""Build K-S2 1.20 Wi-Fi Turbo formal release SD card archives (Dual-Route: Port 80 + Port 8080)."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from card_format import (
    KEY_SHA256,
    MODEL_FILE,
    REF_STAGE_SHA256,
    wrap_k2s3,
    write_card,
)

PATCH_DIR = Path(__file__).resolve().parent
REPO_ROOT = PATCH_DIR.parent.parent
RELEASE_VERSION = "v1.0"
PACKAGE_NAME = f"ks2-v120-wifi-turbo-{RELEASE_VERSION}"
DAILY_ARCHIVE = f"{PACKAGE_NAME}-daily.zip"
DEFAULT_REFERENCE = REPO_ROOT / "patches" / "references"
DEFAULT_OUT = PATCH_DIR / "local" / "release"
TEMP_CMD_NAME = "KS2_WIFI"
TEMP_CMD_STUB = "0x4089b348"


def compile_pic_c(c_path: Path) -> bytes:
    """Compile freestanding C to a single relocation-free ARMv7-A binary with entry at offset 0."""
    with TemporaryDirectory(prefix="ks2-wifi-turbo-") as scratch:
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
        # so all PC-relative branches and rodata references resolve with zero relocations.
        asm_text = s_raw.read_text(encoding="utf-8")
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

        flat_asm = "\n".join(
            [
                "\t.syntax unified",
                "\t.arch armv7-a",
                "\t.arm",
                "\t.text",
                "\t.p2align 2",
                *entry_lines,
                "\t.p2align 2",
                *other_lines,
                "",
            ]
        )
        s_flat.write_text(flat_asm, encoding="utf-8")

        subprocess.run(
            ["llvm-mc-18", "--triple=armv7-none-eabi", "--filetype=obj", "-o", str(obj), str(s_flat)],
            check=True,
        )

        # Verify ZERO unresolved relocations in .text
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
    parser.add_argument(
        "--with-script-mode-cards",
        action="store_true",
        help="also generate separate one-time script-enable and script-disable cards",
    )
    args = parser.parse_args()

    try:
        ref_stage = (args.reference / "script" / "KS2R68" / "K3STAGE.BIN").read_bytes()
        if args.with_script_mode_cards:
            key = (args.reference / "DEVELOP.MOD").read_bytes()
            enable = (args.reference / MODEL_FILE).read_bytes()
    except OSError as exc:
        parser.error(str(exc))

    if hashlib.sha256(ref_stage).hexdigest() != REF_STAGE_SHA256:
        parser.error("K3STAGE.BIN differs from inspected K-S2 reference")
    if args.with_script_mode_cards:
        if hashlib.sha256(key).hexdigest() != KEY_SHA256:
            parser.error("DEVELOP.MOD differs from inspected K-S2 reference")
        if enable != b"[SCRIPT_EN_MODE EN]\r\n":
            parser.error("00077860.551 must contain only SCRIPT_EN_MODE EN")

    code = compile_pic_c(PATCH_DIR / "wifi_turbo.c")
    payload_bin = wrap_k2s3(code)
    reg_bytes = f"{TEMP_CMD_NAME.ljust(32)},   {TEMP_CMD_STUB}\r\n".encode("ascii")
    ttl_bytes = (PATCH_DIR / "startup.ttl").read_text(encoding="ascii").replace("\n", "\r\n").encode("ascii")

    out = args.out
    out.mkdir(parents=True, exist_ok=True)

    card_files = {
        "script/": b"",
        "script/KS2WIFI/": b"",
        "script/startup.ttl": ttl_bytes,
        "script/KS2WIFI/STAGE.BIN": ref_stage,
        "script/KS2WIFI/REG.TXT": reg_bytes,
        "script/KS2WIFI/WIFITURB.BIN": payload_bin,
    }

    main_zip = out / DAILY_ARCHIVE
    write_card(main_zip, card_files)
    archives = [main_zip]

    if args.with_script_mode_cards:
        for mode, command in (("on", enable), ("off", b"[SCRIPT_EN_MODE DIS]\r\n")):
            archive = out / f"{PACKAGE_NAME}-script-{mode}.zip"
            write_card(archive, {"DEVELOP.MOD": key, MODEL_FILE: command})
            archives.append(archive)

    produced = archives.copy()
    for name, data in (
        ("startup.ttl", ttl_bytes),
        ("STAGE.BIN", ref_stage),
        ("REG.TXT", reg_bytes),
        ("WIFITURB.BIN", payload_bin),
    ):
        p = out / name
        p.write_bytes(data)
        produced.append(p)

    manifest = {
        "package_name": PACKAGE_NAME,
        "version": RELEASE_VERSION,
        "firmware": "K-S2 1.20",
        "model_file": MODEL_FILE,
        "zero_ro_page_writes": True,
        "launcher": {
            "type": "unmodified reference K3STAGE.BIN",
            "sha256": REF_STAGE_SHA256,
            "size": len(ref_stage),
        },
        "routes": {
            "track1_port80": {
                "description": "Native port-80 resident Treck callback accelerator",
                "SO_SNDBUF": 16384,
                "SO_SNDLOWAT": 2048,
                "rtoMin_ms": 120,
                "blocking_threshold_bytes": 16384,
            },
            "track2_port8080": {
                "description": "Independent port-8080 fast photo download server",
                "port": 8080,
                "read_buffer_bytes": 131072,
                "send_slice_bytes": 12288,
                "SO_SNDBUF": 12288,
                "SO_SNDLOWAT": 2048,
                "rtoMin_ms": 120,
                "endpoints": [
                    "GET /v1/photos/<dir>/<file>",
                    "GET /DCIM/<dir>/<file>",
                    "GET /<dir>/<file>",
                    "GET / or GET /status",
                ],
            },
        },
        "lifecycle": {
            "standby": "Silent ARM dly_tsk(50) while Wi-Fi OFF (zero SD I/O, zero LED blink)",
            "multi_cycle": "Rearms on Wi-Fi ON; frees the 128 KiB read buffer when Wi-Fi is OFF",
            "temp_cmd_revocation": "Immediate 244 -> 243 on ARM entry",
        },
        "code_size": len(code),
        "payload_size": len(payload_bin),
        "payload_sha256": hashlib.sha256(payload_bin).hexdigest(),
        "archives": {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in archives},
    }
    manifest_path = out / "build-manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    produced.append(manifest_path)

    sums = "".join(
        f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n"
        for p in sorted(produced, key=lambda item: item.name)
    )
    (out / "SHA256SUMS").write_text(sums, encoding="ascii")
    print(f"K-S2 1.20 Wi-Fi Turbo {RELEASE_VERSION} release artifacts: {out}")
    print(f"compiled ARMv7-A code_size={len(code)} B, total K2S3={len(payload_bin)} B (limit 8144 B)")
    print(sums, end="")


if __name__ == "__main__":
    main()
