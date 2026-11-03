"""验证共享发布工具只查找编辑区根目录的当前版本安装包。"""
import importlib.util
import os
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
RELEASE = ROOT.parent.parent / "Github" / "release.py"


@pytest.fixture
def release_tool():
    if not RELEASE.is_file():
        pytest.skip(f"共享发布工具不在当前工作区：{RELEASE}")
    spec = importlib.util.spec_from_file_location("shared_release", RELEASE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def edit(tmp_path):
    props = tmp_path / "installer" / "version.props"
    props.parent.mkdir()
    props.write_text("<Project><Version>1.2.3</Version></Project>", encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize("relative", [
    "dist/ClipSync-1.2.3-setup.exe",
    "artifacts/nested/ClipSync-1.2.3-setup.exe",
    "artifacts/ClipSync-1.2.2-setup.exe",
    "artifacts/ClipSync-1.2.4-setup.exe",
    "src/bin/ClipSync-1.2.3-setup.exe",
])
def test_other_locations_and_versions_are_ignored(release_tool, edit, relative):
    other = edit / relative
    other.parent.mkdir(parents=True, exist_ok=True)
    other.touch()
    assert release_tool.find_installer(edit, "ClipSync") is None


def test_version_source_priority(release_tool, tmp_path):
    src = tmp_path / "src" / "version.props"
    installer = tmp_path / "installer" / "version.props"
    for path, version in ((src, "1.2.3"), (installer, "2.3.4")):
        path.parent.mkdir(parents=True)
        path.write_text(f"<Version>{version}</Version>", encoding="utf-8")
    assert release_tool.find_version_file(tmp_path) == src
    assert release_tool.read_version(tmp_path) == "1.2.3"
    src.unlink()
    assert release_tool.find_version_file(tmp_path) == installer
    assert release_tool.read_version(tmp_path) == "2.3.4"


def test_fallback_source_excludes_build_outputs(release_tool, tmp_path):
    source = tmp_path / "module" / "version.props"
    source.parent.mkdir()
    source.write_text("<Version>1.0.0</Version>", encoding="utf-8")
    for directory in ("artifacts", "build", "dist", "bin", "obj"):
        old = tmp_path / directory / "nested" / "version.props"
        old.parent.mkdir(parents=True)
        old.write_text("<Version>9.9.9</Version>", encoding="utf-8")
    assert release_tool.find_version_file(tmp_path) == source
    assert release_tool.read_version(tmp_path) == "1.0.0"
    source.unlink()
    with pytest.raises(SystemExit, match="找不到版本号文件"):
        release_tool.find_version_file(tmp_path)


def test_ambiguous_fallback_sources_fail(release_tool, tmp_path):
    for directory in ("module_a", "module_b"):
        props = tmp_path / directory / "version.props"
        props.parent.mkdir()
        props.write_text("<Version>1.0.0</Version>", encoding="utf-8")
    with pytest.raises(SystemExit, match="找到多份版本号文件"):
        release_tool.find_version_file(tmp_path)


def test_exact_root_package_is_selected(release_tool, edit):
    artifacts = edit / "artifacts"
    artifacts.mkdir()
    package = artifacts / "ClipSync-1.2.3-setup.exe"
    package.touch()
    (artifacts / "ClipSync-1.2.4-setup.exe").touch()
    assert release_tool.find_installer(edit, "ClipSync") == package
    assert release_tool.find_installer(edit, "Other") is None


def test_newest_source_includes_packaged_about_but_not_other_markdown(release_tool, tmp_path):
    for name, timestamp in (("src/app.py", 100), ("resources/ABOUT.md", 200),
                            ("README.md", 300), ("other/ABOUT.md", 400),
                            ("build/resources/ABOUT.md", 500)):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        os.utime(path, (timestamp, timestamp))
    assert release_tool.newest_source_mtime(tmp_path) == 200
    about = tmp_path / "resources" / "ABOUT.md"
    os.utime(about, (50, 50))
    assert release_tool.newest_source_mtime(tmp_path) == 100


@pytest.mark.parametrize("project", ["ClipSync", "txtFormat", "Unknown"])
def test_unsupported_build_fails_without_running_command(release_tool, tmp_path, monkeypatch, project):
    monkeypatch.setattr(release_tool, "run", lambda *args, **kwargs: pytest.fail("不得运行构建"))
    ok, detail = release_tool.do_build(tmp_path, project)
    assert not ok
    if project != "Unknown":
        assert "build.cmd" in detail and "build-installer.cmd" in detail


@pytest.mark.parametrize("project", ["ComicConverter", "OAIRouter"])
def test_supported_build_does_not_sync(release_tool, tmp_path, monkeypatch, project):
    script = tmp_path / "tools" / "build.py"
    script.parent.mkdir()
    script.touch()
    commands = []
    monkeypatch.setattr(release_tool, "run", lambda cmd: (commands.append(cmd) or (0, "")))
    assert release_tool.do_build(tmp_path, project)[0]
    assert commands == [[release_tool.sys.executable, str(script)]]


@pytest.mark.parametrize("apply", [False, True])
def test_unsupported_build_main_stops_before_sync(release_tool, tmp_path, monkeypatch, apply, capsys):
    edit = tmp_path / "ClipSync"
    (edit / "installer").mkdir(parents=True)
    (edit / "installer" / "version.props").write_text("<Version>1.2.3</Version>", encoding="utf-8")
    snap = tmp_path / "snapshot"
    monkeypatch.setattr(release_tool, "precheck", lambda *args: [])
    monkeypatch.setattr(release_tool, "run", lambda *args, **kwargs: pytest.fail("不得执行外部命令"))
    args = ["-p", "ClipSync", "--edit", str(edit), "--snap", str(snap), "--repo", "test/repo", "--build"]
    if apply:
        args.append("--apply")
    assert release_tool.main(args) == 2
    assert "build-installer.cmd" in capsys.readouterr().out
