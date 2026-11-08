"""Pure helpers of the minimal agent (agent/fishbowl_agent.py)."""

import importlib.util
import json
from pathlib import Path

AGENT = Path(__file__).resolve().parents[2] / "agent" / "fishbowl_agent.py"
spec = importlib.util.spec_from_file_location("fishbowl_agent", AGENT)
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)


def group(i, size=1000):
    return [
        {
            "role": "assistant",
            "content": "",
            "reasoning_content": "r" * size,
            "tool_calls": [{"id": f"c{i}", "type": "function", "function": {"name": "bash"}}],
        },
        {"role": "tool", "tool_call_id": f"c{i}", "content": "x" * size},
    ]


def test_trim_keeps_head_and_whole_groups():
    head = [{"role": "system", "content": "s"}, {"role": "user", "content": "goal"}]
    messages = head + [m for i in range(10) for m in group(i)]
    trimmed = agent.trim_history(messages, max_chars=6000)
    assert trimmed[:2] == head
    assert "removed" in trimmed[2]["content"]
    rest = trimmed[3:]
    assert rest[0]["role"] == "assistant"  # never starts with an orphaned tool result
    ids = [m["tool_calls"][0]["id"] for m in rest if m["role"] == "assistant"]
    results = [m["tool_call_id"] for m in rest if m["role"] == "tool"]
    assert ids == results  # every kept call still has its result
    assert all("reasoning_content" in m for m in rest if m["role"] == "assistant")
    assert ids[-1] == "c9"  # the newest steps survive
    assert sum(len(json.dumps(m)) for m in trimmed) <= 6000


def test_trim_leaves_small_history_alone():
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": "g"}, *group(0, 10)]
    assert agent.trim_history(messages, max_chars=10_000) is messages


def test_truncate():
    assert agent.truncate("short", 100) == "short"
    out = agent.truncate("a" * 50 + "b" * 50, 30)
    assert out.startswith("a" * 20) and out.endswith("b" * 10) and "omitted" in out


def test_run_bash(tmp_path):
    out = json.loads(agent.run_bash("echo hi; echo err >&2; exit 3", str(tmp_path), 10, 1000))
    assert out == {"exit_code": 3, "stdout": "hi\n", "stderr": "err\n"}
    slow = json.loads(agent.run_bash("echo start; sleep 5", str(tmp_path), 0.5, 1000))
    assert slow["exit_code"] is None and "timed out" in slow["error"]
    big = json.loads(
        agent.run_bash("head -c 100000 /dev/zero | tr '\\0' x", str(tmp_path), 10, 1000)
    )
    assert len(big["stdout"]) < 1000 and "omitted" in big["stdout"]
