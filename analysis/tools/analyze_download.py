#!/usr/bin/env python3
"""Measure captured IPv4 HTTP downloads without emitting payload or network addresses."""

import argparse
import bisect
import csv
import hashlib
import ipaddress
import json
import statistics
import struct
from collections import Counter
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Packet:
    time_ns: int
    sender: tuple
    receiver: tuple
    seq: int
    ack: int
    flags: int
    window: int
    options: bytes
    payload: bytes


def read_pcap(data):
    formats = {b"\xd4\xc3\xb2\xa1": ("<", 1000), b"\xa1\xb2\xc3\xd4": (">", 1000),
               b"\x4d\x3c\xb2\xa1": ("<", 1), b"\xa1\xb2\x3c\x4d": (">", 1)}
    if len(data) < 24 or data[:4] not in formats:
        raise ValueError("expected classic PCAP")
    endian, resolution = formats[data[:4]]
    if struct.unpack_from(endian + "I", data, 20)[0] & 0xFFFF != 1:
        raise ValueError("expected Ethernet capture")
    offset = 24
    while offset < len(data):
        if offset + 16 > len(data):
            raise ValueError("incomplete PCAP record header")
        seconds, fraction, size, original = struct.unpack_from(endian + "4I", data, offset)
        offset += 16
        if size > original or offset + size > len(data):
            raise ValueError("invalid PCAP record length")
        frame = data[offset:offset + size]
        offset += size
        if len(frame) < 14 or frame[12:14] != b"\x08\x00":
            continue
        ip = frame[14:]
        if len(ip) < 20 or ip[0] >> 4 != 4 or ip[9] != 6:
            continue
        if struct.unpack_from("!H", ip, 6)[0] & 0x3FFF:
            raise ValueError("fragmented IPv4 TCP records are outside this analyzer's scope")
        ip_header = (ip[0] & 15) * 4
        ip_length = struct.unpack_from("!H", ip, 2)[0]
        tcp = ip[ip_header:ip_length]
        if ip_header < 20 or ip_length > len(ip) or len(tcp) < 20:
            raise ValueError("truncated IPv4 TCP record")
        source, dest, seq, ack, fields, window = struct.unpack_from("!HHIIHH", tcp)
        tcp_header = (fields >> 12) * 4
        if not 20 <= tcp_header <= len(tcp):
            raise ValueError("invalid TCP header length")
        yield Packet(seconds * 1_000_000_000 + fraction * resolution, (ip[12:16], source),
                     (ip[16:20], dest), seq, ack, fields & 255, window,
                     tcp[20:tcp_header], tcp[tcp_header:])


def syn_options(packet):
    result = {"mss": None, "window_scale": None, "timestamps": False,
              "syn_window_bytes": packet.window}
    options = packet.options
    while options and options[0]:
        kind = options[0]
        if kind == 1:
            options = options[1:]
            continue
        if len(options) < 2 or not 2 <= options[1] <= len(options):
            raise ValueError("invalid TCP option")
        size = options[1]
        if (kind, size) == (2, 4):
            result["mss"] = int.from_bytes(options[2:4], "big")
        if (kind, size) == (3, 3):
            result["window_scale"] = options[2]
        if (kind, size) == (8, 10):
            result["timestamps"] = True
        options = options[size:]
    return result


def relative(value, initial):
    return ((value - initial + 2**31) % 2**32) - 2**31


def record_interval(intervals, start, end):
    """Insert a TCP range and return the bytes not already present."""
    first = bisect.bisect_left(intervals, (start,))
    if first and intervals[first - 1][1] >= start:
        first -= 1
    index = first
    merged_start, merged_end = start, end
    fresh = end - start
    while index < len(intervals) and intervals[index][0] <= end:
        left, right = intervals[index]
        fresh -= max(0, min(end, right) - max(start, left))
        merged_start, merged_end = min(merged_start, left), max(merged_end, right)
        index += 1
    intervals[first:index] = [(merged_start, merged_end)]
    return fresh


def summarize_ms(values):
    if not values:
        return None
    return {"count": len(values), "median": round(statistics.median(values) / 1e6, 3),
            "min": round(min(values) / 1e6, 3), "max": round(max(values) / 1e6, 3)}


def bursts(segments, ack_ends, ack_times, threshold_ms, full_histogram=False):
    groups = []
    for entry in segments:
        if not groups or entry[0] - groups[-1][-1][0] > threshold_ms * 1e6:
            groups.append([])
        groups[-1].append(entry)
    sizes = Counter(sum(segment[2] for segment in group) for group in groups)
    waits_after_ack = []
    gaps = []
    for group, next_group in zip(groups, groups[1:]):
        last_time = group[-1][0]
        first_next = next_group[0][0]
        gaps.append(first_next - last_time)
        index = bisect.bisect_left(ack_ends, max(segment[1] for segment in group))
        if index < len(ack_times) and last_time <= ack_times[index] < first_next:
            waits_after_ack.append(first_next - ack_times[index])
    result = {"groups": len(groups), "groups_8688": sizes[8688],
              "common_sizes_bytes": sizes.most_common(6),
              "start_interval_ms": summarize_ms([b[0][0] - a[0][0] for a, b in zip(groups, groups[1:])]),
              "between_groups_ms": summarize_ms(gaps),
              "group_ack_to_next_group_ms": summarize_ms(waits_after_ack)}
    if full_histogram:
        result["size_histogram_bytes"] = sorted(sizes.items())
    return result


def measure(data, server, client_port):
    incoming_syn = []
    packets = []
    for packet in read_pcap(data):
        if server not in (packet.sender, packet.receiver):
            continue
        if client_port is not None and client_port != (
                packet.receiver[1] if packet.sender == server else packet.sender[1]):
            continue
        packets.append(packet)
        if packet.receiver == server and packet.flags & 0x12 == 2:
            incoming_syn.append(packet)
    connections = {(p.sender, p.seq) for p in incoming_syn}
    if len(connections) != 1:
        raise ValueError("expected one participating client SYN; select it with --client-port")
    client_syn = incoming_syn[0]
    packets = [p for p in packets if p.time_ns >= client_syn.time_ns
               and client_syn.sender in (p.sender, p.receiver)]
    result = measure_connection(packets, server, client_syn)
    return {"capture_sha256": hashlib.sha256(data).hexdigest(), **result}


def measure_connection(packets, server, client_syn, include_body_hash=False):
    timestamp_backsteps = [previous.time_ns - current.time_ns
                           for previous, current in zip(packets, packets[1:])
                           if previous.time_ns > current.time_ns]
    if timestamp_backsteps:
        # Keep connection discovery in record order and use timestamps for timing statistics.
        packets = sorted(packets, key=lambda packet: packet.time_ns)
    server_syn = next((p for p in packets if p.sender == server and p.flags & 0x12 == 0x12), None)
    if server_syn is None or relative(server_syn.ack, client_syn.seq) != 1:
        raise ValueError("missing matching server SYN-ACK")
    client_options, server_options = map(syn_options, (client_syn, server_syn))
    scale = client_options["window_scale"]
    if scale is None or server_options["window_scale"] is None:
        scale = 0

    initial = server_syn.seq + 1
    intervals, segments, ack_ends, ack_times, windows = [], [], [], [], []
    parts = []
    acked = latest = overlap = overlap_segments = max_flight = 0
    payload_sizes = Counter()
    for packet in packets:
        if packet.sender == server and packet.payload:
            start = relative(packet.seq, initial) + bool(packet.flags & 2)
            end = start + len(packet.payload)
            if start < 0:
                raise ValueError("unexpected server sequence before SYN")
            fresh = record_interval(intervals, start, end)
            overlap += len(packet.payload) - fresh
            overlap_segments += fresh != len(packet.payload)
            latest = max(latest, end)
            max_flight = max(max_flight, latest - acked)
            segments.append((packet.time_ns, end, len(packet.payload)))
            parts.append((start, packet.payload))
            payload_sizes[len(packet.payload)] += 1
        if packet.sender != server and packet.flags & 16:
            ack = relative(packet.ack, initial)
            if ack > acked:
                acked = ack
                ack_ends.append(ack)
                ack_times.append(packet.time_ns)
            if segments and not packet.flags & 5:
                windows.append(packet.window << scale)
    if not segments or intervals != [(0, latest)]:
        raise ValueError("server byte stream has missing data")
    stream = bytearray(latest)
    for offset, payload in reversed(parts):
        stream[offset:offset + len(payload)] = payload
    headers, separator, body = stream.partition(b"\r\n\r\n")
    if not separator or not headers.startswith(b"HTTP/"):
        raise ValueError("no HTTP response header in server stream")
    header_lines = bytes(headers).split(b"\r\n")
    fields = dict(line.lower().split(b":", 1) for line in header_lines[1:] if b":" in line)
    if fields.get(b"transfer-encoding", b"").strip() not in (b"", b"identity"):
        raise ValueError("expected an HTTP response with an unencoded message body")
    content_length = int(fields[b"content-length"]) if b"content-length" in fields else None
    delays = []
    for time_ns, end, _ in segments:
        index = bisect.bisect_left(ack_ends, end)
        if index < len(ack_times) and ack_times[index] >= time_ns:
            delays.append(ack_times[index] - time_ns)
    stats = {
        "flow_records": len(packets),
        "flow_duration_s": (packets[-1].time_ns - packets[0].time_ns) / 1e9,
        "server_data_duration_s": (segments[-1][0] - segments[0][0]) / 1e9,
        "client_syn": client_options,
        "server_syn_ack": server_options,
        "client_window_during_data_bytes": [min(windows), max(windows)] if windows else None,
        "client_common_windows_during_data_bytes": Counter(windows).most_common(4),
        "server_payload_segments": len(segments),
        "server_payload_sizes_bytes": payload_sizes.most_common(8),
        "server_unique_tcp_payload_bytes": latest,
        "server_overlap_bytes": overlap,
        "server_overlap_segments": overlap_segments,
        "max_observed_in_flight_span_bytes": max_flight,
        "http_status": int(header_lines[0].split()[1]),
        "http_content_length": content_length,
        "http_header_bytes": len(headers) + len(separator),
        "http_body_bytes": len(body),
        "http_body_complete": len(body) == content_length,
        "http_body_bytes_per_s_during_server_data": round(
            len(body) * 1e9 / (segments[-1][0] - segments[0][0]), 2
        ) if segments[-1][0] > segments[0][0] else None,
        "data_to_cumulative_ack_ms": summarize_ms(delays),
        "bursts_by_gap_ms": {
            gap: bursts(segments, ack_ends, ack_times, gap, full_histogram=include_body_hash)
            for gap in (2, 5, 10)
        },
    }
    if timestamp_backsteps or include_body_hash:
        stats["capture_timestamp_order"] = {
            "adjacent_backsteps": len(timestamp_backsteps),
            "max_backstep_us": max(timestamp_backsteps, default=0) / 1000,
        }
    if include_body_hash:
        stats["http_body_sha256"] = hashlib.sha256(body).hexdigest()
    return stats


def group_connections(data, server):
    connections = []
    active = {}
    for packet in read_pcap(data):
        if packet.receiver == server:
            client = packet.sender
            if packet.flags & 0x12 == 2:
                previous = active.get(client)
                if previous is None or previous[0].seq != packet.seq:
                    active[client] = []
                    connections.append(active[client])
        elif packet.sender == server:
            client = packet.receiver
        else:
            continue

        if client in active:
            active[client].append(packet)
    return sorted(connections, key=lambda packets: packets[0].time_ns)


def measure_all(data, server, benchmark):
    if not isinstance(benchmark, dict) or benchmark.get("complete") is not True:
        raise ValueError("expected a completed benchmark JSON")
    rows = benchmark.get("runs")
    if not isinstance(rows, list) or not rows or len(rows) != benchmark.get("requested_runs"):
        raise ValueError("benchmark run count does not match requested_runs")

    connections = group_connections(data, server)
    if len(connections) != len(rows):
        raise ValueError(f"expected {len(rows)} TCP connections, found {len(connections)}")
    runs = []
    for run, (packets, row) in enumerate(zip(connections, rows), start=1):
        try:
            stats = measure_connection(packets, server, packets[0], include_body_hash=True)
        except ValueError as error:
            raise ValueError(f"run {run}: {error}") from error
        if (not isinstance(row, dict) or row.get("run") != run or row.get("curl_exit") != 0
                or row.get("http_status") != 200 or stats["http_status"] != 200
                or not stats["http_body_complete"] or not stats["http_body_bytes"]
                or stats["http_body_bytes"] != row.get("bytes")
                or stats["http_body_sha256"] != row.get("sha256")):
            raise ValueError(f"run {run}: captured HTTP response does not match the benchmark")
        runs.append({"run": run, **stats})
    return {"capture_sha256": hashlib.sha256(data).hexdigest(),
            "connection_count": len(runs), "runs": runs}


def csv_summary(path):
    with path.open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    speeds = [int(row["bytes_per_sec"]) for row in rows]
    mean = statistics.mean(speeds)
    return {"runs": len(rows), "sizes_bytes": sorted({int(row["bytes"]) for row in rows}),
            "mean_time_s": statistics.mean(float(row["time_s"]) for row in rows),
            "mean_bytes_per_s": mean, "min_bytes_per_s": min(speeds), "max_bytes_per_s": max(speeds),
            "sample_cv_percent": 100 * statistics.stdev(speeds) / mean if len(speeds) > 1 else None}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pcap", type=Path)
    parser.add_argument("--server", type=ipaddress.IPv4Address, default="192.168.0.1")
    parser.add_argument("--port", type=int, default=80)
    flow_options = parser.add_mutually_exclusive_group()
    flow_options.add_argument("--client-port", type=int)
    flow_options.add_argument("--all-flows", action="store_true",
                              help="validate all captured downloads against a benchmark JSON")
    parser.add_argument("--benchmark", type=Path, help="benchmark JSON for --all-flows")
    parser.add_argument("--throughput-csv", type=Path)
    args = parser.parse_args()
    if args.all_flows != (args.benchmark is not None):
        parser.error("--all-flows and --benchmark must be supplied together")
    if args.all_flows and args.throughput_csv:
        parser.error("--throughput-csv is for single-flow analysis")
    try:
        data = args.pcap.read_bytes()
        server = (args.server.packed, args.port)
        if args.all_flows:
            result = measure_all(data, server, json.loads(args.benchmark.read_text(encoding="utf-8")))
        else:
            result = measure(data, server, args.client_port)
            if args.throughput_csv:
                result["throughput_csv"] = csv_summary(args.throughput_csv)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
