"""An experiment as a YAML document ("design"): readable, editable, diffable, shareable.

    name: v3 toolkit A
    duration: 5m              # 90s, 10m, 2h, or seconds
    budget_usd: 0.3           # the run's total
    repetitions: 5            # optional (default 1), with mode: sequential | parallel
    seed: 12345               # optional; repetition i uses seed + i
    dm_policy: shared_channel # or none
    channels:
      - {name: team, members: [agent-1, agent-2, agent-3]}   # members: ["*"] = everyone
    groups:                   # identical agents, numbered agent-1, agent-2... across groups
      - name: Group A
        count: 3
        goal: |
          ...
        model: deepseek-flash
        budget_usd: 0.1       # per agent (default: the run's budget)
        rate_per_min: 6       # any agent setting: max_steps, max_tokens, temperature,
                              # show_time_left, allow_finish, system_prompt, ...
    world: {...}              # see lab/admin/world.py
    evaluation: {suite: toolkit, aggregate: any}

`design_of` turns a stored experiment into one; `parse` checks a document and returns it
normalised with every error found (not just the first); `create` makes the specs, the
experiment and its runs through the manager, which validates again.
"""

from __future__ import annotations

import re
from typing import Any

import yaml

from lab.admin.manager import CHANNEL_PATTERN, SPEC_DEFAULTS, Manager, ManagerError
from lab.admin.world import WorldError
from lab.admin.world import validate as validate_world
from lab.runner.docker_runner import ID_PATTERN

MAX_DESIGN_BYTES = 200_000
TOP_KEYS = ("name", "duration", "budget_usd", "repetitions", "mode", "inherit", "seed", "dm_policy",
            "channels", "groups", "world", "evaluation", "worker", "auto_analysis",
            "cloned_from")  # fmt: skip
GROUP_KEYS = ("name", "count", "agents", *SPEC_DEFAULTS)
DURATION = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(s|sec|m|min|h|hours?)?\s*$")


class DesignError(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


def parse_duration(value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError
    if isinstance(value, int | float):
        return int(value)
    m = DURATION.match(str(value))
    if not m:
        raise ValueError
    unit = (m.group(2) or "s")[0]
    return int(float(m.group(1)) * {"s": 1, "m": 60, "h": 3600}[unit])


def format_duration(seconds: int) -> str | int:
    for unit, size in (("h", 3600), ("m", 60)):
        if seconds % size == 0:
            return f"{seconds // size}{unit}"
    return f"{seconds}s"


# --- stored experiment → design ----------------------------------------------------------


def design_of(manager: Manager, experiment_id: str) -> dict[str, Any]:
    exp = manager.get_experiment(experiment_id)
    config = exp["config"]
    specs = {a["spec_id"]: manager.get_spec(a["spec_id"]) for a in config["agents"]}
    groups, last, numbered = [], None, 0
    for agent in config["agents"]:
        spec = specs[agent["spec_id"]]
        if agent["spec_id"] == last:
            groups[-1]["count"] += 1
            groups[-1]["agents"].append(agent["agent_id"])
            continue
        last = agent["spec_id"]
        prefix = f"{exp['name']} / "
        name = (
            spec["name"][len(prefix) :]
            if spec["name"].startswith(prefix)
            else f"Group {chr(65 + len(groups))}"
        )
        group: dict[str, Any] = {"name": name, "count": 1, "agents": [agent["agent_id"]]}
        for key, value in spec["config"].items():
            if key == "budget_usd":
                if value < config["budget_usd"]:
                    group["budget_usd"] = value
            elif value != SPEC_DEFAULTS.get(key) or key in ("goal", "model"):
                group[key] = value
        groups.append(group)
    for group in groups:  # agent ids are written only where they are not the default numbering
        expected = [f"agent-{numbered + i + 1}" for i in range(group["count"])]
        numbered += group["count"]
        if group["agents"] == expected:
            del group["agents"]
    design: dict[str, Any] = {
        "name": exp["name"],
        "duration": format_duration(config["duration_s"]),
        "budget_usd": config["budget_usd"],
    }
    if config.get("seed") is not None:
        design["seed"] = config["seed"]
    if config.get("dm_policy", "shared_channel") != "shared_channel":
        design["dm_policy"] = config["dm_policy"]
    if config.get("channels"):
        design["channels"] = config["channels"]
    design["groups"] = groups
    for key in ("world", "evaluation", "worker", "cloned_from"):
        if config.get(key):
            design[key] = config[key]
    if config.get("auto_analysis") is not None:  # {} is on, with the defaults
        design["auto_analysis"] = config["auto_analysis"] or True
    return design


class _Dumper(yaml.SafeDumper):
    pass


def _str(dumper, value: str):  # multi-line text (goals, prompts) as readable blocks
    style = "|" if "\n" in value else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", value, style=style)


_Dumper.add_representer(str, _str)


def tidy(design: dict[str, Any]) -> dict[str, Any]:
    """Leave out what is the default anyway, so a design reads short (the UI sends every
    field): agent settings at their defaults, a per-agent budget equal to the run's,
    empty sections; durations as 90s / 10m / 2h."""
    out = dict(design)
    if isinstance(out.get("duration"), int | float):
        out["duration"] = format_duration(int(out["duration"]))
    budget = out.get("budget_usd")
    groups = []
    for g in out.get("groups") or []:
        g = {k: v for k, v in g.items()
             if v is not None and (k in ("goal", "model", "name", "count", "agents")
                                   or SPEC_DEFAULTS.get(k, object()) != v)}  # fmt: skip
        if isinstance(budget, int | float) and g.get("budget_usd", 0) >= budget:
            g.pop("budget_usd", None)
        groups.append(g)
    out["groups"] = groups
    for key in ("channels", "world"):
        if not out.get(key):
            out.pop(key, None)
    if out.get("repetitions") == 1:
        out.pop("repetitions", None)
        out.pop("mode", None)
    if out.get("mode") != "generations" or out.get("inherit") == "same":
        out.pop("inherit", None)
    if out.get("dm_policy") == "shared_channel":
        out.pop("dm_policy")
    return out


def to_yaml(design: dict[str, Any]) -> str:
    return yaml.dump(design, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=100)


# --- design → checked, normalised ------------------------------------------------------


def parse(source: str | dict[str, Any]) -> dict[str, Any]:
    """Check a design (YAML text or an already-parsed dict). Returns it normalised
    (duration in seconds, agent ids filled in); raises DesignError with every problem."""
    errors: list[str] = []
    if isinstance(source, str):
        if len(source.encode()) > MAX_DESIGN_BYTES:
            raise DesignError([f"a design is at most {MAX_DESIGN_BYTES} bytes"])
        try:
            data = yaml.safe_load(source)
        except yaml.YAMLError as exc:
            mark = getattr(exc, "problem_mark", None)
            where = f" (line {mark.line + 1}, column {mark.column + 1})" if mark else ""
            raise DesignError([f"not valid YAML{where}: {getattr(exc, 'problem', exc)}"]) from exc
    else:
        data = source
    if not isinstance(data, dict):
        raise DesignError(["a design is a mapping (name:, duration:, groups: ...)"])
    for key in sorted(set(data) - set(TOP_KEYS)):
        errors.append(f"unknown field {key!r} (known: {', '.join(TOP_KEYS)})")
    out: dict[str, Any] = {}

    name = data.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 200:
        errors.append("name: required text (at most 200 characters)")
    out["name"] = name
    try:
        out["duration_s"] = parse_duration(data.get("duration"))
        if out["duration_s"] <= 0:
            raise ValueError
    except (ValueError, TypeError):
        errors.append("duration: e.g. 90s, 10m, 2h or a number of seconds")
    budget = data.get("budget_usd")
    if isinstance(budget, bool) or not isinstance(budget, int | float) or budget <= 0:
        errors.append("budget_usd: a number above 0 (the run's total)")
    out["budget_usd"] = budget
    reps = data.get("repetitions", 1)
    if isinstance(reps, bool) or not isinstance(reps, int) or not 1 <= reps <= 100:
        errors.append("repetitions: a whole number from 1 to 100")
    out["repetitions"] = reps
    mode = data.get("mode", "sequential")
    if mode not in ("sequential", "parallel", "generations"):
        errors.append("mode: sequential, parallel or generations")
    out["mode"] = mode
    inherit = data.get("inherit", "same")
    if inherit not in ("same", "best"):
        errors.append("inherit: same or best (for mode: generations)")
    out["inherit"] = inherit
    seed = data.get("seed")
    if seed is not None and (isinstance(seed, bool) or not isinstance(seed, int) or seed < 0):
        errors.append("seed: a whole number, 0 or more")
    out["seed"] = seed
    dm = data.get("dm_policy", "shared_channel")
    if dm not in ("shared_channel", "none"):
        errors.append("dm_policy: shared_channel or none")
    out["dm_policy"] = dm
    if data.get("cloned_from") is not None:
        out["cloned_from"] = data["cloned_from"]

    groups = data.get("groups")
    agents: list[dict[str, Any]] = []
    out["groups"] = []
    if not isinstance(groups, list) or not groups:
        errors.append("groups: a list of at least one group")
        groups = []
    for gi, group in enumerate(groups):
        where = f"groups[{gi + 1}]"
        if not isinstance(group, dict):
            errors.append(f"{where}: a mapping (name:, count:, goal:, ...)")
            continue
        for key in sorted(set(group) - set(GROUP_KEYS)):
            errors.append(f"{where}: unknown field {key!r}")
        count = group.get("count", 1)
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            errors.append(f"{where}.count: a whole number, 1 or more")
            count = 1
        ids = group.get("agents")
        if ids is None:
            ids = [f"agent-{len(agents) + i + 1}" for i in range(count)]
        elif not isinstance(ids, list) or len(ids) != count:
            errors.append(f"{where}.agents: a list of exactly {count} agent ids")
            ids = [f"agent-{len(agents) + i + 1}" for i in range(count)]
        for agent_id in ids:
            if not isinstance(agent_id, str) or not ID_PATTERN.match(agent_id):
                errors.append(f"{where}.agents: {agent_id!r} must match {ID_PATTERN.pattern}")
        config = {k: v for k, v in group.items() if k not in ("name", "count", "agents")}
        per_agent = config.get("budget_usd")
        if per_agent is not None and (not isinstance(per_agent, int | float) or per_agent <= 0):
            errors.append(f"{where}.budget_usd: above 0 (or leave it out: the run's budget)")
        for key, kind in (("goal", str), ("system_prompt", str), ("model", str)):
            if config.get(key) is not None and not isinstance(config[key], kind):
                errors.append(f"{where}.{key}: text")
        gname = group.get("name") or f"Group {chr(65 + gi)}"
        out["groups"].append({"name": str(gname), "count": count, "agents": list(ids),
                              "config": config})  # fmt: skip
        agents.extend({"agent_id": a, "group": gi} for a in ids)
    ids = [a["agent_id"] for a in agents]
    if len(set(ids)) != len(ids):
        errors.append("agent ids must be unique across groups")

    channels = data.get("channels") or []
    out["channels"] = []
    if not isinstance(channels, list):
        errors.append("channels: a list of {name, members}")
        channels = []
    for ci, c in enumerate(channels):
        where = f"channels[{ci + 1}]"
        if (
            not isinstance(c, dict)
            or not isinstance(c.get("name"), str)
            or not CHANNEL_PATTERN.match(c["name"])
        ):
            errors.append(f"{where}: name must be lowercase letters, digits, - or _")
            continue
        members = c.get("members")
        valid = members == ["*"] or (
            isinstance(members, list) and len(set(members)) >= 2 and not set(members) - set(ids)
        )
        if not valid:
            errors.append(f'{where} ({c["name"]}): 2+ agents of this design, or ["*"]')
            continue
        out["channels"].append({"name": c["name"], "members": list(members)})
    names = [c["name"] for c in out["channels"]]
    if len(set(names)) != len(names):
        errors.append("channel names must be unique")

    world = data.get("world")
    try:
        duration_s = out.get("duration_s") or 1
        out["world"] = validate_world(world, agent_ids=ids, channels=names, duration_s=duration_s)
    except WorldError as exc:
        errors.append(f"world: {exc}")
        out["world"] = {}
    if not out["world"].get("brief") and not data.get("evaluation"):
        for g in out["groups"]:
            if not g["config"].get("goal") and not g["config"].get("command"):
                errors.append(
                    f"group {g['name']!r}: a goal is required (or a world brief, or an evaluation)"
                )
    evaluation = data.get("evaluation")
    if evaluation:
        try:
            out["evaluation"] = Manager._check_evaluation(evaluation)
            from lab.eval.suites import load_suites

            task = load_suites()[out["evaluation"]["suite"]].task
            for g in out["groups"]:  # no goal: the suite's task
                if not g["config"].get("goal"):
                    g["config"]["goal"] = task
        except ManagerError as exc:
            errors.append(f"evaluation: {exc}")
    if data.get("worker"):
        try:
            out["worker"] = Manager._check_worker(data["worker"])
        except ManagerError as exc:
            errors.append(str(exc))
    if data.get("auto_analysis") not in (None, False):  # {} or true: on, with defaults
        try:
            out["auto_analysis"] = Manager._check_auto_analysis(data["auto_analysis"])
        except ManagerError as exc:
            errors.append(str(exc))
    if errors:
        raise DesignError(errors)
    return out


def create(manager: Manager, design: dict[str, Any], start: bool = True) -> dict[str, Any]:
    """Specs (one per group), the experiment and, if `start`, its runs."""
    specs = []
    for g in design["groups"]:
        config = dict(g["config"])
        config.setdefault("budget_usd", design["budget_usd"])
        config["budget_usd"] = min(config["budget_usd"], design["budget_usd"])
        name = design["name"] if len(design["groups"]) == 1 else f"{design['name']} / {g['name']}"
        specs.append(manager.create_spec(name, config)["id"])
    agents = [{"agent_id": a, "spec_id": specs[gi]}
              for gi, g in enumerate(design["groups"]) for a in g["agents"]]  # fmt: skip
    exp = manager.create_experiment(
        design["name"], agents, design["duration_s"], design["budget_usd"], design["channels"],
        design["dm_policy"], design.get("seed"), design.get("cloned_from"),
        design.get("world") or None, design.get("evaluation"),
        worker=design.get("worker"), auto_analysis=design.get("auto_analysis"),
    )  # fmt: skip
    runs = (
        manager.create_runs(exp["id"], design["repetitions"], design["mode"],
                            design.get("inherit", "same"))
        if start else []
    )  # fmt: skip
    return {"experiment": exp, "runs": runs}
