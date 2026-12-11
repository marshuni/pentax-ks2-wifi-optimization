.syntax unified
.arch armv7-a
.arm
.text
.global ks2_retry_10
.type ks2_retry_10, %function

ks2_retry_10:
    push {r4, r5, r6, lr}
    ldr r4, =0x4088d374
    ldr r0, [r4, #-4]
    ldr r1, =0x0a000002
    cmp r0, r1
    bne wrong_image
    ldr r0, [r4]
    ldr r1, =0xe1a00004
    cmp r0, r1
    bne wrong_image
    ldr r0, [r4, #4]
    ldr r1, =0xebed2b3b
    cmp r0, r1
    bne wrong_image

    @ Use the K-S2 1.20 cache wrappers also called by the reference stage.
    ldr r6, =0x40865088
    ldr r0, [r6, #16]
    ldr r1, =0xef00000c
    cmp r0, r1
    bne wrong_image
    ldr r0, [r6, #40]
    ldr r1, =0xef00000d
    cmp r0, r1
    bne wrong_image

    ldr r5, =0xe3a0000a
    str r5, [r4]
    mov r0, r4
    mov r1, #4
    blx r6
    dsb sy
    mov r0, r4
    mov r1, #4
    add r12, r6, #24
    blx r12
    dsb sy
    isb sy

    ldr r0, [r4]
    cmp r0, r5
    ldreq r0, =0x4b533210
    mvnne r0, #1
    pop {r4, r5, r6, pc}

wrong_image:
    mvn r0, #0
    pop {r4, r5, r6, pc}
.size ks2_retry_10, .-ks2_retry_10
.ltorg
