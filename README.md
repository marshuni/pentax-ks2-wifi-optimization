# Pentax K-S2 Wi-Fi Turbo 研究归档

`dev` 保存 K-S2 Wi-Fi 下载优化的实验、工具与历史文档。Wi-Fi Turbo v1.0 的正式发布入口在 `main`。两个分支均可查看当前的[使用指南](patches/ks2-wifi-turbo/README.md)和[机制说明](patches/ks2-wifi-turbo/MECHANISM.md)。

## 实机结果

| 实验 | 记录 |
| --- | --- |
| 合并版 v1.0 | 同一张 DNG 每端口三次。80 端口平均 889.3 KB/s，8080 端口平均 1,108.2 KB/s，六次 SHA-256 一致。 [验收记录](analysis/experiments/ks2-v120-wifi-turbo-v1.md) |
| 80 端口独立实现 | 在单路线实验中观察到 902.3 KB/s 的数据段速率。 [80 端口实验](analysis/experiments/ks2-v120-http-accel/README.md) |
| 8080 端口独立实现 | 在单路线实验中观察到 1,095.9 KB/s 的数据段速率。 [8080 端口实验](analysis/experiments/ks2-v120-http-fast8080/README.md) |
| 发送队列对照 | [8 至 12 KiB](analysis/experiments/ks2-v120-sndbuf-8-vs-12/README.md)、[12 至 16 KiB](analysis/experiments/ks2-v120-sndbuf-12-vs-16/README.md)、[16 KiB 复测](analysis/experiments/ks2-v120-sndbuf-16kib-repro/README.md)、[16 至 32 KiB](analysis/experiments/ks2-v120-sndbuf-16-vs-32/README.md) |
| 发送等待与参数实验 | [低水位 1,024 B](analysis/experiments/ks2-v120-sndbuf-16kib-lowat-1024/README.md)、[最小 RTO 120 ms](analysis/experiments/ks2-v120-sndbuf-16kib-rtomin-120/README.md)、[10 ms 挂起诊断](analysis/experiments/ks2-v120-retry-10/README.md) |

历史单路线数据使用抓包统计的数据段速率，合并版使用客户端报告的整次下载平均速率。

## 历史设计与复核材料

- [研究计划归档](docs/KS2_RESEARCH_PLAN.md)和[固件静态调查](firmware/investigation/KS2_OFFLINE_INVESTIGATION.md)保留早期假设、分析与样本记录。 [K-S2 1.10 JPEG 测试](analysis/experiments/ks2-v110-jpeg/README.md)
- [RAM Patch 基础设施路线](docs/KS2_RAM_PATCH_ROADMAP.md)、[首轮交接归档](docs/KS2_RAM_PATCH_HANDOFF.md)和[实机验证记录](analysis/experiments/ks2-v120-ram-patch/README.md)记录开发时的阶段目标与验收。
- `analysis/tools/` 中的客户端工具可复算本地测试。原始 PCAP、机身转储、参考文件与生成卡包保存在 Git 忽略的本地目录中。归档文档中的本地路径对应原采集环境。
