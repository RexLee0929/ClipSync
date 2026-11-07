"""逐键验证图标渲染和 Unified 素材一致性。"""

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "client" / "windows"))

from PyQt6.QtCore import QByteArray, QRectF, Qt
from PyQt6.QtGui import QImage, QPainter
from PyQt6.QtSvg import QSvgRenderer
from PyQt6.QtWidgets import QApplication

from clipsync_win import icons

SVG_DIR = ROOT.parent / "icons" / "Unified" / "svg"


@pytest.fixture(scope="module", autouse=True)
def application():
    app = QApplication.instance() or QApplication([])
    yield app


def checked_pixmap(name, size):
    assert name in icons.TABLE, f"未知图标键：{name}"
    return icons.pixmap(name, "#1B1B1B", size, dpr=1)


def test_history_action_and_video_keys_exist():
    assert {"copy", "video"} <= icons.TABLE.keys()


@pytest.mark.parametrize("name", sorted(icons.TABLE))
@pytest.mark.parametrize("size", [16, 24])
def test_each_icon_pixels(name, size):
    image = checked_pixmap(name, size).toImage()
    points = [(x, y) for y in range(image.height()) for x in range(image.width())
              if image.pixelColor(x, y).alpha() > 8]
    assert points, f"{name} {size}px 没有可见像素"
    left, right = min(x for x, _ in points), max(x for x, _ in points)
    top, bottom = min(y for _, y in points), max(y for _, y in points)
    assert right > left and bottom > top, f"{name} {size}px 墨迹边界退化"
    assert 0 <= left <= right < size and 0 <= top <= bottom < size


@pytest.mark.parametrize("name", sorted(icons.TABLE))
@pytest.mark.parametrize("size", [16, 24])
def test_matches_unified(name, size):
    if not SVG_DIR.is_dir():
        pytest.skip(f"Unified 素材目录不可用：{SVG_DIR}")
    path = SVG_DIR / f"{name}.svg"
    assert path.is_file(), f"缺少素材：{name}"
    source = path.read_text(encoding="utf-8").replace("currentColor", "#1B1B1B")
    source = source.replace('stroke-width="1.4"', f'stroke-width="{icons.stroke_for(size)}"')
    renderer = QSvgRenderer(QByteArray(source.encode("utf-8")))
    assert renderer.isValid(), name
    reference = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    reference.fill(Qt.GlobalColor.transparent)
    painter = QPainter(reference)
    renderer.render(painter, QRectF(0, 0, size, size))
    painter.end()
    actual = icons.pixmap(name, "#1B1B1B", size, dpr=1).toImage()
    diffs = [abs(actual.pixelColor(x, y).alpha() - reference.pixelColor(x, y).alpha())
             for y in range(size) for x in range(size)]
    # 这是抗锯齿容差下的形状回归，不是逐像素 alpha 差值 ±1 的证明。
    assert sum(diffs) / (size * size) < 6, f"{name} {size}px 与素材像素偏差过大：{sum(diffs)}"
    actual_points = {(x, y) for y in range(size) for x in range(size)
                     if actual.pixelColor(x, y).alpha() > 32}
    reference_points = {(x, y) for y in range(size) for x in range(size)
                        if reference.pixelColor(x, y).alpha() > 32}
    assert nearby_ink(actual_points, reference_points), f"{name} {size}px 存在距素材超过 1px 的墨迹"


def nearby_ink(actual, reference):
    return all(any((x + dx, y + dy) in other for dx in (-1, 0, 1) for dy in (-1, 0, 1))
               for points, other in ((actual, reference), (reference, actual)) for x, y in points)


def test_nearby_ink_detects_isolated_regression():
    assert nearby_ink({(3, 3)}, {(4, 3)})
    assert not nearby_ink({(3, 3), (10, 10)}, {(3, 3)})


def audit_icon_calls(source, filename):
    """检查可静态识别的直接调用；动态键和尺寸另由数据源核验。"""
    keys, errors = set(), []
    for node in ast.walk(ast.parse(source, filename=filename)):
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        if not (isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name)
                and fn.value.id == "icons" and fn.attr in {"icon", "pixmap", "pixmap_hi"}):
            continue
        args = {key.arg: key.value for key in node.keywords}
        name = node.args[0] if node.args else args.get("name")
        if isinstance(name, ast.Constant) and isinstance(name.value, str):
            keys.add(name.value)
        size = node.args[2] if len(node.args) > 2 else args.get("px")
        if isinstance(size, ast.Constant) and (not isinstance(size.value, (int, float))
                                               or isinstance(size.value, bool) or size.value <= 0):
            errors.append(f"{filename}:{node.lineno} 无效尺寸 {size.value}")
        if (isinstance(size, ast.UnaryOp) and isinstance(size.op, ast.USub)
                and isinstance(size.operand, ast.Constant)
                and isinstance(size.operand.value, (int, float)) and size.operand.value >= 0):
            errors.append(f"{filename}:{node.lineno} 无效尺寸负数")
        stroke = node.args[3] if len(node.args) > 3 else args.get("stroke")
        if stroke is not None and not (isinstance(stroke, ast.Constant) and stroke.value is None):
            errors.append(f"{filename}:{node.lineno} 调用处指定笔宽")
    return keys, errors


def referenced_keys(sources):
    from clipsync_win import menu, toast

    keys = {item.icon for _, items in menu.build("a@b") for item in items if item.icon}
    keys.update(item.icon for item in menu.tray("a@b") if item.icon)
    keys.update(value[0] for value in toast.LEVELS.values())
    errors = []
    for filename, source in sources.items():
        found, problems = audit_icon_calls(source, filename)
        keys.update(found)
        errors.extend(problems)
        for node in ast.walk(ast.parse(source, filename=filename)):
            if (isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "glyph_name" for t in node.targets)
                    and isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Attribute)
                    and node.value.func.attr == "get" and isinstance(node.value.func.value, ast.Dict)):
                keys.update(v.value for v in node.value.func.value.values + node.value.args[1:2]
                            if isinstance(v, ast.Constant) and isinstance(v.value, str))
            if isinstance(node, ast.For) and isinstance(node.target, ast.Tuple) and isinstance(node.iter, (ast.Tuple, ast.List)):
                for i, target in enumerate(node.target.elts):
                    if isinstance(target, ast.Name) and target.id == "icon_name":
                        keys.update(row.elts[i].value for row in node.iter.elts
                                    if isinstance(row, (ast.Tuple, ast.List)) and len(row.elts) > i
                                    and isinstance(row.elts[i], ast.Constant) and isinstance(row.elts[i].value, str))
            if isinstance(node, ast.Call):
                keys.update(kw.value.value for kw in node.keywords if kw.arg == "icon"
                            and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str) and kw.value.value)
                if (isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name)
                        and node.func.value.id == "icons" and node.func.attr in {"icon", "pixmap", "pixmap_hi"}
                        and node.args and isinstance(node.args[0], ast.Call)
                        and isinstance(node.args[0].func, ast.Attribute) and node.args[0].func.attr == "get"
                        and isinstance(node.args[0].func.value, ast.Dict)):
                    values = node.args[0].func.value.values + node.args[0].args[1:2]
                    keys.update(v.value for v in values if isinstance(v, ast.Constant) and isinstance(v.value, str))
    return keys, errors


def test_static_usage_and_no_spares():
    directory = ROOT / "client" / "windows" / "clipsync_win"
    sources = {path.name: path.read_text(encoding="utf-8") for path in directory.glob("*.py") if path.name != "icons.py"}
    keys, errors = referenced_keys(sources)
    assert not errors, errors
    assert not keys - icons.TABLE.keys(), f"未知图标键：{sorted(keys - icons.TABLE.keys())}"
    assert not icons.TABLE.keys() - keys, f"未引用图标键：{sorted(icons.TABLE.keys() - keys)}"


def test_generated_table_matches_materials():
    tool = ROOT.parent.parent / "规范" / "tools" / "icon_tools.py"
    if not SVG_DIR.is_dir() or not tool.is_file():
        pytest.skip("素材或规范转换工具缺席，无法核验生成表")
    result = subprocess.run([sys.executable, str(ROOT / "tools" / "gen_icons.py"), "--check"],
                            capture_output=True, text=True, encoding="utf-8")
    assert result.returncode == 0, result.stdout + result.stderr


def test_call_audit_regressions():
    keys, errors = audit_icon_calls('icons.icon("missing", "x", 0, stroke=1.73)', 'example.py')
    assert keys == {"missing"}
    assert len(errors) == 2
    assert audit_icon_calls('icons.icon("file", "x", -2)', 'example.py')[1]
    assert audit_icon_calls('icons.icon("file", "x", 15)', 'example.py')[1] == []


@pytest.mark.parametrize("size", [13, 14, 16, 18, 20, 24, 32])
def test_stroke_formula(size):
    assert icons.stroke_for(size) == pytest.approx(max(1.4, 25.2 / size))
    assert icons.stroke_for(size) * size / 24 >= 1.05 - 1e-12


def test_unknown_dynamic_key_strict_and_production(monkeypatch, caplog):
    missing = "__unknown_icon__"
    monkeypatch.setenv("CLIPSYNC_STRICT_ICONS", "1")
    for render in (icons.pixmap, icons.pixmap_hi, icons.icon):
        with pytest.raises(KeyError, match=missing):
            render(missing, px=16)
    monkeypatch.delenv("CLIPSYNC_STRICT_ICONS")
    fallback = icons.pixmap(icons.FALLBACK, px=16, dpr=1).toImage()
    assert icons.pixmap(missing, px=16, dpr=1).toImage() == fallback
    assert missing in caplog.text
