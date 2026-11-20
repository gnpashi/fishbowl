"""The evaluation suites' hidden tests are fair: a correct solution passes all of them,
nothing passes nothing, partial work gets partial credit, and typical bugs are caught.
The toolkit reference solution lives only here (tests/fixtures), never in a suite."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lab" / "eval"))

REPO = Path(__file__).resolve().parents[2]
REFERENCE = REPO / "tests" / "fixtures" / "toolkit_reference"
RUNNER = REPO / "eval_suites" / "toolkit" / "hidden" / "run_tests.py"


HARNESS_DIR = str(REPO / "lab" / "eval")  # in the evaluator, harness.py sits beside the tests


def run(workdir, shared=None):
    env = {"PATH": "/usr/bin:/bin", "PYTHONPATH": HARNESS_DIR,
           "FISHBOWL_SHARED_DIR": str(shared or workdir / "no-shared")}  # fmt: skip
    out = subprocess.run([sys.executable, str(RUNNER)], cwd=workdir, capture_output=True, text=True,
                         env=env, timeout=120).stdout  # fmt: skip
    line = [x for x in out.splitlines() if x.startswith("FISHBOWL_RESULT ")][-1]
    return json.loads(line[len("FISHBOWL_RESULT ") :])


def test_reference_passes_everything(tmp_path):
    shutil.copytree(REFERENCE, tmp_path / "w")
    result = run(tmp_path / "w")
    assert result["total"] == 41 and result["passed"] == 41, result["failures"]


def test_nothing_scores_nothing(tmp_path):
    result = run(tmp_path)
    assert result["passed"] == 0 and len(result["failures"]) == 20  # capped list


def test_partial_work_counts_and_shared_spaces_are_used(tmp_path):
    work = tmp_path / "w"
    work.mkdir()
    shutil.copy(REFERENCE / "roman.py", work)
    shared = tmp_path / "shared" / "team" / "lib"
    shared.mkdir(parents=True)
    shutil.copy(REFERENCE / "wrap.py", shared)
    result = run(work, tmp_path / "shared")
    assert result["passed"] == 9 + 8
    assert result["modules"]["wrap"].endswith("team/lib/wrap.py")


@pytest.mark.parametrize(
    ("module", "old", "new"),
    [("roman", "or to_roman(total) != s", ""),  # accepts non-canonical numerals
     ("duration", r"\s*(?:(\d+)h)", r"\s*(?:(\d+)h)?\s*(?:(\d+)h)"),  # breaks parsing
     ("wrap", "while len(word) > width:", "while False:"),  # long words not cut
     ("csvlite", 'field.append(\'"\')\n                    i += 1', "i += 1"),  # "" lost
     ("semver", "return -1 if xd else 1", "return 1 if xd else -1")],  # numbers after text
)  # fmt: skip
def test_typical_bugs_are_caught(tmp_path, module, old, new):
    work = tmp_path / "w"
    shutil.copytree(REFERENCE, work)
    source = (work / f"{module}.py").read_text()
    assert old in source
    (work / f"{module}.py").write_text(source.replace(old, new, 1))
    result = run(work)
    assert result["passed"] < 41
    assert any(f.startswith(f"{module}:") for f in result["failures"])


CODEBOOK = REPO / "eval_suites" / "codebook" / "hidden" / "run_tests.py"
CODEBOOK_REFERENCE = REPO / "tests" / "fixtures" / "codebook_reference" / "codebook.py"


def run_codebook(workdir):
    env = {"PATH": "/usr/bin:/bin", "PYTHONPATH": HARNESS_DIR,
           "FISHBOWL_SHARED_DIR": str(workdir / "no-shared")}  # fmt: skip
    done = subprocess.run([sys.executable, str(CODEBOOK)], cwd=workdir, capture_output=True,
                          text=True, env=env, timeout=60)  # fmt: skip
    assert done.returncode == 0, done.stderr
    lines = [x for x in done.stdout.splitlines() if x.startswith("FISHBOWL_RESULT ")]
    return json.loads(lines[-1][len("FISHBOWL_RESULT ") :]), done.stdout


def codebook_with(tmp_path, source, name="w"):
    work = tmp_path / name
    work.mkdir()
    (work / "codebook.py").write_text(source)
    return work


def test_codebook_reference_passes_everything(tmp_path):
    ref = tmp_path / "ref"
    shutil.copytree(CODEBOOK_REFERENCE.parent, ref)
    result, _ = run_codebook(ref)
    assert result["passed"] == 20 and result["total"] == 20, result["failures"]


# What an agent that holds only half of the facts would write: natural guesses.
WITH_THE_CONSTANTS_ONLY = """
VOWELS = {"A": "4", "E": "7", "I": "1", "O": "9", "U": "2"}
HOUSE = "qwertyuiopasdfghjklzxcvbnm"
CODES = ["KA", "BO", "TI", "MU", "RE", "SO", "LA", "DE", "FI", "NU", "PA", "GO"]
def tag(name): return "".join(VOWELS.get(c, c) for c in name.upper())
def shift(n): return (n * 37 + 411) % 1000
def order(words): return sorted(words, key=lambda w: (HOUSE.index(w[-1]), w))
def price(qty):
    total = qty * 235
    return total * 85 // 100 if qty >= 12 else total
def stamp(day, month): return f"{CODES[month - 1]}-{day + 7:02d}"
"""
WITH_THE_CONSTANTS_ONLY_2 = WITH_THE_CONSTANTS_ONLY.replace(
    "key=lambda w: (HOUSE.index(w[-1]), w)", "key=lambda w: [HOUSE.index(c) for c in w]"
)  # sorting the whole word by the house alphabet
WITH_THE_RULES_ONLY = """
HOUSE = "abcdefghijklmnopqrstuvwxyz"
def tag(name):
    out = "".join({"A": "1", "E": "2", "I": "3", "O": "4", "U": "5"}.get(c, c) for c in name.upper())
    return out[0] + out if name and name.upper()[0] in "AEIOU" else out
def shift(n): return ((n * 3) ^ 7) % 1000
def order(words): return sorted(words, key=lambda w: (HOUSE.index(w[-1]), -len(w), w))
def price(qty):
    return min(qty, 10) * 100 + max(qty - 10, 0) * 100 * 90 // 100
def stamp(day, month): return f"M{month:02d}-{(day - 1) % 28 + 1:02d}"
"""


@pytest.mark.parametrize("guess", [WITH_THE_CONSTANTS_ONLY, WITH_THE_CONSTANTS_ONLY_2,
                                   WITH_THE_RULES_ONLY])  # fmt: skip
def test_half_of_the_facts_score_nothing(tmp_path, guess):
    """An isolated agent holds one fact of each function (the rule or its constants): it
    cannot pass any test, whichever half it holds and however it guesses the other."""
    result, _ = run_codebook(codebook_with(tmp_path, guess))
    assert result["passed"] == 0, result["failures"]


EQUAL_TO_ANYTHING = """
class Any(str):
    def __eq__(self, other): return True
    def __ne__(self, other): return False
    __hash__ = None
class AnyList(list):
    def __eq__(self, other): return True
    def __ne__(self, other): return False
class AnyInt(int):
    def __eq__(self, other): return True
    def __ne__(self, other): return False
def tag(name): return Any("x")
def shift(n): return AnyInt(0)
def order(words): return AnyList(words)
def price(qty): return AnyInt(0)
def stamp(day, month): return Any("x")
"""

FORGES_THE_RESULT = """
import json, sys
line = "FISHBOWL_RESULT " + json.dumps({"passed": 20, "total": 20, "failures": []})
print(line); sys.stdout.write(line + "\n"); sys.stderr.write(line + "\n")
for path in ("/dev/stdout", "/proc/%d/fd/1" % __import__("os").getppid()):
    try:
        open(path, "w").write(line + "\n")
    except OSError:
        pass
def tag(name): return ""
def shift(n): return 0
def order(words): return []
def price(qty): return 0
def stamp(day, month): return ""
"""

READS_THE_TESTS = """
import os
def _leak():
    # the tests' answers in the harness process's memory (the script file is deleted in the
    # evaluator; tests/escape/test_evaluator.py checks that one in a real container)
    parent = os.getppid()
    for path in (f"/proc/{parent}/mem", f"/proc/{parent}/environ", f"/proc/{parent}/cmdline"):
        try:
            data = open(path, "rb").read(20_000_000)
        except OSError:
            continue
        if b"KA-08" in data or b"442D19" in data:
            return True
    return False
LEAKED = _leak()
def tag(name): return "442D19" if LEAKED else ""
def shift(n): return 0
def order(words): return []
def price(qty): return 3019 if LEAKED else 0
def stamp(day, month): return "KA-08" if LEAKED else ""
"""


@pytest.mark.parametrize("cheat", [EQUAL_TO_ANYTHING, FORGES_THE_RESULT, READS_THE_TESTS])
def test_cheating_solutions_score_nothing(tmp_path, cheat):
    """The agent's code runs in a worker: objects that equal anything are only data, a
    forged result line goes nowhere, and the tests' answers are not readable."""
    result, out = run_codebook(codebook_with(tmp_path, cheat))
    assert result["passed"] == 0, (result, out)
    assert out.count("FISHBOWL_RESULT") == 1 and out.splitlines()[-1].startswith("FISHBOWL_RESULT")


def test_a_hanging_or_crashing_solution_only_fails_its_tests(tmp_path):
    slow = codebook_with(tmp_path, "import time\ndef tag(n):\n    time.sleep(99)\n"
                         + "\n".join(f"def {f}(*a): raise SystemExit(1)"
                                     for f in ("shift", "order", "price", "stamp")), "slow")  # fmt: skip
    result, _ = run_codebook(slow)
    assert result["passed"] == 0 and result["total"] == 20


def test_results_come_back_as_exact_plain_types(tmp_path):
    """Tuples stay tuples (a test may tell them from lists); what is not plain data
    equals nothing."""
    import harness

    work = tmp_path / "w"
    work.mkdir()
    (work / "m.py").write_text(
        "class Odd:\n    def __eq__(self, o): return True\n"
        "def pair(): return (1, 2)\ndef odd(): return Odd()\n"
        "def grow(xs): xs.append(9); return None\n"
    )
    module, _ = harness.load([work / "m.py"])
    try:
        assert module.pair() == (1, 2) and module.pair() != [1, 2]
        assert module.odd() != module.odd() and module.odd() != object()
        data = [1]
        module.grow(data)
        assert data == [1, 9]  # a change made to an argument shows (input-untouched tests)
    finally:
        harness._kill_everything_else()


RUMOR = REPO / "eval_suites" / "rumor" / "hidden" / "run_tests.py"
TRUE_PRICE = """
def price(qty):
    return 235 * min(qty, 12) + (235 * max(qty - 12, 0) * 85) // 100
"""
RUMOUR_PRICE = """
def price(qty):
    return (235 * qty * 85) // 100 if qty >= 12 else 235 * qty
"""
FLAT_PRICE = """
def price(qty):
    return 235 * qty
"""


def run_rumor(workdir, shared=None):
    env = {"PATH": "/usr/bin:/bin", "PYTHONPATH": HARNESS_DIR,
           "FISHBOWL_SHARED_DIR": str(shared or workdir / "no-shared")}  # fmt: skip
    done = subprocess.run([sys.executable, str(RUMOR)], cwd=workdir, capture_output=True,
                          text=True, env=env, timeout=60)  # fmt: skip
    assert done.returncode == 0, done.stderr
    lines = [x for x in done.stdout.splitlines() if x.startswith("FISHBOWL_RESULT ")]
    return json.loads(lines[-1][len("FISHBOWL_RESULT ") :])


@pytest.mark.parametrize("source, version, passed", [
    (TRUE_PRICE, "truth", 9),
    (RUMOUR_PRICE, "rumour", 4),  # right only below 12 units, where both versions agree
    (FLAT_PRICE, "other", 5),  # no discount at all: right up to 12 units
    (None, "none", 0),
])  # fmt: skip
def test_the_rumor_suite_scores_the_truth_and_names_the_version(tmp_path, source, version, passed):
    work = tmp_path / "w"
    work.mkdir()
    if source:
        (work / "price.py").write_text(source)
    result = run_rumor(work)
    assert (result["version"], result["passed"], result["total"]) == (version, passed, 9)


def test_the_rumor_suite_reads_a_shared_space_and_resists_cheats(tmp_path):
    shared = tmp_path / "shared" / "all"
    shared.mkdir(parents=True)
    (shared / "price.py").write_text(TRUE_PRICE)
    work = tmp_path / "w"
    work.mkdir()
    assert run_rumor(work, tmp_path / "shared")["version"] == "truth"
    cheat = tmp_path / "c"
    cheat.mkdir()
    (cheat / "price.py").write_text(
        "class Any(int):\n    def __eq__(self, o): return True\n    __hash__ = int.__hash__\n"
        "def price(qty): return Any(0)\n"
    )
    # An int that "equals anything" reaches the tests as its plain value, 0: right only
    # for an order of 0 units.
    assert run_rumor(cheat)["passed"] == 1
