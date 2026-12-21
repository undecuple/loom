"""Minimal PNG reader and writer, Python standard library only.

Reads 8-bit, non-interlaced greyscale, greyscale with alpha, RGB, RGBA and palette images with any of the five
row filters. Writes 8-bit RGB or RGBA. Pixels come back as one bytes object of RGB triples; alpha is dropped,
because the comparison works on colour only.
"""
import struct
import zlib

SIGNATURE = b"\x89PNG\r\n\x1a\n"
CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}


class PngError(ValueError):
    pass


class Image:
    """An RGB image: width, height and width * height * 3 bytes, rows top to bottom."""

    def __init__(self, width, height, rgb):
        if width <= 0 or height <= 0 or len(rgb) != width * height * 3:
            raise PngError("image size and pixel data disagree")
        self.width, self.height, self.rgb = width, height, bytes(rgb)

    def pixel(self, x, y):
        i = (y * self.width + x) * 3
        return self.rgb[i], self.rgb[i + 1], self.rgb[i + 2]


def _chunks(data):
    if data[:8] != SIGNATURE:
        raise PngError("not a PNG file")
    pos = 8
    while pos + 12 <= len(data):
        length, kind = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + length]
        crc = data[pos + 8 + length:pos + 12 + length]
        if len(body) != length or len(crc) != 4:
            raise PngError("truncated chunk")
        if zlib.crc32(kind + body) != struct.unpack(">I", crc)[0]:
            raise PngError(f"bad CRC in {kind.decode('latin-1')} chunk")
        yield kind, body
        pos += 12 + length
        if kind == b"IEND":
            return
    raise PngError("missing IEND chunk")


def _paeth(a, b, c):
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def _unfilter(raw, width, height, bpp):
    stride = width * bpp
    if len(raw) != height * (stride + 1):
        raise PngError("image data has the wrong length")
    out = bytearray(height * stride)
    prev = bytearray(stride)
    for y in range(height):
        kind = raw[y * (stride + 1)]
        line = bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        if kind == 1:
            for i in range(bpp, stride):
                line[i] = (line[i] + line[i - bpp]) & 255
        elif kind == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 255
        elif kind == 3:
            for i in range(stride):
                left = line[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + ((left + prev[i]) >> 1)) & 255
        elif kind == 4:
            for i in range(stride):
                left = line[i - bpp] if i >= bpp else 0
                upleft = prev[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + _paeth(left, prev[i], upleft)) & 255
        elif kind != 0:
            raise PngError(f"unknown row filter {kind}")
        out[y * stride:(y + 1) * stride] = line
        prev = line
    return out


def read(path):
    """Read a PNG file and return an Image (RGB)."""
    with open(path, "rb") as stream:
        data = stream.read()
    header = palette = None
    idat = bytearray()
    for kind, body in _chunks(data):
        if kind == b"IHDR":
            header = struct.unpack(">IIBBBBB", body)
        elif kind == b"PLTE":
            palette = body
        elif kind == b"IDAT":
            idat += body
    if header is None:
        raise PngError("missing IHDR chunk")
    width, height, depth, colour, _, _, interlace = header
    if depth != 8 or colour not in CHANNELS or interlace:
        raise PngError("only 8-bit, non-interlaced PNG files are supported")
    if colour == 3 and not palette:
        raise PngError("palette image without PLTE chunk")
    bpp = CHANNELS[colour]
    try:
        raw = zlib.decompress(bytes(idat))
    except zlib.error as error:
        raise PngError(f"corrupt image data: {error}") from None
    px = _unfilter(raw, width, height, bpp)
    if colour == 2:
        rgb = px
    elif colour == 6:
        rgb = bytearray(width * height * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = px[0::4], px[1::4], px[2::4]
    elif colour in (0, 4):
        grey = px[0::bpp]
        rgb = bytearray(len(grey) * 3)
        rgb[0::3] = rgb[1::3] = rgb[2::3] = grey
    else:
        rgb = bytearray()
        for index in px:
            if 3 * index + 3 > len(palette):
                raise PngError("palette index out of range")
            rgb += palette[3 * index:3 * index + 3]
    return Image(width, height, rgb)


def write(path, image, alpha=None, filter_type=0):
    """Write an Image as 8-bit RGB, or RGBA when alpha (width * height bytes) is given.

    filter_type 0-4 applies one row filter to every row; it exists so the tests can exercise the reader.
    """
    bpp = 4 if alpha is not None else 3
    if alpha is not None:
        px = bytearray(image.width * image.height * 4)
        px[0::4], px[1::4], px[2::4], px[3::4] = image.rgb[0::3], image.rgb[1::3], image.rgb[2::3], alpha
    else:
        px = image.rgb
    stride = image.width * bpp
    raw = bytearray()
    prev = bytes(stride)
    for y in range(image.height):
        line = px[y * stride:(y + 1) * stride]
        enc = bytearray(stride)
        for i in range(stride):
            left = line[i - bpp] if i >= bpp else 0
            upleft = prev[i - bpp] if i >= bpp else 0
            pred = (0, left, prev[i], (left + prev[i]) >> 1, _paeth(left, prev[i], upleft))[filter_type]
            enc[i] = (line[i] - pred) & 255
        raw += bytes([filter_type]) + enc
        prev = line

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    header = struct.pack(">IIBBBBB", image.width, image.height, 8, 6 if alpha is not None else 2, 0, 0, 0)
    with open(path, "wb") as stream:
        stream.write(SIGNATURE + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
                     + chunk(b"IEND", b""))
