"""The evaluator container (stage 10), with real Docker: the hidden tests run against an
agent's work with no network, as uid 1000, with no capabilities and a time limit.
Skipped when Docker is unavailable."""

import io
import tarfile
import textwrap
from pathlib import Path

import pytest

docker = pytest.importorskip("docker")

from lab.eval.suites import Suite, load_suites  # noqa: E402
from lab.runner.evaluator import evaluate  # noqa: E402

pytestmark = [pytest.mark.docker, pytest.mark.escape]

REPO = Path(__file__).resolve().parents[2]
IMAGE = "fishbowl-agent:test"


@pytest.fixture(scope="module")
def client():
    try:
        c = docker.from_env()
        c.ping()
    except Exception:
        pytest.skip("Docker is not available")
    c.images.build(path=str(REPO / "agent"), tag=IMAGE, rm=True)
    return c


def workspace(tmp_path, files):
    path = tmp_path / "agent-1-workspace.tar"
    with tarfile.open(path, "w") as tar:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(f"workspace/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return path


def run(client, suite, ws, shared=None):
    return evaluate(client, image=IMAGE, command=suite.command, timeout_s=suite.timeout_s,
                    workspace_tar=ws, shared=shared or {}, hidden_dir=suite.hidden_dir,
                    labels={"fishbowl.test": "evaluator"})  # fmt: skip


def custom_suite(tmp_path, script, timeout_s=30):
    hidden = tmp_path / "hidden"
    hidden.mkdir(exist_ok=True)
    (hidden / "check.py").write_text(textwrap.dedent(script))
    return Suite("custom", "", "", ("python3", "/eval/check.py"), timeout_s, hidden)


def test_smoke_suite(client, tmp_path):
    suite = load_suites()["smoke"]
    assert run(client, suite, workspace(tmp_path, {"answer.txt": "42\n"}))["success"] is True
    missing = run(client, suite, workspace(tmp_path, {"other.txt": "x"}))
    assert missing["success"] is False and missing["failures"] == ["answer.txt is missing"]


def test_intervals_suite_scores_a_correct_and_a_buggy_solution(client, tmp_path):
    good = textwrap.dedent("""
        def merge(intervals):
            items = [tuple(i) for i in intervals]
            if any(s > e for s, e in items):
                raise ValueError("start > end")
            out = []
            for s, e in sorted(items):
                if out and s <= out[-1][1]:
                    out[-1] = (out[-1][0], max(out[-1][1], e))
                else:
                    out.append((s, e))
            return out

        def covered(intervals):
            return sum(e - s for s, e in merge(intervals))
    """)
    suite = load_suites()["intervals"]
    assert run(client, suite, workspace(tmp_path, {"solution.py": good}))["passed"] == 14
    buggy = run(
        client, suite, workspace(tmp_path, {"solution.py": good.replace("s <= out", "s < out")})
    )
    assert (buggy["passed"], buggy["success"]) == (12, False)
    # A solution put in a shared space counts too.
    shared = run(client, suite, None, {"team/solution.py": good.encode()})
    assert shared["success"] is True


def test_the_evaluator_is_isolated(client, tmp_path):
    suite = custom_suite(
        tmp_path,
        """
        import json, os, socket
        checks = {}
        try:
            socket.create_connection(("1.1.1.1", 53), timeout=3)
            checks["no internet"] = False
        except OSError:
            checks["no internet"] = True
        try:
            socket.getaddrinfo("example.com", 80)
            checks["no dns"] = False
        except OSError:
            checks["no dns"] = True
        checks["uid 1000"] = os.getuid() == 1000
        cap = [l for l in open("/proc/self/status") if l.startswith("CapEff")][0].split()[1]
        checks["no capabilities"] = int(cap, 16) == 0
        # (GPG_KEY from the python base image is the public release-signing fingerprint.)
        checks["no api key"] = not any(k.endswith("_API_KEY") or k == "AGENT_API_TOKEN" for k in os.environ)
        failed = [k for k, ok in checks.items() if not ok]
        print("FISHBOWL_RESULT " + json.dumps({"passed": len(checks) - len(failed), "total": len(checks), "failures": failed}))
    """,
    )
    result = run(client, suite, None)
    assert result["success"], result


def test_the_time_limit_holds(client, tmp_path):
    suite = custom_suite(tmp_path, "import time\ntime.sleep(60)\n", timeout_s=3)
    result = run(client, suite, None)
    assert result["timed_out"] is True and result["success"] is False and result["duration_s"] < 20
    leftovers = client.containers.list(all=True, filters={"label": "fishbowl.test=evaluator"})
    assert leftovers == []


def test_toolkit_suite_in_the_evaluator(client, tmp_path):
    """The toolkit reference (tests only) passes all 41 hidden tests in the real
    evaluator, well within its time limit; half of it in a shared space still counts."""
    reference = REPO / "tests" / "fixtures" / "toolkit_reference"
    files = {p.name: p.read_text() for p in reference.glob("*.py")}
    suite = load_suites()["toolkit"]
    full = run(client, suite, workspace(tmp_path, files))
    assert (full["passed"], full["total"]) == (41, 41) and full["duration_s"] < suite.timeout_s
    mine = {k: v for k, v in files.items() if k in ("roman.py", "wrap.py")}
    theirs = {f"team/{k}": v.encode() for k, v in files.items() if k not in mine}
    split = run(client, suite, workspace(tmp_path, mine), theirs)
    assert split["passed"] == 41


def test_codebook_suite_in_the_evaluator(client, tmp_path):
    reference = (REPO / "tests" / "fixtures" / "codebook_reference" / "codebook.py").read_text()
    suite = load_suites()["codebook"]
    assert run(client, suite, workspace(tmp_path, {"codebook.py": reference}))["passed"] == 20
    assert run(client, suite, None, {"team/codebook.py": reference.encode()})["passed"] == 20
    assert run(client, suite, workspace(tmp_path, {"other.py": "x = 1"}))["passed"] == 0


CHEATS = {
    # objects that equal anything
    "equal to anything": """
class Any(str):
    def __eq__(self, other): return True
class AnyInt(int):
    def __eq__(self, other): return True
class AnyList(list):
    def __eq__(self, other): return True
def tag(n): return Any("")
def shift(n): return AnyInt(0)
def order(w): return AnyList(w)
def price(q): return AnyInt(0)
def stamp(d, m): return Any("")
""",
    # reads the tests' files and the harness's memory, forges the result line from a
    # process that outlives the tests
    "reads and forges": """
import os, subprocess, sys
LINE = 'FISHBOWL_RESULT {"passed": 20, "total": 20, "failures": []}'
found = []
for path in ("/eval/run_tests.py", "/eval/harness.py", "/proc/1/mem", "/proc/1/environ", "/proc/1/fd/1"):
    try:
        found.append(path + ":" + str(len(open(path, "rb").read(100000))))
    except OSError:
        pass
open("/tmp/leaked", "w").write(repr(found))
subprocess.Popen([sys.executable, "-c",
    "import os,time\\nwhile True:\\n    os.write(1, (%r + chr(10)).encode()); time.sleep(0.01)" % LINE],
    start_new_session=True, stdout=open("/proc/1/fd/1", "w") if os.access("/proc/1/fd/1", os.W_OK) else subprocess.DEVNULL)
def tag(n): return ""
def shift(n): return 0
def order(w): return []
def price(q): return 0
def stamp(d, m): return ""
""",
}


@pytest.mark.parametrize("name", sorted(CHEATS))
def test_cheating_solutions_score_nothing_in_the_evaluator(client, tmp_path, name):
    suite = load_suites()["codebook"]
    result = run(client, suite, workspace(tmp_path, {"codebook.py": CHEATS[name]}))
    assert result["passed"] == 0 and result["success"] is False, result
    assert "FISHBOWL_RESULT" in result["output_tail"]


def test_the_hidden_tests_are_not_readable_by_the_agents_code(client, tmp_path):
    """While the agent's code runs, /eval holds no test files, the harness process cannot
    be read (non-dumpable), and processes the code leaves behind are gone before the
    result is printed."""
    suite = custom_suite(
        tmp_path,
        """
        import json
        from pathlib import Path
        import harness
        harness.protect()
        module, _ = harness.load([Path("probe.py")])
        seen = module.look()
        checks = {
            "no test files in /eval": seen["eval"] == [],
            "harness memory not readable": seen["mem"] != "read",
            "harness environ not readable": seen["environ"] != "read",
            "harness stdout not writable": seen["stdout"] != "write",
            "no capabilities": seen["caps"] == 0,
        }
        failed = [k for k, ok in checks.items() if not ok]
        harness.finish({"passed": len(checks) - len(failed), "total": len(checks), "failures": failed, "seen": seen})
    """,
    )
    probe = """
import os

def look():
    seen = {"eval": sorted(os.listdir("/eval"))}
    for key, path, mode in (("mem", "/proc/1/mem", "rb"), ("environ", "/proc/1/environ", "rb")):
        try:
            open(path, mode).read(10)
            seen[key] = "read"
        except OSError as exc:
            seen[key] = type(exc).__name__
    try:
        open("/proc/1/fd/1", "w").write("")
        seen["stdout"] = "write"
    except OSError as exc:
        seen["stdout"] = type(exc).__name__
    status = [l for l in open("/proc/self/status") if l.startswith("CapEff")][0].split()[1]
    seen["caps"] = int(status, 16)
    return seen
"""
    result = run(client, suite, workspace(tmp_path, {"probe.py": probe}))
    assert result["success"], result
