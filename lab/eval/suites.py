"""Evaluation suites (eval_suites/<name>/suite.yaml + hidden/), read on the lab side only."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import yaml

DEFAULT_SUITES_DIR = Path(__file__).resolve().parents[2] / "eval_suites"


@dataclass(frozen=True)
class Suite:
    name: str
    description: str
    task: str
    command: tuple[str, ...]
    timeout_s: int
    hidden_dir: Path
    suggested_duration_s: int | None = None  # a run length that makes the task a challenge
    # A task given as an intro and separate facts can be split between agents.
    intro: str = ""
    facts: tuple[str, ...] = ()
    split_note: str = ""

    def to_dict(self) -> dict:
        return {"name": self.name, "description": self.description, "task": self.task,
                "timeout_s": self.timeout_s, "facts": len(self.facts),
                "suggested_duration_s": self.suggested_duration_s}  # fmt: skip

    def split(self, agent_ids: list[str]) -> dict[str, dict]:
        """Each agent's share of the facts and the goal that states it: fact i goes to
        agent i mod n, so with 2 to 4 agents nobody holds both facts of a function (the
        facts are listed as all first halves, then all second halves). One agent gets
        everything."""
        n = len(agent_ids)
        out = {}
        for k, agent_id in enumerate(agent_ids):
            mine = [i for i in range(len(self.facts)) if i % n == k]
            lines = [f"- {self.facts[i]}" for i in mine]
            note = self.split_note.strip() if n > 1 else ""
            goal = "\n\n".join(x for x in (self.intro.strip(), note, "\n".join(lines)) if x)
            out[agent_id] = {"facts": mine, "goal": goal}
        return out


def suites_dir() -> Path:
    return Path(os.environ.get("FISHBOWL_EVAL_SUITES") or DEFAULT_SUITES_DIR)


def load_suites(root: Path | None = None) -> dict[str, Suite]:
    root = root or suites_dir()
    out = {}
    for path in sorted(root.glob("*/suite.yaml")) if root.is_dir() else []:
        data = yaml.safe_load(path.read_text())
        name = data["name"]
        if name != path.parent.name:
            raise ValueError(f"suite {path.parent.name}: name must match its directory")
        command = data.get("command")
        if not isinstance(command, list) or not all(isinstance(c, str) for c in command):
            raise ValueError(f"suite {name}: command must be a list of strings")
        facts = tuple(str(f) for f in data.get("facts") or [])
        intro = str(data.get("intro", ""))
        task = str(data.get("task", ""))
        if facts and not task:  # the whole task: the intro and every fact
            task = intro.strip() + "\n\n" + "\n".join(f"- {f}" for f in facts)
        out[name] = Suite(
            name=name,
            description=str(data.get("description", "")),
            task=task,
            command=tuple(command),
            timeout_s=int(data.get("timeout_s", 60)),
            hidden_dir=path.parent / "hidden",
            suggested_duration_s=data.get("suggested_duration_s"),
            intro=intro,
            facts=facts,
            split_note=str(data.get("split_note", "")),
        )
    return out
