#!/usr/bin/env python3
"""Build K-S2 1.20 RAM Patch SD card archives (Stage 1 smoke or generic Stage 2 spec)."""

import argparse
import hashlib
import json
import subprocess
from pathlib import Path

from ks2_patch_lib import (
    KEY_SHA256,
    KS2_120_PROFILE,
    MODEL_FILE,
    REF_STAGE_SHA256,
    STAGE_PATCH_NEW,
    STAGE_PATCH_OFFSET,
    STAGE_PATCH_ORIG,
    assemble_arm,
    build_package,
    derive_shortlived_stage,
    wrap_k2s3,
    write_card,
)

PATCH_DIR = Path(__file__).resolve().parent
REPO_ROOT = PATCH_DIR.parent.parent
SOURCE_TTL = PATCH_DIR / "startup.ttl"
NOOP_ASM = PATCH_DIR / "noop.s"
RAM_RW_ASM = PATCH_DIR / "ram_rw.s"
DEFAULT_REFERENCE = REPO_ROOT / "patches" / "references"
DEFAULT_OUT = PATCH_DIR / "local" / "artifacts" / "stage1-smoke"

TEMP_CMD_NAME = "KS2_RP01"
TEMP_CMD_STUB = "0x4089b348"


def build_stage1_files(reference: Path) -> dict[str, bytes]:
    ref_stage = (reference / "script" / "KS2R68" / "K3STAGE.BIN").read_bytes()
    stage = derive_shortlived_stage(ref_stage, KS2_120_PROFILE)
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
        "--spec",
        type=Path,
        help="JSON package spec for generic Stage 2 card generation (omit for Stage 1 smoke card)",
    )
    parser.add_argument(
        "--reference",
        type=Path,
        default=DEFAULT_REFERENCE,
        help="directory containing the owner's reference trigger and K3STAGE.BIN",
    )
    parser.add_argument(
        "--out",
        type=Path,
        help="output directory (defaults to local/artifacts/<pkg> beside the builder)",
    )
    args = parser.parse_args()

    if args.spec is not None:
        spec_path = args.spec.resolve()
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        out = args.out or (PATCH_DIR / "local" / "artifacts" / spec["package_name"])
        try:
            build_package(spec, spec_path.parent, args.reference, out, KS2_120_PROFILE)
        except (OSError, ValueError, subprocess.CalledProcessError) as error:
            parser.error(f"cannot build spec {spec_path.name}: {error}")
        print(f"{spec['package_name']} SD card files: {out}")
        print((out / "SHA256SUMS").read_text(encoding="ascii"), end="")
        return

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

    out = args.out or DEFAULT_OUT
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
