"""Physical print size calculation and EXIF/XMP metadata embedding for scanned prints."""

from __future__ import annotations

import json
import os
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from xml.sax.saxutils import quoteattr

from PIL import Image

MM_PER_INCH = 25.4

# Classic analog photo print formats: (short_mm, long_mm, label, max_side_err_mm, max_total_err_mm)
_STANDARD_FORMATS: tuple[tuple[float, float, str, float, float], ...] = (
    (35.0, 45.0, "3.5×4.5 cm", 4.0, 6.0),
    (45.0, 65.0, "4.5×6.5 cm", 4.5, 7.0),
    (60.0, 60.0, "6×6 cm", 5.0, 8.0),
    (60.0, 90.0, "6×9 cm", 6.0, 9.0),
    (70.0, 100.0, "7×10 cm", 5.5, 8.5),
    (88.0, 107.0, "Polaroid", 5.0, 8.0),
    (89.0, 127.0, "9×13 cm", 6.0, 9.5),
    (102.0, 136.0, "10×13 cm", 5.5, 8.5),
    (102.0, 152.0, "10×15 cm", 6.5, 10.0),
    (127.0, 178.0, "13×18 cm", 7.0, 11.0),
    (152.0, 210.0, "15×21 cm", 8.0, 12.0),
    (180.0, 240.0, "18×24 cm", 9.0, 14.0),
    (203.0, 254.0, "20×25 cm", 9.0, 14.0),
)

_XMP_HEADER = b"http://ns.adobe.com/xap/1.0/\x00"
_EXIF_HEADER = b"Exif\x00\x00"


@dataclass(frozen=True)
class PrintDimensions:
    """Physical print dimensions in millimeters (oriented upright) and matched format."""

    width_mm: float
    height_mm: float
    print_format: str


def match_print_format(width_mm: float, height_mm: float) -> str:
    """Match measured mm dimensions to the closest standard analog print format."""
    short_mm = min(width_mm, height_mm)
    long_mm = max(width_mm, height_mm)
    best_label: str | None = None
    best_score = float("inf")

    for std_short, std_long, label, max_side, max_total in _STANDARD_FORMATS:
        d_short = abs(short_mm - std_short)
        d_long = abs(long_mm - std_long)
        total = d_short + d_long
        if d_short <= max_side and d_long <= max_side and total <= max_total and total < best_score:
            best_score = total
            best_label = label

    if best_label is not None:
        return best_label
    return f"{round(short_mm / 10.0, 1):g}×{round(long_mm / 10.0, 1):g} cm"


def measure_print(
    width_px: float,
    height_px: float,
    dpi: int,
    quarter_turns: int = 0,
) -> PrintDimensions:
    """Compute upright physical print size in mm from pixel crop size and scan DPI."""
    safe_dpi = max(1, int(dpi))
    if quarter_turns % 2 == 1:
        width_px, height_px = height_px, width_px
    width_mm = round((float(width_px) / safe_dpi) * MM_PER_INCH, 1)
    height_mm = round((float(height_px) / safe_dpi) * MM_PER_INCH, 1)
    return PrintDimensions(
        width_mm=width_mm,
        height_mm=height_mm,
        print_format=match_print_format(width_mm, height_mm),
    )


def build_photo_exif(dpi: int, meta: dict[str, Any]) -> bytes:
    """Build standard EXIF bytes without touching ImageDescription (reserved for captions)."""
    exif = Image.Exif()
    exif[0x0131] = "Stykowka"  # Software
    exif[0x011A] = float(dpi)  # XResolution
    exif[0x011B] = float(dpi)  # YResolution
    exif[0x0128] = 2  # ResolutionUnit = inches

    comment_payload = {
        "print_mm": [meta["print_width_mm"], meta["print_height_mm"]],
        "print_format": meta["print_format"],
        "dpi": int(dpi),
        "batch_id": meta["batch_id"],
        "sheet_id": meta["sheet_id"],
        "photo_id": meta["photo_id"],
        "side": meta.get("side", "front"),
        "margins_trimmed": bool(meta.get("margins_trimmed", False)),
    }
    # EXIF 2.3 UserComment inside ExifIFD (0x8769) with ASCII prefix.
    comment_json = json.dumps(comment_payload, ensure_ascii=True, separators=(",", ":"))
    exif.get_ifd(0x8769)[0x9286] = b"ASCII\x00\x00\x00" + comment_json.encode("ascii")
    return exif.tobytes()


def build_photo_xmp(dpi: int, meta: dict[str, Any]) -> bytes:
    """Build a self-contained UTF-8 XMP packet with Stykówka physical print metadata."""
    attrs = [
        ("stykowka:PrintWidthMM", f"{meta['print_width_mm']:.1f}"),
        ("stykowka:PrintHeightMM", f"{meta['print_height_mm']:.1f}"),
        ("stykowka:PrintFormat", str(meta["print_format"])),
        ("stykowka:ScanDPI", str(int(dpi))),
        ("stykowka:BatchId", str(meta["batch_id"])),
        ("stykowka:BatchSlug", str(meta.get("batch_slug", ""))),
        ("stykowka:SheetId", str(meta["sheet_id"])),
        ("stykowka:PhotoId", str(meta["photo_id"])),
        ("stykowka:Side", str(meta.get("side", "front"))),
        ("stykowka:MarginsTrimmed", "true" if meta.get("margins_trimmed") else "false"),
    ]
    attr_xml = " ".join(f"{k}={quoteattr(v)}" for k, v in attrs)
    packet = (
        '<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>'
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        '<rdf:Description rdf:about="" '
        'xmlns:stykowka="http://ns.stykowka.local/1.0/" '
        f"{attr_xml}/>"
        "</rdf:RDF>"
        "</x:xmpmeta>"
        '<?xpacket end="w"?>'
    )
    return packet.encode("utf-8")


def inject_jpeg_metadata(path: Path, *, exif_bytes: bytes, xmp_bytes: bytes) -> None:
    """Losslessly replace/inject EXIF and XMP APP1 segments in an existing JPEG file."""
    data = path.read_bytes()
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        raise ValueError(f"{path} is not a valid JPEG file")

    pos = 2
    n = len(data)
    head_segments: list[bytes] = []
    rest_start = pos

    # Walk JPEG marker segments until SOS (0xFFDA), keeping APP0 first and dropping old EXIF/XMP APP1.
    other_segments: list[bytes] = []
    while pos < n - 1 and data[pos] == 0xFF:
        marker = data[pos + 1]
        if marker == 0xDA:  # Start of Scan — compressed image data starts here
            rest_start = pos
            break
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            other_segments.append(data[pos : pos + 2])
            pos += 2
            continue
        if pos + 4 > n:
            rest_start = pos
            break
        seg_len = struct.unpack(">H", data[pos + 2 : pos + 4])[0]
        seg_end = pos + 2 + seg_len
        if seg_end > n:
            rest_start = pos
            break
        segment = data[pos:seg_end]
        payload = data[pos + 4 : seg_end]
        if marker == 0xE0:  # APP0 (JFIF) — keep at top right after SOI
            head_segments.append(segment)
        elif marker == 0xE1 and (payload.startswith(_EXIF_HEADER) or payload.startswith(_XMP_HEADER)):
            pass  # Replace old EXIF/XMP cleanly
        else:
            other_segments.append(segment)
        pos = seg_end
        rest_start = pos

    # Build fresh APP1 segments (EXIF already includes 'Exif\0\0' from Pillow's Exif.tobytes()).
    exif_payload = exif_bytes if exif_bytes.startswith(_EXIF_HEADER) else (_EXIF_HEADER + exif_bytes)
    exif_seg = b"\xff\xe1" + struct.pack(">H", len(exif_payload) + 2) + exif_payload

    xmp_payload = _XMP_HEADER + xmp_bytes
    xmp_seg = b"\xff\xe1" + struct.pack(">H", len(xmp_payload) + 2) + xmp_payload

    out = b"".join([b"\xff\xd8", *head_segments, exif_seg, xmp_seg, *other_segments, data[rest_start:]])
    tmp = path.with_suffix(".meta.tmp.jpg")
    tmp.write_bytes(out)
    try:
        os.chmod(tmp, 0o644)
    except OSError:
        pass
    tmp.replace(path)
