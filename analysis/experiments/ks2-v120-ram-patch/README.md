# K-S2 1.20 RAM Patch 阶段 1 实机验证记录（空载荷与可写 RAM 读写）

本目录记录 [RAM Patch 基础设施路线](../../../docs/KS2_RAM_PATCH_ROADMAP.md) **阶段 1（执行与回收）** 的首轮实机实验。原始机身转储归档于本目录 `local/`（按 `.gitignore` 不入库），可复核摘要和校验记录纳入 Git。

## 阶段 1 验收状态

| 验证层级 | 状态 | 说明 |
| --- | --- | --- |
| 静态分析 | 已完成 | 已核对参考 `K3STAGE.BIN` 反汇编与 `+0xEA`（`aa d0` → `a6 e7`）跳转目标 `+0x3A` 释放并返回 `r5`；已确认 `0x411FAF90` 位于 392 B 已备份暂存区内、命令槽与启动器之外。 |
| 离线验证 | 已通过 | 通过 [verify_offline.py](../../../patches/ks2-ram-patch/verify_offline.py) 经由真实派生 `STAGE.BIN` 实测 `NOP.BIN`、`RAMRW.BIN`、错误头/校验和、RAM 初值异常、空载荷失败跳过第二项、早退清理、哈希与普通 16 KiB 卡包构建回归。 |
| 实机验证 | 已通过 | 2026-12-11 单次实机运行 `stage1-run-01` 全部验收项通过，详见下方实机结果节。 |

## 构建与离线复核

卡包源码位于 [patches/ks2-ram-patch/](../../../patches/ks2-ram-patch/)，生成产物位于 `patches/ks2-ram-patch/local/artifacts/stage1-smoke/`。

```bash
python3 patches/ks2-ram-patch/build_cards.py
python3 patches/ks2-ram-patch/verify_offline.py
```

本轮产物关键哈希（可由上述命令重现）：

| 产物 | SHA-256 |
| --- | --- |
| `STAGE.BIN`（派生启动器，292 B） | `359310c9c77419c99aa0d4a004164c8ffdbf4ed23d4274f7c49d56f3b6d308fa` |
| `NOP.BIN`（空载荷，76 B） | `d87cb8eda4cb26b50f1d6a1805eddd93ed2f0baaa43a7e5a187c98cdfd6c9ece` |
| `RAMRW.BIN`（RAM 读写载荷，216 B） | `933887859a41141577b9b9fe74ce31cc53207fdedeadff523fb9236a8bb9bf4e` |
| `ks2-v120-ram-patch-stage1.zip` | `4d1d0d4d341ec7da1e1d69063e1c001ea9020790b077cd09a8868d36d812ff60` |

## 首轮单次上机操作步骤

1. **制卡**：准备一张专用 SD 卡（根目录清空），将 `patches/ks2-ram-patch/local/artifacts/stage1-smoke/ks2-v120-ram-patch-stage1.zip` 解压到 SD 卡根目录，确认根目录存在 `DEVELOP.MOD`、`00077860.551`、`script/startup.ttl` 与 `script/KS2RP01/` 下的 `STAGE.BIN`、`REG.TXT`、`NOP.BIN`、`RAMRW.BIN`。
   ```bash
   card=patches/ks2-ram-patch/local/artifacts/stage1-smoke/ks2-v120-ram-patch-stage1.zip
   sd='/media/你的用户名/SD卡卷名'
   cmp "$sd/script/startup.ttl" <(unzip -p "$card" script/startup.ttl)
   cmp "$sd/script/KS2RP01/STAGE.BIN" <(unzip -p "$card" script/KS2RP01/STAGE.BIN)
   ```
2. **确认前置条件**：确认机身固件为 **K-S2 1.20**，**Wi-Fi 保持关闭**，不需要连接电脑或手机。
3. **单次冷启动**：插入测试 SD 卡后开机，静候约 10～15 秒（脚本开机自动运行，无需任何按键操作），观察机身是否保持正常响应。
4. **关机取卡并归档**：正常关机后取出 SD 卡，将卡上 `script/KS2RP01/` 目录中生成的全部文件复制到 `analysis/experiments/ks2-v120-ram-patch/local/stage1-run-01/` 供复核。
5. **异常/挂起处理**：若开机后出现黑屏无响应或死机，立即断电（必要时取电池）并移除测试卡，换回普通卡冷启动即可恢复机身 RAM 默认状态。**切勿重复试跑同一张导致挂起的卡包**，先将卡上最后落盘的文件复制到 `local/` 供定位故障区间。

## 实机验收标准

以下全部满足才判定阶段 1 实机通过：

1. `RESULT.TXT` 精确匹配：
   ```text
   KS2RP01 STATUS=0 NOP_RC=1261588481 RW_RC=1261588482 RAM_INIT=324478056 RAM_POST=610800471 CLEANUP=1 COUNT_AFTER=243
   ```
2. 过程凭证齐备且一致：
   - `ENTERED.TXT`：`KS2RP01 TTL entered`
   - `NOPPRE.TXT` 与 `NOPRET.TXT`：`RC=1261588481`（`0x4B325001`）
   - `RWPRE.TXT` 与 `RWRET.TXT`：`INIT_READ=324478056`（`0x13572468`）、`RC=1261588482`（`0x4B325002`）、`POST_READ=610800471`（`0x24681357`）
   - `CTRLCLR.BIN`（命令表计数 `243`）与 `CLRSPAN.BIN`（392 B，与 `BACKUP.BIN` 逐字节一致）
3. 机身在测试完成后可正常操作并正常关机。

## 实机结果（`stage1-run-01` — 已通过）

原始机身文件归档于 `local/stage1-run-01/`。本次实机运行过程顺利，机身保持正常响应并正常关机，全部验收项均通过：

- `RESULT.TXT`：
  ```text
  KS2RP01 STATUS=0 NOP_RC=1261588481 RW_RC=1261588482 RAM_INIT=324478056 RAM_POST=610800471 CLEANUP=1 COUNT_AFTER=243
  ```
- **过程文本凭证**：
  - `ENTERED.TXT`：`KS2RP01 TTL entered`
  - `NOPPRE.TXT`：`KS2RP01 STAGE=NOP_PRE CMD=KS2_RP01 PAYLOAD=NOP.BIN`
  - `NOPRET.TXT`：`KS2RP01 STAGE=NOP_RET RC=1261588481`（`0x4B325001`，证实派生 `STAGE.BIN` 原样返回标量而非折叠为 `236`）
  - `RWPRE.TXT`：`KS2RP01 STAGE=RW_PRE ADDR=1092595600 INIT_READ=324478056`（`0x13572468`）
  - `RWRET.TXT`：`KS2RP01 STAGE=RW_RET RC=1261588482 POST_READ=610800471`（`0x4B325002` 与 `0x24681357`）
- **二进制转储核验**：
  - `FWCHK.BIN`：`0xE5925580`、`0xE282E000`、`0xE5845058`；`SWICHK.BIN`：`0xEF00000D`（确认 K-S2 1.20）
  - `STAGECHK.BIN`（292 B）：与构建产物 `STAGE.BIN` 逐字节一致（SHA-256 `359310c9c77419c99aa0d4a004164c8ffdbf4ed23d4274f7c49d56f3b6d308fa`）
  - `PTRCHK.BIN`：`0x411FAE61`（Thumb 启动器入口一致）
  - `RAMINIT.BIN`：`0x13572468`；`RAMPOST.BIN`：`0x24681357`
  - `CTRL.BIN`：表基址 `0x411F8C00`，注册后计数 `244`；`CTRLCLR.BIN`：清理后计数 `243`
  - `BACKUP.BIN`（392 B，SHA-256 `6a055392107e69c404413e111eb9ac30dca81bc826629d6834266edbfaa950e8`）与 `CLRSPAN.BIN` 逐字节一致；`CURSPAN.BIN`（SHA-256 `bb89dc189636ad3f17e85d1041e9d62bcafb128165298147a4e6cbb62e043a55`）相对备份有 27 个字差异，证实恢复流程实际回写并完整还原了 392 B 暂存区。
- **额外观察**：`BACKUP.BIN` 的 `+0x034..+0x154` 与 `+0x164` 存在带少量位翻转的残留字（DRAM 短时断电保持效应），不影响本次验证有效性——脚本在执行 `RAMRW.BIN` 前先将 `0x411FAF90` 覆写为 `0x13572468` 并独立读回确认，载荷再将其改写为 `0x24681357` 并由 TTL 独立读回，验证闭环严密。

## 状态码速查（若非 0）

| `STATUS` | 对应阶段 |
| --- | --- |
| `10` / `11` | 固件 1.20 指纹 / 缓存维护 SWI 检查未通过 |
| `20` / `21` | 命令表状态（非 243）/ 392 B 暂存区备份失败 |
| `30` / `31` / `32` | 临时命令注册 / `STAGE.BIN` 装载校验 / 入口指针写入校验失败 |
| `40` | 空载荷 `NOP.BIN` 返回值异常（已跳过第二项并尝试清理） |
| `50` / `51` | `0x411FAF90` 初值写入读回 / `RAMRW.BIN` 返回值或读回异常 |
| `77` | 清理阶段（撤销命令或恢复 392 B 暂存区）失败 |
| `1xx` | 对应阶段发生文件/转储 I/O 失败 |

## 阶段 2：通用构建与分阶段诊断框架（离线已通过）

已将短生命周期卡包构建流程提取至 [ks2_patch_lib.py](../../../patches/ks2-ram-patch/ks2_patch_lib.py)，通过声明式配置 [stage2_diag.json](../../../patches/ks2-ram-patch/specs/stage2_diag.json) 与 [build_cards.py](../../../patches/ks2-ram-patch/build_cards.py) 生成固定时间戳、按序归档的可重现卡包与结构化 `build-manifest.json`（记录固件适配、启动器/载荷 ISA、返回协议、分配归属与清理契约）。

```bash
python3 patches/ks2-ram-patch/build_cards.py --spec patches/ks2-ram-patch/specs/stage2_diag.json
python3 patches/ks2-ram-patch/verify_offline.py
```

- **分阶段机身诊断**：生成的 `startup.ttl` 在每个关键节点（`BOOT` → `FW_OK` → `SWI_OK` → `CTRL_OK` → `BACKUP_OK` → `REG_OK` → `STAGE_OK` → `PTR_OK` → `STEP_<i>_PRE` → `STEP_<i>_RET` → `CLEANUP_START` → `CMD_REVOKED` → `SPAN_RESTORED` → `DONE`）即时落盘并关闭 `PHASE.TXT`，结合每步 `S<i>PRE.TXT`/`S<i>RET.TXT` 与最终 `RESULT.TXT`，挂起或早退时均可定位到最后确认阶段。
- **离线放行结果**：[verify_offline.py](../../../patches/ks2-ram-patch/verify_offline.py) 已验证两次独立构建产物与 `SHA256SUMS` 逐字节一致（`ks2-v120-ram-patch-stage2-diag.zip` SHA-256 `3aea192465608a2cbbe7f3658e30f6c845a0ff9449ec14d1833c914b2e5d72fc`），并覆盖版本指纹不符、缓存 SWI 不符、载荷校验失败、入口指针验读失败、RAM 初值异常与调用后读回失败等全部异常路径。
- **同步完成的常驻载荷审计**：见 [KS2_RESIDENT_HOOK_AUDIT.md](../../../firmware/investigation/KS2_RESIDENT_HOOK_AUDIT.md) 与 [KS2_HTTP_OPTIMIZATION_OPTIONS.md](../../../firmware/investigation/KS2_HTTP_OPTIMIZATION_OPTIONS.md)。

## 阶段 3：生命周期与早退恢复验证矩阵（实机已通过）

基于通用构建框架新增两组隔离的阶段 3 实机验证卡包：

| 卡包配置 | 验证目标 | 构建产物 SHA-256 | 离线放行 | 实机验证 |
| --- | --- | --- | --- | --- |
| [stage3_lifecycle.json](../../../patches/ks2-ram-patch/specs/stage3_lifecycle.json) | 单次开机连续完成 **2 轮**完整“注册 → 装载 → 执行 `NOP` + `RAMRW` → 撤销 → 恢复 392 B 暂存区”闭环（累计 4 次 16 KiB 分配与释放） | `ks2-v120-ram-patch-stage3-lifecycle.zip`：`5bfc3149c9683119101253c165b185d4487abe1f8fc762681d153767a3faf50f` | 通过（`CYCLES=2`，`alloc == free == 4`） | **已通过**（`stage3-lifecycle-01`） |
| [stage3_early_exit.json](../../../patches/ks2-ram-patch/specs/stage3_early_exit.json) | 故意触发第 1 步返回值不匹配（`0x4B325001 != 0x4B3250FF`），验证实机跳过第 2 步并完整撤销命令（`243`）与还原 392 B 暂存区 | `ks2-v120-ram-patch-stage3-early-exit.zip`：`254c7611af554050fa5a9ab15f281f5bf8448784546ce26f2dcdb0beed4f00f0` | 通过（`STATUS=40`，`CLEANUP=1`，`S2_RC=-1`） | **已通过**（`stage3-early-exit-01`） |

### 阶段 3 实机结果摘要

原始机身转储已归档于 `local/stage3-lifecycle-01/` 与 `local/stage3-early-exit-01/`，两次冷启动均正常响应并正常关机：

- **`stage3-lifecycle-01`（`KS2RP03`，通过）**：
  - `RESULT.TXT`：`KS2RP03 STATUS=0 PHASE=DONE CLEANUP=1 COUNT_AFTER=243 CYCLES=2 S1_RC=1261588481 S2_RC=1261588482 S2_INIT=324478056 S2_POST=610800471`
  - `PHASE.TXT`：`KS2RP03 PHASE=DONE STATUS=0 ARMED=0 CLEANUP=1`
  - `CTRLCLR.BIN`：命令表 `0x411F8C00`，计数恢复为 `243`；`CLRSPAN.BIN` 与 `BACKUP.BIN`（392 B，SHA-256 `0712504c600d4d96...`）逐字节一致，且 `CURSPAN.BIN != BACKUP.BIN`。
- **`stage3-early-exit-01`（`KS2RP04`，通过）**：
  - `RESULT.TXT`：`KS2RP04 STATUS=40 PHASE=SPAN_RESTORED CLEANUP=1 COUNT_AFTER=243 S1_RC=1261588481 S2_RC=-1 S2_INIT=-1 S2_POST=-1`
  - `PHASE.TXT`：`KS2RP04 PHASE=SPAN_RESTORED STATUS=40 ARMED=0 CLEANUP=1`
  - 目录中未产生 `S2PRE.TXT`/`S2RET.TXT`（证实第 2 步已跳过）；`CTRLCLR.BIN` 计数恢复为 `243`，`CLRSPAN.BIN` 与 `BACKUP.BIN`（392 B，SHA-256 `f09dbc0fc2a9343b...`）逐字节一致。

重建与离线核验命令：

```bash
python3 patches/ks2-ram-patch/build_cards.py --spec patches/ks2-ram-patch/specs/stage3_lifecycle.json
python3 patches/ks2-ram-patch/build_cards.py --spec patches/ks2-ram-patch/specs/stage3_early_exit.json
python3 patches/ks2-ram-patch/verify_offline.py
```
