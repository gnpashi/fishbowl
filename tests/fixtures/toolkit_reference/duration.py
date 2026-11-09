import re

UNITS = [("d", 86400), ("h", 3600), ("m", 60), ("s", 1)]
PATTERN = re.compile(r"^(?:(\d+)d)?\s*(?:(\d+)h)?\s*(?:(\d+)m)?\s*(?:(\d+)s)?$")


def parse_duration(s):
    if not isinstance(s, str) or not s.strip():
        raise ValueError("empty")
    m = PATTERN.match(s.strip())
    if not m or not any(m.groups()):
        raise ValueError("bad duration")
    return sum(int(g) * mult for g, (_, mult) in zip(m.groups(), UNITS, strict=True) if g)


def format_duration(seconds):
    if isinstance(seconds, bool) or not isinstance(seconds, int) or seconds < 0:
        raise ValueError("bad seconds")
    if seconds == 0:
        return "0s"
    out = []
    for unit, mult in UNITS:
        q, seconds = divmod(seconds, mult)
        if q:
            out.append(f"{q}{unit}")
    return "".join(out)
