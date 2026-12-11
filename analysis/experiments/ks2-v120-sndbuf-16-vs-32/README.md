# K-S2 1.20 的 HTTP 状态采样和 32 KiB 验证

先用 **16 KiB 诊断包**验证传输期间的状态记录，再用**普通 32 KiB 包**单独评估吞吐。 [卡包应用与故障回退](../../../patches/ks2-sndbuf/docs/KS2_RAM_SNDBUF_RUNBOOK.md)

## 2026-12-11 实测与诊断

| 指标 | 历史普通 16 KiB | 本次 16 KiB 诊断包 | 本次普通 32 KiB |
| --- | ---: | ---: | ---: |
| 下载次数 | 5 | 5 | 1 |
| 下载速度中位数 | 627.1 KB/s | 317.4 KB/s | 315.4 KB/s |
| 最大观测在途量 | 17,376 B | 8,688 B | 8,688 B |
| 最常见突发量（5 ms 分组） | 17,376 B | 8,688 B | 8,688 B |
| 突发起点间隔（5 ms 分组） | 23.60 ms | 25.43 ms | 25.52 ms |

两组六条连接的正文均为 21,571,059 B，SHA-256 与测速日志一致。相机报告分别读回 16,384 B 和 32,768 B。两份 `CHECK.BIN` 同时显示监听低水位为 2,048 B。报告反映的是写入后当时的监听对象。本次六条连接的最大观测在途量和常见突发量均为原版取整后的 8,688 B。客户端通告接收窗口始终高于 8,688 B。历史成功的 16 KiB 抓包中，两项均达到 17,376 B。 [历史对照](../ks2-v120-sndbuf-12-vs-16/README.md) · [本次 16 KiB TCP 统计](16kib-tcp.json) · [32 KiB TCP 统计](32kib-smoke-tcp.json)

32 KiB 原始测速 JSON 的 `-49.7%` 使用历史 627.1 KB/s 基线。和本次 16 KiB 中位数相比，32 KiB 单次低 0.64%，落在本次 16 KiB 的 293.9–318.4 KB/s 范围内。本次两档的 10 ms 分组起点间隔也接近，分别为 26.116 ms 和 26.078 ms。现存的两份抓包日志均报告零内核丢包。

`DIAG.TXT` 成功记录五次首槽 HTTP 状态，五条 `REMAINING + OFFSET` 均为 262,144 B。这证实采样过程见到了 256 KiB 的 HTTP 缓冲，可确认诊断包能在传输期间写日志。它没有测量活跃子连接的发送上限或网络池分配失败。

复核了三个本地 apply 包、独立 TTL 和两档已解压的卡包副本。32 KiB TTL 与此前普通 16 KiB TTL 仅有写入值、读回比较值两行不同。16 KiB 诊断包保留同一写入及读回路径，通过后才采样。两张卡包的 TTL 都是 CRLF。机身报告和独立的二进制转储一致，确认诊断命令已在启动时跑到预期路径。卡包归档未包含实机 SD 根目录上的脚本副本，不能按哈希追溯实际插入的每一张卡。

下次优先在**同一次冷启动和同一条下载连接**中核对两个位置。发起下载前读取监听对象身份和 `+0x58`，下载中按 HTTP 描述符找到活跃子连接，读取其 `+0x54/+0x58/+0x5c`。若上限为 8,688 B，沿监听重建、子连接继承与后续覆盖查找。若确为 17,376 或 33,304 B，再测队列占用峰值、拥塞窗口相关字段 `+0x154` 和分配失败路径 `0xff`，区分供给、TCP 输出与共享网络池。 [固件字段和分配路径](../../../firmware/investigation/KS2_TCP_SEND_QUEUE.md) · [结果校验清单](SHA256SUMS)

## 复现故障的最小对照

普通 16 KiB 包和本次 16 KiB 诊断包采用相同的写入和读回路径。脚本修改的是当时的监听对象。固件 `0x4088ceb4` 有关闭监听并清空全局对象的路径，重新启动 HTTP 服务时会调用 `0x40894158` 创建新监听对象。正常的被动建连在 `0x4063820c–0x40638210` 从监听对象复制上限给子连接。已有证据仍不能确认本次是否发生过重建。

1. 先用此前归档的普通 16 KiB 包冷启动一次，使用原 DNG，Wi-Fi 开启后保持不切换。检查实际 SD 卡的 `script/startup.ttl` 与普通 16 KiB 包一致。抓包尽量从客户端接入相机之前开始，记录 Wi-Fi 打开、客户端接入和发起下载的时间。一份完整 DNG 和一份机身报告就足以判断是否恢复此前的突发量。
2. 若普通包恢复到 17,376 B，再用相同条件单独重跑 16 KiB 诊断包，比较采样及启动到连接期间的差异。若普通包也只有 8,688 B，下一张诊断卡需在写入后、建连前、下载中记录监听对象指针与上限，并在同条连接中按描述符读取活跃子连接。监听描述符可被复用，需同时比较对象指针和上限。
3. 若监听上限从 16,384 B 回到 8,192 B，排查监听关闭、重建或配置恢复。若监听仍为 16,384 B、子连接却为 8,688 B，追接受的连接与继承路径。若子连接为 17,376 B 但抓包仍只有 8,688 B 在途，才进一步检查实际队列占用、TCP 输出和分配失败。

## 16 KiB 诊断采样

```bash
python3 patches/ks2-sndbuf/build_cards.py --size-kib 16 --sample-http
```

将 `patches/ks2-sndbuf/local/artifacts/16kib-http-samples/ks2-v120-sndbuf-apply.zip` 的内容解压到专用卡。冷启动、打开相机 Wi-Fi，客户端先断开并等待两分钟，让启动脚本先修改空闲监听 Socket。再连接唯一客户端，用 curl 下载一次原来的 DNG。关闭相机后取出 SD 卡，保存 `script/KS2TCP/RESULT.TXT` 和 `DIAG.TXT` 到本实验的 `local/` 目录。

```bash
url='http://192.168.0.1/v1/photos/100_1206/IMGP9496.DNG'
curl -q --noproxy '*' --http1.1 --fail --silent --show-error \
  --max-time 120 --output /dev/null "$url"
```

- `RESULT.TXT` 应有 `STATUS=0 OLD=8192 READ=16384 WRITE_TRIED=1 WRITE_RC=0`。只有读回成功才进入采样路径。
- `DIAG.TXT` 记录首个 HTTP 会话槽的描述符、当前写入剩余长度和缓冲偏移。预计在有活跃连接时记录最多五次。采样使用 `SYS_md` 读取固件中已有的会话字段，通过 SD 暂存文件 `SAMPLE.BIN` 读回。两次轮询之间加入 2 秒延时，实际间隔还包含命令和 SD I/O。偏移针对当前缓冲，在切换缓冲时可以重置。
- `SAMPLES=0` 表示采样窗口内未观察到首槽活跃。此时先检查电脑是否在 Wi-Fi 接入后发出了请求，以及是否有其他程序占用了第一个会话槽。若相机无响应，停止当前测试，重启后用 probe 检查原值。
- 这些快照用来验证诊断链是否能与 HTTP 下载同时工作。它们不含 ACK、任务延时退出或 SDIO 就绪的事件时间。需要定位 25 左右的轮询延时，下一步是在固件路径用同一时钟记录事件到 RAM，再在下载完成后写 SD。已确认 `SYS_mm` 有启动和写 SD 的功能，当前尚无证据表明它已经在所需的网络位置埋点。 [固件等待路径与打点位置](../../../firmware/investigation/KS2_SEND_WAIT.md)

## 32 KiB 队列试验

```bash
python3 patches/ks2-sndbuf/build_cards.py --size-kib 32
```

使用 `patches/ks2-sndbuf/local/artifacts/32kib/ks2-v120-sndbuf-apply.zip`。保持单客户端和单连接，先下载一次原 DNG 并同步抓包。成功报告应有 `STATUS=0 OLD=8192 READ=32768 WRITE_TRIED=1 WRITE_RC=0`。有效 MSS 为 1,448 B 时，建连后预期上限为 **33,304 B**，相当于 48 KiB 网络池的约 68%。这留下 15,848 B 的名义载荷预算，还要容纳连接、收包、描述符、分配开销和碎片。读回成功后仍须验证连接和文件完整性。

在仓库根目录以两个终端运行。先运行抓包命令，日志出现 `listening on` 后再启动测速。按实机接口修改 `iface`。 [两终端的运行说明](../ks2-v120-sndbuf-12-vs-16/README.md#每组的抓包和测速)

```bash
# 终端 1
session=analysis/experiments/ks2-v120-sndbuf-16-vs-32
iface=wlp61s0
mkdir -p "$session/local"
capture="$session/local/32kib-smoke.pcap"
test ! -e "$capture" &&
  sudo tcpdump -i "$iface" -y EN10MB -nn -s 0 -B 4096 -U \
    -Z "$(id -un)" -w "$capture" 'host 192.168.0.1 and tcp port 80' \
    2>"$session/local/32kib-smoke-tcpdump.log"
```

```bash
# 终端 2
session=analysis/experiments/ks2-v120-sndbuf-16-vs-32
baseline=analysis/experiments/ks2-v120-sndbuf-12-vs-16/16kib-speed.json
url='http://192.168.0.1/v1/photos/100_1206/IMGP9496.DNG'

python3 analysis/tools/benchmark_download.py "$url" \
  --runs 1 --timeout 120 --against "$baseline" \
  --output "$session/32kib-smoke-speed.json"

# 下载结束，在终端 1 停止抓包后运行
python3 analysis/tools/analyze_download.py "$session/local/32kib-smoke.pcap" \
  --all-flows --benchmark "$session/32kib-smoke-speed.json" \
  > "$session/32kib-smoke-tcp.json"
```

首次运行检查 HTTP 200、文件哈希、零内核丢包、对端通告窗口，以及常见突发量和最大观测在途量是否超过 16 KiB 档。如果速度变慢、超时、连接断开或机身无响应，停止扩大试验，保留诊断并回退。首轮顺利后可复测五次，使用新的输出文件和抓包路径，按中位数评估。已有 16 KiB 报告可以校验文件哈希，本次和历史速度对比仍受前后无线环境影响。
