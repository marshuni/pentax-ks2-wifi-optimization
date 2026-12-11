#!/usr/bin/env python3
"""Build K-S2 1.20 RAM Patch Stage 1 SD card archives (derived launcher + noop & RAM R/W payloads)."""

import argparse
import hashlib
import json
import struct
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

PATCH_DIR = Path(__file__).resolve().parent
REPO_ROOT = PATCH_DIR.parent.parent
SOURCE_TTL = PATCH_DIR / "startup.ttl"
NOOP_ASM = PATCH_DIR / "noop.s"
RAM_RW_ASM = PATCH_DIR / "ram_rw.s"
DEFAULT_REFERENCE = REPO_ROOT / "patches" / "references"
DEFAULT_OUT = PATCH_DIR / "local" / "artifacts" / "stage1-smoke"

MODEL_FILE = "00077860.551"
KEY_SHA256 = "0d622b3b4e26b183a0434f876f33cf56787c9b37c9b05e850f4be4a15c8ccf2d"
REF_STAGE_SHA256 = "bb3145a144011932db4f712712ad8893b3701654fd53cce2dccaad1c5c1cad77"

# Derived launcher patch: at +0xEA, replace `beq #-172` (aa d0, resident keep-alloc)
# with `b #-180` (a6 e7, jump to +0x3A free-alloc then return preserved r5 to TTL).
STAGE_PATCH_OFFSET = 0xEA
STAGE_PATCH_ORIG = bytes((0xAA, 0xD0))
STAGE_PATCH_NEW = bytes((0xA6, 0xE7))

TEMP_CMD_NAME = "KS2_RP01"
TEMP_CMD_STUB = "0x4089b348"


def write_card(path: Path, files: dict[str, bytes]) -> None:
    with ZipFile(path, "w") as archive:
        for name, payload in files.items():
            info = ZipInfo(name)
            info.external_attr = 0x10 if name.endswith("/") else 0x20
            archive.writestr(info, payload, compress_type=ZIP_DEFLATED)


def derive_shortlived_stage(ref_stage: bytes) -> bytes:
    if hashlib.sha256(ref_stage).hexdigest() != REF_STAGE_SHA256:
        raise ValueError("K3STAGE.BIN SHA-256 does not match the inspected K-S2 1.20 reference")
    if len(ref_stage) != 292:
        raise ValueError(f"unexpected K3STAGE.BIN size: {len(ref_stage)}")
    actual = ref_stage[STAGE_PATCH_OFFSET : STAGE_PATCH_OFFSET + 2]
    if actual != STAGE_PATCH_ORIG:
        raise ValueError(
            f"unexpected bytes at +0x{STAGE_PATCH_OFFSET:02X}: "
            f"expected {STAGE_PATCH_ORIG.hex()}, got {actual.hex()}"
        )
    derived = bytearray(ref_stage)
    derived[STAGE_PATCH_OFFSET : STAGE_PATCH_OFFSET + 2] = STAGE_PATCH_NEW
    return bytes(derived)


def assemble_arm(asm_path: Path) -> bytes:
    with TemporaryDirectory(prefix="ks2-rp-") as scratch:
        obj = Path(scratch) / f"{asm_path.stem}.o"
        binary = obj.with_suffix(".bin")
        subprocess.run(
            ["llvm-mc-18", "--triple=armv7-none-eabi", "--filetype=obj", "-o", str(obj), str(asm_path)],
            check=True,
        )
        subprocess.run(
            ["llvm-objcopy-18", "-O", "binary", "--only-section=.text", str(obj), str(binary)],
            check=True,
        )
        code = binary.read_bytes()
    if not code or (len(code) & 3) != 0:
        raise ValueError(f"assembled ARM payload {asm_path.name} has invalid size: {len(code)}")
    return code


def wrap_k2s3(code: bytes) -> bytes:
    header = bytearray(64)
    total = len(header) + len(code)
    if not code or total > 8144:
        raise ValueError(f"payload total size {total} outside launcher bounds (65..8144)")
    struct.pack_into("<4sIIII", header, 0, b"K2S3", 0x10000, total, 0, len(header))
    struct.pack_into("<I", header, 48, 0x2000)
    checksum = 0x811C9DC5
    for byte in header[:12] + header[16:] + code:
        checksum = ((checksum ^ byte) * 0x01000193) & 0xFFFFFFFF
    struct.pack_into("<I", header, 12, checksum)
    return bytes(header) + code


def build_stage1_files(reference: Path) -> dict[str, bytes]:
    ref_stage = (reference / "script" / "KS2R68" / "K3STAGE.BIN").read_bytes()
    stage = derive_shortlived_stage(ref_stage)
    noop_bin = wrap_k2s3(assemble_arm(NOOP_ASM))
    ram_rw_bin = wrap_k2s3(assemble_arm(RAM_RW_ASM))
    register = f"{TEMP_CMD_NAME.ljust(32)},   {TEMP_CMD_STUB}\r\n".encode("ascii")
    if len(register) != 48:
        raise ValueError(f"unexpected REG.TXT length: {len(register)}")
    return {
        "STAGE.BIN": stage,
        "REG.TXT": register,
        "NOP.BIN": noop_bin,
        "RAMRW.BIN": ram_rw_bin,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--reference",
        type=Path,
        default=DEFAULT_REFERENCE,
        help="directory containing the owner's reference trigger and K3STAGE.BIN",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_OUT,
        help="output directory (default: patches/ks2-ram-patch/local/artifacts/stage1-smoke)",
    )
    args = parser.parse_args()

    try:
        key = (args.reference / "DEVELOP.MOD").read_bytes()
        enable = (args.reference / MODEL_FILE).read_bytes()
    except OSError as error:
        parser.error(f"cannot read reference trigger files: {error}")

    if hashlib.sha256(key).hexdigest() != KEY_SHA256:
        parser.error("DEVELOP.MOD differs from the inspected K-S2 reference")
    if enable != b"[SCRIPT_EN_MODE EN]\r\n":
        parser.error("the reference trigger must contain only SCRIPT_EN_MODE EN")

    try:
        stage1_files = build_stage1_files(args.reference)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.error(f"cannot build Stage 1 payloads: {error}")

    ttl_payload = SOURCE_TTL.read_text(encoding="ascii").replace("\n", "\r\n").encode("ascii")

    out = args.out
    out.mkdir(parents=True, exist_ok=True)

    card_files = {
        "DEVELOP.MOD": key,
        MODEL_FILE: enable,
        "script/": b"",
        "script/KS2RP01/": b"",
        "script/startup.ttl": ttl_payload,
    }
    card_files.update({f"script/KS2RP01/{name}": data for name, data in stage1_files.items()})

    produced: list[Path] = []
    stage1_card = out / "ks2-v120-ram-patch-stage1.zip"
    write_card(stage1_card, card_files)
    produced.append(stage1_card)

    script_off_card = out / "ks2-v120-ram-patch-script-off.zip"
    write_card(script_off_card, {"DEVELOP.MOD": key, MODEL_FILE: b"[SCRIPT_EN_MODE DIS]\r\n"})
    produced.append(script_off_card)

    standalone_ttl = out / "startup.ttl"
    standalone_ttl.write_bytes(ttl_payload)
    produced.append(standalone_ttl)

    for name, data in stage1_files.items():
        path = out / name
        path.write_bytes(data)
        produced.append(path)

    metadata = {
        "firmware": "K-S2 1.20",
        "stage": "stage1-smoke",
        "reference_inputs": {
            "DEVELOP.MOD": KEY_SHA256,
            "K3STAGE.BIN": REF_STAGE_SHA256,
        },
        "derived_launcher": {
            "patch_offset": f"+0x{STAGE_PATCH_OFFSET:02X}",
            "orig_bytes": STAGE_PATCH_ORIG.hex(),
            "new_bytes": STAGE_PATCH_NEW.hex(),
            "sha256": hashlib.sha256(stage1_files["STAGE.BIN"]).hexdigest(),
        },
        "payloads": {
            "NOP.BIN": {
                "size": len(stage1_files["NOP.BIN"]),
                "sha256": hashlib.sha256(stage1_files["NOP.BIN"]).hexdigest(),
                "expected_rc": "0x4B325001 (1261588481)",
            },
            "RAMRW.BIN": {
                "size": len(stage1_files["RAMRW.BIN"]),
                "sha256": hashlib.sha256(stage1_files["RAMRW.BIN"]).hexdigest(),
                "target_addr": "0x411FAF90 (1092595600)",
                "init_val": "0x13572468 (324478056)",
                "new_val": "0x24681357 (610800471)",
                "expected_rc": "0x4B325002 (1261588482)",
            },
        },
    }
    meta_path = out / "build-meta.json"
    meta_path.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    produced.append(meta_path)

    manifest = "".join(
        f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n"
        for path in sorted(produced, key=lambda p: p.name)
    )
    (out / "SHA256SUMS").write_text(manifest, encoding="ascii")
    print(f"stage1-smoke SD card files: {out}")
    print(manifest, end="")


if __name__ == "__main__":
    main()
