# Pentax K-S2 1.20 Wi-Fi Turbo 正式版（v1.0，双路线合一）

本目录提供面向 **Pentax K-S2 固件 1.20** 日常使用与发布的 **非持久化 RAM Patch 正式版**。单张 SD 卡即可**同时启用两条已实机验证的 Wi-Fi 提速路线**，全程**零 Flash 写入、零固件只读代码页写入**，断电即恢复原厂状态。

## 核心特性

1. **双路线并行，零冲突**：
   - **路线 1 — 原生 80 端口常驻加速（兼容官方 Image Sync / 第三方客户端）**：
     - 自动将 80 端口监听 Socket 调优为 `SO_SNDBUF = 16 KiB`、`SO_SNDLOWAT = 2048 B`、`rtoMin = 120 ms`。
     - 通过 Treck 原生回调（`TM_CB_ACCEPT` -> 子连接 `SEND_READY | SEND_COMPL`）监测会话剩余字节数（`sess + 0x4EFC`），在传输大块照片（`> 16 KiB`）时动态切换内核阻塞 `send()` 跳过 25-tick 轮询，尾块（`<= 16 KiB`）或空闲时自动恢复 `O_NONBLOCK` 保障 Keep-Alive 安全。
   - **路线 2 — 独立 8080 端口轻量高速下载服务（适合脚本/浏览器/批量导图）**：
     - Wi-Fi 开启后自动申请 **128 KiB** 顺序 SD 读缓冲并监听 `0.0.0.0:8080`（`SO_SNDBUF = 12 KiB` 握手取整 9 MSS、`SO_SNDLOWAT = 2048 B`、`rtoMin = 120 ms`），子连接采用阻塞 `send()` + 12 KiB 分片发送。
     - 支持原厂兼容路径 `GET /v1/photos/<目录>/<文件名>`（自动兼容 `?size=full`）、`GET /DCIM/<目录>/<文件名>`、`GET /<目录>/<文件名>`，拒绝 `..` 路径穿越；另提供 `GET /` 与 `GET /status` 返回实时 JSON 状态与计数。
     - 对空闲/异常半开连接设有 5 秒 `recv` 超时保护，防止阻塞 8080 服务。
2. **面向日常拍摄的生命周期设计**：
   - **开机自检与自动清理**：开机约 0.3 秒内校验 K-S2 1.20 固件指纹、缓存 SWI 指令与命令表状态（非 1.20 固件自动安全中止，不触发任何修改）；完成后自动删除临时 `.BIN` 校验文件，仅保留单行状态文件 `script/KS2WIFI/STATUS.TXT`。
   - **零闪灯静默待机**：进入 ARM 后台任务后立即撤销临时命令（`244 -> 243`）；Wi-Fi 关闭期间以 `dly_tsk(50)` 静默休眠，**零 SD 卡读写、不闪烁读写灯**，不影响正常拍摄与菜单操作。
   - **支持单次开机内无限次 Wi-Fi 开关循环**：每次开启 Wi-Fi 自动重新挂载 80 端口加速并拉起 8080 服务；每次关闭 Wi-Fi 立即关闭 8080 监听并归还 128 KiB DRAM 缓冲给连拍缓存。

## 性能参考（单路线实机实测基线）

以下数据来自本仓库 K-S2 1.20 同张 `21.57 MB` DNG 实机测速与抓包归档（合集正式版已完成全指令级离线双循环仿真，待首轮实机验收后补充合集实测记录）：

| 方案 | 21.57 MB DNG 耗时 | 平均 / 数据段速率 | 相对原厂 8 KiB | 证据来源 |
| --- | ---: | ---: | ---: | --- |
| 原厂 8 KiB（80 端口） | ~65.8 s | ~328 KB/s | 1.0x | [8 vs 12 KiB 归档](../../analysis/experiments/ks2-v120-sndbuf-8-vs-12/README.md) |
| 纯 TTL 16 KiB（80 端口） | 36.53 s | 590.5 / 592.4 KB/s | ~1.8x | [16 KiB 基线](../../analysis/experiments/ks2-v120-sndbuf-16kib-repro/README.md) |
| **路线 1：80 端口动态阻塞** | **23.98 s** | **899.5 / 902.3 KB/s** | **~2.75x** | [track1-02 实机记录](../../analysis/experiments/ks2-v120-http-accel/README.md) |
| **路线 2：8080 端口高速服务** | **19.81 s** | **1,088.8 / 1,095.9 KB/s** | **~3.3x+** | [fast8080-02 实机记录](../../analysis/experiments/ks2-v120-http-fast8080/README.md) |

## 构建与离线验证

本地须持有 K-S2 触发参考文件于 `patches/references/`（`DEVELOP.MOD`、`00077860.551`、`script/KS2R68/K3STAGE.BIN`），以及 `clang-18`、`llvm-mc-18`、`llvm-objcopy-18`、`llvm-objdump-18` 与 `python3`。

```bash
# 1. 编译 WIFITURB.BIN（零重定位 ARMv7-A）并生成可复现正式版卡包
python3 patches/ks2-wifi-turbo/build_release.py

# 2. 运行端到端离线 ARMv7/Thumb-2 仿真（覆盖双路线协同、双次 Wi-Fi 开关循环、错误固件中止等）
python3 patches/ks2-wifi-turbo/verify_offline.py
```

构建产物输出至 `patches/ks2-wifi-turbo/local/release/`（由 Git 忽略）：

- `ks2-v120-wifi-turbo-v1.0.zip`：**正式版双路线卡包**（含 `DEVELOP.MOD`、`00077860.551`、`script/startup.ttl` 与 `script/KS2WIFI/{STAGE.BIN,REG.TXT,WIFITURB.BIN}`）。
- `ks2-v120-wifi-turbo-v1.0-script-off.zip`：**关闭工程脚本恢复包**（将机身 `SCRIPT_EN_MODE` 设为 `DIS`）。
- `build-manifest.json` 与 `SHA256SUMS`：构建参数与校验值清单。

## 机身安装与日常使用

1. **制卡**：将 `ks2-v120-wifi-turbo-v1.0.zip` 解压至 SD 卡根目录（可与日常拍摄的 `DCIM/` 共存；首次验收建议先用专用测试卡验证一次）。
2. **开机与日常拍摄**：插卡正常开机即可拍摄，Wi-Fi 关闭期间无任何额外 SD 卡写入或闪灯。
3. **开启 Wi-Fi 传图**：
   - **原生路线（80 端口）**：直接打开 Pentax Image Sync 或任何原厂协议客户端，自动享受 ~900 KB/s 加速。
   - **高速路线（8080 端口）**：连接相机 Wi-Fi 后，可在浏览器或命令行访问：
     - 状态自检：`http://192.168.0.1:8080/status`（返回 JSON，可确认 `p80_armed`、Wi-Fi 周期数与已传输文件数）
     - 下载原图：`http://192.168.0.1:8080/v1/photos/<目录>/<文件名>`（例如 `http://192.168.0.1:8080/v1/photos/100_1206/IMGP9496.DNG`）
   - **一键双路线测速脚本**：连接相机 Wi-Fi 后，直接运行以下命令即可自动选取最新 RAW/照片，依次对 80 端口与 8080 端口各测速 3 次并核对双路线 SHA-256：
     ```bash
     python3 patches/ks2-wifi-turbo/test_dual_speed.py
     # 如需指定文件或保存 JSON 报告：
     python3 patches/ks2-wifi-turbo/test_dual_speed.py --photo 100_1206/IMGP9496.DNG --output result.json
     ```
4. **退出与恢复**：
   - **临时停用**：拔出带脚本的 SD 卡（或删除卡上 `script/startup.ttl`）后冷启动即恢复原厂行为。
   - **关闭机身脚本开关**：将 `ks2-v120-wifi-turbo-v1.0-script-off.zip` 解压到卡根目录，插卡开机一次再关机取卡即可。
   - **异常排错**：查看卡上 `script/KS2WIFI/STATUS.TXT`。正常加载为 `KS2WIFI STATUS=ACTIVE FW=1.20 ROUTES=80+8080`；若出现 `STATUS=ERR`，按错误码核对固件版本是否为 K-S2 1.20。若实机出现无响应，请断电取卡并保留 `STATUS.TXT`，换普通卡冷启动恢复。

## 验证状态说明

- **静态分析与离线验证（已通过）**：`wifi_turbo.c` 编译产物 `WIFITURB.BIN`（5,904 B 代码 + 64 B `K2S3` 头 = 5,968 B，零 `R_ARM_*` 重定位）经真实未修改参考 `K3STAGE.BIN` 与 `startup.ttl` 在 `verify_offline.py` 中全量通过双次 Wi-Fi 开关循环、80/8080 双路线互不干扰、150 KiB 多块流式下载、404/路径穿越/5 秒空闲超时保护、零 DRAM 泄漏及非 1.20 固件中止测试。
- **实机验证（待首次实机验收）**：两条路线各自已在 K-S2 1.20 实机稳定跑通（`track1-02` 902 KB/s 与 `fast8080-02` 1.09 MB/s）；合并后的 v1.0 正式版请先在专用测试卡上完成一次开机 -> 开 Wi-Fi 测 80 + 8080 -> 关 Wi-Fi -> 再开 Wi-Fi 的实机验收后再用于主力拍摄卡。
