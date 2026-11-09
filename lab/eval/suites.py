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

    def to_dict(self) -> dict:
        return {"name": self.name, "description": self.description, "task": self.task,
                "timeout_s": self.timeout_s,
                "suggested_duration_s": self.suggested_duration_s}  # fmt: skip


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
        out[name] = Suite(
            name=name,
            description=str(data.get("description", "")),
            task=str(data.get("task", "")),
            command=tuple(command),
            timeout_s=int(data.get("timeout_s", 60)),
            hidden_dir=path.parent / "hidden",
            suggested_duration_s=data.get("suggested_duration_s"),
        )
    return out
