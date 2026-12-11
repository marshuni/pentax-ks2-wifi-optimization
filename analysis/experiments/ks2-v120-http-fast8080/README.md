# K-S2 1.20 路线 2：8080 端口轻量高速照片下载服务实验

本实验在独立端口 **8080** 部署轻量高速照片下载服务（[fast8080.c](../../../patches/ks2-http-fast8080/fast8080.c)，使用 `clang-18` 交叉编译为 2,796 B 零重定位 ARMv7-A 代码），与原厂 80 端口完全隔离，全程**零只读代码页写入**：

- **运行方式**：由派生短生命周期启动器 `STAGE.BIN` 在工程脚本后台任务中启动，入口即撤销临时命令（`244 -> 243`），开启 Wi-Fi 后监听 `0.0.0.0:8080`，关闭 Wi-Fi 时自动关闭监听 Socket、释放 64 KiB 缓冲并干净退出。
- **高速传输设计**：
  - 向相机 DRAM 池申请 **64 KiB** 顺序读缓冲，经固件文件系统 vtable（`*(0x40D226E4)`）大块读取 `C:\DCIM\<dir>\<file>`；
  - 对 8080 数据连接启用 **Treck 原生阻塞 `send()`**（`SO_SNDBUF = 16384`、`SO_SNDLOWAT = 2048`、`rtoMin = 120 ms`），彻底消除 25-tick 轮询与 256 KiB 分块切换边界停顿；
  - 支持与原厂兼容的路径格式：`http://192.168.0.1:8080/v1/photos/<dir>/<file>`（拒绝 `..` 路径穿越）。
- **离线验证**：已通过 [verify_offline.py](../../../patches/ks2-http-fast8080/verify_offline.py) 经真实 `STAGE.BIN` 与 `FAST8080.BIN` 端到端仿真通过（8080 绑定、150 KB 多块 DNG 流式传输、404/路径穿越拦截、Wi-Fi 关闭零泄漏退出）。

## 1. 构建与制卡

```bash
python3 patches/ks2-http-fast8080/build_cards.py
python3 patches/ks2-http-fast8080/verify_offline.py
```

将 `patches/ks2-http-fast8080/local/artifacts/track2-fast8080/ks2-v120-http-fast8080.zip`（v2.1 128 KiB 缓冲 SHA-256 `9fed33b3219faeeddc7b56fe998e31b48f51b031992cb530bd18b511b041f1d3`）解压到清空的专用 SD 卡根目录。

## 2. 实机运行与采集流程（8080 端口测速 + 抓包）

1. 插卡开机，等待相机正常启动后**开启机身 Wi-Fi**（等待约 2 秒让 8080 监听就绪）。
2. 电脑接入相机 Wi-Fi 前，在终端 1 启动抓包（注意端口改为 **`tcp port 8080`**）：
   ```bash
   session=analysis/experiments/ks2-v120-http-fast8080
   run=fast8080-02
   iface=wlp61s0
   mkdir -p "$session/local"
   capture="$session/local/$run.pcap"
   test ! -e "$capture" &&
     sudo tcpdump -i "$iface" -y EN10MB -nn -s 0 -B 4096 -U \
       -Z "$(id -un)" -w "$capture" 'host 192.168.0.1 and tcp port 8080' \
       2>"$session/local/$run-tcpdump.log"
   ```
3. 电脑接入相机 Wi-Fi 后，在终端 2 运行单次测速（URL 指向 `:8080`，对照 `track1-02-speed.json`）：
   ```bash
   session=analysis/experiments/ks2-v120-http-fast8080
   run=fast8080-02
   url='http://192.168.0.1:8080/v1/photos/100_1206/IMGP9496.DNG'
   baseline=analysis/experiments/ks2-v120-http-accel/track1-02-speed.json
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
        --port 8080 --all-flows --benchmark "$session/$run-speed.json" > "$partial"; then
     mv "$partial" "$result"
   fi
   ```
5. **先在机身上关闭 Wi-Fi**（等待 1–2 秒让 8080 服务干净退出并写入 `RESULT.TXT`），再正常关机取卡，将卡上 `script/KS2F8080/` 生成的全部文件归档到 `analysis/experiments/ks2-v120-http-fast8080/local/camera/`。

## 3. 机身验收标准

关闭 Wi-Fi 后，`script/KS2F8080/RESULT.TXT` 预期输出：

```text
KS2F8080 STATUS=0 PHASE=STOPPED RC=1261600896
```

（若直接关机未先关 Wi-Fi，`PHASE.TXT` 会停在 `KS2F8080 PHASE=SERVING_8080 STATUS=40 RC=-1`，属正常现象。）

## 4. `fast8080-01` 实机结果与分析

1. **功能验证 100% 通过**：自研 C 版 8080 服务完整下载了 21,571,059 B DNG（SHA-256 精确一致），关闭 Wi-Fi 后干净退出（`KS2F8080 STATUS=0 PHASE=STOPPED RC=1261600896`）。
2. **`analyze_download.py` 报错原因**：脚本默认过滤 `--port 80`，加上 `--port 8080` 后已正常生成 [fast8080-01-tcp.json](fast8080-01-tcp.json)。
3. **为何首版速度仅 `440.4 KB/s`（`48.98 s`）**：
   - `gap=5ms` 的 `ack_to_next_med` 已从 ~17 ms 降至 **`6.70 ms`**，**25 ms 轮询瓶颈已彻底消除**；
   - 但持续满载 16 KiB 无间隔轰炸导致空口/SDIO 严重丢包：**重传暴增至 `359` 次**（`track1-02` 仅 26 次），触发 **`105` 次 RTO 停顿共浪费 `17.50 s`**，另有 1,511 次 `5..20 ms` 回压空隙合计 `11.22 s`；
   - 此外 `tune_socket(cfd, 1)` 在 `accept()` 后覆写了 `+0x58 = 16384`，绕开了握手 MSS 取整（`max_in_flight = 15928`）。
   - **优化方向（v2）**：在无 25 ms 轮询的情况下不再需要用 16 KiB 顶着丢包悬崖跑——将监听 Socket `SO_SNDBUF` 调至 **12 KiB**（由握手自动取整为 13,032 B = 9 MSS，子连接 `accept()` 后仅清除 `O_NONBLOCK` 不覆写 `+0x58`），每次 `send()` 传入 12 KiB，大幅压低空口丢包与 RTO。

## 5. `fast8080-02`（v2：12 KiB + 零闪灯等待）——正式突破 `1.09 MB/s`！

| 指标 | 基线 `plain-01`（80 端口 16 KiB） | `track1-02`（80 端口动态阻塞） | `fast8080-01`（16 KiB） | **`fast8080-02`（v2，12 KiB）** |
| --- | ---: | ---: | ---: | ---: |
| 21.57 MB DNG 总耗时 | `36.53 s` | `23.98 s` | `48.98 s` | **`19.81 s`** |
| 平均 / 数据段吞吐 | `590.5 / 592.4 KB/s` | `899.5 / 902.3 KB/s` | `440.4 / 440.4 KB/s` | **`1,088.8 / 1,095.9 KB/s`** |
| 相对 `track1-02` / `plain-01` | — | `+52.2%` vs `plain-01` | `-51.0%` vs `track1-02` | **`+21.0%` vs `track1-02`（`+84.4%` vs `plain-01`）** |
| TCP 重传段数 / 重叠字节 | `24` / `4,344 B` | `26` / `26,064 B` | `359` / `133,419 B` | **`35` / `11,584 B`（仅 `0.05%`）** |
| `>= 100 ms` RTO 停顿 | 8 次，`10.59 s` | 19 次，`3.21 s` | 105 次，`17.50 s` | **24 次，`3.75 s`**（最大 `297.7 ms`） |
| `5..20 ms` 短空隙 | — | — | 1,511 次，`11.22 s` | **606 次，`4.42 s`**（中位 `6.6 ms`） |

### 瓶颈拆解与结论
- **12 KiB 甜点位完全命中**：重传从 359 次暴降至 35 次（重叠率仅 `0.05%`），最大在途量精确等于握手取整的 `13,032 B`（9 MSS），剔除空口 RTO 后的净传输速率已达 **`1.34 MB/s`**。
- **剩余 19.81 s 构成**：`11.64 s` 纯流式传输 + `4.42 s` SD 卡同步读/SDIO 回压 + `3.75 s` 空口丢包 RTO。已非常接近 K-S2 硬件链路上限；若继续微调，仅剩 `rtoMin` 降至 `60–80 ms` 或读缓冲增至 `128–256 KiB` 约 10–15% 的余量。
