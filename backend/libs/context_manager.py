"""Controlled management of installed rules context sources."""

from __future__ import annotations

import io
import shutil
import json
import tarfile
import urllib.parse
import urllib.request
from pathlib import Path


class ContextManagerError(ValueError):
    """A context source could not be changed safely."""


SRD_SOURCE = "https://github.com/downfallx/dnd-5e-srd-markdown/archive/refs/heads/master.tar.gz"


def download_archive(url: str) -> bytes:
    """Download a context archive from an HTTPS archive or repository URL."""
    parsed = urllib.parse.urlparse(url)
    if parsed.hostname == "github.com":
        parts = [part for part in parsed.path.split("/") if part]
        if len(parts) == 2:
            url = f"https://github.com/{parts[0]}/{parts[1]}/archive/refs/heads/main.tar.gz"
            parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ContextManagerError("Context sources must be a valid HTTPS URL.")
    try:
        with urllib.request.urlopen(url, timeout=60) as response:
            data = response.read()
    except Exception as exc:
        raise ContextManagerError(f"Could not download the context source: {exc}") from exc
    if not data:
        raise ContextManagerError("The downloaded context source was empty.")
    return data


def delete(source: str, context_dir: Path) -> None:
    """Delete one installed context source under ``context_dir``."""
    names = {
        "srd": ("srd",),
        "ionas-politis": ("DnD-Character-Sheet-Helper", "DnD-Vault-Companion-main"),
        "classes": ("classes",),
    }
    candidates = names.get(source)
    root = Path(context_dir)
    if candidates is None:
        if not source or source in {".", ".."} or "/" in source or "\\" in source:
            raise ContextManagerError("Unknown context source.")
        candidates = (source,)
    target = next((root / name for name in candidates if (root / name).exists()), None)
    if target is None:
        raise ContextManagerError("That context is not installed.")
    if target.is_symlink() or target.is_file():
        target.unlink()
    else:
        shutil.rmtree(target)
    provenance_names = (
        ("DnD-Character-Sheet-Helper.PROVENANCE.md", "DnD-Vault-Companion-main.PROVENANCE.md")
        if source == "ionas-politis"
        else (f"{target.name}.PROVENANCE.md",)
    )
    for name in provenance_names:
        provenance = root / name
        if provenance.is_file() or provenance.is_symlink():
            provenance.unlink()


def update_srd(context_dir: Path) -> None:
    """Download and replace the SRD Markdown source from its published repository."""
    try:
        archive = download_archive(SRD_SOURCE)
    except ContextManagerError as exc:
        raise ContextManagerError(f"Could not download the SRD: {exc}") from exc

    staging = Path(context_dir).parent / ".srd-update"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    try:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as package:
            members = [member for member in package.getmembers() if member.isfile()]
            markdown = [member for member in members if member.name.endswith(".md")]
            if not markdown:
                raise ContextManagerError("The downloaded SRD contained no Markdown files.")
            package.extractall(staging, filter="data")
        root = next(staging.iterdir())
        source = root / "srd"
        if not source.is_dir():
            source = root
        files = list(source.glob("*.md"))
        if not files:
            raise ContextManagerError("The downloaded SRD contained no top-level Markdown files.")
        target = Path(context_dir) / "srd"
        replacement = Path(context_dir) / ".srd-replacement"
        if replacement.exists():
            shutil.rmtree(replacement)
        shutil.copytree(source, replacement)
        if target.exists():
            shutil.rmtree(target)
        replacement.rename(target)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
