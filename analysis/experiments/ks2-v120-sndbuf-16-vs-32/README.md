# K-S2 1.20 的 HTTP 状态采样和 32 KiB 验证

先用 **16 KiB 诊断包**确认相机传输期间能写出状态，再用**普通 32 KiB 包**单独评估吞吐。两种包都待机身验证。 [卡包应用与故障回退](../../../patches/ks2-sndbuf/docs/KS2_RAM_SNDBUF_RUNBOOK.md)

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
