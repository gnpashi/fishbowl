import re

NUM = r"0|[1-9]\d*"
IDENT = r"(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)"
PATTERN = re.compile(
    rf"^({NUM})\.({NUM})\.({NUM})(?:-({IDENT}(?:\.{IDENT})*))?(?:\+([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
)


def _key(v):
    m = PATTERN.match(v) if isinstance(v, str) else None
    if not m:
        raise ValueError(f"invalid version {v!r}")
    core = tuple(int(x) for x in m.group(1, 2, 3))
    pre = m.group(4)
    return core, pre.split(".") if pre else None


def _cmp_pre(a, b):
    for x, y in zip(a, b, strict=False):  # lengths may differ
        if x == y:
            continue
        xd, yd = x.isdigit(), y.isdigit()
        if xd and yd:
            return -1 if int(x) < int(y) else 1
        if xd != yd:
            return -1 if xd else 1
        return -1 if x < y else 1
    return (len(a) > len(b)) - (len(a) < len(b))


def compare(a, b):
    (ca, pa), (cb, pb) = _key(a), _key(b)
    if ca != cb:
        return -1 if ca < cb else 1
    if pa is None and pb is None:
        return 0
    if pa is None:
        return 1
    if pb is None:
        return -1
    return _cmp_pre(pa, pb)
