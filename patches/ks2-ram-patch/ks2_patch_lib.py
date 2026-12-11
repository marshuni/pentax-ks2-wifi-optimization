#!/usr/bin/env python3
"""Reusable K-S2 1.20 short-lived RAM Patch builder and staged-TTL generator."""

from __future__ import annotations

import hashlib
import json
import struct
import subprocess
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

MODEL_FILE = "00077860.551"
KEY_SHA256 = "0d622b3b4e26b183a0434f876f33cf56787c9b37c9b05e850f4be4a15c8ccf2d"
REF_STAGE_SHA256 = "bb3145a144011932db4f712712ad8893b3701654fd53cce2dccaad1c5c1cad77"

# Derived short-lived launcher patch: at +0xEA, replace `beq #-172` (aa d0)
# with `b #-180` (a6 e7) -> jump to +0x3A free(pool, alloc) then return preserved r5.
STAGE_PATCH_OFFSET = 0xEA
STAGE_PATCH_ORIG = bytes((0xAA, 0xD0))
STAGE_PATCH_NEW = bytes((0xA6, 0xE7))

FIXED_ZIP_TIME = (2026, 1, 1, 0, 0, 0)


def s32(val: int) -> int:
    val &= 0xFFFFFFFF
    return val - 0x100000000 if (val & 0x80000000) else val


@dataclass(frozen=True)
class FirmwareProfile:
    firmware: str
    model_file: str
    key_sha256: str
    ref_stage_sha256: str
    fw_fingerprint_addr: int
    fw_fingerprint_words: tuple[int, int, int]
    swi_dcache_addr: int
    swi_dcache_word: int
    swi_icache_addr: int
    swi_icache_word: int
    cmd_ctrl_addr: int
    cmd_table_addr: int
    expected_cmd_count: int
    cmd_slot_size: int
    cmd_table_bytes: int
    staging_span: int
    temp_cmd_stub: str
    launcher_isa: str
    payload_isa: str
    return_protocol: str
    allocation_ownership: str


KS2_120_PROFILE = FirmwareProfile(
    firmware="K-S2 1.20",
    model_file=MODEL_FILE,
    key_sha256=KEY_SHA256,
    ref_stage_sha256=REF_STAGE_SHA256,
    fw_fingerprint_addr=0x405E057C,
    fw_fingerprint_words=(0xE5925580, 0xE282E000, 0xE5845058),
    swi_dcache_addr=0x40865098,
    swi_dcache_word=0xEF00000C,
    swi_icache_addr=0x408650B0,
    swi_icache_word=0xEF00000D,
    cmd_ctrl_addr=0x40D226D8,
    cmd_table_addr=0x411F8C00,
    expected_cmd_count=243,
    cmd_slot_size=36,
    cmd_table_bytes=9216,
    staging_span=392,
    temp_cmd_stub="0x4089b348",
    launcher_isa="Thumb-2 (slot pointer = entry + 1)",
    payload_isa="ARMv7-A (32-bit, 4-byte aligned entry, bit0 = 0)",
    return_protocol="short-lived derived launcher (+0xEA: aa d0 -> a6 e7): free 16 KiB alloc at +0x3A and return raw r5",
    allocation_ownership="launcher allocates 16 KiB via 0x405B68FC and frees via 0x405B691C before returning to TTL",
)


def write_card(path: Path, files: dict[str, bytes]) -> None:
    """Write a deterministic ZIP archive with sorted entries and fixed timestamps."""
    with ZipFile(path, "w") as archive:
        for name in sorted(files):
            payload = files[name]
            info = ZipInfo(name, date_time=FIXED_ZIP_TIME)
            info.external_attr = 0x10 if name.endswith("/") else 0x20
            archive.writestr(info, payload, compress_type=ZIP_DEFLATED)


def derive_shortlived_stage(ref_stage: bytes, profile: FirmwareProfile = KS2_120_PROFILE) -> bytes:
    if hashlib.sha256(ref_stage).hexdigest() != profile.ref_stage_sha256:
        raise ValueError("K3STAGE.BIN SHA-256 does not match the inspected K-S2 reference")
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


def generate_staged_ttl(
    profile: FirmwareProfile,
    dir_name: str,
    cmd_name: str,
    steps: list[dict],
    repeat_cycles: int = 1,
) -> str:
    """Generate a K-S2 1.20 TTL script with per-phase flushed diagnostics and safe cleanup."""
    if not steps:
        raise ValueError("at least one payload step is required")
    if repeat_cycles < 1:
        raise ValueError("repeat_cycles must be >= 1")
    base = f"C:\\script\\{dir_name}"
    lines: list[str] = [
        f"; K-S2 1.20 RAM Patch generated script ({dir_name}, cmd={cmd_name}, cycles={repeat_cycles}).",
        "; Runs directly at boot with Wi-Fi OFF. Flushes PHASE.TXT at every milestone.",
        "",
        "status=10",
        "fh=-1",
        "verify_fd=-1",
        "armed=0",
        "restoring=0",
        "cleanup_ok=0",
        "cycle=1",
        f"target_cycles={repeat_cycles}",
        "cycles_done=0",
        "cmd_table=0",
        "cmd_count=-1",
        "count_after=-1",
        "phase_name='BOOT'",
        f"backup_path='{base}\\BACKUP.BIN'",
        f"stage_path='{base}\\STAGE.BIN'",
        f"trace_path='{base}\\CHECK.BIN'",
    ]
    for i, step in enumerate(steps, start=1):
        lines.append(f"s{i}_rc=-1")
        if "ram_check" in step:
            rc = step["ram_check"]
            lines.append(f"s{i}_addr={int(rc['addr'], 0)}")
            lines.append(f"s{i}_init=-1")
            lines.append(f"s{i}_post=-1")

    lines += [
        "",
        f"filedelete '{base}\\RESULT.TXT'",
        f"filestat '{base}\\RESULT.TXT' size",
        "if result=0 end",
        f"filedelete '{base}\\ENTERED.TXT'",
        f"filedelete '{base}\\PHASE.TXT'",
    ]
    for i in range(1, len(steps) + 1):
        lines.append(f"filedelete '{base}\\S{i}PRE.TXT'")
        lines.append(f"filedelete '{base}\\S{i}RET.TXT'")

    lines += [
        "",
        f"fileopen fh '{base}\\ENTERED.TXT' 0",
        "if fh<0 end",
        f"filewriteln fh '{dir_name} TTL entered'",
        "fileclose fh",
        "fh=-1",
        "call mark_phase",
        "",
        "; Step 1: Verify K-S2 1.20 firmware fingerprint.",
        "status=10",
        f"trace_path='{base}\\FWCHK.BIN'",
        f"addr={profile.fw_fingerprint_addr}",
        "count=12",
        "call open_dump",
    ]
    for w in profile.fw_fingerprint_words:
        lines += ["call readword", f"if rd<>{s32(w)} goto report"]
    lines += [
        "call close_dump",
        "phase_name='FW_OK'",
        "call mark_phase",
        "",
        "; Step 2: Verify cache-sync wrapper SWI opcodes.",
        "status=11",
        f"trace_path='{base}\\SWICHK.BIN'",
        f"addr={profile.swi_dcache_addr}",
        "count=4",
        "call open_dump",
        "call readword",
        f"if rd<>{s32(profile.swi_dcache_word)} goto report",
        "call close_dump",
        f"addr={profile.swi_icache_addr}",
        "count=4",
        "call open_dump",
        "call readword",
        f"if rd<>{s32(profile.swi_icache_word)} goto report",
        "call close_dump",
        "phase_name='SWI_OK'",
        "call mark_phase",
        "",
        "; Step 3: Check command table state, staging geometry, and RAM target bounds.",
        ":cycle_begin",
        "restoring=0",
        "cleanup_ok=0",
        "status=20",
        "call read_control",
        f"if cmd_count<>{profile.expected_cmd_count} goto report",
        f"slot=cmd_table+cmd_count*{profile.cmd_slot_size}",
        "entry=(slot+67)&-32",
        "span=entry+340-slot",
        f"if slot+span>cmd_table+{profile.cmd_table_bytes} goto report",
        f"if span<>{profile.staging_span} goto report",
    ]
    for i, step in enumerate(steps, start=1):
        if "ram_check" in step:
            lines += [
                f"if (s{i}_addr&3)<>0 goto report",
                f"if s{i}_addr<slot+{profile.cmd_slot_size} goto report",
                f"if s{i}_addr<entry+292 goto report",
                f"if s{i}_addr+4>slot+span goto report",
            ]
    lines += [
        "phase_name='CTRL_OK'",
        "call mark_phase",
        "",
        "; Backup full 392 B staging span before arming.",
        "status=21",
        "trace_path=backup_path",
        "addr=slot",
        "count=span",
        "call open_dump",
        "call close_dump",
        "phase_name='BACKUP_OK'",
        "call mark_phase",
        "",
        "; Step 4: Register temporary command, load derived launcher, arm slot pointer.",
        "status=30",
        "armed=1",
        f"sendln 'SYS_rcf {base}\\REG.TXT'",
        "call read_control",
        f"if cmd_count<>{profile.expected_cmd_count + 1} goto cleanup",
        "phase_name='REG_OK'",
        "call mark_phase",
        "",
        "status=31",
        "sprintf2 command 'SYS_rcftb %s %d 340' stage_path entry",
        "sendln command",
        f"trace_path='{base}\\STAGECHK.BIN'",
        "addr=entry",
        "count=292",
        "compare_path=stage_path",
        "call compare_dump",
        "phase_name='STAGE_OK'",
        "call mark_phase",
        "",
        "status=32",
        "entry_pointer=entry+1",
        "sprintf2 command 'SYS_reg set %d 4 %d' slot entry_pointer",
        "sendln command",
        "if result<>0 goto cleanup",
        f"trace_path='{base}\\PTRCHK.BIN'",
        "addr=slot",
        "count=4",
        "call open_dump",
        "call readword",
        "if rd<>entry_pointer goto cleanup",
        "call close_dump",
        "phase_name='PTR_OK'",
        "call mark_phase",
    ]

    for i, step in enumerate(steps, start=1):
        base_status = 40 + (i - 1) * 10
        bin_name = step["binary_name"]
        exp_rc = s32(int(step["expected_rc"], 0))
        lines.append("")
        lines.append(f"; Payload step {i}: {step['name']} ({bin_name})")
        if "ram_check" in step:
            rc = step["ram_check"]
            init_val = s32(int(rc["init_val"], 0))
            post_val = s32(int(rc["expected_post"], 0))
            lines += [
                f"status={base_status}",
                f"sprintf2 command 'SYS_reg set %d 4 {init_val}' s{i}_addr",
                "sendln command",
                "if result<>0 goto cleanup",
                f"trace_path='{base}\\S{i}INIT.BIN'",
                f"addr=s{i}_addr",
                "count=4",
                "call open_dump",
                "call readword",
                f"s{i}_init=rd",
                "call close_dump",
                f"if s{i}_init<>{init_val} goto cleanup",
                f"status={base_status + 1}",
                f"phase_name='STEP_{i}_PRE'",
                "call mark_phase",
                f"fileopen fh '{base}\\S{i}PRE.TXT' 0",
                "if fh<0 goto io_fail",
                f"sprintf2 line '{dir_name} STEP={i} PRE PAYLOAD={bin_name} ADDR=%d INIT=%d' s{i}_addr s{i}_init",
                "filewriteln fh line",
                "fileclose fh",
                "fh=-1",
                f"sendln '{cmd_name} {base}\\{bin_name}'",
                f"s{i}_rc=result",
                f"trace_path='{base}\\S{i}POST.BIN'",
                f"addr=s{i}_addr",
                "count=4",
                "call open_dump",
                "call readword",
                f"s{i}_post=rd",
                "call close_dump",
                f"phase_name='STEP_{i}_RET'",
                "call mark_phase",
                f"fileopen fh '{base}\\S{i}RET.TXT' 0",
                "if fh<0 goto io_fail",
                f"sprintf2 line '{dir_name} STEP={i} RET RC=%d POST=%d' s{i}_rc s{i}_post",
                "filewriteln fh line",
                "fileclose fh",
                "fh=-1",
                f"if s{i}_rc<>{exp_rc} goto cleanup",
                f"if s{i}_post<>{post_val} goto cleanup",
            ]
        else:
            lines += [
                f"status={base_status}",
                f"phase_name='STEP_{i}_PRE'",
                "call mark_phase",
                f"fileopen fh '{base}\\S{i}PRE.TXT' 0",
                "if fh<0 goto io_fail",
                f"filewriteln fh '{dir_name} STEP={i} PRE PAYLOAD={bin_name}'",
                "fileclose fh",
                "fh=-1",
                f"sendln '{cmd_name} {base}\\{bin_name}'",
                f"s{i}_rc=result",
                f"phase_name='STEP_{i}_RET'",
                "call mark_phase",
                f"fileopen fh '{base}\\S{i}RET.TXT' 0",
                "if fh<0 goto io_fail",
                f"sprintf2 line '{dir_name} STEP={i} RET RC=%d' s{i}_rc",
                "filewriteln fh line",
                "fileclose fh",
                "fh=-1",
                f"if s{i}_rc<>{exp_rc} goto cleanup",
            ]

    ok_status = 60 + len(steps)
    lines += [
        "",
        f"status={ok_status}",
        "",
        "; Cleanup: revoke temporary command first, then restore 392 B staging span.",
        ":cleanup",
        "restoring=1",
        "call close_all_files",
        "phase_name='CLEANUP_START'",
        "call mark_phase_safe",
        "call read_control",
        f"if cmd_count={profile.expected_cmd_count} goto restore_span",
        f"if cmd_count<>{profile.expected_cmd_count + 1} goto cleanup_failed",
        f"sendln 'SYS_reg set {profile.cmd_ctrl_addr + 4} 2 {profile.expected_cmd_count}'",
        "if result<>0 goto cleanup_failed",
        f"trace_path='{base}\\CTRLCLR.BIN'",
        "call read_control_to_trace",
        f"if cmd_count<>{profile.expected_cmd_count} goto cleanup_failed",
        "phase_name='CMD_REVOKED'",
        "call mark_phase_safe",
        "",
        ":restore_span",
        "count_after=cmd_count",
        "fileopen verify_fd backup_path 0",
        "if verify_fd<0 goto cleanup_failed",
        f"trace_path='{base}\\CURSPAN.BIN'",
        "addr=slot",
        "count=span",
        "call open_dump",
        "index=0",
        "",
        ":restore_word",
        "call readword",
        "actual_word=rd",
        "call read_saved_word",
        "if rd=actual_word goto next_word",
        "word_addr=slot+index",
        "sprintf2 command 'SYS_reg set %d 4 %d' word_addr rd",
        "sendln command",
        "if result<>0 goto cleanup_failed",
        "",
        ":next_word",
        "index=index+4",
        "if index<span goto restore_word",
        "call close_all_files",
        "",
        f"trace_path='{base}\\CLRSPAN.BIN'",
        "addr=slot",
        "count=span",
        "compare_path=backup_path",
        "call compare_dump",
        "armed=0",
        "cleanup_ok=1",
        "phase_name='SPAN_RESTORED'",
        "call mark_phase_safe",
        f"if status<>{ok_status} goto report",
        "cycles_done=cycles_done+1",
        "if cycle>=target_cycles goto all_ok",
        "cycle=cycle+1",
        "goto cycle_begin",
        "",
        ":all_ok",
        "status=0",
        "phase_name='DONE'",
        "call mark_phase_safe",
        "goto report",
        "",
        ":cleanup_failed",
        "cleanup_ok=-1",
        "status=77",
        "goto report",
        "",
        ":io_fail",
        "status=status+100",
        "if restoring=1 goto cleanup_failed",
        "if armed=1 goto cleanup",
        "goto report",
        "",
        ":report",
        "call close_all_files",
        f"fileopen fh '{base}\\RESULT.TXT' 0",
        "if fh<0 end",
    ]

    # Build summary format line
    fmt_parts = [f"{dir_name} STATUS=%d PHASE=%s CLEANUP=%d COUNT_AFTER=%d"]
    var_parts = ["status", "phase_name", "cleanup_ok", "count_after"]
    if repeat_cycles > 1:
        fmt_parts.append("CYCLES=%d")
        var_parts.append("cycles_done")
    for i, step in enumerate(steps, start=1):
        fmt_parts.append(f"S{i}_RC=%d")
        var_parts.append(f"s{i}_rc")
        if "ram_check" in step:
            fmt_parts.append(f"S{i}_INIT=%d S{i}_POST=%d")
            var_parts.extend([f"s{i}_init", f"s{i}_post"])
    fmt_str = " ".join(fmt_parts)
    vars_str = " ".join(var_parts)

    lines += [
        f"sprintf2 line '{fmt_str}' {vars_str}",
        "filewriteln fh line",
        "fileclose fh",
        "end",
        "",
        ":mark_phase",
        f"filedelete '{base}\\PHASE.TXT'",
        f"fileopen fh '{base}\\PHASE.TXT' 0",
        "if fh<0 goto io_fail",
        f"sprintf2 line '{dir_name} PHASE=%s STATUS=%d ARMED=%d CLEANUP=%d' phase_name status armed cleanup_ok",
        "filewriteln fh line",
        "fileclose fh",
        "fh=-1",
        "return",
        "",
        ":mark_phase_safe",
        f"filedelete '{base}\\PHASE.TXT'",
        f"fileopen fh '{base}\\PHASE.TXT' 0",
        "if fh<0 return",
        f"sprintf2 line '{dir_name} PHASE=%s STATUS=%d ARMED=%d CLEANUP=%d' phase_name status armed cleanup_ok",
        "filewriteln fh line",
        "fileclose fh",
        "fh=-1",
        "return",
        "",
        ":read_control",
        f"trace_path='{base}\\CTRL.BIN'",
        ":read_control_to_trace",
        f"addr={profile.cmd_ctrl_addr}",
        "count=8",
        "call open_dump",
        "call readword",
        "cmd_table=rd",
        "call readword",
        "cmd_count=rd&65535",
        "call close_dump",
        f"if cmd_table<>{profile.cmd_table_addr} goto io_fail",
        "return",
        "",
        ":open_dump",
        "filedelete trace_path",
        "filestat trace_path size",
        "if result=0 goto io_fail",
        "sprintf2 command 'SYS_md %d -s %d -f %s' addr count trace_path",
        "sendln command",
        "filestat trace_path size",
        "if result<>0 goto io_fail",
        "if size<>count goto io_fail",
        "fileopen fh trace_path 0",
        "if fh<0 goto io_fail",
        "return",
        "",
        ":close_dump",
        "if fh>=0 fileclose fh",
        "fh=-1",
        "return",
        "",
        ":close_all_files",
        "call close_dump",
        "if verify_fd>=0 fileclose verify_fd",
        "verify_fd=-1",
        "return",
        "",
        ":readword",
        "fileread fh 1 byte_value",
        "if result<>0 goto io_fail",
        "str2code rd byte_value",
        "fileread fh 1 byte_value",
        "if result<>0 goto io_fail",
        "str2code byte1 byte_value",
        "fileread fh 1 byte_value",
        "if result<>0 goto io_fail",
        "str2code byte2 byte_value",
        "fileread fh 1 byte_value",
        "if result<>0 goto io_fail",
        "str2code byte3 byte_value",
        "rd=rd+byte1*256+byte2*65536+byte3*16777216",
        "return",
        "",
        ":read_saved_word",
        "fileread verify_fd 1 byte_value",
        "if result<>0 goto cleanup_failed",
        "str2code rd byte_value",
        "fileread verify_fd 1 byte_value",
        "if result<>0 goto cleanup_failed",
        "str2code byte1 byte_value",
        "fileread verify_fd 1 byte_value",
        "if result<>0 goto cleanup_failed",
        "str2code byte2 byte_value",
        "fileread verify_fd 1 byte_value",
        "if result<>0 goto cleanup_failed",
        "str2code byte3 byte_value",
        "rd=rd+byte1*256+byte2*65536+byte3*16777216",
        "return",
        "",
        ":compare_dump",
        "filestat compare_path expected_size",
        "if result<>0 goto io_fail",
        "if expected_size<>count goto io_fail",
        "fileopen verify_fd compare_path 0",
        "if verify_fd<0 goto io_fail",
        "call open_dump",
        "index=0",
        "",
        ":compare_byte",
        "fileread fh 1 byte_value",
        "if result<>0 goto io_fail",
        "str2code actual_byte byte_value",
        "fileread verify_fd 1 byte_value",
        "if result<>0 goto io_fail",
        "str2code expected_byte byte_value",
        "if actual_byte<>expected_byte goto io_fail",
        "index=index+1",
        "if index<count goto compare_byte",
        "call close_all_files",
        "return",
    ]
    return "\n".join(lines) + "\n"


def build_package(
    spec: dict,
    spec_dir: Path,
    reference_dir: Path,
    out_dir: Path,
    profile: FirmwareProfile = KS2_120_PROFILE,
) -> dict:
    """Build a reproducible Stage 2 card package and structured build manifest."""
    key = (reference_dir / "DEVELOP.MOD").read_bytes()
    enable = (reference_dir / profile.model_file).read_bytes()
    if hashlib.sha256(key).hexdigest() != profile.key_sha256:
        raise ValueError("DEVELOP.MOD differs from the inspected K-S2 reference")
    if enable != b"[SCRIPT_EN_MODE EN]\r\n":
        raise ValueError("reference trigger must contain only SCRIPT_EN_MODE EN")

    ref_stage = (reference_dir / "script" / "KS2R68" / "K3STAGE.BIN").read_bytes()
    derived_stage = derive_shortlived_stage(ref_stage, profile)

    dir_name = spec["dir_name"]
    cmd_name = spec["cmd_name"]
    pkg_name = spec["package_name"]
    steps = spec["steps"]

    reg_bytes = f"{cmd_name.ljust(32)},   {profile.temp_cmd_stub}\r\n".encode("ascii")
    if len(reg_bytes) != 48:
        raise ValueError(f"unexpected REG.TXT length: {len(reg_bytes)}")

    payload_files: dict[str, bytes] = {
        "STAGE.BIN": derived_stage,
        "REG.TXT": reg_bytes,
    }
    payload_meta: list[dict] = []
    for step in steps:
        asm_path = (spec_dir / step["source"]).resolve()
        code = assemble_arm(asm_path)
        wrapped = wrap_k2s3(code)
        bin_name = step["binary_name"]
        payload_files[bin_name] = wrapped
        entry = {
            "name": step["name"],
            "binary_name": bin_name,
            "source": step["source"],
            "source_sha256": hashlib.sha256(asm_path.read_bytes()).hexdigest(),
            "code_size": len(code),
            "total_size": len(wrapped),
            "sha256": hashlib.sha256(wrapped).hexdigest(),
            "expected_rc": step["expected_rc"],
        }
        if "ram_check" in step:
            entry["ram_check"] = step["ram_check"]
        payload_meta.append(entry)

    repeat_cycles = int(spec.get("repeat_cycles", 1))
    ttl_text = generate_staged_ttl(profile, dir_name, cmd_name, steps, repeat_cycles=repeat_cycles)
    ttl_bytes = ttl_text.replace("\n", "\r\n").encode("ascii")

    out_dir.mkdir(parents=True, exist_ok=True)
    card_files = {
        "DEVELOP.MOD": key,
        profile.model_file: enable,
        "script/": b"",
        f"script/{dir_name}/": b"",
        "script/startup.ttl": ttl_bytes,
    }
    card_files.update({f"script/{dir_name}/{k}": v for k, v in payload_files.items()})

    produced: list[Path] = []
    main_zip = out_dir / f"{pkg_name}.zip"
    write_card(main_zip, card_files)
    produced.append(main_zip)

    off_zip = out_dir / f"{pkg_name}-script-off.zip"
    write_card(off_zip, {"DEVELOP.MOD": key, profile.model_file: b"[SCRIPT_EN_MODE DIS]\r\n"})
    produced.append(off_zip)

    ttl_path = out_dir / "startup.ttl"
    ttl_path.write_bytes(ttl_bytes)
    produced.append(ttl_path)

    for name, data in sorted(payload_files.items()):
        p = out_dir / name
        p.write_bytes(data)
        produced.append(p)

    manifest = {
        "package_name": pkg_name,
        "dir_name": dir_name,
        "cmd_name": cmd_name,
        "repeat_cycles": repeat_cycles,
        "firmware": profile.firmware,
        "model_file": profile.model_file,
        "entry_isa": {
            "launcher": profile.launcher_isa,
            "payload": profile.payload_isa,
        },
        "return_protocol": profile.return_protocol,
        "allocation_ownership": profile.allocation_ownership,
        "cleanup_contract": (
            f"revoke temp command ({profile.expected_cmd_count + 1} -> {profile.expected_cmd_count}), "
            f"restore {profile.staging_span} B staging span, verify byte-for-byte against BACKUP.BIN"
        ),
        "reference_inputs": {
            "DEVELOP.MOD": profile.key_sha256,
            "K3STAGE.BIN": profile.ref_stage_sha256,
        },
        "derived_launcher": {
            "patch_offset": f"+0x{STAGE_PATCH_OFFSET:02X}",
            "orig_bytes": STAGE_PATCH_ORIG.hex(),
            "new_bytes": STAGE_PATCH_NEW.hex(),
            "sha256": hashlib.sha256(derived_stage).hexdigest(),
        },
        "payloads": payload_meta,
        "archives": {
            main_zip.name: hashlib.sha256(main_zip.read_bytes()).hexdigest(),
            off_zip.name: hashlib.sha256(off_zip.read_bytes()).hexdigest(),
        },
    }
    manifest_path = out_dir / "build-manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    produced.append(manifest_path)

    sums = "".join(
        f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n"
        for p in sorted(produced, key=lambda item: item.name)
    )
    (out_dir / "SHA256SUMS").write_text(sums, encoding="ascii")
    return manifest
