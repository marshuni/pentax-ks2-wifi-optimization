# K-S2 1.20 的 8／12 KiB 历史 DNG 测速

两档各下载同一份 21,571,059 B DNG 五次，全部 SHA-256 一致。8 KiB 中位速度为 327,851 B/s，12 KiB 为 523,470 B/s，增加 59.7%。12 KiB 首轮为 386,588 B/s，纳入统计。当时没有保存 PCAP。

`ks2-before.json` 和 `ks2-after.json` 均按原始字节归档。后者的 `baseline` 字段保留当时的 `temp/ks2-before.json`，对应本目录的 `ks2-before.json`。在本目录运行 `sha256sum -c SHA256SUMS` 可校验两份原始记录。
