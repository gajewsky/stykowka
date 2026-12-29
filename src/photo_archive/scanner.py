"""SANE flatbed scanner interface (adapted from zhitko/immich-scanner, MIT)."""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

_DEVICE_LINE = re.compile(r"device `([^']+)' is a (.+)$")


@dataclass(frozen=True)
class ScannerDevice:
    name: str
    description: str


class ScannerError(Exception):
    """Raised when SANE device discovery or capture fails."""


def parse_device_list(output: str) -> list[ScannerDevice]:
    devices: list[ScannerDevice] = []
    for raw_line in output.splitlines():
        match = _DEVICE_LINE.search(raw_line.strip())
        if match is None:
            continue
        name = match.group(1)
        # Skip webcam V4L virtual devices so real flatbed scanners are selected first.
        if name.startswith("v4l:"):
            continue
        devices.append(ScannerDevice(name=name, description=match.group(2).strip()))
    return devices


def build_scan_command(
    *,
    device_name: str,
    resolution_dpi: int,
    destination: Path,
    mode: str = "Color",
    image_format: str = "tiff",
) -> list[str]:
    """Build a `scanimage` command capturing the full flatbed uncompressed."""
    pixma = re.search(r"(?:^|:)pixma:", device_name) is not None
    epsonscan2 = re.search(r"(?:^|:)epsonscan2:", device_name) is not None

    resolved_mode = mode
    if pixma:
        resolved_mode = {"Color": "48 bits color", "Gray": "16 bits gray"}.get(mode, mode)
    elif epsonscan2:
        resolved_mode = {"Gray": "Grayscale"}.get(mode, mode)

    command = [
        "scanimage",
        f"--format={image_format}",
        f"--mode={resolved_mode}",
        f"--resolution={resolution_dpi}",
        f"--output-file={destination}",
    ]
    if not pixma and not epsonscan2:
        command.append("--depth=16")
    if device_name:
        command.extend(["--device-name", device_name])
    return command


class SaneScanner:
    """Drive a USB flatbed scanner through SANE's `scanimage`."""

    def __init__(self, list_timeout: float = 30.0, scan_timeout: float = 600.0) -> None:
        self._list_timeout = list_timeout
        self._scan_timeout = scan_timeout

    def list_devices(self) -> list[ScannerDevice]:
        try:
            completed = subprocess.run(
                ["scanimage", "-L"],
                capture_output=True,
                text=True,
                timeout=self._list_timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise ScannerError("scanimage is not installed") from exc
        except subprocess.TimeoutExpired as exc:
            raise ScannerError("scanimage -L timed out") from exc
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "scanimage -L failed").strip()
            raise ScannerError(detail)
        return parse_device_list(completed.stdout)

    def scan(
        self,
        *,
        destination: Path,
        resolution_dpi: int,
        device_name: str = "",
        mode: str = "Color",
    ) -> str:
        resolved_device = device_name
        if not resolved_device:
            devices = self.list_devices()
            if not devices:
                raise ScannerError("Nie wykryto żadnego skanera SANE")
            resolved_device = devices[0].name

        destination.parent.mkdir(parents=True, exist_ok=True)
        command = build_scan_command(
            device_name=resolved_device,
            resolution_dpi=resolution_dpi,
            destination=destination,
            mode=mode,
            image_format="tiff",
        )
        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=self._scan_timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise ScannerError("scanimage is not installed") from exc
        except subprocess.TimeoutExpired as exc:
            raise ScannerError("Skanowanie przekroczyło limit czasu") from exc
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "scanimage failed").strip()
            raise ScannerError(detail)
        if not destination.is_file() or destination.stat().st_size == 0:
            raise ScannerError("scanimage zakończył się bez zapisania pliku")
        return resolved_device
