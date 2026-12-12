#!/usr/bin/env python3
"""End-to-end offline verification for K-S2 1.20 Wi-Fi Turbo v1.0 (Dual-Route Release).

Executes the actual unmodified K3STAGE.BIN, clang-18-compiled WIFITURB.BIN, and
startup.ttl in an instruction-accurate ARMv7/Thumb-2 emulator across:
  - Full startup.ttl boot preflight & temp file cleanup
  - Immediate temporary command revocation (244 -> 243)
  - Silent Wi-Fi OFF standby (dly_tsk(50), zero SD writes)
  - Cycle 1 Wi-Fi ON:
      * Track 1 (Port 80): listen_sock tuning, listener_cb -> port-80 child write_cb
        (ignoring port-8080 sockets), dynamic O_NONBLOCK toggle for >16 KiB vs <=16 KiB
      * Track 2 (Port 8080): GET /, GET /v1/photos/... (150 KiB multi-chunk streaming
        with blocking send & <=12 KiB slices), GET /v1/photos/../../... (404),
        idle client 5s timeout, GET /status live counters
  - Cycle 1 Wi-Fi OFF: closes 8080 socket, frees 128 KiB DRAM (zero leaks), clears listen_sock
  - Cycle 2 Wi-Fi ON: re-arms brand-new port-80 listen_sock + re-opens port 8080 & serves file
  - Cycle 2 Wi-Fi OFF: clean teardown again
  - Negative tests: wrong firmware fingerprint abort; fs_obj==NULL frees 16 KiB allocation
"""

from __future__ import annotations

import argparse
import hashlib
import json
import struct
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import offline_simulator as rp
from build_release import DAILY_ARCHIVE, DEFAULT_REFERENCE, PATCH_DIR

ADDR_HTTP_HOST_PTR = 0x40D0B7E4
ADDR_WIFI_READY = 0x40D0B7E8
ADDR_TICK_LEN = 0x40D0DBC0
ADDR_CMD_COUNT = 0x40D226DC
ADDR_FS_OBJ_PTR = 0x40D226E4
ADDR_HTTP_SESS_SLOTS = 0x40D53D34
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


class StopSimulation(Exception):
    """Raised by the test harness once all multi-cycle assertions have completed."""


class DualRouteArmV7Emulator(rp.FullArmV7Emulator):
    """Extends FullArmV7Emulator with PC-relative register-offset LDR support."""

    def _step_arm(self) -> None:
        pc = self.r[15]
        ins = self.mem.read_u32(pc)
        cond = (ins >> 28) & 0xF
        if cond != 0xF and self.cond_passed(cond):
            # Register-offset LDRH / STRH (bits[27:25]=000, bit22=0, bits[7:4]=1011)
            if (ins & 0x0E4000F0) == 0x000000B0:
                p = (ins >> 24) & 1
                u = (ins >> 23) & 1
                w = (ins >> 21) & 1
                l = (ins >> 20) & 1
                rn = (ins >> 16) & 0xF
                rt = (ins >> 12) & 0xF
                rm = ins & 0xF
                base = (pc + 8) if rn == 15 else self.r[rn]
                off_val = self.r[rm]
                offset_addr = rp.u32(base + off_val) if u else rp.u32(base - off_val)
                addr = offset_addr if p else base
                if l:
                    self.r[rt] = self.mem.read_u16(addr)
                else:
                    self.mem.write_u16(addr, self.r[rt] & 0xFFFF)
                if (not p) or w:
                    self.r[rn] = offset_addr
                self.r[15] = pc + 4
                return
            # Shifted-register CMP (op == 0xA, S == 1, I == 0)
            if ((ins >> 25) & 0x7) == 0b000 and ((ins >> 20) & 0x1F) == 0x15 and not ((ins & 0x0E000090) == 0x00000090):
                rn = (ins >> 16) & 0xF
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
                self.add_with_carry(rn_val, ~op2, 1, True)
                self.r[15] = pc + 4
                return
            # Register-offset LDR/STR with rn == 15 (pc + 8)
            if ((ins >> 26) & 3) == 0b01 and ((ins >> 25) & 1) == 1:
                rn = (ins >> 16) & 0xF
                if rn == 15:
                    p = (ins >> 24) & 1
                    u = (ins >> 23) & 1
                    b_bit = (ins >> 22) & 1
                    l = (ins >> 20) & 1
                    rt = (ins >> 12) & 0xF
                    shift_imm = (ins >> 7) & 0x1F
                    shift_type = (ins >> 5) & 3
                    rm = ins & 0xF
                    assert shift_type == 0 and p == 1 and l == 1
                    off_val = rp.u32(self.r[rm] << shift_imm)
                    base = pc + 8
                    addr = rp.u32(base + off_val) if u else rp.u32(base - off_val)
                    self.r[rt] = self.mem.read_u8(addr) if b_bit else self.mem.read_u32(addr)
                    self.r[15] = pc + 4
                    return
        super()._step_arm()


class SimulatedDualRouteKS2(rp.SimulatedKS2):
    def __init__(
        self,
        card_files: dict[str, bytes],
        dcim_files: dict[str, bytes],
        cycle_requests: list[list[bytes | None]],
    ) -> None:
        super().__init__(card_files)
        self.dcim_files = dcim_files
        self.cycle_requests = [list(reqs) for reqs in cycle_requests]
        self.current_cycle = 0
        self.phase = "STANDBY_1"  # STANDBY_1 -> WIFI_ON_1 -> WIFI_OFF_1 -> WIFI_ON_2 -> WIFI_OFF_2
        self.standby_sleeps = 0
        self.responses: list[bytes] = []
        self.current_resp = bytearray()
        self.current_req: bytes | None = None
        self.open_files: dict[int, tuple[bytes, int]] = {}
        self.next_fhandle = 10
        self.closed_sockets: list[int] = []
        self.bound_ports: list[int] = []
        self.max_send_slice = 0
        self.send_was_blocking: list[bool] = []
        self.track1_verified_cycles: list[int] = []

        self.sock_table_addr = 0x40DBB400
        self.host_addr = 0x40DBB000
        # Use distinct port-80 listen_sock addresses for Cycle 1 and Cycle 2
        self.p80_listen_addrs = [0x40DBBC00, 0x40DBBE00]
        self.p80_child_addr = 0x40DBBF00
        self.p8080_listen_addr = 0x40DBC000
        self.p8080_child_addr = 0x40DBC800
        self.http_sess_addr = 0x40D60000

        # Start with Wi-Fi OFF to verify silent standby
        self.mem.write_u32(ADDR_HTTP_HOST_PTR, 0)
        self.mem.write_u32(ADDR_WIFI_READY, 0)
        self.mem.write_u32(ADDR_TICK_LEN, 10)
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
        self.active_cpu: DualRouteArmV7Emulator | None = None

    def _setup_port80_listener(self, cycle_idx: int) -> None:
        lsock = self.p80_listen_addrs[cycle_idx]
        lfd = 3 + cycle_idx
        self.mem.write_u32(ADDR_HTTP_HOST_PTR, self.host_addr)
        self.mem.write_u32(self.host_addr + 100, lfd)
        self.mem.write_u32(self.sock_table_addr + lfd * 4, lsock)
        self.mem.write_u32(lsock + 0xB8, lfd)
        self.mem.write_u16(lsock + 0x36, 0x5000)  # port 80
        self.mem.write_u32(lsock + 0x58, 8192)
        self.mem.write_u32(lsock + 0x5C, 2048)
        self.mem.write_u32(lsock + 0x120, 1000)   # stock rtoMin = 1000 ms
        self.mem.write_u32(lsock + 0x88, 0)
        self.mem.write_u16(lsock + 0xC8, 0)
        # Clear any old port-80 child socket slot (fd=7)
        self.mem.write_u32(self.sock_table_addr + 7 * 4, 0)
        self.mem.write_u32(ADDR_WIFI_READY, 1)

    def _exercise_port80_callbacks(self, cycle_idx: int) -> None:
        """Invoke the installed Treck port-80 listener_cb and write_cb directly in the emulator."""
        lsock = self.p80_listen_addrs[cycle_idx]
        lfd = 3 + cycle_idx

        # 1. Verify listen_sock tuning and TM_CB_ACCEPT registration
        assert self.mem.read_u32(lsock + 0x58) == 16384, "port 80 SO_SNDBUF not tuned"
        assert self.mem.read_u32(lsock + 0x5C) == 2048, "port 80 SO_SNDLOWAT not tuned"
        assert self.mem.read_u32(lsock + 0x120) == 120, "port 80 rtoMin not tuned to 120 ms"
        cb_mask = self.mem.read_u16(lsock + 0xC8)
        assert (cb_mask & 0x0002) != 0, "TM_CB_ACCEPT not set on port-80 listen_sock"
        listener_cb_addr = self.mem.read_u32(lsock + 0x88)
        assert listener_cb_addr != 0, "listener_cb address is 0"

        # 2. Place a newly accepted port-80 child socket at fd=7
        child_fd = 7
        csock = self.p80_child_addr
        self.mem.write_u32(self.sock_table_addr + child_fd * 4, csock)
        self.mem.write_u16(csock + 0x36, 0x5000)  # port 80
        self.mem.write_u16(csock + 0x30, 0x2083)  # O_NONBLOCK initially set
        self.mem.write_u32(csock + 0x88, 0)
        self.mem.write_u16(csock + 0xC8, 0)

        # Confirm port-8080 listener has no callback before listener_cb runs
        assert self.mem.read_u16(self.p8080_listen_addr + 0xC8) == 0

        # Run listener_cb(lfd, 0x0002) using a temporary CPU sharing the same memory
        cb_cpu = DualRouteArmV7Emulator(self.mem, self._make_hooks())
        cb_cpu.call(listener_cb_addr, (lfd, 0x0002))

        # Verify write_cb attached to port-80 child ONLY (and NOT to port-8080 listener!)
        write_cb_addr = self.mem.read_u32(csock + 0x88)
        assert write_cb_addr != 0, "write_cb not attached to port-80 child"
        assert self.mem.read_u16(csock + 0xC8) == 0x0300, "SEND_READY|SEND_COMPL not set"
        assert self.mem.read_u16(self.p8080_listen_addr + 0xC8) == 0, "port-8080 listener was wrongly hooked!"

        # 3. Simulate active HTTP session streaming 256 KiB chunk -> write_cb must clear O_NONBLOCK
        self.mem.write_bytes(ADDR_HTTP_SESS_SLOTS, bytes(64))
        self.mem.write_bytes(ADDR_HTTP_SESS_SLOTS, bytes([1]))  # slot 0 active
        self.mem.write_u32(ADDR_HTTP_SESS_SLOTS + 12, self.http_sess_addr)
        self.mem.write_u16(self.http_sess_addr + 0x5308, child_fd)
        self.mem.write_u32(self.http_sess_addr + 0x4EFC, 262144)  # remaining > 16384

        cb_cpu.call(write_cb_addr, (child_fd, 0x0100))
        assert (self.mem.read_u16(csock + 0x30) & 0x0080) == 0, "O_NONBLOCK not cleared for >16 KiB chunk"

        # 4. Simulate tail chunk (remaining = 8192 <= 16384) -> write_cb must restore O_NONBLOCK
        self.mem.write_u32(self.http_sess_addr + 0x4EFC, 8192)
        cb_cpu.call(write_cb_addr, (child_fd, 0x0100))
        assert (self.mem.read_u16(csock + 0x30) & 0x0080) == 0x0080, "O_NONBLOCK not restored for <=16 KiB tail"

        self.track1_verified_cycles.append(cycle_idx)

    def _make_hooks(self) -> dict[int, callable]:
        hooks = super()._make_hooks()

        def h_socket(cpu: DualRouteArmV7Emulator) -> None:
            assert cpu.r[0] == 2 and cpu.r[1] == 1
            fd = 5
            self.mem.write_u32(self.sock_table_addr + fd * 4, self.p8080_listen_addr)
            self.mem.write_u16(self.p8080_listen_addr + 0x30, 0x2003)
            self.mem.write_u16(self.p8080_listen_addr + 0x36, 0x901F)  # port 8080
            self.mem.write_u32(self.p8080_listen_addr + 0x120, 1000)
            self.mem.write_u16(self.p8080_listen_addr + 0xC8, 0)
            cpu.r[0] = fd

        def h_setsockopt(cpu: DualRouteArmV7Emulator) -> None:
            cpu.r[0] = 0

        def h_bind(cpu: DualRouteArmV7Emulator) -> None:
            sa = cpu.mem.read_bytes(cpu.r[1], 16)
            port = struct.unpack_from("!H", sa, 2)[0]
            self.bound_ports.append(port)
            cpu.r[0] = 0

        def h_listen(cpu: DualRouteArmV7Emulator) -> None:
            # Right when port 8080 starts listening, verify Track 1 callbacks on this cycle!
            if self.current_cycle not in self.track1_verified_cycles:
                self._exercise_port80_callbacks(self.current_cycle)
            cpu.r[0] = 0

        def h_accept(cpu: DualRouteArmV7Emulator) -> None:
            reqs = self.cycle_requests[self.current_cycle]
            if not reqs:
                cpu.r[0] = rp.u32(-2)
                return
            self.current_req = reqs.pop(0)
            cfd = 6
            self.mem.write_u32(self.sock_table_addr + cfd * 4, self.p8080_child_addr)
            self.mem.write_u16(self.p8080_child_addr + 0x30, 0x2083)  # inherited O_NONBLOCK
            self.mem.write_u16(self.p8080_child_addr + 0x36, 0x901F)  # port 8080
            self.mem.write_u32(self.p8080_child_addr + 0x58, 13032)   # handshake-rounded 9 MSS
            self.mem.write_u32(self.p8080_child_addr + 0x5C, 2048)
            self.current_resp = bytearray()
            cpu.r[0] = cfd

        def h_recv(cpu: DualRouteArmV7Emulator) -> None:
            if self.current_req is None:
                # Simulate an idle/stalled client returning EWOULDBLOCK (-2)
                cpu.r[0] = rp.u32(-2)
                return
            req = self.current_req
            self.current_req = None
            cpu.mem.write_bytes(cpu.r[1], req)
            cpu.r[0] = len(req)

        def h_send(cpu: DualRouteArmV7Emulator) -> None:
            # Verify child socket is in blocking mode and +0x58 was NOT overwritten
            assert (self.mem.read_u16(self.p8080_child_addr + 0x30) & 0x0080) == 0, "8080 child not blocking!"
            assert self.mem.read_u32(self.p8080_child_addr + 0x58) == 13032, "8080 child +0x58 overwritten!"
            buf_ptr, length = cpu.r[1], cpu.r[2]
            if length > self.max_send_slice:
                self.max_send_slice = length
            self.send_was_blocking.append((self.mem.read_u16(self.p8080_child_addr + 0x30) & 0x0080) == 0)
            data = cpu.mem.read_bytes(buf_ptr, length)
            self.current_resp.extend(data)
            cpu.r[0] = length

        def h_closesocket(cpu: DualRouteArmV7Emulator) -> None:
            fd = cpu.r[0]
            self.closed_sockets.append(fd)
            if fd == 6:
                self.responses.append(bytes(self.current_resp))
            cpu.r[0] = 0

        def h_dly_tsk(cpu: DualRouteArmV7Emulator) -> None:
            ticks = cpu.r[0]
            # Verify cmd_count was revoked immediately on entry
            assert self.mem.read_u16(ADDR_CMD_COUNT) == 243, "cmd_count not revoked to 243!"

            if self.phase == "STANDBY_1":
                assert ticks == 50, f"expected 50-tick silent standby, got {ticks}"
                self.standby_sleeps += 1
                if self.standby_sleeps >= 3:
                    self.phase = "WIFI_ON_1"
                    self.current_cycle = 0
                    self._setup_port80_listener(0)
            elif self.phase == "WIFI_ON_1":
                if not self.cycle_requests[0]:
                    self.idle_polls += 1
                    if self.idle_polls >= 2:
                        self.phase = "WIFI_OFF_1"
                        self.idle_polls = 0
                        self.mem.write_u32(ADDR_WIFI_READY, 0)
            elif self.phase == "WIFI_OFF_1":
                # After teardown, only K3STAGE's 16 KiB resident block should remain allocated
                assert len(self.active_allocs) == 1, f"DRAM leak after Cycle 1 Wi-Fi OFF: {self.active_allocs}"
                self.phase = "WIFI_ON_2"
                self.current_cycle = 1
                self._setup_port80_listener(1)
            elif self.phase == "WIFI_ON_2":
                if not self.cycle_requests[1]:
                    self.idle_polls += 1
                    if self.idle_polls >= 2:
                        self.phase = "WIFI_OFF_2"
                        self.idle_polls = 0
                        self.mem.write_u32(ADDR_WIFI_READY, 0)
            elif self.phase == "WIFI_OFF_2":
                assert len(self.active_allocs) == 1, f"DRAM leak after Cycle 2 Wi-Fi OFF: {self.active_allocs}"
                raise StopSimulation()
            cpu.r[0] = 0

        def h_fs_open(cpu: DualRouteArmV7Emulator) -> None:
            path = cpu.mem.read_cstr(cpu.r[1])
            handle_out = cpu.r[3]
            if path in self.dcim_files:
                h = self.next_fhandle
                self.next_fhandle += 1
                self.open_files[h] = (self.dcim_files[path], 0)
                cpu.mem.write_u32(handle_out, h)
                cpu.r[0] = 1
            else:
                cpu.r[0] = 0

        def h_fs_close(cpu: DualRouteArmV7Emulator) -> None:
            self.open_files.pop(cpu.r[1], None)
            cpu.r[0] = 1

        def h_fs_read(cpu: DualRouteArmV7Emulator) -> None:
            h, dst, length = cpu.r[1], cpu.r[2], cpu.r[3]
            data, pos = self.open_files[h]
            chunk = data[pos : pos + length]
            cpu.mem.write_bytes(dst, chunk)
            self.open_files[h] = (data, pos + len(chunk))
            cpu.r[0] = 1

        def h_fs_size(cpu: DualRouteArmV7Emulator) -> None:
            h, out_ptr = cpu.r[1], cpu.r[2]
            data, _ = self.open_files[h]
            cpu.mem.write_u32(out_ptr, len(data))
            cpu.r[0] = 1

        hooks.update(
            {
                FN_SOCKET: h_socket,
                FN_SETSOCKOPT: h_setsockopt,
                FN_BIND: h_bind,
                FN_LISTEN: h_listen,
                FN_ACCEPT: h_accept,
                FN_RECV: h_recv,
                FN_SEND: h_send,
                FN_CLOSESOCKET: h_closesocket,
                FN_DLY_TSK: h_dly_tsk,
                FS_VT_OPEN: h_fs_open,
                FS_VT_CLOSE: h_fs_close,
                FS_VT_READ: h_fs_read,
                FS_VT_SIZE: h_fs_size,
            }
        )
        return hooks

    def exec_stage_at(self, stage_ptr: int, cmd_name: str, arg_path: str) -> int:
        arg_base = 0x41200000
        s0 = arg_base + 0x20
        s1 = arg_base + 0x60
        self.mem.write_bytes(s0, cmd_name.encode("ascii") + b"\x00")
        self.mem.write_bytes(s1, arg_path.encode("ascii") + b"\x00")
        self.mem.write_u32(arg_base, s0)
        self.mem.write_u32(arg_base + 4, s1)
        cpu = DualRouteArmV7Emulator(self.mem, self._make_hooks())
        self.active_cpu = cpu
        return rp.s32(cpu.call(stage_ptr, (2, arg_base), max_steps=4000000))


def load_release_card(reference: Path) -> dict[str, bytes]:
    with TemporaryDirectory(prefix="ks2-wifi-turbo-verify-") as scratch:
        subprocess.run(
            [
                sys.executable, str(PATCH_DIR / "build_release.py"),
                "--reference", str(reference), "--out", scratch,
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        subprocess.run(
            ["sha256sum", "-c", "SHA256SUMS"], cwd=scratch, check=True,
        )
        return rp.load_zip_files(Path(scratch) / DAILY_ARCHIVE)


def test_full_dual_route_multicycle(card: dict[str, bytes]) -> None:
    dng_data = bytes((i * 37 + 13) & 0xFF for i in range(150_000))  # 150 KiB > 128 KiB buffer
    jpg_data = bytes((i * 19 + 7) & 0xFF for i in range(42_000))

    dcim = {
        r"C:\DCIM\100_1206\TEST.DNG": dng_data,
        r"C:\DCIM\100_1206\TEST2.JPG": jpg_data,
    }
    cycle_requests: list[list[bytes | None]] = [
        # Cycle 1:
        [
            b"GET / HTTP/1.1\r\nHost: 192.168.0.1:8080\r\n\r\n",
            b"GET /v1/photos/100_1206/TEST.DNG?size=full HTTP/1.1\r\nHost: 192.168.0.1:8080\r\n\r\n",
            b"GET /v1/photos/../../etc/passwd HTTP/1.1\r\nHost: 192.168.0.1:8080\r\n\r\n",
            None,  # idle/stalled client -> must time out cleanly without hanging
            b"GET /status HTTP/1.1\r\nHost: 192.168.0.1:8080\r\n\r\n",
        ],
        # Cycle 2 (after Wi-Fi OFF -> ON):
        [
            b"GET /DCIM/100_1206/TEST2.JPG HTTP/1.1\r\nHost: 192.168.0.1:8080\r\n\r\n",
            b"GET /status HTTP/1.1\r\nHost: 192.168.0.1:8080\r\n\r\n",
        ],
    ]

    sim = SimulatedDualRouteKS2(card, dcim, cycle_requests)
    ttl_text = card["script/startup.ttl"].decode("ascii")
    stopped_cleanly = False
    try:
        rp.TTLRunner(sim, ttl_text).run()
    except StopSimulation:
        stopped_cleanly = True

    assert stopped_cleanly, "daemon did not complete both Wi-Fi ON/OFF cycles"

    # 1. Verify boot status & temp .BIN cleanup on SD card
    status_txt = sim.fs[r"C:\script\KS2WIFI\STATUS.TXT"].decode("ascii").strip()
    assert status_txt == "KS2WIFI STATUS=ACTIVE FW=1.20 ROUTES=80+8080", status_txt
    for tmp_name in ("FWCHK.BIN", "SWICHK.BIN", "CTRL.BIN", "STAGECHK.BIN", "PTRCHK.BIN"):
        assert f"C:\\script\\KS2WIFI\\{tmp_name}" not in sim.fs, f"temp file not cleaned: {tmp_name}"

    # 2. Verify silent standby & multi-cycle Track 1 + Track 2 execution
    assert sim.standby_sleeps == 3
    assert sim.track1_verified_cycles == [0, 1], f"Track 1 not armed in both cycles: {sim.track1_verified_cycles}"
    assert sim.bound_ports == [8080, 8080], f"expected 8080 bound twice, got {sim.bound_ports}"
    assert sim.max_send_slice == 12288, f"expected max send slice 12288, got {sim.max_send_slice}"
    assert all(sim.send_was_blocking)

    # 3. Verify all 7 HTTP responses on port 8080
    assert len(sim.responses) == 7, f"expected 7 responses, got {len(sim.responses)}"

    # Resp 0: GET / status JSON
    hdr0, body0 = sim.responses[0].split(b"\r\n\r\n", 1)
    assert b"200 OK" in hdr0 and b"application/json" in hdr0
    j0 = json.loads(body0.decode("ascii"))
    assert j0 == {
        "status": "ok",
        "fw": "K-S2 1.20",
        "routes": "80+8080",
        "sessions": 1,
        "p80_armed": 1,
        "p80_blk_on": 1,
        "p8080_files": 0,
    }, j0

    # Resp 1: 150 KiB DNG exact match
    hdr1, body1 = sim.responses[1].split(b"\r\n\r\n", 1)
    assert b"200 OK" in hdr1 and b"Content-Length: 150000" in hdr1
    assert hashlib.sha256(body1).hexdigest() == hashlib.sha256(dng_data).hexdigest()

    # Resp 2: Path traversal rejected with 404
    assert sim.responses[2].startswith(b"HTTP/1.1 404 Not Found")

    # Resp 3: Idle client timed out cleanly with empty response
    assert sim.responses[3] == b""

    # Resp 4: GET /status after 1 file served
    _, body4 = sim.responses[4].split(b"\r\n\r\n", 1)
    j4 = json.loads(body4.decode("ascii"))
    assert j4["p8080_files"] == 1 and j4["sessions"] == 1, j4

    # Resp 5: Cycle 2 JPG exact match
    hdr5, body5 = sim.responses[5].split(b"\r\n\r\n", 1)
    assert b"200 OK" in hdr5 and b"Content-Length: 42000" in hdr5
    assert hashlib.sha256(body5).hexdigest() == hashlib.sha256(jpg_data).hexdigest()

    # Resp 6: Cycle 2 GET /status shows sessions=2, p80_blk_on=2, p8080_files=2
    _, body6 = sim.responses[6].split(b"\r\n\r\n", 1)
    j6 = json.loads(body6.decode("ascii"))
    assert j6 == {
        "status": "ok",
        "fw": "K-S2 1.20",
        "routes": "80+8080",
        "sessions": 2,
        "p80_armed": 1,
        "p80_blk_on": 2,
        "p8080_files": 2,
    }, j6

    # 4. Verify zero open file handles and zero leaked DRAM after Cycle 2 Wi-Fi OFF
    assert not sim.open_files
    assert sim.closed_sockets.count(5) == 2  # listener closed twice
    assert len(sim.active_allocs) == 1       # only K3STAGE's 16 KiB resident payload remains


def test_wrong_firmware_aborts_safely(card: dict[str, bytes]) -> None:
    sim = SimulatedDualRouteKS2(card, {}, [[]])
    # Corrupt K-S2 1.20 firmware fingerprint
    sim.mem.write_u32(0x405E057C, 0xDEADBEEF)
    rp.TTLRunner(sim, card["script/startup.ttl"].decode("ascii")).run()
    status_txt = sim.fs[r"C:\script\KS2WIFI\STATUS.TXT"].decode("ascii").strip()
    assert status_txt == "KS2WIFI STATUS=ERR CODE=10 PHASE=BOOT RC=-1", status_txt
    assert sim.mem.read_u16(ADDR_CMD_COUNT) == 243
    assert len(sim.active_allocs) == 0


def test_fs_null_frees_allocation(card: dict[str, bytes]) -> None:
    sim = SimulatedDualRouteKS2(card, {}, [[]])
    sim.mem.write_u32(ADDR_FS_OBJ_PTR, 0)
    rp.TTLRunner(sim, card["script/startup.ttl"].decode("ascii")).run()
    status_txt = sim.fs[r"C:\script\KS2WIFI\STATUS.TXT"].decode("ascii").strip()
    # Unmodified K3STAGE.BIN folds non-resident scalar return (0) to 236 and frees 16 KiB alloc
    assert status_txt == "KS2WIFI STATUS=ERR CODE=40 PHASE=EXITED RC=236", status_txt
    assert sim.mem.read_u16(ADDR_CMD_COUNT) == 243
    assert len(sim.active_allocs) == 0, f"K3STAGE.BIN did not free 16 KiB alloc on rc=0: {sim.active_allocs}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path, default=DEFAULT_REFERENCE)
    args = parser.parse_args()
    card = load_release_card(args.reference)
    assert {name for name in card if not name.endswith("/")} == {
        "script/startup.ttl",
        "script/KS2WIFI/STAGE.BIN",
        "script/KS2WIFI/REG.TXT",
        "script/KS2WIFI/WIFITURB.BIN",
    }
    test_full_dual_route_multicycle(card)
    test_wrong_firmware_aborts_safely(card)
    test_fs_null_frees_allocation(card)
    print("OK: K-S2 1.20 Wi-Fi Turbo v1.0 dual-route end-to-end offline verification passed!")


if __name__ == "__main__":
    main()
