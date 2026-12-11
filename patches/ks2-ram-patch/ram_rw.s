.syntax unified
.arch armv7-a
.arm
.text
.global ks2_rp_ram_rw
.type ks2_rp_ram_rw, %function

@ Short-lived ARM payload for Stage 1 writable RAM read/write verification.
@ Entry: r0 = aligned payload base (r4), r1 = raw 16 KiB allocation (r6).
@ Target: 0x411FAF90 (aligned word inside the backed-up 392 B staging span,
@         outside the 36 B command slot and 292 B launcher).
@ Returns:
@   0x4B325002 on success (expected initial value observed, new value written & read back)
@   0x4B32E001 if target overlaps [r1, r1 + 0x4000) or [r0, r0 + 0x2000)
@   0x4B32E002 if initial value != 0x13572468
@   0x4B32E003 if readback value != 0x24681357
ks2_rp_ram_rw:
    ldr r2, =0x411faf90

    @ Ensure [r2, r2 + 4) does not overlap raw allocation [r1, r1 + 0x4000).
    add r3, r1, #0x4000
    cmp r2, r3
    bhs check_aligned_range
    add r3, r2, #4
    cmp r3, r1
    bhi overlap_err

check_aligned_range:
    @ Ensure [r2, r2 + 4) does not overlap aligned payload buffer [r0, r0 + 0x2000).
    add r3, r0, #0x2000
    cmp r2, r3
    bhs check_initial
    add r3, r2, #4
    cmp r3, r0
    bhi overlap_err

check_initial:
    ldr r3, [r2]
    ldr r12, =0x13572468
    cmp r3, r12
    bne init_mismatch

    ldr r12, =0x24681357
    str r12, [r2]
    dsb sy
    ldr r3, [r2]
    cmp r3, r12
    bne readback_mismatch

    ldr r0, =0x4b325002
    bx lr

overlap_err:
    ldr r0, =0x4b32e001
    bx lr

init_mismatch:
    ldr r0, =0x4b32e002
    bx lr

readback_mismatch:
    ldr r0, =0x4b32e003
    bx lr
.size ks2_rp_ram_rw, .-ks2_rp_ram_rw
.ltorg
