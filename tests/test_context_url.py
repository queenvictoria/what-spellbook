import io
import tarfile

from backend.libs import context_install, context_manager


def test_install_accepts_tar_archive(tmp_path):
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w:gz") as package:
        data = b"# Rules"
        info = tarfile.TarInfo("rules/rule.md")
        info.size = len(data)
        package.addfile(info, io.BytesIO(data))
    assert context_install.install(archive.getvalue(), b"# Source", tmp_path / "context") == ["rules"]


def test_download_archive_rejects_non_https():
    try:
        context_manager.download_archive("http://example.com/context.zip")
    except context_manager.ContextManagerError as error:
        assert "HTTPS" in str(error)
    else:
        raise AssertionError("non-HTTPS URL was accepted")
