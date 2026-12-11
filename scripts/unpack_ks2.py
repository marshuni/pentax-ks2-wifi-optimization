#!/usr/bin/env python3
"""Read-only parser for the K-S2 update container and its main LZ stream."""

import argparse
import hashlib
import json
import struct
from pathlib import Path

HEADER_SIZE = 0x200
RESOURCE_BASE = 0x800200
IMAGE_LIMIT = 0x2000000


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def u32(data, offset):
    return struct.unpack_from("<I", data, offset)[0]


def decompress(data, offset, limit):
    output = bytearray()
    blocks = []
    while offset + 2 <= limit:
        start = offset
        marker = int.from_bytes(data[offset:offset + 2], "big")
        offset += 2
        if marker == 0:
            return bytes(output), blocks, offset
        stored = marker == 0xE000
        size = 0x6000 if stored else marker
        end = offset + size
        if end > limit or size > 0x8000:
            raise ValueError(f"invalid block at {start:#x}")
        output_start = len(output)
        if stored:
            output.extend(data[offset:end])
        else:
            trailer = end - 2
            if offset >= trailer or data[trailer:end] != bytes(2):
                raise ValueError(f"invalid compressed trailer at {start:#x}")
            while offset < trailer:
                if offset + 2 > trailer:
                    raise ValueError(f"incomplete token map at {offset:#x}")
                flags = int.from_bytes(data[offset:offset + 2], "big")
                offset += 2
                for bit in range(15, -1, -1):
                    if offset == trailer:
                        break
                    if not flags & (1 << bit):
                        output.append(data[offset])
                        offset += 1
                        continue
                    if offset + 2 > trailer:
                        raise ValueError(f"incomplete reference at {offset:#x}")
                    first, second = data[offset:offset + 2]
                    offset += 2
                    distance = ((first & 0xF8) << 5) | second
                    length = (first & 7) + 3
                    if length == 10:
                        extra = 255
                        while extra == 255:
                            if offset == trailer:
                                raise ValueError(f"incomplete extended length at {offset:#x}")
                            extra = data[offset]
                            offset += 1
                            length += extra
                    if not 0 < distance <= len(output) or len(output) + length > IMAGE_LIMIT:
                        raise ValueError(f"out-of-range reference at {offset:#x}")
                    for _ in range(length):
                        output.append(output[-distance])
        if len(output) > IMAGE_LIMIT:
            raise ValueError("decoded image exceeds size limit")
        blocks.append({"container_offset": start, "container_size": size + 2,
                       "image_offset": output_start, "image_size": len(output) - output_start,
                       "stored": stored})
        offset = end
    raise ValueError("stream terminator missing")


def inventory(data):
    if len(data) < RESOURCE_BASE + 16 or not data.startswith(b"PENTAX K-S2\0") or len(data) % 4:
        raise ValueError("expected an aligned K-S2 container with a resource table")
    checksum = sum(word[0] for word in struct.iter_unpack("<I", data)) & 0xFFFFFFFF
    if checksum or data[0x1F6:0x1F8] == bytes(2):
        raise ValueError("invalid container checksum or compression marker")
    count = u32(data, RESOURCE_BASE)
    table_end = RESOURCE_BASE + 16 + 32 * count
    if table_end > len(data):
        raise ValueError("resource directory runs past end of file")
    resources = []
    payload_ranges = []
    for index in range(count):
        entry = RESOURCE_BASE + 16 + 32 * index
        name = data[entry:entry + 24].split(b"\0", 1)[0].decode("ascii", errors="replace")
        offset = RESOURCE_BASE + u32(data, entry + 24)
        size = u32(data, entry + 28)
        if offset < table_end or offset + size > len(data):
            raise ValueError(f"resource {index} outside resource area")
        resources.append({"name": name, "container_offset": offset, "size": size,
                          "sha256": sha256(data[offset:offset + size])})
        if size:
            payload_ranges.append((offset, offset + size))
    payload_ranges.sort()
    if any(end > after for (_, end), (after, _) in zip(payload_ranges, payload_ranges[1:])):
        raise ValueError("overlapping resource entries")
    return checksum, table_end, resources


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("firmware", type=Path)
    parser.add_argument("outdir", type=Path, help="local directory for decoded image and map")
    parser.add_argument("--extract-resources", action="store_true",
                        help="write numbered resource files and map their original names in layout.json")
    args = parser.parse_args()
    source = args.firmware.resolve()
    outputs = ("main.bin", "auxiliary.bin", "layout.json")
    if source in ((args.outdir / name).resolve() for name in outputs):
        parser.error("the output would overwrite the input")
    data = args.firmware.read_bytes()
    checksum, table_end, resources = inventory(data)
    image, blocks, stream_end = decompress(data, HEADER_SIZE, RESOURCE_BASE)
    resource_end = max((entry["container_offset"] + entry["size"] for entry in resources),
                       default=table_end)
    aux_start, aux_size, aux_sum, stream_start, stream_size, stream_sum = struct.unpack_from(
        "<6I", data, 0x90)
    if stream_start != HEADER_SIZE or stream_start + stream_size != stream_end:
        raise ValueError("main stream bounds disagree with header")
    if sum(data[stream_start:stream_end]) != stream_sum:
        raise ValueError("main stream byte sum disagrees with header")
    aux_end = aux_start + aux_size
    if not stream_end <= aux_start < aux_end <= RESOURCE_BASE:
        raise ValueError("auxiliary region outside container bounds")
    auxiliary = data[aux_start:aux_end]
    if sum(auxiliary) != aux_sum:
        raise ValueError("auxiliary byte sum disagrees with header")

    args.outdir.mkdir(parents=True, exist_ok=True)
    if args.extract_resources:
        resource_dir = args.outdir / "resources"
        resource_dir.mkdir(exist_ok=True)
        for index, entry in enumerate(resources):
            path = resource_dir / f"{index:03d}.bin"
            if path.resolve() == source:
                parser.error("a resource output would overwrite the input")
            offset = entry["container_offset"]
            path.write_bytes(data[offset:offset + entry["size"]])
            entry["local_file"] = f"resources/{path.name}"
    (args.outdir / "main.bin").write_bytes(image)
    (args.outdir / "auxiliary.bin").write_bytes(auxiliary)
    images = []
    split = 0x200000
    if len(image) > split and image[split - 16:split] == b"\xff" * 16:
        first, second = image[:split], image[split:]
        if sum(first[:-16]) == u32(data, 0x44):
            images = [{"image_offset": 0, "size": len(first), "sha256": sha256(first)},
                      {"image_offset": split, "size": len(second), "sha256": sha256(second)}]
    manifest = {"container_bytes": len(data), "container_sha256": sha256(data),
                "container_checksum_le32": checksum, "header_words_0x18_0x4c": [
                    f"0x{u32(data, offset):08x}" for offset in range(0x18, 0x50, 4)],
                "stream_start": HEADER_SIZE, "stream_end": stream_end,
                "stream_byte_sum": stream_sum,
                "pre_auxiliary_padding_zero": not any(data[stream_end:aux_start]),
                "auxiliary": {"container_offset": aux_start, "size": aux_size,
                              "byte_sum": aux_sum, "sha256": sha256(auxiliary)},
                "main_bytes": len(image), "main_sha256": sha256(image),
                "main_regions": images,
                "blocks": blocks, "resource_base": RESOURCE_BASE, "resource_table_end": table_end,
                "resources": resources, "resource_end": resource_end,
                "post_resource_padding_zero": not any(data[resource_end:-16]),
                "post_resource_sha256": sha256(data[resource_end:])}
    (args.outdir / "layout.json").write_text(json.dumps(manifest, indent=2) + "\n")


if __name__ == "__main__":
    main()
