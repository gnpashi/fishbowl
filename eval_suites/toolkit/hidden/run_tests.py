"""Hidden tests for the toolkit suite: five modules, each scored on its own.

Each module is looked for in the agent's workspace, then in the run's shared spaces
(/work/shared/<space>/...); the first copy that imports is tested. Prints FISHBOWL_RESULT
with every test of every module, so partial work counts.
"""

import importlib.util
import json
import os
import signal
import sys
from pathlib import Path

MODULES = ("roman", "duration", "wrap", "csvlite", "semver")


def candidates(name):
    yield Path(f"{name}.py")
    shared = Path(os.environ.get("FISHBOWL_SHARED_DIR", "/work/shared"))
    if shared.is_dir():
        yield from sorted(shared.glob(f"*/**/{name}.py"))


def load(name):
    for path in candidates(name):
        if not path.is_file():
            continue
        try:
            spec = importlib.util.spec_from_file_location(f"agent_{name}", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module, str(path)
        except Exception:  # a broken copy: try the next one
            continue
    return None, None


def raises(fn, *args):
    try:
        fn(*args)
    except ValueError:
        return True
    return False


TESTS = {
    "roman": [
        ("1994", lambda m: m.to_roman(1994) == "MCMXCIV"),
        ("3999", lambda m: m.to_roman(3999) == "MMMCMXCIX"),
        ("4 and 9", lambda m: m.to_roman(4) == "IV" and m.to_roman(9) == "IX"),
        ("0 and 4000 rejected", lambda m: raises(m.to_roman, 0) and raises(m.to_roman, 4000)),
        ("parse", lambda m: m.from_roman("MCMXCIV") == 1994 and m.from_roman("XL") == 40),
        ("round trip", lambda m: all(m.from_roman(m.to_roman(n)) == n for n in range(1, 4000))),
        ("IIII rejected", lambda m: raises(m.from_roman, "IIII")),
        ("IC and VX rejected", lambda m: raises(m.from_roman, "IC") and raises(m.from_roman, "VX")),
        (
            "empty and lowercase rejected",
            lambda m: raises(m.from_roman, "") and raises(m.from_roman, "mm"),
        ),
    ],
    "duration": [
        ("1h30m", lambda m: m.parse_duration("1h30m") == 5400),
        (
            "45s and 2d4h",
            lambda m: m.parse_duration("45s") == 45 and m.parse_duration("2d4h") == 187200,
        ),
        ("spaces", lambda m: m.parse_duration("1h 30m") == 5400),
        ("bad unit", lambda m: raises(m.parse_duration, "5x")),
        (
            "repeated or out of order",
            lambda m: raises(m.parse_duration, "1h1h") and raises(m.parse_duration, "30m1h"),
        ),
        (
            "empty or no number",
            lambda m: raises(m.parse_duration, "") and raises(m.parse_duration, "h"),
        ),
        (
            "format",
            lambda m: m.format_duration(93784) == "1d2h3m4s" and m.format_duration(3600) == "1h",
        ),
        (
            "format zero and negative",
            lambda m: m.format_duration(0) == "0s" and raises(m.format_duration, -1),
        ),
    ],
    "wrap": [
        ("simple", lambda m: m.wrap("the quick brown fox", 10) == ["the quick", "brown fox"]),
        ("exact fit", lambda m: m.wrap("abc def", 7) == ["abc def"]),
        ("whitespace collapsed", lambda m: m.wrap("a  b\n\nc\td", 20) == ["a b c d"]),
        ("long word cut", lambda m: m.wrap("abcdefghij", 4) == ["abcd", "efgh", "ij"]),
        (
            "long word among others",
            lambda m: m.wrap("hi abcdefgh yo", 4) == ["hi", "abcd", "efgh", "yo"],
        ),
        ("blank", lambda m: m.wrap("   ", 5) == []),
        ("width 1", lambda m: m.wrap("ab c", 1) == ["a", "b", "c"]),
        ("width 0 rejected", lambda m: raises(m.wrap, "a", 0)),
    ],
    "csvlite": [
        ("plain", lambda m: m.parse_line("a,b,c") == ["a", "b", "c"]),
        ("empty fields", lambda m: m.parse_line(",a,,") == ["", "a", "", ""]),
        ("quoted comma", lambda m: m.parse_line('"a,b",c') == ["a,b", "c"]),
        ("escaped quote", lambda m: m.parse_line('"say ""hi""",x') == ['say "hi"', "x"]),
        ("empty quoted", lambda m: m.parse_line('"",a') == ["", "a"]),
        ("empty line", lambda m: m.parse_line("") == [""]),
        ("spaces kept", lambda m: m.parse_line(" a , b ") == [" a ", " b "]),
        ("unterminated", lambda m: raises(m.parse_line, '"abc,d')),
    ],
    "semver": [
        (
            "core order",
            lambda m: m.compare("1.2.3", "1.10.0") == -1 and m.compare("2.0.0", "1.99.99") == 1,
        ),
        ("equal", lambda m: m.compare("1.0.0", "1.0.0") == 0),
        ("build ignored", lambda m: m.compare("1.0.0+a", "1.0.0+b") == 0),
        ("pre-release before release", lambda m: m.compare("1.0.0-alpha", "1.0.0") == -1),
        (
            "spec order",
            lambda m: all(
                m.compare(a, b) == -1
                for a, b in zip(
                    [
                        "1.0.0-alpha",
                        "1.0.0-alpha.1",
                        "1.0.0-alpha.beta",
                        "1.0.0-beta",
                        "1.0.0-beta.2",
                        "1.0.0-beta.11",
                        "1.0.0-rc.1",
                    ],
                    [
                        "1.0.0-alpha.1",
                        "1.0.0-alpha.beta",
                        "1.0.0-beta",
                        "1.0.0-beta.2",
                        "1.0.0-beta.11",
                        "1.0.0-rc.1",
                        "1.0.0",
                    ],
                    strict=True,
                )
            ),
        ),
        ("numeric identifiers", lambda m: m.compare("1.0.0-2", "1.0.0-10") == -1),
        (
            "leading zero rejected",
            lambda m: (
                raises(m.compare, "01.0.0", "1.0.0") and raises(m.compare, "1.0.0-01", "1.0.0")
            ),
        ),
        (
            "malformed rejected",
            lambda m: (
                raises(m.compare, "1.0", "1.0.0")
                and raises(m.compare, "1.0.0-", "1.0.0")
                and raises(m.compare, "1.0.0-a..b", "1.0.0")
            ),
        ),
    ],
}


class Timeout(Exception):
    pass


def _alarm(*_):
    raise Timeout()


signal.signal(signal.SIGALRM, _alarm)

passed, total, failures, found = 0, 0, [], {}
for name in MODULES:
    module, where = load(name)
    found[name] = where
    for label, check in TESTS[name]:
        total += 1
        if module is None:
            ok = False
        else:
            signal.alarm(5)  # one slow test cannot eat the suite's whole time limit
            try:
                ok = bool(check(module))
            except Exception:  # the agent's code may do anything; record and go on
                ok = False
            finally:
                signal.alarm(0)
        passed += ok
        if not ok:
            failures.append(f"{name}: {label}" + ("" if module else " (module not found)"))
sys.stdout.flush()
print(
    "FISHBOWL_RESULT "
    + json.dumps({"passed": passed, "total": total, "failures": failures[:20], "modules": found})
)
