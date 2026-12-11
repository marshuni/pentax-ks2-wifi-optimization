# Pentax K-S2 仓库工作指南

## 当前工作

- RAM Patch 基础设施是当前主题。接手先读 [首轮交接](docs/KS2_RAM_PATCH_HANDOFF.md)、[基础设施路线](docs/KS2_RAM_PATCH_ROADMAP.md) 和 [10 ms 失败记录](analysis/experiments/ks2-v120-retry-10/README.md)。
- 性能优化暂缓。`analysis/experiments/ks2-v120-sndbuf-16kib-repro/` 为原位归档，保留既有数据、路径和引用。RAM Patch 后续实验使用 `analysis/experiments/ks2-v120-ram-patch/`。

## 目录与验证

- `analysis/` 存放实验、结果和分析脚本，`firmware/` 存放固件和 Ghidra 分析，`patches/` 存放补丁源码、构建工具和操作说明。使用主机本地的 `patches/references/` 作为外部参考输入。保留原件并记录校验值，按现有 Git 忽略规则存放原始转储、抓包和生成卡包。
- 先核对 Git 状态并保留已有改动。明确区分静态分析、离线验证和实机证据。地址、指令集、区域权限和返回协议以对应固件及实际装载链为准。验证启动器行为时须经过启动器本身。
- 首轮只测空载荷和已知可写 RAM。验证临时命令回收及暂存区恢复后再扩大范围。实机操作由机身操作者执行。保留失败现场，避免重复使用已导致挂起的卡包。
