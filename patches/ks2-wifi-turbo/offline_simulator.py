"""ARM/Thumb and TTL simulation shared by the Wi-Fi Turbo offline checks.

Adapted from the RAM Patch, HTTP accel, and fast8080 verifiers on dev.
"""
from __future__ import annotations

import re
import struct
from pathlib import Path
from zipfile import ZipFile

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


class ExtendedArmThumbEmulator(ArmThumbEmulator):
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
            addr = u32(base + imm8) if u else u32(base - imm8)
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
                addr = u32(base - 4 * len(regs))
                if w:
                    self.r[rn] = addr
                for idx, reg in enumerate(regs):
                    self.mem.write_u32(addr + 4 * idx, self.r[reg])
                self.r[15] = next_pc
                return
            if l and not p and u:  # LDMIA
                addr = base
                if w:
                    self.r[rn] = u32(base + 4 * len(regs))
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
            off_val = u32(self.r[rm] << shift_imm)
            addr = u32(self.r[rn] + off_val) if u else u32(self.r[rn] - off_val)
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
                op2 = ror32(ins & 0xFF, rot)
            else:
                rm = ins & 0xF
                shift_type = (ins >> 5) & 3
                val = self.r[rm]
                if (ins >> 4) & 1:  # register-specified shift
                    shift_amt = self.r[(ins >> 8) & 0xF] & 0xFF
                    if shift_type == 0:
                        op2 = 0 if shift_amt >= 32 else u32(val << shift_amt)
                    elif shift_type == 1:
                        op2 = 0 if shift_amt >= 32 else (val >> shift_amt)
                    elif shift_type == 2:
                        op2 = u32(s32(val) >> min(shift_amt, 31))
                    else:
                        op2 = ror32(val, shift_amt)
                else:
                    shift_imm = (ins >> 7) & 0x1F
                    if shift_type == 0:
                        op2 = u32(val << shift_imm)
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
                res = u32(rn_val | op2)
                self.r[rd] = res
                if s:
                    self.set_nz(res)
                self.r[15] = next_pc
                return
            if op == 0xE:  # BIC
                res = u32(rn_val & ~op2)
                self.r[rd] = res
                if s:
                    self.set_nz(res)
                self.r[15] = next_pc
                return
            if op == 0xD:  # MOV / LSL / LSR
                self.r[rd] = u32(op2)
                if s:
                    self.set_nz(op2)
                self.r[15] = next_pc
                return
        super()._step_arm()


class FullArmV7Emulator(ExtendedArmThumbEmulator):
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
            self.r[rd] = ror32(self.r[rm], rot) & 0xFF
            self.r[15] = next_pc
            return
        if (ins & 0x0FFF00F0) == 0x06FF0070:  # UXTH Rd, Rm
            rd = (ins >> 12) & 0xF
            rm = ins & 0xF
            rot = ((ins >> 10) & 3) * 8
            self.r[rd] = ror32(self.r[rm], rot) & 0xFFFF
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
            off_val = u32(self.r[rm] << shift_imm)
            base = self.r[rn]
            offset_addr = u32(base + off_val) if u else u32(base - off_val)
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
            offset_addr = u32(base + imm12) if u else u32(base - imm12)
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
                    op2 = ror32(ins & 0xFF, rot)
                else:
                    rm = ins & 0xF
                    shift_imm = (ins >> 7) & 0x1F
                    shift_type = (ins >> 5) & 3
                    val = self.r[rm]
                    if shift_type == 0:
                        op2 = u32(val << shift_imm)
                    elif shift_type == 1:
                        op2 = 0 if shift_imm == 0 else (val >> shift_imm)
                    elif shift_type == 2:
                        op2 = u32(s32(val) >> (31 if shift_imm == 0 else shift_imm))
                    else:
                        op2 = ror32(val, shift_imm)
                rn_val = (pc + 8) if rn == 15 else self.r[rn]
                if op == 0x0:  # AND
                    res = u32(rn_val & op2)
                    self.r[rd] = res
                    if s:
                        self.set_nz(res)
                elif op == 0x1:  # EOR
                    res = u32(rn_val ^ op2)
                    self.r[rd] = res
                    if s:
                        self.set_nz(res)
                elif op == 0x3:  # RSB
                    self.r[rd] = self.add_with_carry(~rn_val, op2, 1, bool(s))
                elif op == 0xB:  # CMN
                    self.add_with_carry(rn_val, op2, 0, True)
                elif op == 0xF:  # MVN
                    res = u32(~op2)
                    self.r[rd] = res
                    if s:
                        self.set_nz(res)
                self.r[15] = next_pc
                return
        super()._step_arm()
