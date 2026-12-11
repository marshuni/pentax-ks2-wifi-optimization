# K-S2 1.20 路线 1：原生 80 端口常驻加速实验（16 KiB + rtoMin + ACK 事件驱动唤醒）

本实验部署路线 1 常驻 RAM Patch（全程**零只读代码页写入**），通过原版参考 `K3STAGE.BIN` 在可写 DRAM 中常驻 16 KiB 载荷 `HACC.BIN`，同时实施两项核心优化：

1. **降低最小 RTO（`socket + 0x120`）**：读取实机 `old_rto_min` 与 `tvTickLength`（`0x40D0DBC0`），自适应把 ~1,000 ms 的 `rtoMin` 降至 `120 ms`（且不低于 `2 * tvTickLength`），由 `FUN_406380cc` 自动继承给所有新建子连接，大幅缩短多包丢包后的 Reno RTO 死等时间。
2. **ACK 事件驱动唤醒（消除 ~26 ms 轮询空窗）**：利用 Treck 原生 `tfSocketNotify`（`0x4044e950`）在可写 RAM 中的回调槽位，在监听 Socket 注册 `TM_CB_ACCEPT`（`+0xC8 = 0x0002`），新连接到来时自动为 80 端口子连接挂上可写回调（`+0xC8 = 0x0300`）；当 ACK 释放发送空间且控制队列 2 为空时（`FUN_4088e534()` 去重），直接调用 `FUN_4038935c(2, &msg, 12)` 唤醒 HTTP 控制任务，跳过 25-tick 轮询延时。
3. **保留已验证稳态队列参数**：`SO_SNDBUF = 16384`（`+0x58`），`SO_SNDLOWAT = 2048`（`+0x5c`）。

- **对照基线**：[plain-01-speed.json](../ks2-v120-sndbuf-16kib-repro/plain-01-speed.json)（`36.53 s`，`590.5 KB/s`，含 8 次 RTO 停顿共 `10.59 s`）。
- **离线验证**：已通过 [verify_offline.py](../../../patches/ks2-http-accel/verify_offline.py) 经真实原版 `K3STAGE.BIN` 与 `HACC.BIN` 全量验证（含常驻保留、参数调优、`listener_cb` 挂载子连接、`write_cb` 队列 2 唤醒与去重、前置失败释放回退及 TTL 清理）。

## 1. 构建与制卡

```bash
python3 patches/ks2-http-accel/build_cards.py
python3 patches/ks2-http-accel/verify_offline.py
```

将 `patches/ks2-http-accel/local/artifacts/track1-ack-rtomin/ks2-v120-http-accel.zip`（v2 SHA-256 `0398e39316d1c191c3436da949e15985f91ffa6faeae43269a2883bb1c1bd389`）解压到清空的专用 SD 卡根目录。

## 2. 实机运行与采集流程（测速 + 抓包）

1. 插卡开机，等待相机进入正常状态后**开启机身 Wi-Fi**（脚本会自动轮询等待监听就绪、装载常驻载荷并完成临时命令清理）。
2. 电脑接入相机 Wi-Fi 前，在终端 1 启动抓包（将 `iface` 改为实际无线网卡名）：
   ```bash
   session=analysis/experiments/ks2-v120-http-accel
   run=track1-02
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
   session=analysis/experiments/ks2-v120-http-accel
   run=track1-02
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
5. 正常关机取卡，将卡上 `script/KS2HACC/` 生成的全部文件复制到 `analysis/experiments/ks2-v120-http-accel/local/camera/`。
6. 若出现无响应或挂起，立即断电取卡并保留最后落盘的 `PHASE.TXT` 等文件，换普通卡冷启动即可恢复，不要重复试跑。

## 3. 机身验收标准

`script/KS2HACC/RESULT.TXT` 预期输出：

```text
KS2HACC STATUS=0 PHASE=DONE STATE=<对齐地址> OLD_RTOMIN=<原值> NEW_RTOMIN=<新值> TICK_LEN=<节拍> CLEANUP=1 COUNT_AFTER=243
```

## 4. 实机结果与根因分析

### 4.1 首次常驻 RAM Patch 实机运行成功
- `local/camera/RESULT.TXT`：
  ```text
  KS2HACC STATUS=0 PHASE=DONE STATE=1458302976 OLD_RTOMIN=1000 NEW_RTOMIN=120 TICK_LEN=10 CLEANUP=1 COUNT_AFTER=243
  ```
- 去掉 `:restore_span` 后机身全程稳定不关机，成功常驻 16 KiB DRAM（`0x56EC2000`），`rtoMin = 120 ms` 生效（32 次 RTO 停顿总耗时仅 `5.02 s`，最大单次停顿 `284.4 ms`），均速 `611.3 KB/s`（相对 `plain-01` `+3.5%`）。

### 4.2 为何 25 ms 突发起点间隔仍未缩短（核心根因）
- `gap=5ms` 突发起点间隔中位数仍为 **`25.35 ms`**（1,180 组），与 `rtomin-120-01`（`25.32 ms`）几乎完全一致。
- **根因已明确**：`FUN_4088d2e0` 在派发会话并发现控制队列 2 为空后，调用的 `FUN_403d806c(0x19)` 是**不可被队列消息打断的纯定时睡眠（`dly_tsk(25)`）**，而非“带超时的阻塞读队列”。因此一旦控制任务进入 `FUN_403d806c(0x19)`，即便我们的 `write_cb` 在 1 ms 后就向队列 2 投递了唤醒消息，控制任务也必须把 25 ticks（~26 ms）全部睡满才会醒来取消息。
- **结论**：
  - 原厂 80 端口兼容模式已可通过纯 TTL `16 KiB + rtoMin=120 ms` 稳定拿到 `+5%` 提速与 **6.4 倍最大停顿缩减**；
  - 若要彻底突破 25-tick 睡眠与原厂 4 KiB 缓冲上限，**路线 2（8080 端口常驻轻量高速下载服务，直接用大块 DRAM 读缓冲 + Treck 阻塞 `send()`）** 是最干净、收益最高的方向（如需继续深挖 80 端口，则须额外核查 RTOS 是否提供 `rel_wai(http_ctrl_task_id)` 强行打断定时睡眠）。

### 4.3 `track1-02`（v2：动态阻塞 `send` + 尾块自动恢复 `O_NONBLOCK`）——突破 `902 KB/s`（`+52.2%`）

静态排查确认 `rel_wai` 未链接进固件，而真机采样 `DIAG.TXT` 证实原厂 HTTP 以 **256 KiB** 分块读取照片。v2 版 `HACC.BIN` 改为在 `write_cb` 中检测当前活跃会话的 `remaining`（`sess + 0x4efc`）：`remaining > 16384` 时清除 `child_sock + 0x30` 的 `0x80` 位切入 Treck 原生阻塞 `send()`，尾块 `remaining <= 16384` 或空闲时自动恢复 `0x80` 保障 Keep-Alive 安全。

| 指标 | 基线 `plain-01`（16 KiB） | `rtomin-120-01` | `track1-01`（队列 2 唤醒） | **`track1-02`（v2 动态阻塞）** |
| --- | ---: | ---: | ---: | ---: |
| 下载总耗时（21.57 MB DNG） | `36.53 s` | `34.69 s` | `35.29 s` | **`23.98 s`** |
| 平均吞吐 / 数据段吞吐 | `590.5 / 592.4 KB/s` | `621.7 / 623.3 KB/s` | `611.3 / 613.0 KB/s` | **`899.5 / 902.3 KB/s`（`+52.2%`）** |
| `>= 100 ms` RTO 停顿 | 8 次，`10.59 s` | 29 次，`4.69 s` | 32 次，`5.02 s` | **19 次，`3.21 s`**（最大 `423.6 ms`） |
| `20..100 ms` 块边界停顿 | — | — | — | 231 次，合计 `5.92 s` |
| 剔除 RTO 后的净传输速率 | `~832 KB/s` | `~719 KB/s` | `~713 KB/s` | **`1,038 KB/s`（> 1 MB/s）** |

- **新发现**：
  1. 剔除 19 次空口 RTO（`3.21 s`）后，80 端口净有效传输速率已达 **`1.04 MB/s`**；进一步剔除 256 KiB 分块切换期因恢复 `0x80` 产生的 231 次 ~25 ms 边界停顿（`5.92 s`），**阻塞连续流阶段的实际速率高达 `1.45 MB/s`**，实证 K-S2 Wi-Fi + SDIO + SD 卡硬件链路可稳定承载 **1.4–1.5 MB/s**。
  2. 剩余 `5.92 s` 块边界停顿源于每 256 KiB 块尾恢复 `0x80` 后，下一块首包先走了一次非阻塞短写。未来在路线 2（8080 端口全程阻塞连续发送）或优化 80 端口块切换时机后，有望进一步逼近 `1.3–1.4 MB/s`。
