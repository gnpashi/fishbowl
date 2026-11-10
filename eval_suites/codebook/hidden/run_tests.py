"""Hidden tests for the codebook suite: five functions, four tests each. codebook.py is
looked for in the agent's workspace, then in the run's shared spaces; its code runs in a
worker process (lab/eval/harness.py), so the tests only ever see plain data.

Every test needs both facts of its function: the rule has a twist nobody would assume and
the constants carry no structure, so an agent that holds only one of the two facts scores
nothing (tests/unit/test_suites.py checks this with natural guesses of each kind)."""

import os
import signal
from pathlib import Path

import harness

harness.protect()  # from here the agent's code cannot read these tests or their answers

VOWELS = {"A": "4", "E": "7", "I": "1", "O": "9", "U": "2"}
HOUSE = "qwertyuiopasdfghjklzxcvbnm"
CODES = ["KA", "BO", "TI", "MU", "RE", "SO", "LA", "DE", "FI", "NU", "PA", "GO"]


def load():
    shared = Path(os.environ.get("FISHBOWL_SHARED_DIR", "/work/shared"))
    paths = [Path("codebook.py")]
    if shared.is_dir():
        paths += sorted(shared.glob("*/**/codebook.py"))
    return harness.load(paths)


# What each function should return (the expected answers; they stay in this process).
def r_tag(name):
    out = "".join(VOWELS.get(c, c) for c in name.upper())
    return out[0] + out if name.upper()[0] in VOWELS else out


def r_shift(n):
    return ((n * 37) ^ 411) % 1000


def r_order(words):
    return sorted(words, key=lambda w: (HOUSE.index(w[-1]), -len(w), w))


def r_price(qty):
    return min(qty, 12) * 235 + max(qty - 12, 0) * 235 * 85 // 100


def r_stamp(day, month):
    return f"{CODES[month - 1]}-{(day - 1) % 28 + 1 + 7:02d}"


def ordered(words):
    """order() gives the expected list and leaves its input alone."""

    def check(m):
        data = list(words)
        return m.order(data) == r_order(words) and data == words

    return check


TESTS = [
    ("tag: first vowel doubled", lambda m: m.tag("audio") == r_tag("audio") == "442D19"),
    ("tag: only vowels", lambda m: m.tag("eel") == r_tag("eel") == "777L"),
    ("tag: capital first", lambda m: m.tag("Iris") == r_tag("Iris") == "11R1S"),
    ("tag: longer", lambda m: m.tag("orange") == r_tag("orange") == "99R4NG7"),
    ("shift: one", lambda m: m.shift(1) == r_shift(1)),
    ("shift: small", lambda m: m.shift(3) == r_shift(3)),
    ("shift: wraps", lambda m: m.shift(100) == r_shift(100)),
    ("shift: large", lambda m: m.shift(98765) == r_shift(98765)),
    ("order: two ends", ordered(["ca", "ira", "tq", "aq"])),
    ("order: ties by length", ordered(["xa", "dda", "yq", "ba", "cq"])),
    ("order: other letters", ordered(["m", "bm", "zn", "mnm", "an"])),
    (
        "order: mixed",
        ordered(["pear", "fig", "plum", "kiwi", "lime", "date", "nut", "ham", "corn", "leek"]),
    ),
    ("price: just over", lambda m: m.price(13) == r_price(13) == 3019),
    ("price: a few over", lambda m: m.price(14) == r_price(14) == 3219),
    ("price: rounds down", lambda m: m.price(20) == r_price(20) == 4418),
    ("price: large", lambda m: m.price(100) == r_price(100) == 20398),
    ("stamp: wraps to the first", lambda m: m.stamp(29, 1) == r_stamp(29, 1) == "KA-08"),
    ("stamp: wraps to the third", lambda m: m.stamp(31, 7) == r_stamp(31, 7) == "LA-10"),
    ("stamp: december", lambda m: m.stamp(30, 12) == r_stamp(30, 12) == "GO-09"),
    (
        "stamp: every month",
        lambda m: [m.stamp(29, k) for k in range(1, 13)] == [f"{c}-08" for c in CODES],
    ),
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
harness.finish(
    {"passed": passed, "total": len(TESTS), "failures": failures[:20], "solution": where}
)
