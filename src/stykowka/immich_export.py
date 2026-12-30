"""Lossless EXIF/XMP AI metadata enrichment (03_ready/) and Immich Archive uploader."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape, quoteattr

from PIL import Image
import yaml

from stykowka.printmeta import inject_jpeg_metadata

DEFAULT_CONFIG_PATH = Path.home() / ".config" / "stykowka" / "config.yaml"


def load_user_config(config_path: Path | None = None) -> dict[str, Any]:
    """Load optional YAML config from --config, STYKOWKA_CONFIG, or ~/.config/stykowka/config.yaml."""
    env_path = os.environ.get("STYKOWKA_CONFIG")
    path = config_path or (Path(env_path).expanduser() if env_path else DEFAULT_CONFIG_PATH)
    if not path.exists():
        return {}
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    return loaded if isinstance(loaded, dict) else {}


def _load_env_file(env_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not env_path.exists():
        return values
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        values[k.strip()] = v.strip().strip('"').strip("'")
    return values


def _flatten_controlled_tags(cfg: dict[str, Any]) -> set[str]:
    raw = (cfg.get("ai") or {}).get("controlled_tags")
    if isinstance(raw, list):
        return {str(t).strip() for t in raw if str(t).strip()}
    if isinstance(raw, dict):
        out: set[str] = set()
        for group in raw.values():
            if isinstance(group, list):
                out.update(str(t).strip() for t in group if str(t).strip())
        return out
    return set()


def _deg_to_dms_rationals(decimal_deg: float) -> tuple[float, float, float]:
    val = abs(float(decimal_deg))
    deg = int(val)
    rem_min = (val - deg) * 60.0
    minutes = int(rem_min)
    seconds = round((rem_min - minutes) * 60.0, 2)
    return (float(deg), float(minutes), float(seconds))


def _iso_to_exif_dt(iso_str: str) -> str:
    clean = iso_str.replace("Z", "+00:00")
    dt = datetime.fromisoformat(clean)
    return dt.strftime("%Y:%m:%d %H:%M:%S")


def build_enriched_exif(
    *,
    dpi: int,
    base_meta: dict[str, Any],
    ai_entry: dict[str, Any],
) -> bytes:
    """Build standard EXIF bytes with DateTimeOriginal, GPS, and Stykówka UserComment."""
    exif = Image.Exif()
    exif[0x0131] = "Stykowka"
    exif[0x011A] = float(dpi)
    exif[0x011B] = float(dpi)
    exif[0x0128] = 2

    iso_dt = ai_entry.get("date_iso")
    exif_ifd = exif.get_ifd(0x8769)
    if iso_dt:
        exif_dt = _iso_to_exif_dt(iso_dt)
        exif[0x0132] = exif_dt  # DateTime
        exif_ifd[0x9003] = exif_dt  # DateTimeOriginal
        exif_ifd[0x9004] = exif_dt  # DateTimeDigitized

    lat = ai_entry.get("latitude")
    lon = ai_entry.get("longitude")
    if lat is not None and lon is not None:
        gps_ifd = exif.get_ifd(0x8825)
        gps_ifd[0x0001] = "N" if float(lat) >= 0 else "S"
        gps_ifd[0x0002] = _deg_to_dms_rationals(float(lat))
        gps_ifd[0x0003] = "E" if float(lon) >= 0 else "W"
        gps_ifd[0x0004] = _deg_to_dms_rationals(float(lon))

    comment_payload = {
        **base_meta,
        "date_precision": ai_entry.get("date_precision", "estimated"),
    }
    if ai_entry.get("ai_model"):
        comment_payload["ai_model"] = str(ai_entry["ai_model"])
    comment_json = json.dumps(comment_payload, ensure_ascii=True, separators=(",", ":"))
    exif_ifd[0x9286] = b"ASCII\x00\x00\x00" + comment_json.encode("ascii")
    return exif.tobytes()


def build_enriched_xmp(
    *,
    dpi: int,
    base_meta: dict[str, Any],
    ai_entry: dict[str, Any],
) -> bytes:
    """Build UTF-8 XMP packet with description, tags, location, and print dimensions."""
    attrs: list[tuple[str, str]] = [
        ("stykowka:ScanDPI", str(int(dpi))),
        ("stykowka:PhotoId", str(base_meta.get("photo_id", ""))),
        ("stykowka:BatchId", str(base_meta.get("batch_id", ""))),
        ("stykowka:SheetId", str(base_meta.get("sheet_id", ""))),
        ("stykowka:Side", str(base_meta.get("side", "front"))),
        ("stykowka:DatePrecision", str(ai_entry.get("date_precision", "estimated"))),
    ]
    if ai_entry.get("ai_model"):
        attrs.append(("stykowka:AiModel", str(ai_entry["ai_model"])))
    if base_meta.get("print_mm"):
        attrs.append(("stykowka:PrintWidthMM", f"{base_meta['print_mm'][0]:.1f}"))
        attrs.append(("stykowka:PrintHeightMM", f"{base_meta['print_mm'][1]:.1f}"))
    if base_meta.get("print_format"):
        attrs.append(("stykowka:PrintFormat", str(base_meta["print_format"])))
    if ai_entry.get("country"):
        attrs.append(("photoshop:Country", str(ai_entry["country"])))
    if ai_entry.get("city"):
        attrs.append(("photoshop:City", str(ai_entry["city"])))
    if ai_entry.get("location_name"):
        attrs.append(("Iptc4xmpCore:Location", str(ai_entry["location_name"])))
    if ai_entry.get("date_iso"):
        attrs.append(("xmp:CreateDate", str(ai_entry["date_iso"])))

    attr_xml = " ".join(f"{k}={quoteattr(v)}" for k, v in attrs)

    children: list[str] = []
    desc = (ai_entry.get("description") or ai_entry.get("description_pl") or "").strip()
    if desc:
        children.append(
            '<dc:description><rdf:Alt>'
            f'<rdf:li xml:lang="x-default">{escape(desc)}</rdf:li>'
            '</rdf:Alt></dc:description>'
        )

    tags = [str(t).strip() for t in (ai_entry.get("tags") or []) if str(t).strip()]
    if tags:
        items = "".join(f"<rdf:li>{escape(t)}</rdf:li>" for t in tags)
        children.append(f"<dc:subject><rdf:Bag>{items}</rdf:Bag></dc:subject>")

    children_xml = "".join(children)
    packet = (
        '<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>'
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        '<rdf:Description rdf:about="" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns:xmp="http://ns.adobe.com/xap/1.0/" '
        'xmlns:photoshop="http://ns.adobe.com/photoshop/1.0/" '
        'xmlns:Iptc4xmpCore="http://iptc.org/std/Iptc4xmpCore/1.0/xmlns/" '
        'xmlns:stykowka="http://ns.stykowka.local/1.0/" '
        f"{attr_xml}>"
        f"{children_xml}"
        "</rdf:Description>"
        "</rdf:RDF>"
        "</x:xmpmeta>"
        '<?xpacket end="w"?>'
    )
    return packet.encode("utf-8")


def _extract_existing_meta(jpg_path: Path) -> tuple[int, dict[str, Any]]:
    with Image.open(jpg_path) as im:
        dpi_info = im.info.get("dpi")
        dpi = int(round(dpi_info[0])) if dpi_info and dpi_info[0] >= 50 else 600
        exif = im.getexif()
        uc = exif.get_ifd(0x8769).get(0x9286)
        if isinstance(uc, bytes) and uc.startswith(b"ASCII\x00\x00\x00"):
            try:
                return dpi, json.loads(uc[8:].decode("ascii"))
            except Exception:
                pass
    return dpi, {"photo_id": jpg_path.stem}


def enrich_batch_to_ready(
    batch_dir: Path,
    ai_metadata_path: Path,
    *,
    default_ai_model: str = "",
) -> list[tuple[Path, dict[str, Any]]]:
    """Copy 02_photos/*.jpg to 03_ready/ and losslessly inject AI EXIF+XMP."""
    data = json.loads(ai_metadata_path.read_text(encoding="utf-8"))
    entries_by_id = {e["photo_id"]: e for e in data["photos"]}
    photos_dir = batch_dir / "02_photos"
    ready_dir = batch_dir / "03_ready"
    ready_dir.mkdir(parents=True, exist_ok=True)

    outputs: list[tuple[Path, dict[str, Any]]] = []
    for src in sorted(photos_dir.glob("*.jpg")):
        if src.stem.endswith("_back"):
            continue
        entry = entries_by_id.get(src.stem)
        if not entry:
            continue
        if default_ai_model and not entry.get("ai_model"):
            entry = {**entry, "ai_model": default_ai_model}
        dst = ready_dir / src.name
        shutil.copy2(src, dst)
        dpi, base_meta = _extract_existing_meta(src)
        exif_bytes = build_enriched_exif(dpi=dpi, base_meta=base_meta, ai_entry=entry)
        xmp_bytes = build_enriched_xmp(dpi=dpi, base_meta=base_meta, ai_entry=entry)
        inject_jpeg_metadata(dst, exif_bytes=exif_bytes, xmp_bytes=xmp_bytes)
        outputs.append((dst, entry))
    return outputs


class ImmichClient:
    """Minimal zero-dependency Immich REST API client."""

    def __init__(self, base_url: str, api_key: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key

    def _request(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        url = f"{self.base_url}{path}"
        headers = {"x-api-key": self.api_key, "Accept": "application/json"}
        data: bytes | None = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read()
            return json.loads(raw.decode("utf-8")) if raw else None

    def set_storage_template(self, template: str = "{{album}}/{{filename}}") -> dict[str, Any]:
        cfg = self._request("GET", "/api/system-config")
        cfg["storageTemplate"]["enabled"] = True
        cfg["storageTemplate"]["template"] = template
        return self._request("PUT", "/api/system-config", cfg)

    def upload_asset(self, file_path: Path, *, photo_id: str, date_iso: str) -> str:
        boundary = f"----StykowkaBoundary{os.urandom(8).hex()}"
        mtime_iso = date_iso or datetime.now(timezone.utc).isoformat()
        fields = {
            "deviceAssetId": photo_id,
            "deviceId": "stykowka",
            "fileCreatedAt": mtime_iso,
            "fileModifiedAt": mtime_iso,
        }
        parts: list[bytes] = []
        for k, v in fields.items():
            parts.append(
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{k}"\r\n\r\n'
                f"{v}\r\n".encode("utf-8")
            )
        file_bytes = file_path.read_bytes()
        parts.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="assetData"; filename="{file_path.name}"\r\n'
            f"Content-Type: image/jpeg\r\n\r\n".encode("utf-8")
            + file_bytes
            + b"\r\n"
        )
        parts.append(f"--{boundary}--\r\n".encode("utf-8"))
        payload = b"".join(parts)

        req = urllib.request.Request(
            f"{self.base_url}/api/assets",
            data=payload,
            headers={
                "x-api-key": self.api_key,
                "Accept": "application/json",
                "Content-Type": f"multipart/form-data; boundary={boundary}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=120) as resp:
            res = json.loads(resp.read().decode("utf-8"))
        return str(res["id"])

    def update_asset(
        self,
        asset_id: str,
        *,
        description: str | None = None,
        date_iso: str | None = None,
        latitude: float | None = None,
        longitude: float | None = None,
    ) -> None:
        payload: dict[str, Any] = {}
        if description is not None:
            payload["description"] = description
        if date_iso is not None:
            payload["dateTimeOriginal"] = date_iso
        if latitude is not None and longitude is not None:
            payload["latitude"] = float(latitude)
            payload["longitude"] = float(longitude)
        if payload:
            self._request("PUT", f"/api/assets/{asset_id}", payload)

    def ensure_album(self, album_name: str, description: str = "") -> str:
        albums = self._request("GET", "/api/albums") or []
        for a in albums:
            if a.get("albumName") == album_name:
                return str(a["id"])
        created = self._request(
            "POST",
            "/api/albums",
            {"albumName": album_name, "description": description},
        )
        return str(created["id"])

    def add_assets_to_album(self, album_id: str, asset_ids: list[str]) -> None:
        if asset_ids:
            self._request("PUT", f"/api/albums/{album_id}/assets", {"ids": asset_ids})

    def ensure_tags(self, tag_names: set[str]) -> dict[str, str]:
        existing = self._request("GET", "/api/tags") or []
        by_name = {t["value"]: t["id"] for t in existing}
        for name in sorted(tag_names):
            if name not in by_name:
                try:
                    created = self._request("POST", "/api/tags", {"name": name})
                    by_name[created["value"]] = created["id"]
                except urllib.error.HTTPError:
                    pass
        return by_name

    def tag_assets(self, tag_id: str, asset_ids: list[str]) -> None:
        if asset_ids:
            try:
                self._request("PUT", f"/api/tags/{tag_id}/assets", {"ids": asset_ids})
            except urllib.error.HTTPError:
                # Immich may already have attached tags from XMP dc:subject during upload.
                pass

    def run_storage_migration(self) -> None:
        self._request("PUT", "/api/jobs/storageTemplateMigration", {"command": "start", "force": False})


def main() -> None:
    parser = argparse.ArgumentParser(description="Enrich batch JPGs losslessly and upload to Immich.")
    parser.add_argument("--config", type=Path, default=None, help="Path to config.yaml (default: ~/.config/stykowka/config.yaml)")
    parser.add_argument("--batch-dir", type=Path, required=True)
    parser.add_argument("--ai-json", type=Path, required=True)
    parser.add_argument("--immich-url", default="")
    parser.add_argument("--immich-key", default="")
    parser.add_argument("--set-template", action="store_true")
    parser.add_argument("--skip-upload", action="store_true")
    args = parser.parse_args()

    cfg = load_user_config(args.config)
    immich_cfg = cfg.get("immich") or {}
    ai_cfg = cfg.get("ai") or {}
    env_vals: dict[str, str] = {}
    if immich_cfg.get("api_env_file"):
        env_vals = _load_env_file(Path(str(immich_cfg["api_env_file"])).expanduser())

    immich_url = args.immich_url or os.environ.get("IMMICH_URL") or env_vals.get("IMMICH_URL") or str(immich_cfg.get("url") or "")
    immich_key = args.immich_key or os.environ.get("IMMICH_API_KEY") or env_vals.get("IMMICH_API_KEY") or ""
    storage_template = str(immich_cfg.get("storage_template") or "{{album}}/{{filename}}")
    default_ai_model = str(ai_cfg.get("model") or "")
    allowed_tags = _flatten_controlled_tags(cfg)

    meta_doc = json.loads(args.ai_json.read_text(encoding="utf-8"))
    enriched = enrich_batch_to_ready(args.batch_dir, args.ai_json, default_ai_model=default_ai_model)
    print(f"Enriched {len(enriched)} photos into {args.batch_dir / '03_ready'}")

    if allowed_tags:
        unknown = sorted({
            str(t).strip()
            for _, entry in enriched
            for t in (entry.get("tags") or [])
            if str(t).strip() and str(t).strip() not in allowed_tags
        })
        if unknown:
            print(f"Note: tags outside config controlled_tags: {', '.join(unknown)}")

    if args.skip_upload:
        return
    if not immich_url or not immich_key:
        raise SystemExit("IMMICH_URL and IMMICH_API_KEY are required for upload (via args, env, or config api_env_file)")

    client = ImmichClient(immich_url, immich_key)
    if args.set_template:
        client.set_storage_template(storage_template)
        print(f"Enabled Immich storage template: {storage_template}")

    album_name = meta_doc["album_name"]
    album_desc = meta_doc.get("album_description", "")
    album_id = client.ensure_album(album_name, album_desc)

    all_tags: set[str] = set()
    for _, entry in enriched:
        for t in entry.get("tags") or []:
            all_tags.add(str(t).strip())
    tag_ids = client.ensure_tags(all_tags)
    tag_to_assets: dict[str, list[str]] = {}

    asset_ids: list[str] = []
    for jpg_path, entry in enriched:
        aid = client.upload_asset(jpg_path, photo_id=entry["photo_id"], date_iso=entry.get("date_iso", ""))
        client.update_asset(
            aid,
            description=entry.get("description") or entry.get("description_pl"),
            date_iso=entry.get("date_iso"),
            latitude=entry.get("latitude"),
            longitude=entry.get("longitude"),
        )
        asset_ids.append(aid)
        for t in entry.get("tags") or []:
            tid = tag_ids.get(str(t).strip())
            if tid:
                tag_to_assets.setdefault(tid, []).append(aid)

    client.add_assets_to_album(album_id, asset_ids)
    for tid, aids in tag_to_assets.items():
        client.tag_assets(tid, aids)

    if args.set_template:
        client.run_storage_migration()
    print(f"Uploaded & organized {len(asset_ids)} photos into album '{album_name}' ({album_id})")


if __name__ == "__main__":
    main()
