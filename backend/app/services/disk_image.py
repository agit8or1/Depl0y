"""Uploaded and downloaded disk images on the Depl0y server.

Images come from other people. qemu-img opens files that an image names (a backing file, an
external data file, VMDK extents) with Depl0y's own rights, so an image is inspected before
anything reads it, and refused if it points at another file. The format is always given
explicitly: a guessed format lets the content of a "raw" disk choose its own parser.

Archives are extracted only within limits on size, number of entries and free disk space.
"""
import json
import logging
import os
import shutil
import tarfile
import zipfile
from dataclasses import dataclass
from typing import Iterator, List

from app.core.errors import PublicError
from app.core.logsafe import log_safe
from app.services.disk_convert_remote import MAX_VIRTUAL_SIZE
from app.services.execution import run_local

logger = logging.getLogger(__name__)

QEMU_IMG = "qemu-img"
CONVERT_TIMEOUT = 4 * 3600
MAX_ARCHIVE_ENTRIES = 1000
MAX_EXTRACTED = 500 << 30
RESERVE = 2 << 30               # leave this much free for the database and logs

_FORMATS = {".vmdk": "vmdk", ".vhd": "vpc", ".vhdx": "vhdx", ".qcow2": "qcow2"}
_PROBED = {"raw", "qcow2", "vmdk", "vpc", "vhdx"}


@dataclass(frozen=True)
class DiskImage:
    path: str
    format: str
    virtual_size: int

    @property
    def size_gb(self) -> int:
        return max(1, self.virtual_size // (1 << 30))


def _info(path: str, *options: str) -> dict:
    result = run_local([QEMU_IMG, "info", "--output=json", *options, path], timeout=120)
    if not result.ok:
        logger.warning("qemu-img info %s: %s", log_safe(os.path.basename(path)), log_safe(result.stderr, 500))
        raise PublicError("The disk image is damaged or not in the format its name says")
    try:
        info = json.loads(result.stdout)
        return info if isinstance(info, dict) else {}
    except ValueError:
        raise PublicError("The disk image could not be read") from None


def _format_of(path: str) -> str:
    name = path.lower()
    if name.endswith("-flat.vmdk"):
        return "raw"            # the data half of a VMware disk; its descriptor is not needed
    known = _FORMATS.get(os.path.splitext(name)[1])
    if known:
        return known
    # .img and .raw: cloud images are often qcow2 under these names
    probed = _info(path).get("format")
    if probed not in _PROBED:
        raise PublicError("Unsupported disk image format")
    return probed


def check_info(info: dict, path: str) -> int:
    """The virtual size from `qemu-img info` output; PublicError if the image is unusable or
    refers to other files."""
    data = (info.get("format-specific") or {}).get("data") or {}
    extents = [e.get("filename") for e in data.get("extents") or []]
    if (info.get("backing-filename") or info.get("full-backing-filename") or data.get("data-file")
            or (info.get("format") == "vmdk" and extents != [path])):
        raise PublicError("The disk image refers to other files. Export it as one complete disk "
                          "(no snapshots, linked clones or split files) and try again")
    if info.get("encrypted"):
        raise PublicError("Encrypted disk images are not supported")
    size = info.get("virtual-size")
    if not isinstance(size, int) or not 0 < size <= MAX_VIRTUAL_SIZE:
        raise PublicError("The disk image has an invalid size")
    return size


def inspect(path: str) -> DiskImage:
    """Format and size of an image, or PublicError if it is unusable or refers to other files."""
    if os.path.islink(path) or not os.path.isfile(path):
        raise PublicError("The disk image is not a regular file")
    fmt = _format_of(path)
    info = _info(path, "-f", fmt)
    return DiskImage(path, fmt, check_info(info, path))


def check_space(directory: str, needed: int) -> None:
    if shutil.disk_usage(directory).free < needed + RESERVE:
        raise PublicError("Not enough free disk space on the Depl0y server", 507)


def convert_to_qcow2(image: DiskImage, target: str) -> None:
    """Convert an inspected image (blocking; run it in a worker thread)."""
    measured = run_local([QEMU_IMG, "measure", "--output=json", "-f", image.format, "-O", "qcow2", image.path], timeout=600)
    try:
        needed = int(json.loads(measured.stdout)["required"])
    except (ValueError, KeyError, TypeError):
        needed = image.virtual_size
    check_space(os.path.dirname(target), needed)
    result = run_local([QEMU_IMG, "convert", "-f", image.format, "-O", "qcow2", image.path, target], timeout=CONVERT_TIMEOUT)
    if not result.ok:
        logger.error("qemu-img convert: %s", log_safe(result.stderr, 1000))
        raise PublicError("The disk image could not be converted", 500)


# ── archives ────────────────────────────────────────────────────────────────

def _within(directory: str, name: str) -> bool:
    if name.startswith("/") or ".." in name.split("/"):
        return False
    root = os.path.realpath(directory)
    target = os.path.realpath(os.path.join(directory, name))
    return os.path.commonpath([root, target]) == root


def _check_limits(directory: str, count: int, total: int) -> None:
    if count > MAX_ARCHIVE_ENTRIES:
        raise PublicError(f"The archive has more than {MAX_ARCHIVE_ENTRIES} entries", 413)
    if total > MAX_EXTRACTED:
        raise PublicError("The archive's content is too large", 413)
    check_space(directory, total)


def _regular_members(tar: tarfile.TarFile, directory: str) -> Iterator[tarfile.TarInfo]:
    """Files and folders inside `directory`; links, devices and escaping names are skipped.
    Counts while reading the headers, so an endless archive stops early."""
    total = 0
    for count, member in enumerate(tar, 1):
        total += max(member.size, 0)
        if count > MAX_ARCHIVE_ENTRIES or total > MAX_EXTRACTED:
            _check_limits(directory, count, total)
        if (member.isfile() or member.isdir()) and _within(directory, member.name):
            yield member
        else:
            logger.warning("Archive entry skipped: %s", log_safe(member.name))


def _write_member(tar: tarfile.TarFile, member: tarfile.TarInfo, directory: str) -> None:
    """Write one file or folder. Only names and contents are taken from the archive:
    owners, modes and links are not."""
    root = os.path.realpath(directory)
    target = os.path.realpath(os.path.join(root, member.name))
    if target != root and not target.startswith(root + os.sep):
        raise tarfile.ExtractError("entry outside the target directory")
    if member.isdir():
        os.makedirs(target, exist_ok=True)
        return
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with tar.extractfile(member) as source, open(target, "wb") as out:
        shutil.copyfileobj(source, out, 1024 * 1024)


def extract(archive: str, directory: str) -> None:
    """Extract a tar (OVA) or zip archive. Existing files are not replaced through links,
    because no links are ever extracted. zipfile and tarfile both stop at the declared size."""
    os.makedirs(directory, exist_ok=True)
    if zipfile.is_zipfile(archive) and not tarfile.is_tarfile(archive):
        with zipfile.ZipFile(archive) as z:
            entries: List[zipfile.ZipInfo] = z.infolist()
            _check_limits(directory, len(entries), sum(e.file_size for e in entries))
            for entry in entries:
                if _within(directory, entry.filename):
                    z.extract(entry, directory)
                else:
                    logger.warning("Archive entry skipped: %s", log_safe(entry.filename))
        return
    try:
        with tarfile.open(archive) as tar:
            members = list(_regular_members(tar, directory))
            _check_limits(directory, len(members), sum(m.size for m in members))
            for member in members:
                _write_member(tar, member, directory)
    except (tarfile.TarError, FileExistsError, IsADirectoryError, NotADirectoryError) as exc:
        logger.warning("Archive extraction failed: %s", log_safe(exc))
        raise PublicError("The archive is damaged or not in a supported format") from exc
