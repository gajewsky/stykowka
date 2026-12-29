"""Multi-photo flatbed detection, rotated-rect cropping, and back-side pairing.

Core `OpenCvPhotoDetector` and `crop_rotated_rect` are derived from
`zhitko/immich-scanner` (Copyright (c) 2026 Vladimir, MIT License).
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np


@dataclass(frozen=True)
class DetectedRegion:
    """Rotated rectangle in original-image pixels.

    `angle_deg` is clockwise-positive with Y down, in (-45, 45].
    """

    center_x: float
    center_y: float
    width: float
    height: float
    angle_deg: float


@dataclass(frozen=True)
class DetectorConfig:
    max_edge: int = 1400
    min_area_ratio: float = 0.004
    min_side_ratio: float = 0.02
    max_aspect_ratio: float = 5.0
    border_fraction: float = 0.012
    bezel_fraction: float = 0.004
    min_tolerance: int = 12
    max_tolerance: int = 36
    min_fill_ratio: float = 0.28
    edge_inset_px: float = 1.0
    recovery_min_fill_ratio: float = 0.9
    recovery_min_area_gain: float = 1.12
    trim_margins: bool = False
    trim_patch_edge: int = 1200
    trim_light_drops: tuple[int, ...] = (12, 30)
    trim_line_fill: float = 0.9
    trim_max_fraction: float = 0.1
    trim_run_fraction: float = 0.015
    trim_segments: int = 8
    trim_max_tilt_deg: float = 1.5
    trim_extra_fraction: float = 0.002
    trim_bevel_fraction: float = 0.0045


def rotated_rect_corners(
    center_x: float,
    center_y: float,
    width: float,
    height: float,
    angle_deg: float,
) -> np.ndarray:
    """Corners in order: top-left, top-right, bottom-right, bottom-left."""
    radians = np.deg2rad(angle_deg)
    cos, sin = np.cos(radians), np.sin(radians)
    half_w, half_h = width / 2.0, height / 2.0
    local = ((-half_w, -half_h), (half_w, -half_h), (half_w, half_h), (-half_w, half_h))
    return np.array(
        [(center_x + x * cos - y * sin, center_y + x * sin + y * cos) for x, y in local],
        dtype=np.float32,
    )


def crop_rotated_rect(
    image: np.ndarray,
    center_x: float,
    center_y: float,
    width: float,
    height: float,
    angle_deg: float,
) -> np.ndarray:
    crop_w = max(1, int(round(width)))
    crop_h = max(1, int(round(height)))
    source = rotated_rect_corners(center_x, center_y, width, height, angle_deg)
    destination = np.array(
        [[0, 0], [crop_w, 0], [crop_w, crop_h], [0, crop_h]],
        dtype=np.float32,
    )
    matrix = cv2.getPerspectiveTransform(source, destination)
    return cv2.warpPerspective(
        image,
        matrix,
        (crop_w, crop_h),
        flags=cv2.INTER_LANCZOS4,
        borderMode=cv2.BORDER_REPLICATE,
    )


def apply_quarter_turns(image: np.ndarray, quarter_turns: int) -> np.ndarray:
    """Rotate clockwise by 90 degrees for each turn."""
    turns = quarter_turns % 4
    if turns == 0:
        return image
    return np.ascontiguousarray(np.rot90(image, k=-turns))


def upright_crop(
    image: np.ndarray,
    center_x: float,
    center_y: float,
    width: float,
    height: float,
    angle_deg: float,
    quarter_turns: int = 0,
) -> np.ndarray:
    cropped = crop_rotated_rect(image, center_x, center_y, width, height, angle_deg)
    return apply_quarter_turns(cropped, quarter_turns)


def resize_max_edge(image: np.ndarray, max_edge: int) -> np.ndarray:
    height, width = image.shape[:2]
    longest = max(height, width)
    if longest <= max_edge:
        return image
    scale = max_edge / longest
    size = (max(1, int(round(width * scale))), max(1, int(round(height * scale))))
    return cv2.resize(image, size, interpolation=cv2.INTER_AREA)


class OpenCvPhotoDetector:
    """Separate prints from a black or white flatbed lid via border flood-fill."""

    def __init__(self, config: DetectorConfig | None = None) -> None:
        self._config = config or DetectorConfig()

    def detect(self, image: np.ndarray) -> list[DetectedRegion]:
        if image.ndim != 3 or image.shape[2] != 3:
            raise ValueError("detector expected an HxWx3 RGB image")
        height, width = image.shape[:2]
        if min(height, width) < 32:
            return []
        small, scale_x, scale_y = _downscale(image, self._config.max_edge)
        gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
        foreground, lid_level = self._foreground_mask(small, gray)
        regions = self._recover_faded_regions(gray, self._regions(foreground))
        bg_mask = 255 - foreground
        regions = [_trim_backdrop_edges(bg_mask, region) for region in regions]
        found = [
            DetectedRegion(
                center_x=region.center_x * scale_x,
                center_y=region.center_y * scale_y,
                width=region.width * scale_x,
                height=region.height * scale_y,
                angle_deg=region.angle_deg,
            )
            for region in regions
        ]
        if self._config.trim_margins and found:
            full_gray = gray if small is image else cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
            found = [self._trim_margins(full_gray, region, lid_level) for region in found]
        return sort_reading_order(found)

    def _recover_faded_regions(
        self, gray: np.ndarray, regions: list[DetectedRegion]
    ) -> list[DetectedRegion]:
        if not regions:
            return regions
        edges = cv2.Canny(cv2.GaussianBlur(gray, (3, 3), 0), 10, 30)
        kernel = _odd_size(min(gray.shape) * 0.004)
        edges = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, np.ones((kernel, kernel), np.uint8))
        candidates = self._regions(edges, min_fill_ratio=self._config.recovery_min_fill_ratio)

        recovered = list(regions)
        for candidate in sorted(candidates, key=lambda item: item.width * item.height):
            overlaps = [overlap_fraction(candidate, region) for region in regions]
            matches = [index for index, overlap in enumerate(overlaps) if overlap > 0.1]
            if len(matches) != 1:
                continue
            index = matches[0]
            region = regions[index]
            if overlaps[index] < 0.9:
                continue
            if candidate.width * candidate.height < (
                self._config.recovery_min_area_gain * region.width * region.height
            ):
                continue
            recovered[index] = candidate
        # Drop any smaller fragment now enclosed inside a recovered parent region.
        kept: list[DetectedRegion] = []
        for candidate in sorted(recovered, key=lambda r: r.width * r.height, reverse=True):
            if any(overlap_fraction(parent, candidate) >= 0.7 for parent in kept):
                continue
            kept.append(candidate)
        return kept

    def _trim_margins(
        self, gray: np.ndarray, region: DetectedRegion, lid_level: float
    ) -> DetectedRegion:
        config = self._config
        patch = crop_rotated_rect(
            gray, region.center_x, region.center_y, region.width, region.height, region.angle_deg
        )
        patch_h, patch_w = patch.shape[:2]
        patch = resize_max_edge(patch, config.trim_patch_edge)
        scale_x = patch_w / patch.shape[1]
        scale_y = patch_h / patch.shape[0]
        light_level = max(lid_level, 220.0)
        run = max(6, int(round(min(patch.shape[:2]) * config.trim_run_fraction)))

        def depth(lines: np.ndarray) -> float:
            return max(
                _side_depth(
                    lines,
                    light_level - drop,
                    config.trim_line_fill,
                    config.trim_max_fraction,
                    run,
                    config.trim_segments,
                    config.trim_max_tilt_deg,
                )
                for drop in config.trim_light_drops
            )

        extra = config.trim_extra_fraction * min(region.width, region.height)
        bevel = config.trim_bevel_fraction * min(region.width, region.height)
        top, bottom, left, right = (
            max(bevel, side + extra) if side > 0 else bevel
            for side in (
                depth(patch) * scale_y,
                depth(patch[::-1]) * scale_y,
                depth(patch.T) * scale_x,
                depth(patch.T[::-1]) * scale_x,
            )
        )
        width = region.width - left - right
        height = region.height - top - bottom
        if width < region.width * 0.5 or height < region.height * 0.5:
            return region
        shift_x = (left - right) / 2
        shift_y = (top - bottom) / 2
        radians = np.deg2rad(region.angle_deg)
        cos, sin = float(np.cos(radians)), float(np.sin(radians))
        return DetectedRegion(
            center_x=region.center_x + shift_x * cos - shift_y * sin,
            center_y=region.center_y + shift_x * sin + shift_y * cos,
            width=width,
            height=height,
            angle_deg=region.angle_deg,
        )

    def _foreground_mask(self, rgb: np.ndarray, gray: np.ndarray) -> tuple[np.ndarray, float]:
        height, width = gray.shape
        band = max(4, int(round(min(height, width) * 0.04)))
        border_g = np.concatenate(
            [
                gray[:band, :].ravel(),
                gray[-band:, :].ravel(),
                gray[:, :band].ravel(),
                gray[:, -band:].ravel(),
            ]
        )
        border_rgb = np.concatenate(
            [
                rgb[:band, :].reshape(-1, 3),
                rgb[-band:, :].reshape(-1, 3),
                rgb[:, :band].reshape(-1, 3),
                rgb[:, -band:].reshape(-1, 3),
            ],
            axis=0,
        )

        # 3x3 local grayscale std separates smooth flat backdrop (bristol/lid) from
        # textured dark photo areas (trees, water, rocks) while keeping narrow ~3px gaps open.
        gf = gray.astype(np.float32)
        mean = cv2.blur(gf, (3, 3))
        sq_mean = cv2.blur(gf * gf, (3, 3))
        local_std = np.sqrt(np.maximum(0.0, sq_mean - mean * mean))

        best_mask: np.ndarray | None = None
        best_level = float(np.median(border_g))
        best_score: tuple[int, float] | None = None
        for level in _lid_levels(border_g):
            near_mask = np.abs(border_g.astype(np.float32) - level) <= 18.0
            if int(near_mask.sum()) < 20:
                near_mask = np.abs(border_g.astype(np.float32) - level) <= 30.0
            bg_rgb = np.median(border_rgb[near_mask], axis=0).astype(np.float32)
            mad_rgb = np.median(np.abs(border_rgb[near_mask].astype(np.float32) - bg_rgb), axis=0)
            bg_mad = float(np.max(mad_rgb))

            mask = self._flood_foreground(rgb, local_std, level, bg_rgb, bg_mad)
            score = _region_score(self._regions(mask))
            if best_score is None or score > best_score:
                best_mask = mask
                best_level = level
                best_score = score
        assert best_mask is not None
        return best_mask, best_level

    def _flood_foreground(
        self,
        rgb: np.ndarray,
        local_std: np.ndarray,
        level: float,
        bg_rgb: np.ndarray,
        bg_mad: float,
    ) -> np.ndarray:
        height, width = rgb.shape[:2]
        tol_rgb = max(11.0, min(20.0, bg_mad * 5.0 + 8.0))
        core_tol = max(7.0, bg_mad * 3.0 + 3.0)
        std_cap = max(8.0, bg_mad * 5.0 + 4.0)

        signed_diff = rgb.astype(np.float32) - bg_rgb
        max_diff = np.max(np.abs(signed_diff), axis=2)
        chroma_shift = np.max(signed_diff, axis=2) - np.min(signed_diff, axis=2)

        # Background pixels must match the backdrop's 3D RGB & neutrality (blocking leaks into
        # dark tinted trees/rocks/water) and be smooth unless dead-center on the backdrop color.
        is_bg_candidate = (
            ((max_diff <= core_tol) & (chroma_shift <= 9.0))
            | ((max_diff <= tol_rgb) & (chroma_shift <= 9.0) & (local_std <= std_cap))
        )

        _num_labels, labels = cv2.connectedComponents(is_bg_candidate.astype(np.uint8), connectivity=4)
        border_labels: set[int] = set()
        for frac in (0.0, 0.015, 0.03):
            ox = max(0, int(round(width * frac)))
            oy = max(0, int(round(height * frac)))
            border_labels.update(np.unique(labels[oy, ox : width - ox]).tolist())
            border_labels.update(np.unique(labels[height - 1 - oy, ox : width - ox]).tolist())
            border_labels.update(np.unique(labels[oy : height - oy, ox]).tolist())
            border_labels.update(np.unique(labels[oy : height - oy, width - 1 - ox]).tolist())
        border_labels.discard(0)

        bg_mask = np.isin(labels, list(border_labels))
        foreground = np.where(bg_mask, 0, 255).astype(np.uint8)
        # Keep close kernel tight so closely spaced prints (~2-3 mm apart) never merge.
        kernel = _odd_size(min(height, width) * 0.003)
        closed = cv2.morphologyEx(
            foreground,
            cv2.MORPH_CLOSE,
            cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (kernel, kernel)),
        )
        open_size = _odd_size(max(3, kernel))
        opened = cv2.morphologyEx(
            closed,
            cv2.MORPH_OPEN,
            cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (open_size, open_size)),
        )
        frame = max(2, int(round(min(height, width) * self._config.bezel_fraction)))
        cleaned = _clear_thin_border(opened, frame)
        # When scanning against a dark backdrop (e.g. A4 black bristol on a wider white bed),
        # thin strips of exposed white lid along the bed rim (<= 4.5% deep) can touch a print
        # near the edge. Clear only thin edge runs; real prints extend much deeper (> 20%).
        if level < 100.0:
            lid_rim = max(frame, int(round(min(height, width) * 0.06)))
            cleaned = _clear_thin_border(cleaned, lid_rim)
        return cleaned

    def _regions(
        self, foreground: np.ndarray, *, min_fill_ratio: float | None = None
    ) -> list[DetectedRegion]:
        height, width = foreground.shape
        contours, _hierarchy = cv2.findContours(
            foreground, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
        )
        min_area = self._config.min_area_ratio * height * width
        min_side = self._config.min_side_ratio * min(height, width)
        inset = self._config.edge_inset_px * 2
        if min_fill_ratio is None:
            min_fill_ratio = self._config.min_fill_ratio
        found: list[DetectedRegion] = []
        for contour in contours:
            area = cv2.contourArea(contour)
            if area < min_area:
                continue
            (center_x, center_y), (rect_w, rect_h), angle = cv2.minAreaRect(contour)
            if rect_w < min_side or rect_h < min_side:
                continue
            aspect = max(rect_w, rect_h) / max(1.0, min(rect_w, rect_h))
            if aspect > self._config.max_aspect_ratio:
                continue
            if rect_w * rect_h > 0.98 * width * height:
                continue
            if area < min_fill_ratio * rect_w * rect_h:
                continue
            rect_w, rect_h, angle = normalize_rect(rect_w, rect_h, angle)
            found.append(
                DetectedRegion(
                    center_x=float(center_x),
                    center_y=float(center_y),
                    width=max(1.0, float(rect_w) - inset),
                    height=max(1.0, float(rect_h) - inset),
                    angle_deg=float(angle),
                )
            )
        return found


def _trim_backdrop_edges(
    bg_mask: np.ndarray,
    region: DetectedRegion,
    *,
    min_bg_fill: float = 0.92,
    max_fraction: float = 0.15,
) -> DetectedRegion:
    """Trim pure backdrop strips left along recovered Canny edges (e.g. faint bristol creases)."""
    patch = crop_rotated_rect(
        bg_mask,
        region.center_x,
        region.center_y,
        region.width,
        region.height,
        region.angle_deg,
    )
    ph, pw = patch.shape[:2]
    if min(ph, pw) < 20:
        return region

    def edge_trim(lines: np.ndarray) -> float:
        limit = int(round(lines.shape[0] * max_fraction))
        fill = (lines[:limit] > 127).mean(axis=1)
        depth = 0
        for i in range(limit):
            if fill[i] >= min_bg_fill:
                depth = i + 1
            else:
                break
        return float(depth)

    top = edge_trim(patch)
    bottom = edge_trim(patch[::-1])
    left = edge_trim(patch.T)
    right = edge_trim(patch.T[::-1])
    new_w = region.width - left - right
    new_h = region.height - top - bottom
    if new_w < region.width * 0.5 or new_h < region.height * 0.5:
        return region
    shift_x = (left - right) / 2.0
    shift_y = (top - bottom) / 2.0
    radians = np.deg2rad(region.angle_deg)
    cos, sin = float(np.cos(radians)), float(np.sin(radians))
    return DetectedRegion(
        center_x=region.center_x + shift_x * cos - shift_y * sin,
        center_y=region.center_y + shift_x * sin + shift_y * cos,
        width=new_w,
        height=new_h,
        angle_deg=region.angle_deg,
    )


def pair_back_regions(
    front_regions: list[tuple[str, float, float]],
    front_size: tuple[int, int],
    back_regions: list[DetectedRegion],
    back_size: tuple[int, int],
    *,
    flip_axis: str = "horizontal",
) -> list[tuple[str, DetectedRegion]]:
    """Pair back-side crops to front photos using normalized bed coordinates.

    `front_regions` is [(photo_id, center_x, center_y), ...].
    When photos are flipped in place like turning a page (`flip_axis="horizontal"`),
    each print stays at the same Y position while X mirrors (`1 - x`).
    When prints are flipped one-by-one in their own spot (`flip_axis="in_place"`),
    both X and Y stay approximately the same.
    """
    if not front_regions or not back_regions:
        return []

    fw, fh = front_size
    bw, bh = back_size

    front_norm = [(pid, cx / fw, cy / fh) for pid, cx, cy in front_regions]
    back_norm = []
    for region in back_regions:
        bx = region.center_x / bw
        by = region.center_y / bh
        if flip_axis == "horizontal":
            bx = 1.0 - bx
        elif flip_axis == "vertical":
            by = 1.0 - by
        back_norm.append((region, bx, by))

    # Greedy nearest-neighbor matching (beds have 1..6 prints, so greedy optimal is exact in practice).
    pairs_with_dist: list[tuple[float, str, DetectedRegion]] = []
    for pid, fx, fy in front_norm:
        for region, bx, by in back_norm:
            dist = ((fx - bx) ** 2 + (fy - by) ** 2) ** 0.5
            pairs_with_dist.append((dist, pid, region))
    pairs_with_dist.sort(key=lambda item: item[0])

    used_fronts: set[str] = set()
    used_backs: set[int] = set()
    matched: list[tuple[str, DetectedRegion]] = []
    for dist, pid, region in pairs_with_dist:
        back_key = id(region)
        if pid in used_fronts or back_key in used_backs:
            continue
        if dist > 0.35:
            continue
        used_fronts.add(pid)
        used_backs.add(back_key)
        matched.append((pid, region))
    return matched


def normalize_rect(width: float, height: float, angle: float) -> tuple[float, float, float]:
    while angle > 45:
        angle -= 90
        width, height = height, width
    while angle <= -45:
        angle += 90
        width, height = height, width
    return width, height, angle


def overlap_fraction(a: DetectedRegion, b: DetectedRegion) -> float:
    smaller = min(a.width * a.height, b.width * b.height)
    if smaller <= 0:
        return 0.0
    kind, points = cv2.rotatedRectangleIntersection(
        ((a.center_x, a.center_y), (a.width, a.height), a.angle_deg),
        ((b.center_x, b.center_y), (b.width, b.height), b.angle_deg),
    )
    if kind == cv2.INTERSECT_NONE or points is None or len(points) < 3:
        return 0.0
    hull = cv2.convexHull(points.astype(np.float32))
    return float(cv2.contourArea(hull)) / smaller


def sort_reading_order(regions: list[DetectedRegion]) -> list[DetectedRegion]:
    if not regions:
        return []
    heights = sorted(region.height for region in regions)
    row_tolerance = max(20.0, heights[len(heights) // 2] * 0.45)
    rows: list[list[DetectedRegion]] = []
    for region in sorted(regions, key=lambda item: item.center_y):
        placed = False
        for row in rows:
            average_y = sum(item.center_y for item in row) / len(row)
            if abs(region.center_y - average_y) <= row_tolerance:
                row.append(region)
                placed = True
                break
        if not placed:
            rows.append([region])
    ordered: list[DetectedRegion] = []
    for row in rows:
        ordered.extend(sorted(row, key=lambda item: item.center_x))
    return ordered


def _downscale(image: np.ndarray, max_edge: int) -> tuple[np.ndarray, float, float]:
    height, width = image.shape[:2]
    scale = min(1.0, max_edge / max(height, width))
    small_w = max(1, int(round(width * scale)))
    small_h = max(1, int(round(height * scale)))
    if small_w == width and small_h == height:
        return image, 1.0, 1.0
    small = cv2.resize(image, (small_w, small_h), interpolation=cv2.INTER_AREA)
    return small, width / small_w, height / small_h


def _border_seeds(gray: np.ndarray, median: float, tolerance: int) -> list[tuple[int, int]]:
    height, width = gray.shape
    step = max(4, min(height, width) // 80)
    # Sample both the outer rim and inset rings (2%, 4%) so an A4 black bristol
    # sitting inside a slightly wider white lid is always seeded reliably.
    offsets = sorted({0, max(2, int(min(height, width) * 0.02)), max(4, int(min(height, width) * 0.04))})
    seeds: list[tuple[int, int]] = []

    def consider(x: int, y: int) -> None:
        if 0 <= x < width and 0 <= y < height and abs(int(gray[y, x]) - median) <= tolerance + 2:
            seeds.append((x, y))

    for off in offsets:
        for x in range(off, width - off, step):
            consider(x, off)
            consider(x, height - 1 - off)
        for y in range(off, height - off, step):
            consider(off, y)
            consider(width - 1 - off, y)
    if seeds:
        return seeds
    return [(0, 0), (width - 1, 0), (0, height - 1), (width - 1, height - 1)]


def _lid_levels(border: np.ndarray) -> list[float]:
    median = float(np.median(border))
    levels = [median]
    gap = 20
    low = border[border < median - gap]
    high = border[border > median + gap]
    enough = 0.06 * border.size
    # Evaluate dark and light halves independently so a white scanner rim (median ~240)
    # never hides a black bristol backdrop (intensity ~45).
    for subset in (low, high):
        if subset.size > enough:
            extra = float(np.median(subset))
            if all(abs(extra - level) > 15 for level in levels):
                levels.append(extra)
    return levels


def _region_score(regions: list[DetectedRegion]) -> tuple[int, float]:
    return (len(regions), sum(region.width * region.height for region in regions))


def _clear_thin_border(foreground: np.ndarray, frame: int) -> np.ndarray:
    if frame < 1:
        return foreground
    kept = foreground.copy()
    present = foreground > 0
    _clear_edge(kept, _inward_runs(present), frame, "top")
    _clear_edge(kept, _inward_runs(present[::-1]), frame, "bottom")
    _clear_edge(kept, _inward_runs(present.T), frame, "left")
    _clear_edge(kept, _inward_runs(present.T[::-1]), frame, "right")
    return kept


def _inward_runs(edge: np.ndarray) -> np.ndarray:
    depth = edge.shape[0]
    blocked = ~edge
    run = np.where(blocked.any(axis=0), blocked.argmax(axis=0), depth)
    return run.astype(np.int32)


def _clear_edge(kept: np.ndarray, runs: np.ndarray, frame: int, side: str) -> None:
    clear = (runs > 0) & (runs <= frame)
    height, width = kept.shape
    for depth in range(frame):
        band = clear & (runs > depth)
        if side == "top":
            kept[depth, band] = 0
        elif side == "bottom":
            kept[height - 1 - depth, band] = 0
        elif side == "left":
            kept[band, depth] = 0
        else:
            kept[band, width - 1 - depth] = 0


def _side_depth(
    lines: np.ndarray,
    threshold: float,
    line_fill: float,
    max_fraction: float,
    run: int,
    segments: int,
    max_tilt_deg: float,
) -> float:
    span = lines.shape[1]
    skip = span // 10
    core = lines[:, skip : span - skip]
    limit = int(lines.shape[0] * max_fraction)
    if limit < 1 or core.shape[1] < segments:
        return 0.0
    light = core[: limit + run] >= threshold
    positions: list[float] = []
    depths: list[int] = []
    offset = skip
    for segment in np.array_split(light, segments, axis=1):
        depth = _margin_depth(segment.mean(axis=1) >= line_fill, limit, run)
        if depth is not None:
            positions.append(offset + segment.shape[1] / 2)
            depths.append(depth)
        offset += segment.shape[1]
    if len(depths) < max(2, segments // 2):
        return 0.0
    x = np.array(positions)
    y = np.array(depths, dtype=np.float64)
    max_slope = float(np.tan(np.deg2rad(max_tilt_deg)))
    slopes = [(y[j] - y[i]) / (x[j] - x[i]) for i in range(len(y)) for j in range(i + 1, len(y))]
    slope = float(np.clip(np.median(slopes), -max_slope, max_slope))
    intercept = float(np.median(y - slope * x))
    inliers = np.abs(y - (intercept + slope * x)) <= max(2.0, run / 2)
    if inliers.sum() < max(segments / 2, 0.75 * len(y)):
        return 0.0
    if inliers.sum() >= 2:
        slope, intercept = np.polyfit(x[inliers], y[inliers], 1)
        slope = float(np.clip(slope, -max_slope, max_slope))
        intercept = float(np.mean(y[inliers] - slope * x[inliers]))
    deepest = max(intercept, intercept + slope * span)
    return float(np.clip(deepest, 0, limit))


def _margin_depth(margin: np.ndarray, limit: int, run: int) -> int | None:
    picture = ~margin
    for start in range(limit):
        if picture[start : start + run].all():
            if start == 0 or margin[:start].mean() < 0.5:
                return 0
            return start
    return None


def _odd_size(value: float) -> int:
    size = max(3, int(round(value)))
    if size % 2 == 0:
        size += 1
    return size
