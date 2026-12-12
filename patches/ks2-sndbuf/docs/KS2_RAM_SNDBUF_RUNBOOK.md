# K-S2 1.20 发送上限 RAM 补丁历史操作记录

以下为早期发送队列实验的原制卡和采样流程。Wi-Fi Turbo v1.0 的日用卡与一次性脚本模式卡按 [正式使用指南](../../ks2-wifi-turbo/README.md)制作。

## 从滤镜脚本复用的部分

本地 `patches/ks2-sndbuf/local/references/pentax-ks2-filter-script/` 提供 K-S2 的 `00077860.551` 和 `DEVELOP.MOD`。滤镜脚本使用 TTL 文件操作和相机内置的诊断命令，另外还有临时注册命令、装入机器码和更改滤镜的步骤。发送实验复用启动文件和读回方式，构建只需要两个触发文件。

本地 1.20 的 `SYS_reg` 处理器 `0x406145c0` 有固件自带的 32 位数据写入分支。补丁用这个工程诊断入口，仅在 HTTP 服务处于空闲监听状态时调整发送上限，并保留 2,048 B 低水位。新连接从监听对象继承上限，再按握手得到的有效 MSS 取整。有效 MSS 为 1,448 B 时，原版、12 KiB 和 16 KiB 分别对应 8,688、13,032 和 17,376 B。 [静态数据流](../../../firmware/investigation/KS2_TCP_SEND_QUEUE.md)

脚本首先核对 1.20 的三条 ARM 指令，再用 `0x40d0b7e4` 处的 HTTP 服务状态和 `0x40dba484` 处的描述符表定位活跃监听对象。它检查对象必须落在 48 KiB 网络池内，确认 IPv4 TCP/80、监听标志、描述符、空会话和队列原值。写入前重新解析一次对象，确认监听对象、描述符和 socket 都未变。将监听 socket `+0x58` 从 8,192 改为当档目标值，再独立读回。只有随后建立的连接继承新值。调试命令本身不持有 socket 锁，所以操作时需要保持相机 Wi-Fi 已开启且没有客户端连接，并在脚本结束前保持 Wi-Fi 开关状态不变。

## SD 卡操作

用专用 SD 卡，每次只解压一种包的**内容**到卡根目录。卡包位于 `patches/ks2-sndbuf/local/artifacts/12kib/` 和 `16kib/`，以目录区分档位。换档前先关机，再更换卡上的脚本并冷启动。

| 文件 | 用途 |
| --- | --- |
| `ks2-v120-sndbuf-probe.zip` | 先运行。只读相机 RAM，诊断文件写到 SD 卡 |
| `ks2-v120-sndbuf-apply.zip` | 同一机身探测成功后使用。对通过校验的监听对象进行一次 RAM 写入 |
| `ks2-v120-sndbuf-script-off.zip` | 恢复原本关闭的脚本模式。若机身测试前已经启用脚本模式，移除测试脚本即可 |

1. **启用脚本。** 如果相机已经启用该参考包的脚本模式，直接关上卡门正常开机。否则先按参考包的方式触发它提供的 `SCRIPT_EN_MODE EN`。公开 K-S2 工程入口的尝试顺序为关机插卡、卡门保持打开、按住 MENU 开机。它是社区先例，用户参考包的模式命令与普通的工程菜单触发不同。完成触发后关机、关闭卡门，正常启动，让 `script/startup.ttl` 运行。脚本模式开关本身可能保存为机身设置。 [K-S2 社区入口](https://www.pentaxforums.com/forums/184-pentax-k-s1-k-s2/387209-ks2-debug-mode.html)
2. **验证探测。** 正常启动后尽早打开相机 Wi-Fi。在脚本读回前保持电脑、手机及 Image Sync 未连接，关闭这些设备对相机 SSID 的自动连接。脚本最多轮询 60 次，约 90 秒外加 SD I/O。关机后查看卡上的 `script/KS2TCP/RESULT.TXT`。预期包含 `MODE=0 STATUS=0 OLD=8192 READ=8192 WRITE_TRIED=0`。若有 `ENTERED.TXT` 而无结果文件，说明脚本已写出启动标记，需要检查执行或 SD 文件操作。
3. **应用并测量。** 探测通过后，用当档 apply 包冷启动，重复打开 Wi-Fi 和等待流程。若已有相机开机期间读取 SD 报告的办法，核对报告再上客户端。若只能关机拆卡，可先做一次只验证写入的冷启动。正式采集时重新用同档包冷启动，等待两分钟后再连电脑，采集结束关机并保存当次报告。成功报告须包含 `MODE=1 STATUS=0 OLD=8192 WRITE_TRIED=1 WRITE_RC=0`，12 KiB 要求 `READ=12288`，16 KiB 要求 `READ=16384`。以报告确认当次数据有效。
4. **回退。** 正常关机，拔出测试卡，拿掉补丁脚本后重新开机。重新执行 probe 应读回 8,192 B。若测试前脚本模式为关闭且已确认本轮开启了它，用 script-off 包的同一路径恢复原设置。测试时如果失去响应或报告写入结果不明，先停止本轮，重启并用 probe 检查原值，再决定后续操作。

报告字段中，`WRITE_TRIED=1` 只表示发出了写入命令，`STATUS=0` 加预期读回值才表示对应模式验证成功。除了应用成功外，其余状态应保留报告并回退到 probe。

| 状态 | 含义 |
| --- | --- |
| 10 / 20 | 镜像指令核对失败 / 等待 HTTP 监听超时 |
| 30 / 31 | 监听状态或指针异常 / 服务端口、描述符或空会话检查失败 |
| 40 / 41 | Treck 描述符表解析失败 / TCP socket 状态核对失败 |
| 50 / 53 | 队列原值或低水位不满足条件 / 写入前二次检查发现身份或值变化 |
| 60 / 61 | 发出写入后中止 / 读回对象、命令返回值或结果不满足验收 |
| 100 以上 | 相应阶段的 SD 文件操作失败。结合 `WRITE_TRIED` 判断是否已经发出写入 |

## 下载测量

当前对照按 12 KiB、16 KiB 各采一组。两组结束后按上文回退机身设置。 [测速、抓包与分析指令](../../../analysis/experiments/ks2-v120-sndbuf-12-vs-16/README.md)

## 构建和已验证范围

2026-12-11 的首次实机探测记录位于本地 `patches/ks2-sndbuf/local/legacy-cards/ks2-v120-sndbuf-probe/script/KS2TCP/`。脚本写出了 `ENTERED.TXT` 并报告 `MODE=0 STATUS=41 FD=1 OLD=-1 READ=-1 WRITE_TRIED=0`。这确认了 TTL 启动、镜像指令核对、HTTP 服务状态和描述符查找均已通过，执行在读取发送上限前退出。

末次 `CHECK.BIN` 的两个小端字为 `0x000620a3` 和 `0x50000000`。第一个字满足监听标志检查，第二个字的网络字节序端口仍为 80。旧版脚本把上层 HTTP 地址结构的前缀也用于比较 TCP 内部绑定地址，导致实机提前退出。重建的包只比较绑定地址中的端口字段，仍使用独立的 IPv4/TCP、监听状态、描述符、空队列和低水位检查。两种卡包已用这一实机快照和错误端口、错误协议族等离线样本复核。先重新运行新版 probe，实机达到 `STATUS=0 OLD=8192 READ=8192` 后再进入 apply。

新版 probe 的实机复测通过，报告为 `MODE=0 STATUS=0 FD=1 OLD=8192 READ=8192 WRITE_TRIED=0 WRITE_RC=-1`，`CHECK.BIN` 的三个小端字为 `0`、`0x2000`、`0x800`，分别对应空发送队列、8 KiB 上限和 2 KiB 低水位。可以先采原版基线，再进入 apply。

```bash
python3 patches/ks2-sndbuf/build_cards.py --size-kib 12
python3 patches/ks2-sndbuf/build_cards.py --size-kib 16
python3 patches/ks2-sndbuf/build_cards.py --size-kib 24
python3 patches/ks2-sndbuf/build_cards.py --size-kib 32
python3 patches/ks2-sndbuf/build_cards.py --size-kib 16 --sample-http
```

[构建脚本](../build_cards.py) 验证 1.20 的机型文件和参考 `DEVELOP.MOD` 哈希，再从 [TTL 模板](../startup.ttl) 生成 CRLF 的独立 apply `startup.ttl`、三个卡包和 `SHA256SUMS`。参考目录可通过 `--reference` 指定，输出目录可通过 `--out` 指定。给不同档位传入不同的输出目录。

24 KiB 实验包要求读回 `READ=24576`。 [24 KiB 单次试验](../../../analysis/experiments/ks2-v120-sndbuf-16kib-repro/README.md#普通-24-kib-单次试验)

32 KiB 实验包要求读回 `READ=32768`。16 KiB 诊断包输出在单独的 `local/artifacts/16kib-http-samples/`，增加下载过程中的低频 SD 日志。普通 32 KiB 测速与 16 KiB 诊断分开运行。 [操作和验收命令](../../../analysis/experiments/ks2-v120-sndbuf-16-vs-32/README.md)

本地已用 Ghidra 复核诊断写入、HTTP 监听和描述符数据流。此前用模拟文件和 RAM 快照检查了原 12 KiB 脚本的正常与失败路径。12 KiB 已完成机身测速，16 KiB 的实机读回与测速待采集。 [历史 DNG 对照](../../../analysis/experiments/ks2-v120-sndbuf-8-vs-12/README.md)
