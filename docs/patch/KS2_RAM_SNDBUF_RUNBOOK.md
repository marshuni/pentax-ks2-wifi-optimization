# K-S2 1.20 发送上限 RAM 补丁与实机步骤

## 从滤镜脚本复用的部分

用户提供的 `references/pentax-ks2-filter-script` 含 K-S2 的 `00077860.551`、`DEVELOP.MOD` 和 `script/startup.ttl`。滤镜脚本使用 TTL 文件操作和相机内置的诊断命令，另外还有临时注册命令、装入机器码和更改滤镜的步骤。发送实验沿用前一部分的启动与读回方式，补丁包中没有滤镜资源、原生载荷或命令注册。

本地 1.20 的 `SYS_reg` 处理器 `0x406145c0` 有固件自带的 32 位数据写入分支。补丁用这个现成的工程诊断入口，仅在 HTTP 服务处于空闲监听状态时调整一个经验证的字段。监听 socket 已创建后直接修改其发送上限，比在脚本启动时改全局默认值更容易确定时序，且保留当前低水位 2,048 B。新连接从监听对象继承上限，再按握手得到的有效 MSS 取整。有效 MSS 为 1,448 B 时，预期从 8,688 B 变为 13,032 B。与该取整值相关的是发送队列上限，相机的接收窗口仍使用原来的设置。 [静态数据流](../investigation/KS2_TCP_SEND_QUEUE.md)

脚本首先核对 1.20 的三条 ARM 指令，再用 `0x40d0b7e4` 处的 HTTP 服务状态和 `0x40dba484` 处的描述符表定位活跃监听对象。它检查对象必须落在 48 KiB 网络池内，确认 IPv4 TCP/80、监听标志、描述符、空会话和队列原值。写入前重新解析一次对象，确认监听对象、描述符和 socket 都未变。只将监听 socket `+0x58` 从 8,192 改为 12,288，随后独立读回。对已经建立的连接无预期效果。调试命令本身不持有 socket 锁，所以操作时需要保持相机 Wi-Fi 已开启且没有客户端连接，并在脚本结束前保持 Wi-Fi 开关状态不变。

## SD 卡操作

用专用 SD 卡，每次只解压一种包的**内容**到卡根目录。不要把滤镜脚本的启动文件或目录合并进测试卡。

| 文件 | 用途 |
| --- | --- |
| `firmware/ks2-sndbuf/ks2-v120-sndbuf-probe.zip` | 先运行。只读相机 RAM，诊断文件写到 SD 卡 |
| `firmware/ks2-sndbuf/ks2-v120-sndbuf-apply.zip` | 仅在同一机身探测成功后使用。对通过校验的监听对象进行一次 RAM 写入 |
| `firmware/ks2-sndbuf/ks2-v120-sndbuf-script-off.zip` | 恢复原本关闭的脚本模式。若机身测试前已经启用脚本模式，移除测试脚本即可 |

1. **启用脚本。** 如果相机已经启用该参考包的脚本模式，直接关上卡门正常开机。否则先按参考包的方式触发它提供的 `SCRIPT_EN_MODE EN`。公开 K-S2 工程入口的尝试顺序为关机插卡、卡门保持打开、按住 MENU 开机。它是社区先例，用户参考包的模式命令与普通的工程菜单触发不同。完成触发后关机、关闭卡门，正常启动，让 `script/startup.ttl` 运行。脚本模式开关本身可能保存为机身设置。 [K-S2 社区入口](https://www.pentaxforums.com/forums/184-pentax-k-s1-k-s2/387209-ks2-debug-mode.html)
2. **验证探测。** 正常启动后尽早打开相机 Wi-Fi。在脚本读回前保持电脑、手机及 Image Sync 未连接，关闭这些设备对相机 SSID 的自动连接。脚本最多轮询 60 次，约 90 秒外加 SD I/O。关机后查看卡上的 `script/KS2TCP/RESULT.TXT`。预期包含 `MODE=0 STATUS=0 OLD=8192 READ=8192 WRITE_TRIED=0`。若有 `ENTERED.TXT` 而无结果文件，说明脚本已写出启动标记，需要检查执行或 SD 文件操作。
3. **应用并测量。** 探测通过后，先用原版机身做基线下载。再换用 apply 包冷启动，重复打开 Wi-Fi 和等待流程，期间维持同样的空闲条件。为在保持本次 RAM 改动期间确认结果，可以在相机关闭前通过已验证能访问 SD 的方式读取报告；若只能关机拆卡，前一轮以读取报告验证写入，下一轮重新用 apply 包启动，在等待两分钟后保持开机，连接电脑完成下载，再关机检查该轮报告。应用成功的报告包含 `MODE=1 STATUS=0 OLD=8192 READ=12288 WRITE_TRIED=1 WRITE_RC=0`。性能对照使用同一张原始照片和无代理客户端，保存下载用时、字节数、SHA-256 与 TCP 抓包。恢复原状后再测一轮基线。有重复测试时，维持单连接。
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

在仓库根目录运行 [本机测速脚本](../../scripts/benchmark_download.py)。先在原版 1.20 上跑基线，再应用补丁并连接相机 Wi-Fi，最后回退并复测。相机需先结束启动脚本，然后再让电脑接入。将 URL 改成机身图像列表里的实际路径，三轮使用同一张照片。

```bash
url='http://192.168.0.1/v1/photos/100_1206/IMGP6298.JPG'

python3 scripts/benchmark_download.py "$url" --output /tmp/ks2-before.json
python3 scripts/benchmark_download.py "$url" --output /tmp/ks2-after.json \
  --against /tmp/ks2-before.json
python3 scripts/benchmark_download.py "$url" --output /tmp/ks2-restored.json \
  --against /tmp/ks2-before.json
```

每轮默认串行下载 5 次，间隔 2 秒。结果记录每次的 HTTP 状态、字节数、总耗时、速度及 SHA-256，并汇总均值和中位数。使用 `--against` 时还会报告中位数比基线变化的百分比。脚本会检查照片内容一致，下载失败或哈希不匹配时保留已获得的记录。结果文件需使用新路径，可用 `--runs`、`--delay`、`--timeout` 调整测试条件，并在各轮保持一致。

现有的 [PCAP 统计脚本](../../scripts/analyze_download.py) 可用于核对各轮的突发大小和累计 ACK 时序。相机 SYN-ACK 里的接收窗口按原配置变化，与这次发送上限的写入验证分开记录。

## 构建和已验证范围

2026-12-11 的首次实机探测记录位于本地 `firmware/ks2-sndbuf/ks2-v120-sndbuf-probe/script/KS2TCP/`。脚本写出了 `ENTERED.TXT` 并报告 `MODE=0 STATUS=41 FD=1 OLD=-1 READ=-1 WRITE_TRIED=0`。这确认了 TTL 启动、镜像指令核对、HTTP 服务状态和描述符查找均已通过，执行在读取发送上限前退出。

末次 `CHECK.BIN` 的两个小端字为 `0x000620a3` 和 `0x50000000`。第一个字满足监听标志检查，第二个字的网络字节序端口仍为 80。旧版脚本把上层 HTTP 地址结构的前缀也用于比较 TCP 内部绑定地址，导致实机提前退出。重建的包只比较绑定地址中的端口字段，仍使用独立的 IPv4/TCP、监听状态、描述符、空队列和低水位检查。两种卡包已用这一实机快照和错误端口、错误协议族等离线样本复核。先重新运行新版 probe，实机达到 `STATUS=0 OLD=8192 READ=8192` 后再进入 apply。

新版 probe 的实机复测通过，报告为 `MODE=0 STATUS=0 FD=1 OLD=8192 READ=8192 WRITE_TRIED=0 WRITE_RC=-1`，`CHECK.BIN` 的三个小端字为 `0`、`0x2000`、`0x800`，分别对应空发送队列、8 KiB 上限和 2 KiB 低水位。可以先采原版基线，再进入 apply。

```bash
python3 patches/ks2-sndbuf/build_cards.py
```

[构建脚本](../../patches/ks2-sndbuf/build_cards.py) 固定 1.20 版本的机型文件和参考 `DEVELOP.MOD` 哈希，把 [TTL 源码](../../patches/ks2-sndbuf/startup.ttl) 转为 CRLF，并分别生成探测、应用及关闭脚本的 ZIP。输出默认在 Git 忽略的 `firmware/ks2-sndbuf/`。脚本使用的命令均可在 K-S2 固件或参考 TTL 对应路径中复查。

本地已用 Ghidra 复核诊断写入、HTTP 监听和描述符数据流。离线用模拟文件与 RAM 快照核对两种正常路径及错误版本、Wi-Fi 未启动、活跃会话、越界指针、原值异常、短读、对象变化和命令失败。只有通过检查的应用模式发出一次定向写入。相机 TTL 解释器、启动入口和实际吞吐仍以这次真机探测和后续 A/B/A 为准。
