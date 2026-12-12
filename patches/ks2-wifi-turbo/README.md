# Pentax K-S2 1.20 Wi-Fi Turbo v1.0 使用指南

Wi-Fi Turbo 适用于 Pentax K-S2 固件 **1.20**。它通过 SD 卡启动，在相机 RAM 中同时加速原生 80 端口并提供独立的 8080 端口。运行中的加速在关机后清除。脚本模式是单独的机身设置。 [机制与实机结果](MECHANISM.md)

## 首次启用与日常制卡

1. 核对机型和固件版本，备份 SD 卡。首次操作建议使用专用测试卡。若机身尚未启用脚本模式，用 `ks2-v120-wifi-turbo-v1.0-script-on.zip` 准备一次性启用卡，按社区页面中适用于机身的说明触发脚本模式。 [PENTAX LABS 工程模式说明](https://linda6177.github.io/PENTAX-LABS-WEB/#engineering)
2. 启用后关机，从卡根目录移除 `DEVELOP.MOD` 和 `00077860.551`，或者换一张日用卡。将 `ks2-v120-wifi-turbo-v1.0-daily.zip` 解压到日用卡根目录，让包内的 `script/` 与拍摄用的 `DCIM/` 同级。若卡上已有 `script/startup.ttl`，先备份并使用专用卡验证，避免覆盖其他脚本。
3. 关好卡门，正常冷启动。已启用脚本模式的机身以后可直接使用日用包。拔卡前先关机。

## 下载与自检

开启相机 Wi-Fi，将客户端连接到相机网络。

- **80 端口**提供加速后的原生照片接口，原有客户端可继续使用原来的连接方式。
- **8080 端口**通过 `http://192.168.0.1:8080/v1/photos/<目录>/<文件名>` 下载原图。目录和文件名对应 SD 卡 `DCIM/` 下的相对路径。`http://192.168.0.1:8080/status` 返回 JSON，可检查 `p80_armed` 和下载计数。

如需核对两个端口的下载速度和 SHA-256，在装有 Python 与 curl 的电脑上运行：

```bash
python3 patches/ks2-wifi-turbo/test_dual_speed.py
# 或指定一张照片并保留报告
python3 patches/ks2-wifi-turbo/test_dual_speed.py --photo 100_1206/IMGP9496.DNG --output result.json
```

## 停用与故障恢复

- **停用 Wi-Fi Turbo**。先关机，再取出日用卡或备份后移除该卡上的 Wi-Fi Turbo 启动脚本，随后冷启动。
- **关闭机身的脚本模式**。用专用卡解压 `ks2-v120-wifi-turbo-v1.0-script-off.zip`，按相同社区说明触发停用命令。完成后关机取卡，移除一次性入口文件。 [PENTAX LABS 工程模式说明](https://linda6177.github.io/PENTAX-LABS-WEB/#engineering)
- **排查启动问题**。查看卡上的 `script/KS2WIFI/STATUS.TXT`。看到 `KS2WIFI STATUS=ACTIVE FW=1.20 ROUTES=80+8080` 后，可继续开启 Wi-Fi 并核对 `/status`；若为 `STATUS=ERR`，记录 `CODE`、`PHASE` 和 `RC`，并核对机型、固件和卡上的文件。若相机无响应，关机断电后取卡，用普通卡冷启动并保留原状态文件。

## 本地构建与验证

需要 Python 3、`clang-18`、`llvm-mc-18`、`llvm-objcopy-18`、`llvm-objdump-18` 和 `sha256sum`。将自己持有的社区参考启动器放入 `patches/references/script/KS2R68/K3STAGE.BIN`。若同时构建启用和停用卡，再把参考包中的 `DEVELOP.MOD` 与启用用的 `00077860.551` 放在 `patches/references/` 根目录。构建器会核对参考输入的哈希或内容。PENTAX LABS 页面供工程模式操作参考。启动器来自私下分发的参考包，暂无可引用的公开下载页。请在取得相应许可后再分发该包中的文件。

```bash
# 默认仅生成日用卡包
python3 patches/ks2-wifi-turbo/build_release.py

# 需要启用和停用包时，同时生成三个卡包
python3 patches/ks2-wifi-turbo/build_release.py --with-script-mode-cards

python3 patches/ks2-wifi-turbo/verify_offline.py
(cd patches/ks2-wifi-turbo/local/release && sha256sum -c SHA256SUMS)
```

默认输出位于 `patches/ks2-wifi-turbo/local/release/`。本次生成的 ZIP 列在 `build-manifest.json` 和 `SHA256SUMS` 中。可用构建器的 `--out` 指向空目录来区分不同构建批次。构建器和验证器均支持用 `--reference` 指定参考文件目录。

## 免责声明

本次正式发布的修改均基于社区二次发布的内容开展探索。请勿对原厂固件进行逆向工程。因用户自行操作产生的侵权及相关责任，由用户自行承担。
