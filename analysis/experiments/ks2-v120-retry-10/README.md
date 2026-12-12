# K-S2 1.20 发送等待实验（16 KiB，延时参数 10）

实验用 16,384 B 监听队列，原计划只替换有活跃 HTTP 会话时传给延时函数的参数，原值 25，实验值 10。定量对照使用此前成功的普通 16 KiB `plain-01`。 [固件调用路径](../../../firmware/investigation/KS2_SEND_WAIT.md) · [历史测速](../ks2-v120-sndbuf-16kib-repro/plain-01-speed.json) · [历史抓包统计](../ks2-v120-sndbuf-16kib-repro/plain-01-tcp.json)

## 首次上机在开启 Wi-Fi 时挂起

本次实机开启 Wi-Fi 后挂起，现存文件没有 `RESULT.TXT`。这版卡包已判为实机失败。恢复时关机取出实验卡，再启动相机。

| 机身文件 | 已确认的阶段 |
| --- | --- |
| `WAITCODE.BIN` | 长 12 B，按小端读取为 `0x0A000002`、`0xE1A00004`、`0xEBED2B3B`。是修改前的三条指令。若载荷调用返回并进入读回，脚本会将它替换为 4 B 的读回文件。 |
| `WAITCTL.BIN` | 表地址 `0x411F8C00`，计数 244，临时命令已注册。 |
| `WAITSTG.BIN` | 292 B，与卡上的 `STAGE.BIN` 逐字节相同，证明启动器复制到了暂存区。 |
| `WAITPTR.BIN` | 入口读回为 `0x411FAE61`，与预期 Thumb 启动器入口一致。 |
| `CHECK.BIN` | 现存文件只有 8 B，两个字均为 0，属于等待 HTTP 监听时读取的状态格式。它的文件时间晚于启动器转储，无法用来复原挂起当次的队列读回。 |

机身留下了调用前的入口读回，后续指令单字读回和临时命令清理转储都未出现。最可能的故障区间在调用 `KS2_WAIT` 到返回后的首次读回之间。单凭这些文件无法给出异常 PC。

**首要嫌疑是载荷的代码写入触发了 MMU 权限异常。** 固件启动路径 `0x40200128–0x40200174` 把 16 KiB 的一级页表从 `0x40B68000` 复制到 `0x01000000` 并启用 MMU。目标指令 `0x4088D374` 落在启动表项 `0x40B69020` 对应的 1 MiB 区段，描述符值为 `0x4080D826`，`AP=110`，域 1 在 `DACR=0x55555555` 中为 Client。这是只读代码区。临时启动器所在的 `0x411FAE60` 和网络池则落在允许写入的区段。载荷直接 `str` 到目标指令，缓存同步调用位于写入之后。若运行时仍使用该权限，写入会在同步前触发异常。这能解释普通队列补丁可用，以及添加代码写入后在 Wi-Fi 刚启用时挂起。现存转储未包括实时页表或异常寄存器。 [ARMv7-A 短描述符访问权限](https://documentation-service.arm.com/static/5f8daeb7f86e16515cdb8c4e#page=1354) · [域与权限检查](https://documentation-service.arm.com/static/5f8daeb7f86e16515cdb8c4e#page=1358)

**另一个已确认缺陷是返回协议。** 参考启动器在 `STAGE.BIN+0xE0–0xEE` 只原样返回等于载荷对齐基址加 8,192 B 的返回值。普通标量返回走释放内存的路径，随后对 TTL 返回 236。此版 TTL 预期的是载荷直接返回的固定成功码，因此即使写入和同步完成，这个验收也会失败。离线模拟曾把 TTL 命令直接替换成载荷返回值，遗漏了这一层启动器处理。

本卡包在这次挂起后停止试跑。后续工作转向 [RAM Patch 基础设施](../ks2-v120-ram-patch/README.md) 和 [80 端口回调方案](../ks2-v120-http-accel/README.md)。

## 首版卡包构建记录

现有卡包位于 `patches/ks2-sndbuf/local/artifacts/16kib-http-retry-10/`。若需重建，从仓库根目录运行以下命令。构建使用 `patches/references` 中的触发文件和经过哈希校验的参考启动器，以及 LLVM 18 的 `llvm-mc-18` 和 `llvm-objcopy-18`。新生成的 ARM 载荷仅用于检查、替换和同步延时传参指令。

```bash
python3 patches/ks2-sndbuf/build_cards.py \
  --size-kib 16 --http-retry-delay 10 --reference patches/references
(cd patches/ks2-sndbuf/local/artifacts/16kib-http-retry-10 && sha256sum -c SHA256SUMS)
```

将 `ks2-v120-sndbuf-apply.zip` 的内容解压到专用 SD 卡根目录。若需要核对卡上的 TTL，将 `sd` 改为实际挂载点。

```bash
card=patches/ks2-sndbuf/local/artifacts/16kib-http-retry-10/ks2-v120-sndbuf-apply.zip
sd='/media/你的用户名/SD卡卷名'
cmp "$sd/script/startup.ttl" <(unzip -p "$card" script/startup.ttl)
```

## 首版原定的单次采集流程

以下为首版归档流程。实际挂起发生在客户端测试前。 [卡包应用与关闭脚本模式](../../../patches/ks2-sndbuf/docs/KS2_RAM_SNDBUF_RUNBOOK.md)

从仓库根目录用两个 Bash 终端运行。终端 1 尽量在电脑接入前启动抓包，将 `iface` 改为实际接口。日志出现 `listening on` 后按上述时序接入，再在终端 2 运行测速。记录 Wi-Fi 开启、电脑接入和下载请求的时间。

```bash
# 终端 1
session=analysis/experiments/ks2-v120-retry-10
run=retry-10-01
iface=wlp61s0
mkdir -p "$session/local"
capture="$session/local/$run.pcap"
test ! -e "$capture" &&
  sudo tcpdump -i "$iface" -y EN10MB -nn -s 0 -B 4096 -U \
    -Z "$(id -un)" -w "$capture" 'host 192.168.0.1 and tcp port 80' \
    2>"$session/local/$run-tcpdump.log"
```

```bash
# 终端 2
session=analysis/experiments/ks2-v120-retry-10
run=retry-10-01
url='http://192.168.0.1/v1/photos/100_1206/IMGP9496.DNG'
baseline=analysis/experiments/ks2-v120-sndbuf-16kib-repro/plain-01-speed.json
python3 analysis/tools/benchmark_download.py "$url" \
  --runs 1 --timeout 120 --against "$baseline" \
  --output "$session/$run-speed.json"
```

停止抓包后，在终端 2 复算。只有分析成功才生成最终统计 JSON。出现超时或重置时，仍保留测速文件和原始 PCAP，供部分传输分析。

```bash
result="$session/$run-tcp.json"
partial="$session/local/$run-tcp.partial"
if test ! -e "$result" &&
   python3 analysis/tools/analyze_download.py "$session/local/$run.pcap" \
     --all-flows --benchmark "$session/$run-speed.json" > "$partial"; then
  mv "$partial" "$result"
fi
```

## 读回、时序与回退

本次机身文件归档在 `local/camera/`。首版脚本中的预期报告如下。因上述启动器返回协议缺陷，`HELPER_RC` 的预期值不能用于机身验收。

```text
KS2TCP MODE=1 STATUS=0 FD=1 OLD=8192 READ=16384 WRITE_TRIED=1 WRITE_RC=0
KS2WAIT DELAY_ARG=10 CODE_READ=-476053494 HELPER_RC=1263743504 CLEANUP=1
```

| 字段或状态 | 验收含义 |
| --- | --- |
| `READ=16384` | 临时命令清理后，同一空闲监听对象仍读到 16 KiB |
| `CODE_READ=-476053494` | 读到 `0xE3A0000A`，即 `mov r0, #10` |
| `HELPER_RC=1263743504` | 载荷通过指令和缓存维护入口检查，缓存同步调用返回，载荷内读回成功 |
| `CLEANUP=1` | 命令表计数及原临时存放区域的 392 B 已恢复并验读 |
| `STATUS=70–75` | 依次对应原指令、命令表、临时注册、启动器载入、入口指针和载荷执行阶段 |
| `STATUS=77`／`78` | 临时命令清理失败／清理后的监听对象或上限复核失败 |

报告异常、相机失去响应或传输挂起时，停下并保存资料。正常关机并移除实验卡，再开机可恢复机身 RAM 的默认行为。按实验前的设置处理脚本模式。

对照读取 5 ms 和 10 ms 分组下的突发量、最大观测在途量、相邻完整突发的起点间隔，以及组末累计 ACK 到下一突发的间隔。用秒级缺口和序列重叠检查重传对单次吞吐的影响。已验证的 16 KiB 连接最大观测在途量为 **17,376 B**。指令和队列读回用于确认补丁状态，客户端时序用于判断发送等待是否改善。
