"""FastAPI application for the Photo Archive scanning station."""

from __future__ import annotations

import io
import shutil
import tempfile
from pathlib import Path
from typing import Any

import segno
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from stykowka.config import Settings, get_settings
from stykowka.db import FactoryDB
from stykowka.pipeline import FactoryEngine

STATIC_DIR = Path(__file__).parent / "static"


class BatchCreateIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = ""
    era_hint: str = ""
    location_hint: str = ""
    people_hint: str = ""
    batch_type: str = Field(default="album", pattern="^(album|loose)$")
    trim_margins: bool = False
    auto_orient: bool = True
    front_dpi: int = Field(default=600, ge=50, le=4800)


class BatchUpdateIn(BaseModel):
    name: str | None = None
    description: str | None = None
    era_hint: str | None = None
    location_hint: str | None = None
    people_hint: str | None = None
    batch_type: str | None = Field(default=None, pattern="^(album|loose)$")
    trim_margins: bool | None = None
    auto_orient: bool | None = None
    front_dpi: int | None = Field(default=None, ge=50, le=4800)


class ScanFrontIn(BaseModel):
    batch_id: str
    dpi: int | None = Field(default=None, ge=50, le=4800)
    trim_margins: bool | None = None


class ScanBackIn(BaseModel):
    flip_axis: str = Field(default="in_place", pattern="^(in_place|horizontal|vertical)$")
    dpi: int | None = Field(default=None, ge=50, le=2400)


class PhotoUpdateIn(BaseModel):
    center_x: float | None = None
    center_y: float | None = None
    width: float | None = None
    height: float | None = None
    angle_deg: float | None = None
    quarter_turns: int | None = None
    note: str | None = None
    people_hint: str | None = None
    date_hint: str | None = None
    location_hint: str | None = None


class PhotoCreateIn(BaseModel):
    center_x: float
    center_y: float
    width: float
    height: float
    angle_deg: float = 0.0


class RedetectIn(BaseModel):
    trim_margins: bool | None = None


class TrimSheetIn(BaseModel):
    trim_margins: bool


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or get_settings()
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.batches_dir.mkdir(parents=True, exist_ok=True)

    db = FactoryDB(cfg.db_path)
    engine = FactoryEngine(cfg, db)
    engine.backfill_print_metadata()

    app = FastAPI(title="Stykówka — Contact Sheet Scanning Station", version="0.3.0")
    app.state.engine = engine

    @app.get("/api/status")
    def get_status(force_probe: bool = Query(default=False)) -> dict[str, Any]:
        return engine.status(force_probe=force_probe)

    # ---- Batches ----

    @app.get("/api/batches")
    def list_batches() -> list[dict[str, Any]]:
        return db.list_batches()

    @app.post("/api/batches", status_code=201)
    def create_batch(body: BatchCreateIn) -> dict[str, Any]:
        return engine.create_batch(**body.model_dump())

    @app.patch("/api/batches/{batch_id}")
    def update_batch(batch_id: str, body: BatchUpdateIn) -> dict[str, Any]:
        updated = engine.update_batch(batch_id, **body.model_dump(exclude_unset=True))
        if updated is None:
            raise HTTPException(status_code=404, detail="Batch not found")
        return updated

    @app.get("/api/batches/{batch_id}/sheets")
    def list_batch_sheets(batch_id: str) -> list[dict[str, Any]]:
        if db.get_batch(batch_id) is None:
            raise HTTPException(status_code=404, detail="Batch not found")
        sheets = db.list_sheets(batch_id)
        for s in sheets:
            s["photos"] = db.list_photos_for_sheet(s["id"])
        return sheets

    # ---- Scanning & Import ----

    @app.post("/api/scan/front", status_code=202)
    def scan_front(body: ScanFrontIn) -> dict[str, Any]:
        try:
            engine.start_scan_front(body.batch_id, dpi=body.dpi, trim_margins=body.trim_margins)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return engine.status()

    @app.post("/api/sheets/{sheet_id}/scan-back", status_code=202)
    def scan_back(sheet_id: str, body: ScanBackIn) -> dict[str, Any]:
        try:
            engine.start_scan_back(sheet_id, flip_axis=body.flip_axis, dpi=body.dpi)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return engine.status()

    @app.post("/api/batches/{batch_id}/import-sheet", status_code=201)
    async def import_sheet(
        batch_id: str,
        file: UploadFile = File(...),
        dpi: int | None = Form(default=None),
    ) -> dict[str, Any]:
        if db.get_batch(batch_id) is None:
            raise HTTPException(status_code=404, detail="Batch not found")
        suffix = Path(file.filename or "sheet.jpg").suffix or ".jpg"
        with tempfile.TemporaryDirectory(prefix="photo_import_") as tmpdir:
            tmp_path = Path(tmpdir) / f"upload{suffix}"
            with tmp_path.open("wb") as out:
                shutil.copyfileobj(file.file, out)
            return engine.import_front_file(batch_id, tmp_path, dpi=dpi)

    # ---- Sheets & Photos ----

    @app.get("/api/sheets/{sheet_id}")
    def get_sheet(sheet_id: str) -> dict[str, Any]:
        try:
            return engine.get_sheet_detail(sheet_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/sheets/{sheet_id}/redetect")
    def redetect_sheet(sheet_id: str, body: RedetectIn) -> dict[str, Any]:
        try:
            return engine.redetect_sheet(sheet_id, trim_margins=body.trim_margins)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/sheets/{sheet_id}/trim")
    def trim_sheet(sheet_id: str, body: TrimSheetIn) -> dict[str, Any]:
        try:
            return engine.set_sheet_trim(sheet_id, trim_margins=body.trim_margins)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/sheets/{sheet_id}/rotate-all")
    def rotate_all_sheet(sheet_id: str, delta: int = Query(default=1)) -> dict[str, Any]:
        try:
            return engine.rotate_all_photos(sheet_id, delta_turns=delta)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/sheets/{sheet_id}/auto-orient")
    def auto_orient_sheet(sheet_id: str) -> dict[str, Any]:
        try:
            return engine.auto_orient_sheet(sheet_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @app.delete("/api/sheets/{sheet_id}", status_code=204)
    def delete_sheet(sheet_id: str) -> None:
        engine.delete_sheet(sheet_id)

    @app.post("/api/sheets/{sheet_id}/photos", status_code=201)
    def add_photo(sheet_id: str, body: PhotoCreateIn) -> dict[str, Any]:
        try:
            return engine.add_photo_region(sheet_id, **body.model_dump())
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.patch("/api/photos/{photo_id}")
    def update_photo(photo_id: str, body: PhotoUpdateIn) -> dict[str, Any]:
        try:
            return engine.update_photo(photo_id, **body.model_dump(exclude_unset=True))
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.delete("/api/photos/{photo_id}", status_code=204)
    def delete_photo(photo_id: str) -> None:
        engine.delete_photo(photo_id)

    @app.get("/api/remote-qr.svg")
    def remote_qr_svg(request: Request, url: str | None = Query(default=None)) -> Response:
        if url:
            target_url = url
        else:
            proto = request.headers.get("x-forwarded-proto") or request.url.scheme
            host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
            target_url = f"{proto}://{host}/remote"
        qr = segno.make(target_url, error="m")
        buf = io.BytesIO()
        qr.save(buf, kind="svg", scale=6, border=2, dark="#f3eee5", light="#171512", xmldecl=False)
        return Response(
            content=buf.getvalue(),
            media_type="image/svg+xml",
            headers={"Cache-Control": "no-store"},
        )

    # ---- Media serving ----

    @app.get("/media/{rel_path:path}")
    def serve_media(rel_path: str) -> FileResponse:
        target = (cfg.data_dir / rel_path).resolve()
        root = cfg.data_dir.resolve()
        if not target.is_relative_to(root) or not target.is_file():
            raise HTTPException(status_code=404, detail="File not found")
        return FileResponse(target, headers={"Cache-Control": "no-cache"})

    # ---- Static Web UI ----

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/remote")
    def remote() -> FileResponse:
        return FileResponse(STATIC_DIR / "remote.html")

    return app
