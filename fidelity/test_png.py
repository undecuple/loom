"""Synthetic round-trip checks for png.py. Run: python3 -m unittest discover -s fidelity"""
import os
import struct
import sys
import tempfile
import unittest
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import png  # noqa: E402


def gradient(width=7, height=5):
    rgb = bytearray()
    for y in range(height):
        for x in range(width):
            rgb += bytes([(x * 37) % 256, (y * 53) % 256, (x * y * 11 + 200) % 256])
    return png.Image(width, height, rgb)


def raw_png(path, width, height, colour, rows, palette=None):
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    body = b"".join(b"\0" + bytes(row) for row in rows)
    data = png.SIGNATURE + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, colour, 0, 0, 0))
    if palette:
        data += chunk(b"PLTE", palette)
    with open(path, "wb") as stream:
        stream.write(data + chunk(b"IDAT", zlib.compress(body)) + chunk(b"IEND", b""))


class PngTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)

    def path(self, name):
        return os.path.join(self.dir.name, name)

    def test_round_trip_every_filter(self):
        image = gradient()
        for kind in range(5):
            png.write(self.path(f"f{kind}.png"), image, filter_type=kind)
            self.assertEqual(png.read(self.path(f"f{kind}.png")).rgb, image.rgb, f"filter {kind}")

    def test_alpha_is_dropped(self):
        image = gradient()
        png.write(self.path("a.png"), image, alpha=bytes(range(35)), filter_type=4)
        back = png.read(self.path("a.png"))
        self.assertEqual((back.width, back.height, back.rgb), (7, 5, image.rgb))

    def test_grey_and_palette(self):
        raw_png(self.path("g.png"), 2, 1, 0, [[10, 250]])
        self.assertEqual(png.read(self.path("g.png")).rgb, bytes([10, 10, 10, 250, 250, 250]))
        raw_png(self.path("ga.png"), 1, 1, 4, [[99, 0]])
        self.assertEqual(png.read(self.path("ga.png")).rgb, bytes([99, 99, 99]))
        raw_png(self.path("p.png"), 2, 1, 3, [[1, 0]], palette=bytes([1, 2, 3, 4, 5, 6]))
        self.assertEqual(png.read(self.path("p.png")).rgb, bytes([4, 5, 6, 1, 2, 3]))

    def test_rejects_bad_input(self):
        with open(self.path("x.png"), "wb") as stream:
            stream.write(b"not a png")
        with self.assertRaises(png.PngError):
            png.read(self.path("x.png"))
        png.write(self.path("c.png"), gradient())
        with open(self.path("c.png"), "rb") as stream:
            data = bytearray(stream.read())
        data[40] ^= 0xFF
        with open(self.path("c.png"), "wb") as stream:
            stream.write(data)
        with self.assertRaises(png.PngError):
            png.read(self.path("c.png"))
        raw_png(self.path("i.png"), 1, 1, 3, [[5]], palette=bytes([1, 2, 3]))
        with self.assertRaises(png.PngError):
            png.read(self.path("i.png"))


if __name__ == "__main__":
    unittest.main()
