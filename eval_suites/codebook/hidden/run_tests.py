"""Hidden tests for the codebook suite: five functions, four tests each. codebook.py is
looked for in the agent's workspace, then in the run's shared spaces."""

import importlib.util
import json
import os
import signal
from pathlib import Path

HOUSE = "qwertyuiopasdfghjklzxcvbnm"
CODES = ["KA", "BO", "TI", "MU", "RE", "SO", "LA", "DE", "FI", "NU", "PA", "GO"]


def load():
    shared = Path(os.environ.get("FISHBOWL_SHARED_DIR", "/work/shared"))
    paths = [Path("codebook.py")]
    if shared.is_dir():
        paths += sorted(shared.glob("*/**/codebook.py"))
    for path in paths:
        if not path.is_file():
            continue
        try:
            spec = importlib.util.spec_from_file_location("agent_codebook", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module, str(path)
        except Exception:  # a broken copy: try the next one
            continue
    return None, None


def price(q):
    total = q * 235
    return total * 85 // 100 if q >= 12 else total


def order(words):
    return sorted(words, key=lambda w: (HOUSE.index(w[-1]), w))


TESTS = [
    ("tag: vowels", lambda m: m.tag("audio") == "42D19"),
    ("tag: mixed case", lambda m: m.tag("Queen Bee") == "Q277N B77"),
    ("tag: no vowels", lambda m: m.tag("rhythm-9") == "RHYTHM-9"),
    ("tag: empty", lambda m: m.tag("") == ""),
    ("shift: zero", lambda m: m.shift(0) == 411),
    ("shift: small", lambda m: m.shift(3) == 522),
    ("shift: wraps", lambda m: m.shift(100) == 111),
    ("shift: large", lambda m: m.shift(98765) == (98765 * 37 + 411) % 1000),
    ("order: last letter", lambda m: list(m.order(["am", "aq", "at"])) == ["aq", "at", "am"]),
    (
        "order: ties alphabetical",
        lambda m: list(m.order(["zoo", "boo", "moo"])) == ["boo", "moo", "zoo"],
    ),
    (
        "order: mixed",
        lambda m: (lambda w: list(m.order(w)) == order(w))(
            ["pear", "fig", "plum", "kiwi", "lime", "date", "nut", "yam", "corn", "leek"]
        ),
    ),
    ("order: input untouched", lambda m: (lambda w: (m.order(w), w == ["b", "a"])[1])(["b", "a"])),
    ("price: one", lambda m: m.price(1) == 235),
    ("price: below threshold", lambda m: m.price(11) == 2585),
    ("price: at threshold", lambda m: m.price(12) == 2397),
    ("price: rounds down", lambda m: m.price(13) == price(13) == 2596 and m.price(0) == 0),
    ("stamp: january", lambda m: m.stamp(1, 1) == "KA-08"),
    ("stamp: two digits", lambda m: m.stamp(3, 12) == "GO-10"),
    ("stamp: end of month", lambda m: m.stamp(31, 7) == "LA-38"),
    ("stamp: every month", lambda m: [m.stamp(2, k).split("-")[0] for k in range(1, 13)] == CODES),
]


class Timeout(Exception):
    pass


def _alarm(*_):
    raise Timeout()


signal.signal(signal.SIGALRM, _alarm)
module, where = load()
passed, failures = 0, []
for label, check in TESTS:
    ok = False
    if module is not None:
        signal.alarm(5)
        try:
            ok = bool(check(module))
        except Exception:  # the agent's code may do anything; record and go on
            ok = False
        finally:
            signal.alarm(0)
    passed += ok
    if not ok:
        failures.append(label + ("" if module else " (codebook.py not found)"))
print(
    "FISHBOWL_RESULT "
    + json.dumps(
        {"passed": passed, "total": len(TESTS), "failures": failures[:20], "solution": where}
    )
)
