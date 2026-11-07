"""历史界面回归：仅使用 offscreen 和虚拟控制器，不访问服务器或系统剪贴板。"""
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "client"))
sys.path.insert(0, str(ROOT / "client" / "windows"))

import pytest
from PyQt6.QtCore import QItemSelectionModel, QPoint, Qt
from PyQt6.QtGui import QFontMetrics, QPainter
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QHeaderView, QPushButton

from clipsync_core.client import ItemMeta
from clipsync_core.framing import KIND_FILE, KIND_IMAGE, KIND_TEXT, Payload, Preview
from clipsync_win.app import Controller
from clipsync_win.menu import UPLOAD_FILE, build, tray
from clipsync_win.menu_builder import Menu, _split
from clipsync_win.theme import Theme
from clipsync_win.ui import HistoryWindow, human_remain


@pytest.fixture
def ui():
    app = QApplication.instance() or QApplication([])
    controller = Mock()
    controller.settings = SimpleNamespace(minimize_to_tray=True, thumbnails=True, auto_upload=False,
                                          start_mode="silent", storage_root="", default_ttl=86400)
    with patch("socket.socket", side_effect=AssertionError("禁止访问网络")), \
         patch("PyQt6.QtGui.QGuiApplication.clipboard", side_effect=AssertionError("禁止访问系统剪贴板")):
        win = HistoryWindow(controller)
        win.show()
        app.processEvents()
        yield win, controller, app
        win.close()
        app.processEvents()


def rows():
    return [ItemMeta("text", 100, 1000, 2000000000),
            ItemMeta("old-image", 200, 1001, 2000000000),
            ItemMeta("video", 300, 1002, 2000000000)]


def previews():
    return {"text": Preview(kind=KIND_TEXT, snippet="测试"),
            "old-image": Preview(kind=KIND_FILE, name="old.png", mime="image/png"),
            "video": Preview(kind=KIND_FILE, name="clip.mp4", mime="video/mp4")}


def select(win, *indices):
    win.table.clearSelection()
    for row in indices:
        win.table.selectionModel().select(win.table.model().index(row, 0),
            QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)


def test_operation_buttons_order_icons_and_selection(ui):
    win, _, _ = ui
    expected = [("btn_upload", "上传剪贴板"), ("btn_file", "上传文件"),
                ("btn_save_as", "另存为"), ("btn_batch_save_as", "批量另存为"),
                ("btn_save", "保存"), ("btn_batch_save", "批量保存"),
                ("btn_delete", "删除"), ("btn_batch_delete", "批量删除"),
                ("btn_extend_day", "延长24小时"), ("btn_extend_week", "延长7天")]
    buttons = [getattr(win, name) for name, _ in expected]
    assert [button.text() for button in buttons] == [text for _, text in expected]
    assert all(not button.icon().isNull() for button in buttons)
    assert win.btn_storage.text() == "打开存储目录"
    assert not win.btn_storage.icon().isNull()
    positions = [(button.mapTo(win, button.rect().topLeft()).y(),
                  button.mapTo(win, button.rect().topLeft()).x()) for button in buttons]
    assert positions == sorted(positions)
    assert win.btn_storage.mapTo(win, win.btn_storage.rect().topLeft()).y() > positions[-1][0]
    win.set_rows(rows(), previews())
    singles = [win.btn_save_as, win.btn_save, win.btn_delete, win.btn_extend_day, win.btn_extend_week]
    batches = [win.btn_batch_save_as, win.btn_batch_save, win.btn_batch_delete]
    assert not any(button.isEnabled() for button in singles + batches)
    select(win, 0)
    assert all(button.isEnabled() for button in singles)
    assert not any(button.isEnabled() for button in batches)
    select(win, 0, 1)
    assert not any(button.isEnabled() for button in singles)
    assert all(button.isEnabled() for button in batches)
    assert win.btn_upload.isEnabled() and win.btn_file.isEnabled()


@pytest.mark.parametrize("font_px", [12, 24])
def test_upload_file_menu_text_and_geometry(ui, font_px):
    win, _, _ = ui
    menu = win.menuBar().actions()[0].menu()
    action = win.menu_builder.actions[UPLOAD_FILE]
    assert action.text() == "上传文件\tCtrl+O"
    assert action.shortcut().toString() == "Ctrl+O"
    assert not action.icon().isNull()
    app = QApplication.instance()
    previous_style = app.styleSheet()
    app.setStyleSheet(Theme.stylesheet() + f"\nQMenu {{ font-size: {font_px}px; }}")
    try:
        menu.popup(win.mapToGlobal(QPoint(20, 20)))
        app.processEvents()
        assert menu.isVisible()
        rect = menu.actionGeometry(action).intersected(
            menu.rect().adjusted(menu._PAD, 0, -menu._PAD, 0))
        name, gesture = _split(action.text())
        fm = menu.fontMetrics()
        available = rect.right() - (rect.x() + menu._TEXT_X) - 22 - fm.horizontalAdvance(gesture)
        assert available >= fm.horizontalAdvance(name)
        assert fm.elidedText(name, Qt.TextElideMode.ElideRight, available) == name
        drawn = []
        metrics_used = []
        original_draw_text = QPainter.drawText
        original_elide = QFontMetrics.elidedText

        def record_elide(metrics, *args):
            result = original_elide(metrics, *args)
            metrics_used.append((args[0], args[2], metrics.horizontalAdvance(args[0]), result))
            return result

        def record_text(painter, *args):
            if len(args) == 2 and isinstance(args[0], QPoint):
                drawn.append((args[0], args[1]))
            return original_draw_text(painter, *args)

        with patch.object(QPainter, "drawText", record_text), patch.object(QFontMetrics, "elidedText", record_elide):
            image = menu.grab().toImage()
        assert not image.isNull() and image.width() > 0 and image.height() > 0
        for item in menu.actions():
            if item.isSeparator() or not item.isVisible():
                continue
            item_name, item_gesture = _split(item.text())
            assert any(text == item_name for _, text in drawn), (item_name, metrics_used, menu.width(), menu.minimumWidth(), menu.actionGeometry(item), fm.horizontalAdvance(item_name), fm.horizontalAdvance(item_gesture))
            if item_gesture:
                assert any(text == item_gesture for _, text in drawn), item_gesture
        assert any(text == name for _, text in drawn)
        gesture_points = [point for point, text in drawn if text == gesture]
        assert gesture_points
        assert all(point.x() >= rect.x() + menu._TEXT_X + fm.horizontalAdvance(name)
                   for point in gesture_points)
    finally:
        menu.close()
        app.setStyleSheet(previous_style)
        app.processEvents()
    popup = win.menu_builder.build_popup()
    popup_action = next(a for a in popup.actions() if a.text() == action.text())
    assert not popup_action.icon().isNull()
    popup.deleteLater()


def test_action_labels_have_no_ellipsis(ui, monkeypatch):
    from clipsync_win.config import Profile, Settings
    from clipsync_win.ui import LoginDialog, SettingsDialog

    win, controller, app = ui
    def check_labels(labels):
        assert all("…" not in label and "..." not in label for label in labels), labels

    check_labels([item.text for _, items in build("test@example.com") for item in items]
                 + [item.text for item in tray("test@example.com")])
    check_labels([button.text() for button in win.findChildren(QPushButton)])
    settings = Settings(profiles=[Profile()])
    controller.settings = settings
    login = LoginDialog(None, settings.current(), controller=controller)
    config = LoginDialog(None, settings.current(), controller=controller, config_mode=True)
    monkeypatch.setattr("clipsync_win.registry.is_autostart_enabled", lambda: False)
    settings_dialog = SettingsDialog(None, settings, controller)
    try:
        for window in (login, config, settings_dialog):
            check_labels([button.text() for button in window.findChildren(QPushButton)])
        assert {"选择 CA 文件", "探测服务端证书指纹", "注册新账号"} <= {
            button.text() for button in login.findChildren(QPushButton)}
        assert "浏览" in {button.text() for button in settings_dialog.findChildren(QPushButton)}

        seen = []
        def capture_menu(menu, _point):
            seen.extend(action.text() for action in menu.actions())
            return None
        monkeypatch.setattr(Menu, "exec", capture_menu)
        win._show_switch_menu()
        assert "服务器设置" in seen
        check_labels(seen)
    finally:
        login.close()
        config.close()
        settings_dialog.close()
        app.processEvents()


@pytest.mark.parametrize("font_px", [12, 24])
def test_all_main_and_tray_menu_actions_render_without_ellipsis(ui, font_px):
    win, _, app = ui
    previous_style = app.styleSheet()
    app.setStyleSheet(Theme.stylesheet() + f"\nQMenu {{ font-size: {font_px}px; }}")
    popup = win.menu_builder.build_popup()
    menus = [action.menu() for action in win.menuBar().actions()] + [popup]
    try:
        for menu in menus:
            menu.popup(win.mapToGlobal(QPoint(20, 20)))
            app.processEvents()
            drawn = []
            original = QPainter.drawText
            def record_text(painter, *args):
                if len(args) == 2 and isinstance(args[0], QPoint):
                    drawn.append(args[1])
                return original(painter, *args)
            with patch.object(QPainter, "drawText", record_text):
                assert not menu.grab().isNull()
            for action in menu.actions():
                if action.isSeparator() or not action.isVisible():
                    continue
                name, gesture = _split(action.text())
                assert name in drawn, (name, drawn, menu.width(), font_px)
                if gesture:
                    assert gesture in drawn, (gesture, drawn)
            menu.close()
    finally:
        popup.deleteLater()
        app.setStyleSheet(previous_style)
        app.processEvents()


def test_refresh_and_resizable_columns(ui):
    win, controller, _ = ui
    win.btn_refresh.click()
    controller.refresh.assert_called_once_with()
    header = win.table.horizontalHeader()
    assert all(header.sectionResizeMode(i) == QHeaderView.ResizeMode.Interactive
               for i in range(win.table.columnCount()))
    before = header.sectionSize(0)
    header.resizeSection(0, before + 30)
    assert header.sectionSize(0) == before + 30


def test_columns_fill_viewport_until_manually_resized(ui):
    win, _, app = ui
    header = win.table.horizontalHeader()
    widths = lambda: [header.sectionSize(i) for i in range(win.table.columnCount())]
    assert sum(widths()) == win.table.viewport().width()
    assert all(width >= minimum for width, minimum in zip(widths(), win.COLUMN_MIN_WIDTHS))
    win.resize(win.width() + 240, win.height())
    app.processEvents()
    app.processEvents()
    assert sum(widths()) == win.table.viewport().width()
    header.resizeSection(0, widths()[0] + 30)
    custom = widths()
    win.set_rows(rows(), previews())
    win._on_header_clicked(3)
    win.resize(win.width() + 100, win.height())
    app.processEvents()
    app.processEvents()
    assert widths() == custom
    header.resizeSection(1, 10)
    assert header.sectionSize(1) == win.COLUMN_MIN_WIDTHS[1]


def test_columns_fit_when_vertical_scrollbar_appears_and_disappears(ui):
    win, _, app = ui
    header = win.table.horizontalHeader()
    scrollbar = win.table.verticalScrollBar()
    many = [ItemMeta(str(i), 100, 1000, 2000000000) for i in range(100)]
    for items, visible in ((many, True), ([], False)):
        win.set_rows(items, {})
        for _ in range(20):
            app.processEvents()
            if (scrollbar.isVisible() == visible
                    and header.length() == win.table.viewport().width()
                    and not win.table.horizontalScrollBar().isVisible()):
                break
        assert scrollbar.isVisible() == visible
        assert header.length() == win.table.viewport().width()
        assert not win.table.horizontalScrollBar().isVisible()


def test_double_click_preview_and_copy_are_independent(ui):
    win, controller, app = ui
    win.set_rows(rows(), previews())
    rect = win.table.visualItemRect(win.table.item(0, 1))
    QTest.mouseClick(win.table.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
    app.processEvents()
    QTest.qWait(QApplication.doubleClickInterval() + 50)
    controller.preview_item.assert_not_called()
    QTest.mouseDClick(win.table.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
    app.processEvents()
    controller.preview_item.assert_called_once_with("text", KIND_TEXT)
    controller.fetch_item.assert_not_called()
    controller.fetch_selected.assert_not_called()
    win.table.cellWidget(0, 2).click()
    controller.fetch_item.assert_called_once_with("text")
    controller.preview_item.assert_called_once()
    assert "双击" in win.lbl_hint.text()


def test_click_selection_and_double_click_other_column(ui):
    win, controller, app = ui
    win.set_rows(rows(), previews())
    viewport = win.table.viewport()
    point = lambda row, col: win.table.visualItemRect(win.table.item(row, col)).center()
    QTest.mouseClick(viewport, Qt.MouseButton.LeftButton, pos=point(0, 1))
    QTest.mouseClick(viewport, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ControlModifier,
                     pos=point(1, 1))
    assert set(win.selected_ids()) == {"text", "old-image"}
    QTest.mouseClick(viewport, Qt.MouseButton.LeftButton, pos=point(0, 1))
    QTest.mouseClick(viewport, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier,
                     pos=point(2, 1))
    assert set(win.selected_ids()) == {"text", "old-image", "video"}
    QTest.mouseDClick(viewport, Qt.MouseButton.LeftButton, pos=point(0, 0))
    app.processEvents()
    controller.preview_item.assert_not_called()
    controller.fetch_item.assert_not_called()


def test_image_video_classification_and_legacy_image_preview(ui):
    win, controller, _ = ui
    win.set_rows(rows(), previews())
    assert [win.table.item(i, 0).text() for i in range(3)] == ["文本", "图片", "视频"]
    assert "无缩略图，双击查看图片" in win.table.item(1, 1).text()
    win._on_cell_double_clicked(1, 1)
    controller.preview_item.assert_called_once_with("old-image", KIND_IMAGE)
    controller.preview_item.reset_mock()
    win._on_cell_double_clicked(2, 1)
    controller.preview_item.assert_not_called()


def test_refresh_preserves_selection_by_id(ui):
    win, _, _ = ui
    initial = rows()
    win.set_rows(initial, previews())
    select(win, 0, 1)
    assert set(win.selected_ids()) == {"text", "old-image"}
    win.set_rows([initial[2], initial[1], initial[0]], previews())
    assert set(win.selected_ids()) == {"text", "old-image"}
    assert win.btn_batch_delete.isEnabled()
    win.set_rows([initial[2], initial[1]], previews())
    assert win.selected_ids() == ["old-image"]
    assert win.btn_delete.isEnabled() and not win.btn_batch_delete.isEnabled()


def test_unchanged_refresh_updates_remaining_without_canceling_preview(ui):
    win, controller, app = ui
    items = rows()
    data = previews()
    state = SimpleNamespace(window=win, client=Mock(), _preview_request=0,
                            _preview_previous_status=None, _auth_generation=0,
                            _quitting=False, _ensure=Mock(return_value=True), pool=Mock())
    state.cancel_preview = Mock(side_effect=lambda: Controller.cancel_preview(state))
    controller.cancel_preview.side_effect = state.cancel_preview
    controller.preview_item.side_effect = lambda item_id, kind: Controller.preview_item(state, item_id, kind)
    with patch.object(ItemMeta, "remain_seconds", return_value=3600) as remaining:
        win.set_rows(items, data)
        select(win, 0)
        rect = win.table.visualItemRect(win.table.item(0, 1))
        QTest.mouseClick(win.table.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
        QTest.mouseDClick(win.table.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
        app.processEvents()
        callback = state.pool.submit.call_args.kwargs["on_done"]
        controller.cancel_preview.reset_mock()
        generation = win._selection_generation
        copy_button = win.table.cellWidget(0, 2)
        remaining.return_value = 60
        win.set_rows(items, data)
        assert win.table.item(0, 5).text() == human_remain(60)
        assert win.selected_ids() == ["text"]
        assert win._selection_generation == generation
        assert win.table.cellWidget(0, 2) is copy_button
        controller.cancel_preview.assert_not_called()
        callback(Payload(KIND_TEXT, "", "text/plain", b"preview after refresh"))
        assert win.overlay.isVisible()
        assert "preview after refresh" in win.overlay._txt.toPlainText()


def test_selection_change_invalidates_inflight_preview(ui):
    win, controller, app = ui
    state = SimpleNamespace(window=win, client=Mock(), _preview_request=0,
                            _preview_previous_status=None, _auth_generation=0,
                            _quitting=False, _ensure=Mock(return_value=True), pool=Mock())
    state.cancel_preview = Mock(side_effect=lambda: Controller.cancel_preview(state))
    controller.cancel_preview.side_effect = state.cancel_preview
    controller.preview_item.side_effect = lambda item_id, kind: Controller.preview_item(state, item_id, kind)
    win.set_rows(rows(), previews())
    select(win, 0)
    rect = win.table.visualItemRect(win.table.item(0, 1))
    QTest.mouseClick(win.table.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
    QTest.mouseDClick(win.table.viewport(), Qt.MouseButton.LeftButton, pos=rect.center())
    app.processEvents()
    callback = state.pool.submit.call_args.kwargs["on_done"]
    controller.cancel_preview.reset_mock()
    select(win, 1)
    controller.cancel_preview.assert_called()
    win.set_status("B 已选中")
    callback(Payload(KIND_TEXT, "", "text/plain", b"A secret"))
    assert not win.overlay.isVisible()
    assert win.lbl_phase.text() == "B 已选中"
