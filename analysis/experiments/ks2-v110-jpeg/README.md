# K-S2 1.10 JPEG 历史实验

`throughput.csv` 保存十次测速，`offline-download.json` 保存独立的单连接抓包统计。原始 `pentax_jpg.pcap` 和网卡输出放在本地 `local/` 下。统计 JSON 的 `capture_sha256` 对应原始 PCAP，`SHA256SUMS` 校验随仓库保存的文件。

从仓库根目录复算：

```bash
session=analysis/experiments/ks2-v110-jpeg
python3 analysis/tools/analyze_download.py "$session/local/pentax_jpg.pcap" \
  --throughput-csv "$session/throughput.csv" | diff - "$session/offline-download.json"
```

`test.sh` 是当时的测速命令，会在当前工作目录写入 `throughput.csv`。复跑时从新的工作目录调用。 [抓包证据与分析口径](../../../firmware/investigation/KS2_OFFLINE_INVESTIGATION.md)
