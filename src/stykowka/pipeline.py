"""Core production-line scanning, auto-split, JPG 4:4:4 export, and back pairing."""

from __future__ import annotations

import logging
import os
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np
import yaml
from PIL import Image

from stykowka.config import Settings
from stykowka.db import FactoryDB, now_iso
from stykowka.detector import (
    DetectedRegion,
    DetectorConfig,
    OpenCvPhotoDetector,
    apply_quarter_turns,
    crop_rotated_rect,
    pair_back_regions,
    resize_max_edge,
    upright_crop,
)
from stykowka.orient import PhotoOrientator
from stykowka.printmeta import (
    PrintDimensions,
    build_photo_exif,
    build_photo_xmp,
    inject_jpeg_metadata,
    measure_print,
)
from stykowka.scanner import SaneScanner, ScannerDevice, ScannerError

logger = logging.getLogger(__name__)

_PROBE_TTL_S = 60.0
_BUSY_RETRIES = 3
_BUSY_DELAY_S = 1.5

# Allow large 600-1200 DPI flatbed images without DecompressionBombError.
Image.MAX_IMAGE_PIXELS = 400_000_000


def save_jpg_444(
    rgb: np.ndarray,
    path: Path,
    *,
    quality: int = 98,
    dpi: int = 600,
    photo_meta: dict[str, Any] | None = None,
) -> None:
    """Save RGB numpy array as full-chroma 4:4:4 baseline JPEG with DPI and optional EXIF/XMP."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp.jpg")
    save_kwargs: dict[str, Any] = {
        "format": "JPEG",
        "quality": quality,
        "subsampling": 0,  # 4:4:4: zero chroma subsampling!
        "optimize": False,
        "dpi": (dpi, dpi),
    }
    if photo_meta is not None:
        save_kwargs["exif"] = build_photo_exif(dpi, photo_meta)
        save_kwargs["xmp"] = build_photo_xmp(dpi, photo_meta)
    Image.fromarray(rgb, mode="RGB").save(tmp, **save_kwargs)
    try:
        os.chmod(tmp, 0o644)
    except OSError:
        pass
    tmp.replace(path)


def save_preview_jpg(rgb: np.ndarray, path: Path, *, max_edge: int, quality: int = 86) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    resized = resize_max_edge(rgb, max_edge)
    tmp = path.with_suffix(".tmp.jpg")
    Image.fromarray(resized, mode="RGB").save(
        tmp,
        format="JPEG",
        quality=quality,
        subsampling=0,
    )
    tmp.replace(path)


def load_rgb(path: Path) -> np.ndarray:
    with Image.open(path) as im:
        return np.asarray(im.convert("RGB"))


class FactoryEngine:
    """Coordinates the scanner, background capture jobs, OpenCV splitting, and exports."""

    def __init__(self, settings: Settings, db: FactoryDB, scanner: SaneScanner | None = None) -> None:
        self.settings = settings
        self.db = db
        self.scanner = scanner or SaneScanner()
        self.orientator = PhotoOrientator(
            settings.resolved_orient_model_path,
            min_confidence=settings.orient_min_confidence,
        )
        if self.orientator.available:
            threading.Thread(
                target=self.orientator._ensure_session,
                name="orient-warmup",
                daemon=True,
            ).start()
        self._state_lock = threading.Lock()
        self._device_lock = threading.Lock()
        self._probe_cache: tuple[float, bool, str, list[ScannerDevice]] | None = None

        self._phase: str = "idle"  # idle | scanning_front | scanning_back | processing
        self._phase_message: str = "Ready"
        self._phase_started_at: float | None = None
        self._last_event_id: int = 0
        self._last_ok: bool | None = None
        self._last_warning: bool = False
        self._last_photo_count: int | None = None
        self._last_message: str = ""
        self._last_sheet_id: str | None = None
        self._last_action: str | None = None  # front | back | import

    def _photo_meta(
        self,
        batch: dict[str, Any],
        sheet_id: str,
        photo_id: str,
        dims: PrintDimensions,
        *,
        side: str = "front",
        margins_trimmed: bool | None = None,
    ) -> dict[str, Any]:
        return {
            "print_width_mm": dims.width_mm,
            "print_height_mm": dims.height_mm,
            "print_format": dims.print_format,
            "batch_id": batch["id"],
            "batch_slug": batch["slug"],
            "sheet_id": sheet_id,
            "photo_id": photo_id,
            "side": side,
            "margins_trimmed": bool(batch["trim_margins"]) if margins_trimmed is None else bool(margins_trimmed),
        }

    def backfill_print_metadata(self) -> int:
        """Populate physical print size in DB and losslessly inject EXIF/XMP into existing crops."""
        missing = self.db.list_photos_missing_print_meta()
        if not missing:
            return 0
        updated_count = 0
        batches_cache: dict[str, dict[str, Any] | None] = {}
        sheets_cache: dict[str, dict[str, Any] | None] = {}

        for photo in missing:
            bid = photo["batch_id"]
            sid = photo["sheet_id"]
            if bid not in batches_cache:
                batches_cache[bid] = self.db.get_batch(bid)
            if sid not in sheets_cache:
                sheets_cache[sid] = self.db.get_sheet(sid)
            batch = batches_cache[bid]
            sheet = sheets_cache[sid]
            if not batch or not sheet:
                continue

            dpi = int(sheet["front_dpi"])
            dims = measure_print(photo["width"], photo["height"], dpi, photo["quarter_turns"])
            self.db.update_photo_print_meta(
                photo["id"],
                print_width_mm=dims.width_mm,
                print_height_mm=dims.height_mm,
                print_format=dims.print_format,
            )
            crop_file = self.settings.data_dir / photo["crop_path"]
            if crop_file.is_file():
                meta = self._photo_meta(batch, sid, photo["id"], dims, side="front")
                try:
                    inject_jpeg_metadata(
                        crop_file,
                        exif_bytes=build_photo_exif(dpi, meta),
                        xmp_bytes=build_photo_xmp(dpi, meta),
                    )
                except Exception as exc:
                    logger.warning("Could not inject metadata into %s: %s", crop_file, exc)

            if photo.get("back_crop_path") and photo.get("back_width") and photo.get("back_height"):
                back_file = self.settings.data_dir / photo["back_crop_path"]
                back_dpi = int(sheet.get("back_dpi") or self.settings.back_dpi)
                if back_file.is_file():
                    back_dims = measure_print(photo["back_width"], photo["back_height"], back_dpi, 0)
                    back_meta = self._photo_meta(
                        batch, sid, photo["id"], back_dims, side="back", margins_trimmed=False
                    )
                    try:
                        inject_jpeg_metadata(
                            back_file,
                            exif_bytes=build_photo_exif(back_dpi, back_meta),
                            xmp_bytes=build_photo_xmp(back_dpi, back_meta),
                        )
                    except Exception as exc:
                        logger.warning("Could not inject metadata into %s: %s", back_file, exc)
            updated_count += 1

        if updated_count:
            logger.info("Backfilled physical print metadata for %d existing photos", updated_count)
        return updated_count

    # ---- Batch helpers ----

    def batch_dir(self, batch: dict[str, Any]) -> Path:
        return self.settings.batches_dir / batch["slug"]

    def write_batch_yaml(self, batch: dict[str, Any]) -> None:
        bdir = self.batch_dir(batch)
        (bdir / "01_raw_sheets").mkdir(parents=True, exist_ok=True)
        (bdir / "02_photos").mkdir(parents=True, exist_ok=True)
        (bdir / ".thumbs").mkdir(parents=True, exist_ok=True)
        people = [
            item.strip()
            for part in (batch.get("people_hint") or "").replace("\n", ",").split(",")
            for item in [part]
            if item.strip()
        ]
        payload = {
            "id": batch["id"],
            "slug": batch["slug"],
            "name": batch["name"],
            "batch_type": batch.get("batch_type") or "album",
            "description": batch["description"],
            "era_hint": batch["era_hint"],
            "location_hint": batch["location_hint"],
            "people": people,
            "trim_margins": bool(batch["trim_margins"]),
            "auto_orient": bool(batch.get("auto_orient", 1)),
            "front_dpi": int(batch["front_dpi"]),
            "created_at": batch["created_at"],
        }
        photo_notes: dict[str, dict[str, Any]] = {}
        for photo in self.db.list_photos_for_batch(batch["id"]):
            p_people = [
                item.strip()
                for part in (photo.get("people_hint") or "").replace("\n", ",").split(",")
                for item in [part]
                if item.strip()
            ]
            entry: dict[str, Any] = {}
            if p_people:
                entry["people"] = p_people
            if (photo.get("date_hint") or "").strip():
                entry["date_hint"] = str(photo["date_hint"]).strip()
            if (photo.get("location_hint") or "").strip():
                entry["location_hint"] = str(photo["location_hint"]).strip()
            if (photo.get("note") or "").strip():
                entry["note"] = str(photo["note"]).strip()
            if entry:
                photo_notes[photo["id"]] = entry
        if photo_notes:
            payload["photos"] = photo_notes
        yaml_path = bdir / "batch.yaml"
        tmp_path = bdir / ".batch.yaml.tmp"
        tmp_path.write_text(
            yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
        try:
            os.chmod(tmp_path, 0o644)
        except OSError:
            pass
        tmp_path.replace(yaml_path)

    def create_batch(self, **kwargs: Any) -> dict[str, Any]:
        batch = self.db.create_batch(**kwargs)
        self.write_batch_yaml(batch)
        return batch

    def update_batch(self, batch_id: str, **kwargs: Any) -> dict[str, Any] | None:
        batch = self.db.update_batch(batch_id, **kwargs)
        if batch:
            self.write_batch_yaml(batch)
        return batch

    # ---- Scanner status & probing ----

    def _probe_scanner(self, force: bool = False) -> tuple[bool, str, list[ScannerDevice]]:
        now = time.monotonic()
        if not force and self._probe_cache and (now - self._probe_cache[0]) < _PROBE_TTL_S:
            _, found, msg, devices = self._probe_cache
            return found, msg, devices

        # Never block HTTP status polling while a scan holds the USB device.
        if not self._device_lock.acquire(blocking=False):
            if self._probe_cache:
                _, found, msg, devices = self._probe_cache
                return found, msg, devices
            return True, "Scanner busy", []

        try:
            devices = self.scanner.list_devices()
            if devices:
                result = (True, devices[0].description, devices)
            else:
                result = (False, "No USB scanner detected", [])
        except ScannerError as exc:
            result = (False, str(exc), [])
        finally:
            self._device_lock.release()

        self._probe_cache = (time.monotonic(), *result)
        return result

    def status(self, force_probe: bool = False) -> dict[str, Any]:
        found, scanner_msg, devices = self._probe_scanner(force=force_probe)
        with self._state_lock:
            elapsed = (
                round(time.monotonic() - self._phase_started_at, 1)
                if self._phase_started_at is not None
                else None
            )
            return {
                "phase": self._phase,
                "phase_message": self._phase_message,
                "elapsed_s": elapsed,
                "scanner_found": found,
                "scanner_message": scanner_msg,
                "devices": [{"name": d.name, "description": d.description} for d in devices],
                "auto_orient_available": self.orientator.available,
                "last_event_id": self._last_event_id,
                "last_ok": self._last_ok,
                "last_warning": self._last_warning,
                "last_photo_count": self._last_photo_count,
                "last_message": self._last_message,
                "last_sheet_id": self._last_sheet_id,
                "last_action": self._last_action,
                "stats": self.db.stats(),
            }

    def _begin_job(self, phase: str, message: str) -> None:
        with self._state_lock:
            if self._phase != "idle":
                raise RuntimeError("A scan or processing job is already running")
            self._phase = phase
            self._phase_message = message
            self._phase_started_at = time.monotonic()

    def _set_phase(self, phase: str, message: str) -> None:
        with self._state_lock:
            self._phase = phase
            self._phase_message = message

    def _finish_job(
        self,
        *,
        ok: bool,
        message: str,
        sheet_id: str | None = None,
        action: str | None = None,
        photo_count: int | None = None,
        warning: bool = False,
    ) -> None:
        with self._state_lock:
            self._phase = "idle"
            self._phase_message = "Ready"
            self._phase_started_at = None
            self._last_event_id += 1
            self._last_ok = ok
            self._last_warning = warning
            self._last_photo_count = photo_count
            self._last_message = message
            if sheet_id is not None:
                self._last_sheet_id = sheet_id
            self._last_action = action

    # ---- Capture helpers ----

    def _scan_to_temp_image(self, dpi: int) -> tuple[np.ndarray, str]:
        if not self._device_lock.acquire(timeout=30.0):
            raise ScannerError("Scanner is busy")
        try:
            with tempfile.TemporaryDirectory(prefix="photo_scan_") as tmpdir:
                capture_path = Path(tmpdir) / "capture.pnm"
                last_exc: Exception | None = None
                for attempt in range(1, _BUSY_RETRIES + 1):
                    try:
                        t0 = time.perf_counter()
                        used_device = self.scanner.scan(
                            destination=capture_path,
                            resolution_dpi=dpi,
                            device_name=self.settings.device_name,
                            mode="Color",
                        )
                        t1 = time.perf_counter()
                        rgb = load_rgb(capture_path)
                        t2 = time.perf_counter()
                        logger.info(
                            "Captured %dx%d @ %d DPI in %.2fs (load %.2fs)",
                            rgb.shape[1],
                            rgb.shape[0],
                            dpi,
                            t1 - t0,
                            t2 - t1,
                        )
                        return rgb, used_device
                    except ScannerError as exc:
                        last_exc = exc
                        err_lower = str(exc).lower()
                        retryable = (
                            "busy" in err_lower
                            or "invalid argument" in err_lower
                            or "not found" in err_lower
                        )
                        if not retryable or attempt == _BUSY_RETRIES:
                            self._probe_cache = None
                            raise
                        logger.info("Scanner error (%s), retrying (%s/%s)", exc, attempt, _BUSY_RETRIES)
                        time.sleep(_BUSY_DELAY_S)
                assert last_exc is not None
                raise last_exc
        finally:
            self._device_lock.release()

    # ---- Front sheet pipeline ----

    def start_scan_front(
        self,
        batch_id: str,
        dpi: int | None = None,
        trim_margins: bool | None = None,
    ) -> None:
        batch = self.db.get_batch(batch_id)
        if batch is None:
            raise KeyError(f"Batch {batch_id} not found")
        resolved_dpi = dpi or int(batch["front_dpi"]) or self.settings.front_dpi
        use_trim = bool(batch["trim_margins"]) if trim_margins is None else bool(trim_margins)
        self._begin_job("scanning_front", f"Scanning front ({resolved_dpi} DPI)…")

        def worker() -> None:
            try:
                rgb, _dev = self._scan_to_temp_image(resolved_dpi)
                self._set_phase("processing", "Detecting, straightening, and saving JPG 4:4:4…")
                t_proc = time.perf_counter()
                sheet_id, count = self._ingest_front_rgb(batch, rgb, resolved_dpi, trim_margins=use_trim)
                logger.info("Processed %s (%d photos) in %.2fs", sheet_id, count, time.perf_counter() - t_proc)
                warn = count == 0
                msg = (
                    f"Saved sheet {sheet_id} — no photos detected! Check lid or use Edit crops."
                    if warn
                    else f"Saved sheet {sheet_id} — detected {count} {'photo' if count == 1 else 'photos'}"
                )
                self._finish_job(
                    ok=True,
                    warning=warn,
                    photo_count=count,
                    message=msg,
                    sheet_id=sheet_id,
                    action="front",
                )
            except Exception as exc:
                logger.exception("Front scan failed")
                self._finish_job(ok=False, message=f"Scan failed: {exc}", action="front")

        threading.Thread(target=worker, name="scan-front", daemon=True).start()

    def import_front_file(self, batch_id: str, source_path: Path, dpi: int | None = None) -> dict[str, Any]:
        batch = self.db.get_batch(batch_id)
        if batch is None:
            raise KeyError(f"Batch {batch_id} not found")
        resolved_dpi = dpi or int(batch["front_dpi"]) or self.settings.front_dpi
        with Image.open(source_path) as im:
            im_dpi = im.info.get("dpi")
            if dpi is None and im_dpi and im_dpi[0] >= 50:
                resolved_dpi = int(round(im_dpi[0]))
            rgb = np.asarray(im.convert("RGB"))
        sheet_id, count = self._ingest_front_rgb(batch, rgb, resolved_dpi)
        warn = count == 0
        self._finish_job(
            ok=True,
            warning=warn,
            photo_count=count,
            message=(
                f"Imported sheet {sheet_id} — no photos detected"
                if warn
                else f"Imported sheet {sheet_id} — detected {count} {'photo' if count == 1 else 'photos'}"
            ),
            sheet_id=sheet_id,
            action="import",
        )
        return self.get_sheet_detail(sheet_id)

    def _ingest_front_rgb(
        self,
        batch: dict[str, Any],
        rgb: np.ndarray,
        dpi: int,
        *,
        trim_margins: bool | None = None,
    ) -> tuple[str, int]:
        bdir = self.batch_dir(batch)
        self.write_batch_yaml(batch)

        sheet_num = self.db.next_sheet_number(batch["id"])
        sheet_id = f"{batch['id']}_S{sheet_num:03d}"
        height, width = rgb.shape[:2]
        use_trim = bool(batch["trim_margins"]) if trim_margins is None else bool(trim_margins)

        raw_rel = f"batches/{batch['slug']}/01_raw_sheets/{sheet_id}_front.jpg"
        prev_rel = f"batches/{batch['slug']}/.thumbs/{sheet_id}_front_preview.jpg"

        # Always detect untrimmed first, then optionally trim margins while keeping untrimmed bounds
        # so toggling "Keep borders" later never destroys manual edits or deletions.
        detector = OpenCvPhotoDetector(DetectorConfig(trim_margins=False))
        trim_detector = OpenCvPhotoDetector(DetectorConfig(trim_margins=True))
        use_auto_orient = bool(batch.get("auto_orient", 1)) and self.orientator.available
        created = now_iso()

        def export_region(idx: int, raw_region: DetectedRegion) -> dict[str, Any]:
            region = trim_detector.trim_region(rgb, raw_region) if use_trim else raw_region
            photo_id = f"{sheet_id}_P{idx:02d}"
            crop_rel = f"batches/{batch['slug']}/02_photos/{photo_id}.jpg"
            thumb_rel = f"batches/{batch['slug']}/.thumbs/{photo_id}_thumb.jpg"
            cropped = crop_rotated_rect(
                rgb,
                region.center_x,
                region.center_y,
                region.width,
                region.height,
                region.angle_deg,
            )
            quarter_turns = 0
            if use_auto_orient:
                pred = self.orientator.predict(cropped)
                quarter_turns = pred.quarter_turns
                if quarter_turns:
                    cropped = apply_quarter_turns(cropped, quarter_turns)
            dims = measure_print(region.width, region.height, dpi, quarter_turns)
            photo_meta = self._photo_meta(
                batch, sheet_id, photo_id, dims, side="front", margins_trimmed=use_trim
            )
            save_jpg_444(
                cropped,
                self.settings.data_dir / crop_rel,
                quality=self.settings.crop_jpeg_quality,
                dpi=dpi,
                photo_meta=photo_meta,
            )
            save_preview_jpg(cropped, self.settings.data_dir / thumb_rel, max_edge=700)
            row: dict[str, Any] = {
                "id": photo_id,
                "batch_id": batch["id"],
                "sheet_id": sheet_id,
                "position": idx,
                "center_x": region.center_x,
                "center_y": region.center_y,
                "width": region.width,
                "height": region.height,
                "angle_deg": region.angle_deg,
                "quarter_turns": quarter_turns,
                "print_width_mm": dims.width_mm,
                "print_height_mm": dims.height_mm,
                "print_format": dims.print_format,
                "crop_path": crop_rel,
                "thumb_path": thumb_rel,
                "created_at": created,
                "updated_at": created,
            }
            if use_trim:
                row.update(
                    {
                        "untrimmed_center_x": raw_region.center_x,
                        "untrimmed_center_y": raw_region.center_y,
                        "untrimmed_width": raw_region.width,
                        "untrimmed_height": raw_region.height,
                        "untrimmed_angle_deg": raw_region.angle_deg,
                    }
                )
            return row

        with ThreadPoolExecutor(max_workers=6) as pool:
            f_raw = pool.submit(
                save_jpg_444,
                rgb,
                self.settings.data_dir / raw_rel,
                quality=self.settings.raw_jpeg_quality,
                dpi=dpi,
            )
            f_prev = pool.submit(
                save_preview_jpg,
                rgb,
                self.settings.data_dir / prev_rel,
                max_edge=1600,
            )
            regions = detector.detect(rgb)
            crop_futures = [
                pool.submit(export_region, idx, region)
                for idx, region in enumerate(regions, start=1)
            ]
            photo_rows = [f.result() for f in crop_futures]
            f_prev.result()
            f_raw.result()

        self.db.create_sheet(
            {
                "id": sheet_id,
                "batch_id": batch["id"],
                "sheet_num": sheet_num,
                "front_path": raw_rel,
                "front_preview_path": prev_rel,
                "front_width": width,
                "front_height": height,
                "front_dpi": dpi,
                "trim_margins": use_trim,
                "created_at": created,
            }
        )
        for row in photo_rows:
            self.db.insert_photo(row)

        return sheet_id, len(photo_rows)

    # ---- Back sheet (Rewers) pipeline ----

    def start_scan_back(
        self,
        sheet_id: str,
        *,
        flip_axis: str = "in_place",
        dpi: int | None = None,
    ) -> None:
        sheet = self.db.get_sheet(sheet_id)
        if sheet is None:
            raise KeyError(f"Sheet {sheet_id} not found")
        batch = self.db.get_batch(sheet["batch_id"])
        assert batch is not None
        resolved_dpi = dpi or self.settings.back_dpi
        self._begin_job("scanning_back", f"Scanning backs for {sheet_id} ({resolved_dpi} DPI)…")

        def worker() -> None:
            try:
                rgb, _dev = self._scan_to_temp_image(resolved_dpi)
                self._set_phase("processing", "Pairing back scans with front photos…")
                paired_count = self._ingest_back_rgb(batch, sheet, rgb, resolved_dpi, flip_axis)
                warn = paired_count == 0
                self._finish_job(
                    ok=True,
                    warning=warn,
                    photo_count=paired_count,
                    message=(
                        f"Scanned backs for {sheet_id} — paired 0 backs! Check flip mode or placement."
                        if warn
                        else f"Paired {paired_count} {'back' if paired_count == 1 else 'backs'} for sheet {sheet_id}"
                    ),
                    sheet_id=sheet_id,
                    action="back",
                )
            except Exception as exc:
                logger.exception("Back scan failed")
                self._finish_job(
                    ok=False,
                    message=f"Back scan failed: {exc}",
                    sheet_id=sheet_id,
                    action="back",
                )

        threading.Thread(target=worker, name="scan-back", daemon=True).start()

    def _ingest_back_rgb(
        self,
        batch: dict[str, Any],
        sheet: dict[str, Any],
        rgb: np.ndarray,
        dpi: int,
        flip_axis: str,
    ) -> int:
        sheet_id = sheet["id"]
        height, width = rgb.shape[:2]
        raw_rel = f"batches/{batch['slug']}/01_raw_sheets/{sheet_id}_back.jpg"
        prev_rel = f"batches/{batch['slug']}/.thumbs/{sheet_id}_back_preview.jpg"

        # Never trim white margins on back sides so edge handwriting & stamps stay intact!
        detector = OpenCvPhotoDetector(DetectorConfig(trim_margins=False))

        with ThreadPoolExecutor(max_workers=3) as pool:
            f_raw = pool.submit(
                save_jpg_444,
                rgb,
                self.settings.data_dir / raw_rel,
                quality=self.settings.back_jpeg_quality,
                dpi=dpi,
            )
            f_prev = pool.submit(
                save_preview_jpg,
                rgb,
                self.settings.data_dir / prev_rel,
                max_edge=1400,
            )
            back_regions = detector.detect(rgb)
            f_raw.result()
            f_prev.result()

        self.db.update_sheet_back(
            sheet_id,
            back_path=raw_rel,
            back_preview_path=prev_rel,
            back_width=width,
            back_height=height,
            back_dpi=dpi,
            back_flip_axis=flip_axis,
        )

        front_photos = self.db.list_photos_for_sheet(sheet_id)
        front_coords = [(p["id"], p["center_x"], p["center_y"]) for p in front_photos]
        matched = pair_back_regions(
            front_coords,
            (sheet["front_width"], sheet["front_height"]),
            back_regions,
            (width, height),
            flip_axis=flip_axis,
        )

        # Clear stale back links on this sheet before writing fresh matches.
        matched_ids = {pid for pid, _ in matched}
        for p in front_photos:
            if p["id"] not in matched_ids and p["back_crop_path"]:
                (self.settings.data_dir / p["back_crop_path"]).unlink(missing_ok=True)
                if p["back_thumb_path"]:
                    (self.settings.data_dir / p["back_thumb_path"]).unlink(missing_ok=True)
                self.db.update_photo_back(
                    p["id"],
                    back_crop_path=None,
                    back_thumb_path=None,
                    back_center_x=None,
                    back_center_y=None,
                    back_width=None,
                    back_height=None,
                    back_angle_deg=None,
                )

        for photo_id, region in matched:
            back_crop_rel = f"batches/{batch['slug']}/02_photos/{photo_id}_back.jpg"
            back_thumb_rel = f"batches/{batch['slug']}/.thumbs/{photo_id}_back_thumb.jpg"
            cropped = upright_crop(
                rgb,
                region.center_x,
                region.center_y,
                region.width,
                region.height,
                region.angle_deg,
                0,
            )
            back_dims = measure_print(region.width, region.height, dpi, 0)
            back_meta = self._photo_meta(
                batch, sheet_id, photo_id, back_dims, side="back", margins_trimmed=False
            )
            save_jpg_444(
                cropped,
                self.settings.data_dir / back_crop_rel,
                quality=self.settings.back_jpeg_quality,
                dpi=dpi,
                photo_meta=back_meta,
            )
            save_preview_jpg(cropped, self.settings.data_dir / back_thumb_rel, max_edge=600)
            self.db.update_photo_back(
                photo_id,
                back_crop_path=back_crop_rel,
                back_thumb_path=back_thumb_rel,
                back_center_x=region.center_x,
                back_center_y=region.center_y,
                back_width=region.width,
                back_height=region.height,
                back_angle_deg=region.angle_deg,
            )

        return len(matched)

    # ---- Manual crop edits, rotations, redetect, delete ----

    def _reexport_photo(self, photo: dict[str, Any], sheet: dict[str, Any]) -> None:
        batch = self.db.get_batch(photo["batch_id"])
        assert batch is not None
        rgb = load_rgb(self.settings.data_dir / sheet["front_path"])
        cropped = upright_crop(
            rgb,
            photo["center_x"],
            photo["center_y"],
            photo["width"],
            photo["height"],
            photo["angle_deg"],
            photo["quarter_turns"],
        )
        dpi = int(sheet["front_dpi"])
        dims = measure_print(photo["width"], photo["height"], dpi, photo["quarter_turns"])
        photo_meta = self._photo_meta(
            batch, sheet["id"], photo["id"], dims, side="front", margins_trimmed=bool(sheet.get("trim_margins"))
        )
        save_jpg_444(
            cropped,
            self.settings.data_dir / photo["crop_path"],
            quality=self.settings.crop_jpeg_quality,
            dpi=dpi,
            photo_meta=photo_meta,
        )
        save_preview_jpg(cropped, self.settings.data_dir / photo["thumb_path"], max_edge=700)

    def update_photo(
        self,
        photo_id: str,
        *,
        center_x: float | None = None,
        center_y: float | None = None,
        width: float | None = None,
        height: float | None = None,
        angle_deg: float | None = None,
        quarter_turns: int | None = None,
        note: str | None = None,
        people_hint: str | None = None,
        date_hint: str | None = None,
        location_hint: str | None = None,
    ) -> dict[str, Any]:
        photo = self.db.get_photo(photo_id)
        if photo is None:
            raise KeyError(f"Photo {photo_id} not found")

        geom_changed = any(v is not None for v in (center_x, center_y, width, height, angle_deg, quarter_turns))
        box_edited = any(v is not None for v in (center_x, center_y, width, height, angle_deg))
        ctx_changed = any(v is not None for v in (note, people_hint, date_hint, location_hint))

        updated = photo
        if geom_changed:
            sheet = self.db.get_sheet(photo["sheet_id"])
            assert sheet is not None
            new_w = max(20.0, width) if width is not None else photo["width"]
            new_h = max(20.0, height) if height is not None else photo["height"]
            new_turns = quarter_turns if quarter_turns is not None else photo["quarter_turns"]
            dims = measure_print(new_w, new_h, int(sheet["front_dpi"]), new_turns)
            res = self.db.update_photo_geometry(
                photo_id,
                center_x=center_x if center_x is not None else photo["center_x"],
                center_y=center_y if center_y is not None else photo["center_y"],
                width=new_w,
                height=new_h,
                angle_deg=angle_deg if angle_deg is not None else photo["angle_deg"],
                quarter_turns=new_turns,
                print_width_mm=dims.width_mm,
                print_height_mm=dims.height_mm,
                print_format=dims.print_format,
                clear_untrimmed=box_edited,
            )
            assert res is not None
            updated = res
            self._reexport_photo(updated, sheet)

        if ctx_changed:
            res = self.db.update_photo_context(
                photo_id,
                note=note.strip() if note is not None else None,
                people_hint=people_hint.strip() if people_hint is not None else None,
                date_hint=date_hint.strip() if date_hint is not None else None,
                location_hint=location_hint.strip() if location_hint is not None else None,
            )
            assert res is not None
            updated = res
            batch = self.db.get_batch(updated["batch_id"])
            if batch:
                self.write_batch_yaml(batch)

        return updated

    def add_photo_region(
        self,
        sheet_id: str,
        *,
        center_x: float,
        center_y: float,
        width: float,
        height: float,
        angle_deg: float = 0.0,
    ) -> dict[str, Any]:
        sheet = self.db.get_sheet(sheet_id)
        if sheet is None:
            raise KeyError(f"Sheet {sheet_id} not found")
        batch = self.db.get_batch(sheet["batch_id"])
        assert batch is not None
        pos = self.db.next_photo_position(sheet_id)
        photo_id = f"{sheet_id}_P{pos:02d}"
        crop_rel = f"batches/{batch['slug']}/02_photos/{photo_id}.jpg"
        thumb_rel = f"batches/{batch['slug']}/.thumbs/{photo_id}_thumb.jpg"
        created = now_iso()
        safe_w = max(40.0, width)
        safe_h = max(40.0, height)
        dims = measure_print(safe_w, safe_h, int(sheet["front_dpi"]), 0)
        photo = {
            "id": photo_id,
            "batch_id": batch["id"],
            "sheet_id": sheet_id,
            "position": pos,
            "center_x": center_x,
            "center_y": center_y,
            "width": safe_w,
            "height": safe_h,
            "angle_deg": angle_deg,
            "quarter_turns": 0,
            "print_width_mm": dims.width_mm,
            "print_height_mm": dims.height_mm,
            "print_format": dims.print_format,
            "crop_path": crop_rel,
            "thumb_path": thumb_rel,
            "created_at": created,
            "updated_at": created,
        }
        self._reexport_photo(photo, sheet)
        self.db.insert_photo(photo)
        created_row = self.db.get_photo(photo_id)
        assert created_row is not None
        return created_row

    def delete_photo(self, photo_id: str, *, sync_yaml: bool = True) -> None:
        photo = self.db.get_photo(photo_id)
        if photo is None:
            return
        has_ctx = any((photo.get(k) or "").strip() for k in ("note", "people_hint", "date_hint", "location_hint"))
        for key in ("crop_path", "thumb_path", "back_crop_path", "back_thumb_path"):
            rel = photo.get(key)
            if rel:
                (self.settings.data_dir / rel).unlink(missing_ok=True)
        self.db.delete_photo(photo_id)
        if sync_yaml and has_ctx:
            batch = self.db.get_batch(photo["batch_id"])
            if batch:
                self.write_batch_yaml(batch)

    def set_sheet_trim(self, sheet_id: str, *, trim_margins: bool) -> dict[str, Any]:
        """Toggle edge trimming on the sheet's CURRENT crops without wiping manual edits or deletions."""
        sheet = self.db.get_sheet(sheet_id)
        if sheet is None:
            raise KeyError(f"Sheet {sheet_id} not found")
        batch = self.db.get_batch(sheet["batch_id"])
        assert batch is not None
        photos = self.db.list_photos_for_sheet(sheet_id)
        if not photos:
            self.db.update_sheet_trim(sheet_id, trim_margins=trim_margins)
            return self.get_sheet_detail(sheet_id)

        # Legacy fallback: if turning trim OFF on a sheet that was originally scanned with trim=1
        # before untrimmed_* tracking existed, fall back to clean redetect only if no photo has saved bounds.
        if not trim_margins and bool(sheet.get("trim_margins")) and not any(
            p.get("untrimmed_width") is not None for p in photos
        ):
            return self.redetect_sheet(sheet_id, trim_margins=False)

        rgb = load_rgb(self.settings.data_dir / sheet["front_path"])
        dpi = int(sheet["front_dpi"])
        trim_detector = OpenCvPhotoDetector(DetectorConfig(trim_margins=True))

        def work(photo: dict[str, Any]) -> None:
            if trim_margins:
                if photo.get("untrimmed_width") is not None:
                    base = DetectedRegion(
                        center_x=float(photo["untrimmed_center_x"]),
                        center_y=float(photo["untrimmed_center_y"]),
                        width=float(photo["untrimmed_width"]),
                        height=float(photo["untrimmed_height"]),
                        angle_deg=float(photo["untrimmed_angle_deg"]),
                    )
                else:
                    base = DetectedRegion(
                        center_x=float(photo["center_x"]),
                        center_y=float(photo["center_y"]),
                        width=float(photo["width"]),
                        height=float(photo["height"]),
                        angle_deg=float(photo["angle_deg"]),
                    )
                target = trim_detector.trim_region(rgb, base)
                dims = measure_print(target.width, target.height, dpi, int(photo["quarter_turns"]))
                updated = self.db.update_photo_geometry(
                    photo["id"],
                    center_x=target.center_x,
                    center_y=target.center_y,
                    width=target.width,
                    height=target.height,
                    angle_deg=target.angle_deg,
                    quarter_turns=int(photo["quarter_turns"]),
                    print_width_mm=dims.width_mm,
                    print_height_mm=dims.height_mm,
                    print_format=dims.print_format,
                    untrimmed=(base.center_x, base.center_y, base.width, base.height, base.angle_deg),
                )
            else:
                if photo.get("untrimmed_width") is None:
                    return
                restored_cx = float(photo["untrimmed_center_x"])
                restored_cy = float(photo["untrimmed_center_y"])
                restored_w = float(photo["untrimmed_width"])
                restored_h = float(photo["untrimmed_height"])
                restored_ang = float(photo["untrimmed_angle_deg"])
                dims = measure_print(restored_w, restored_h, dpi, int(photo["quarter_turns"]))
                updated = self.db.update_photo_geometry(
                    photo["id"],
                    center_x=restored_cx,
                    center_y=restored_cy,
                    width=restored_w,
                    height=restored_h,
                    angle_deg=restored_ang,
                    quarter_turns=int(photo["quarter_turns"]),
                    print_width_mm=dims.width_mm,
                    print_height_mm=dims.height_mm,
                    print_format=dims.print_format,
                    clear_untrimmed=True,
                )
            assert updated is not None
            cropped = upright_crop(
                rgb,
                updated["center_x"],
                updated["center_y"],
                updated["width"],
                updated["height"],
                updated["angle_deg"],
                updated["quarter_turns"],
            )
            photo_meta = self._photo_meta(
                batch, sheet_id, updated["id"], dims, side="front", margins_trimmed=trim_margins
            )
            save_jpg_444(
                cropped,
                self.settings.data_dir / updated["crop_path"],
                quality=self.settings.crop_jpeg_quality,
                dpi=dpi,
                photo_meta=photo_meta,
            )
            save_preview_jpg(cropped, self.settings.data_dir / updated["thumb_path"], max_edge=700)

        with ThreadPoolExecutor(max_workers=min(6, len(photos))) as pool:
            list(pool.map(work, photos))
        self.db.update_sheet_trim(sheet_id, trim_margins=trim_margins)
        return self.get_sheet_detail(sheet_id)

    def redetect_sheet(self, sheet_id: str, *, trim_margins: bool | None = None) -> dict[str, Any]:
        sheet = self.db.get_sheet(sheet_id)
        if sheet is None:
            raise KeyError(f"Sheet {sheet_id} not found")
        batch = self.db.get_batch(sheet["batch_id"])
        assert batch is not None
        use_trim = bool(batch["trim_margins"]) if trim_margins is None else bool(trim_margins)

        # Preserve per-photo context notes by frame position across re-detection.
        saved_ctx: dict[int, dict[str, str]] = {}
        for existing in self.db.list_photos_for_sheet(sheet_id):
            saved_ctx[int(existing["position"])] = {
                "note": existing.get("note", ""),
                "people_hint": existing.get("people_hint", ""),
                "date_hint": existing.get("date_hint", ""),
                "location_hint": existing.get("location_hint", ""),
            }
            self.delete_photo(existing["id"], sync_yaml=False)

        self.db.update_sheet_trim(sheet_id, trim_margins=use_trim)
        rgb = load_rgb(self.settings.data_dir / sheet["front_path"])
        detector = OpenCvPhotoDetector(DetectorConfig(trim_margins=False))
        trim_detector = OpenCvPhotoDetector(DetectorConfig(trim_margins=True))
        raw_regions = detector.detect(rgb)
        created = now_iso()

        use_auto_orient = bool(batch.get("auto_orient", 1)) and self.orientator.available

        for idx, raw_region in enumerate(raw_regions, start=1):
            region = trim_detector.trim_region(rgb, raw_region) if use_trim else raw_region
            photo_id = f"{sheet_id}_P{idx:02d}"
            crop_rel = f"batches/{batch['slug']}/02_photos/{photo_id}.jpg"
            thumb_rel = f"batches/{batch['slug']}/.thumbs/{photo_id}_thumb.jpg"
            cropped = crop_rotated_rect(
                rgb,
                region.center_x,
                region.center_y,
                region.width,
                region.height,
                region.angle_deg,
            )
            quarter_turns = 0
            if use_auto_orient:
                pred = self.orientator.predict(cropped)
                quarter_turns = pred.quarter_turns
                if quarter_turns:
                    cropped = apply_quarter_turns(cropped, quarter_turns)
            dims = measure_print(region.width, region.height, int(sheet["front_dpi"]), quarter_turns)
            photo_meta = self._photo_meta(
                batch, sheet_id, photo_id, dims, side="front", margins_trimmed=use_trim
            )
            save_jpg_444(
                cropped,
                self.settings.data_dir / crop_rel,
                quality=self.settings.crop_jpeg_quality,
                dpi=sheet["front_dpi"],
                photo_meta=photo_meta,
            )
            save_preview_jpg(cropped, self.settings.data_dir / thumb_rel, max_edge=700)
            prev_ctx = saved_ctx.get(idx, {})
            row: dict[str, Any] = {
                "id": photo_id,
                "batch_id": batch["id"],
                "sheet_id": sheet_id,
                "position": idx,
                "center_x": region.center_x,
                "center_y": region.center_y,
                "width": region.width,
                "height": region.height,
                "angle_deg": region.angle_deg,
                "quarter_turns": quarter_turns,
                "print_width_mm": dims.width_mm,
                "print_height_mm": dims.height_mm,
                "print_format": dims.print_format,
                "crop_path": crop_rel,
                "thumb_path": thumb_rel,
                "note": prev_ctx.get("note", ""),
                "people_hint": prev_ctx.get("people_hint", ""),
                "date_hint": prev_ctx.get("date_hint", ""),
                "location_hint": prev_ctx.get("location_hint", ""),
                "created_at": created,
                "updated_at": created,
            }
            if use_trim:
                row.update(
                    {
                        "untrimmed_center_x": raw_region.center_x,
                        "untrimmed_center_y": raw_region.center_y,
                        "untrimmed_width": raw_region.width,
                        "untrimmed_height": raw_region.height,
                        "untrimmed_angle_deg": raw_region.angle_deg,
                    }
                )
            self.db.insert_photo(row)
        self.write_batch_yaml(batch)
        return self.get_sheet_detail(sheet_id)

    def auto_orient_sheet(self, sheet_id: str) -> dict[str, Any]:
        if not self.orientator.available:
            raise RuntimeError("Auto-orientation model is not available on this server")
        sheet = self.db.get_sheet(sheet_id)
        if sheet is None:
            raise KeyError(f"Sheet {sheet_id} not found")
        batch = self.db.get_batch(sheet["batch_id"])
        assert batch is not None
        photos = self.db.list_photos_for_sheet(sheet_id)
        if not photos:
            return {**self.get_sheet_detail(sheet_id), "rotated_count": 0}
        rgb = load_rgb(self.settings.data_dir / sheet["front_path"])
        rotated_count = 0
        dpi = int(sheet["front_dpi"])

        for photo in photos:
            base = crop_rotated_rect(
                rgb,
                photo["center_x"],
                photo["center_y"],
                photo["width"],
                photo["height"],
                photo["angle_deg"],
            )
            pred = self.orientator.predict(base)
            target_turns = pred.quarter_turns
            if target_turns != (photo["quarter_turns"] % 4):
                rotated_count += 1
                dims = measure_print(photo["width"], photo["height"], dpi, target_turns)
                updated = self.db.update_photo_geometry(
                    photo["id"],
                    center_x=photo["center_x"],
                    center_y=photo["center_y"],
                    width=photo["width"],
                    height=photo["height"],
                    angle_deg=photo["angle_deg"],
                    quarter_turns=target_turns,
                    print_width_mm=dims.width_mm,
                    print_height_mm=dims.height_mm,
                    print_format=dims.print_format,
                )
                assert updated is not None
                cropped = apply_quarter_turns(base, target_turns)
                photo_meta = self._photo_meta(batch, sheet_id, updated["id"], dims, side="front")
                save_jpg_444(
                    cropped,
                    self.settings.data_dir / updated["crop_path"],
                    quality=self.settings.crop_jpeg_quality,
                    dpi=dpi,
                    photo_meta=photo_meta,
                )
                save_preview_jpg(cropped, self.settings.data_dir / updated["thumb_path"], max_edge=700)

        return {**self.get_sheet_detail(sheet_id), "rotated_count": rotated_count}

    def rotate_all_photos(self, sheet_id: str, delta_turns: int = 1) -> dict[str, Any]:
        sheet = self.db.get_sheet(sheet_id)
        if sheet is None:
            raise KeyError(f"Sheet {sheet_id} not found")
        batch = self.db.get_batch(sheet["batch_id"])
        assert batch is not None
        photos = self.db.list_photos_for_sheet(sheet_id)
        if not photos:
            return self.get_sheet_detail(sheet_id)
        rgb = load_rgb(self.settings.data_dir / sheet["front_path"])
        dpi = int(sheet["front_dpi"])

        def work(photo: dict[str, Any]) -> None:
            new_turns = (photo["quarter_turns"] + delta_turns) % 4
            dims = measure_print(photo["width"], photo["height"], dpi, new_turns)
            updated = self.db.update_photo_geometry(
                photo["id"],
                center_x=photo["center_x"],
                center_y=photo["center_y"],
                width=photo["width"],
                height=photo["height"],
                angle_deg=photo["angle_deg"],
                quarter_turns=new_turns,
                print_width_mm=dims.width_mm,
                print_height_mm=dims.height_mm,
                print_format=dims.print_format,
            )
            assert updated is not None
            cropped = upright_crop(
                rgb,
                updated["center_x"],
                updated["center_y"],
                updated["width"],
                updated["height"],
                updated["angle_deg"],
                updated["quarter_turns"],
            )
            photo_meta = self._photo_meta(batch, sheet_id, updated["id"], dims, side="front")
            save_jpg_444(
                cropped,
                self.settings.data_dir / updated["crop_path"],
                quality=self.settings.crop_jpeg_quality,
                dpi=dpi,
                photo_meta=photo_meta,
            )
            save_preview_jpg(cropped, self.settings.data_dir / updated["thumb_path"], max_edge=700)

        with ThreadPoolExecutor(max_workers=min(6, len(photos))) as pool:
            list(pool.map(work, photos))
        return self.get_sheet_detail(sheet_id)

    def delete_sheet(self, sheet_id: str) -> None:
        sheet = self.db.get_sheet(sheet_id)
        if sheet is None:
            return
        for p in self.db.list_photos_for_sheet(sheet_id):
            self.delete_photo(p["id"], sync_yaml=False)
        for key in ("front_path", "front_preview_path", "back_path", "back_preview_path"):
            rel = sheet.get(key)
            if rel:
                (self.settings.data_dir / rel).unlink(missing_ok=True)
        self.db.delete_sheet(sheet_id)
        batch = self.db.get_batch(sheet["batch_id"])
        if batch:
            self.write_batch_yaml(batch)

    def get_sheet_detail(self, sheet_id: str) -> dict[str, Any]:
        sheet = self.db.get_sheet(sheet_id)
        if sheet is None:
            raise KeyError(f"Sheet {sheet_id} not found")
        photos = self.db.list_photos_for_sheet(sheet_id)
        return {**sheet, "photos": photos}
