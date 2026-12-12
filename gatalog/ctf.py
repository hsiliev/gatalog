"""Reader for WhereIsIt "Catalog 3.00" (.ctf) files. Read-only.

Every rule here was checked against 35 real catalogs: each disc record ends exactly where its
header says, each folder list ends exactly at its stated length, and each disc's parsed file count equals
the total stored in its header.

Usage:
    cat = CtfCatalog(path)
    for rec in cat.records():          # DiscGroup or Disc, in file order
        if isinstance(rec, Disc):
            for folder in rec.folders():   # pre-order; folder.level 1 = directly under the disc root
                ...
            rec.root_files()
"""
from __future__ import annotations

import datetime
import mmap
import struct
from dataclasses import dataclass, field
from typing import Iterator

SIGNATURE = b'Catalog 3.00\0'
DISC_KINDS = (0x03, 0x13)
GROUP_KIND = 0x25
_EPOCH = datetime.datetime(1970, 1, 1)
_DELPHI_EPOCH = datetime.datetime(1899, 12, 30)


class CtfError(Exception):
    pass


# --------------------------------------------------------------------------- compression
def _lz1_frame(src: bytes) -> bytes:
    """Method 1 (tag 0xC01C): 16-bit control words, 12-bit offsets, run-length escape."""
    n = len(src)
    if n <= 1:
        return b''
    if src[0] == 0x80:
        return bytes(src[1:])
    out = bytearray()
    pos = 3
    ctl = (src[1] << 8) + src[2]
    bits = 16
    while pos < n:
        if bits == 0:
            ctl = (src[pos] << 8) + src[pos + 1]
            bits = 16
            pos += 2
        if not ctl & 0x8000:
            out.append(src[pos])
            pos += 1
        else:
            off = (src[pos] << 4) + (src[pos + 1] >> 4)
            if off == 0:
                cnt = ((src[pos + 1] << 8) + src[pos + 2]) + 0x10
                out.extend(bytes([src[pos + 3]]) * cnt)
                pos += 4
            else:
                for _ in range((src[pos + 1] & 0xF) + 3):
                    out.append(out[len(out) - off])
                pos += 2
        ctl = (ctl << 1) & 0xFFFF
        bits -= 1
    return bytes(out)


def _lz2_frame(src: bytes) -> bytes:
    """Method 2 (tag 0xC02C): Okumura LZSS, 4096 ring starting at 4078, zero-filled."""
    ring = bytearray(4096)
    r, i, out = 4078, 0, bytearray()
    n = len(src)
    while i < n:
        f = src[i]
        i += 1
        for b in range(8):
            if i >= n:
                break
            if f >> b & 1:
                c = src[i]
                i += 1
                out.append(c)
                ring[r] = c
                r = (r + 1) & 4095
            else:
                b0, b1 = src[i], src[i + 1]
                i += 2
                pos = b0 | ((b1 & 0xF0) << 4)
                for k in range((b1 & 15) + 3):
                    c = ring[(pos + k) & 4095]
                    out.append(c)
                    ring[r] = c
                    r = (r + 1) & 4095
    return bytes(out)


def decompress(data: bytes) -> bytes:
    """tag u16 (0xC01C / 0xC02C), total u32, then frames [u16 len][bytes] until total bytes are produced."""
    tag, total = struct.unpack_from('<HI', data, 0)
    if tag == 0xC01C:
        frame = _lz1_frame
    elif tag == 0xC02C:
        frame = _lz2_frame
    else:
        raise CtfError(f'unknown compression tag {tag:#06x}')
    pos, out = 6, bytearray()
    while len(out) < total:
        (flen,) = struct.unpack_from('<H', data, pos)
        pos += 2
        if flen == 0:
            break
        out += frame(data[pos:pos + flen])
        pos += flen
    return bytes(out)


def _descramble(buf, pos: int) -> tuple[bytes, int]:
    key = bytes(buf[pos:pos + 20])
    (extra,) = struct.unpack_from('<I', buf, pos + 20)
    size = (~struct.unpack_from('<I', key, 5)[0] ^ extra) & 0xFFFFFFFF
    if not 0 < size < 0x80000:
        raise CtfError(f'bad scrambled block size {size}')
    data = bytearray(buf[pos + 24:pos + 24 + size])
    data[0] ^= key[size % 17]
    for i in range(1, size):
        data[i] ^= key[i % 20] ^ data[i - 1]
    return bytes(data), pos + 24 + size


# --------------------------------------------------------------------------- primitives
class _R:
    def __init__(self, buf, pos=0):
        self.b, self.pos = buf, pos

    def u8(self):
        v = self.b[self.pos]
        self.pos += 1
        return v

    def u16(self):
        (v,) = struct.unpack_from('<H', self.b, self.pos)
        self.pos += 2
        return v

    def u32(self):
        (v,) = struct.unpack_from('<I', self.b, self.pos)
        self.pos += 4
        return v

    def raw(self, n):
        v = bytes(self.b[self.pos:self.pos + n])
        if len(v) != n:
            raise CtfError('unexpected end of data')
        self.pos += n
        return v

    def lstr(self):
        return self.raw(self.u16())

    def sstr(self):
        return self.raw(self.u8())


@dataclass
class Chunk:
    type: int
    cflags: int
    size: int
    ref: int | None = None        # offset into the folder's data pool (cflags & 8)
    payload: bytes | None = None  # inline data


def _read_chunks(r: _R) -> list[Chunk]:
    out = []
    while True:
        t = r.u8()
        if t == 0:
            return out
        v = r.u32()
        size, cf = v & 0xFFFFFF, v >> 24
        if cf & 0x08:
            out.append(Chunk(t, cf, size, ref=r.u32()))
        elif (cf & 0x30) == 0x20:
            r.u32()                           # no payload
            out.append(Chunk(t, cf, size))
        else:
            out.append(Chunk(t, cf, size, payload=r.raw(size)))


def dos_to_unix(v: int) -> int | None:
    """DOS date (high word) and time (low word) to a UTC-naive unix timestamp."""
    if not v:
        return None
    d, t = v >> 16, v & 0xFFFF
    try:
        dt = datetime.datetime(1980 + (d >> 9), (d >> 5) & 15, d & 31, t >> 11, (t >> 5) & 63, (t & 31) * 2)
    except ValueError:
        return None
    return int((dt - _EPOCH).total_seconds())


def tdatetime_to_unix(v: float) -> int | None:
    try:
        return int((_DELPHI_EPOCH + datetime.timedelta(days=v) - _EPOCH).total_seconds())
    except (OverflowError, ValueError):
        return None


def _jpeg_size(data: bytes) -> tuple[int, int] | None:
    i = 2
    while i + 9 < len(data):
        if data[i] != 0xFF:
            return None
        m = data[i + 1]
        if m in (0xC0, 0xC1, 0xC2):
            h, w = struct.unpack_from('>HH', data, i + 5)
            return w, h
        i += 2 + struct.unpack_from('>H', data, i + 2)[0]
    return None


# --------------------------------------------------------------------------- model
@dataclass
class FileEntry:
    name: str
    size: int
    mtime: int | None
    attr: int
    info: str = ''                 # text note (image dimensions, tags, description)
    thumb: bytes | None = None     # JPEG


@dataclass
class Folder:
    level: int                     # 1 = directly below the disc root
    name: str
    size: int                      # total size of everything inside, bytes
    mtime: int | None
    attr: int
    info: str
    thumb: bytes | None
    files: list[FileEntry] = field(default_factory=list)


@dataclass
class DiscGroup:
    name: str
    members: int                   # the next `members` discs belong to this group


class Disc:
    def __init__(self, cat: 'CtfCatalog', start: int, group: str | None):
        self.cat, self.start, self.group = cat, start, group
        buf = cat.buf
        r = _R(buf, start)
        r.u16()                                        # kind
        self.flags = r.u16()
        self.root_pool = r.u32()
        self.total = r.u32()
        self.items_off = r.u32()
        self.root_list = struct.unpack('<IIII', r.raw(16))    # off, len, count, name bytes
        self.name = cat._text(r.lstr())
        info = r.raw(46)
        r.u16()
        if self.flags & 0x08:
            r.lstr()                                   # plugin list
        self.cd_id = cat._text(r.lstr()) if self.flags & 0x04 else ''
        self.label = cat._text(r.sstr())
        self.fs = r.sstr().decode('latin-1')
        chunks = _read_chunks(r) if self.flags & 0x80 else []
        self.sector_size = struct.unpack_from('<I', info, 4)[0]
        self.file_count = struct.unpack_from('<I', info, 16)[0]
        self.folder_count = struct.unpack_from('<H', info, 24)[0]
        self.used_bytes = struct.unpack_from('<I', info, 26)[0] * (self.sector_size or 2048)
        self.scanned_at = tdatetime_to_unix(struct.unpack_from('<d', info, 34)[0])
        self.serial = struct.unpack_from('<I', info, 42)[0]
        self.comment = ''
        for c in chunks:
            if c.type == 1 and c.payload is not None:
                self.comment = cat._text(self._chunk_bytes(c, None))

    def _chunk_bytes(self, c: Chunk, pool: tuple[int, int] | None) -> bytes:
        """Chunk data: inline, or from the folder's pool, decompressed if flagged."""
        if c.payload is not None:
            data = c.payload
        elif c.ref is not None and pool is not None:
            base, end = pool
            data = bytes(self.cat.buf[base + c.ref:end if c.cflags & 0x10 else base + c.ref + c.size])
        else:
            return b''
        return decompress(data) if c.cflags & 0x10 else data

    def _entry_extras(self, chunks, pool) -> tuple[str, bytes | None]:
        info, thumb = [], None
        for c in chunks:
            try:
                if c.type == 1:
                    info.append(self.cat._text(self._chunk_bytes(c, pool)).strip('\x00'))
                elif c.type == 4 and thumb is None:
                    data = self._chunk_bytes(c, pool)
                    if data[:2] == b'\xff\xd8':
                        thumb = data
            except (CtfError, struct.error, IndexError):
                continue
        return '\n'.join(i for i in info if i), thumb

    def _file_list(self, off: int, length: int, pool_size: int, compressed: bool) -> list[FileEntry]:
        buf = self.cat.buf
        base = self.start + off + pool_size
        end = self.start + off + length
        pool = (self.start + off, base)
        if compressed:
            blob = decompress(bytes(buf[base:end]))
            r, stop = _R(blob), len(blob)
        else:
            r, stop = _R(buf, base), end
        out = []
        while r.pos < stop:
            F = r.u16()
            H = F >> 8
            name = self.cat._text(r.sstr())
            a = F & 0x30
            attr = r.u8() if a == 0 else {0x10: 0x20, 0x20: 0x01, 0x30: 0x00}[a]
            if F & 0x04:
                r.u32()
            date_b = r.u32()
            if F & 0x08:
                r.u32()
            size = r.u32()
            if H & 0x04:
                r.u16()
            if H & 0x10:
                r.u16()
            if F & 0x02:
                r.raw(3 * r.u16())
            if H & 0x01:
                size |= r.u32() << 32
            chunks = _read_chunks(r) if F & 0x80 else []
            info, thumb = self._entry_extras(chunks, pool)
            out.append(FileEntry(name, size, dos_to_unix(date_b), attr, info, thumb))
        if r.pos != stop:
            raise CtfError(f'file list overran in disc {self.name!r}')
        return out

    def root_files(self) -> list[FileEntry]:
        off, ln, _cnt, _nb = self.root_list
        if off == 0xFFFFFFFF:
            return []
        return self._file_list(off, ln, self.root_pool, False)

    def folders(self) -> Iterator[Folder]:
        buf = self.cat.buf
        r = _R(buf, self.start + self.items_off)
        end = self.start + self.total
        while r.pos < end:
            kind = r.u16()
            flags = r.u16()
            level = r.u8()
            name = self.cat._text(r.lstr())
            pool_size = r.u32()
            off, ln, _cnt, _nb, cur = struct.unpack('<IIIIQ', r.raw(24))
            attr = r.u8() if flags & 0x20 else 0x10
            if flags & 0x04:
                r.u32()
            date = r.u32()
            if flags & 0x08:
                r.u32()
            if flags & 0x100:
                r.u32()
            if flags & 0x02:
                r.raw(3 * r.u16())
            chunks = _read_chunks(r) if flags & 0x80 else []
            info, thumb = self._entry_extras(chunks, None)
            f = Folder(level, name, cur // 10000, dos_to_unix(date), attr, info, thumb)
            if off != 0xFFFFFFFF:
                f.files = self._file_list(off, ln, pool_size, bool(kind & 0x100))
            yield f
        if r.pos != end:
            raise CtfError(f'folder list of disc {self.name!r} ends at {r.pos:#x}, expected {end:#x}')


class CtfCatalog:
    def __init__(self, path: str, codepage: str = 'cp1251'):
        self.path, self.codepage = path, codepage
        self._fh = open(path, 'rb')
        try:
            self.buf = mmap.mmap(self._fh.fileno(), 0, access=mmap.ACCESS_READ)
        except ValueError as e:                       # empty file
            self._fh.close()
            raise CtfError('empty file') from e
        if self.buf[:13] != SIGNATURE:
            self.close()
            raise CtfError('not a WhereIsIt "Catalog 3.00" file')
        self._parse_header()

    def close(self):
        try:
            self.buf.close()
        finally:
            self._fh.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _text(self, raw: bytes) -> str:
        if raw.startswith(b'\xef\xbb\xbf'):          # some names are stored as UTF-8 with a BOM, the rest in the code page
            return raw[3:].decode('utf-8', errors='replace')
        return raw.decode(self.codepage, errors='replace')

    def _parse_header(self):
        buf = self.buf
        flags, = struct.unpack_from('<H', buf, 13)
        if flags & 0x08:
            raise CtfError('catalogs using the byte cipher (flag 0x08) are not supported')
        count, = struct.unpack_from('<H', buf, 16)
        pos = 18 + 2 * count + (1 if flags & 0x20 else 0)
        if flags & 0x10:
            block, end = _descramble(buf, pos)
            r = _R(block)
        else:
            r, end = _R(buf, pos), None
        self.name = self._text(r.lstr())
        chunks = _read_chunks(r) if flags & 0x80 else []
        if flags & 0x02:
            r.lstr()
        if flags & 0x04:
            r.lstr()
        self.user = self._text(r.lstr())
        r.raw(6)
        self.record_count = count
        self.icon = None
        self.offsets = None
        for c in chunks:
            if c.type == 3 and c.payload is not None and c.cflags & 0x10:
                try:
                    self.icon = decompress(c.payload)
                except (CtfError, struct.error, IndexError):
                    pass
            elif c.type == 6 and c.payload is not None and len(c.payload) == 4 * (count + 1):
                t = struct.unpack(f'<{count + 1}I', c.payload)
                if t[0] != 0xFFFFFFFF:
                    self.offsets = t
        self._first = end if end is not None else r.pos

    def records(self) -> Iterator[Disc | DiscGroup]:
        """Disc and group records in file order. Group records name the next `members` discs."""
        buf, pos = self.buf, self._first
        group, left = None, 0
        for n in range(self.record_count):
            start = self.offsets[n] if self.offsets else pos
            kind = struct.unpack_from('<H', buf, start)[0]
            if kind == GROUP_KIND:
                nlen = struct.unpack_from('<H', buf, start + 9)[0]
                g = DiscGroup(self._text(bytes(buf[start + 11:start + 11 + nlen])),
                              struct.unpack_from('<I', buf, start + 3)[0])
                group, left = g.name, g.members
                pos = start + 12 + nlen
                yield g
            elif kind in DISC_KINDS:
                d = Disc(self, start, group if left > 0 else None)
                left -= 1
                pos = start + d.total
                yield d
            else:
                raise CtfError(f'unknown record kind {kind:#x} at offset {start:#x}')
