# K-S2 1.20 的 12／16 KiB DNG 对照实验

本实验只采 **12 KiB、16 KiB** 两组，每组依次下载同一个 DNG 五次。目标是测出吞吐差异、常见突发量是否随队列增加，以及客户端看到的突发间隔是否仍在约 26 ms。

## 2026-12-11 实机结果

| 指标 | 12 KiB | 16 KiB |
| --- | ---: | ---: |
| 下载中位速度 | 469.2 KB/s | 627.1 KB/s |
| 单次速度范围 | 439.3–488.2 KB/s | 586.2–724.6 KB/s |
| 5 ms 分组下每条连接最常见的突发量 | 13,032 B | 17,376 B |
| 5 ms 分组下突发起点间隔 | 24.63 ms | 23.60 ms |
| 5 ms 分组下组末累计 ACK 至下一组 | 18.82 ms | 13.92 ms |

间隔取五条连接的中位数再取中位数。16 KiB 组中位吞吐提升 **33.7%**，两组各五个完整 HTTP 200 响应全部与测速记录的 21,571,059 B 正文和 SHA-256 一致。两个抓包日志均报告零内核丢包。本目录未收到机身 `RESULT.TXT`，表中的档位来自实测组名。两组的客户端最大观测在途量分别为 13,032 B 和 17,376 B，在各自五条连接中一致。

用 10 ms 分组仍得到相同的最常见突发量，但突发起点间隔变为 26.22 → 27.11 ms。用 5 ms 分组，起点间隔小幅下降。吞吐和突发量的增长在本轮吻合，起点间隔的变化方向对阈值敏感。客户端抓包仍不能定位空档落在相机内部的哪个阶段。

原 PCAP 中有三处相邻记录时间戳倒序，12 KiB 第 2、5 条连接分别倒退 15 µs、1 µs，16 KiB 第 4 条倒退 1 µs。分析器按记录顺序识别连接，需要时在内存中按时间戳稳定排序，并在每条连接的 `capture_timestamp_order` 中报告倒序次数和幅度。原始抓包保留在本地。 [12 KiB TCP 统计](12kib-tcp.json) · [16 KiB TCP 统计](16kib-tcp.json) · [结果校验清单](SHA256SUMS)

## 准备与换档

从仓库根目录执行，使用 Bash、Python 3.11 或更新版本、curl 和 tcpdump。先构建卡包，再按手册完成探测和施加操作。 [SD 卡操作手册](../../../patches/ks2-sndbuf/docs/KS2_RAM_SNDBUF_RUNBOOK.md)

```bash
python3 patches/ks2-sndbuf/build_cards.py --size-kib 12
python3 patches/ks2-sndbuf/build_cards.py --size-kib 16
```

1. 用 12 KiB apply 卡冷启动，保持客户端断开直到启动脚本执行结束。正式采集后关机保存本次脚本报告。
2. 更换为 16 KiB apply 卡，冷启动并重复同样步骤。用同一机身、DNG、笔记本、相机位置和网卡配置。记录 Wi-Fi 信道、信号、网卡卸载状态、相机固件和卡包 SHA-256。
3. 检查两份报告的 `MODE=1 STATUS=0 OLD=8192 WRITE_TRIED=1 WRITE_RC=0`，以及各自的 `READ=12288` 或 `READ=16384`。两组结束后按手册回退，测速至此结束。

## 每组的抓包和测速

两终端用相同的 `session` 和 `block`，在第二组把 `block` 改为 `16kib`。先连接相机 Wi-Fi，确认该连接使用的接口。终端 1 启动抓包并检查日志已出现 `listening on`，再开始终端 2 的测速。抓包期间关闭其他访问相机 HTTP 的程序。完整抓包含照片正文，存放在本地 `local/`。

终端 1：

```bash
session=analysis/experiments/ks2-v120-sndbuf-12-vs-16
block=12kib
iface=wlp61s0
mkdir -p "$session/local"
sudo tcpdump -i "$iface" -L

capture="$session/local/$block.pcap"
test ! -e "$capture" &&
  sudo tcpdump -i "$iface" -y EN10MB -nn -s 0 -B 4096 -U \
    -Z "$(id -un)" -w "$capture" 'host 192.168.0.1 and tcp port 80' \
    2>"$session/local/$block-tcpdump.log"
```

选择支持 `EN10MB` 的相机接口。每组结束后在终端 1 按 `Ctrl+C`，保留显示 `packets dropped by kernel` 的日志。

终端 2：

```bash
session=analysis/experiments/ks2-v120-sndbuf-12-vs-16
block=12kib
url='http://192.168.0.1/v1/photos/100_1206/IMGP9496.DNG'

baseline=()
if [ "$block" = 16kib ]; then
  baseline=(--against "$session/12kib-speed.json")
fi

python3 analysis/tools/benchmark_download.py "$url" \
  --runs 5 --delay 2 --timeout 120 \
  --output "$session/$block-speed.json" "${baseline[@]}"

# 完成下载并停止抓包后执行
python3 analysis/tools/analyze_download.py "$session/local/$block.pcap" \
  --all-flows --benchmark "$session/$block-speed.json" \
  > "$session/$block-tcp.json"
```

将 URL 换成机身实际图像路径，两组保持一致。测速程序将下载正文放在临时目录，保存字节数和 SHA-256，并在退出时清理正文文件。

## 验收和归档

- 每组需要有效机身报告、零内核丢包、五次成功测速和五条按时序匹配的 TCP 连接。分析器逐连接验证 HTTP 200、正文长度和 SHA-256，并输出 PCAP 哈希、握手参数、对端窗口、观测在途量、序列重叠及 2／5／10 ms 三种口径的突发和 ACK 时序。若某组无效，先把该组的文件原样移入 `local/` 下新建的失败记录目录，再用原组名重采。
- 保存两组初次运行和全部有效样本，报告中位数、范围和两档变化率。分别比较常见突发字节数、组起点间隔、累计 ACK 至下一组的间隔。以 5 ms 口径作为主要比较，以 2 和 10 ms 检查结果对阈值的敏感程度。两组固定顺序，报告注明时间漂移无法单独估计。客户端间隔覆盖相机 ACK 处理、Socket 唤醒、后续发包和链路传输的组合。
- 两组有效后，在实验目录执行 `sha256sum 12kib-speed.json 12kib-tcp.json 16kib-speed.json 16kib-tcp.json > SHA256SUMS`。在实验结果说明里记录每组机身报告的验收值和内核丢包计数。原始 PCAP、卡片报告及带设备标识的网卡日志继续存放于 `local/`。原始 PCAP 的校验值已由关联的 TCP 统计记录。
