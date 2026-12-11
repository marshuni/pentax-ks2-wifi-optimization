#!/usr/bin/env python3
"""Offline end-to-end verification for K-S2 1.20 Track 2 Port 8080 HTTP Server.

Executes the actual derived STAGE.BIN, clang-18-compiled FAST8080.BIN, and startup.ttl
in an instruction-accurate ARMv7/Thumb-2 CPU emulator with simulated Treck sockets and
camera filesystem vtable.
"""

from __future__ import annotations

import struct
import subprocess
import sys
from pathlib import Path

PATCH_DIR = Path(__file__).resolve().parent
REPO_ROOT = PATCH_DIR.parent.parent
ARTIFACTS_DIR = PATCH_DIR / "local" / "artifacts" / "track2-fast8080"

sys.path.insert(0, str(REPO_ROOT / "patches" / "ks2-ram-patch"))
import verify_offline as rp  # noqa: E402
import importlib.util

_spec = importlib.util.spec_from_file_location(
    "hacc_verify", REPO_ROOT / "patches" / "ks2-http-accel" / "verify_offline.py"
)
_hacc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_hacc)

ADDR_WIFI_READY = 0x40D0B7E8
ADDR_FS_OBJ_PTR = 0x40D226E4
ADDR_SOCK_TABLE_PTR = 0x40DBA484

FN_DLY_TSK = 0x403D806C
FN_SOCKET = 0x40894CBC
FN_BIND = 0x40894CC0
FN_LISTEN = 0x40894DF8
FN_ACCEPT = 0x40894D08
FN_SEND = 0x40894D0C
FN_RECV = 0x40894D48
FN_SETSOCKOPT = 0x40894DC8
FN_CLOSESOCKET = 0x40894DC4

FS_VT_OPEN = 0x40F00010
FS_VT_CLOSE = 0x40F00014
FS_VT_READ = 0x40F00018
FS_VT_SIZE = 0x40F0001C


class FullArmV7Emulator(_hacc.ExtendedArmThumbEmulator):
    """Adds remaining ARMv7-A instructions emitted by clang-18 -Os."""

    def _step_arm(self) -> None:
        pc = self.r[15]
        ins = self.mem.read_u32(pc)
        next_pc = pc + 4
        if ins in (0xF57FF04F, 0xF57FF05B, 0xF57FF06F):
            self.r[15] = next_pc
            return
        cond = (ins >> 28) & 0xF
        if not self.cond_passed(cond):
            self.r[15] = next_pc
            return
        # CLZ Rd, Rm
        if (ins & 0x0FFF0FF0) == 0x016F0F10:
            rd = (ins >> 12) & 0xF
            rm = ins & 0xF
            val = self.r[rm]
            self.r[rd] = 32 if val == 0 else (32 - val.bit_length())
            self.r[15] = next_pc
            return
        # MOVT Rd, #imm16
        if (ins & 0x0FF00000) == 0x03400000:
            imm4 = (ins >> 16) & 0xF
            rd = (ins >> 12) & 0xF
            imm12 = ins & 0xFFF
            top = (imm4 << 12) | imm12
            self.r[rd] = (self.r[rd] & 0xFFFF) | (top << 16)
            self.r[15] = next_pc
            return
        # UXTB / UXTH
        if (ins & 0x0FFF00F0) == 0x06EF0070:  # UXTB Rd, Rm
            rd = (ins >> 12) & 0xF
            rm = ins & 0xF
            rot = ((ins >> 10) & 3) * 8
            self.r[rd] = rp.ror32(self.r[rm], rot) & 0xFF
            self.r[15] = next_pc
            return
        if (ins & 0x0FFF00F0) == 0x06FF0070:  # UXTH Rd, Rm
            rd = (ins >> 12) & 0xF
            rm = ins & 0xF
            rot = ((ins >> 10) & 3) * 8
            self.r[rd] = rp.ror32(self.r[rm], rot) & 0xFFFF
            self.r[15] = next_pc
            return
        # LDR / STR / LDRB / STRB register offset (including STRB)
        if ((ins >> 26) & 3) == 0b01 and ((ins >> 25) & 1) == 1:
            p = (ins >> 24) & 1
            u = (ins >> 23) & 1
            b_bit = (ins >> 22) & 1
            w = (ins >> 21) & 1
            l = (ins >> 20) & 1
            rn = (ins >> 16) & 0xF
            rt = (ins >> 12) & 0xF
            shift_imm = (ins >> 7) & 0x1F
            shift_type = (ins >> 5) & 3
            rm = ins & 0xF
            assert shift_type == 0, f"unsupported shift_type {shift_type}"
            off_val = rp.u32(self.r[rm] << shift_imm)
            base = self.r[rn]
            offset_addr = rp.u32(base + off_val) if u else rp.u32(base - off_val)
            addr = offset_addr if p else base
            if l:
                self.r[rt] = self.mem.read_u8(addr) if b_bit else self.mem.read_u32(addr)
            else:
                if b_bit:
                    self.mem.write_bytes(addr, bytes((self.r[rt] & 0xFF,)))
                else:
                    self.mem.write_u32(addr, self.r[rt])
            if (not p) or w:
                self.r[rn] = offset_addr
            self.r[15] = next_pc
            return
        # LDR / STR / LDRB / STRB immediate (including pre/post-indexed writeback!)
        if ((ins >> 26) & 3) == 0b01 and ((ins >> 25) & 1) == 0:
            p = (ins >> 24) & 1
            u = (ins >> 23) & 1
            b_bit = (ins >> 22) & 1
            w = (ins >> 21) & 1
            l = (ins >> 20) & 1
            rn = (ins >> 16) & 0xF
            rt = (ins >> 12) & 0xF
            imm12 = ins & 0xFFF
            base = (pc + 8) if rn == 15 else self.r[rn]
            offset_addr = rp.u32(base + imm12) if u else rp.u32(base - imm12)
            addr = offset_addr if p else base
            if l:
                self.r[rt] = self.mem.read_u8(addr) if b_bit else self.mem.read_u32(addr)
            else:
                if b_bit:
                    self.mem.write_bytes(addr, bytes((self.r[rt] & 0xFF,)))
                else:
                    self.mem.write_u32(addr, self.r[rt])
            if (not p) or w:
                self.r[rn] = offset_addr
            self.r[15] = next_pc
            return
        # Data processing extra ops: AND (0), EOR (1), RSB (3), CMN (11), MVN (15)
        if ((ins >> 26) & 3) == 0b00 and not ((ins & 0x0E000090) == 0x00000090):
            i_bit = (ins >> 25) & 1
            op = (ins >> 21) & 0xF
            s = (ins >> 20) & 1
            rn = (ins >> 16) & 0xF
            rd = (ins >> 12) & 0xF
            if op in (0x0, 0x1, 0x3, 0xB, 0xF):
                if i_bit:
                    rot = ((ins >> 8) & 0xF) * 2
                    op2 = rp.ror32(ins & 0xFF, rot)
                else:
                    rm = ins & 0xF
                    shift_imm = (ins >> 7) & 0x1F
                    shift_type = (ins >> 5) & 3
                    val = self.r[rm]
                    if shift_type == 0:
                        op2 = rp.u32(val << shift_imm)
                    elif shift_type == 1:
                        op2 = 0 if shift_imm == 0 else (val >> shift_imm)
                    elif shift_type == 2:
                        op2 = rp.u32(rp.s32(val) >> (31 if shift_imm == 0 else shift_imm))
                    else:
                        op2 = rp.ror32(val, shift_imm)
                rn_val = (pc + 8) if rn == 15 else self.r[rn]
                if op == 0x0:  # AND
                    res = rp.u32(rn_val & op2)
                    self.r[rd] = res
                    if s:
                        self.set_nz(res)
                elif op == 0x1:  # EOR
                    res = rp.u32(rn_val ^ op2)
                    self.r[rd] = res
                    if s:
                        self.set_nz(res)
                elif op == 0x3:  # RSB
                    self.r[rd] = self.add_with_carry(~rn_val, op2, 1, bool(s))
                elif op == 0xB:  # CMN
                    self.add_with_carry(rn_val, op2, 0, True)
                elif op == 0xF:  # MVN
                    res = rp.u32(~op2)
                    self.r[rd] = res
                    if s:
                        self.set_nz(res)
                self.r[15] = next_pc
                return
        super()._step_arm()


class SimulatedFast8080KS2(rp.SimulatedKS2):
    def __init__(self, card_files: dict[str, bytes], dcim_files: dict[str, bytes], requests: list[bytes]) -> None:
        super().__init__(card_files)
        self.dcim_files = dcim_files
        self.pending_requests = list(requests)
        self.responses: list[bytes] = []
        self.current_resp = bytearray()
        self.open_files: dict[int, tuple[bytes, int]] = {}
        self.next_fhandle = 10
        self.closed_sockets: list[int] = []
        self.bound_port = None
        self.sock_table_addr = 0x40DBB400
        self.listen_sock_addr = 0x40DBC000
        self.child_sock_addr = 0x40DBC800

        # Wi-Fi ready = 1
        self.mem.write_u32(0x40D0B7E4, 0x40DBB000)
        self.mem.write_u32(ADDR_WIFI_READY, 1)

        # Socket table
        self.mem.write_u32(ADDR_SOCK_TABLE_PTR, self.sock_table_addr)

        # Fake FS object and vtable
        fs_obj = 0x40D23000
        fs_vt = 0x40D23100
        self.mem.write_u32(ADDR_FS_OBJ_PTR, fs_obj)
        self.mem.write_u32(fs_obj, fs_vt)
        self.mem.write_u32(fs_vt + 20, FS_VT_OPEN)
        self.mem.write_u32(fs_vt + 24, FS_VT_CLOSE)
        self.mem.write_u32(fs_vt + 28, FS_VT_READ)
        self.mem.write_u32(fs_vt + 40, FS_VT_SIZE)

        self.idle_polls = 0

    def _make_hooks(self) -> dict[int, callable]:
        hooks = super()._make_hooks()

        def h_socket(cpu: FullArmV7Emulator) -> None:
            assert cpu.r[0] == 2 and cpu.r[1] == 1
            fd = 5
            self.mem.write_u32(self.sock_table_addr + fd * 4, self.listen_sock_addr)
            self.mem.write_u16(self.listen_sock_addr + 0x30, 0x2003)
            cpu.r[0] = fd

        def h_setsockopt(cpu: FullArmV7Emulator) -> None:
            cpu.r[0] = 0

        def h_bind(cpu: FullArmV7Emulator) -> None:
            sa = cpu.mem.read_bytes(cpu.r[1], 16)
            self.bound_port = struct.unpack_from("!H", sa, 2)[0]
            cpu.r[0] = 0

        def h_listen(cpu: FullArmV7Emulator) -> None:
            cpu.r[0] = 0

        def h_accept(cpu: FullArmV7Emulator) -> None:
            if not self.pending_requests:
                cpu.r[0] = rp.u32(-2)
                return
            cfd = 6
            self.mem.write_u32(self.sock_table_addr + cfd * 4, self.child_sock_addr)
            self.mem.write_u16(self.child_sock_addr + 0x30, 0x2083)  # inherited O_NONBLOCK
            self.mem.write_u32(self.child_sock_addr + 0x58, 13032)   # handshake-rounded 12 KiB -> 9*1448
            self.mem.write_u32(self.child_sock_addr + 0x5C, 2048)
            self.mem.write_u32(self.child_sock_addr + 0x120, 120)
            self.current_resp = bytearray()
            cpu.r[0] = cfd

        def h_recv(cpu: FullArmV7Emulator) -> None:
            req = self.pending_requests.pop(0)
            cpu.mem.write_bytes(cpu.r[1], req[: cpu.r[2]])
            cpu.r[0] = min(len(req), cpu.r[2])

        def h_send(cpu: FullArmV7Emulator) -> None:
            # Verify child socket is blocking, preserves MSS-rounded +0x58 (13032), and slices <= 12288!
            assert (self.mem.read_u16(self.child_sock_addr + 0x30) & 0x80) == 0
            assert self.mem.read_u32(self.child_sock_addr + 0x58) == 13032
            assert self.mem.read_u32(self.child_sock_addr + 0x120) == 120
            assert cpu.r[2] <= 12288, f"send slice too large: {cpu.r[2]}"
            chunk_len = cpu.r[2]
            self.current_resp.extend(cpu.mem.read_bytes(cpu.r[1], chunk_len))
            cpu.r[0] = chunk_len

        def h_close_sock(cpu: FullArmV7Emulator) -> None:
            fd = cpu.r[0]
            self.closed_sockets.append(fd)
            if fd == 6:
                self.responses.append(bytes(self.current_resp))
            cpu.r[0] = 0

        def h_dly(cpu: FullArmV7Emulator) -> None:
            self.idle_polls += 1
            if self.idle_polls >= 2:
                # Simulate user turning off Wi-Fi so server exits cleanly!
                self.mem.write_u32(ADDR_WIFI_READY, 0)
            cpu.r[0] = 0

        def h_fs_open(cpu: FullArmV7Emulator) -> None:
            path = cpu.mem.read_cstr(cpu.r[1])
            if path not in self.dcim_files:
                cpu.r[0] = 0
                return
            fh = self.next_fhandle
            self.next_fhandle += 1
            self.open_files[fh] = (self.dcim_files[path], 0)
            cpu.mem.write_u32(cpu.r[3], fh)
            cpu.r[0] = 1

        def h_fs_size(cpu: FullArmV7Emulator) -> None:
            data, _ = self.open_files[cpu.r[1]]
            cpu.mem.write_u32(cpu.r[2], len(data))
            cpu.r[0] = 1

        def h_fs_read(cpu: FullArmV7Emulator) -> None:
            fh = cpu.r[1]
            dst = cpu.r[2]
            n = cpu.r[3]
            data, pos = self.open_files[fh]
            chunk = data[pos : pos + n]
            cpu.mem.write_bytes(dst, chunk)
            self.open_files[fh] = (data, pos + len(chunk))
            cpu.r[0] = 1

        def h_fs_close(cpu: FullArmV7Emulator) -> None:
            self.open_files.pop(cpu.r[1], None)
            cpu.r[0] = 1

        hooks.update({
            FN_SOCKET: h_socket,
            FN_SETSOCKOPT: h_setsockopt,
            FN_BIND: h_bind,
            FN_LISTEN: h_listen,
            FN_ACCEPT: h_accept,
            FN_RECV: h_recv,
            FN_SEND: h_send,
            FN_CLOSESOCKET: h_close_sock,
            FN_DLY_TSK: h_dly,
            FS_VT_OPEN: h_fs_open,
            FS_VT_SIZE: h_fs_size,
            FS_VT_READ: h_fs_read,
            FS_VT_CLOSE: h_fs_close,
        })
        return hooks

    def exec_stage_at(self, stage_ptr: int, cmd_name: str, arg_path: str) -> int:
        arg_base = 0x41200000
        s0 = arg_base + 0x20
        s1 = arg_base + 0x60
        self.mem.write_bytes(s0, cmd_name.encode("ascii") + b"\x00")
        self.mem.write_bytes(s1, arg_path.encode("ascii") + b"\x00")
        self.mem.write_u32(arg_base, s0)
        self.mem.write_u32(arg_base + 4, s1)
        cpu = FullArmV7Emulator(self.mem, self._make_hooks())
        return rp.s32(cpu.call(stage_ptr, (2, arg_base), max_steps=2000000))


def main() -> None:
    zip_path = ARTIFACTS_DIR / "ks2-v120-http-fast8080.zip"
    assert zip_path.exists(), f"missing archive: {zip_path}"
    subprocess.run(["sha256sum", "-c", "SHA256SUMS"], cwd=ARTIFACTS_DIR, check=True, capture_output=True)

    cf = rp.load_zip_files(zip_path)
    ttl = cf["script/startup.ttl"].decode("ascii")

    # 150,000-byte fake DNG (spans 3 x 64 KiB reads: 65536 + 65536 + 18928)
    fake_dng = bytes(((i * 131 + 17) & 0xFF) for i in range(150000))
    dcim = {r"C:\DCIM\100_1206\IMGP9496.DNG": fake_dng}
    requests = [
        b"GET /v1/photos/100_1206/IMGP9496.DNG HTTP/1.1\r\nHost: 192.168.0.1:8080\r\n\r\n",
        b"GET /v1/photos/../../secret.txt HTTP/1.1\r\nHost: 192.168.0.1:8080\r\n\r\n",
        b"GET /v1/photos/100_1206/MISSING.DNG HTTP/1.1\r\nHost: 192.168.0.1:8080\r\n\r\n",
    ]

    m = SimulatedFast8080KS2(cf, dcim, requests)
    rp.TTLRunner(m, ttl).run()

    res = m.fs[r"C:\script\KS2F8080\RESULT.TXT"].decode("ascii").strip()
    assert res == "KS2F8080 STATUS=0 PHASE=STOPPED RC=1261600896", f"unexpected RESULT.TXT: {res}"
    assert m.bound_port == 8080, f"expected bind port 8080, got {m.bound_port}"
    assert m.mem.read_u16(rp.CTRL_ADDR + 4) == 243, "temp command must be revoked to 243"
    assert m.alloc_count == 2 and m.free_count == 2 and not m.active_allocs, (
        f"leaked allocs: alloc={m.alloc_count}, free={m.free_count}"
    )
    assert len(m.responses) == 3

    # Verify Response 1: 200 OK + exact 150,000-byte DNG body
    hdr1, body1 = m.responses[0].split(b"\r\n\r\n", 1)
    assert b"HTTP/1.1 200 OK\r\n" in hdr1 + b"\r\n"
    assert b"Content-Length: 150000\r\n" in hdr1 + b"\r\n"
    assert body1 == fake_dng, f"body mismatch: got {len(body1)} bytes"

    # Verify Response 2 (path traversal) & Response 3 (missing file): 404 Not Found
    assert m.responses[1].startswith(b"HTTP/1.1 404 Not Found\r\n")
    assert m.responses[2].startswith(b"HTTP/1.1 404 Not Found\r\n")
    assert not m.open_files, "file handle leaked!"
    assert 5 in m.closed_sockets and m.closed_sockets.count(6) == 3

    print("[PASS] Track 2 port 8080 bind, 150 KB multi-chunk DNG streaming, 404 guards, and clean Wi-Fi-off exit")
    print("ALL TRACK 2 OFFLINE VERIFICATION CHECKS PASSED.")


if __name__ == "__main__":
    main()
