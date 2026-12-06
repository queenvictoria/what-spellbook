"""Secure installation of locally uploaded context archives."""

from __future__ import annotations

import io
import shutil
import tarfile
import tempfile
import urllib.parse
import urllib.request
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


def _archive_bytes(archive: bytes) -> list[tuple[str, bytes]]:
    """Read ZIP or tar archives into validated member bytes."""
    try:
        with zipfile.ZipFile(io.BytesIO(archive)) as package:
            return [(member.filename, package.read(member)) for member in package.infolist() if not member.is_dir()]
    except zipfile.BadZipFile:
        pass
    try:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:*") as package:
            result = []
            for member in package.getmembers():
                if member.isdir():
                    continue
                if not member.isfile():
                    raise ContextInstallError("The archive contains a symbolic link or special file.")
                extracted = package.extractfile(member)
                if extracted is not None:
                    result.append((member.name, extracted.read()))
            return result
    except (tarfile.TarError, EOFError) as exc:
        raise ContextInstallError("The context archive is not a valid ZIP or tar archive.") from exc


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
        members = _archive_bytes(archive)
        if not members:
            raise ContextInstallError("The context archive is empty.")
        top_levels: set[str] = set()
        total_uncompressed = 0
        for filename, content in members:
            parts = _safe_member(filename)
            top_levels.add(parts[0])
            total_uncompressed += len(content)
            if total_uncompressed > MAX_ARCHIVE_BYTES:
                raise ContextInstallError("The unpacked context is too large.")
            if len(parts) == 1:
                raise ContextInstallError("The archive must contain context directories, not loose files.")
            destination = staging.joinpath(*parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(content)
        if not top_levels:
            raise ContextInstallError("The context archive contains no directories.")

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
        # Keep attribution beside the context it describes. A shared root file would be
        # overwritten by the next installation and could then misdescribe an earlier source.
        for name in installed:
            if name == "srd":
                destination = context_dir / name / "PROVENANCE.md"
            else:
                destination = context_dir / f"{name}.PROVENANCE.md"
            destination.write_bytes(provenance)
    return installed
