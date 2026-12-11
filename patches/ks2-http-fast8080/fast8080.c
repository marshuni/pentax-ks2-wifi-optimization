/*
 * K-S2 1.20 Track 2: Lightweight High-Speed Photo Download HTTP Server (Port 8080).
 *
 * Compiled as freestanding, position-independent ARMv7-A code with zero relocations
 * and zero read-only firmware page writes. Runs inside the engineering script RTOS
 * task via derived short-lived STAGE.BIN, automatically exits when Wi-Fi turns off.
 *
 * Supported URLs (mapped safely to C:\DCIM\<dir>\<file>):
 *   GET /v1/photos/<dir>/<file> HTTP/1.1
 *   GET /DCIM/<dir>/<file> HTTP/1.1
 *   GET /<dir>/<file> HTTP/1.1
 */

#include <stdint.h>

/* K-S2 1.20 verified firmware addresses */
#define ADDR_WIFI_READY      0x40D0B7E8u
#define ADDR_CMD_COUNT       0x40D226DCu
#define ADDR_FS_OBJ_PTR      0x40D226E4u
#define ADDR_SOCK_TABLE_PTR  0x40DBA484u
#define ADDR_TRECK_POOL_MIN  0x40DBA848u
#define ADDR_TRECK_POOL_MAX  0x40DC6848u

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

#define READ_BUF_SIZE        131072u /* 128 KiB sequential SD read buffer */
#define SEND_SLICE_SIZE      12288u  /* 12 KiB per send() call (avoids 48 KiB pool pressure) */
#define LISTEN_SNDBUF        12288u  /* 12 KiB -> rounded to 13,032 B (9 MSS) on handshake */
#define LISTEN_PORT_BE       0x901Fu /* htons(8080) = 0x1F90 -> little-endian u16 0x901F */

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

static inline void tune_listener_socket(int fd) {
    uint32_t sock = resolve_sock(fd);
    if (!sock) {
        return;
    }
    *(volatile uint32_t *)(sock + 0x58u) = LISTEN_SNDBUF; /* SO_SNDBUF = 12 KiB (inherited & MSS-rounded) */
    *(volatile uint32_t *)(sock + 0x5Cu) = 2048u;         /* SO_SNDLOWAT = 2048 B */
    *(volatile uint32_t *)(sock + 0x120u) = 120u;         /* rtoMin = 120 ms */
    uint16_t flags = *(volatile uint16_t *)(sock + 0x30u);
    flags |= 0x0080u;                                     /* Non-blocking accept() */
    *(volatile uint16_t *)(sock + 0x30u) = flags;
    __asm__ volatile("dmb ish" ::: "memory");
}

static inline void set_child_blocking(int fd) {
    uint32_t sock = resolve_sock(fd);
    if (!sock) {
        return;
    }
    /* Keep handshake-rounded +0x58, +0x5c, and inherited +0x120 intact; only clear O_NONBLOCK. */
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
            /* Transient EWOULDBLOCK/alloc retry fallback */
            if (++retries > 500u) {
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
static uint32_t append_u32(char *dst, uint32_t pos, uint32_t val) {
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

static inline __attribute__((always_inline)) void serve_client(int cfd, uint8_t *io_buf, void *fs_obj) {
    fn_recv_t do_recv = (fn_recv_t)FN_RECV;
    char req[512];
    char path[128];
    char hdr[160];

    set_child_blocking(cfd); /* Pure blocking mode; preserve MSS-rounded +0x58 */

    int rlen = do_recv(cfd, req, (int)sizeof(req) - 1, 0);
    if (rlen <= 0) {
        return;
    }
    req[rlen] = '\0';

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
    while (rem > 0) {
        uint32_t chunk = (rem > READ_BUF_SIZE) ? READ_BUF_SIZE : rem;
        if (!do_read(fs_obj, handle, io_buf, chunk)) {
            break;
        }
        if (send_all(cfd, io_buf, chunk) != 0) {
            break;
        }
        rem -= chunk;
    }

    do_close(fs_obj, handle);
}

/* Entry point: placed first in .text via section attribute */
__attribute__((section(".text.entry")))
uint32_t ks2_fast8080_main(uint32_t aligned_base, uint32_t raw_alloc) {
    (void)aligned_base;
    (void)raw_alloc;

    /* Immediately revoke temporary command slot (244 -> 243) while server runs */
    if (*(volatile uint16_t *)ADDR_CMD_COUNT == 244u) {
        *(volatile uint16_t *)ADDR_CMD_COUNT = 243u;
        __asm__ volatile("dmb ish" ::: "memory");
    }

    void *fs_obj = *(void *volatile *)ADDR_FS_OBJ_PTR;
    if (!fs_obj) {
        return 0x4B32E801u;
    }

    fn_get_pool_t do_get_pool = (fn_get_pool_t)FN_GET_POOL;
    fn_alloc_t do_alloc = (fn_alloc_t)FN_POOL_ALLOC;
    fn_free_t do_free = (fn_free_t)FN_POOL_FREE;
    fn_dly_tsk_t do_dly = (fn_dly_tsk_t)FN_DLY_TSK;
    fn_socket_t do_socket = (fn_socket_t)FN_SOCKET;
    fn_setsockopt_t do_setsockopt = (fn_setsockopt_t)FN_SETSOCKOPT;
    fn_bind_t do_bind = (fn_bind_t)FN_BIND;
    fn_listen_t do_listen = (fn_listen_t)FN_LISTEN;
    fn_accept_t do_accept = (fn_accept_t)FN_ACCEPT;
    fn_closesocket_t do_close_sock = (fn_closesocket_t)FN_CLOSESOCKET;

    /* Wait silently in DRAM (500 ms RTOS sleep, zero SD card I/O) until Wi-Fi is turned ON. */
    while (*(volatile uint32_t *)ADDR_WIFI_READY != 1u) {
        do_dly(50);
    }

    uint32_t pool = do_get_pool();
    if (!pool) {
        return 0x4B32E802u;
    }
    uint8_t *io_buf = (uint8_t *)do_alloc(pool, READ_BUF_SIZE);
    if (!io_buf) {
        return 0x4B32E803u;
    }

    int lfd = do_socket(2, 1, 0);
    if (lfd < 0) {
        do_free(pool, io_buf);
        return 0x4B32E804u;
    }

    uint32_t one = 1u;
    do_setsockopt(lfd, 0xFFFF, 4, &one, 4); /* SO_REUSEADDR */
    tune_listener_socket(lfd);              /* Non-blocking accept + 12 KiB + rtoMin 120ms */

    struct sockaddr_in_ks2 addr;
    for (uint32_t i = 0; i < sizeof(addr); i++) {
        ((uint8_t *)&addr)[i] = 0;
    }
    addr.sin_len = 16;
    addr.sin_family = 2;
    addr.sin_port = LISTEN_PORT_BE;
    addr.sin_addr = 0;

    if (do_bind(lfd, &addr, 16) < 0) {
        do_close_sock(lfd);
        do_free(pool, io_buf);
        return 0x4B32E805u;
    }
    if (do_listen(lfd, 2) < 0) {
        do_close_sock(lfd);
        do_free(pool, io_buf);
        return 0x4B32E806u;
    }

    /* Serve port 8080 cleanly until Wi-Fi is turned off */
    while (*(volatile uint32_t *)ADDR_WIFI_READY == 1u) {
        struct sockaddr_in_ks2 peer;
        int peer_len = (int)sizeof(peer);
        int cfd = do_accept(lfd, &peer, &peer_len);
        if (cfd >= 0) {
            serve_client(cfd, io_buf, fs_obj);
            do_close_sock(cfd);
        } else {
            do_dly(2); /* 20 ms idle poll */
        }
    }

    do_close_sock(lfd);
    do_free(pool, io_buf);
    return 0x4B328080u;
}
