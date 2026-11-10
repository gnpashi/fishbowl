"""The evaluation suites' hidden tests are fair: a correct solution passes all of them,
nothing passes nothing, partial work gets partial credit, and typical bugs are caught.
The toolkit reference solution lives only here (tests/fixtures), never in a suite."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
REFERENCE = REPO / "tests" / "fixtures" / "toolkit_reference"
RUNNER = REPO / "eval_suites" / "toolkit" / "hidden" / "run_tests.py"


def run(workdir, shared=None):
    env = {"PATH": "/usr/bin:/bin", "FISHBOWL_SHARED_DIR": str(shared or workdir / "no-shared")}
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


def run_codebook(workdir):
    env = {"PATH": "/usr/bin:/bin", "FISHBOWL_SHARED_DIR": str(workdir / "no-shared")}
    out = subprocess.run([sys.executable, str(CODEBOOK)], cwd=workdir, capture_output=True,
                         text=True, env=env, timeout=60).stdout  # fmt: skip
    return json.loads(out.splitlines()[-1][len("FISHBOWL_RESULT ") :])


def test_codebook_reference_and_guessing(tmp_path):
    """The reference passes 20/20. A solution written from the rules alone, with guessed
    constants (what an isolated agent can do), passes almost nothing: the house rules
    cannot be guessed."""
    ref = tmp_path / "ref"
    shutil.copytree(REPO / "tests" / "fixtures" / "codebook_reference", ref)
    assert run_codebook(ref)["passed"] == 20
    guess = tmp_path / "guess"
    guess.mkdir()
    (guess / "codebook.py").write_text(
        (ref / "codebook.py")
        .read_text()
        .replace(
            '{"A": "4", "E": "7", "I": "1", "O": "9", "U": "2"}',
            '{"A": "1", "E": "2", "I": "3", "O": "4", "U": "5"}',
        )
        .replace("n * 37 + 411", "n * 7 + 3")
        .replace("qwertyuiopasdfghjklzxcvbnm", "abcdefghijklmnopqrstuvwxyz")
        .replace("qty * 235", "qty * 100")
        .replace("qty >= 12", "qty >= 10")
        .replace('"KA", "BO", "TI"', '"JA", "FE", "MA"')
        .replace("day + 7", "day")
    )
    result = run_codebook(guess)
    assert result["passed"] <= 4, result  # only tests no constant affects (e.g. empty input)
