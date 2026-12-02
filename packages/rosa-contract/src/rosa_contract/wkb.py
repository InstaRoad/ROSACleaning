"""Read the coordinates out of WKB geometries, without shapely."""

import struct

import numpy as np

_POINT, _LINESTRING, _POLYGON = 1, 2, 3
_MULTI = {4, 5, 6, 7}  # multipoint, multilinestring, multipolygon, collection


def wkb_coords(data: bytes) -> np.ndarray:
    """Every ``(x, y)`` coordinate of a 2D, Z or M WKB geometry, as an (N, 2) array."""
    coords: list[tuple[float, float]] = []
    _read(memoryview(data), 0, coords)
    return np.asarray(coords, dtype="float64").reshape(-1, 2)


def _read(buf: memoryview, pos: int, out: list[tuple[float, float]]) -> int:
    order = "<" if buf[pos] == 1 else ">"
    (code,) = struct.unpack_from(f"{order}I", buf, pos + 1)
    pos += 5
    # ISO codes add 1000 (Z), 2000 (M) or 3000 (ZM); EWKB sets high flag bits.
    has_z = bool(code & 0x80000000)
    has_m = bool(code & 0x40000000)
    if code & 0x20000000:  # EWKB SRID
        pos += 4
    code &= 0x0FFFFFFF
    has_z |= code // 1000 in (1, 3)
    has_m |= code // 1000 in (2, 3)
    kind = code % 1000
    dims = 2 + has_z + has_m

    def points(n: int, at: int) -> int:
        values = struct.unpack_from(f"{order}{n * dims}d", buf, at)
        out.extend((values[i], values[i + 1]) for i in range(0, n * dims, dims))
        return at + 8 * n * dims

    def count(at: int) -> tuple[int, int]:
        return struct.unpack_from(f"{order}I", buf, at)[0], at + 4

    if kind == _POINT:
        values = struct.unpack_from(f"{order}{dims}d", buf, pos)
        if not np.isnan(values[0]):  # an empty point is NaN, NaN
            out.append((values[0], values[1]))
        return pos + 8 * dims
    if kind == _LINESTRING:
        n, pos = count(pos)
        return points(n, pos)
    if kind == _POLYGON:
        rings, pos = count(pos)
        for _ in range(rings):
            n, pos = count(pos)
            pos = points(n, pos)
        return pos
    if kind in _MULTI:
        parts, pos = count(pos)
        for _ in range(parts):
            pos = _read(buf, pos, out)
        return pos
    raise ValueError(f"unsupported WKB geometry type {code}")
