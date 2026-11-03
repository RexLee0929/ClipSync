"""版本检查只使用临时产物，不访问或修改已有发布包。"""
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import check_version as gate
import build_windows as build


def test_version_gate(tmp_path):
    props = tmp_path / "installer" / "version.props"
    props.parent.mkdir()
    props.write_bytes((ROOT / "installer" / "version.props").read_bytes())
    version = gate.props_version(props)
    internal = tmp_path / "artifacts" / "ClipSync" / "_internal"
    internal.mkdir(parents=True)
    bundled = internal / "version.props"
    bundled.write_bytes(props.read_bytes())
    (internal.parent / "ClipSync.exe").touch()
    installer = tmp_path / "artifacts" / f"ClipSync-{version}-setup.exe"
    installer.touch()

    def check(stage, pe):
        with patch.object(gate, "ROOT", tmp_path), patch.object(gate, "pe_version", return_value=pe), \
                patch.object(sys, "argv", ["check_version", "--stage", stage]):
            return gate.main()

    assert check("source", "") == 0
    assert check("exe", version) == 0
    assert check("exe", version + "9") == 1
    assert check("installer", version) == 0
    installer.unlink()
    assert check("installer", version) == 1
    bundled.unlink()
    assert check("exe", version) == 1
    props.write_text("<Version>0.0.0</Version>", encoding="utf-8")
    assert check("source", "") == 1


def test_version_metadata(tmp_path):
    props = tmp_path / "installer" / "version.props"
    props.parent.mkdir()
    props.write_bytes((ROOT / "installer" / "version.props").read_bytes())
    with patch.object(build, "ROOT", tmp_path), patch.object(build, "BUILD", tmp_path / "build"):
        text = build.write_version_file().read_text(encoding="utf-8")
    assert gate.props_version(props) in text
    assert "Rex Lee" in text
    assert "ClipSync" in text


@pytest.mark.parametrize("content", [None, b"", b"\xff", b"<broken>",
    b"<Project><PropertyGroup><Version>0.0.0</Version></PropertyGroup></Project>",
    b"<Project><PropertyGroup><Version>1.2.bad</Version></PropertyGroup></Project>",
    b"<Project><PropertyGroup><Version>65536.1.2</Version></PropertyGroup></Project>"])
def test_runtime_selftest_rejects_bad_version(tmp_path, monkeypatch, content):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("CLIPSYNC_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("CLIPSYNC_DATA_DIR", str(tmp_path / "data"))
    sys.path.insert(0, str(ROOT / "client"))
    sys.path.insert(0, str(ROOT / "client" / "windows"))
    from clipsync_win import app, version
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    if content is not None:
        (tmp_path / "version.props").write_bytes(content)
    assert version._read_props_version() == (0, 0, 0, 0)
    assert app.selftest() == 1


def test_runtime_selftest_accepts_matching_version(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("CLIPSYNC_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("CLIPSYNC_DATA_DIR", str(tmp_path / "data"))
    sys.path.insert(0, str(ROOT / "client"))
    sys.path.insert(0, str(ROOT / "client" / "windows"))
    from clipsync_win import app, version
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    (tmp_path / "version.props").write_text(
        f"<Project><PropertyGroup><Version>{version.version_string()}</Version></PropertyGroup></Project>", encoding="utf-8")
    assert version._read_props_version() == (version.VERSION_MAJOR, version.VERSION_MINOR, version.VERSION_PATCH, 0)
    assert app.selftest() == 0
    (tmp_path / "version.props").write_text("<Project><PropertyGroup><Version>9.9.9</Version></PropertyGroup></Project>", encoding="utf-8")
    assert app.selftest() == 1


def test_installer_script_propagates_failure():
    script = (ROOT / "build-installer.cmd").read_bytes().decode("gbk")
    assert "--stage exe" in script
    assert "--stage installer\r\nif errorlevel 1 goto :fail" in script
