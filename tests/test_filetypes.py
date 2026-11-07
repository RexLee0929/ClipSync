import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'client'), str(ROOT / 'client' / 'windows')]
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PyQt6.QtCore import QMimeData, QUrl
from PyQt6.QtGui import QImage
from PyQt6.QtWidgets import QApplication
from clipsync_core import framing
from clipsync_win import clipboard


class FileTypeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_local_image_preserves_bytes_dimensions_and_thumbnail(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / '图片.png'
            image = QImage(12, 8, QImage.Format.Format_RGB32)
            image.fill(0xff336699)
            self.assertTrue(image.save(str(path)))
            item = clipboard.capture_file(str(path))
            self.assertEqual((item.kind, item.name, item.mime, item.width, item.height),
                             (framing.KIND_IMAGE, '图片.png', 'image/png', 12, 8))
            self.assertEqual(item.data, path.read_bytes())
            self.assertTrue(clipboard.make_thumbnail(item.data))
            self.assertIsNone(clipboard.capture_file(str(path), max_file_bytes=1))
            mime = QMimeData()
            mime.setUrls([QUrl.fromLocalFile(str(path))])
            with mock.patch.object(QApplication, 'clipboard') as cb:
                cb.return_value.mimeData.return_value = mime
                self.assertEqual(clipboard.capture().kind, framing.KIND_IMAGE)

    def test_video_remains_protocol_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'clip.mp4'
            path.write_bytes(b'video data')
            item = clipboard.capture_file(str(path))
            self.assertEqual(item.kind, framing.KIND_FILE)
            self.assertEqual(framing.display_kind(item.kind, item.name, item.mime), framing.KIND_VIDEO)
            payload = framing.unpack_payload(framing.pack_payload(item.kind, item.name, item.mime, item.data))
            self.assertEqual(payload.kind, framing.KIND_FILE)

    def test_legacy_and_unknown_media(self):
        self.assertEqual(framing.display_kind(framing.KIND_FILE, 'old.jpg', 'application/octet-stream'), framing.KIND_IMAGE)
        self.assertEqual(framing.display_kind(framing.KIND_FILE, 'old.mp4', ''), framing.KIND_VIDEO)
        self.assertEqual(framing.display_kind(framing.KIND_FILE, 'file.txt', 'text/plain'), framing.KIND_FILE)
        self.assertEqual(framing.display_kind(framing.KIND_TEXT, 'photo.jpg', 'image/jpeg'), framing.KIND_TEXT)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'broken.png'
            path.write_bytes(b'not an image')
            self.assertEqual(clipboard.capture_file(str(path)).kind, framing.KIND_FILE)


if __name__ == '__main__':
    unittest.main()
