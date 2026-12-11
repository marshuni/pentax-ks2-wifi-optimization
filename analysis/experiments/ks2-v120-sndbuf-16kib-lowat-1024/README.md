# K-S2 1.20 16 KiB 发送队列 + 1024 B 发送低水位对照实验

本实验在已验证的 16 KiB 监听发送队列（`socket + 0x58 = 16384`）基础上，仅额外将监听 Socket 的发送低水位 `SO_SNDLOWAT`（`socket + 0x5c`）从原厂默认 **2,048 B** 调整为 **1,024 B**（单变量对照，不驻留任何 ARM 代码、不修改只读代码页）。

- **对照基线**：[plain-01-speed.json](../ks2-v120-sndbuf-16kib-repro/plain-01-speed.json) 与 [plain-01-tcp.json](../ks2-v120-sndbuf-16kib-repro/plain-01-tcp.json)（`SO_SNDBUF = 16384`、`SO_SNDLOWAT = 2048`）。
- **实验假设**：1,024 B 小于单个有效 TCP 段（1,448 B），理论上单段 ACK 即可跨过低水位标为可写；配合抓包可观察在原厂 25-tick 轮询仍在场时，单调低水位对突发量、在途量、突发间隔与重传的实际影响，为下一步引入 ACK 事件驱动唤醒提供干净基线。

## 1. 卡包构建与制卡

```bash
python3 patches/ks2-sndbuf/build_cards.py \
  --size-kib 16 --sndlowat 1024 --reference patches/references
(cd patches/ks2-sndbuf/local/artifacts/16kib-lowat-1024 && sha256sum -c SHA256SUMS)
```

将 `patches/ks2-sndbuf/local/artifacts/16kib-lowat-1024/ks2-v120-sndbuf-apply.zip` 解压到清空的专用 SD 卡根目录。

## 2. 实机运行与采集流程（测速 + 抓包）

1. 插卡开机，等待相机进入正常状态后开启机身 Wi-Fi。
2. 电脑接入相机 Wi-Fi 前，在终端 1 启动抓包（将 `iface` 改为实际无线网卡名）：
   ```bash
   session=analysis/experiments/ks2-v120-sndbuf-16kib-lowat-1024
   run=lowat-1024-01
   iface=wlp61s0
   mkdir -p "$session/local"
   capture="$session/local/$run.pcap"
   test ! -e "$capture" &&
     sudo tcpdump -i "$iface" -y EN10MB -nn -s 0 -B 4096 -U \
       -Z "$(id -un)" -w "$capture" 'host 192.168.0.1 and tcp port 80' \
       2>"$session/local/$run-tcpdump.log"
   ```
3. 电脑接入相机 Wi-Fi 后，在终端 2 运行单次测速（将 `url` 改为卡上实际 DNG 路径）：
   ```bash
   session=analysis/experiments/ks2-v120-sndbuf-16kib-lowat-1024
   run=lowat-1024-01
   url='http://192.168.0.1/v1/photos/100_1206/IMGP9496.DNG'
   baseline=analysis/experiments/ks2-v120-sndbuf-16kib-repro/plain-01-speed.json
   python3 analysis/tools/benchmark_download.py "$url" \
     --runs 1 --timeout 120 --against "$baseline" \
     --output "$session/$run-speed.json"
   ```
4. 停止抓包后，在终端 2 生成 TCP 分析统计：
   ```bash
   result="$session/$run-tcp.json"
   partial="$session/local/$run-tcp.partial"
   if test ! -e "$result" &&
      python3 analysis/tools/analyze_download.py "$session/local/$run.pcap" \
        --all-flows --benchmark "$session/$run-speed.json" > "$partial"; then
     mv "$partial" "$result"
   fi
   ```
5. 正常关机取卡，将卡上 `script/KS2TCP/` 下的 `RESULT.TXT`、`ENTERED.TXT`、`CHECK.BIN` 归档到 `analysis/experiments/ks2-v120-sndbuf-16kib-lowat-1024/local/camera/`。

## 3. 机身验收标准

`RESULT.TXT` 预期输出：

```text
KS2TCP MODE=1 STATUS=0 FD=1 OLD=8192 READ=16384 WRITE_TRIED=1 WRITE_RC=0 LOWAT=1024 LOWAT_RC=0
```

（`FD` 以实际监听描述符为准，须满足 `STATUS=0`、`READ=16384`、`LOWAT=1024`、`LOWAT_RC=0`。）

## 4. 实机结果与抓包根因分析

机身 `local/camera/RESULT.TXT` 精确匹配预期（`STATUS=0 READ=16384 LOWAT=1024 LOWAT_RC=0`），下载校验完整（21,571,059 B），但**单调低水位至 1,024 B 导致速率明显下降（-36.3%）**：

| 指标 | 基线 `plain-01`（`16384 / 2048`） | 本次 `lowat-1024-01`（`16384 / 1024`） |
| --- | ---: | ---: |
| 总耗时 | `36.53 s` | `57.30 s`（`+20.77 s`） |
| 平均吞吐 | `590.5 KB/s`（数据段 `592.4 KB/s`） | `376.4 KB/s`（`-36.3%`） |
| 5 ms 分组突发起点间隔中位数 | `24.74 ms` | `25.39 ms` |
| `>= 200 ms` 停顿次数与总停顿时间 | **8 次，合计 `10.59 s`** | **23 次，合计 `28.51 s`** |
| 剔除 RTO 停顿后的净传输速率 | `~832 KB/s` | `~749 KB/s` |
| TCP 重传段数 | `24` 次 | `74` 次（`3.1x`） |

### 关键根因发现（PCAP 逐包确认）

1. **停顿来源是“多包丢包 + Treck Reno 缺 NewReno/SACK + ~1.15 s 最小 RTO”**：
   - 以 `t = 0.155s..1.454s` 首次 1.27 s 停顿为例：同一突发丢失连续 3 段（`3765003870`、`3765005318`、`3765006766`）；客户端发出 3 个 DupACK 后，相机仅快速重传第 1 段（`3765003870`），收到部分 ACK（`3765005318`）后退出快速恢复，随后**静默死等 1.27 秒**直到 RTO 超时才重传剩余两段。这与机身观察到的“SD 卡灯闪一阵、熄灭 1 秒多”完全对应。
2. **为何 `SO_SNDLOWAT=1024` 反而更慢**：
   - 在原厂 25-tick 轮询仍在场时，把低水位降到 1,024 B 使入队更碎片化、空口/SDIO 突发更易触发多包丢包，RTO 次数从 8 次增至 23 次，额外烧掉 `17.92 s`。
3. **对后续优化的直接指导**：
   - **放弃降低 `SO_SNDLOWAT` 至 1,024 B**，保留 `2,048 B`（或结合事件驱动再评估）；
   - **新发现的高收益点**：`0x40636cac` 中每个 Treck Socket 在可写 RAM `+0x120` 保存 `rtoMin`（当前把直连 Wi-Fi 0.2 ms RTT 的 RTO 钳位在 ~1.15 s），后续可与 **ACK 事件驱动唤醒** 一并作为核心优化项验证。
