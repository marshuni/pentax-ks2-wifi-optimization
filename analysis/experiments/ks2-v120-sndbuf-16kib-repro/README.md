# K-S2 1.20 普通 16 KiB 卡包复现诊断

先用此前成功的**普通 16 KiB apply 包**冷启动，抓包并下载同一个 DNG **一次**。主要看 5 ms 分组下的最常见突发量和客户端最大观测在途量。此前成功的普通包两项都是 **17,376 B**，最近的慢速批次两项都是 **8,688 B**。这是本轮要复核的差异。 [成功的 16 KiB 对照](../ks2-v120-sndbuf-12-vs-16/README.md) · [最近的慢速批次](../ks2-v120-sndbuf-16-vs-32/README.md)

本目录的普通 16 KiB 抓包用作发送等待实验的历史对照。 [发送等待实验与机身故障诊断](../ks2-v120-retry-10/README.md)

## 普通包复测结果

`plain-01` 的 SD 卡 TTL 副本与归档普通包逐字节一致。相机报告为 `STATUS=0 READ=16384`，二进制转储确认低水位为 2,048 B。单次下载耗时 **36.51 s**，速度 **590.9 KB/s**，位于历史正常 16 KiB 五次测速的 586.2–724.6 KB/s 范围内。正文长度和 SHA-256 均匹配，抓包报告零内核丢包。 [测速记录](plain-01-speed.json) · [TCP 统计](plain-01-tcp.json)

客户端最大观测在途量和 5 ms 分组下的最常见突发量均恢复至 **17,376 B**，突发起点间隔中位数为 **24.741 ms**。一次成功复现确认普通包在本轮开机有效。上次两档同时回到 8,688 B 的原因仍需对照实验。

## 下一组只换 16 KiB 诊断包

使用 `patches/ks2-sndbuf/local/artifacts/16kib-http-samples/ks2-v120-sndbuf-apply.zip` 冷启动。保持 DNG、客户端、位置、网卡设置以及 Wi-Fi 开启到客户端接入的等待时间与 `plain-01` 一致。沿用下文的两终端命令，把两处 `run=plain-01` 都改为 `run=http-samples-01`，仍只下载一次。另存 SD 卡实际使用的 TTL、`RESULT.TXT`、`CHECK.BIN`、`ENTERED.TXT` 和 `DIAG.TXT` 到 `local/http-samples-01-camera/`。

- 如果两项均为 17,376 B，说明诊断版的 SD 采样在该次运行中可与扩容同时生效。随后可按相同启动和接入条件跑一条普通 32 KiB 单连接，检查是否超过已复现的 16 KiB 在途量并维持文件校验。 [32 KiB 单次试验指令](../ks2-v120-sndbuf-16-vs-32/README.md#32-kib-队列试验)
- 如果诊断版回到 8,688 B，用同一流程再测一次普通包，命名为 `plain-02`。若普通包再次恢复，优先排查附加诊断及其与启动时序的交互。若普通包也没恢复，优先在同一次开机里读取监听对象和子连接的实际发送上限。

### 诊断包复测结果

| 指标 | 普通包 `plain-01` | 诊断包 `http-samples-01` |
| --- | ---: | ---: |
| 单次下载速度 | 590.9 KB/s | 584.5 KB/s |
| 下载耗时 | 36.51 s | 36.90 s |
| 客户端最大观测在途量 | 17,376 B | 17,376 B |
| 最常见突发量（5 ms 分组） | 17,376 B | 17,376 B |
| 突发起点间隔中位数（5 ms 分组） | 24.741 ms | 23.946 ms |

诊断版 SD 卡 TTL 与归档诊断包逐字节一致，启动读回 16,384 B，抓包报告零内核丢包，正文长度和 SHA-256 均通过。日志成功写出五次采样，`REMAINING + OFFSET` 每次均为 262,144 B，最后一条与 `SAMPLE.BIN` 一致。这证明本次采样与扩容可以同时工作。单次速度差为 1.07%，数据不足以测定采样开销。 [诊断版测速](http-samples-01-speed.json) · [诊断版 TCP 统计](http-samples-01-tcp.json) · [校验清单](SHA256SUMS)

本次首次观测到 HTTP 活跃时为 `POLL=12`，上一轮慢速诊断包为 `POLL=63`。TTL 每次轮询间请求暂停 2 秒，另有诊断命令及 SD I/O 时间。该差异说明从启动读回到观察到活跃下载的时间条件不同，值得在下轮记录实际接入时间。它不能单独确定监听对象曾被重建。

## 普通 32 KiB 单次复测

本轮基线用本目录的普通 16 KiB `plain-01-speed.json`，速度为 **590.9 KB/s**。用同一机身、DNG、客户端和位置。沿用此前成功的启动与接入流程，记录相机打开 Wi-Fi、电脑接入和发出下载请求的时刻。期间保持相机 Wi-Fi 开启，只有一个客户端发起一次下载。

将普通 32 KiB apply ZIP 的内容解压到专用 SD 卡根目录。按实际挂载点替换 `sd`，校验 ZIP 和 SD 上的 TTL。

```bash
card=patches/ks2-sndbuf/local/artifacts/32kib/ks2-v120-sndbuf-apply.zip
sd='/media/你的用户名/SD卡卷名'
printf '%s  %s\n' '6b08b9ca3cdd7937545f6a23d87c7ffb2951937d63f93ccc6425feeec5ad2fc6' "$card" |
  sha256sum -c - &&
  cmp "$sd/script/startup.ttl" <(unzip -p "$card" script/startup.ttl)
```

从仓库根目录使用两个 Bash 终端。终端 1 先抓包，改用实际相机 Wi-Fi 接口。日志出现 `listening on` 后，按记录的时序让电脑接入相机。

```bash
# 终端 1
session=analysis/experiments/ks2-v120-sndbuf-16kib-repro
run=plain-32kib-01
iface=wlp61s0
mkdir -p "$session/local"
capture="$session/local/$run.pcap"
test ! -e "$capture" &&
  sudo tcpdump -i "$iface" -y EN10MB -nn -s 0 -B 4096 -U \
    -Z "$(id -un)" -w "$capture" 'host 192.168.0.1 and tcp port 80' \
    2>"$session/local/$run-tcpdump.log"
```

```bash
# 终端 2
session=analysis/experiments/ks2-v120-sndbuf-16kib-repro
run=plain-32kib-01
url='http://192.168.0.1/v1/photos/100_1206/IMGP9496.DNG'
python3 analysis/tools/benchmark_download.py "$url" \
  --runs 1 --timeout 120 --against "$session/plain-01-speed.json" \
  --output "$session/$run-speed.json"
```

下载结束后在终端 1 按 `Ctrl+C`，再在终端 2 分析。若需要重采，在两个终端都改用新的 `run` 名称。

```bash
result="$session/$run-tcp.json"
partial="$session/local/$run-tcp.partial"
if test ! -e "$result" &&
   python3 analysis/tools/analyze_download.py "$session/local/$run.pcap" \
     --all-flows --benchmark "$session/$run-speed.json" > "$partial"; then
  mv "$partial" "$result"
fi
```

关机后把本轮的 `RESULT.TXT`、`CHECK.BIN`、`ENTERED.TXT` 和实际使用的 `startup.ttl` 存入 `local/plain-32kib-01-camera/`，把接入时序记在 `local/plain-32kib-01-notes.md`。机身报告应有 `MODE=1 STATUS=0 OLD=8192 READ=32768 WRITE_TRIED=1 WRITE_RC=0`。确认抓包报告零内核丢包，正文长度和 SHA-256 与基线一致，再比较最大观测在途量。超过 **17,376 B** 表明本次 32 KiB 允许的实际在途量超过已复现的 16 KiB 档。有效 MSS 为 1,448 B 时，握手后队列的预期上限为 **33,304 B**。若又落到 **8,688 B**，保留本轮材料，下一步读取下载时的监听和子 Socket 上限。遇到挂起或超时，按机身手册回退。 [SD 卡操作与回退](../../../patches/ks2-sndbuf/docs/KS2_RAM_SNDBUF_RUNBOOK.md)

### 32 KiB 实测中断

`plain-32kib-01` 的实机 TTL 与归档 32 KiB 普通包逐字节一致。机身报告显示监听上限读回 32,768 B，抓包报告零内核丢包。请求收到 HTTP 200，实际只下载 **270,537 B／21,571,059 B（1.25%）**。curl 在 **96.67 秒**收到连接重置，退出码为 56。日志中的 2,798 B/s 是失败样本的速率，不能作为完整下载吞吐。 [失败测速](plain-32kib-01-speed.json) · [部分抓包分析](plain-32kib-01-partial-tcp.json)

以客户端 SYN 为时间零点。前 **9.236 秒**内出现七个 **1.12–1.46 秒**的载荷空档，共 **8.83 秒**。每个空档之前都已收到序号更靠后的数据，空档后收到的第一段恰好补上累计 ACK 停留的位置，符合等待重传恢复的表现。此前两条成功的 16 KiB 连接也有秒级空档，但在各自的完整传输中都恢复了。32 KiB 最后一次推进的 ACK 确认了客户端已捕获的全部正文，随后约 **87.43 秒**未见新正文，至 **96.665 秒**首次收到相机地址发出的 TCP RST。

32 KiB 的最大观测在途量为 **15,928 B**，高于先前失败批次的 8,688 B，低于正常 16 KiB 的 17,376 B。客户端通告接收窗口为 49,152–64,512 B。当前抓包能区分序列缺口与后续停传，仍缺相机的活跃子 Socket 上限、发送队列占用、拥塞窗口和分配返回值。32 KiB 握手后理论可达 33,304 B。已有反编译显示非阻塞短写路径会尝试按可用空间请求连续缓冲，失败可返回 `0xff`，经 HTTP 包装表现为等待。这使共享 48 KiB 网络池的分配压力成为值得验证的候选之一，抓包无法确定它和无线或 SDIO 侧的缺口是否有因果关系。 [固件发送队列与分配路径](../../../firmware/investigation/KS2_TCP_SEND_QUEUE.md)

先在相同现场复测一次普通 16 KiB，确认同一文件仍可完整下载。后续 32 KiB 诊断应记录活跃子连接的上限与占用、发送分配失败计数及网络池最大空闲块。队列始终有数据且分配健康时，再对照 TCP 重传与 SDIO 等待。 [结果校验清单](SHA256SUMS)

## 普通 24 KiB 单次试验

16 KiB 已经通过浏览器重试。此次换成普通 24 KiB，按相同接入流程做一次 curl 下载和抓包。浏览器显示的瞬时速度作为重试观察，定量对照仍用本目录的普通 16 KiB `plain-01-speed.json`（590.9 KB/s）。

将普通 24 KiB apply ZIP 的内容解压到专用 SD 卡根目录。替换实际的 `sd`，然后验包和核对卡上的脚本。

```bash
card=patches/ks2-sndbuf/local/artifacts/24kib/ks2-v120-sndbuf-apply.zip
sd='/media/你的用户名/SD卡卷名'
printf '%s  %s\n' '8c4aaab30690bd8e45e4d218db24c6863afcdcb8a935a96f576efc54235d405a' "$card" |
  sha256sum -c - &&
  cmp "$sd/script/startup.ttl" <(unzip -p "$card" script/startup.ttl)
```

沿用 [普通 32 KiB 的双终端命令](#普通-32-kib-单次复测)，只将两处 `run=plain-32kib-01` 改为 `run=plain-24kib-01`。用同一张 DNG，先抓包、再下载一次。把 `RESULT.TXT`、`CHECK.BIN`、`ENTERED.TXT` 和实际使用的 `startup.ttl` 保存到 `local/plain-24kib-01-camera/`。

- 正常完成要求机身报告 `STATUS=0 OLD=8192 READ=24576 WRITE_TRIED=1 WRITE_RC=0`，同一 DNG 完整下载且 SHA-256 一致。抓包需可复算一条完整连接。遇到中途重置、长时间停传或超时，保留抓包和机身报告。
- 有效 MSS 为 1,448 B 时，24 KiB 配置预计在握手后取整至 **24,616 B**。记录最大观测在途量、常见突发量与吞吐。一次成功足以确认这一档在本轮条件下可用，持续稳定性和扩容收益可从这次试验分开判断。
- 若 24 KiB 完整通过，这里结束容量扫档，转向发送等待。在固定队列大小的条件下，优先测 ACK 回收、HTTP 轮询退出、正文再次入队和 SDIO 取得发送名额之间的时间。 [发送等待分析与实机测点](../../../firmware/investigation/KS2_SEND_WAIT.md#下一步验证与复查)

### 24 KiB 超时与抓包诊断

机身报告 `STATUS=0 READ=24576`，抓包报告零内核丢包。curl 收到 HTTP 200，但在 120 秒时只收到 **11,296,752 B／21,571,059 B（52.37%）** 后主动关闭。正常分析命令会拒绝未完成的测速。以下统计截在客户端首次 FIN 或 RST 前，排除超时关闭约 5.5 秒后才到达的 2,896 B。 [失败测速](plain-24kib-01-speed.json) · [三个现有抓包的对照统计](plain-24kib-01-partial-tcp.json)

| 抓包指标 | 普通 16 KiB | 诊断 16 KiB | 普通 24 KiB |
| --- | ---: | ---: | ---: |
| 最大观测在途量 | 17,376 B | 17,376 B | 24,616 B |
| 最常见突发量（5 ms 与 10 ms 分组一致） | 17,376 B | 17,376 B | 24,616 B |
| 全部突发起点间隔中位数（5 ms／10 ms 分组） | 24.741／27.153 ms | 23.946／26.649 ms | 18.521／28.678 ms |
| 相邻两组均为本档最常见大小时的起点间隔中位数（5 ms 分组） | 26.131 ms | 25.214 ms | 26.411 ms |
| 有序列重叠的服务端载荷记录 | 2 | 6 | 28 |
| 重叠字节占唯一 TCP 载荷的比例 | 0.020% | 0.054% | 0.389% |
| ≥1 秒的相邻载荷空档 | 8 | 8 | 71 |
| ≥1 秒且恢复时从累计 ACK 等待的位置开始补发 | 7 | 8 | 65 |

24 KiB 的 71 段秒级空档累计 **87.86 秒**，约占首末正文之间 102.39 秒的 **86%**。其中 65 段在停顿前已有更高序号的载荷到达，恢复时才补上累计 ACK 等待的数据。此前两条成功的 16 KiB 各只有 7 或 8 次这类停顿，且两条都传完了完整文件。只数重叠字节会漏掉原段未到达抓包点、随后由重传补齐的情况。

完整突发仍有约 26 ms 的节奏。10 ms 分组下，24 KiB 在 52／78 ms ±2 ms 内分别有 **29／5** 个间隔，425 个间隔中占 **8.0%**。普通 16 KiB 有 **80／19** 个，738 个间隔中占 **13.4%**。这批数据不支持跳过两三个轮询周期变得更频繁。24 KiB 的突发量确实增加，而完整突发之间的典型间隔变化很小。吞吐恶化主要发生在约 1 秒量级的序列缺口等待。最后一段超时前正文已被客户端确认，之后又空等约 17.51 秒，表现有别于前面的等缺段。

共享网络池的分配仍是候选。24,616 B 是 48 KiB 池约一半的载荷预算，另外还有分块、接收、描述符与碎片开销。已知发送路径可能在申请连续缓冲或描述符失败后交回 HTTP 重试，但单靠入队前申请失败，难以解释为什么客户端先收到了同一序列缺口后面的数据。SDIO／驱动发送路径有独立的信号量等待和下游提交失败分支，与出现前向数据缺口的形态更直接一致。抓包只在客户端，因此还无法在主机驱动、SDIO、空口和客户端接收链之间定位缺段，也无法确认池或描述符是否耗尽。两种资源问题可以同时出现。 [发送缓冲和分配路径](../../../firmware/investigation/KS2_TCP_SEND_QUEUE.md) · [SDIO 等待路径](../../../firmware/investigation/KS2_SEND_WAIT.md#tcp-和-sdio-各自等待什么)

## 1. 准备卡包与时间记录

从仓库根目录用 Bash 执行。使用已归档的普通包，目录名是 `16kib`。专用 SD 卡上解压该 ZIP 的内容到卡根目录。把下面的 `sd` 改为 SD 卡在电脑上的实际挂载点，核对卡上的 TTL 和 ZIP 内的 TTL 逐字节一致。

```bash
card=patches/ks2-sndbuf/local/artifacts/16kib/ks2-v120-sndbuf-apply.zip
sd='/media/你的用户名/SD卡卷名'
printf '%s  %s\n' '46b97530c984e9f715eaaf6980002e63d5828026b81a8ef4f7e775d39834b892' "$card" |
  sha256sum -c -
cmp "$sd/script/startup.ttl" <(unzip -p "$card" script/startup.ttl)
```

用已验证的方式进入脚本模式，关机插卡并冷启动。电脑先不要自动接入相机 Wi-Fi，手机和 Image Sync 等相机客户端保持断开。相机打开 Wi-Fi 后保持开启，直到本次下载完成。记录相机开启 Wi-Fi、电脑接入相机 Wi-Fi、发出下载请求的时间，格式统一用带时区的本地时间或 UTC。若只有关机后才能看相机报告，沿用既有流程，在打开 Wi-Fi 约两分钟后让电脑接入，完成采集后再关机取报告。 [SD 卡操作与回退](../../../patches/ks2-sndbuf/docs/KS2_RAM_SNDBUF_RUNBOOK.md)

## 2. 抓包、单次测速与复算

两个终端都在仓库根目录，使用同一个 `run` 名称。首次用 `plain-01`。若之后重测，改用新的名称，保留每次原始数据。先在终端 1 启动抓包，尽量早于电脑接入相机 Wi-Fi。改用本机实际的相机 Wi-Fi 接口。看到日志中的 `listening on` 后，再让电脑接入。

```bash
# 终端 1
session=analysis/experiments/ks2-v120-sndbuf-16kib-repro
run=plain-01
iface=wlp61s0
mkdir -p "$session/local"
capture="$session/local/$run.pcap"
test ! -e "$capture" &&
  sudo tcpdump -i "$iface" -y EN10MB -nn -s 0 -B 4096 -U \
    -Z "$(id -un)" -w "$capture" 'host 192.168.0.1 and tcp port 80' \
    2>"$session/local/$run-tcpdump.log"
```

```bash
# 终端 2
session=analysis/experiments/ks2-v120-sndbuf-16kib-repro
run=plain-01
url='http://192.168.0.1/v1/photos/100_1206/IMGP9496.DNG'
baseline=analysis/experiments/ks2-v120-sndbuf-12-vs-16/16kib-speed.json

python3 analysis/tools/benchmark_download.py "$url" \
  --runs 1 --timeout 120 --against "$baseline" \
  --output "$session/$run-speed.json"
```

下载结束后在终端 1 按 `Ctrl+C`，保留抓包统计。再在终端 2 执行分析。成功后才将分析结果移出 `local/`。

```bash
result="$session/$run-tcp.json"
partial="$session/local/$run-tcp.partial"
if test ! -e "$result" &&
   python3 analysis/tools/analyze_download.py "$session/local/$run.pcap" \
     --all-flows --benchmark "$session/$run-speed.json" > "$partial"; then
  mv "$partial" "$result"
fi
```

关机取卡后，把 `script/KS2TCP/RESULT.TXT`、`CHECK.BIN` 和 `ENTERED.TXT` 保存到本实验的 `local/plain-01-camera/`。可以一并保存实际使用的 `startup.ttl`。在 `local/plain-01-notes.md` 记下时间、卡包、是否发生 Wi-Fi 开关或重新连接。PCAP、机身报告和运行日志留在 `local/`。目录根层存放测速和 TCP 统计 JSON。

## 3. 判断结果

先核对 `RESULT.TXT` 有 `MODE=1 STATUS=0 OLD=8192 READ=16384 WRITE_TRIED=1 WRITE_RC=0`，抓包日志报告零内核丢包，分析器成功核对一条连接的完整 DNG 和 SHA-256。再读 `runs[0].max_observed_in_flight_span_bytes` 和 `runs[0].bursts_by_gap_ms["5"].common_sizes_bytes[0]`。后者包含最常见的突发字节数及出现次数。

| 普通包复测结果 | 下一项检查 |
| --- | --- |
| 两项都恢复到约 17,376 B | 用诊断版 16 KiB 包再冷启动一次，按同样流程测一条连接，使用另一个名称，如 `http-samples-01`。把 `DIAG.TXT` 和当次机身报告放在对应的本地目录。 |
| 两项仍为 8,688 B | 进入 Socket 读回诊断。下一张诊断卡应记录写入后、建连前和下载中的监听对象及上限，再按活跃 HTTP 描述符读同一条连接的子 Socket 上限和占用。 |
| 结果混合或验收失败 | 保留原始记录并查机身报告、抓包完整性及接入时序。验收失败时先按手册回退机身，之后用新名称重采。 |

复现阶段固定 16 KiB。只有在子 Socket 已确认继承 16 KiB 配置、抓包却仍显示 8,688 B 在途时，才进入拥塞窗口、实际队列占用和共享内存池的排查。 [Socket 字段与发送队列路径](../../../firmware/investigation/KS2_TCP_SEND_QUEUE.md)
