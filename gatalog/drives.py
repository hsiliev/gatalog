"""Find optical drives and tell what is in them (nothing / audio CD / data disc)."""
from __future__ import annotations

import glob
import os
import re
import subprocess
import threading
from dataclasses import dataclass

from . import jobs


@dataclass
class Drive:
    device: str   # /dev/sr0
    name: str     # "HL-DT-ST BD-RE BU40N"

    @property
    def title(self) -> str:
        return f"{self.name} ({self.device})"


@dataclass
class Media:
    kind: str            # none | audio | data
    label: str = ""      # volume label of a data disc
    mount: str = ""      # where a data disc is mounted, if it is


class DriveError(Exception):
    pass


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return " ".join(fh.read().split())
    except OSError:
        return ""


def list_drives() -> list[Drive]:
    drives = []
    for dev in sorted(glob.glob("/dev/sr[0-9]*")):
        base = f"/sys/class/block/{os.path.basename(dev)}/device"
        name = " ".join(x for x in (_read(base + "/vendor"), _read(base + "/model")) if x)
        drives.append(Drive(dev, name or "Optical drive"))
    return drives


def _label(props: dict[str, str]) -> str:
    """The volume label as written on the disc. ID_FS_LABEL has "_" for spaces and other characters;
    ID_FS_LABEL_ENC keeps them, as \\x20 and the like."""
    encoded = props.get("ID_FS_LABEL_ENC")
    if encoded is None:
        return props.get("ID_FS_LABEL", "")
    return re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m[1], 16)), encoded).strip()


def parse_media(props: str, mount: str = "") -> Media:
    """Interpret `udevadm info -q property` output of an optical drive."""
    p = dict(line.split("=", 1) for line in props.splitlines() if "=" in line)
    if p.get("ID_CDROM_MEDIA") != "1":
        return Media("none")
    audio = int(p.get("ID_CDROM_MEDIA_TRACK_COUNT_AUDIO") or 0)
    data = int(p.get("ID_CDROM_MEDIA_TRACK_COUNT_DATA") or 0)
    if audio and not data:
        return Media("audio")
    return Media("data", _label(p), mount)


def _run(cmd: list[str], timeout: int = 30) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def mount_point(device: str) -> str:
    lines = _run(["findmnt", "-n", "-o", "TARGET", "--source", device]).strip().splitlines()
    return lines[0] if lines else ""


def inspect(device: str) -> Media:
    props = _run(["udevadm", "info", "-q", "property", "-n", device])
    media = parse_media(props)
    if media.kind == "data":
        media.mount = mount_point(device)
    return media


def parse_mounted_at(output: str) -> str:
    m = re.search(r"\bat (/\S.*?)\.?\s*$", output.strip())
    return m.group(1) if m else ""


def mount(device: str, cancel: threading.Event | None = None) -> str:
    """Mount a data disc for the current user (udisks, no root needed). Returns the mount point."""
    try:
        out = jobs.run(["udisksctl", "mount", "-b", device, "--no-user-interaction"], timeout=60, cancel=cancel)
    except FileNotFoundError as exc:
        raise DriveError("udisksctl is not installed; mount the disc and use Folder… instead.") from exc
    except subprocess.TimeoutExpired as exc:
        raise DriveError("The drive did not respond.") from exc
    where = parse_mounted_at(out.stdout) or mount_point(device)
    if not where:
        raise DriveError((out.stderr or out.stdout).strip() or f"Could not mount {device}.")
    return where
