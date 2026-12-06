from pathlib import Path

import pytest

from backend.libs.context_install import ContextInstallError, install


def test_install_replaces_only_uploaded_context_directories(tmp_path):
    import io
    import zipfile

    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as package:
        package.writestr("classes/warlock/base.md", "# Warlock")
        package.writestr("srd/rules.md", "# Rules")

    installed = install(archive.getvalue(), b"# Source\n", tmp_path / "context")

    assert installed == ["classes", "srd"]
    assert (tmp_path / "context/classes/warlock/base.md").read_text() == "# Warlock"
    assert (tmp_path / "context/classes.PROVENANCE.md").read_bytes() == b"# Source\n"
    assert (tmp_path / "context/srd/PROVENANCE.md").read_bytes() == b"# Source\n"


def test_install_rejects_zip_slip(tmp_path):
    import io
    import zipfile

    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as package:
        package.writestr("../outside.txt", "unsafe")

    with pytest.raises(ContextInstallError, match="unsafe path"):
        install(archive.getvalue(), b"source", tmp_path / "context")


def test_install_requires_provenance(tmp_path):
    import io
    import zipfile

    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as package:
        package.writestr("rules/rule.md", "# Rule")

    with pytest.raises(ContextInstallError, match="PROVENANCE"):
        install(archive.getvalue(), b"", tmp_path / "context")
