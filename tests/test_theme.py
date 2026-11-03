"""验证图标主色的相邻色相桶合并。"""

import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "client" / "windows"))

from PyQt6.QtGui import QColor, QIcon, QImage, QPixmap
from PyQt6.QtWidgets import QApplication

from clipsync_win.theme import _rgb_to_hsl, seed_from_icon


@pytest.fixture(scope="module", autouse=True)
def application():
    app = QApplication.instance() or QApplication([])
    yield app


def icon_with_stripes(colors):
    image = QImage(64, 64, QImage.Format.Format_ARGB32)
    x = 0
    for rgb, width in colors:
        color = QColor(*rgb)
        for column in range(x, x + width):
            for y in range(64):
                image.setPixelColor(column, y, color)
        x += width
    assert x == 64
    return QIcon(QPixmap.fromImage(image))


@pytest.mark.parametrize("dominant,adjacent", [((255, 0, 12), (255, 12, 0)),
                                               ((255, 12, 0), (255, 0, 12))])
def test_hue_buckets_wrap_at_red(dominant, adjacent):
    # 35/0 跨环相邻；2 桶则不相邻。展开色相后对真实 H/S 作加权。
    distant = (255, 100, 0)
    icon = icon_with_stripes([(dominant, 40), (adjacent, 16), (distant, 8)])
    h, s = seed_from_icon(icon)
    h1, s1, _ = _rgb_to_hsl(*dominant)
    h2, s2, _ = _rgb_to_hsl(*adjacent)
    h2_unwrapped = h2 - 1 if h1 < 0.5 else h2 + 1
    assert h == pytest.approx(((40 * h1 + 16 * h2_unwrapped) / 56) % 1)
    assert min(h, 1 - h) < 0.01
    assert s == pytest.approx((40 * s1 + 16 * s2) / 56)


def test_nonwrapping_adjacent_hue_buckets_are_unchanged():
    dominant, adjacent = (255, 60, 0), (255, 100, 0)
    icon = icon_with_stripes([(dominant, 48), (adjacent, 16)])
    h, s = seed_from_icon(icon)
    h1, s1, _ = _rgb_to_hsl(*dominant)
    h2, s2, _ = _rgb_to_hsl(*adjacent)
    assert h == pytest.approx((48 * h1 + 16 * h2) / 64)
    assert s == pytest.approx((48 * s1 + 16 * s2) / 64)
