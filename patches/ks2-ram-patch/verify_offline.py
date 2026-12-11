#!/usr/bin/env python3
"""Offline verification for K-S2 1.20 RAM Patch Stage 1.

Executes the actual derived Thumb launcher (STAGE.BIN) and assembled ARM payloads
(NOP.BIN, RAMRW.BIN) inside a cycle-accurate instruction interpreter, and drives the
actual startup.ttl from the built SD archive through a simulated K-S2 1.20 TTL host.
"""

from __future__ import annotations

import hashlib
import re
import struct
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

PATCH_DIR = Path(__file__).resolve().parent
REPO_ROOT = PATCH_DIR.parent.parent
ARTIFACTS_DIR = PATCH_DIR / "local" / "artifacts" / "stage1-smoke"
REFERENCE_DIR = REPO_ROOT / "patches" / "references"

KEY_SHA256 = "0d622b3b4e26b183a0434f876f33cf56787c9b37c9b05e850f4be4a15c8ccf2d"
REF_STAGE_SHA256 = "bb3145a144011932db4f712712ad8893b3701654fd53cce2dccaad1c5c1cad77"

# K-S2 1.20 addresses
FW_FINGERPRINT_ADDR = 0x405E057C
SWI_DCACHE_ADDR = 0x40865098
SWI_ICACHE_ADDR = 0x408650B0
CTRL_ADDR = 0x40D226D8  # 1087514328
CMD_TABLE_ADDR = 0x411F8C00
RAM_TARGET_ADDR = 0x411FAF90

# Firmware helper entry points referenced by K3STAGE.BIN literal pool
FN_GET_POOL = 0x405B68B4
FN_ALLOC = 0x405B68FC
FN_FREE = 0x405B691C
FN_READ_FILE = 0x405BA810
FN_DCACHE_CLEAN = 0x40865088
FN_ICACHE_INV = 0x408650A0

MASK32 = 0xFFFFFFFF


def s32(v: int) -> int:
    v &= MASK32
    return v - 0x100000000 if v & 0x80000000 else v


def u32(v: int) -> int:
    return v & MASK32


def sign_extend(v: int, bits: int) -> int:
    sign = 1 << (bits - 1)
    return (v & (sign - 1)) - (v & sign)


def ror32(v: int, shift: int) -> int:
    shift &= 31
    if shift == 0:
        return v & MASK32
    return ((v >> shift) | (v << (32 - shift))) & MASK32


def thumb_expand_imm(imm12: int) -> int:
    if (imm12 >> 10) == 0:
        op = (imm12 >> 8) & 3
        byte = imm12 & 0xFF
        if op == 0:
            return byte
        if op == 1:
            return (byte << 16) | byte
        if op == 2:
            return (byte << 24) | (byte << 8)
        return (byte << 24) | (byte << 16) | (byte << 8) | byte
    unrotated = 0x80 | (imm12 & 0x7F)
    return ror32(unrotated, (imm12 >> 7) & 0x1F)


class SparseMemory:
    def __init__(self) -> None:
        self._mem: dict[int, int] = {}

    def write_bytes(self, addr: int, data: bytes) -> None:
        for i, b in enumerate(data):
            self._mem[u32(addr + i)] = b

    def read_bytes(self, addr: int, size: int) -> bytes:
        return bytes(self._mem.get(u32(addr + i), 0) for i in range(size))

    def write_u32(self, addr: int, val: int) -> None:
        self.write_bytes(addr, struct.pack("<I", u32(val)))

    def read_u32(self, addr: int) -> int:
        return struct.unpack("<I", self.read_bytes(addr, 4))[0]

    def write_u16(self, addr: int, val: int) -> None:
        self.write_bytes(addr, struct.pack("<H", val & 0xFFFF))

    def read_u16(self, addr: int) -> int:
        return struct.unpack("<H", self.read_bytes(addr, 2))[0]

    def read_u8(self, addr: int) -> int:
        return self._mem.get(u32(addr), 0)

    def read_cstr(self, addr: int, max_len: int = 256) -> str:
        out = bytearray()
        for i in range(max_len):
            b = self.read_u8(addr + i)
            if b == 0:
                break
            out.append(b)
        return out.decode("ascii")


class ArmThumbEmulator:
    """Minimal instruction-accurate ARMv7-A / Thumb-2 CPU for K3STAGE.BIN + ARM payloads."""

    RETURN_SENTINEL = 0xF0000000

    def __init__(self, mem: SparseMemory, hooks: dict[int, callable]) -> None:
        self.mem = mem
        self.hooks = hooks
        self.r = [0] * 16
        self.n = False
        self.z = False
        self.c = False
        self.v = False
        self.thumb = False
        self.steps = 0

    def set_nz(self, val: int) -> None:
        val = u32(val)
        self.n = bool(val & 0x80000000)
        self.z = val == 0

    def add_with_carry(self, a: int, b: int, carry: int, set_flags: bool) -> int:
        a = u32(a)
        b = u32(b)
        usum = a + b + carry
        res = u32(usum)
        if set_flags:
            ssum = s32(a) + s32(b) + carry
            self.n = bool(res & 0x80000000)
            self.z = res == 0
            self.c = usum > MASK32
            self.v = s32(res) != ssum
        return res

    def cond_passed(self, cond: int) -> bool:
        if cond == 0x0:
            return self.z
        if cond == 0x1:
            return not self.z
        if cond == 0x2:
            return self.c
        if cond == 0x3:
            return not self.c
        if cond == 0x4:
            return self.n
        if cond == 0x5:
            return not self.n
        if cond == 0x6:
            return self.v
        if cond == 0x7:
            return not self.v
        if cond == 0x8:
            return self.c and not self.z
        if cond == 0x9:
            return (not self.c) or self.z
        if cond == 0xA:
            return self.n == self.v
        if cond == 0xB:
            return self.n != self.v
        if cond == 0xC:
            return (not self.z) and (self.n == self.v)
        if cond == 0xD:
            return self.z or (self.n != self.v)
        if cond == 0xE:
            return True
        raise NotImplementedError(f"unsupported cond 0x{cond:x}")

    def call(self, target_addr: int, args: tuple[int, ...], sp: int = 0x4120F000, max_steps: int = 200000) -> int:
        self.r = [0] * 16
        for i, v in enumerate(args):
            self.r[i] = u32(v)
        self.r[13] = sp
        self.r[14] = self.RETURN_SENTINEL | (1 if (target_addr & 1) else 0)
        self.thumb = bool(target_addr & 1)
        self.r[15] = target_addr & ~1
        self.steps = 0

        while self.steps < max_steps:
            pc = self.r[15]
            if (pc & ~1) == self.RETURN_SENTINEL:
                return self.r[0]
            if pc in self.hooks:
                self.hooks[pc](self)
                ret = self.r[14]
                self.thumb = bool(ret & 1)
                self.r[15] = ret & ~1
                continue
            self.steps += 1
            if self.thumb:
                self._step_thumb()
            else:
                self._step_arm()
        raise RuntimeError(f"emulator exceeded {max_steps} steps at PC=0x{self.r[15]:08X}")

    def _step_thumb(self) -> None:
        pc = self.r[15]
        hw1 = self.mem.read_u16(pc)
        if (hw1 >> 11) in (0x1D, 0x1E, 0x1F):
            hw2 = self.mem.read_u16(pc + 2)
            self._exec_thumb32(pc, hw1, hw2)
        else:
            self._exec_thumb16(pc, hw1)

    def _exec_thumb16(self, pc: int, ins: int) -> None:
        next_pc = pc + 2
        if (ins >> 11) == 0b00100:  # MOVS Rd, #imm8
            rd = (ins >> 8) & 7
            self.r[rd] = ins & 0xFF
            self.set_nz(self.r[rd])
        elif (ins >> 11) == 0b00101:  # CMP Rn, #imm8
            rn = (ins >> 8) & 7
            self.add_with_carry(self.r[rn], ~(ins & 0xFF), 1, True)
        elif (ins >> 11) == 0b00110:  # ADDS Rdn, #imm8
            rd = (ins >> 8) & 7
            self.r[rd] = self.add_with_carry(self.r[rd], ins & 0xFF, 0, True)
        elif (ins >> 6) == 0b0100001010:  # CMP Rn, Rm (low)
            rn = ins & 7
            rm = (ins >> 3) & 7
            self.add_with_carry(self.r[rn], ~self.r[rm], 1, True)
        elif (ins >> 8) == 0b01000100:  # ADD Rdn, Rm (high)
            rd = ((ins >> 4) & 8) | (ins & 7)
            rm = (ins >> 3) & 0xF
            self.r[rd] = u32(self.r[rd] + self.r[rm])
        elif (ins >> 8) == 0b01000110:  # MOV Rd, Rm (high)
            rd = ((ins >> 4) & 8) | (ins & 7)
            rm = (ins >> 3) & 0xF
            self.r[rd] = u32(self.r[rm])
        elif (ins >> 7) == 0b010001111:  # BLX Rm
            rm = (ins >> 3) & 0xF
            target = self.r[rm]
            self.r[14] = (next_pc) | 1
            self.thumb = bool(target & 1)
            self.r[15] = target & ~1
            return
        elif (ins >> 11) == 0b01001:  # LDR Rt, [PC, #imm8*4]
            rt = (ins >> 8) & 7
            addr = ((pc + 4) & ~3) + ((ins & 0xFF) << 2)
            self.r[rt] = self.mem.read_u32(addr)
        elif (ins >> 9) == 0b0101110:  # LDRB Rt, [Rn, Rm]
            rt = ins & 7
            rn = (ins >> 3) & 7
            rm = (ins >> 6) & 7
            self.r[rt] = self.mem.read_u8(self.r[rn] + self.r[rm])
        elif (ins >> 11) == 0b01101:  # LDR Rt, [Rn, #imm5*4]
            rt = ins & 7
            rn = (ins >> 3) & 7
            imm = ((ins >> 6) & 0x1F) << 2
            self.r[rt] = self.mem.read_u32(self.r[rn] + imm)
        elif (ins >> 9) == 0b1011010:  # PUSH
            regs = ins & 0xFF
            lr_bit = (ins >> 8) & 1
            reg_list = [i for i in range(8) if regs & (1 << i)]
            if lr_bit:
                reg_list.append(14)
            self.r[13] = u32(self.r[13] - 4 * len(reg_list))
            for idx, reg in enumerate(reg_list):
                self.mem.write_u32(self.r[13] + 4 * idx, self.r[reg])
        elif (ins >> 9) == 0b1011110:  # POP
            regs = ins & 0xFF
            pc_bit = (ins >> 8) & 1
            reg_list = [i for i in range(8) if regs & (1 << i)]
            for idx, reg in enumerate(reg_list):
                self.r[reg] = self.mem.read_u32(self.r[13] + 4 * idx)
            if pc_bit:
                ret = self.mem.read_u32(self.r[13] + 4 * len(reg_list))
                self.r[13] = u32(self.r[13] + 4 * (len(reg_list) + 1))
                self.thumb = bool(ret & 1)
                self.r[15] = ret & ~1
                return
            self.r[13] = u32(self.r[13] + 4 * len(reg_list))
        elif (ins >> 12) == 0b1101:  # B<cond>
            cond = (ins >> 8) & 0xF
            if cond in (0xE, 0xF):
                raise NotImplementedError(f"unsupported thumb16 0x{ins:04X}")
            if self.cond_passed(cond):
                off = sign_extend(ins & 0xFF, 8) << 1
                self.r[15] = u32(pc + 4 + off)
                return
        elif (ins >> 11) == 0b11100:  # B imm11
            off = sign_extend(ins & 0x7FF, 11) << 1
            self.r[15] = u32(pc + 4 + off)
            return
        else:
            raise NotImplementedError(f"unsupported thumb16 at 0x{pc:08X}: 0x{ins:04X}")
        self.r[15] = next_pc

    def _exec_thumb32(self, pc: int, hw1: int, hw2: int) -> None:
        next_pc = pc + 4
        if hw1 == 0xF3BF and hw2 in (0x8F4F, 0x8F6F):  # DSB SY / ISB SY
            self.r[15] = next_pc
            return
        if (hw1 & 0xFA00) == 0xF000 and (hw2 & 0x8000) == 0:
            # Data-processing (modified immediate)
            i = (hw1 >> 10) & 1
            op = (hw1 >> 5) & 0xF
            s = (hw1 >> 4) & 1
            rn = hw1 & 0xF
            imm3 = (hw2 >> 12) & 7
            rd = (hw2 >> 8) & 0xF
            imm8 = hw2 & 0xFF
            imm = thumb_expand_imm((i << 11) | (imm3 << 8) | imm8)
            if op == 0x0:  # AND / TST
                res = u32(self.r[rn] & imm)
                if rd != 15:
                    self.r[rd] = res
                if s:
                    self.set_nz(res)
            elif op == 0x1:  # BIC
                res = u32(self.r[rn] & ~imm)
                self.r[rd] = res
                if s:
                    self.set_nz(res)
            elif op == 0x2 and rn == 15:  # MOV.W Rd, #imm
                self.r[rd] = imm
                if s:
                    self.set_nz(imm)
            elif op == 0x8:  # ADD.W
                res = self.add_with_carry(self.r[rn], imm, 0, bool(s))
                if rd != 15:
                    self.r[rd] = res
            elif op == 0xD:  # SUB.W / CMP.W
                res = self.add_with_carry(self.r[rn], ~imm, 1, bool(s))
                if rd != 15:
                    self.r[rd] = res
            else:
                raise NotImplementedError(f"unsupported thumb32 dp-imm at 0x{pc:08X}: {hw1:04X} {hw2:04X}")
        elif (hw1 & 0xFBF0) == 0xF240 and (hw2 & 0x8000) == 0:
            # MOVW Rd, #imm16
            i = (hw1 >> 10) & 1
            imm4 = hw1 & 0xF
            imm3 = (hw2 >> 12) & 7
            rd = (hw2 >> 8) & 0xF
            imm8 = hw2 & 0xFF
            self.r[rd] = (imm4 << 12) | (i << 11) | (imm3 << 8) | imm8
        elif (hw1 & 0xFFE0) == 0xEA80:
            # EOR.W Rd, Rn, Rm{, shift}
            s = (hw1 >> 4) & 1
            rn = hw1 & 0xF
            rd = (hw2 >> 8) & 0xF
            rm = hw2 & 0xF
            shift_amt = ((hw2 >> 12) & 7) << 2 | ((hw2 >> 6) & 3)
            if shift_amt != 0:
                raise NotImplementedError("shifted EOR.W not needed")
            res = u32(self.r[rn] ^ self.r[rm])
            self.r[rd] = res
            if s:
                self.set_nz(res)
        elif (hw1 & 0xFFF0) == 0xFB00 and (hw2 & 0xF0F0) == 0xF000:
            # MUL Rd, Rn, Rm
            rn = hw1 & 0xF
            rd = (hw2 >> 8) & 0xF
            rm = hw2 & 0xF
            self.r[rd] = u32(self.r[rn] * self.r[rm])
        else:
            raise NotImplementedError(f"unsupported thumb32 at 0x{pc:08X}: {hw1:04X} {hw2:04X}")
        self.r[15] = next_pc

    def _step_arm(self) -> None:
        pc = self.r[15]
        ins = self.mem.read_u32(pc)
        next_pc = pc + 4
        if ins in (0xF57FF04F, 0xF57FF06F):  # DSB SY / ISB SY
            self.r[15] = next_pc
            return
        cond = (ins >> 28) & 0xF
        if not self.cond_passed(cond):
            self.r[15] = next_pc
            return
        if (ins & 0x0FFFFFF0) == 0x012FFF10:  # BX Rm
            rm = ins & 0xF
            target = self.r[rm]
            self.thumb = bool(target & 1)
            self.r[15] = target & ~1
            return
        if ((ins >> 25) & 7) == 0b101:  # B / BL
            link = (ins >> 24) & 1
            off = sign_extend(ins & 0xFFFFFF, 24) << 2
            if link:
                self.r[14] = next_pc
            self.r[15] = u32(pc + 8 + off)
            return
        if ((ins >> 26) & 3) == 0b01:  # LDR / STR immediate
            u = (ins >> 23) & 1
            l = (ins >> 20) & 1
            rn = (ins >> 16) & 0xF
            rt = (ins >> 12) & 0xF
            imm12 = ins & 0xFFF
            base = (pc + 8) if rn == 15 else self.r[rn]
            addr = u32(base + imm12) if u else u32(base - imm12)
            if l:
                self.r[rt] = self.mem.read_u32(addr)
            else:
                self.mem.write_u32(addr, self.r[rt])
            self.r[15] = next_pc
            return
        if ((ins >> 26) & 3) == 0b00:  # Data processing
            i_bit = (ins >> 25) & 1
            op = (ins >> 21) & 0xF
            s = (ins >> 20) & 1
            rn = (ins >> 16) & 0xF
            rd = (ins >> 12) & 0xF
            if i_bit:
                rot = ((ins >> 8) & 0xF) * 2
                op2 = ror32(ins & 0xFF, rot)
            else:
                if (ins >> 4) & 0xFF:
                    raise NotImplementedError(f"shifted ARM dp at 0x{pc:08X}: 0x{ins:08X}")
                op2 = self.r[ins & 0xF]
            if op == 0x4:  # ADD
                self.r[rd] = self.add_with_carry(self.r[rn], op2, 0, bool(s))
            elif op == 0xA:  # CMP
                self.add_with_carry(self.r[rn], ~op2, 1, True)
            else:
                raise NotImplementedError(f"unsupported ARM dp op={op} at 0x{pc:08X}: 0x{ins:08X}")
            self.r[15] = next_pc
            return
        raise NotImplementedError(f"unsupported ARM ins at 0x{pc:08X}: 0x{ins:08X}")


class SimulatedKS2:
    """Simulated K-S2 1.20 RAM, SD filesystem, command table, and real ARM/Thumb execution."""

    def __init__(self, card_files: dict[str, bytes], alloc_base: int = 0x42800008) -> None:
        self.mem = SparseMemory()
        self.fs: dict[str, bytes] = {}
        for rel, data in card_files.items():
            if rel.endswith("/"):
                continue
            self.fs["C:\\" + rel.replace("/", "\\")] = data

        # Populate K-S2 1.20 firmware fingerprint & cache SWI opcodes.
        self.mem.write_u32(FW_FINGERPRINT_ADDR, 0xE5925580)
        self.mem.write_u32(FW_FINGERPRINT_ADDR + 4, 0xE282E000)
        self.mem.write_u32(FW_FINGERPRINT_ADDR + 8, 0xE5845058)
        self.mem.write_u32(SWI_DCACHE_ADDR, 0xEF00000C)
        self.mem.write_u32(SWI_ICACHE_ADDR, 0xEF00000D)

        # Command table control block: table=0x411F8C00, count=243.
        self.mem.write_u32(CTRL_ADDR, CMD_TABLE_ADDR)
        self.mem.write_u32(CTRL_ADDR + 4, 243)

        # Seed deterministic non-zero pattern across the 392 B staging span so restore is genuinely tested.
        slot = CMD_TABLE_ADDR + 243 * 36
        self.initial_span = bytes(((i * 37 + 0xA5) & 0xFF) for i in range(392))
        self.mem.write_bytes(slot, self.initial_span)

        # Allocator tracking
        self.pool_handle = 0x40D01234
        self.next_alloc = alloc_base
        self.active_allocs: dict[int, int] = {}
        self.alloc_count = 0
        self.free_count = 0
        self.dcache_calls: list[tuple[int, int]] = []
        self.icache_calls: list[tuple[int, int]] = []

        # Registered temporary commands (slot index -> command name)
        self.temp_cmds: dict[str, int] = {}
        self.before_cmd_hook: callable | None = None

    def _make_hooks(self) -> dict[int, callable]:
        def h_get_pool(cpu: ArmThumbEmulator) -> None:
            cpu.r[0] = self.pool_handle

        def h_alloc(cpu: ArmThumbEmulator) -> None:
            assert cpu.r[0] == self.pool_handle, f"bad pool handle 0x{cpu.r[0]:08X}"
            size = cpu.r[1]
            ptr = self.next_alloc
            self.next_alloc += ((size + 0x100) & ~0xFF)
            self.active_allocs[ptr] = size
            self.alloc_count += 1
            cpu.r[0] = ptr

        def h_free(cpu: ArmThumbEmulator) -> None:
            assert cpu.r[0] == self.pool_handle, f"bad pool handle on free 0x{cpu.r[0]:08X}"
            ptr = cpu.r[1]
            assert ptr in self.active_allocs, f"free of unknown/double-freed ptr 0x{ptr:08X}"
            del self.active_allocs[ptr]
            self.free_count += 1
            cpu.r[0] = 0

        def h_read_file(cpu: ArmThumbEmulator) -> None:
            path = cpu.mem.read_cstr(cpu.r[0])
            dst = cpu.r[1]
            max_len = cpu.r[2]
            data = self.fs.get(path)
            if data is None:
                cpu.r[0] = 0xFFFFFFFF
                return
            chunk = data[:max_len]
            cpu.mem.write_bytes(dst, chunk)
            cpu.r[0] = len(chunk)

        def h_dcache(cpu: ArmThumbEmulator) -> None:
            self.dcache_calls.append((cpu.r[0], cpu.r[1]))

        def h_icache(cpu: ArmThumbEmulator) -> None:
            self.icache_calls.append((cpu.r[0], cpu.r[1]))

        return {
            FN_GET_POOL: h_get_pool,
            FN_ALLOC: h_alloc,
            FN_FREE: h_free,
            FN_READ_FILE: h_read_file,
            FN_DCACHE_CLEAN: h_dcache,
            FN_ICACHE_INV: h_icache,
        }

    def exec_stage_at(self, stage_ptr: int, cmd_name: str, arg_path: str) -> int:
        # Lay out argv = [cmd_name, arg_path] in temporary scratch RAM.
        arg_base = 0x41200000
        s0 = arg_base + 0x20
        s1 = arg_base + 0x60
        self.mem.write_bytes(s0, cmd_name.encode("ascii") + b"\x00")
        self.mem.write_bytes(s1, arg_path.encode("ascii") + b"\x00")
        self.mem.write_u32(arg_base, s0)
        self.mem.write_u32(arg_base + 4, s1)
        cpu = ArmThumbEmulator(self.mem, self._make_hooks())
        return s32(cpu.call(stage_ptr, (2, arg_base)))

    def dispatch_command(self, cmdline: str) -> int:
        parts = cmdline.strip().split()
        if not parts:
            return -1
        verb = parts[0]
        if verb == "SYS_md":
            # SYS_md <addr> -s <count> -f <path>
            addr = u32(int(parts[1]))
            count = int(parts[3])
            path = parts[5]
            self.fs[path] = self.mem.read_bytes(addr, count)
            return 0
        if verb == "SYS_reg" and parts[1] == "set":
            addr = u32(int(parts[2]))
            width = int(parts[3])
            val = int(parts[4])
            if width == 4:
                self.mem.write_u32(addr, val)
            elif width == 2:
                self.mem.write_u16(addr, val)
            else:
                raise ValueError(f"unsupported SYS_reg width {width}")
            return 0
        if verb == "SYS_rcf":
            reg_data = self.fs[parts[1]].decode("ascii").strip()
            name_part, stub_part = [p.strip() for p in reg_data.split(",")]
            cnt = self.mem.read_u16(CTRL_ADDR + 4)
            slot_addr = CMD_TABLE_ADDR + cnt * 36
            self.mem.write_u32(slot_addr, int(stub_part, 0))
            self.mem.write_bytes(slot_addr + 4, name_part.encode("ascii").ljust(32, b"\x00")[:32])
            self.mem.write_u16(CTRL_ADDR + 4, cnt + 1)
            self.temp_cmds[name_part] = slot_addr
            return 0
        if verb == "SYS_rcftb":
            data = self.fs[parts[1]]
            dst = u32(int(parts[2]))
            max_len = int(parts[3])
            self.mem.write_bytes(dst, data[:max_len])
            return 0
        if verb in self.temp_cmds:
            cnt = self.mem.read_u16(CTRL_ADDR + 4)
            slot_addr = self.temp_cmds[verb]
            slot_idx = (slot_addr - CMD_TABLE_ADDR) // 36
            if slot_idx >= cnt:
                return -1
            if self.before_cmd_hook is not None:
                self.before_cmd_hook(self, verb, parts[1])
            fn_ptr = self.mem.read_u32(slot_addr)
            return self.exec_stage_at(fn_ptr, verb, parts[1])
        raise ValueError(f"unknown camera command: {cmdline}")


class TTLRunner:
    """Minimal Tera Term Language interpreter for verifying startup.ttl."""

    def __init__(self, machine: SimulatedKS2, script_text: str) -> None:
        self.m = machine
        self.lines = [ln.strip() for ln in script_text.replace("\r\n", "\n").split("\n")]
        self.labels = {
            ln[1:]: idx for idx, ln in enumerate(self.lines) if ln.startswith(":")
        }
        self.vars: dict[str, int | str] = {"result": 0}
        self.fds: dict[int, tuple[str, int, bytearray]] = {}
        self.next_fd = 1

    def eval_expr(self, expr: str) -> int | str:
        expr = expr.strip()
        if expr.startswith("'") and expr.endswith("'"):
            return expr[1:-1]
        if expr in self.vars:
            return self.vars[expr]

        def repl(match: re.Match[str]) -> str:
            tok = match.group(0)
            if tok in self.vars:
                v = self.vars[tok]
                if isinstance(v, str):
                    raise TypeError(f"string var {tok} in arithmetic expr {expr}")
                return str(v)
            return tok

        py_expr = re.sub(r"\b[A-Za-z_][A-Za-z0-9_]*\b", repl, expr)
        val = eval(py_expr, {"__builtins__": {}}, {})
        return s32(int(val))

    def eval_cond(self, cond: str) -> bool:
        for op in ("<>", ">=", "<=", "=", ">", "<"):
            if op in cond:
                lhs_s, rhs_s = cond.split(op, 1)
                lhs = self.eval_expr(lhs_s)
                rhs = self.eval_expr(rhs_s)
                if op == "<>":
                    return lhs != rhs
                if op == ">=":
                    return lhs >= rhs
                if op == "<=":
                    return lhs <= rhs
                if op == "=":
                    return lhs == rhs
                if op == ">":
                    return lhs > rhs
                if op == "<":
                    return lhs < rhs
        raise ValueError(f"cannot parse cond: {cond}")

    def split_args(self, text: str) -> list[str]:
        out: list[str] = []
        i = 0
        n = len(text)
        while i < n:
            while i < n and text[i].isspace():
                i += 1
            if i >= n:
                break
            if text[i] == "'":
                j = text.index("'", i + 1)
                out.append(text[i : j + 1])
                i = j + 1
            else:
                j = i
                while j < n and not text[j].isspace():
                    j += 1
                out.append(text[i:j])
                i = j
        return out

    def run(self, max_steps: int = 500000) -> None:
        pc = 0
        call_stack: list[int] = []
        steps = 0
        while pc < len(self.lines):
            steps += 1
            if steps > max_steps:
                raise RuntimeError(f"TTL exceeded {max_steps} steps at line {pc + 1}")
            line = self.lines[pc]
            pc += 1
            if not line or line.startswith(";") or line.startswith(":"):
                continue

            if line.startswith("if "):
                rest = line[3:].strip()
                m = re.match(r"(.+?)\s+(goto\s+\S+|end|return|fileclose\s+\S+)$", rest)
                if not m:
                    raise ValueError(f"unsupported if statement: {line}")
                if not self.eval_cond(m.group(1)):
                    continue
                line = m.group(2).strip()

            if line == "end":
                return
            if line == "return":
                pc = call_stack.pop()
                continue
            if line.startswith("goto "):
                pc = self.labels[line.split()[1]]
                continue
            if line.startswith("call "):
                call_stack.append(pc)
                pc = self.labels[line.split()[1]]
                continue

            # Assignments (var=expr)
            if "=" in line and not line.split()[0] in (
                "filedelete", "filestat", "fileopen", "fileclose",
                "filewriteln", "fileread", "str2code", "sprintf2", "sendln",
            ):
                var, expr = line.split("=", 1)
                self.vars[var.strip()] = self.eval_expr(expr)
                continue

            tokens = self.split_args(line)
            cmd = tokens[0]
            if cmd == "filedelete":
                path = str(self.eval_expr(tokens[1]))
                self.m.fs.pop(path, None)
                self.vars["result"] = 0
            elif cmd == "filestat":
                path = str(self.eval_expr(tokens[1]))
                size_var = tokens[2]
                if path in self.m.fs:
                    self.vars[size_var] = len(self.m.fs[path])
                    self.vars["result"] = 0
                else:
                    self.vars["result"] = -1
            elif cmd == "fileopen":
                fd_var = tokens[1]
                path = str(self.eval_expr(tokens[2]))
                fd = self.next_fd
                self.next_fd += 1
                buf = bytearray(self.m.fs.get(path, b""))
                self.fds[fd] = (path, 0, buf)
                self.vars[fd_var] = fd
            elif cmd == "fileclose":
                fd = int(self.eval_expr(tokens[1]))
                path, _, buf = self.fds.pop(fd)
                self.m.fs[path] = bytes(buf)
            elif cmd == "filewriteln":
                fd = int(self.eval_expr(tokens[1]))
                text = str(self.eval_expr(tokens[2]))
                path, pos, buf = self.fds[fd]
                buf.extend((text + "\r\n").encode("ascii"))
                self.fds[fd] = (path, len(buf), buf)
            elif cmd == "fileread":
                fd = int(self.eval_expr(tokens[1]))
                count = int(self.eval_expr(tokens[2]))
                out_var = tokens[3]
                path, pos, buf = self.fds[fd]
                if pos + count > len(buf):
                    self.vars["result"] = 1
                else:
                    self.vars[out_var] = buf[pos : pos + count].decode("latin1")
                    self.fds[fd] = (path, pos + count, buf)
                    self.vars["result"] = 0
            elif cmd == "str2code":
                out_var = tokens[1]
                ch = str(self.eval_expr(tokens[2]))
                self.vars[out_var] = ord(ch[0]) if ch else 0
            elif cmd == "sprintf2":
                out_var = tokens[1]
                fmt = str(self.eval_expr(tokens[2]))
                fmt_args = tuple(self.eval_expr(t) for t in tokens[3:])
                self.vars[out_var] = fmt % fmt_args
            elif cmd == "sendln":
                cmdline = str(self.eval_expr(tokens[1]))
                self.vars["result"] = self.m.dispatch_command(cmdline)
            else:
                raise ValueError(f"unsupported TTL command: {line}")


def load_zip_files(zip_path: Path) -> dict[str, bytes]:
    with ZipFile(zip_path, "r") as zf:
        return {name: zf.read(name) for name in zf.namelist()}


def test_direct_launcher(card_files: dict[str, bytes]) -> None:
    derived_stage = card_files["script/KS2RP01/STAGE.BIN"]
    ref_stage = (REFERENCE_DIR / "script" / "KS2R68" / "K3STAGE.BIN").read_bytes()

    # 1. Confirm reference K3STAGE.BIN folds scalar 0x4B325001 to 236 and frees allocation.
    m_ref = SimulatedKS2(card_files)
    m_ref.mem.write_bytes(0x411FAE60, ref_stage)
    rc_ref = m_ref.exec_stage_at(0x411FAE61, "KS2_R68", r"C:\script\KS2RP01\NOP.BIN")
    assert rc_ref == 236, f"expected reference stage to fold scalar return to 236, got {rc_ref}"
    assert m_ref.alloc_count == 1 and m_ref.free_count == 1 and not m_ref.active_allocs

    # 2. Confirm derived STAGE.BIN returns 0x4B325001 verbatim AND frees allocation.
    m_der = SimulatedKS2(card_files)
    m_der.mem.write_bytes(0x411FAE60, derived_stage)
    rc_nop = m_der.exec_stage_at(0x411FAE61, "KS2_RP01", r"C:\script\KS2RP01\NOP.BIN")
    assert rc_nop == 0x4B325001, f"expected 0x4B325001, got 0x{u32(rc_nop):08X}"
    assert m_der.alloc_count == 1 and m_der.free_count == 1 and not m_der.active_allocs
    assert len(m_der.dcache_calls) == 1 and len(m_der.icache_calls) == 1

    # 3. Bad magic header -> 233 and freed.
    bad_magic = bytearray(card_files["script/KS2RP01/NOP.BIN"])
    bad_magic[0:4] = b"BAD!"
    m_der.fs[r"C:\script\KS2RP01\BADMAGIC.BIN"] = bytes(bad_magic)
    rc_bad = m_der.exec_stage_at(0x411FAE61, "KS2_RP01", r"C:\script\KS2RP01\BADMAGIC.BIN")
    assert rc_bad == 233, f"expected 233 for bad magic, got {rc_bad}"
    assert m_der.alloc_count == 2 and m_der.free_count == 2 and not m_der.active_allocs

    # 4. Bad checksum -> 233 and freed.
    bad_cksum = bytearray(card_files["script/KS2RP01/NOP.BIN"])
    bad_cksum[-1] ^= 0xFF
    m_der.fs[r"C:\script\KS2RP01\BADCKSUM.BIN"] = bytes(bad_cksum)
    rc_ck = m_der.exec_stage_at(0x411FAE61, "KS2_RP01", r"C:\script\KS2RP01\BADCKSUM.BIN")
    assert rc_ck == 233, f"expected 233 for bad checksum, got {rc_ck}"
    assert m_der.alloc_count == 3 and m_der.free_count == 3 and not m_der.active_allocs

    # 5. RAMRW.BIN overlap guard -> 0x4B32E001 without touching RAM.
    m_ov = SimulatedKS2(card_files, alloc_base=RAM_TARGET_ADDR - 0x100)
    m_ov.mem.write_bytes(0x411FAE60, derived_stage)
    # Note: 0x411FAE90 is outside K3STAGE's DRAM range check [0x42780000, 0x5FF9C000],
    # so invoke RAMRW.BIN directly to verify its internal overlap guard.
    ramrw_code = card_files["script/KS2RP01/RAMRW.BIN"][64:]
    m_ov.mem.write_bytes(0x42800040, ramrw_code)
    m_ov.mem.write_u32(RAM_TARGET_ADDR, 0x13572468)
    cpu = ArmThumbEmulator(m_ov.mem, {})
    rc_ov = cpu.call(0x42800040, (0x42800000, RAM_TARGET_ADDR - 0x100))
    assert rc_ov == 0x4B32E001, f"expected overlap error 0x4B32E001, got 0x{u32(rc_ov):08X}"
    assert m_ov.mem.read_u32(RAM_TARGET_ADDR) == 0x13572468
    print("[PASS] direct derived launcher & payload checks")


def test_ttl_happy_path(card_files: dict[str, bytes]) -> None:
    m = SimulatedKS2(card_files)
    ttl = card_files["script/startup.ttl"].decode("ascii")
    TTLRunner(m, ttl).run()

    result = m.fs[r"C:\script\KS2RP01\RESULT.TXT"].decode("ascii").strip()
    expected = (
        "KS2RP01 STATUS=0 NOP_RC=1261588481 RW_RC=1261588482 "
        "RAM_INIT=324478056 RAM_POST=610800471 CLEANUP=1 COUNT_AFTER=243"
    )
    assert result == expected, f"unexpected RESULT.TXT:\n  got:  {result}\n  want: {expected}"
    assert m.fs[r"C:\script\KS2RP01\NOPPRE.TXT"].decode("ascii").strip().startswith("KS2RP01 STAGE=NOP_PRE")
    assert m.fs[r"C:\script\KS2RP01\NOPRET.TXT"].decode("ascii").strip() == "KS2RP01 STAGE=NOP_RET RC=1261588481"
    assert m.fs[r"C:\script\KS2RP01\RWPRE.TXT"].decode("ascii").strip() == (
        "KS2RP01 STAGE=RW_PRE ADDR=1092595600 INIT_READ=324478056"
    )
    assert m.fs[r"C:\script\KS2RP01\RWRET.TXT"].decode("ascii").strip() == (
        "KS2RP01 STAGE=RW_RET RC=1261588482 POST_READ=610800471"
    )
    slot = CMD_TABLE_ADDR + 243 * 36
    assert m.mem.read_bytes(slot, 392) == m.initial_span, "392 B staging span not restored"
    assert m.mem.read_u16(CTRL_ADDR + 4) == 243, "cmd_count not restored to 243"
    assert m.alloc_count == 2 and m.free_count == 2 and not m.active_allocs
    print("[PASS] TTL end-to-end happy path (real launcher + both payloads + cleanup)")


def test_ttl_noop_failure_skips_ram_rw(card_files: dict[str, bytes]) -> None:
    broken = dict(card_files)
    bad_nop = bytearray(broken["script/KS2RP01/NOP.BIN"])
    bad_nop[12] ^= 0x01  # corrupt checksum
    broken["script/KS2RP01/NOP.BIN"] = bytes(bad_nop)

    m = SimulatedKS2(broken)
    TTLRunner(m, broken["script/startup.ttl"].decode("ascii")).run()

    result = m.fs[r"C:\script\KS2RP01\RESULT.TXT"].decode("ascii").strip()
    assert result == (
        "KS2RP01 STATUS=40 NOP_RC=233 RW_RC=-1 RAM_INIT=-1 RAM_POST=-1 CLEANUP=1 COUNT_AFTER=243"
    ), f"unexpected RESULT.TXT on noop failure: {result}"
    assert r"C:\script\KS2RP01\RWPRE.TXT" not in m.fs, "RAMRW should be skipped when NOP fails"
    assert r"C:\script\KS2RP01\RWRET.TXT" not in m.fs, "RAMRW should be skipped when NOP fails"
    slot = CMD_TABLE_ADDR + 243 * 36
    assert m.mem.read_bytes(slot, 392) == m.initial_span
    assert m.mem.read_u16(CTRL_ADDR + 4) == 243
    assert m.alloc_count == 1 and m.free_count == 1 and not m.active_allocs
    print("[PASS] TTL noop failure skips RAM R/W and cleans up cleanly")


def test_ttl_ram_init_mismatch(card_files: dict[str, bytes]) -> None:
    m = SimulatedKS2(card_files)

    def perturb_before_ramrw(machine: SimulatedKS2, cmd: str, path: str) -> None:
        if path.endswith("RAMRW.BIN"):
            machine.mem.write_u32(RAM_TARGET_ADDR, 0x0BADF00D)

    m.before_cmd_hook = perturb_before_ramrw
    TTLRunner(m, card_files["script/startup.ttl"].decode("ascii")).run()

    result = m.fs[r"C:\script\KS2RP01\RESULT.TXT"].decode("ascii").strip()
    assert result == (
        "KS2RP01 STATUS=51 NOP_RC=1261588481 RW_RC=1261625346 "
        "RAM_INIT=324478056 RAM_POST=195948557 CLEANUP=1 COUNT_AFTER=243"
    ), f"unexpected RESULT.TXT on RAM init mismatch: {result}"
    slot = CMD_TABLE_ADDR + 243 * 36
    assert m.mem.read_bytes(slot, 392) == m.initial_span
    assert m.mem.read_u16(CTRL_ADDR + 4) == 243
    assert m.alloc_count == 2 and m.free_count == 2 and not m.active_allocs
    print("[PASS] TTL RAM initial value mismatch reports 0x4B32E002 and restores span")


def test_ttl_early_exit_cleanup(card_files: dict[str, bytes]) -> None:
    # Case A: pre-arming exit (wrong cmd_count)
    m1 = SimulatedKS2(card_files)
    m1.mem.write_u16(CTRL_ADDR + 4, 242)
    TTLRunner(m1, card_files["script/startup.ttl"].decode("ascii")).run()
    res1 = m1.fs[r"C:\script\KS2RP01\RESULT.TXT"].decode("ascii").strip()
    assert res1.startswith("KS2RP01 STATUS=20 ") and "CLEANUP=0" in res1, f"unexpected pre-arming exit: {res1}"
    assert m1.mem.read_u16(CTRL_ADDR + 4) == 242

    # Case B: post-arming early exit (STAGE.BIN truncated -> compare_dump fails at status=31 -> io_fail -> cleanup)
    broken = dict(card_files)
    broken["script/KS2RP01/STAGE.BIN"] = broken["script/KS2RP01/STAGE.BIN"][:200]
    m2 = SimulatedKS2(broken)
    TTLRunner(m2, broken["script/startup.ttl"].decode("ascii")).run()
    res2 = m2.fs[r"C:\script\KS2RP01\RESULT.TXT"].decode("ascii").strip()
    assert res2 == (
        "KS2RP01 STATUS=131 NOP_RC=-1 RW_RC=-1 RAM_INIT=-1 RAM_POST=-1 CLEANUP=1 COUNT_AFTER=243"
    ), f"unexpected post-arming early exit: {res2}"
    slot = CMD_TABLE_ADDR + 243 * 36
    assert m2.mem.read_bytes(slot, 392) == m2.initial_span
    assert m2.mem.read_u16(CTRL_ADDR + 4) == 243
    print("[PASS] TTL pre-arming & post-arming early-exit cleanup checks")


def test_hashes_and_sndbuf_regression() -> None:
    # 1. Verify Stage 1 SHA256SUMS
    subprocess.run(["sha256sum", "-c", "SHA256SUMS"], cwd=ARTIFACTS_DIR, check=True)

    # 2. Verify reference inputs untouched
    assert hashlib.sha256((REFERENCE_DIR / "DEVELOP.MOD").read_bytes()).hexdigest() == KEY_SHA256
    assert (REFERENCE_DIR / "00077860.551").read_bytes() == b"[SCRIPT_EN_MODE EN]\r\n"
    assert (
        hashlib.sha256((REFERENCE_DIR / "script" / "KS2R68" / "K3STAGE.BIN").read_bytes()).hexdigest()
        == REF_STAGE_SHA256
    )

    # 3. Verify ordinary 16 KiB sndbuf card still builds identically without regressions
    with TemporaryDirectory(prefix="ks2-sndbuf-reg-") as tmp:
        tmp_path = Path(tmp)
        subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "patches" / "ks2-sndbuf" / "build_cards.py"),
                "--size-kib",
                "16",
                "--reference",
                str(REFERENCE_DIR),
                "--out",
                str(tmp_path),
            ],
            check=True,
            capture_output=True,
        )
        subprocess.run(["sha256sum", "-c", "SHA256SUMS"], cwd=tmp_path, check=True, capture_output=True)
        existing_sums = REPO_ROOT / "patches" / "ks2-sndbuf" / "local" / "artifacts" / "16kib" / "SHA256SUMS"
        if existing_sums.exists():
            assert (tmp_path / "SHA256SUMS").read_text(encoding="ascii") == existing_sums.read_text(encoding="ascii"), (
                "ordinary 16 KiB sndbuf SHA256SUMS drifted!"
            )
    print("[PASS] Stage 1 SHA256SUMS, reference hashes, and ordinary 16 KiB card regression")


def test_stage2_reproducibility_and_matrix() -> None:
    spec_path = PATCH_DIR / "specs" / "stage2_diag.json"
    stage2_dir = PATCH_DIR / "local" / "artifacts" / "ks2-v120-ram-patch-stage2-diag"
    stage2_zip = stage2_dir / "ks2-v120-ram-patch-stage2-diag.zip"
    assert stage2_zip.exists(), f"missing Stage 2 archive: {stage2_zip}"
    subprocess.run(["sha256sum", "-c", "SHA256SUMS"], cwd=stage2_dir, check=True, capture_output=True)

    # 1. Reproducibility: two independent builds produce byte-for-byte identical SHA256SUMS.
    with TemporaryDirectory(prefix="ks2-s2-a-") as ta, TemporaryDirectory(prefix="ks2-s2-b-") as tb:
        for tdir in (ta, tb):
            subprocess.run(
                [
                    sys.executable,
                    str(PATCH_DIR / "build_cards.py"),
                    "--spec",
                    str(spec_path),
                    "--reference",
                    str(REFERENCE_DIR),
                    "--out",
                    tdir,
                ],
                check=True,
                capture_output=True,
            )
        sums_a = (Path(ta) / "SHA256SUMS").read_text(encoding="ascii")
        sums_b = (Path(tb) / "SHA256SUMS").read_text(encoding="ascii")
        sums_cur = (stage2_dir / "SHA256SUMS").read_text(encoding="ascii")
        assert sums_a == sums_b == sums_cur, "Stage 2 build is not byte-for-byte reproducible!"

    cf = load_zip_files(stage2_zip)
    ttl = cf["script/startup.ttl"].decode("ascii")
    slot = CMD_TABLE_ADDR + 243 * 36

    # 2. Happy path
    m_ok = SimulatedKS2(cf)
    TTLRunner(m_ok, ttl).run()
    res_ok = m_ok.fs[r"C:\script\KS2RP02\RESULT.TXT"].decode("ascii").strip()
    assert res_ok == (
        "KS2RP02 STATUS=0 PHASE=DONE CLEANUP=1 COUNT_AFTER=243 "
        "S1_RC=1261588481 S2_RC=1261588482 S2_INIT=324478056 S2_POST=610800471"
    ), f"unexpected Stage 2 happy RESULT.TXT: {res_ok}"
    phase_ok = m_ok.fs[r"C:\script\KS2RP02\PHASE.TXT"].decode("ascii").strip()
    assert phase_ok == "KS2RP02 PHASE=DONE STATUS=0 ARMED=0 CLEANUP=1", f"unexpected PHASE.TXT: {phase_ok}"
    assert m_ok.mem.read_bytes(slot, 392) == m_ok.initial_span
    assert m_ok.mem.read_u16(CTRL_ADDR + 4) == 243
    assert m_ok.alloc_count == 2 and m_ok.free_count == 2 and not m_ok.active_allocs

    # 3. Firmware version mismatch -> STATUS=10, PHASE.TXT pinpoints BOOT
    m_fw = SimulatedKS2(cf)
    m_fw.mem.write_u32(FW_FINGERPRINT_ADDR, 0xDEADBEEF)
    TTLRunner(m_fw, ttl).run()
    res_fw = m_fw.fs[r"C:\script\KS2RP02\RESULT.TXT"].decode("ascii").strip()
    assert res_fw.startswith("KS2RP02 STATUS=10 PHASE=BOOT CLEANUP=0"), f"unexpected fw fail: {res_fw}"
    assert m_fw.fs[r"C:\script\KS2RP02\PHASE.TXT"].decode("ascii").strip().startswith("KS2RP02 PHASE=BOOT ")

    # 4. Cache SWI mismatch -> STATUS=11, PHASE.TXT pinpoints FW_OK
    m_swi = SimulatedKS2(cf)
    m_swi.mem.write_u32(SWI_ICACHE_ADDR, 0xE1A00000)
    TTLRunner(m_swi, ttl).run()
    res_swi = m_swi.fs[r"C:\script\KS2RP02\RESULT.TXT"].decode("ascii").strip()
    assert res_swi.startswith("KS2RP02 STATUS=11 PHASE=FW_OK CLEANUP=0"), f"unexpected swi fail: {res_swi}"

    # 5. Payload checksum failure -> S1_RC=233, skips S2, cleans up
    cf_bad = dict(cf)
    bad_nop = bytearray(cf_bad["script/KS2RP02/NOP.BIN"])
    bad_nop[12] ^= 0x55
    cf_bad["script/KS2RP02/NOP.BIN"] = bytes(bad_nop)
    m_ck = SimulatedKS2(cf_bad)
    TTLRunner(m_ck, ttl).run()
    res_ck = m_ck.fs[r"C:\script\KS2RP02\RESULT.TXT"].decode("ascii").strip()
    assert res_ck == (
        "KS2RP02 STATUS=40 PHASE=SPAN_RESTORED CLEANUP=1 COUNT_AFTER=243 "
        "S1_RC=233 S2_RC=-1 S2_INIT=-1 S2_POST=-1"
    ), f"unexpected checksum fail: {res_ck}"
    assert r"C:\script\KS2RP02\S2PRE.TXT" not in m_ck.fs
    assert m_ck.mem.read_bytes(slot, 392) == m_ck.initial_span
    assert m_ck.alloc_count == 1 and m_ck.free_count == 1 and not m_ck.active_allocs

    # 6. Entry pointer verification failure -> STATUS=32, revokes command & restores span
    m_ptr = SimulatedKS2(cf)
    orig_dispatch = m_ptr.dispatch_command

    def corrupt_slot_ptr(cmdline: str) -> int:
        rc = orig_dispatch(cmdline)
        if cmdline == f"SYS_reg set {slot} 4 {0x411FAE61}":
            m_ptr.mem.write_u32(slot, 0x411FAE60)  # missing Thumb bit +1
        return rc

    m_ptr.dispatch_command = corrupt_slot_ptr  # type: ignore[method-assign]
    TTLRunner(m_ptr, ttl).run()
    res_ptr = m_ptr.fs[r"C:\script\KS2RP02\RESULT.TXT"].decode("ascii").strip()
    assert res_ptr.startswith("KS2RP02 STATUS=32 PHASE=SPAN_RESTORED CLEANUP=1 COUNT_AFTER=243"), (
        f"unexpected entry ptr fail: {res_ptr}"
    )
    assert m_ptr.mem.read_bytes(slot, 392) == m_ptr.initial_span
    assert m_ptr.mem.read_u16(CTRL_ADDR + 4) == 243

    # 7. Post-call RAM readback failure -> STATUS=51, cleans up cleanly
    m_rb = SimulatedKS2(cf)
    orig_exec = m_rb.exec_stage_at

    def spoof_ramrw_without_write(stage_ptr: int, cmd_name: str, arg_path: str) -> int:
        rc = orig_exec(stage_ptr, cmd_name, arg_path)
        if arg_path.endswith("RAMRW.BIN"):
            m_rb.mem.write_u32(RAM_TARGET_ADDR, 0x13572468)  # revert RAM before TTL readback
        return rc

    m_rb.exec_stage_at = spoof_ramrw_without_write  # type: ignore[method-assign]
    TTLRunner(m_rb, ttl).run()
    res_rb = m_rb.fs[r"C:\script\KS2RP02\RESULT.TXT"].decode("ascii").strip()
    assert res_rb == (
        "KS2RP02 STATUS=51 PHASE=SPAN_RESTORED CLEANUP=1 COUNT_AFTER=243 "
        "S1_RC=1261588481 S2_RC=1261588482 S2_INIT=324478056 S2_POST=324478056"
    ), f"unexpected readback fail: {res_rb}"
    assert m_rb.mem.read_bytes(slot, 392) == m_rb.initial_span
    assert m_rb.mem.read_u16(CTRL_ADDR + 4) == 243
    assert m_rb.alloc_count == 2 and m_rb.free_count == 2 and not m_rb.active_allocs
    print("[PASS] Stage 2 reproducibility, staged PHASE.TXT, and full fault matrix")


def test_stage3_lifecycle_and_early_exit() -> None:
    slot = CMD_TABLE_ADDR + 243 * 36

    # 1. Stage 3 repeated lifecycle (2 full register -> stage -> run x2 -> revoke -> restore cycles)
    s3_dir = PATCH_DIR / "local" / "artifacts" / "ks2-v120-ram-patch-stage3-lifecycle"
    s3_zip = s3_dir / "ks2-v120-ram-patch-stage3-lifecycle.zip"
    assert s3_zip.exists(), f"missing Stage 3 lifecycle archive: {s3_zip}"
    subprocess.run(["sha256sum", "-c", "SHA256SUMS"], cwd=s3_dir, check=True, capture_output=True)

    cf3 = load_zip_files(s3_zip)
    m3 = SimulatedKS2(cf3)
    TTLRunner(m3, cf3["script/startup.ttl"].decode("ascii")).run()
    res3 = m3.fs[r"C:\script\KS2RP03\RESULT.TXT"].decode("ascii").strip()
    assert res3 == (
        "KS2RP03 STATUS=0 PHASE=DONE CLEANUP=1 COUNT_AFTER=243 CYCLES=2 "
        "S1_RC=1261588481 S2_RC=1261588482 S2_INIT=324478056 S2_POST=610800471"
    ), f"unexpected Stage 3 lifecycle RESULT.TXT: {res3}"
    assert m3.mem.read_bytes(slot, 392) == m3.initial_span
    assert m3.mem.read_u16(CTRL_ADDR + 4) == 243
    assert m3.alloc_count == 4 and m3.free_count == 4 and not m3.active_allocs

    # 2. Stage 3 controlled early-exit recovery (forces mismatch on S1, skips S2, cleans up)
    s4_dir = PATCH_DIR / "local" / "artifacts" / "ks2-v120-ram-patch-stage3-early-exit"
    s4_zip = s4_dir / "ks2-v120-ram-patch-stage3-early-exit.zip"
    assert s4_zip.exists(), f"missing Stage 3 early-exit archive: {s4_zip}"
    subprocess.run(["sha256sum", "-c", "SHA256SUMS"], cwd=s4_dir, check=True, capture_output=True)

    cf4 = load_zip_files(s4_zip)
    m4 = SimulatedKS2(cf4)
    TTLRunner(m4, cf4["script/startup.ttl"].decode("ascii")).run()
    res4 = m4.fs[r"C:\script\KS2RP04\RESULT.TXT"].decode("ascii").strip()
    assert res4 == (
        "KS2RP04 STATUS=40 PHASE=SPAN_RESTORED CLEANUP=1 COUNT_AFTER=243 "
        "S1_RC=1261588481 S2_RC=-1 S2_INIT=-1 S2_POST=-1"
    ), f"unexpected Stage 3 early-exit RESULT.TXT: {res4}"
    assert r"C:\script\KS2RP04\S2PRE.TXT" not in m4.fs
    assert m4.mem.read_bytes(slot, 392) == m4.initial_span
    assert m4.mem.read_u16(CTRL_ADDR + 4) == 243
    assert m4.alloc_count == 1 and m4.free_count == 1 and not m4.active_allocs
    print("[PASS] Stage 3 repeated-lifecycle (2 cycles, 4 alloc/free) and controlled early-exit recovery")


def main() -> None:
    zip_path = ARTIFACTS_DIR / "ks2-v120-ram-patch-stage1.zip"
    if not zip_path.exists():
        raise SystemExit(f"missing Stage 1 archive: {zip_path}; run build_cards.py first")
    card_files = load_zip_files(zip_path)
    test_direct_launcher(card_files)
    test_ttl_happy_path(card_files)
    test_ttl_noop_failure_skips_ram_rw(card_files)
    test_ttl_ram_init_mismatch(card_files)
    test_ttl_early_exit_cleanup(card_files)
    test_stage2_reproducibility_and_matrix()
    test_stage3_lifecycle_and_early_exit()
    test_hashes_and_sndbuf_regression()
    print("ALL OFFLINE VERIFICATION CHECKS PASSED.")


if __name__ == "__main__":
    main()
