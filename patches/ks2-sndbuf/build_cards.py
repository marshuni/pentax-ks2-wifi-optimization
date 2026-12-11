#!/usr/bin/env python3
"""Build separate K-S2 1.20 probe, apply, and script-mode reset SD archives."""

import argparse
import hashlib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

PATCH_DIR = Path(__file__).resolve().parent
SOURCE = PATCH_DIR / "startup.ttl"
HTTP_SAMPLES = PATCH_DIR / "http_samples.ttl"
LOCAL = PATCH_DIR / "local"
REFERENCE = LOCAL / "references" / "pentax-ks2-filter-script"
KEY_SHA256 = "0d622b3b4e26b183a0434f876f33cf56787c9b37c9b05e850f4be4a15c8ccf2d"
MODEL_FILE = "00077860.551"


def write_card(path, files):
    with ZipFile(path, "w") as archive:
        for name, payload in files.items():
            info = ZipInfo(name)
            info.external_attr = 0x10 if name.endswith("/") else 0x20
            archive.writestr(info, payload, compress_type=ZIP_DEFLATED)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--size-kib", type=int, choices=(12, 16, 24, 32), default=12,
                        help="listener send queue target in KiB (default: 12)")
    parser.add_argument("--sample-http", action="store_true",
                        help="add bounded HTTP session snapshots to a separate 16 KiB apply card")
    parser.add_argument("--reference", type=Path, default=REFERENCE,
                        help="directory containing the owner's reference trigger files")
    parser.add_argument("--out", type=Path,
                        help="output directory (default: local/artifacts/<size>kib beside the builder)")
    args = parser.parse_args()
    if args.sample_http and args.size_kib != 16:
        parser.error("--sample-http requires --size-kib 16")
    try:
        key = (args.reference / "DEVELOP.MOD").read_bytes()
        enable = (args.reference / MODEL_FILE).read_bytes()
    except OSError as error:
        parser.error(f"cannot read reference trigger files: {error}")
    if hashlib.sha256(key).hexdigest() != KEY_SHA256:
        parser.error("DEVELOP.MOD differs from the inspected K-S2 reference")
    if enable != b"[SCRIPT_EN_MODE EN]\r\n":
        parser.error("the reference trigger must contain only SCRIPT_EN_MODE EN")
    source = SOURCE.read_text(encoding="ascii")
    target = args.size_kib * 1024
    apply = source
    for old, new in (
        ("\napply=0\n", "\napply=1\n"),
        ("'SYS_reg set %d 4 12288' target", f"'SYS_reg set %d 4 {target}' target"),
        ("\nif observed<>12288 goto report\n", f"\nif observed<>{target} goto report\n"),
    ):
        if apply.count(old) != 1:
            parser.error(f"expected exactly one TTL template line containing {old.strip()!r}")
        apply = apply.replace(old, new, 1)

    directory = f"{args.size_kib}kib"
    if args.sample_http:
        for old, new in (
            ("\napply=1\n", "\napply=1\nsampling=0\n"),
            ("\n:io_fail\n", "\n:io_fail\nif sampling=1 goto sample_fail\n"),
            ("\nfilewriteln fh line\nfileclose fh\nend\n",
             "\nfilewriteln fh line\nfileclose fh\nif status<>0 end\ngoto collect_http\n"),
        ):
            if apply.count(old) != 1:
                parser.error(f"expected exactly one diagnostic insertion point: {old.strip()!r}")
            apply = apply.replace(old, new, 1)
        apply += "\n" + HTTP_SAMPLES.read_text(encoding="ascii")
        directory += "-http-samples"

    out = args.out or LOCAL / "artifacts" / directory
    out.mkdir(parents=True, exist_ok=True)
    produced = []
    for mode, script in (("probe", source), ("apply", apply)):
        payload = script.replace("\n", "\r\n").encode("ascii")
        files = {"DEVELOP.MOD": key, MODEL_FILE: enable, "script/": b"",
                 "script/KS2TCP/": b"", "script/startup.ttl": payload}
        card = out / f"ks2-v120-sndbuf-{mode}.zip"
        write_card(card, files)
        produced.append(card)
        if mode == "apply":
            standalone = out / "startup.ttl"
            standalone.write_bytes(payload)
            produced.append(standalone)
    script_off = out / "ks2-v120-sndbuf-script-off.zip"
    write_card(script_off, {"DEVELOP.MOD": key, MODEL_FILE: b"[SCRIPT_EN_MODE DIS]\r\n"})
    produced.append(script_off)
    manifest = "".join(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n"
                       for path in sorted(produced))
    (out / "SHA256SUMS").write_text(manifest, encoding="ascii")
    print(f"{directory} SD card files: {out}")
    print(manifest, end="")


if __name__ == "__main__":
    main()
