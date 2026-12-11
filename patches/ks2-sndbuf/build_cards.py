#!/usr/bin/env python3
"""Build separate K-S2 1.20 probe, apply, and script-mode reset SD archives."""

import argparse
import hashlib
import struct
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

PATCH_DIR = Path(__file__).resolve().parent
SOURCE = PATCH_DIR / "startup.ttl"
HTTP_SAMPLES = PATCH_DIR / "http_samples.ttl"
RETRY_SCRIPT = PATCH_DIR / "http_retry_10.ttl"
RETRY_ASSEMBLY = PATCH_DIR / "http_retry_10.s"
LOCAL = PATCH_DIR / "local"
REFERENCE = LOCAL / "references" / "pentax-ks2-filter-script"
KEY_SHA256 = "0d622b3b4e26b183a0434f876f33cf56787c9b37c9b05e850f4be4a15c8ccf2d"
MODEL_FILE = "00077860.551"
STAGE_SHA256 = "bb3145a144011932db4f712712ad8893b3701654fd53cce2dccaad1c5c1cad77"


def write_card(path, files):
    with ZipFile(path, "w") as archive:
        for name, payload in files.items():
            info = ZipInfo(name)
            info.external_attr = 0x10 if name.endswith("/") else 0x20
            archive.writestr(info, payload, compress_type=ZIP_DEFLATED)


def build_retry_files(reference):
    stage = (reference / "script" / "KS2R68" / "K3STAGE.BIN").read_bytes()
    if hashlib.sha256(stage).hexdigest() != STAGE_SHA256:
        raise ValueError("K3STAGE.BIN differs from the inspected K-S2 reference")
    with TemporaryDirectory(prefix="ks2-retry-") as scratch:
        obj = Path(scratch) / "retry.o"
        binary = obj.with_suffix(".bin")
        subprocess.run(["llvm-mc-18", "--triple=armv7-none-eabi", "--filetype=obj",
                        "-o", obj, RETRY_ASSEMBLY], check=True)
        subprocess.run(["llvm-objcopy-18", "-O", "binary", "--only-section=.text",
                        obj, binary], check=True)
        code = binary.read_bytes()

    # Match the reference stage's K2S3 envelope and checksum coverage.
    header = bytearray(64)
    total = len(header) + len(code)
    if not code or total > 8144:
        raise ValueError("retry helper size is outside the reference stage's bounds")
    struct.pack_into("<4sIIII", header, 0, b"K2S3", 0x10000, total, 0, len(header))
    struct.pack_into("<I", header, 48, 0x2000)
    checksum = 0x811C9DC5
    for byte in header[:12] + header[16:] + code:
        checksum = ((checksum ^ byte) * 0x01000193) & 0xFFFFFFFF
    struct.pack_into("<I", header, 12, checksum)
    register = b"KS2_WAIT                        ,   0x4089b348\r\n"
    return {"STAGE.BIN": stage, "REG.TXT": register, "RETRY10.BIN": bytes(header) + code}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--size-kib", type=int, choices=(12, 16, 24, 32), default=12,
                        help="listener send queue target in KiB (default: 12)")
    parser.add_argument("--sample-http", action="store_true",
                        help="add bounded HTTP session snapshots to a separate 16 KiB apply card")
    parser.add_argument("--http-retry-delay", type=int, choices=(10,),
                        help="build the 16 KiB active HTTP retry delay experiment")
    parser.add_argument("--sndlowat", type=int, choices=(1024, 1448),
                        help="also lower listener SO_SNDLOWAT (+0x5c) from 2048 to this byte value")
    parser.add_argument("--rto-min", type=int, choices=(100, 120, 150, 200),
                        help="also lower listener rtoMin (+0x120) from 1000 ms to this value")
    parser.add_argument("--reference", type=Path, default=REFERENCE,
                        help="directory containing the owner's reference trigger files")
    parser.add_argument("--out", type=Path,
                        help="output directory (default: local/artifacts/<size>kib beside the builder)")
    args = parser.parse_args()
    if args.sample_http and args.size_kib != 16:
        parser.error("--sample-http requires --size-kib 16")
    if args.http_retry_delay and (args.size_kib != 16 or args.sample_http):
        parser.error("--http-retry-delay requires --size-kib 16 without HTTP sampling")
    if args.sndlowat and (args.size_kib != 16 or args.sample_http or args.http_retry_delay or args.rto_min):
        parser.error("--sndlowat requires plain --size-kib 16")
    if args.rto_min and (args.size_kib != 16 or args.sample_http or args.http_retry_delay or args.sndlowat):
        parser.error("--rto-min requires plain --size-kib 16")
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
    if args.sndlowat:
        lowat = args.sndlowat
        for old, new in (
            ("\nwrite_attempted=0\n", "\nwrite_attempted=0\nlowat_read=-1\nlowat_rc=-1\n"),
            (f"'SYS_reg set %d 4 {target}' target\nwrite_attempted=1\nsendln command\nwrite_rc=result\n",
             f"'SYS_reg set %d 4 {target}' target\nwrite_attempted=1\nsendln command\nwrite_rc=result\n"
             f"if write_rc<>0 goto report\n"
             f"lowat_target=sock+92\n"
             f"sprintf2 command 'SYS_reg set %d 4 {lowat}' lowat_target\n"
             f"sendln command\nlowat_rc=result\n"),
            ("\nif observed<>{target} goto report\n".format(target=target),
             f"\nif observed<>{target} goto report\nif lowat_rc<>0 goto report\nif lowat_read<>{lowat} goto report\n"),
            ("\ncall readword\nif rd<>2048 goto report\n",
             "\ncall readword\nlowat_read=rd\nif write_attempted=0 goto check_stock_lowat\ngoto lowat_checked\n"
             ":check_stock_lowat\nif rd<>2048 goto report\n:lowat_checked\n"),
            ("sprintf2 line 'KS2TCP MODE=%d STATUS=%d FD=%d OLD=%d READ=%d WRITE_TRIED=%d WRITE_RC=%d' apply status fd oldlimit observed write_attempted write_rc\n",
             "sprintf2 line 'KS2TCP MODE=%d STATUS=%d FD=%d OLD=%d READ=%d WRITE_TRIED=%d WRITE_RC=%d LOWAT=%d LOWAT_RC=%d' apply status fd oldlimit observed write_attempted write_rc lowat_read lowat_rc\n"),
        ):
            if apply.count(old) != 1:
                parser.error(f"expected exactly one lowat insertion point: {old.strip()!r}")
            apply = apply.replace(old, new, 1)
        directory += f"-lowat-{lowat}"

    if args.rto_min:
        rtomin = args.rto_min
        for old, new in (
            ("\nwrite_attempted=0\n", "\nwrite_attempted=0\nold_rtomin=-1\nrtomin_read=-1\nrtomin_rc=-1\n"),
            (f"'SYS_reg set %d 4 {target}' target\nwrite_attempted=1\nsendln command\nwrite_rc=result\n",
             f"'SYS_reg set %d 4 {target}' target\nwrite_attempted=1\nsendln command\nwrite_rc=result\n"
             f"if write_rc<>0 goto report\n"
             f"rtomin_target=sock+288\n"
             f"addr=rtomin_target\ncount=4\ncall open_dump\ncall readword\nold_rtomin=rd\ncall close_dump\n"
             f"if old_rtomin<>1000 goto report\n"
             f"sprintf2 command 'SYS_reg set %d 4 {rtomin}' rtomin_target\n"
             f"sendln command\nrtomin_rc=result\n"
             f"if rtomin_rc<>0 goto report\n"
             f"addr=rtomin_target\ncount=4\ncall open_dump\ncall readword\nrtomin_read=rd\ncall close_dump\n"),
            (f"\nif observed<>{target} goto report\n",
             f"\nif observed<>{target} goto report\nif rtomin_rc<>0 goto report\nif rtomin_read<>{rtomin} goto report\n"),
            ("sprintf2 line 'KS2TCP MODE=%d STATUS=%d FD=%d OLD=%d READ=%d WRITE_TRIED=%d WRITE_RC=%d' apply status fd oldlimit observed write_attempted write_rc\n",
             "sprintf2 line 'KS2TCP MODE=%d STATUS=%d FD=%d OLD=%d READ=%d WRITE_TRIED=%d WRITE_RC=%d OLD_RTOMIN=%d RTOMIN=%d RTOMIN_RC=%d' apply status fd oldlimit observed write_attempted write_rc old_rtomin rtomin_read rtomin_rc\n"),
        ):
            if apply.count(old) != 1:
                parser.error(f"expected exactly one rto-min insertion point: {old.strip()!r}")
            apply = apply.replace(old, new, 1)
        directory += f"-rtomin-{rtomin}"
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

    retry_files = {}
    if args.http_retry_delay:
        try:
            retry_files = build_retry_files(args.reference)
        except (OSError, ValueError, subprocess.CalledProcessError) as error:
            parser.error(f"cannot build the HTTP retry payload: {error}")
        for old, new in (
            ("\napply=1\n", "\napply=1\ndelay_rc=-1\ndelay_read=0\ncleanup=0\n"
             "delay_armed=0\ndelay_restoring=0\nverify_fd=-1\n"),
            ("\nstatus=60\n", "\ncall delay_check_original\nstatus=60\n"),
            ("\nif observed<>16384 goto report\nstatus=0\ngoto report\n",
             "\nif observed<>16384 goto report\ngoto delay_apply\n"),
            ("\nstatus=status+100\n", "\nstatus=status+100\ngoto delay_error\n"),
            ("\n:report\ncall close_dump\n", "\n:report\ncall close_delay_files\n"),
            ("\nfilewriteln fh line\nfileclose fh\nend\n",
             "\nfilewriteln fh line\n"
             "sprintf2 line 'KS2WAIT DELAY_ARG=10 CODE_READ=%d HELPER_RC=%d CLEANUP=%d' delay_read delay_rc cleanup\n"
             "filewriteln fh line\nfileclose fh\nend\n"),
        ):
            if apply.count(old) != 1:
                parser.error(f"expected exactly one retry insertion point: {old.strip()!r}")
            apply = apply.replace(old, new, 1)
        apply += "\n" + RETRY_SCRIPT.read_text(encoding="ascii")
        directory += "-http-retry-10"

    out = args.out or LOCAL / "artifacts" / directory
    out.mkdir(parents=True, exist_ok=True)
    produced = []
    variants = [("apply", apply)] if retry_files else [("probe", source), ("apply", apply)]
    for mode, script in variants:
        payload = script.replace("\n", "\r\n").encode("ascii")
        files = {"DEVELOP.MOD": key, MODEL_FILE: enable, "script/": b"",
                 "script/KS2TCP/": b"", "script/startup.ttl": payload}
        if retry_files:
            files["script/KS2WAIT/"] = b""
            files.update({f"script/KS2WAIT/{name}": data for name, data in retry_files.items()})
        card = out / f"ks2-v120-sndbuf-{mode}.zip"
        write_card(card, files)
        produced.append(card)
        if mode == "apply":
            standalone = out / "startup.ttl"
            standalone.write_bytes(payload)
            produced.append(standalone)
    if retry_files:
        for name, payload in retry_files.items():
            path = out / name
            path.write_bytes(payload)
            produced.append(path)
    else:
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
