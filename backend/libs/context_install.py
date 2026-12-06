"""Secure installation of locally uploaded context archives."""

from __future__ import annotations

import shutil
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

MAX_ARCHIVE_BYTES = 100 * 1024 * 1024
MAX_PROVENANCE_BYTES = 256 * 1024


class ContextInstallError(ValueError):
    """An uploaded context package is not safe or not usable."""


def _safe_member(name: str) -> tuple[str, ...]:
    path = PurePosixPath(name)
    if path.is_absolute() or not path.parts or ".." in path.parts:
        raise ContextInstallError("The archive contains an unsafe path.")
    if any(part in ("", ".") for part in path.parts):
        raise ContextInstallError("The archive contains an invalid path.")
    return path.parts


def install(archive: bytes, provenance: bytes, context_dir: Path) -> list[str]:
    """Install a zip of context directories and a required provenance document.

    Extraction happens in a sibling staging directory and only direct children of the
    configured context directory are replaced. No URL or arbitrary destination is accepted.
    """
    if not archive or len(archive) > MAX_ARCHIVE_BYTES:
        raise ContextInstallError("The context archive is empty or too large.")
    if not provenance or len(provenance) > MAX_PROVENANCE_BYTES:
        raise ContextInstallError("PROVENANCE.md is empty or too large.")

    context_dir = Path(context_dir).resolve()
    context_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="context-install-", dir=context_dir.parent) as raw:
        staging = Path(raw) / "contents"
        staging.mkdir()
        try:
            with zipfile.ZipFile(__import__("io").BytesIO(archive)) as package:
                members = package.infolist()
                if not members:
                    raise ContextInstallError("The context archive is empty.")
                top_levels: set[str] = set()
                total_uncompressed = 0
                for member in members:
                    parts = _safe_member(member.filename)
                    top_levels.add(parts[0])
                    total_uncompressed += member.file_size
                    if total_uncompressed > MAX_ARCHIVE_BYTES:
                        raise ContextInstallError("The unpacked context is too large.")
                    if member.is_dir():
                        continue
                    if len(parts) == 1:
                        raise ContextInstallError("The archive must contain context directories, not loose files.")
                    if member.external_attr >> 16 & 0o170000 == 0o120000:
                        raise ContextInstallError("The archive contains a symbolic link.")
                if not top_levels:
                    raise ContextInstallError("The context archive contains no directories.")
                package.extractall(staging)
        except zipfile.BadZipFile as exc:
            raise ContextInstallError("The context archive is not a valid ZIP file.") from exc

        installed = sorted(top_levels)
        for name in installed:
            provenance_target = (staging / name / "PROVENANCE.md") if name == "srd" else (staging / f"{name}.PROVENANCE.md")
            provenance_target.write_bytes(provenance)
        for name in installed:
            source = (staging / name).resolve()
            if source.parent != staging.resolve():
                raise ContextInstallError("The archive contains an unsafe path.")
            destination = context_dir / name
            if destination.exists() or destination.is_symlink():
                if destination.is_dir() and not destination.is_symlink():
                    shutil.rmtree(destination)
                else:
                    destination.unlink()
            shutil.move(str(source), str(destination))
        destination = context_dir / "PROVENANCE.md"
        destination.write_bytes(provenance)
    return installed
