# Pentax K-S2 Wi-Fi 下载优化研究与 RAM Patch 正式版

本项目面向 **Pentax K-S2（固件 1.20）**，通过固件逆向、抓包诊断与零只读页写入的 RAM Patch，将机身 Wi-Fi DNG 原图下载速率从原厂 8 KiB 的 **~328 KB/s** 提升至原生 80 端口 **~902 KB/s**（**2.75x**）以及独立 8080 端口 **~1.09 MB/s**（**>3.3x**）。

## 正式版发布入口（推荐）

- **[K-S2 1.20 Wi-Fi Turbo v1.0（双路线合一正式版）](patches/ks2-wifi-turbo/README.md)**：单张 SD 卡同时启用 **原生 80 端口加速 + 独立 8080 端口高速下载服务**，支持零闪灯静默待机与单次开机内多次 Wi-Fi 开关循环，全程零 Flash / 只读页写入。

## 仓库目录

| 目录 | 内容 |
| --- | --- |
| [patches/ks2-wifi-turbo/](patches/ks2-wifi-turbo/) | **正式版双路线合一 RAM Patch（v1.0）**：统一源码、构建器、离线仿真与使用手册 |
| [patches/ks2-http-accel/](patches/ks2-http-accel/) | 路线 1 独立实验：原生 80 端口常驻动态阻塞加速（实机 `902.3 KB/s`） |
| [patches/ks2-http-fast8080/](patches/ks2-http-fast8080/) | 路线 2 独立实验：独立 8080 端口轻量高速下载服务（实机 `1,095.9 KB/s`） |
| [patches/ks2-ram-patch/](patches/ks2-ram-patch/) | K-S2 1.20 通用 RAM Patch 启动器库、阶段 1–3 验证工具与离线 ARMv7 仿真器 |
| [patches/ks2-sndbuf/](patches/ks2-sndbuf/) | 早期纯 TTL 发送队列 / `rtoMin` 调优工具与实机手册 |
| [analysis/](analysis/) | 测速与抓包分析工具，以及各阶段实机实验归档 |
| [firmware/](firmware/) | 解包脚本、Ghidra 工具与固件静态分析文档 |
| [docs/](docs/) | 研究路线、RAM Patch 基础设施路线与阶段交接记录 |

原始 PCAP、机身诊断文件、固件镜像、参考触发文件（`patches/references/`）及生成卡包均置于本地忽略目录，不纳入 Git。

## 关键实机里程碑

- [路线 2：8080 端口高速服务实机记录](analysis/experiments/ks2-v120-http-fast8080/README.md)（`21.57 MB` DNG 耗时 `19.81 s`，数据段 **`1,095.9 KB/s`**，剔除空口 RTO 净速 `1.34 MB/s`）
- [路线 1：原生 80 端口常驻加速实机记录](analysis/experiments/ks2-v120-http-accel/README.md)（`21.57 MB` DNG 耗时 `23.98 s`，数据段 **`902.3 KB/s`**，相对 16 KiB 基线 `+52.2%`）
- [16 KiB 发送队列基线](analysis/experiments/ks2-v120-sndbuf-16kib-repro/README.md)（`36.53 s`，`592.4 KB/s`） · [8 vs 12 KiB 历史测试](analysis/experiments/ks2-v120-sndbuf-8-vs-12/README.md)（`327.9 -> 523.5 KB/s`）
- [HTTP 发送等待与固件调查](firmware/investigation/KS2_SEND_WAIT.md) · [RAM Patch 基础设施路线](docs/KS2_RAM_PATCH_ROADMAP.md)
