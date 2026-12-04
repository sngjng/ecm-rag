import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from service import drm
from service.config import DrmSettings, _expand_env


@pytest.fixture
def fasoo(monkeypatch, tmp_path):
    settings = DrmSettings(
        enabled=True,
        provider="fasoo_jpype",
        fasoo_classpath=str(tmp_path / "*"),
        fasoo_fsdinit_dir=str(tmp_path / "fsdinit"),
        fasoo_fsn_code="test-code",
        jvm_path=str(tmp_path / "libjvm.so"),
        native_library_path=str(tmp_path / "native"),
    )
    monkeypatch.setattr(drm, "get_settings", lambda: SimpleNamespace(
        solutions=SimpleNamespace(drm=settings),
    ))
    packager = Mock()
    started = False

    def start_jvm(*args, **kwargs):
        nonlocal started
        started = True

    jpype = SimpleNamespace(
        isJVMStarted=lambda: started,
        startJVM=Mock(side_effect=start_jvm),
        JClass=Mock(return_value=lambda: packager),
    )
    monkeypatch.setitem(sys.modules, "jpype", jpype)
    return settings, jpype, packager


def test_fasoo_decrypts_fsn_and_reuses_jvm(fasoo, tmp_path):
    settings, jpype, packager = fasoo
    source = tmp_path / "document.xlsx"
    source.write_bytes(b"FSN")
    output = tmp_path / "decrypted.xlsx"
    packager.GetFileType.return_value = 103

    def extract(fsdinit, fsn_code, source_arg, output_arg):
        assert (fsdinit, fsn_code, source_arg) == (
            settings.fasoo_fsdinit_dir, settings.fasoo_fsn_code, str(source.resolve()),
        )
        assert Path(output_arg).name == output.name
        Path(output_arg).write_bytes(b"plaintext")
        return True

    packager.DoExtract.side_effect = extract
    assert drm.decrypt(source, output) == output
    assert output.read_bytes() == b"plaintext"
    assert not list(tmp_path.glob(".fasoo-*"))
    packager.GetFileType.return_value = 29
    assert drm.decrypt(source, tmp_path / "unused.xlsx") == source
    assert packager.DoExtract.call_count == 1
    jpype.startJVM.assert_called_once_with(
        f"-Djava.library.path={settings.native_library_path}",
        jvmpath=settings.jvm_path,
        classpath=[settings.fasoo_classpath],
    )
    jpype.JClass.assert_called_with("com.fasoo.adk.packager.WorkPackager")


def test_unsupported_and_failed_fasoo_files_are_not_returned(fasoo, tmp_path):
    _, _, packager = fasoo
    source = tmp_path / "secured.txt"
    output = tmp_path / "decrypted.txt"
    packager.GetFileType.return_value = 1192
    with pytest.raises(ValueError, match="1192"):
        drm.decrypt(source, output)
    packager.DoExtract.assert_not_called()

    packager.GetFileType.return_value = 103
    packager.getLastErrorNum.return_value = 987

    def failed_extract(*args):
        Path(args[-1]).write_bytes(b"partial")
        return False

    packager.DoExtract.side_effect = failed_extract
    with pytest.raises(RuntimeError, match="987"):
        drm.decrypt(source, output)
    assert not output.exists()
    assert not list(tmp_path.glob(".fasoo-*"))


def test_fasoo_encrypt_passes_sdk_metadata_and_preserves_existing_output(fasoo, tmp_path):
    settings, jpype, packager = fasoo
    source = tmp_path / "document.txt"
    source.write_bytes(b"plaintext")
    output = tmp_path / "secured.txt"
    author = drm.FasooPrincipal("author", "작성자", "TEAM1", "작성팀")
    secondary_principal = drm.FasooPrincipal("second", "담당자", "TEAM2", "운영팀")
    packager.GetFileType.return_value = 29

    def package(*args):
        assert args[:3] == (
            settings.fasoo_fsdinit_dir, settings.fasoo_fsn_code, str(source.resolve()),
        )
        assert args[4:] == (
            output.name, "none", "none",
            "author", "작성자", "TEAM1", "작성팀",
            "second", "담당자", "TEAM2", "운영팀", "policy",
        )
        Path(args[3]).write_bytes(b"secured")
        return True

    packager.DoPackagingFsn2.side_effect = package
    metadata = dict(policy_code="policy", author=author, secondary_principal=secondary_principal)
    assert drm.encrypt(source, output, **metadata) == output
    assert output.read_bytes() == b"secured"
    assert not list(tmp_path.glob(".fasoo-*"))
    jpype.JClass.assert_called_once_with("com.fasoo.fcwpkg.packager.WorkPackager")
    with pytest.raises(FileExistsError):
        drm.encrypt(source, output, **metadata)


def test_disabled_drm_and_legacy_command_still_work(monkeypatch, tmp_path):
    settings = SimpleNamespace(solutions=SimpleNamespace(drm=DrmSettings()))
    monkeypatch.setattr(drm, "get_settings", lambda: settings)
    source = tmp_path / "document.txt"
    output = tmp_path / "decrypted.txt"
    assert drm.decrypt(source, output) == source

    settings.solutions.drm = DrmSettings(enabled=True, command="test-wrapper")

    def run(args, **kwargs):
        assert args == ["test-wrapper", str(source), str(output)]
        assert kwargs == {"check": True, "timeout": 120, "capture_output": True}
        output.write_bytes(b"plaintext")

    monkeypatch.setattr(drm.subprocess, "run", run)
    assert drm.decrypt(source, output) == output


@pytest.mark.parametrize(
    "value, expected", [("", False), ("   ", False), ("false", False), ("true", True)],
)
def test_drm_enabled_from_environment(monkeypatch, value, expected):
    monkeypatch.setenv("RAG_DRM_ENABLED", value)
    data = _expand_env({"enabled": "${RAG_DRM_ENABLED:-false}", "command": "test-wrapper"})
    assert DrmSettings.model_validate(data).enabled is expected


def test_drm_still_rejects_an_invalid_enabled_setting():
    with pytest.raises(ValidationError, match="bool_parsing"):
        DrmSettings.model_validate({"enabled": "enabled"})
