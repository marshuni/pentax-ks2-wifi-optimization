# Pentax K-S2 Wi-Fi 下载研究

在 K-S2 1.20 上将 HTTP 发送队列从 8 KiB 调到 12 KiB 后，同一个 DNG 的五次下载中位数从 327.9 KB/s 增至 523.5 KB/s（+59.7%），文件 SHA-256 一致。下一批用 12／16 KiB 两组实机测速和抓包判断扩容余量，以及约 26 ms 的突发节奏是否在 1.20 上复现。 [历史 DNG 测试](analysis/experiments/ks2-v120-sndbuf-8-vs-12/README.md) · [双组实验指令](analysis/experiments/ks2-v120-sndbuf-12-vs-16/README.md)

| 目录 | 内容 |
| --- | --- |
| [analysis/](analysis/) | 测速与抓包分析工具、历史数据、新实验和结果校验清单 |
| [firmware/](firmware/) | 解包脚本、Ghidra 工具、静态分析和复现指令 |
| [patches/ks2-sndbuf/](patches/ks2-sndbuf/) | TTL 模板、卡包构建器与 K-S2 1.20 实机手册 |

原始 PCAP、机身诊断文件、固件、Ghidra 工程和生成卡包放在对应的 `local/` 目录，由 Git 忽略。构建卡包时使用本机持有的参考触发文件。 [补丁构建与机身操作](patches/ks2-sndbuf/docs/KS2_RAM_SNDBUF_RUNBOOK.md)

此前的 1.10 JPEG 抓包支持约 26 ms 的突发间隔统计。1.20 的历史 8／12 KiB 测速没有对应抓包。两项资料分开归档。 [1.10 JPEG 归档](analysis/experiments/ks2-v110-jpeg/README.md) · [固件调查](firmware/investigation/KS2_OFFLINE_INVESTIGATION.md) · [研究路线](docs/KS2_RESEARCH_PLAN.md)

1.20 的 12／16 KiB 抓包与固件分析把下一层瓶颈指向 HTTP 控制任务的轮询延时，待实机拆分 HTTP、TCP ACK 和 SDIO 等待。 [HTTP 发送等待与固件证据](firmware/investigation/KS2_SEND_WAIT.md)

下一轮可先用 16 KiB 诊断包记录下载时的 HTTP 状态，再用普通 32 KiB 包验证更大的发送队列。 [机身操作、测速和抓包](analysis/experiments/ks2-v120-sndbuf-16-vs-32/README.md)
