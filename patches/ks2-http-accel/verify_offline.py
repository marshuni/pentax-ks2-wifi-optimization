#!/usr/bin/env python3
"""Offline verification for K-S2 1.20 Track 1 Resident HTTP Accelerator.

Executes the actual unmodified reference K3STAGE.BIN, assembled HACC.BIN, and startup.ttl,
then invokes the installed resident listener_cb and write_cb directly in the ARMv7 emulator.
"""

from __future__ import annotations

import struct
import subprocess
import sys
from pathlib import Path

PATCH_DIR = Path(__file__).resolve().parent
REPO_ROOT = PATCH_DIR.parent.parent
ARTIFACTS_DIR = PATCH_DIR / "local" / "artifacts" / "track1-ack-rtomin"

sys.path.insert(0, str(REPO_ROOT / "patches" / "ks2-ram-patch"))
import verify_offline as rp  # noqa: E402

HOST_PTR_ADDR = 0x40D0B7E4
SOCK_TABLE_PTR_ADDR = 0x40DBA484
TICK_LEN_ADDR = 0x40D0DBC0
HTTP_SLOTS_ADDR = 0x40D53D34
FN_QUEUE2_EMPTY = 0x4088E534
FN_QUEUE_SEND = 0x4038935C


class ExtendedArmThumbEmulator(rp.ArmThumbEmulator):
    """Extends ArmThumbEmulator with the extra ARMv7 instructions used in http_accel.s."""

    def _step_arm(self) -> None:
        pc = self.r[15]
        ins = self.mem.read_u32(pc)
        next_pc = pc + 4
        if ins in (0xF57FF04F, 0xF57FF05B, 0xF57FF06F):  # DSB SY / DMB ISH / ISB SY
            self.r[15] = next_pc
            return
        cond = (ins >> 28) & 0xF
        if not self.cond_passed(cond):
            self.r[15] = next_pc
            return
        # BLX Rm
        if (ins & 0x0FFFFFF0) == 0x012FFF30:
            rm = ins & 0xF
            target = self.r[rm]
            self.r[14] = next_pc
            self.thumb = bool(target & 1)
            self.r[15] = target & ~1
            return
        # MOVW Rd, #imm16
        if (ins & 0x0FF00000) == 0x03000000:
            imm4 = (ins >> 16) & 0xF
            rd = (ins >> 12) & 0xF
            imm12 = ins & 0xFFF
            self.r[rd] = (imm4 << 12) | imm12
            self.r[15] = next_pc
            return
        # LDRH / STRH immediate (P=1, U=0/1, I=1, W=0, op=01)
        if (ins & 0x0F6000F0) == 0x014000B0:
            u = (ins >> 23) & 1
            l = (ins >> 20) & 1
            rn = (ins >> 16) & 0xF
            rt = (ins >> 12) & 0xF
            imm8 = ((ins >> 4) & 0xF0) | (ins & 0xF)
            base = (pc + 8) if rn == 15 else self.r[rn]
            addr = rp.u32(base + imm8) if u else rp.u32(base - imm8)
            if l:
                self.r[rt] = self.mem.read_u16(addr)
            else:
                self.mem.write_u16(addr, self.r[rt])
            self.r[15] = next_pc
            return
        # STMDB / LDMIA (PUSH / POP)
        if ((ins >> 25) & 7) == 0b100:
            p = (ins >> 24) & 1
            u = (ins >> 23) & 1
            w = (ins >> 21) & 1
            l = (ins >> 20) & 1
            rn = (ins >> 16) & 0xF
            regmask = ins & 0xFFFF
            regs = [i for i in range(16) if regmask & (1 << i)]
            base = self.r[rn]
            if not l and p and not u:  # STMDB
                addr = rp.u32(base - 4 * len(regs))
                if w:
                    self.r[rn] = addr
                for idx, reg in enumerate(regs):
                    self.mem.write_u32(addr + 4 * idx, self.r[reg])
                self.r[15] = next_pc
                return
            if l and not p and u:  # LDMIA
                addr = base
                if w:
                    self.r[rn] = rp.u32(base + 4 * len(regs))
                pc_written = False
                for idx, reg in enumerate(regs):
                    val = self.mem.read_u32(addr + 4 * idx)
                    if reg == 15:
                        self.thumb = bool(val & 1)
                        self.r[15] = val & ~1
                        pc_written = True
                    else:
                        self.r[reg] = val
                if not pc_written:
                    self.r[15] = next_pc
                return
        # LDR / STR / LDRB register offset (with LSL)
        if ((ins >> 26) & 3) == 0b01 and ((ins >> 25) & 1) == 1:
            u = (ins >> 23) & 1
            b_bit = (ins >> 22) & 1
            l = (ins >> 20) & 1
            rn = (ins >> 16) & 0xF
            rt = (ins >> 12) & 0xF
            shift_imm = (ins >> 7) & 0x1F
            shift_type = (ins >> 5) & 3
            rm = ins & 0xF
            assert shift_type == 0, f"unsupported shift_type {shift_type}"
            off_val = rp.u32(self.r[rm] << shift_imm)
            addr = rp.u32(self.r[rn] + off_val) if u else rp.u32(self.r[rn] - off_val)
            if l:
                self.r[rt] = self.mem.read_u8(addr) if b_bit else self.mem.read_u32(addr)
            else:
                assert not b_bit
                self.mem.write_u32(addr, self.r[rt])
            self.r[15] = next_pc
            return
        # Data processing extensions: SUB, MOV (reg/shift), ORR, TST
        if ((ins >> 26) & 3) == 0b00:
            i_bit = (ins >> 25) & 1
            op = (ins >> 21) & 0xF
            s = (ins >> 20) & 1
            rn = (ins >> 16) & 0xF
            rd = (ins >> 12) & 0xF
            if i_bit:
                rot = ((ins >> 8) & 0xF) * 2
                op2 = rp.ror32(ins & 0xFF, rot)
            else:
                rm = ins & 0xF
                shift_type = (ins >> 5) & 3
                val = self.r[rm]
                if (ins >> 4) & 1:  # register-specified shift
                    shift_amt = self.r[(ins >> 8) & 0xF] & 0xFF
                    if shift_type == 0:
                        op2 = 0 if shift_amt >= 32 else rp.u32(val << shift_amt)
                    elif shift_type == 1:
                        op2 = 0 if shift_amt >= 32 else (val >> shift_amt)
                    elif shift_type == 2:
                        op2 = rp.u32(rp.s32(val) >> min(shift_amt, 31))
                    else:
                        op2 = rp.ror32(val, shift_amt)
                else:
                    shift_imm = (ins >> 7) & 0x1F
                    if shift_type == 0:
                        op2 = rp.u32(val << shift_imm)
                    elif shift_type == 1:
                        op2 = 0 if shift_imm == 0 else (val >> shift_imm)
                    else:
                        raise NotImplementedError(f"unsupported shift_type {shift_type}")
            rn_val = (pc + 8) if rn == 15 else self.r[rn]
            if op == 0x2:  # SUB
                self.r[rd] = self.add_with_carry(rn_val, ~op2, 1, bool(s))
                self.r[15] = next_pc
                return
            if op == 0x4:  # ADD (including ADR with rn==15)
                self.r[rd] = self.add_with_carry(rn_val, op2, 0, bool(s))
                self.r[15] = next_pc
                return
            if op == 0x8:  # TST
                self.set_nz(rn_val & op2)
                self.r[15] = next_pc
                return
            if op == 0xC:  # ORR
                res = rp.u32(rn_val | op2)
                self.r[rd] = res
                if s:
                    self.set_nz(res)
                self.r[15] = next_pc
                return
            if op == 0xE:  # BIC
                res = rp.u32(rn_val & ~op2)
                self.r[rd] = res
                if s:
                    self.set_nz(res)
                self.r[15] = next_pc
                return
            if op == 0xD:  # MOV / LSL / LSR
                self.r[rd] = rp.u32(op2)
                if s:
                    self.set_nz(op2)
                self.r[15] = next_pc
                return
        super()._step_arm()


class SimulatedHttpKS2(rp.SimulatedKS2):
    def __init__(self, card_files: dict[str, bytes]) -> None:
        super().__init__(card_files)
        self.host_addr = 0x40DBB000
        self.sock_table_addr = 0x40DBB400
        self.listen_sock_addr = 0x40DBC000
        self.listen_fd = 1

        # Set up HTTP host ready=1, listen_fd=1
        self.mem.write_u32(HOST_PTR_ADDR, self.host_addr)
        self.mem.write_u32(HOST_PTR_ADDR + 4, 1)
        self.mem.write_u32(self.host_addr + 100, self.listen_fd)

        # Set up sock_table[1] = listen_sock
        self.mem.write_u32(SOCK_TABLE_PTR_ADDR, self.sock_table_addr)
        self.mem.write_u32(self.sock_table_addr + self.listen_fd * 4, self.listen_sock_addr)

        # Set up listen_sock fields: fd=1, port=80 (0x5000 at +0x36), sndbuf=8192, lowat=2048, rtoMin=1000
        self.mem.write_u32(self.listen_sock_addr + 0xB8, self.listen_fd)
        self.mem.write_u16(self.listen_sock_addr + 0x36, 0x5000)
        self.mem.write_u32(self.listen_sock_addr + 0x58, 8192)
        self.mem.write_u32(self.listen_sock_addr + 0x5C, 2048)
        self.mem.write_u32(self.listen_sock_addr + 0x120, 1000)
        self.mem.write_u16(self.listen_sock_addr + 0xC8, 0)

        # tvTickLength = 10 ms
        self.mem.write_u32(TICK_LEN_ADDR, 10)

        # Simulated Queue 2 state
        self.queue2_empty = True
        self.queue2_posts: list[tuple[int, bytes]] = []

    def _make_hooks(self) -> dict[int, callable]:
        hooks = super()._make_hooks()

        def h_q2_empty(cpu: ExtendedArmThumbEmulator) -> None:
            cpu.r[0] = 1 if self.queue2_empty else 0

        def h_q_send(cpu: ExtendedArmThumbEmulator) -> None:
            qid = cpu.r[0]
            msg = cpu.mem.read_bytes(cpu.r[1], cpu.r[2])
            self.queue2_posts.append((qid, msg))
            cpu.r[0] = 0

        hooks[FN_QUEUE2_EMPTY] = h_q2_empty
        hooks[FN_QUEUE_SEND] = h_q_send
        return hooks

    def exec_stage_at(self, stage_ptr: int, cmd_name: str, arg_path: str) -> int:
        arg_base = 0x41200000
        s0 = arg_base + 0x20
        s1 = arg_base + 0x60
        self.mem.write_bytes(s0, cmd_name.encode("ascii") + b"\x00")
        self.mem.write_bytes(s1, arg_path.encode("ascii") + b"\x00")
        self.mem.write_u32(arg_base, s0)
        self.mem.write_u32(arg_base + 4, s1)
        cpu = ExtendedArmThumbEmulator(self.mem, self._make_hooks())
        return rp.s32(cpu.call(stage_ptr, (2, arg_base)))

    def invoke_callback(self, cb_addr: int, fd: int, flags: int) -> None:
        cpu = ExtendedArmThumbEmulator(self.mem, self._make_hooks())
        cpu.call(cb_addr, (fd, flags))


def main() -> None:
    zip_path = ARTIFACTS_DIR / "ks2-v120-http-accel.zip"
    assert zip_path.exists(), f"missing archive: {zip_path}"
    subprocess.run(["sha256sum", "-c", "SHA256SUMS"], cwd=ARTIFACTS_DIR, check=True, capture_output=True)

    cf = rp.load_zip_files(zip_path)
    ttl = cf["script/startup.ttl"].decode("ascii")
    slot = rp.CMD_TABLE_ADDR + 243 * 36

    # 1. Full install via real unmodified K3STAGE.BIN + HACC.BIN + startup.ttl
    m = SimulatedHttpKS2(cf)
    rp.TTLRunner(m, ttl).run()

    res = m.fs[r"C:\script\KS2HACC\RESULT.TXT"].decode("ascii").strip()
    assert res.startswith("KS2HACC STATUS=0 PHASE=DONE STATE="), f"unexpected RESULT.TXT: {res}"
    assert "OLD_RTOMIN=1000 NEW_RTOMIN=120 TICK_LEN=10 CLEANUP=1 COUNT_AFTER=243" in res, f"unexpected fields: {res}"
    assert m.alloc_count == 1 and m.free_count == 0 and len(m.active_allocs) == 1, "resident alloc must be retained"
    assert m.mem.read_u16(rp.CTRL_ADDR + 4) == 243

    # Verify listen_sock tuned parameters and registered accept callback
    assert m.mem.read_u32(m.listen_sock_addr + 0x58) == 16384
    assert m.mem.read_u32(m.listen_sock_addr + 0x5C) == 2048
    assert m.mem.read_u32(m.listen_sock_addr + 0x120) == 120
    assert m.mem.read_u16(m.listen_sock_addr + 0xC8) == 0x0002
    listener_cb = m.mem.read_u32(m.listen_sock_addr + 0x88)
    assert 0x42800000 <= listener_cb < 0x42804000, f"unexpected listener_cb 0x{listener_cb:08X}"

    state_ptr = int(res.split("STATE=")[1].split()[0])
    assert m.mem.read_u32(state_ptr) == 0x4B534131  # "KSA1"
    print("[PASS] Track 1 resident install, parameter tuning, and TTL cleanup")

    # 2. Simulate new port-80 child socket + unrelated port-5353 socket in sock_table, fire TM_CB_ACCEPT
    child_sock = 0x40DBD000
    other_sock = 0x40DBD800
    m.mem.write_u32(m.sock_table_addr + 2 * 4, child_sock)
    m.mem.write_u16(child_sock + 0x36, 0x5000)  # port 80
    m.mem.write_u16(child_sock + 0xC8, 0)
    m.mem.write_u32(m.sock_table_addr + 3 * 4, other_sock)
    m.mem.write_u16(other_sock + 0x36, 0xE914)  # port 5353 (not 80)
    m.mem.write_u16(other_sock + 0xC8, 0)

    m.invoke_callback(listener_cb, m.listen_fd, 0x0002)
    assert m.mem.read_u32(state_ptr + 0x18) == 1, "accept_cb_count should be 1"
    assert m.mem.read_u32(state_ptr + 0x28) == 1, "attached_child_count should be 1"
    assert m.mem.read_u16(child_sock + 0xC8) == 0x0300, "child cbFlags should be 0x0300"
    assert m.mem.read_u16(other_sock + 0xC8) == 0, "non-port-80 socket must not be touched"
    write_cb = m.mem.read_u32(child_sock + 0x88)
    assert 0x42800000 <= write_cb < 0x42804000
    print("[PASS] Track 1 listener_cb attaches write_cb to port-80 child socket only")

    # 3. Fire write_cb on child_sock (starts non-blocking: +0x30 = 0x2083)
    m.mem.write_u16(child_sock + 0x30, 0x2083)
    sess_addr = 0x40D5994C
    m.mem.write_u32(HTTP_SLOTS_ADDR + 12, sess_addr)
    m.mem.write_u16(sess_addr + 0x5308, 2)  # fd = 2

    # (a) idle HTTP slot (state=0) -> stays non-blocking (0x80 still set)
    m.mem.write_bytes(HTTP_SLOTS_ADDR, b"\x00")
    m.invoke_callback(write_cb, 2, 0x0200)
    assert m.mem.read_u32(state_ptr + 0x1C) == 1
    assert (m.mem.read_u16(child_sock + 0x30) & 0x80) == 0x80

    # (b) active HTTP slot (state=2) with remaining=200000 (>16384) -> clears 0x80 (blocking ON!)
    m.mem.write_bytes(HTTP_SLOTS_ADDR, b"\x02")
    m.mem.write_u32(sess_addr + 0x4EFC, 200000)
    m.invoke_callback(write_cb, 2, 0x0200)
    assert m.mem.read_u32(state_ptr + 0x1C) == 2
    assert m.mem.read_u32(state_ptr + 0x20) == 1  # blocking_on_count
    assert (m.mem.read_u16(child_sock + 0x30) & 0x80) == 0, "O_NONBLOCK should be cleared while streaming >16KiB"

    # (c) remaining drops to 8192 (<=16384, tail of chunk / end of response) -> auto-restores 0x80!
    m.mem.write_u32(sess_addr + 0x4EFC, 8192)
    m.invoke_callback(write_cb, 2, 0x0200)
    assert m.mem.read_u32(state_ptr + 0x1C) == 3
    assert m.mem.read_u32(state_ptr + 0x24) == 1  # blocking_off_count
    assert (m.mem.read_u16(child_sock + 0x30) & 0x80) == 0x80, "O_NONBLOCK must be auto-restored when remaining<=16KiB"
    print("[PASS] Track 1 v2 write_cb blocking-send toggle & automatic O_NONBLOCK restore")

    # 4. Preflight failure (wrong port on listen_sock) -> K3STAGE.BIN frees alloc & returns 236 -> TTL cleans up
    m_fail = SimulatedHttpKS2(cf)
    m_fail.mem.write_u16(m_fail.listen_sock_addr + 0x36, 0x901F)  # port 8080 != 80
    rp.TTLRunner(m_fail, ttl).run()
    res_fail = m_fail.fs[r"C:\script\KS2HACC\RESULT.TXT"].decode("ascii").strip()
    assert res_fail.startswith("KS2HACC STATUS=40 PHASE=CMD_REVOKED STATE=236 "), f"unexpected fail: {res_fail}"
    assert m_fail.alloc_count == 1 and m_fail.free_count == 1 and not m_fail.active_allocs
    assert m_fail.mem.read_u16(rp.CTRL_ADDR + 4) == 243
    print("[PASS] Track 1 preflight failure frees allocation and cleans up cleanly")
    print("ALL TRACK 1 OFFLINE VERIFICATION CHECKS PASSED.")


if __name__ == "__main__":
    main()
