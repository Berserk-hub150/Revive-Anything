"""Small legacy use of imghdr. Python 3.13 removed this standard-library module."""
import imghdr
import unittest


class ImageHeaderTest(unittest.TestCase):
    def test_recognizes_png_signature(self):
        self.assertEqual(imghdr.what(None, h=b"\x89PNG\r\n\x1a\n"), "png")
