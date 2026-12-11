# Pentax K-S2 Wi-Fi 离线调查

调查日期为 2026-12-11。静态分析基准为 K-S2 1.20。历史抓包由采集者确认为 1.10，用作性能线索。本轮定位了照片读取与 HTTP 发送的交接、主机 TCP 发送队列，以及 Marvell SDIO 驱动的发送回压，并确认 1.20 TCP socket 的默认发送队列上限为 **8 KiB**。现有证据尚不足以把 **8,688 B 突发与约 24 ms 等待**归因到其中一层。

后续静态分析已确认默认值会在握手时按有效 MSS 向上取整，并恢复了 ACK 回收与 48 KiB 网络池。见 [TCP 发送队列与内存分配](KS2_TCP_SEND_QUEUE.md) 和 [最小补丁方案](../../patches/ks2-sndbuf/docs/KS2_MINIMAL_PATCH_PLAN.md)。

## 社区资料与样本

| 来源 | 对本次调查的用途 |
| --- | --- |
| Ricoh 的 1.20 发布页 | 确认发布包名、固件文件名及版本历史。本地解包后的两个版本字符串都为 `Version 1.20`，构建日期为 2016-07-28。发布页未提供可直接比对的哈希，本轮使用本地样本及其容器校验。 [Ricoh 更新说明](https://www.ricoh-imaging.co.jp/english/support/digital/ks2_s.html) |
| PyKS2 | 在 1.10 真机上确认照片下载路径和 `size` 参数，约 18 MB 的 DNG 用时约 55 s。同量级的社区实测帮助确定调查对象。 [协议记录](https://picklerick2005.github.io/PyKS2/PROTOCOL.html) |
| Imaging Resource | 相邻摆放的相机和手机传输两个全尺寸 JPEG 或一个 RAW，作者报告约 340 KB/s。文件类型、客户端和计时方式与本地测试有差异。 [原始评测](https://www.imaging-resource.com/cameras/pentax-k-s2-review/image/663535/?section=samples) |
| pfwtool / KP 逆向报告 | pfwtool 源码含 K-S2 块解压及资源目录解析。KP 报告可参考容器、加载与多处理器排查方法，K-S2 地址由本地样本验证。 [pfwtool 源码](https://github.com/twang2218/pentax-firmware-tool/blob/master/index.js) · [KP 原始逆向报告](https://www.pentaxforums.com/forums/attachments/6-pentax-dslr-discussion/698939d1794840530-custom-firmwares-new-reverse-engineering-endeavours-kp_re_status_2026-11-16.pdf) |

## 抓包复算

[复算脚本](../../analysis/tools/analyze_download.py) 使用 Python 标准库解析经典 Ethernet PCAP，重组服务端 TCP 序列范围，核查 HTTP 正文并输出脱敏的 [统计 JSON](../../analysis/experiments/ks2-v110-jpeg/offline-download.json)。

- 4,265 条 TCP 记录，连接持续 24.845681 s。HTTP 返回 200，正文 8,582,757 B，与 `Content-Length` 一致。计入 231 B 响应头，TCP 唯一载荷为 8,582,988 B。按服务端首尾有载荷记录间隔计算，正文吞吐约 346.53 KB/s。独立的 10 次 curl 基线为 331.77 KB/s，样本变异系数 4.27%。
- 双方 MSS 均为 1,460 B，协商使用 Timestamp。典型单段载荷为 1,448 B，抓包也有不少记录恰为它的倍数，其中 210 条记录长度为 8,688 B。相机 SYN-ACK 字段通告接收窗口 8,688 B，缩放为 0。客户端数据期通告窗口完整范围为 34–63 KiB，最常见为 41、38、37 KiB。较大的值出现在传输初期，补充了原报告的稳定阶段口径。
- 客户端抓包点的最大观测在途序列跨度为 8,688 B，无服务器载荷序列重叠。按每条有载荷记录到首次覆盖其末端的累计 ACK 计，时间中位数为 0.201 ms，原记录 0.179 ms 的具体筛选口径未保留。该测量只覆盖客户端侧的入包与 ACK 发出时间。

| 分组间隔阈值 | 突发组数 | 8,688 B 组数 | 组起点间隔中位数 | 组末累计 ACK 发出至下一组到达的中位数 |
| --- | ---: | ---: | ---: | ---: |
| 2 ms | 1,408 | 586（41.6%） | 20.345 ms | 21.994 ms（1,160 组） |
| 5 ms | 991 | 665（67.1%） | 25.754 ms | 23.814 ms（936 组） |
| 10 ms | 875 | 624（71.3%） | 26.067 ms | 24.157 ms（847 组） |

三个阈值下 8,688 B 都是最常见的组大小。5 ms 阈值复现了原报告的组数和起点间隔。对大部分可配对的组，客户端累计 ACK 发出后仍有约 24 ms 空档，因此客户端发 ACK 的本地延迟很难单独解释节奏。这份抓包只有客户端时间戳。GRO 可能合并记录，ACK 返回相机的时间、空口重传、SDIO 回压及服务器任务调度仍需其他证据。相机在 SYN-ACK 中通告的接收窗口作用于发往相机的数据。

## 容器与地址映射

输入是本地 `firmware/local/fwdc225b.bin`，大小 18,880,016 B，SHA-256 为 `2cc8ad7717413cf44f310d695f379c04c8db0998d48ec3d828a50c128891ca52`。全文件小端 32 位累加和模 2³² 为 0。解析脚本及 Ghidra 工程均使用此输入派生的镜像。

| 区域 | 容器或解包范围，左闭右开 | 核对结果 |
| --- | --- | --- |
| 容器头与主压缩流 | 头 `0x0–0x200`，压缩流 `0x200–0x52187e` | 683 块中 6 块直存，含终止符的流长度与头字段吻合，压缩流字节和为 `0x1bba2ae4` |
| 主镜像 | 解包偏移 `0x0–0x1000000` | 16 MiB，SHA-256 为 `a4600a9d9782abb1d28bfa95a631c50efcb7b052aa83b9d7a1d96262bfe74f72`。在 `0x200000` 处有独立的 ARM 初始化入口，两个区域分别有 1.20 版本尾部。首区域去除末尾 16 字节后的字节和与容器头 `0x44` 一致 |
| 辅助 ARM 区域 | 容器 `0x780200–0x800200` | 512 KiB，字节和 `0x7fdb3e` 与容器头一致。内部有 REALOS/ARM 和独立版本 `0.30.00.00`，具体职责待进一步定位 |
| 资源区和容器尾 | 资源从 `0x800200` 至最后一项末端 `0xcf0754`，容器尾从 `0x1201600` 起 | 74 项，目录及哈希已导出。可确认的 `WifiInfo.bin` 与 `WLan.bin` 分别为 192 B、4 B。尚未定位并验证可独立加载的无线芯片镜像 |

[解包脚本](../tools/unpack_ks2.py) 保留每块的容器输入范围和输出范围、资源原名与 SHA-256，并提取辅助区。使用 GitHub 文件对象 ID `8fb94d401fe3267665c672c2e94454f3c4679d85` 对应的 pfwtool `index.js` 独立复核，主镜像逐字节一致，74 项资源名称、偏移和长度均一致。复核运行原解码和目录代码，在临时副本中略过其未安装的 `mkdirp` 依赖，资源提取由本项目脚本执行。

Ghidra 使用 `ARM:LE:32:v7`，原始二进制内存块映射到 `0x40000000`。本文网络代码均在解包偏移 `0x200000` 之后。地址等于解包偏移加 `0x40000000`，压缩块的原始位置可通过本地 `layout.json` 回溯。这个映射由多组绝对数据指针互相印证，例如 `0x40383748` 指向路由表头 `0x40d0bdf4`，`0x40d0bdf8` 指向 `0x40b1f734` 的路径字符串，路由项内的回调皆落在可连续反汇编的 ARM 代码。镜像启动代码包含 ARM 与 Thumb 状态切换，多个网络组件的日志明确写有 `DspCore`。这里的 `DspCore` 是固件角色名，具体 SoC 型号和完整运行时内存图仍待核实。

## 照片下载、TCP 与 SDIO

下表地址都是 1.20 镜像的静态地址。函数含义来自指针、指令和调用关系，符号名是分析用描述。

| 层 | 可复查的证据 |
| --- | --- |
| 路由与照片模式 | `0x403477c8` 通过 `0x40383694` 取路由表，以 20 字节条目解析。照片下载条目位于 `0x40d0bdf8`，`size` 参数表从 `0x40d0b7f0` 开始，其解析器 `0x40381f08` 接受 `full`、`view`、`thumb`。主回调 `0x40381f78` 将默认或 `full` 归入模式 0，`view` 和 `thumb` 归入另两种模式。参数解析接受某模式，应用层仍可能返回错误。实时取景使用独立回调 `0x4038220c`。 |
| 照片读取与 HTTP 交接 | `0x4032d24c` 调用路由分发并将照片类型交给 `0x4032cf7c`。后者解析路径相关字段，调用 `0x4034a3e4` 取得读取工作对象，默认模式走 `0x4034a4e4`，向读取服务投递工作。随后 `0x4032ca74` 取读取对象里的数据指针和长度等字段，经 `0x40347720` 写入 HTTP 会话并投递发送事件。已定位读取任务和交接位置，底层实际读卡长度及调用间隔尚未测得。 |
| HTTP 与 socket | `0x4088da60` 组装 `HTTP/1.1 200 OK`、`Content-Length` 等头。发送状态机 `0x4088de60` 用会话里的 `+0x138`、`+0x1148`、`+0x114c` 区分正文缓冲和报头。这些字段与照片回调写入位置吻合。通用发送函数 `0x408900d4` 调用 `0x40894d0c → 0x40898360`，根据返回的实际发送字节推进偏移或返回等待状态。其中 `0x1000` 检查作用于内部会话缓冲路径，外部正文缓冲另有分支。 |
| 主机 TCP 发送 | `0x40898360` 的协议 6 分支比较连接字段 `+0x54` 的已排队字节量与 `+0x58` 的上限，按可用量入队或等待。`0x4044e85c` 递增 `+0x54` 并链接待发缓冲，已建立状态可调用 `0x4063a2dc`。后者结合剩余字节、多个发送窗口相关字段和每段上限决定发包量，并处理 TCP 首部及校验和。结合 `0x4034801c`、`0x403482bc` 的 `efTcpIpInit` 与 `tfFinishOpenInterface` 日志，主机侧 TCP 的证据充分，接口命名强烈指向 Treck，具体版本未识别。 [Treck 接口文档](https://wiki.treck.com/tfFinishOpenInterface) |
| TCP socket 默认值 | `0x403e39cc` 初始化全局配置 `0x40db9f8c`，其 `+0x580` 和 `+0x57c` 都为 `0x2000`。分配函数 `0x405e04d8` 的协议 6 分支初始化 TCP 对象后回到共用路径。指令 `0x405e057c` 读取配置 `+0x580`，接着 `0x405e0584` 将 8,192 B 写入 socket `+0x58`，与发送函数读取的上限是同一字段。共用路径也将 8,192 B 写入 `+0x68`，其具体使用尚未逐处核查。厂商文档的默认收发缓冲均为 8,192 B，与静态值相符。 [Treck socket 选项](https://wiki.treck.com/Socket_Options) |
| 主机网络接口与无线驱动 | `0x4038e538` 注册 `eth0` 和一组驱动回调，`0x4041ecb0` 将这些回调写入接口结构。`0x403bde14` 向主机发包任务提交带数据指针的消息，`0x4038e49c` 在同一组任务 ID 下收取消息并调用 `0x403dd734`。后者处理 Ethernet 类型、准备 Marvell 发送描述符，并等待日志名为 `tcpip_snd` 的发送信号量。`0x403df1f0 → 0x403df034` 从发送任务选写端口，沿 `0x404244d0` 发起 SDIO 传输。`0x403deaf4` 随驱动端口状态更新释放同一发送信号量。此处的驱动完成与客户端 TCP ACK 是不同事件。 |

静态证据已覆盖主机 HTTP、TCP 排队和下游 SDIO 发送。部分跨任务和间接调用通过会话字段、任务 ID 及接口回调相互印证。Ghidra 导出包含可复查的独立函数体，尚未恢复所有间接调用、协议栈版本、完整依赖边界或模块的具体芯片型号。

## 瓶颈判断和后续路线

| 假设 | 本轮判断与下一项证据 |
| --- | --- |
| 每连接发送队列或窗口 | 优先验证。1.20 已确认存在默认 8 KiB 的每连接发送队列限制，但尚未确认 HTTP 接受连接后是否覆盖该值、ACK 如何更新可用空间，以及它与 1.10 抓包的 8,688 B 有何关系。两个 ARM `movw #0x21f0` 命中落在分块控制相关代码与诊断代码附近，无证据与网络路径相联。下一步从 HTTP 监听和 accept 路径查 socket 选项，再追 ACK 对 `+0x54` 的更新。有实机后做双连接和客户端实际通告 MSS 对照。 |
| HTTP 或读卡节奏 | 本轮定位到读取任务与 HTTP 会话间的异步交接和续发状态。尚无证据表明它们以 8,688 B 分块。下一步定位单次读取长度、正文缓冲长度及续读触发点，有实机后比较 JPG、DNG 和实时取景，单独验证 Range 是否实际返回 206。 |
| Marvell SDIO 回压、无线链路或任务调度 | 驱动存在发送信号量、写端口可用状态和完成唤醒，因此是具体可查的共享瓶颈候选。尚未识别运行时信号量初值、端口队列容量、等待持续时间或约 26 ms 的调度来源。有实机后把客户端时间线与独立监听网卡的无线帧、重传和聚合对照。 |

**模拟器路线。** `pentax-rom` 的公开启动目标为 K-1 Mark II 和 KP，两者是 PRIME IV。K-S2 未列入其机型表。项目流水线需要对应发布包、项目的 QEMU 子模块、机型板级模型与模拟 NAND 型式。`sinu0/pentax-kp-fw` 的 KP 演示覆盖菜单、拍摄、SD、USB，现有文档未给出 K-S2 Wi-Fi 实现可运行的证据。本轮只查资料。后续先尝试复用 K-S2 已验证的镜像提取和地址映射，比较启动入口、REALOS 服务、IRQ/定时器和 SDIO 模型。若目标仅为验证队列分支，优先评估局部函数执行所需的桩与输入。整机路线的阶段验收依次为 K-S2 启动、可执行 HTTP 下载路径、具备可观测的 SDIO 交互。真实吞吐仍以硬件为准。 [pentax-rom 机型与启动说明](https://github.com/hcarvalhoalves/pentax-rom#cameras) · [pentax-kp-fw 运行覆盖](https://github.com/sinu0/pentax-kp-fw#1-setup-linux)

## 复现与 GUI 复查

从仓库根目录运行。下列命令生成的固件、工程、日志和完整函数导出都在本地忽略目录。

```bash
python3 analysis/tools/analyze_download.py analysis/experiments/ks2-v110-jpeg/local/pentax_jpg.pcap \
  --throughput-csv analysis/experiments/ks2-v110-jpeg/throughput.csv
python3 firmware/tools/unpack_ks2.py firmware/local/fwdc225b.bin firmware/local/derived --extract-resources

export XDG_CONFIG_HOME="$PWD/firmware/local/ghidra/settings"
export XDG_CACHE_HOME="$PWD/firmware/local/ghidra/cache"
mkdir -p "$XDG_CONFIG_HOME" "$XDG_CACHE_HOME"
"$HOME/Applications/ghidra_12.1.3_PUBLIC/support/analyzeHeadless" \
  "$PWD/firmware/local/ghidra" KS2Network -import "$PWD/firmware/local/derived/main.bin" \
  -loader BinaryLoader -loader-baseAddr 0x40000000 -processor ARM:LE:32:v7 \
  -noanalysis -scriptPath "$PWD/firmware/tools" \
  -postScript TraceKs2.java "$PWD/firmware/local/derived/ks2-network.txt" 1 \
  0x403477c8 0x40381f08 0x40381f78 0x4038220c 0x4032d24c 0x4032cf7c \
  0x4032ca74 0x40347720 0x4088de60 0x408900d4 0x40894d0c 0x40898360 \
  0x4044e85c 0x4063a2dc 0x40639d70 0x405e04d8 0x4034801c 0x4038e538 0x403e39cc \
  0x403bde14 0x4038e49c 0x403dd734 0x403df1f0 0x403df034 0x403deaf4 0x404244d0 \
  -log "$PWD/firmware/local/ghidra/network.log"
```

拉起 Ghidra 12.1.3 GUI，打开 `firmware/local/ghidra/KS2Network.gpr` 的 `main.bin`。自行导入时选择 **Raw Binary**，语言使用 **ARM:LE:32:v7**，在 **Options** 的 **Base Address** 填 `0x40000000`。可先跳过全镜像自动分析，用 **G** 跳到上述地址，对已验证的代码用 **D** 反汇编、**F** 创建函数。

从 `0x40b1f734` 的字符串或 `0x40d0bdf8` 路由项开始。若 Raw Binary 没有自动建立数据引用，先将路由项首字和 `0x40d0be04` 分别按 32 位指针定义，再查看字符串和回调的交叉引用。到 `0x40381f78` 检查照片模式，到 `0x405e04d8` 与 `0x40898360` 检查默认队列上限与使用点，再到 `0x403dd734` 和 `0x403deaf4` 对照发送等待和释放。可从 Decompiler 跳到对应指令核查字段和分支，尤其是间接调用以及混合 ARM/Thumb 代码。若 `KS2Network` 工程已存在，复跑时使用新的项目名，或者对现有工程使用 `-process main.bin` 并去掉导入和加载器参数。
