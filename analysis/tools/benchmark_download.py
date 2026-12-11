#!/usr/bin/env python3
"""Benchmark sequential downloads of one camera file and save the results."""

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


def download(url, target, timeout):
    result = subprocess.run(
        ["curl", "-q", "--noproxy", "*", "--globoff", "--http1.1",
         "--fail", "--silent", "--show-error", "--max-time", str(timeout),
         "--output", str(target),
         "--write-out", "%{http_code}\n%{size_download}\n%{time_total}\n"
                        "%{speed_download}\n%{content_type}\n",
         "--url", url],
        capture_output=True, text=True, check=False,
    )
    row = {"curl_exit": result.returncode}
    fields = result.stdout.split("\n")
    if len(fields) == 6:
        status, size, elapsed, speed, content_type, _ = fields
        row.update(http_status=int(status), bytes=int(size), time_s=float(elapsed),
                   bytes_per_sec=float(speed), content_type=content_type)
    if result.returncode:
        row["error"] = result.stderr.strip() or f"curl exited with {result.returncode}"
        return row
    if row.get("http_status") != 200 or not row["bytes"] or not row["time_s"]:
        row["error"] = "expected a complete nonempty HTTP 200 response"
        return row

    media_type = row["content_type"].split(";", 1)[0].strip().lower()
    with target.open("rb") as stream:
        head = stream.read(128).lstrip()
        if (media_type.startswith("text/") or media_type in {"application/json", "application/xml"}
                or media_type.endswith(("+json", "+xml")) or head.startswith((b"{", b"[", b"<"))):
            row["error"] = "received a text, JSON, or XML response instead of an image file"
            return row
        stream.seek(0)
        row["sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", help="full URL of the image download")
    parser.add_argument("--runs", type=int, default=5, help="number of downloads (default: 5)")
    parser.add_argument("--delay", type=float, default=2, help="seconds between downloads (default: 2)")
    parser.add_argument("--timeout", type=float, default=120, help="seconds per download (default: 120)")
    parser.add_argument("--output", type=Path, required=True, help="new JSON result file")
    parser.add_argument("--against", type=Path, help="a successful JSON baseline from this script")
    args = parser.parse_args()

    if not (args.runs > 0 and math.isfinite(args.delay) and args.delay >= 0
            and math.isfinite(args.timeout) and args.timeout > 0):
        parser.error("runs and timeout must be positive, and delay must be nonnegative")
    url = urlsplit(args.url)
    if url.scheme not in {"http", "https"} or not url.hostname or url.username is not None:
        parser.error("expected an HTTP or HTTPS URL without embedded credentials")
    if not shutil.which("curl"):
        parser.error("curl is required")

    reference = None
    baseline = None
    if args.against:
        try:
            baseline = json.loads(args.against.read_text())
            reference = baseline["summary"]
            # if baseline["url"] != args.url:
            #     parser.error("use the same URL as the baseline")
            if (not baseline["complete"] or not reference["sha256"]
                    or not math.isfinite(reference["median_bytes_per_sec"])
                    or reference["median_bytes_per_sec"] <= 0):
                parser.error("the baseline must be a completed benchmark from this script")
        except (OSError, ValueError, KeyError, TypeError) as error:
            parser.error(f"cannot read baseline: {error}")

    report = {"started_at_utc": datetime.now(timezone.utc).isoformat(), "url": args.url,
              "requested_runs": args.runs, "delay_s": args.delay, "timeout_s": args.timeout,
              "complete": False, "runs": []}
    if args.against:
        report["baseline"] = str(args.against)

    expected_hash = reference["sha256"] if reference else None
    with tempfile.TemporaryDirectory(prefix="ks2-download-") as temp_dir:
        target = Path(temp_dir) / "response"
        try:
            output = args.output.open("x", encoding="utf-8")
        except OSError as error:
            parser.error(f"cannot create result file: {error}")
        with output:
            try:
                for number in range(1, args.runs + 1):
                    target.unlink(missing_ok=True)
                    row = download(args.url, target, args.timeout)
                    row["run"] = number
                    if "error" not in row and expected_hash and row["sha256"] != expected_hash:
                        row["error"] = "downloaded file SHA-256 differs from the reference"
                    report["runs"].append(row)
                    if "error" in row:
                        print(f"Run {number}/{args.runs} failed: {row['error']}", flush=True)
                        break
                    expected_hash = row["sha256"]
                    print(f"Run {number}/{args.runs}: {row['bytes_per_sec'] / 1000:,.1f} KB/s, "
                          f"{row['time_s']:.3f} s, {row['bytes']:,} B", flush=True)
                    if number < args.runs:
                        time.sleep(args.delay)
                else:
                    values = [row["bytes_per_sec"] for row in report["runs"]]
                    median = statistics.median(values)
                    summary = {"bytes": report["runs"][0]["bytes"], "sha256": expected_hash,
                               "mean_bytes_per_sec": statistics.mean(values),
                               "median_bytes_per_sec": median, "min_bytes_per_sec": min(values),
                               "max_bytes_per_sec": max(values)}
                    if reference:
                        summary["median_change_percent"] = (
                            median / reference["median_bytes_per_sec"] - 1
                        ) * 100
                    report.update(complete=True, summary=summary)
                    print(f"Median: {median / 1000:,.1f} KB/s ({median * 8 / 1e6:.3f} Mbps)")
                    if reference:
                        print(f"Median vs. baseline: {summary['median_change_percent']:+.1f}%")
            finally:
                json.dump(report, output, ensure_ascii=False, indent=2)
                output.write("\n")
    print(f"Results: {args.output}")
    return 0 if report["complete"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
