# Pentax K-S2 仓库工作指南

- 正式版 Wi-Fi Turbo 的源码、构建、离线验证和使用文档位于 `patches/ks2-wifi-turbo/`。对外发布使用 `main`。`dev` 保留实验、固件调查与阶段性文档。分别维护两个分支，发布时按正式内容清单同步。
- 调查历史时先查[研究归档](README.md)、[RAM Patch 实机记录](analysis/experiments/ks2-v120-ram-patch/README.md)和[合并版验收记录](analysis/experiments/ks2-v120-wifi-turbo-v1.md)。保留实验路径、既有数据与校验记录。10 ms 失败现场保留供诊断。
- `analysis/` 存放实验、结果与分析脚本，`firmware/` 存放静态分析，`patches/` 存放补丁与构建工具。社区参考原件置于本地 `patches/references/`。参考原件、固件镜像、原始转储、抓包和生成卡包遵循现有 Git 忽略规则。
- 先核对 Git 状态，保留已有改动。明确区分静态分析、离线仿真和实机证据。验证启动行为时经过实际启动器，机身操作由机身操作者执行。
