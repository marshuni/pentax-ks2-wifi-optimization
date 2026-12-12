/*
 * K-S2 1.20 Wi-Fi Turbo Release (Dual-Route Unified Daemon)
 *
 * Combines both hardware-verified Wi-Fi acceleration tracks in a single
 * freestanding, position-independent, zero-relocation ARMv7-A binary with
 * zero read-only firmware page writes:
 *
 *   Track 1 (Port 80 Native Accelerator, ~900 KB/s, +52% vs 16 KiB baseline):
 *     - Tunes port-80 listen_sock (+0x58=16384, +0x5C=2048, +0x120=rtoMin 120 ms).
 *     - Registers native Treck TM_CB_ACCEPT on listen_sock -> attaches write_cb
 *       (SEND_READY | SEND_COMPL) to port-80 child sockets only.
 *     - Dynamically clears O_NONBLOCK (0x80) while streaming >16 KiB photo body
 *       chunks and automatically restores O_NONBLOCK for <=16 KiB / Keep-Alive.
 *
 *   Track 2 (Port 8080 Fast Photo Server, ~1.09 MB/s, >3.6x vs stock 8 KiB):
 *     - Allocates a 128 KiB sequential SD read buffer while Wi-Fi is ON (freed
 *       immediately when Wi-Fi turns OFF so full DRAM is available for shooting).
 *     - Listens on 0.0.0.0:8080 (SO_SNDBUF=12288 -> 9 MSS, SO_SNDLOWAT=2048,
 *       rtoMin=120 ms) and streams C:\DCIM\<dir>\<file> via blocking send().
 *     - Supports:
 *         GET /v1/photos/<dir>/<file>  (compatible with Pentax API + ?size=full)
 *         GET /DCIM/<dir>/<file>
 *         GET /<dir>/<file>
 *         GET / or GET /status         (JSON health & live counter check)
 *
 * Lifecycle (designed for normal daily camera use):
 *   - Revokes temporary command slot (244 -> 243) immediately upon entry.
 *   - Sleeps silently in DRAM via dly_tsk(50) (500 ms, zero SD I/O, zero LED
 *     blinking) whenever Wi-Fi is OFF.
 *   - Automatically arms both routes whenever Wi-Fi turns ON, and cleanly
 *     closes port 8080 + frees DRAM whenever Wi-Fi turns OFF, supporting
 *     unlimited Wi-Fi ON/OFF cycles in a single power session.
 */

#include <stdint.h>

/* K-S2 1.20 verified firmware addresses */
#define ADDR_HTTP_HOST_PTR   0x40D0B7E4u
#define ADDR_WIFI_READY      0x40D0B7E8u
#define ADDR_TICK_LEN        0x40D0DBC0u
#define ADDR_CMD_COUNT       0x40D226DCu
#define ADDR_FS_OBJ_PTR      0x40D226E4u
#define ADDR_HTTP_SESS_SLOTS 0x40D53D34u
#define ADDR_SOCK_TABLE_PTR  0x40DBA484u
#define ADDR_TRECK_POOL_MIN  0x40DBA848u
#define ADDR_TRECK_POOL_MAX  0x40DC6848u
#define ADDR_SESS_RAM_MIN    0x40D00000u
#define ADDR_SESS_RAM_MAX    0x41200000u

#define FN_GET_POOL          0x405B68B4u
#define FN_POOL_ALLOC        0x405B68FCu
#define FN_POOL_FREE         0x405B691Cu
#define FN_DLY_TSK           0x403D806Cu

#define FN_SOCKET            0x40894CBCu
#define FN_BIND              0x40894CC0u
#define FN_LISTEN            0x40894DF8u
#define FN_ACCEPT            0x40894D08u
#define FN_SEND              0x40894D0Cu
#define FN_RECV              0x40894D48u
#define FN_SETSOCKOPT        0x40894DC8u
#define FN_CLOSESOCKET       0x40894DC4u

/* Track 1 (Port 80) parameters */
#define PORT80_BE            0x5000u /* htons(80) = 0x0050 -> LE u16 0x5000 */
#define PORT80_SNDBUF        16384u
#define PORT80_SNDLOWAT      2048u
#define PORT80_BLK_THRESH    16384u

/* Track 2 (Port 8080) parameters */
#define READ_BUF_SIZE        131072u /* 128 KiB sequential SD read buffer */
#define SEND_SLICE_SIZE      12288u  /* 12 KiB per send() call */
#define LISTEN_SNDBUF        12288u  /* 12 KiB -> rounded to 13,032 B (9 MSS) on handshake */
#define LISTEN_PORT_BE       0x901Fu /* htons(8080) = 0x1F90 -> LE u16 0x901F */
#define RECV_TIMEOUT_POLLS   250u    /* 250 * 20 ms = 5 s max wait for request header */

#define STATE_MAGIC          0x4B535754u /* "KSWT" */

typedef uint32_t (*fn_get_pool_t)(void);
typedef void *(*fn_alloc_t)(uint32_t pool, uint32_t size);
typedef void (*fn_free_t)(uint32_t pool, void *ptr);
typedef int (*fn_dly_tsk_t)(uint32_t ticks);

typedef int (*fn_socket_t)(int domain, int type, int proto);
typedef int (*fn_bind_t)(int fd, const void *addr, int addrlen);
typedef int (*fn_listen_t)(int fd, int backlog);
typedef int (*fn_accept_t)(int fd, void *addr, int *addrlen);
typedef int (*fn_send_t)(int fd, const void *buf, int len, int flags);
typedef int (*fn_recv_t)(int fd, void *buf, int len, int flags);
typedef int (*fn_setsockopt_t)(int fd, int level, int optname, const void *optval, int optlen);
typedef int (*fn_closesocket_t)(int fd);

typedef int (*fs_open_t)(void *fs, const char *path, int mode, uint32_t *handle);
typedef int (*fs_close_t)(void *fs, uint32_t handle);
typedef int (*fs_read_t)(void *fs, uint32_t handle, void *buf, uint32_t len);
typedef int (*fs_size_t)(void *fs, uint32_t handle, uint32_t *out_size);

struct sockaddr_in_ks2 {
    uint8_t sin_len;
    uint8_t sin_family;
    uint16_t sin_port;
    uint32_t sin_addr;
    uint8_t sin_zero[8];
};

/* Resident state block placed at aligned_base + 0x2000 */
struct wifi_turbo_state {
    uint32_t magic;                /* +0x00: "KSWT" */
    uint32_t listen_sock;          /* +0x04: active port-80 listen_sock (0 when Wi-Fi OFF) */
    uint32_t listen_fd;            /* +0x08: active port-80 listen_fd */
    uint32_t old_rto_min;          /* +0x0C */
    uint32_t new_rto_min;          /* +0x10 */
    uint32_t tick_len;             /* +0x14 */
    uint32_t accept_cb_count;      /* +0x18 */
    uint32_t write_cb_count;       /* +0x1C */
    uint32_t blocking_on_count;    /* +0x20 */
    uint32_t blocking_off_count;   /* +0x24 */
    uint32_t attached_child_count; /* +0x28 */
    uint32_t wifi_sessions;        /* +0x2C: number of Wi-Fi ON cycles armed */
    uint32_t port8080_active;      /* +0x30: 1 while port 8080 listener is up */
    uint32_t port8080_files;       /* +0x34: total files served on port 8080 */
    uint32_t port8080_errors;      /* +0x38: setup/bind/alloc failure count */
    uint32_t reserved;             /* +0x3C */
};

/*
 * PC-relative state pointer slot inside .text (RWX DRAM) so Treck callbacks
 * can locate the resident state block with zero ELF relocations.
 * Placed at the end of the binary (within +-4 KiB of all functions).
 */
__asm__(
    ".section .text.state_slot,\"ax\",%progbits\n"
    ".p2align 2\n"
    ".Lks2_state_slot:\n"
    ".word 0\n"
);

static inline __attribute__((always_inline))
struct wifi_turbo_state *get_state_ptr(void) {
    struct wifi_turbo_state *st;
    __asm__ volatile(
        "ldr %0, 2f\n"
        "1: ldr %0, [pc, %0]\n"
        "b 3f\n"
        ".p2align 2\n"
        "2: .word .Lks2_state_slot - (1b + 8)\n"
        "3:\n"
        : "=&r"(st)
        :
        : "memory"
    );
    return st;
}

static inline __attribute__((always_inline))
void set_state_ptr(struct wifi_turbo_state *st) {
    uint32_t addr;
    __asm__ volatile(
        "ldr %0, 2f\n"
        "1: add %0, pc, %0\n"
        "str %1, [%0]\n"
        "dmb ish\n"
        "b 3f\n"
        ".p2align 2\n"
        "2: .word .Lks2_state_slot - (1b + 8)\n"
        "3:\n"
        : "=&r"(addr)
        : "r"(st)
        : "memory"
    );
}

static inline uint32_t resolve_sock(int fd) {
    if (fd < 0 || fd >= 64) {
        return 0;
    }
    uint32_t table = *(volatile uint32_t *)ADDR_SOCK_TABLE_PTR;
    if (table < ADDR_TRECK_POOL_MIN || table >= ADDR_TRECK_POOL_MAX || (table & 3u)) {
        return 0;
    }
    uint32_t sock = ((volatile uint32_t *)table)[fd];
    if (sock < ADDR_TRECK_POOL_MIN || sock >= ADDR_TRECK_POOL_MAX || (sock & 3u)) {
        return 0;
    }
    return sock;
}

static inline uint32_t compute_rto_min(uint32_t old_rto, uint32_t tick_len) {
    uint32_t rto = old_rto;
    if (old_rto >= 500u) {
        rto = 120u;
    } else if (old_rto >= 50u) {
        rto = old_rto >> 3;
    }
    uint32_t min_safe = tick_len << 1;
    if (min_safe < 10u) {
        min_safe = 10u;
    }
    if (rto < min_safe) {
        rto = min_safe;
    }
    return rto;
}

/* =========================================================================
 * Track 1: Native Port-80 Treck Callbacks (Zero RO page writes)
 * ========================================================================= */

static void port80_write_cb(int fd, int flags) {
    (void)flags;
    struct wifi_turbo_state *st = get_state_ptr();
    if (!st || st->magic != STATE_MAGIC) {
        return;
    }
    st->write_cb_count++;

    uint32_t child_sock = resolve_sock(fd);
    if (!child_sock || child_sock == st->listen_sock) {
        return;
    }

    /* Search the 4 firmware HTTP session slots (0x40D53D34 + i*16) */
    int want_blocking = 0;
    for (uint32_t i = 0; i < 4u; i++) {
        uint32_t slot_ptr = ADDR_HTTP_SESS_SLOTS + (i << 4);
        uint8_t slot_state = *(volatile uint8_t *)slot_ptr;
        if (slot_state == 0u) {
            continue;
        }
        uint32_t sess = *(volatile uint32_t *)(slot_ptr + 12u);
        if (sess < ADDR_SESS_RAM_MIN || sess >= ADDR_SESS_RAM_MAX || (sess & 3u)) {
            continue;
        }
        uint16_t sess_fd = *(volatile uint16_t *)(sess + 0x5308u);
        if ((int)sess_fd != fd) {
            continue;
        }
        uint32_t remaining = *(volatile uint32_t *)(sess + 0x4EFCu);
        if (remaining > PORT80_BLK_THRESH) {
            want_blocking = 1;
        }
        break;
    }

    uint16_t sflags = *(volatile uint16_t *)(child_sock + 0x30u);
    if (want_blocking) {
        if ((sflags & 0x0080u) != 0u) {
            *(volatile uint16_t *)(child_sock + 0x30u) = (uint16_t)(sflags & ~0x0080u);
            __asm__ volatile("dmb ish" ::: "memory");
            st->blocking_on_count++;
        }
    } else {
        if ((sflags & 0x0080u) == 0u) {
            *(volatile uint16_t *)(child_sock + 0x30u) = (uint16_t)(sflags | 0x0080u);
            __asm__ volatile("dmb ish" ::: "memory");
            st->blocking_off_count++;
        }
    }
}

static void port80_listener_cb(int listen_fd, int flags) {
    (void)listen_fd;
    (void)flags;
    struct wifi_turbo_state *st = get_state_ptr();
    if (!st || st->magic != STATE_MAGIC || st->listen_sock == 0u) {
        return;
    }
    st->accept_cb_count++;

    uint32_t table = *(volatile uint32_t *)ADDR_SOCK_TABLE_PTR;
    if (table < ADDR_TRECK_POOL_MIN || table >= ADDR_TRECK_POOL_MAX || (table & 3u)) {
        return;
    }

    uint32_t lsock = st->listen_sock;
    uint32_t wcb_addr = (uint32_t)(uintptr_t)&port80_write_cb;

    for (uint32_t fd = 0; fd < 64u; fd++) {
        uint32_t s = ((volatile uint32_t *)table)[fd];
        if (s < ADDR_TRECK_POOL_MIN || s >= ADDR_TRECK_POOL_MAX || (s & 3u)) {
            continue;
        }
        if (s == lsock) {
            continue;
        }
        if (*(volatile uint16_t *)(s + 0x36u) != PORT80_BE) {
            continue;
        }
        if (*(volatile uint16_t *)(s + 0xC8u) != 0u) {
            continue;
        }
        *(volatile uint32_t *)(s + 0x88u) = wcb_addr;
        __asm__ volatile("dmb ish" ::: "memory");
        *(volatile uint16_t *)(s + 0xC8u) = 0x0300u; /* SEND_READY | SEND_COMPL */
        __asm__ volatile("dmb ish" ::: "memory");
        st->attached_child_count++;
    }
}

static inline __attribute__((always_inline)) int arm_port80_accel(struct wifi_turbo_state *st) {
    if (*(volatile uint32_t *)ADDR_WIFI_READY != 1u) {
        return 0;
    }
    uint32_t host = *(volatile uint32_t *)ADDR_HTTP_HOST_PTR;
    if (host < ADDR_TRECK_POOL_MIN || host >= ADDR_TRECK_POOL_MAX || (host & 3u)) {
        return 0;
    }
    uint32_t lfd = *(volatile uint32_t *)(host + 100u);
    if (lfd >= 64u) {
        return 0;
    }
    uint32_t lsock = resolve_sock((int)lfd);
    if (!lsock) {
        return 0;
    }
    if (*(volatile uint32_t *)(lsock + 0xB8u) != lfd) {
        return 0;
    }
    if (*(volatile uint16_t *)(lsock + 0x36u) != PORT80_BE) {
        return 0;
    }

    uint32_t old_rto = *(volatile uint32_t *)(lsock + 0x120u);
    uint32_t tick_len = *(volatile uint32_t *)ADDR_TICK_LEN;
    uint32_t new_rto = compute_rto_min(old_rto, tick_len);

    *(volatile uint32_t *)(lsock + 0x58u) = PORT80_SNDBUF;
    *(volatile uint32_t *)(lsock + 0x5Cu) = PORT80_SNDLOWAT;
    *(volatile uint32_t *)(lsock + 0x120u) = new_rto;

    st->listen_sock = lsock;
    st->listen_fd = lfd;
    st->old_rto_min = old_rto;
    st->new_rto_min = new_rto;
    st->tick_len = tick_len;
    __asm__ volatile("dmb ish" ::: "memory");

    *(volatile uint32_t *)(lsock + 0x88u) = (uint32_t)(uintptr_t)&port80_listener_cb;
    __asm__ volatile("dmb ish" ::: "memory");
    uint16_t cb_mask = *(volatile uint16_t *)(lsock + 0xC8u);
    *(volatile uint16_t *)(lsock + 0xC8u) = (uint16_t)(cb_mask | 0x0002u); /* TM_CB_ACCEPT */
    __asm__ volatile("dmb ish" ::: "memory");

    return 1;
}

/* =========================================================================
 * Track 2: Port-8080 Lightweight High-Speed Photo Download Server
 * ========================================================================= */

static inline void tune_8080_listener(int fd) {
    uint32_t sock = resolve_sock(fd);
    if (!sock) {
        return;
    }
    uint32_t old_rto = *(volatile uint32_t *)(sock + 0x120u);
    uint32_t tick_len = *(volatile uint32_t *)ADDR_TICK_LEN;
    uint32_t new_rto = compute_rto_min(old_rto, tick_len);

    *(volatile uint32_t *)(sock + 0x58u) = LISTEN_SNDBUF;
    *(volatile uint32_t *)(sock + 0x5Cu) = 2048u;
    *(volatile uint32_t *)(sock + 0x120u) = new_rto;
    uint16_t flags = *(volatile uint16_t *)(sock + 0x30u);
    flags |= 0x0080u; /* Non-blocking accept() */
    *(volatile uint16_t *)(sock + 0x30u) = flags;
    __asm__ volatile("dmb ish" ::: "memory");
}

static inline void set_child_blocking(int fd) {
    uint32_t sock = resolve_sock(fd);
    if (!sock) {
        return;
    }
    /* Keep handshake-rounded +0x58, +0x5C, and inherited +0x120 intact; only clear O_NONBLOCK. */
    uint16_t flags = *(volatile uint16_t *)(sock + 0x30u);
    flags &= (uint16_t)~0x0080u;
    *(volatile uint16_t *)(sock + 0x30u) = flags;
    __asm__ volatile("dmb ish" ::: "memory");
}

static inline __attribute__((always_inline)) int send_all(int fd, const uint8_t *buf, uint32_t len) {
    fn_send_t do_send = (fn_send_t)FN_SEND;
    fn_dly_tsk_t do_dly = (fn_dly_tsk_t)FN_DLY_TSK;
    uint32_t off = 0;
    uint32_t retries = 0;
    while (off < len) {
        uint32_t slice = len - off;
        if (slice > SEND_SLICE_SIZE) {
            slice = SEND_SLICE_SIZE;
        }
        int n = do_send(fd, buf + off, (int)slice, 0);
        if (n > 0) {
            off += (uint32_t)n;
            retries = 0;
        } else if (n == -2) {
            if (++retries > 500u || *(volatile uint32_t *)ADDR_WIFI_READY != 1u) {
                return -1;
            }
            do_dly(1);
        } else {
            return -1;
        }
    }
    return 0;
}

static uint32_t append_str(char *dst, uint32_t pos, const char *s) {
    while (*s) {
        dst[pos++] = *s++;
    }
    return pos;
}

/* Division-free uint32 decimal formatter (avoids __aeabi_uidivmod) */
static inline __attribute__((always_inline)) uint32_t append_u32(char *dst, uint32_t pos, uint32_t val) {
    static const uint32_t powers[10] = {
        1000000000u, 100000000u, 10000000u, 1000000u, 100000u,
        10000u, 1000u, 100u, 10u, 1u
    };
    int started = 0;
    for (int i = 0; i < 10; i++) {
        uint32_t p = powers[i];
        uint32_t digit = 0;
        while (val >= p) {
            val -= p;
            digit++;
        }
        if (digit != 0 || started || i == 9) {
            dst[pos++] = (char)('0' + digit);
            started = 1;
        }
    }
    return pos;
}

static int str_starts_with(const char *s, const char *prefix) {
    while (*prefix) {
        if (*s++ != *prefix++) {
            return 0;
        }
    }
    return 1;
}

/* Check if request targets "/" or "/status" health endpoint */
static int is_status_request(const char *req, uint32_t req_len) {
    if (req_len < 6 || req[0] != 'G' || req[1] != 'E' || req[2] != 'T' || req[3] != ' ') {
        return 0;
    }
    const char *p = req + 4;
    if (p[0] == '/' && (p[1] == ' ' || p[1] == '?')) {
        return 1;
    }
    if (str_starts_with(p, "/status") && (p[7] == ' ' || p[7] == '?')) {
        return 1;
    }
    return 0;
}

/* Parse "GET /v1/photos/<dir>/<file> HTTP/..." into "C:\DCIM\<dir>\<file>" */
static int parse_dcim_path(const char *req, uint32_t req_len, char *out_path, uint32_t out_cap) {
    if (req_len < 10 || req[0] != 'G' || req[1] != 'E' || req[2] != 'T' || req[3] != ' ') {
        return 0;
    }
    const char *p = req + 4;
    const char *end = req + req_len;
    while (p < end && *p == '/') {
        p++;
    }
    if (str_starts_with(p, "v1/photos/")) {
        p += 10;
    } else if (str_starts_with(p, "DCIM/") || str_starts_with(p, "dcim/")) {
        p += 5;
    }

    uint32_t pos = 0;
    out_path[pos++] = 'C';
    out_path[pos++] = ':';
    out_path[pos++] = '\\';
    out_path[pos++] = 'D';
    out_path[pos++] = 'C';
    out_path[pos++] = 'I';
    out_path[pos++] = 'M';
    out_path[pos++] = '\\';

    int has_chars = 0;
    char prev = '\\';
    while (p < end && *p != ' ' && *p != '?' && *p != '\r' && *p != '\n') {
        char c = *p++;
        if (c == '/') {
            c = '\\';
        }
        /* Reject path traversal ".." and invalid control chars */
        if ((c == '.' && prev == '.') || (uint8_t)c < 0x20u) {
            return 0;
        }
        if (pos + 2 >= out_cap) {
            return 0;
        }
        out_path[pos++] = c;
        prev = c;
        has_chars = 1;
    }
    if (!has_chars) {
        return 0;
    }
    out_path[pos] = '\0';
    return 1;
}

static inline __attribute__((always_inline)) void send_404(int cfd) {
    char resp[72];
    uint32_t n = 0;
    n = append_str(resp, n, "HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n");
    send_all(cfd, (const uint8_t *)resp, n);
}

static inline __attribute__((always_inline)) void send_status_json(int cfd, const struct wifi_turbo_state *st) {
    char body[256];
    char hdr[144];
    uint32_t blen = 0;
    blen = append_str(body, blen, "{\"status\":\"ok\",\"fw\":\"K-S2 1.20\",\"routes\":\"80+8080\",\"sessions\":");
    blen = append_u32(body, blen, st->wifi_sessions);
    blen = append_str(body, blen, ",\"p80_armed\":");
    blen = append_u32(body, blen, st->listen_sock ? 1u : 0u);
    blen = append_str(body, blen, ",\"p80_blk_on\":");
    blen = append_u32(body, blen, st->blocking_on_count);
    blen = append_str(body, blen, ",\"p8080_files\":");
    blen = append_u32(body, blen, st->port8080_files);
    blen = append_str(body, blen, "}\n");

    uint32_t hlen = 0;
    hlen = append_str(hdr, hlen, "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: ");
    hlen = append_u32(hdr, hlen, blen);
    hlen = append_str(hdr, hlen, "\r\nConnection: close\r\n\r\n");

    if (send_all(cfd, (const uint8_t *)hdr, hlen) == 0) {
        send_all(cfd, (const uint8_t *)body, blen);
    }
}

static inline __attribute__((always_inline)) void serve_client(int cfd, uint8_t *io_buf, void *fs_obj, struct wifi_turbo_state *st) {
    fn_recv_t do_recv = (fn_recv_t)FN_RECV;
    fn_dly_tsk_t do_dly = (fn_dly_tsk_t)FN_DLY_TSK;
    char req[512];
    char path[128];
    char hdr[160];

    /* Child socket inherits O_NONBLOCK from listener: poll up to 5 s for request line */
    int rlen = -1;
    for (uint32_t tries = 0; tries < RECV_TIMEOUT_POLLS; tries++) {
        rlen = do_recv(cfd, req, (int)sizeof(req) - 1, 0);
        if (rlen > 0) {
            break;
        }
        if (rlen != -2 || *(volatile uint32_t *)ADDR_WIFI_READY != 1u) {
            return;
        }
        do_dly(2);
    }
    if (rlen <= 0) {
        return;
    }
    req[rlen] = '\0';

    /* Switch to blocking send() for response streaming (preserves MSS-rounded +0x58) */
    set_child_blocking(cfd);

    if (is_status_request(req, (uint32_t)rlen)) {
        send_status_json(cfd, st);
        return;
    }

    if (!parse_dcim_path(req, (uint32_t)rlen, path, sizeof(path))) {
        send_404(cfd);
        return;
    }

    void **vt = *(void ***)fs_obj;
    fs_open_t do_open = (fs_open_t)vt[5];   /* +20 */
    fs_close_t do_close = (fs_close_t)vt[6]; /* +24 */
    fs_read_t do_read = (fs_read_t)vt[7];    /* +28 */
    fs_size_t do_size = (fs_size_t)vt[10];   /* +40 */

    uint32_t handle = 0;
    uint32_t fsize = 0;
    if (!do_open(fs_obj, path, 2, &handle)) {
        send_404(cfd);
        return;
    }
    if (!do_size(fs_obj, handle, &fsize)) {
        do_close(fs_obj, handle);
        send_404(cfd);
        return;
    }

    uint32_t hlen = 0;
    hlen = append_str(hdr, hlen, "HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\nContent-Length: ");
    hlen = append_u32(hdr, hlen, fsize);
    hlen = append_str(hdr, hlen, "\r\nConnection: close\r\n\r\n");

    if (send_all(cfd, (const uint8_t *)hdr, hlen) != 0) {
        do_close(fs_obj, handle);
        return;
    }

    uint32_t rem = fsize;
    int ok = 1;
    while (rem > 0) {
        uint32_t chunk = (rem > READ_BUF_SIZE) ? READ_BUF_SIZE : rem;
        if (!do_read(fs_obj, handle, io_buf, chunk)) {
            ok = 0;
            break;
        }
        if (send_all(cfd, io_buf, chunk) != 0) {
            ok = 0;
            break;
        }
        rem -= chunk;
    }

    do_close(fs_obj, handle);
    if (ok) {
        st->port8080_files++;
    }
}

static inline __attribute__((always_inline)) int start_8080_listener(void) {
    fn_socket_t do_socket = (fn_socket_t)FN_SOCKET;
    fn_setsockopt_t do_setsockopt = (fn_setsockopt_t)FN_SETSOCKOPT;
    fn_bind_t do_bind = (fn_bind_t)FN_BIND;
    fn_listen_t do_listen = (fn_listen_t)FN_LISTEN;
    fn_closesocket_t do_close_sock = (fn_closesocket_t)FN_CLOSESOCKET;

    int lfd = do_socket(2, 1, 0);
    if (lfd < 0) {
        return -1;
    }

    uint32_t one = 1u;
    do_setsockopt(lfd, 0xFFFF, 4, &one, 4); /* SO_REUSEADDR */
    tune_8080_listener(lfd);

    struct sockaddr_in_ks2 addr;
    for (uint32_t i = 0; i < sizeof(addr); i++) {
        ((uint8_t *)&addr)[i] = 0;
    }
    addr.sin_len = 16;
    addr.sin_family = 2;
    addr.sin_port = LISTEN_PORT_BE;
    addr.sin_addr = 0;

    if (do_bind(lfd, &addr, 16) < 0 || do_listen(lfd, 2) < 0) {
        do_close_sock(lfd);
        return -1;
    }
    return lfd;
}

/* Entry point: placed first in .text via section attribute */
__attribute__((section(".text.entry")))
uint32_t ks2_wifi_turbo_main(uint32_t aligned_base, uint32_t raw_alloc) {
    (void)raw_alloc;

    /* Immediately revoke temporary command slot (244 -> 243) */
    if (*(volatile uint16_t *)ADDR_CMD_COUNT == 244u) {
        *(volatile uint16_t *)ADDR_CMD_COUNT = 243u;
        __asm__ volatile("dmb ish" ::: "memory");
    }

    void *fs_obj = *(void *volatile *)ADDR_FS_OBJ_PTR;
    if (!fs_obj) {
        return 0u; /* K3STAGE.BIN frees 16 KiB alloc on 0 */
    }

    /* Initialize resident state block at aligned_base + 0x2000 */
    struct wifi_turbo_state *st = (struct wifi_turbo_state *)(uintptr_t)(aligned_base + 0x2000u);
    uint32_t *words = (uint32_t *)st;
    for (uint32_t i = 0; i < (sizeof(*st) / 4u); i++) {
        words[i] = 0u;
    }
    st->magic = STATE_MAGIC;
    set_state_ptr(st);

    fn_get_pool_t do_get_pool = (fn_get_pool_t)FN_GET_POOL;
    fn_alloc_t do_alloc = (fn_alloc_t)FN_POOL_ALLOC;
    fn_free_t do_free = (fn_free_t)FN_POOL_FREE;
    fn_dly_tsk_t do_dly = (fn_dly_tsk_t)FN_DLY_TSK;
    fn_accept_t do_accept = (fn_accept_t)FN_ACCEPT;
    fn_closesocket_t do_close_sock = (fn_closesocket_t)FN_CLOSESOCKET;

    /* Main daemon loop: supports unlimited Wi-Fi ON/OFF cycles per power session */
    for (;;) {
        /* 1. Silent standby while Wi-Fi is OFF (500 ms RTOS sleep, zero SD card I/O) */
        while (*(volatile uint32_t *)ADDR_WIFI_READY != 1u) {
            do_dly(50);
        }

        /* 2. Wi-Fi turned ON: arm Track 1 (port 80) + start Track 2 (port 8080) */
        st->wifi_sessions++;
        int p80_ok = arm_port80_accel(st);

        uint32_t pool = do_get_pool();
        uint8_t *io_buf = pool ? (uint8_t *)do_alloc(pool, READ_BUF_SIZE) : (uint8_t *)0;
        int lfd = io_buf ? start_8080_listener() : -1;

        if (lfd >= 0) {
            st->port8080_active = 1u;
        } else {
            st->port8080_errors++;
            if (io_buf) {
                do_free(pool, io_buf);
                io_buf = (uint8_t *)0;
            }
        }

        /* 3. Serve port 8080 while Wi-Fi remains ON (and keep retrying Track 1 if needed) */
        while (*(volatile uint32_t *)ADDR_WIFI_READY == 1u) {
            if (!p80_ok) {
                p80_ok = arm_port80_accel(st);
            }
            if (lfd >= 0) {
                struct sockaddr_in_ks2 peer;
                int peer_len = (int)sizeof(peer);
                int cfd = do_accept(lfd, &peer, &peer_len);
                if (cfd >= 0) {
                    serve_client(cfd, io_buf, fs_obj, st);
                    do_close_sock(cfd);
                } else {
                    do_dly(2); /* 20 ms idle poll */
                }
            } else {
                do_dly(50); /* Track 1 port 80 stays active even if 8080 failed to start */
            }
        }

        /* 4. Wi-Fi turned OFF: clean teardown so full DRAM is returned for shooting */
        st->port8080_active = 0u;
        st->listen_sock = 0u;
        __asm__ volatile("dmb ish" ::: "memory");

        if (lfd >= 0) {
            do_close_sock(lfd);
        }
        if (io_buf) {
            do_free(pool, io_buf);
        }
        do_dly(50);
    }
}
