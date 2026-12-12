#!/usr/bin/env python3
"""One-click dual-route Wi-Fi speed benchmark for Pentax K-S2 1.20 Wi-Fi Turbo.

Tests native port 80 and fast port 8080 sequentially (default: 3 runs each),
cross-checks SHA-256 across both routes, and prints mean/median speeds.

Examples:
  # Auto-pick the latest DNG/PEF/JPG from camera and run 3x port 80 + 3x port 8080:
  python3 patches/ks2-wifi-turbo/test_dual_speed.py

  # Test a specific photo and save JSON report:
  python3 patches/ks2-wifi-turbo/test_dual_speed.py --photo 100_1206/IMGP9496.DNG --output result.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import shutil
import statistics
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit


def curl_json(url: str, timeout: float = 5.0) -> dict | None:
    res = subprocess.run(
        [
            "curl", "-q", "--noproxy", "*", "--globoff", "--http1.1",
            "--fail", "--silent", "--max-time", str(timeout),
            "--url", url,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        return None
    try:
        return json.loads(res.stdout)
    except ValueError:
        return None


def auto_discover_photo(host: str, port80: int, timeout: float) -> str:
    """Query native /v1/photos and pick the latest RAW (DNG/PEF) or fallback to latest file."""
    data = curl_json(f"http://{host}:{port80}/v1/photos", timeout=min(timeout, 10.0))
    if not data or not isinstance(data.get("dirs"), list):
        raise RuntimeError(
            f"无法从 http://{host}:{port80}/v1/photos 获取照片列表，请确认已连接相机 Wi-Fi 或用 --photo 手动指定文件"
        )
    all_files: list[str] = []
    raw_files: list[str] = []
    for entry in data["dirs"]:
        dname = entry.get("name")
        files = entry.get("files") or []
        if not dname:
            continue
        for fname in files:
            rel = f"{dname}/{fname}"
            all_files.append(rel)
            if fname.upper().endswith((".DNG", ".PEF")):
                raw_files.append(rel)
    if raw_files:
        return raw_files[-1]
    if all_files:
        return all_files[-1]
    raise RuntimeError("相机 SD 卡 DCIM 目录中未找到可下载的照片")


def normalize_photo_path(raw: str) -> str:
    """Accept '100_1206/IMGP9496.DNG', '/v1/photos/...', or full URL and return '<dir>/<file>'."""
    text = raw.strip()
    if text.startswith(("http://", "https://")):
        text = urlsplit(text).path
    text = text.lstrip("/")
    for prefix in ("v1/photos/", "DCIM/", "dcim/"):
        if text.startswith(prefix):
            text = text[len(prefix):]
            break
    if "/" not in text:
        raise ValueError(f"照片路径格式应为 <目录>/<文件名>，例如 100_1206/IMGP9496.DNG，当前为: {raw}")
    return text


def download_once(url: str, target: Path, timeout: float) -> dict:
    res = subprocess.run(
        [
            "curl", "-q", "--noproxy", "*", "--globoff", "--http1.1",
            "--fail", "--silent", "--show-error", "--max-time", str(timeout),
            "--output", str(target),
            "--write-out",
            "%{http_code}\n%{size_download}\n%{time_total}\n%{speed_download}\n%{content_type}\n",
            "--url", url,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    row: dict = {"curl_exit": res.returncode}
    fields = res.stdout.split("\n")
    if len(fields) == 6:
        status, size, elapsed, speed, content_type, _ = fields
        row.update(
            http_status=int(status),
            bytes=int(size),
            time_s=float(elapsed),
            bytes_per_sec=float(speed),
            content_type=content_type,
        )
    if res.returncode != 0:
        row["error"] = res.stderr.strip() or f"curl exited with {res.returncode}"
        return row
    if row.get("http_status") != 200 or not row.get("bytes") or not row.get("time_s"):
        row["error"] = "未收到完整的 HTTP 200 非空响应"
        return row
    with target.open("rb") as stream:
        row["sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
    return row


def run_route(
    label: str,
    url: str,
    runs: int,
    delay: float,
    timeout: float,
    expected_hash: str | None,
    target: Path,
) -> tuple[dict, str | None]:
    print(f"\n=== {label} ===")
    print(f"URL: {url}")
    rows: list[dict] = []
    for idx in range(1, runs + 1):
        target.unlink(missing_ok=True)
        row = download_once(url, target, timeout)
        row["run"] = idx
        if "error" not in row:
            if expected_hash and row["sha256"] != expected_hash:
                row["error"] = f"SHA-256 不一致 ({row['sha256'][:12]} != {expected_hash[:12]})"
            else:
                expected_hash = row["sha256"]
        rows.append(row)
        if "error" in row:
            print(f"  [{idx}/{runs}] 失败: {row['error']}", flush=True)
            break
        kbps = row["bytes_per_sec"] / 1000.0
        print(
            f"  [{idx}/{runs}] {kbps:8.1f} KB/s ({kbps / 1000.0:.3f} MB/s) | "
            f"{row['time_s']:6.2f} s | {row['bytes']:,} B",
            flush=True,
        )
        if idx < runs and delay > 0:
            time.sleep(delay)

    complete = len(rows) == runs and all("error" not in r for r in rows)
    result: dict = {"url": url, "complete": complete, "runs": rows}
    if complete:
        speeds = [r["bytes_per_sec"] for r in rows]
        times = [r["time_s"] for r in rows]
        result["summary"] = {
            "bytes": rows[0]["bytes"],
            "sha256": expected_hash,
            "mean_bytes_per_sec": statistics.mean(speeds),
            "median_bytes_per_sec": statistics.median(speeds),
            "min_bytes_per_sec": min(speeds),
            "max_bytes_per_sec": max(speeds),
            "mean_time_s": statistics.mean(times),
        }
        mean_kbps = result["summary"]["mean_bytes_per_sec"] / 1000.0
        med_kbps = result["summary"]["median_bytes_per_sec"] / 1000.0
        print(
            f"  -> 平均: {mean_kbps:.1f} KB/s ({mean_kbps / 1000.0:.3f} MB/s) | "
            f"中位数: {med_kbps:.1f} KB/s | 平均耗时: {result['summary']['mean_time_s']:.2f} s"
        )
    return result, expected_hash


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default="192.168.0.1", help="相机 IP（默认 192.168.0.1）")
    parser.add_argument("--port80", type=int, default=80, help="原生 HTTP 端口（默认 80）")
    parser.add_argument("--port8080", type=int, default=8080, help="高速 HTTP 端口（默认 8080）")
    parser.add_argument("--photo", help="照片相对路径（如 100_1206/IMGP9496.DNG）；省略时自动选取最新 RAW/照片")
    parser.add_argument("--runs", type=int, default=3, help="每条路线重复次数（默认 3）")
    parser.add_argument("--delay", type=float, default=2.0, help="每次下载间隔秒数（默认 2.0）")
    parser.add_argument("--timeout", type=float, default=120.0, help="单次下载超时秒数（默认 120）")
    parser.add_argument("--output", type=Path, help="可选：保存完整 JSON 测试报告的路径")
    args = parser.parse_args()

    if not shutil.which("curl"):
        parser.error("未找到 curl，请先安装 curl")
    if not (args.runs > 0 and math.isfinite(args.delay) and args.delay >= 0 and args.timeout > 0):
        parser.error("runs 与 timeout 须为正数，delay 须为非负数")

    # 1. Check Wi-Fi Turbo /status before testing
    status_before = curl_json(f"http://{args.host}:{args.port8080}/status", timeout=3.0)
    if status_before:
        print(f"Wi-Fi Turbo 状态自检: {json.dumps(status_before, ensure_ascii=False)}")
    else:
        print(f"提示: 未能读取 http://{args.host}:{args.port8080}/status（若未启用 8080 服务，稍后 8080 测试会报错）")

    # 2. Resolve target photo path
    try:
        photo_rel = normalize_photo_path(args.photo) if args.photo else auto_discover_photo(args.host, args.port80, args.timeout)
    except Exception as exc:
        print(f"错误: {exc}")
        return 1

    url_80 = f"http://{args.host}:{args.port80}/v1/photos/{photo_rel}"
    url_8080 = f"http://{args.host}:{args.port8080}/v1/photos/{photo_rel}"
    print(f"测试照片: {photo_rel}（每条路线重复 {args.runs} 次，间隔 {args.delay:.1f} s）")

    report: dict = {
        "started_at_utc": datetime.now(timezone.utc).isoformat(),
        "host": args.host,
        "photo": photo_rel,
        "runs_per_route": args.runs,
        "delay_s": args.delay,
        "status_before": status_before,
    }

    with tempfile.TemporaryDirectory(prefix="ks2-dual-bench-") as tmp:
        target = Path(tmp) / "download.bin"
        r80, ref_hash = run_route(
            f"路线 1：原生 {args.port80} 端口", url_80, args.runs, args.delay, args.timeout, None, target
        )
        if args.delay > 0:
            time.sleep(args.delay)
        r8080, ref_hash = run_route(
            f"路线 2：高速 {args.port8080} 端口", url_8080, args.runs, args.delay, args.timeout, ref_hash, target
        )

    status_after = curl_json(f"http://{args.host}:{args.port8080}/status", timeout=3.0)
    report.update(port80=r80, port8080=r8080, status_after=status_after, complete=bool(r80["complete"] and r8080["complete"]))

    print("\n================ 双路线测速汇总 ================")
    if r80["complete"]:
        s80 = r80["summary"]
        print(
            f"原生 {args.port80:4d} 端口 | 平均: {s80['mean_bytes_per_sec']/1000:7.1f} KB/s "
            f"({s80['mean_bytes_per_sec']/1e6:.3f} MB/s) | 中位数: {s80['median_bytes_per_sec']/1000:7.1f} KB/s | "
            f"均值耗时: {s80['mean_time_s']:.2f} s"
        )
    else:
        print(f"原生 {args.port80:4d} 端口 | 未完成")

    if r8080["complete"]:
        s8080 = r8080["summary"]
        print(
            f"高速 {args.port8080:4d} 端口 | 平均: {s8080['mean_bytes_per_sec']/1000:7.1f} KB/s "
            f"({s8080['mean_bytes_per_sec']/1e6:.3f} MB/s) | 中位数: {s8080['median_bytes_per_sec']/1000:7.1f} KB/s | "
            f"均值耗时: {s8080['mean_time_s']:.2f} s"
        )
    else:
        print(f"高速 {args.port8080:4d} 端口 | 未完成")

    if report["complete"]:
        m80 = r80["summary"]["mean_bytes_per_sec"]
        m8080 = r8080["summary"]["mean_bytes_per_sec"]
        gain = (m8080 / m80 - 1.0) * 100.0
        report["comparison"] = {
            "bytes": r80["summary"]["bytes"],
            "sha256": ref_hash,
            "port8080_vs_port80_mean_percent": gain,
        }
        print(f"8080 相对 80 平均提速: {gain:+.1f}% | 文件大小: {r80['summary']['bytes']:,} B")
        print(f"SHA-256 双路线全量一致: {ref_hash}")
    if status_after:
        print(f"测后状态自检: {json.dumps(status_after, ensure_ascii=False)}")

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"已保存 JSON 报告: {args.output}")

    return 0 if report["complete"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
