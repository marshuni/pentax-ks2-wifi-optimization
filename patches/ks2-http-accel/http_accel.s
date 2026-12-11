.syntax unified
.arch armv7-a
.arm
.text
.global ks2_http_accel_init
.type ks2_http_accel_init, %function

@ K-S2 1.20 Track 1 v2 Resident HTTP Accelerator (Zero read-only page writes).
@ Loaded by reference K3STAGE.BIN into 32-byte aligned r4 (16 KiB resident DRAM).
@ Returns r4 + 0x2000 (state block) on success so K3STAGE.BIN retains the allocation;
@ returns 0 on any preflight failure so K3STAGE.BIN frees the allocation.
@
@ Strategy:
@   1. Tune listen_sock (+0x58=16384, +0x5c=2048, +0x120=rtoMin 120ms), inherited by
@      all accepted port-80 child sockets in FUN_406380cc.
@   2. Register TM_CB_ACCEPT (+0xC8 |= 0x0002) on listen_sock -> listener_cb attaches
@      write_cb (+0xC8 = 0x0300, SEND_READY | SEND_COMPL) to accepted port-80 children.
@   3. In write_cb(fd, flags), look up the matching HTTP session in 0x40D53D34:
@      - While actively streaming a large body chunk (slot_state != 0 && remaining > 16384),
@        clear O_NONBLOCK (bit 0x80) in child_sock + 0x30 so Treck send() blocks on
@        socket + 0x98 and wakes up immediately on ACK (bypassing 25-tick dly_tsk).
@      - As soon as remaining <= 16384 or session is idle/unmatched, automatically restore
@        bit 0x80 (O_NONBLOCK) so keep-alive recv() never blocks after response completion.
@
@ State block layout at state = r4 + 0x2000:
@   +0x00: magic = 0x4B534131 ("KSA1")
@   +0x04: listen_sock
@   +0x08: listen_fd
@   +0x0C: old_rto_min
@   +0x10: new_rto_min
@   +0x14: tick_len
@   +0x18: accept_cb_count
@   +0x1C: write_cb_count
@   +0x20: blocking_on_count
@   +0x24: blocking_off_count
@   +0x28: attached_child_count
@   +0x2C: reserved (0)

ks2_http_accel_init:
    push {r4, r5, r6, r7, r8, r9, lr}
    mov r4, r0                      @ r4 = aligned payload base
    add r5, r4, #0x2000             @ r5 = state block (r4 + 8192)

    @ Check HTTP host object and ready flag at 0x40D0B7E4 / 0x40D0B7E8.
    ldr r3, =0x40d0b7e4
    ldr r6, [r3]                    @ r6 = host
    ldr r0, [r3, #4]                @ ready
    cmp r0, #1
    bne init_fail
    ldr r1, =0x40dba848             @ Treck pool start
    ldr r2, =0x40dc6848             @ Treck pool end
    cmp r6, r1
    blo init_fail
    cmp r6, r2
    bhs init_fail
    tst r6, #3
    bne init_fail

    @ Read listen_fd at host + 100 and resolve listen_sock via sock_table at 0x40DBA484.
    ldr r7, [r6, #100]              @ r7 = listen_fd
    cmp r7, #64
    bhs init_fail
    ldr r3, =0x40dba484
    ldr r3, [r3]                    @ r3 = sock_table
    cmp r3, r1
    blo init_fail
    cmp r3, r2
    bhs init_fail
    ldr r8, [r3, r7, lsl #2]        @ r8 = listen_sock
    cmp r8, r1
    blo init_fail
    cmp r8, r2
    bhs init_fail
    tst r8, #3
    bne init_fail

    @ Confirm listen_sock->fd (+0xB8) == listen_fd and port 80 (+0x36 == 0x5000).
    ldr r0, [r8, #0xb8]
    cmp r0, r7
    bne init_fail
    ldrh r0, [r8, #0x36]
    cmp r0, #0x5000
    bne init_fail

    @ Tune listen_sock (inherited by accepted child sockets in FUN_406380cc):
    mov r0, #16384
    str r0, [r8, #0x58]
    mov r0, #2048
    str r0, [r8, #0x5c]

    ldr r9, [r8, #0x120]            @ r9 = old_rto_min
    ldr r3, =0x40d0dbc0
    ldr r3, [r3]                    @ r3 = tvTickLength
    mov r0, r9
    cmp r9, #500
    movhs r0, #120
    bhs clamp_rto
    cmp r9, #50
    lsrhs r0, r9, #3
clamp_rto:
    lsl r1, r3, #1                  @ min_safe = tick_len * 2
    cmp r1, #10
    movlo r1, #10
    cmp r0, r1
    movlo r0, r1
    str r0, [r8, #0x120]            @ write new_rto_min

    @ Populate state block at r5 = r4 + 0x2000.
    ldr r1, =0x4b534131             @ "KSA1"
    str r1, [r5, #0x00]
    str r8, [r5, #0x04]             @ listen_sock
    str r7, [r5, #0x08]             @ listen_fd
    str r9, [r5, #0x0c]             @ old_rto_min
    str r0, [r5, #0x10]             @ new_rto_min
    str r3, [r5, #0x14]             @ tick_len
    mov r2, #0
    str r2, [r5, #0x18]             @ accept_cb_count
    str r2, [r5, #0x1c]             @ write_cb_count
    str r2, [r5, #0x20]             @ blocking_on_count
    str r2, [r5, #0x24]             @ blocking_off_count
    str r2, [r5, #0x28]             @ attached_child_count
    str r2, [r5, #0x2c]

    @ Store state pointer in PC-relative resident slot so callbacks can find it.
    adr r1, state_ptr_slot
    str r5, [r1]

    @ Register native Treck accept callback on listen_sock (+0x88, +0xC8 |= 0x0002).
    adr r0, listener_cb
    str r0, [r8, #0x88]
    dmb ish
    ldrh r1, [r8, #0xc8]
    orr r1, r1, #0x0002             @ TM_CB_ACCEPT
    strh r1, [r8, #0xc8]
    dmb ish

    mov r0, r5                      @ return r4 + 0x2000 so K3STAGE.BIN keeps allocation
    pop {r4, r5, r6, r7, r8, r9, pc}

init_fail:
    mov r0, #0
    pop {r4, r5, r6, r7, r8, r9, pc}


@ Treck listener accept callback: void listener_cb(int listen_fd, int flags)
@ Scans sock_table for newly accepted port-80 child sockets and attaches write_cb.
listener_cb:
    push {r4, r5, r6, r7, r8, lr}
    ldr r4, state_ptr_slot
    cmp r4, #0
    beq lcb_done

    ldr r0, [r4, #0x18]
    add r0, r0, #1
    str r0, [r4, #0x18]             @ accept_cb_count++

    ldr r5, [r4, #0x04]             @ r5 = listen_sock
    ldr r3, =0x40dba484
    ldr r6, [r3]                    @ r6 = sock_table
    ldr r1, =0x40dba848             @ Treck pool start
    ldr r3, =0x40dc6848             @ Treck pool end
    cmp r6, r1
    blo lcb_done
    cmp r6, r3
    bhs lcb_done

    adr r7, write_cb
    mov r8, #0                      @ fd index 0..63
lcb_loop:
    ldr r2, [r6, r8, lsl #2]        @ s = sock_table[fd]
    cmp r2, r1
    blo lcb_next
    cmp r2, r3
    bhs lcb_next
    tst r2, #3
    bne lcb_next
    cmp r2, r5                      @ skip listen_sock itself
    beq lcb_next
    ldrh r0, [r2, #0x36]
    cmp r0, #0x5000                 @ local port 80?
    bne lcb_next
    ldrh r0, [r2, #0xc8]
    cmp r0, #0                      @ already has a callback?
    bne lcb_next

    @ Attach write_cb (+0x88) and enable SEND_READY | SEND_COMPL (+0xC8 = 0x0300).
    str r7, [r2, #0x88]
    dmb ish
    movw r0, #0x0300
    strh r0, [r2, #0xc8]
    dmb ish

    ldr r0, [r4, #0x28]
    add r0, r0, #1
    str r0, [r4, #0x28]             @ attached_child_count++

lcb_next:
    add r8, r8, #1
    cmp r8, #64
    blt lcb_loop

lcb_done:
    pop {r4, r5, r6, r7, r8, pc}


@ Treck child socket write-ready/complete callback: void write_cb(int fd, int flags)
@ Dynamically clears O_NONBLOCK (0x80) on child_sock + 0x30 while actively streaming a
@ >16 KiB photo body chunk, and automatically restores 0x80 when remaining <= 16384 or idle.
write_cb:
    push {r4, r5, r6, r7, r8, lr}
    mov r5, r0                      @ r5 = fd
    ldr r4, state_ptr_slot
    cmp r4, #0
    beq wcb_done

    ldr r0, [r4, #0x1c]
    add r0, r0, #1
    str r0, [r4, #0x1c]             @ write_cb_count++

    @ Validate fd < 64 and resolve child_sock = sock_table[fd] in Treck pool.
    cmp r5, #64
    bhs wcb_done
    ldr r3, =0x40dba484
    ldr r6, [r3]                    @ r6 = sock_table
    ldr r1, =0x40dba848             @ pool start
    ldr r2, =0x40dc6848             @ pool end
    cmp r6, r1
    blo wcb_done
    cmp r6, r2
    bhs wcb_done
    ldr r6, [r6, r5, lsl #2]        @ r6 = child_sock
    cmp r6, r1
    blo wcb_done
    cmp r6, r2
    bhs wcb_done
    tst r6, #3
    bne wcb_done
    ldr r0, [r4, #0x04]             @ never touch listen_sock
    cmp r6, r0
    beq wcb_done

    @ Search the 4 HTTP session slots (0x40D53D34 + i*16) for sess with sess+0x5308 == fd.
    ldr r7, =0x40d53d34
    ldr r1, =0x40d00000             @ RAM lower bound for session struct
    ldr r2, =0x41200000             @ RAM upper bound for session struct
    mov r8, #0                      @ slot index 0..3
wcb_slot_loop:
    add r3, r7, r8, lsl #4          @ slot_ptr = 0x40D53D34 + i*16
    ldrb r0, [r3, #0]               @ slot_state
    cmp r0, #0
    beq wcb_slot_next
    ldr r0, [r3, #12]               @ sess = slot->session_ptr
    cmp r0, r1
    blo wcb_slot_next
    cmp r0, r2
    bhs wcb_slot_next
    tst r0, #3
    bne wcb_slot_next

    @ Compare *(u16 *)(sess + 0x5308) == fd
    add r3, r0, #0x5300
    ldrh r3, [r3, #8]
    cmp r3, r5
    bne wcb_slot_next

    @ Matched active session! Check remaining bytes at sess + 0x4efc.
    add r3, r0, #0x4e00
    ldr r3, [r3, #0xfc]             @ remaining
    cmp r3, #16384
    bhi wcb_enable_blocking
    b wcb_restore_nonblock

wcb_slot_next:
    add r8, r8, #1
    cmp r8, #4
    blt wcb_slot_loop

    @ No active large-chunk session matched -> fail-safe restore O_NONBLOCK (0x80).
wcb_restore_nonblock:
    ldrh r0, [r6, #0x30]
    tst r0, #0x80
    bne wcb_done                    @ already non-blocking
    orr r0, r0, #0x80
    strh r0, [r6, #0x30]
    dmb ish
    ldr r0, [r4, #0x24]
    add r0, r0, #1
    str r0, [r4, #0x24]             @ blocking_off_count++
    b wcb_done

wcb_enable_blocking:
    ldrh r0, [r6, #0x30]
    tst r0, #0x80
    beq wcb_done                    @ already blocking
    bic r0, r0, #0x80
    strh r0, [r6, #0x30]
    dmb ish
    ldr r0, [r4, #0x20]
    add r0, r0, #1
    str r0, [r4, #0x20]             @ blocking_on_count++

wcb_done:
    pop {r4, r5, r6, r7, r8, pc}

.align 2
state_ptr_slot:
    .word 0

.size ks2_http_accel_init, .-ks2_http_accel_init
.ltorg
