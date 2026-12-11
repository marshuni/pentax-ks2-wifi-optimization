#!/usr/bin/env python3
"""Build separate K-S2 1.20 probe, apply, and script-mode reset SD archives."""

import argparse
import hashlib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

PROJECT = Path(__file__).resolve().parents[2]
SOURCE = Path(__file__).with_name("startup.ttl")
REFERENCE = PROJECT / "references" / "pentax-ks2-filter-script"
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
    parser.add_argument("--reference", type=Path, default=REFERENCE,
                        help="directory containing the owner's reference trigger files")
    parser.add_argument("--out", type=Path, default=PROJECT / "firmware" / "ks2-sndbuf")
    args = parser.parse_args()
    key = (args.reference / "DEVELOP.MOD").read_bytes()
    if hashlib.sha256(key).hexdigest() != KEY_SHA256:
        parser.error("DEVELOP.MOD differs from the inspected K-S2 reference")
    enable = (args.reference / MODEL_FILE).read_bytes()
    if enable != b"[SCRIPT_EN_MODE EN]\r\n":
        parser.error("the reference trigger must contain only SCRIPT_EN_MODE EN")
    source = SOURCE.read_text(encoding="ascii")
    if source.count("\napply=0\n") != 1:
        parser.error("expected a single probe-default mode selector in startup.ttl")

    args.out.mkdir(parents=True, exist_ok=True)
    for mode in ("probe", "apply"):
        script = source if mode == "probe" else source.replace("\napply=0\n", "\napply=1\n")
        files = {"DEVELOP.MOD": key, MODEL_FILE: enable, "script/": b"",
                 "script/KS2TCP/": b"", "script/startup.ttl": script.replace("\n", "\r\n").encode("ascii")}
        write_card(args.out / f"ks2-v120-sndbuf-{mode}.zip", files)
    write_card(args.out / "ks2-v120-sndbuf-script-off.zip",
               {"DEVELOP.MOD": key, MODEL_FILE: b"[SCRIPT_EN_MODE DIS]\r\n"})
    for path in sorted(args.out.glob("ks2-v120-sndbuf-*.zip")):
        print(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}")


if __name__ == "__main__":
    main()
