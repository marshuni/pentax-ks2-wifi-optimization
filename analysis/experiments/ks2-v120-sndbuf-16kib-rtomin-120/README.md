# K-S2 1.20 16 KiB 发送队列 + rtoMin=120 ms 纯 TTL 对照实验

本实验在已验证的 16 KiB 监听发送队列（`socket + 0x58 = 16384`、`+0x5c = 2048`）基础上，仅额外将监听 Socket 的最小重传超时 `rtoMin`（`socket + 0x120` = `sock + 288`）从实机已确认的原厂默认 **1,000 ms** 降至 **120 ms**（纯 TTL 两次 `SYS_reg set`，零常驻代码、零临时命令、零只读页写入）。

- **对照基线**：[plain-01-speed.json](../ks2-v120-sndbuf-16kib-repro/plain-01-speed.json)（`36.53 s`，`590.5 KB/s`，含 8 次 ~1.15 s RTO 停顿合计 `10.59 s`）。
- **实验假设**：直连 Wi-Fi 的中位 RTT 仅 ~0.2 ms，`rtoMin = 120 ms` 仍为 RTT 的 600 倍；当偶发多包丢包触发 Treck Reno RTO 时，单次停顿应从 ~1.15 s 缩短至 ~0.12–0.15 s，显著回收被 RTO 浪费的时间。

## 1. 卡包构建与制卡

```bash
python3 patches/ks2-sndbuf/build_cards.py \
  --size-kib 16 --rto-min 120 --reference patches/references
(cd patches/ks2-sndbuf/local/artifacts/16kib-rtomin-120 && sha256sum -c SHA256SUMS)
```

将 `patches/ks2-sndbuf/local/artifacts/16kib-rtomin-120/ks2-v120-sndbuf-apply.zip` 解压到清空的专用 SD 卡根目录。

## 2. 实机运行与采集流程（测速 + 抓包）

1. 插卡开机，等待相机正常启动后开启机身 Wi-Fi。
2. 电脑接入相机 Wi-Fi 前，在终端 1 启动抓包（将 `iface` 改为实际无线网卡名）：
   ```bash
   session=analysis/experiments/ks2-v120-sndbuf-16kib-rtomin-120
   run=rtomin-120-01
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
   session=analysis/experiments/ks2-v120-sndbuf-16kib-rtomin-120
   run=rtomin-120-01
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
5. 正常关机取卡，将卡上 `script/KS2TCP/` 下的 `RESULT.TXT`、`ENTERED.TXT`、`CHECK.BIN` 归档到 `analysis/experiments/ks2-v120-sndbuf-16kib-rtomin-120/local/camera/`。

## 3. 机身验收标准

`RESULT.TXT` 预期输出：

```text
KS2TCP MODE=1 STATUS=0 FD=1 OLD=8192 READ=16384 WRITE_TRIED=1 WRITE_RC=0 OLD_RTOMIN=1000 RTOMIN=120 RTOMIN_RC=0
```

## 4. 实机结果与抓包分析（刷新最高速率）

机身 `local/camera/RESULT.TXT` 精确匹配预期（`STATUS=0 READ=16384 OLD_RTOMIN=1000 RTOMIN=120 RTOMIN_RC=0`），下载校验完整（21,571,059 B），**刷新单次实机最高速率（`621.7 KB/s`，`+5.2%`）**：

| 指标 | 基线 `plain-01`（`rtoMin=1000`） | `lowat-1024-01`（`rtoMin=1000`） | 本次 `rtomin-120-01`（`rtoMin=120`） |
| --- | ---: | ---: | ---: |
| 总耗时 / 均速 | `36.53 s` / `590.5 KB/s` | `57.30 s` / `376.4 KB/s` | **`34.69 s` / `621.7 KB/s`**（`+5.2%`） |
| 最大单次停顿 | `1,939.8 ms` | `2,418.3 ms` | **`304.9 ms`**（缩短 **6.4 倍**） |
| RTO 停顿次数与总时长 | 8 次，合计 `10.59 s` | 23 次，合计 `28.51 s` | 29 次（单次 ~122–145 ms），合计 **`4.69 s`** |
| 5 ms 分组突发起点间隔中位数 | `24.74 ms` | `25.39 ms` | `25.32 ms`（1,206 组） |

### 结论

1. **`rtoMin = 120 ms` 实机效果完全符合预期**：单次 Reno RTO 停顿从 ~1.15–1.30 s 降至 ~0.12–0.15 s；尽管本轮空口丢包触发了 29 次 RTO（为 `plain-01` 的 3.6 倍），总 RTO 耗时仍比 `plain-01` 少 `5.90 s`（若按 23 次算比 `lowat-1024-01` 省下超过 `23 s`）。
2. **剩余耗时几乎完全由 25-tick 轮询支配**：`1,206 组 × 25.3 ms ≈ 30.5 s`，几乎占满扣除 RTO 后的全部 `30.0 s`。下一步直接验证去掉 `:restore_span` 的 **ACK 事件驱动唤醒 + `rtoMin=120`** 常驻卡包。
