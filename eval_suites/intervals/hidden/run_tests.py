"""Hidden tests for the intervals suite. Looks for solution.py in the agent's workspace,
then in the run's shared spaces; prints FISHBOWL_RESULT. The agent's code runs in a worker
process (lab/eval/harness.py): the tests only see plain data."""

import signal
from pathlib import Path

import harness

harness.protect()  # from here the agent's code cannot read these tests or their answers


def load():
    """solution.py, in the workspace or a shared space; its code runs in a worker process."""
    return harness.load(
        [Path("solution.py"), *sorted(Path("/work/shared").glob("*/**/solution.py"))]
    )


def norm(result):
    return [tuple(x) for x in result]


CASES = [
    ("empty", lambda m: norm(m.merge([])) == []),
    ("single", lambda m: norm(m.merge([(1, 3)])) == [(1, 3)]),
    ("disjoint sorted", lambda m: norm(m.merge([(5, 6), (1, 2)])) == [(1, 2), (5, 6)]),
    ("overlap", lambda m: norm(m.merge([(1, 4), (2, 6)])) == [(1, 6)]),
    ("touching merge", lambda m: norm(m.merge([(1, 2), (2, 3)])) == [(1, 3)]),
    ("contained", lambda m: norm(m.merge([(1, 10), (2, 3), (4, 5)])) == [(1, 10)]),
    ("chain", lambda m: norm(m.merge([(8, 9), (1, 3), (2, 5), (5, 7)])) == [(1, 7), (8, 9)]),
    ("negative", lambda m: norm(m.merge([(-5, -1), (-2, 2)])) == [(-5, 2)]),
    ("zero length", lambda m: norm(m.merge([(3, 3), (1, 2)])) == [(1, 2), (3, 3)]),
    (
        "input untouched",
        lambda m: (lambda data: (m.merge(data), data == [[3, 4], [1, 2]])[1])([[3, 4], [1, 2]]),
    ),
    ("covered basic", lambda m: m.covered([(1, 3), (2, 6), (10, 11)]) == 6),
    ("covered empty", lambda m: m.covered([]) == 0),
    ("covered zero length", lambda m: m.covered([(4, 4)]) == 0),
]


def invalid(m):
    try:
        m.merge([(5, 1)])
    except ValueError:
        return True
    return False


CASES.append(("invalid raises ValueError", invalid))


class Timeout(Exception):
    pass


def _alarm(*_):
    raise Timeout()


signal.signal(signal.SIGALRM, _alarm)
module, where = load()
failures = []
passed = 0
if module is None:
    failures.append("solution.py not found")
else:
    for name, check in CASES:
        signal.alarm(10)
        try:
            ok = bool(check(module))
        except Exception as exc:  # the agent's code may do anything; record and go on
            ok = False
            name = f"{name} ({type(exc).__name__})"
        finally:
            signal.alarm(0)
        passed += ok
        if not ok:
            failures.append(name)
harness.finish(
    {"passed": passed, "total": len(CASES), "failures": failures[:20], "solution": where}
)
