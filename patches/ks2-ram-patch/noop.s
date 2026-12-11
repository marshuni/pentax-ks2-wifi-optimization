.syntax unified
.arch armv7-a
.arm
.text
.global ks2_rp_noop
.type ks2_rp_noop, %function

@ Minimal short-lived ARM payload for Stage 1 RAM Patch verification.
@ Preserves all callee-saved registers and returns the fixed sentinel 0x4B325001.
ks2_rp_noop:
    ldr r0, =0x4b325001
    bx lr
.size ks2_rp_noop, .-ks2_rp_noop
.ltorg
