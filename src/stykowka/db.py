"""SQLite state store for batches, scanned sheets, and cropped photos."""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterator

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS batches (
    id TEXT PRIMARY KEY,
    slug TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    era_hint TEXT NOT NULL DEFAULT '',
    location_hint TEXT NOT NULL DEFAULT '',
    people_hint TEXT NOT NULL DEFAULT '',
    batch_type TEXT NOT NULL DEFAULT 'album',
    trim_margins INTEGER NOT NULL DEFAULT 0,
    auto_orient INTEGER NOT NULL DEFAULT 1,
    front_dpi INTEGER NOT NULL DEFAULT 600,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sheets (
    id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
    sheet_num INTEGER NOT NULL,
    front_path TEXT NOT NULL,
    front_preview_path TEXT NOT NULL,
    front_width INTEGER NOT NULL,
    front_height INTEGER NOT NULL,
    front_dpi INTEGER NOT NULL,
    back_path TEXT,
    back_preview_path TEXT,
    back_width INTEGER,
    back_height INTEGER,
    back_dpi INTEGER,
    back_flip_axis TEXT NOT NULL DEFAULT 'in_place',
    trim_margins INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS photos (
    id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
    sheet_id TEXT NOT NULL REFERENCES sheets(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    center_x REAL NOT NULL,
    center_y REAL NOT NULL,
    width REAL NOT NULL,
    height REAL NOT NULL,
    angle_deg REAL NOT NULL,
    quarter_turns INTEGER NOT NULL DEFAULT 0,
    print_width_mm REAL,
    print_height_mm REAL,
    print_format TEXT NOT NULL DEFAULT '',
    crop_path TEXT NOT NULL,
    thumb_path TEXT NOT NULL,
    back_crop_path TEXT,
    back_thumb_path TEXT,
    back_center_x REAL,
    back_center_y REAL,
    back_width REAL,
    back_height REAL,
    back_angle_deg REAL,
    note TEXT NOT NULL DEFAULT '',
    people_hint TEXT NOT NULL DEFAULT '',
    date_hint TEXT NOT NULL DEFAULT '',
    location_hint TEXT NOT NULL DEFAULT '',
    untrimmed_center_x REAL,
    untrimmed_center_y REAL,
    untrimmed_width REAL,
    untrimmed_height REAL,
    untrimmed_angle_deg REAL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_sheets_batch ON sheets(batch_id, sheet_num DESC);
CREATE INDEX IF NOT EXISTS idx_photos_sheet ON photos(sheet_id, position ASC);
CREATE INDEX IF NOT EXISTS idx_photos_batch ON photos(batch_id, id ASC);
"""


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def slugify(text: str) -> str:
    trans = str.maketrans("łŁđĐ", "lLdD")
    normalized = unicodedata.normalize("NFKD", text.translate(trans)).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", normalized.lower()).strip("_")
    return slug[:40] or "wsad"


class FactoryDB:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)
            cols = {row["name"] for row in conn.execute("PRAGMA table_info(batches)").fetchall()}
            if "people_hint" not in cols:
                conn.execute("ALTER TABLE batches ADD COLUMN people_hint TEXT NOT NULL DEFAULT ''")
            if "auto_orient" not in cols:
                conn.execute("ALTER TABLE batches ADD COLUMN auto_orient INTEGER NOT NULL DEFAULT 1")
            if "batch_type" not in cols:
                conn.execute("ALTER TABLE batches ADD COLUMN batch_type TEXT NOT NULL DEFAULT 'album'")
            pcols = {row["name"] for row in conn.execute("PRAGMA table_info(photos)").fetchall()}
            if "print_width_mm" not in pcols:
                conn.execute("ALTER TABLE photos ADD COLUMN print_width_mm REAL")
            if "print_height_mm" not in pcols:
                conn.execute("ALTER TABLE photos ADD COLUMN print_height_mm REAL")
            if "print_format" not in pcols:
                conn.execute("ALTER TABLE photos ADD COLUMN print_format TEXT NOT NULL DEFAULT ''")
            if "note" not in pcols:
                conn.execute("ALTER TABLE photos ADD COLUMN note TEXT NOT NULL DEFAULT ''")
            if "people_hint" not in pcols:
                conn.execute("ALTER TABLE photos ADD COLUMN people_hint TEXT NOT NULL DEFAULT ''")
            if "date_hint" not in pcols:
                conn.execute("ALTER TABLE photos ADD COLUMN date_hint TEXT NOT NULL DEFAULT ''")
            if "location_hint" not in pcols:
                conn.execute("ALTER TABLE photos ADD COLUMN location_hint TEXT NOT NULL DEFAULT ''")
            for ucol in (
                "untrimmed_center_x",
                "untrimmed_center_y",
                "untrimmed_width",
                "untrimmed_height",
                "untrimmed_angle_deg",
            ):
                if ucol not in pcols:
                    conn.execute(f"ALTER TABLE photos ADD COLUMN {ucol} REAL")
            scols = {row["name"] for row in conn.execute("PRAGMA table_info(sheets)").fetchall()}
            if "trim_margins" not in scols:
                conn.execute("ALTER TABLE sheets ADD COLUMN trim_margins INTEGER NOT NULL DEFAULT 0")

    def list_batches(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT b.*,
                       (SELECT COUNT(*) FROM sheets s WHERE s.batch_id = b.id) AS sheet_count,
                       (SELECT COUNT(*) FROM photos p WHERE p.batch_id = b.id) AS photo_count,
                       (SELECT COUNT(*) FROM photos p WHERE p.batch_id = b.id AND p.back_crop_path IS NOT NULL) AS back_count
                FROM batches b
                ORDER BY b.id DESC
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def get_batch(self, batch_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                """
                SELECT b.*,
                       (SELECT COUNT(*) FROM sheets s WHERE s.batch_id = b.id) AS sheet_count,
                       (SELECT COUNT(*) FROM photos p WHERE p.batch_id = b.id) AS photo_count,
                       (SELECT COUNT(*) FROM photos p WHERE p.batch_id = b.id AND p.back_crop_path IS NOT NULL) AS back_count
                FROM batches b
                WHERE b.id = ?
                """,
                (batch_id,),
            ).fetchone()
            return dict(row) if row else None

    def create_batch(
        self,
        *,
        name: str,
        description: str = "",
        era_hint: str = "",
        location_hint: str = "",
        people_hint: str = "",
        batch_type: str = "album",
        trim_margins: bool = False,
        auto_orient: bool = True,
        front_dpi: int = 600,
    ) -> dict[str, Any]:
        clean_type = "loose" if batch_type == "loose" else "album"
        with self.connect() as conn:
            rows = conn.execute("SELECT id FROM batches").fetchall()
            max_num = 0
            for r in rows:
                m = re.match(r"^B(\d+)$", r["id"])
                if m:
                    max_num = max(max_num, int(m.group(1)))
            batch_id = f"B{max_num + 1:03d}"
            slug = f"{batch_id}_{slugify(name)}"
            created = now_iso()
            conn.execute(
                """
                INSERT INTO batches (id, slug, name, description, era_hint, location_hint, people_hint, batch_type, trim_margins, auto_orient, front_dpi, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    batch_id,
                    slug,
                    name.strip() or batch_id,
                    description.strip(),
                    era_hint.strip(),
                    location_hint.strip(),
                    people_hint.strip(),
                    clean_type,
                    1 if trim_margins else 0,
                    1 if auto_orient else 0,
                    front_dpi,
                    created,
                ),
            )
        batch = self.get_batch(batch_id)
        assert batch is not None
        return batch

    def update_batch(
        self,
        batch_id: str,
        *,
        name: str | None = None,
        description: str | None = None,
        era_hint: str | None = None,
        location_hint: str | None = None,
        people_hint: str | None = None,
        batch_type: str | None = None,
        trim_margins: bool | None = None,
        auto_orient: bool | None = None,
        front_dpi: int | None = None,
    ) -> dict[str, Any] | None:
        existing = self.get_batch(batch_id)
        if existing is None:
            return None
        resolved_type = (
            ("loose" if batch_type == "loose" else "album")
            if batch_type is not None
            else (existing.get("batch_type") or "album")
        )
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE batches
                SET name = ?, description = ?, era_hint = ?, location_hint = ?, people_hint = ?, batch_type = ?, trim_margins = ?, auto_orient = ?, front_dpi = ?
                WHERE id = ?
                """,
                (
                    name.strip() if name is not None else existing["name"],
                    description.strip() if description is not None else existing["description"],
                    era_hint.strip() if era_hint is not None else existing["era_hint"],
                    location_hint.strip() if location_hint is not None else existing["location_hint"],
                    people_hint.strip() if people_hint is not None else existing["people_hint"],
                    resolved_type,
                    (1 if trim_margins else 0) if trim_margins is not None else existing["trim_margins"],
                    (1 if auto_orient else 0) if auto_orient is not None else existing["auto_orient"],
                    front_dpi if front_dpi is not None else existing["front_dpi"],
                    batch_id,
                ),
            )
        return self.get_batch(batch_id)

    def next_sheet_number(self, batch_id: str) -> int:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(sheet_num), 0) AS max_num FROM sheets WHERE batch_id = ?",
                (batch_id,),
            ).fetchone()
            return int(row["max_num"]) + 1

    def create_sheet(self, sheet: dict[str, Any]) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO sheets (
                    id, batch_id, sheet_num, front_path, front_preview_path,
                    front_width, front_height, front_dpi, trim_margins, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sheet["id"],
                    sheet["batch_id"],
                    sheet["sheet_num"],
                    sheet["front_path"],
                    sheet["front_preview_path"],
                    sheet["front_width"],
                    sheet["front_height"],
                    sheet["front_dpi"],
                    1 if sheet.get("trim_margins") else 0,
                    sheet["created_at"],
                ),
            )

    def update_sheet_trim(self, sheet_id: str, *, trim_margins: bool) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE sheets SET trim_margins = ? WHERE id = ?",
                (1 if trim_margins else 0, sheet_id),
            )

    def update_sheet_back(
        self,
        sheet_id: str,
        *,
        back_path: str,
        back_preview_path: str,
        back_width: int,
        back_height: int,
        back_dpi: int,
        back_flip_axis: str,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE sheets
                SET back_path = ?, back_preview_path = ?, back_width = ?, back_height = ?,
                    back_dpi = ?, back_flip_axis = ?
                WHERE id = ?
                """,
                (
                    back_path,
                    back_preview_path,
                    back_width,
                    back_height,
                    back_dpi,
                    back_flip_axis,
                    sheet_id,
                ),
            )

    def list_sheets(self, batch_id: str) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT s.*,
                       (SELECT COUNT(*) FROM photos p WHERE p.sheet_id = s.id) AS photo_count,
                       (SELECT COUNT(*) FROM photos p WHERE p.sheet_id = s.id AND p.back_crop_path IS NOT NULL) AS back_count
                FROM sheets s
                WHERE s.batch_id = ?
                ORDER BY s.sheet_num DESC
                """,
                (batch_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_sheet(self, sheet_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM sheets WHERE id = ?", (sheet_id,)).fetchone()
            return dict(row) if row else None

    def delete_sheet(self, sheet_id: str) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM sheets WHERE id = ?", (sheet_id,))

    def insert_photo(self, photo: dict[str, Any]) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO photos (
                    id, batch_id, sheet_id, position,
                    center_x, center_y, width, height, angle_deg, quarter_turns,
                    print_width_mm, print_height_mm, print_format,
                    crop_path, thumb_path,
                    note, people_hint, date_hint, location_hint,
                    untrimmed_center_x, untrimmed_center_y, untrimmed_width, untrimmed_height, untrimmed_angle_deg,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    photo["id"],
                    photo["batch_id"],
                    photo["sheet_id"],
                    photo["position"],
                    photo["center_x"],
                    photo["center_y"],
                    photo["width"],
                    photo["height"],
                    photo["angle_deg"],
                    photo["quarter_turns"],
                    photo.get("print_width_mm"),
                    photo.get("print_height_mm"),
                    photo.get("print_format", ""),
                    photo["crop_path"],
                    photo["thumb_path"],
                    photo.get("note", ""),
                    photo.get("people_hint", ""),
                    photo.get("date_hint", ""),
                    photo.get("location_hint", ""),
                    photo.get("untrimmed_center_x"),
                    photo.get("untrimmed_center_y"),
                    photo.get("untrimmed_width"),
                    photo.get("untrimmed_height"),
                    photo.get("untrimmed_angle_deg"),
                    photo["created_at"],
                    photo["updated_at"],
                ),
            )

    def list_photos_for_sheet(self, sheet_id: str) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM photos WHERE sheet_id = ? ORDER BY position ASC",
                (sheet_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def list_photos_for_batch(self, batch_id: str) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM photos WHERE batch_id = ? ORDER BY id ASC",
                (batch_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_photo(self, photo_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM photos WHERE id = ?", (photo_id,)).fetchone()
            return dict(row) if row else None

    def next_photo_position(self, sheet_id: str) -> int:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(position), 0) AS max_pos FROM photos WHERE sheet_id = ?",
                (sheet_id,),
            ).fetchone()
            return int(row["max_pos"]) + 1

    def update_photo_geometry(
        self,
        photo_id: str,
        *,
        center_x: float,
        center_y: float,
        width: float,
        height: float,
        angle_deg: float,
        quarter_turns: int,
        print_width_mm: float | None = None,
        print_height_mm: float | None = None,
        print_format: str | None = None,
        clear_untrimmed: bool = False,
        untrimmed: tuple[float, float, float, float, float] | None = None,
    ) -> dict[str, Any] | None:
        with self.connect() as conn:
            if untrimmed is not None:
                ucx, ucy, uw, uh, uang = untrimmed
                conn.execute(
                    """
                    UPDATE photos
                    SET center_x = ?, center_y = ?, width = ?, height = ?,
                        angle_deg = ?, quarter_turns = ?,
                        print_width_mm = COALESCE(?, print_width_mm),
                        print_height_mm = COALESCE(?, print_height_mm),
                        print_format = COALESCE(?, print_format),
                        untrimmed_center_x = ?, untrimmed_center_y = ?,
                        untrimmed_width = ?, untrimmed_height = ?, untrimmed_angle_deg = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        center_x,
                        center_y,
                        width,
                        height,
                        angle_deg,
                        quarter_turns % 4,
                        print_width_mm,
                        print_height_mm,
                        print_format,
                        ucx,
                        ucy,
                        uw,
                        uh,
                        uang,
                        now_iso(),
                        photo_id,
                    ),
                )
            elif clear_untrimmed:
                conn.execute(
                    """
                    UPDATE photos
                    SET center_x = ?, center_y = ?, width = ?, height = ?,
                        angle_deg = ?, quarter_turns = ?,
                        print_width_mm = COALESCE(?, print_width_mm),
                        print_height_mm = COALESCE(?, print_height_mm),
                        print_format = COALESCE(?, print_format),
                        untrimmed_center_x = NULL, untrimmed_center_y = NULL,
                        untrimmed_width = NULL, untrimmed_height = NULL, untrimmed_angle_deg = NULL,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        center_x,
                        center_y,
                        width,
                        height,
                        angle_deg,
                        quarter_turns % 4,
                        print_width_mm,
                        print_height_mm,
                        print_format,
                        now_iso(),
                        photo_id,
                    ),
                )
            else:
                conn.execute(
                    """
                    UPDATE photos
                    SET center_x = ?, center_y = ?, width = ?, height = ?,
                        angle_deg = ?, quarter_turns = ?,
                        print_width_mm = COALESCE(?, print_width_mm),
                        print_height_mm = COALESCE(?, print_height_mm),
                        print_format = COALESCE(?, print_format),
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        center_x,
                        center_y,
                        width,
                        height,
                        angle_deg,
                        quarter_turns % 4,
                        print_width_mm,
                        print_height_mm,
                        print_format,
                        now_iso(),
                        photo_id,
                    ),
                )
        return self.get_photo(photo_id)

    def update_photo_context(
        self,
        photo_id: str,
        *,
        note: str | None = None,
        people_hint: str | None = None,
        date_hint: str | None = None,
        location_hint: str | None = None,
    ) -> dict[str, Any] | None:
        fields = {
            k: v
            for k, v in {
                "note": note,
                "people_hint": people_hint,
                "date_hint": date_hint,
                "location_hint": location_hint,
            }.items()
            if v is not None
        }
        if not fields:
            return self.get_photo(photo_id)
        sets = ", ".join(f"{k} = ?" for k in fields)
        vals = list(fields.values()) + [now_iso(), photo_id]
        with self.connect() as conn:
            conn.execute(f"UPDATE photos SET {sets}, updated_at = ? WHERE id = ?", vals)
        return self.get_photo(photo_id)

    def update_photo_print_meta(
        self,
        photo_id: str,
        *,
        print_width_mm: float,
        print_height_mm: float,
        print_format: str,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE photos
                SET print_width_mm = ?, print_height_mm = ?, print_format = ?
                WHERE id = ?
                """,
                (print_width_mm, print_height_mm, print_format, photo_id),
            )

    def list_photos_missing_print_meta(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM photos WHERE print_width_mm IS NULL OR print_format = ''"
            ).fetchall()
            return [dict(r) for r in rows]

    def update_photo_back(
        self,
        photo_id: str,
        *,
        back_crop_path: str | None,
        back_thumb_path: str | None,
        back_center_x: float | None,
        back_center_y: float | None,
        back_width: float | None,
        back_height: float | None,
        back_angle_deg: float | None,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE photos
                SET back_crop_path = ?, back_thumb_path = ?,
                    back_center_x = ?, back_center_y = ?,
                    back_width = ?, back_height = ?, back_angle_deg = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    back_crop_path,
                    back_thumb_path,
                    back_center_x,
                    back_center_y,
                    back_width,
                    back_height,
                    back_angle_deg,
                    now_iso(),
                    photo_id,
                ),
            )

    def delete_photo(self, photo_id: str) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM photos WHERE id = ?", (photo_id,))

    def stats(self) -> dict[str, int]:
        with self.connect() as conn:
            batches = conn.execute("SELECT COUNT(*) FROM batches").fetchone()[0]
            sheets = conn.execute("SELECT COUNT(*) FROM sheets").fetchone()[0]
            photos = conn.execute("SELECT COUNT(*) FROM photos").fetchone()[0]
            backs = conn.execute(
                "SELECT COUNT(*) FROM photos WHERE back_crop_path IS NOT NULL"
            ).fetchone()[0]
            return {
                "batches": int(batches),
                "sheets": int(sheets),
                "photos": int(photos),
                "backs": int(backs),
            }
