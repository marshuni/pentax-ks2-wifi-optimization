# Pentax K-S2 固件逆向与 Wi-Fi 传输性能优化

[离线调查与分析结果](KS2_OFFLINE_INVESTIGATION.md)记录了 1.20 固件的解包、Ghidra 地址、1.10 抓包复算和后续验证路线。

## 1. 任务背景与目标

针对自有 Pentax K-S2 相机，研究其无线文件传输吞吐量远低于 PHY 速率的原因，定位限制所在的软件或硬件层，并评估通过最小化固件补丁或客户端优化提升吞吐量的可行性。当前环境为 Ubuntu 24.04，使用 curl、iw、tcpdump、Wireshark/TShark，以及后续的 Ghidra 等逆向工具。

首要目标是验证瓶颈，而非直接刷写固件或替换协议栈。优先采用可复现、非持久化、可回退的实验。

## 2. 已完成实验与证据

### 2.1 无线链路

相机地址为 `192.168.0.1`，HTTP 端口 80，笔记本接口为 `wlp61s0`。扫描结果显示 802.11n HT20、2.4 GHz 信道 1、RX MCS 0–7、未声明 Short GI，接收 A-MPDU 上限 8191 B。测试前后 TX/RX 均为 65 Mbps，RSSI 分别为 -33/-39 dBm。该速率为采样时刻的 PHY 速率，不是实际吞吐量；不能排除测试期间无线干扰或 MAC 层重传。

### 2.2 HTTP 吞吐量

| 项目 | 结果 |
|---|---|
| JPG 文件大小 | 8,582,757 B |
| 重复次数 | 10 |
| 平均耗时 | 25.91 s |
| 平均下载速度（各次算术平均） | 331,770 B/s（2.65 Mbps） |
| 最低/最高速度 | 312,031 / 355,522 B/s |
| 速度变异系数 | 4.27% |
| MJPEG 实时取景 | 252,651 B/s，30 s 测试 |

实时取景受编码和帧率影响，较低的吞吐量不能证明或排除 SD 卡瓶颈。所有 KB/s、MB/s 均采用十进制单位。

### 2.3 TCP 抓包

原始文件 `pentax_jpg.pcap` 包含一次完整 HTTP 下载，连接约 24.85 s，4265 条 TCP 抓包记录。请求路径为 `/v1/photos/100_1206/IMGP6298.JPG`。此前程序化解析得到：

- 双端握手 MSS 1460 B；使用 TCP Timestamp 后典型满载数据段为 1448 B。
- 相机初始通告接收窗口 8688 B，窗口缩放为 0；客户端窗口缩放为 10，传输期间通告窗口约 34–42 KiB。
- 以相邻服务端数据到达间隔超过 5 ms 划分突发组，共 991 组，其中 665 组为 8688 B（67.1%）；组起始间隔中位数 25.75 ms。
- 客户端抓包位置观测到的最大未确认数据量为 8688 B；未发现服务端 TCP 序列范围重叠。
- 数据到达客户端至对应累计 ACK 发出的间隔中位数约 0.179 ms（不是端到端 RTT）。
- 8688 B / 26 ms ≈ 334 KB/s，与此前平均吞吐量接近。

**证据边界：** 8688 B 是接收窗口、典型突发量和客户端观测在途量的共同特征，但相机接收窗口不直接限制其发送方向。尚未证明发送缓冲区大小、真实发送周期或协议栈类型。Managed Mode 抓包及 GRO 可能影响记录大小和时间分布；没有观察到 TCP 重传不等于没有无线重传。上述统计应由本地分析脚本复现。

## 3. 待验证假设

| 假设 | 验证方向 |
|---|---|
| 每连接发送缓冲区、队列或拥塞窗口受限 | 并发连接、MSS 对照、固件函数分析 |
| 网络任务或 HTTP 服务周期性调度 | 突发周期与 ACK 时序、任务与定时器分析 |
| Wi-Fi 模块内部缓冲区、总线或省电机制 | 模块识别、MAC 层抓包、驱动分析 |
| 文件读取或 HTTP 分块机制 | 不同文件、Range 支持、读取/发送调用路径 |

不预设 lwIP、NetX 等协议栈，也不预设 TCP/IP 运行在主处理器上。应区分主处理器实现与独立 Wi-Fi 模块卸载实现。PRIME M II 的图像处理能力不能直接换算为通用 CPU 性能；CPU 架构、主频、RAM、Flash、网络内存池余量均待确认。

## 4. 执行计划

### 补充黑盒实验

1. 建立单连接基线，重复测试并保存原始数据、命令、固件版本、无线环境和文件哈希。
2. 测试两个并发 HTTP 下载，必要时使用不同文件对照；记录每连接速度、总字节数/整体墙钟时间、HTTP 状态及是否实际重叠。若总吞吐量接近翻倍，支持每连接限制；若总量不变，支持共享瓶颈；若串行或拒绝，则检查服务并发能力。均非单独定论。
3. 在客户端受控调整通告 MSS（验证 SYN 实际参数），观察突发大小是否按 MSS 倍数变化。实验结束恢复网络配置。
4. 复测 JPG、DNG（可获得时）、实时取景；检查 Range 是否真正返回 206，避免将完整响应误判为分段下载。
5. 必要时使用独立支持 Monitor Mode 的网卡观察无线帧、重传、聚合及省电行为；记录抓包位置和 offload 状态。

抓包示例：

```bash
sudo tcpdump -i wlp61s0 -nn -s 0 -B 4096 \
  -w captures/pentax_jpg.pcap 'host 192.168.0.1 and tcp port 80'
curl --noproxy '*' -fsS -o /dev/null \
  -w 'HTTP: %{http_code}\nSize: %{size_download}\nTime: %{time_total}\nSpeed: %{speed_download}\n' \
  http://192.168.0.1/v1/photos/100_1206/IMGP6298.JPG
```

抓包与 curl 分终端执行，先创建 captures 目录；照片路径和接口按实际环境调整。

### 固件获取与静态分析

- 从 Ricoh 官方渠道获取与相机型号、版本匹配的固件，记录来源和 SHA-256；原始文件只读保留。
- 调研 pfwtool 及相关社区工具，确认实际支持范围、命令、容器格式、压缩、校验、加载地址和 CPU 指令集。资源提取成功不代表可执行镜像已完整解包，更不代表可安全刷写。
- 在 Ghidra 中定位 `/v1/photos`、`/v1/liveview`、`HTTP/1.1`、`Content-Length` 等字符串及交叉引用，追踪文件读取、HTTP 响应、socket 发送、驱动或模块通信路径。
- 辅助搜索 8688（0x21F0）、1448（0x05A8）、1460（0x05B4）、6 等常量；26 ms 仅为观测值，不应假设对应固定常量。所有匹配需结合控制流、数据流及调用关系验证。
- 识别协议栈、网络任务、内存池、发送队列、分配器及模块接口；记录函数地址、反编译证据和置信度。

### 可修改性与资源评估

- 核实 K-S2 工程模式、RAM 转储、RAM 代码加载及恢复机制是否真实可用；不得直接套用 KP/K-30/K-S1 的命令或地址。
- 确定网络代码所在处理器、内存区域、可用堆/静态池、队列容量、并发连接数和固件空间。
- 若证实 8688 B 为发送缓冲区，可评估 16/32/64 KiB 等配置；64 KiB 相比 8688 B 单连接额外约 55.5 KiB，不含队列和管理开销。若 26 ms 周期不变且能完整发送 64 KiB，理想模型约 2.52 MB/s，并非实测预测保证。
- 优先考虑调整缓冲区及配套队列、优化任务调度或 HTTP 分块；其次考虑独立 HTTP 服务。完整替换协议栈仅在接口、驱动、内存和调度机制明确后评估。

### 补丁验证（需人工批准）

优先离线模拟或经确认的非持久化 RAM 补丁。每次仅改变一个因素，记录原始字节、补丁差异、回退方式及测试结果。复测吞吐量、文件哈希一致性、重传、连接稳定性、内存消耗及拍摄/回放功能。未验证完整备份与可靠恢复路径前，不刷写 Flash；不得自动执行工程模式写入、固件更新或硬件操作。

## 5. 参考资料与社区线索

以下为此前对话中收集的入口，尚未在本次整理中重新核验；具体数值、工具支持和社区成果须以原文及代码为准。

- [PyKS2 API 文档](https://picklerick2005.github.io/PyKS2/) / [协议分析](https://picklerick2005.github.io/PyKS2/PROTOCOL.html)
- [Imaging Resource K-S2 评测](https://www.imaging-resource.com/cameras/pentax-k-s2-review/shooting2/)（历史吞吐量约 340 KB/s 的待核实线索）
- [PentaxForums K-S2 无线评测](https://www.pentaxforums.com/reviews/pentax-k-s2-review/wireless-tethering.html)
- [PHDK](https://github.com/i-am-shodan/PHDK)（K-30 逆向）
- [Pentax-Hack 工程模式](https://www.pentax-hack.info/documents/debug.html)
- [PentaxForums 工程模式文件收集](https://www.pentaxforums.com/forums/6-pentax-dslr-discussion/409494-files-collection-enter-debug-mode.html)
- [Pentax Firmware Decode Tool](https://github.com/twang2218/pentax-firmware-tool)
- [PentaxForums 自定义固件逆向讨论](https://www.pentaxforums.com/forums/6-pentax-dslr-discussion/491998-custom-firmwares-new-reverse-engineering-endeavours-2.html) / [第 5 页](https://www.pentaxforums.com/forums/6-pentax-dslr-discussion/491998-custom-firmwares-new-reverse-engineering-endeavours-5.html)
- [pentax-kp-fw](https://github.com/sinu0/pentax-kp-fw)、[pentax-rom](https://github.com/hcarvalhoalves/pentax-rom)、[pentax-kp-fw-notes](https://github.com/t6n55-bot/pentax-kp-fw-notes/)（KP 解包、模拟、RAM 加载相关待核实线索）
- [K-S1 拆机及恢复讨论](https://www.pentaxforums.com/forums/184-pentax-k-s1-k-s2/490988-has-anyone-disassembled-k-s1.html)（刷机风险线索）

## 6. 仓库组织与交付要求

```text
README.md             项目入口
KS2_RESEARCH.md        本任务描述
.gitignore
scripts/              可复现实验与分析脚本
analysis/             统计结果、图表、逆向笔记
docs/                资料索引、实验日志、阶段结论
firmware/             原始及解包固件（本地，不提交）
captures/             原始抓包（本地，不提交）
dumps/                RAM/Flash 转储（本地，不提交）
patches/              可审查的补丁源码或差异描述
```