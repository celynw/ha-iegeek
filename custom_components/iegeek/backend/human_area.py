"""One eight-handle human alarm area in preview percentage coordinates."""

import json

from .active_setting import request_setting


def _turn(a, b, c):
    return (b[0]-a[0]) * (c[1]-a[1]) - (b[1]-a[1]) * (c[0]-a[0])


def _intersects(a, b, c, d):
    for axis in (0, 1):
        if (max(a[axis], b[axis]) < min(c[axis], d[axis])
                or max(c[axis], d[axis]) < min(a[axis], b[axis])):
            return False
    return (_turn(a, b, c) * _turn(a, b, d) <= 0
            and _turn(c, d, a) * _turn(c, d, b) <= 0)


def encode_area(points):
    """Match the app's compact JSON string. Only an explicit [] clears."""
    if not isinstance(points, list):
        raise ValueError("Expected a list of coordinates")
    if not points:
        return "[]"
    if len(points) != 16 or any(type(n) is not int or not 0 <= n <= 100 for n in points):
        raise ValueError("Use eight pairs of whole percentages from 0 to 100")
    vertices = list(zip(points[::2], points[1::2]))
    edges = list(zip(vertices, vertices[1:] + vertices[:1]))
    if len(set(vertices)) != 8:
        raise ValueError("Separate overlapping handles")
    for i, (a, b) in enumerate(edges):
        for j in range(i + 2, len(edges)):
            if i == 0 and j == 7:
                continue
            if _intersects(a, b, *edges[j]):
                raise ValueError("Area edges cannot cross or overlap")
    return json.dumps([{"type": 1, "points": points}], separators=(",", ":"))


async def request_area(directory, command, points):
    value = encode_area(points)
    await request_setting(directory, command, {"set_human_area": points}, value)
