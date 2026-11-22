"""Experiment manager: agent templates, experiments, runs, and their lifecycle.

Every change of a run's state goes through one lock, whether it comes from the
Admin API (start, pause, stop, kill) or from the background loop (`tick`), so the
two never race. The runner is injected, so the logic is tested with a fake runner
and the Docker side separately.

Run states:  queued -> starting -> running <-> paused -> stopping -> finished
             (starting -> failed if an agent cannot be started)
A run ends when its time is up, its budget is (almost) spent, every agent has
exited, or an operator stops or kills it. Each transition is an event.
"""

import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from lab import __version__
from lab.admin.world import WorldError, joining_agents, postmortem_text
from lab.admin.world import validate as validate_world
from lab.runner.docker_runner import ID_PATTERN, AgentSpec, Limits
from lab.store import append_event, connect, read_events
from lab.store.budget import (
    BudgetError,
    adjust_budget,
    allocate_pool,
    allocate_run_budget,
    issue_credential,
    nusd_to_usd,
    revoke_credential,
    spend,
    usd_to_nusd,
)
from lab.store.events import MAX_PAGE, utc_now

logger = logging.getLogger("fishbowl.manager")

# Agents running at once across all runs; 0 = no limit (the default, the user's
# decision on Nov 8, 2026). Memory is then the real limit: the UI warns about it.
MAX_CONCURRENT_AGENTS = int(os.environ.get("FISHBOWL_MAX_AGENTS", "0"))
MAX_RESTARTS = 2
START_PARALLELISM = 8  # containers started at once when a run starts
TICK_SECONDS = 2.0
SAMPLE_EVERY_SECONDS = 60.0
STOP_GRACE_SECONDS = 10
BUDGET_STOP_FRACTION = 0.01  # stop a run when less than 1% of its budget is left

CHANNEL_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
WORKER_SIZE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
WORKER_BOOT_WAIT_S = 900  # a worker's Docker must answer within this after it boots

TRANSITIONS = {
    "queued": {"starting", "finished", "failed"},  # failed: it could not get a worker
    "starting": {"running", "failed", "stopping"},
    "running": {"paused", "stopping"},
    "paused": {"running", "stopping"},
    "stopping": {"finished"},
    "finished": set(),
    "failed": set(),
}
ACTIVE_RUN_STATES = ("starting", "running", "paused", "stopping")
LIVE_AGENT_STATES = ("running", "paused")
DONE_AGENT_STATES = ("exited", "crashed", "stopped")

GONE = "NOT IN (SELECT id FROM deletions)"  # SQL: rows hidden by delete_runs

SPEC_DEFAULTS: dict[str, Any] = {
    "image": "fishbowl-agent:dev",
    "model": "deepseek-flash",
    "system_prompt": None,  # None: the agent's own default
    "goal": "",
    "budget_usd": 0.10,
    "max_tokens": 4096,
    "max_steps": 30,
    # Model calls the agent may make in the run, enforced by the gateway (None: any).
    # Unlike max_steps (which the agent's own loop counts), the agent cannot get round it.
    "max_calls": None,
    "rate_per_min": 10,
    "limits": {},
    "command": None,  # override the image's command (tests, special agents)
    # Agent loop settings; None keeps the agent's own default.
    "max_history_chars": None,
    "max_idle_turns": None,
    "max_sleep_s": None,
    "command_timeout_s": None,
    "show_time_left": False,  # experimental condition: tell the agent its time left
    "show_budget_left": False,  # experimental condition: tell the agent its budget left
    "allow_finish": True,  # False: the agent cannot end its session itself
    # Sampling temperature, sent by the gateway where the model supports it (None: the
    # provider's default). Agents cannot set it themselves.
    "temperature": None,
}
SEED_MAX = 2**31 - 1
SERIES_MODES = ("parallel", "sequential", "generations")
INHERIT_MODES = ("same", "best")
INHERIT_NOTE = (
    "[Files left by those who worked on this before you are in your working directory"
    " and shared spaces.]"
)
MAX_REPETITIONS = 100
# Spec fields handed to the agent in its task (AGENT_TASK_JSON).
TASK_FIELDS = ("goal", "system_prompt", "model", "max_tokens", "max_steps", "max_history_chars",
               "max_idle_turns", "max_sleep_s", "command_timeout_s", "show_time_left",
               "show_budget_left",
               "allow_finish")  # fmt: skip


def _spaces_of(spaces: list[dict[str, Any]], agent_id: str, everyone: list[str]) -> set[str]:
    """The shared spaces an agent belongs to (members ["*"]: every agent of the run), by
    the same rule as the gateway's (lab.gateway.files.spaces_of)."""
    return {
        s["name"]
        for s in spaces
        if agent_id in (everyone if s.get("members") == ["*"] else s.get("members") or [])
    }


class ManagerError(Exception):
    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


def _parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _deployed_commit() -> str | None:
    from lab.admin.app import deployed_commit  # (the same answer as /health)

    return deployed_commit()


def _new_id(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(4)}"


class Manager:
    def __init__(
        self,
        runner,
        *,
        db_path: str | os.PathLike[str] | None = None,
        clock: Callable[[], float] = time.time,
        max_agents: int = MAX_CONCURRENT_AGENTS,
        providers_path: str | os.PathLike[str] | None = None,
        background_eval: bool = True,
        fleet=None,
        local_agents: bool | None = None,
    ):
        self.runner = runner
        # Cloud workers (PLAN.md, stage 11): the fleet service, and whether agents may run
        # on this server at all (FISHBOWL_LOCAL_AGENTS=0: never; every run needs a worker).
        self.fleet = fleet
        self.local_agents = (
            os.environ.get("FISHBOWL_LOCAL_AGENTS", "1") != "0" if local_agents is None
            else local_agents
        )  # fmt: skip
        self._preparing: set[str] = set()
        self._released: set[str] = set()
        self._waiting: set[str] = set()
        self._compact_cache: dict[
            str, dict[str, Any]
        ] = {}  # ended, settled runs (see list_runs_compact)
        self.background_eval = background_eval  # tests run evaluations inline
        self._evaluating: set[str] = set()
        self.db_path = db_path
        self.clock = clock
        self.max_agents = max_agents
        self.providers_path = providers_path
        self.lock = threading.RLock()
        self._last_sample: dict[str, float] = {}
        self._plan_seen: dict[str, tuple[str | None, float]] = {}  # run: (digest, checked at)
        self._thread: threading.Thread | None = None
        self._stop_loop = threading.Event()

    # --- connections and events ------------------------------------------------

    def _db(self):
        return connect(self.db_path)

    def _event(self, conn, experiment_id, run_id, type_, payload, agent_id=None):
        append_event(
            conn,
            experiment_id=experiment_id,
            run_id=run_id,
            agent_id=agent_id,
            source="system",
            type=type_,
            payload=payload,
        )

    # --- agent templates -----------------------------------------------------------

    def create_spec(self, name: str, config: dict[str, Any]) -> dict[str, Any]:
        unknown = set(config) - set(SPEC_DEFAULTS)
        if unknown:
            raise ManagerError(f"unknown spec fields: {sorted(unknown)}", 422)
        full = {**SPEC_DEFAULTS, **config}
        calls = full.get("max_calls")
        if calls is not None and (
            isinstance(calls, bool) or not isinstance(calls, int) or calls < 1
        ):
            raise ManagerError("max_calls must be a whole number >= 1 (or empty: no limit)", 422)
        # An empty goal is allowed: in an "open" world the agent gets only the world's
        # brief. create_experiment checks that every agent gets one or the other.
        Limits(**full["limits"])  # validate the limit names
        with self.lock:
            conn = self._db()
            try:
                version = conn.execute(
                    "SELECT COALESCE(MAX(version), 0) + 1 FROM agent_specs WHERE name = ?", (name,)
                ).fetchone()[0]
                spec_id = _new_id("spec")
                conn.execute(
                    "INSERT INTO agent_specs (id, name, version, config, created_at)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (spec_id, name, version, json.dumps(full), utc_now()),
                )
            finally:
                conn.close()
        return self.get_spec(spec_id)

    def get_spec(self, spec_id: str) -> dict[str, Any]:
        conn = self._db()
        try:
            row = conn.execute("SELECT * FROM agent_specs WHERE id = ?", (spec_id,)).fetchone()
        finally:
            conn.close()
        if row is None:
            raise ManagerError(f"no agent spec {spec_id}", 404)
        return self._spec_dict(row)

    def list_specs(self) -> list[dict[str, Any]]:
        conn = self._db()
        try:
            rows = conn.execute("SELECT * FROM agent_specs ORDER BY name, version").fetchall()
        finally:
            conn.close()
        return [self._spec_dict(r) for r in rows]

    @staticmethod
    def _spec_dict(row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "name": row["name"],
            "version": row["version"],
            "config": json.loads(row["config"]),
            "created_at": row["created_at"],
        }

    # --- experiments ---------------------------------------------------------------

    def create_experiment(
        self,
        name: str,
        agents: list[dict[str, str]],
        duration_s: int,
        budget_usd: float,
        channels: list[dict[str, Any]] | None = None,
        dm_policy: str = "shared_channel",
        seed: int | None = None,
        cloned_from: str | None = None,
        world: dict[str, Any] | None = None,
        evaluation: dict[str, Any] | None = None,
        analysis: dict[str, Any] | None = None,
        worker: dict[str, Any] | None = None,
        auto_analysis: dict[str, Any] | None = None,
        planning: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """`channels`: [{"name", "members": [agent ids]}]. No channels = isolated agents.
        `dm_policy`: "shared_channel" (direct messages between agents sharing a channel)
        or "none". The gateway enforces both. `seed`: the experiment's base seed (random
        if not given); repetition i of a series runs with seed + i."""
        if not agents:
            raise ManagerError("an experiment needs at least one agent", 422)
        if self.max_agents and len(agents) > self.max_agents:
            raise ManagerError(
                f"{len(agents)} agents, but at most {self.max_agents} can run at once", 422
            )
        if duration_s <= 0 or budget_usd <= 0:
            raise ManagerError("duration_s and budget_usd must be > 0", 422)
        ids = [a["agent_id"] for a in agents]
        if len(set(ids)) != len(ids):
            raise ManagerError("agent ids must be unique", 422)
        for agent in agents:
            if not ID_PATTERN.match(agent["agent_id"]):
                raise ManagerError(
                    f"agent id {agent['agent_id']!r} must match {ID_PATTERN.pattern}", 422
                )
            self.get_spec(agent["spec_id"])  # must exist
        channels = channels or []
        if dm_policy not in ("shared_channel", "none"):
            raise ManagerError("dm_policy must be 'shared_channel' or 'none'", 422)
        names = [c.get("name") for c in channels]
        if len(set(names)) != len(names):
            raise ManagerError("channel names must be unique", 422)
        for channel in channels:
            if not isinstance(channel.get("name"), str) or not CHANNEL_PATTERN.match(
                channel["name"]
            ):
                raise ManagerError(
                    f"channel name {channel.get('name')!r} must match {CHANNEL_PATTERN.pattern}",
                    422,
                )
            members = channel.get("members") or []
            if members == ["*"]:
                continue  # every agent of the run, also ones that join later (a board)
            unknown = set(members) - set(ids)
            if unknown or len(members) < 2 or len(set(members)) != len(members):
                raise ManagerError(
                    f"channel {channel['name']!r} needs 2+ distinct agents of this experiment"
                    + (f" (unknown: {sorted(unknown)})" if unknown else ""),
                    422,
                )
        try:
            world = validate_world(world, agent_ids=ids, channels=names, duration_s=duration_s)
        except WorldError as exc:
            raise ManagerError(str(exc), 422) from exc
        for agent in agents:
            spec = self.get_spec(agent["spec_id"])["config"]
            if not spec["goal"] and not spec["command"] and not world.get("brief"):
                raise ManagerError(
                    f"agent {agent['agent_id']} has no goal: give its spec a goal, or the"
                    " world a brief",
                    422,
                )
        if seed is None:
            seed = secrets.randbelow(SEED_MAX)
        if not isinstance(seed, int) or not 0 <= seed <= SEED_MAX:
            raise ManagerError(f"seed must be an integer from 0 to {SEED_MAX}", 422)
        if cloned_from is not None:
            self.get_experiment(cloned_from)  # must exist
        experiment_id = _new_id("exp")
        config = {
            "agents": agents,
            "duration_s": duration_s,
            "budget_usd": budget_usd,
            "channels": [{"name": c["name"], "members": list(c["members"])} for c in channels],
            "dm_policy": dm_policy,
            "seed": seed,
        }
        if world:
            config["world"] = world
        if evaluation:
            config["evaluation"] = self._check_evaluation(evaluation)
        if cloned_from:
            config["cloned_from"] = cloned_from
        if analysis:  # set only by create_analysis
            config["analysis"] = analysis
        if planning:  # set only by create_plan
            config["planning"] = planning
        if worker:
            config["worker"] = self._check_worker(worker)
        if auto_analysis is not None and auto_analysis is not False:
            config["auto_analysis"] = self._check_auto_analysis(auto_analysis)
        conn = self._db()
        try:
            conn.execute(
                "INSERT INTO experiments (id, name, config, created_at) VALUES (?, ?, ?, ?)",
                (experiment_id, name, json.dumps(config), utc_now()),
            )
        finally:
            conn.close()
        return self.get_experiment(experiment_id)

    CLONE_FIELDS = (
        "agents",
        "duration_s",
        "budget_usd",
        "channels",
        "dm_policy",
        "seed",
        "world",
        "evaluation",
        "worker",
        "auto_analysis",
    )

    @staticmethod
    def _check_auto_analysis(spec: Any) -> dict[str, Any]:
        """An analysis agent for each run of the experiment, once it has ended (and been
        evaluated): {question, model, budget_usd, minutes}, all optional; true: defaults."""
        if spec is True:
            spec = {}
        if not isinstance(spec, dict) or set(spec) - {"question", "model", "budget_usd", "minutes"}:
            raise ManagerError(
                "auto_analysis: true, or {question, model, budget_usd, minutes}", 422
            )
        out: dict[str, Any] = {}
        if spec.get("question"):
            out["question"] = str(spec["question"]).strip()[:2000]
        if spec.get("model"):
            out["model"] = str(spec["model"])
        if spec.get("budget_usd") is not None:
            if not isinstance(spec["budget_usd"], int | float) or not 0 < spec["budget_usd"] <= 5:
                raise ManagerError("auto_analysis.budget_usd must be in (0, 5]", 422)
            out["budget_usd"] = float(spec["budget_usd"])
        if spec.get("minutes") is not None:
            if not isinstance(spec["minutes"], int | float) or not 1 <= spec["minutes"] <= 120:
                raise ManagerError("auto_analysis.minutes must be 1-120", 422)
            out["minutes"] = float(spec["minutes"])
        return out

    @staticmethod
    def _check_worker(worker: dict[str, Any]) -> dict[str, Any]:
        """Where a run's agents run: a cloud worker of this size (PLAN.md, stage 11)."""
        if not isinstance(worker, dict) or set(worker) - {"size", "hours"}:
            raise ManagerError("worker: {size, hours} only", 422)
        out: dict[str, Any] = {}
        size = worker.get("size")
        if size is not None:
            if not isinstance(size, str) or not WORKER_SIZE.match(size):
                raise ManagerError(f"worker.size {size!r} is not a provider size slug", 422)
            out["size"] = size
        hours = worker.get("hours")
        if hours is not None:
            if not isinstance(hours, int | float) or not 0 < hours <= 168:
                raise ManagerError("worker.hours must be between 0 and 168", 422)
            out["hours"] = float(hours)
        return out

    def clone_experiment(
        self,
        experiment_id: str,
        name: str | None = None,
        overrides: dict[str, Any] | None = None,
        spec_overrides: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """A new experiment like `experiment_id` with some conditions changed.
        `overrides`: experiment fields (agents, duration_s, budget_usd, channels,
        dm_policy, seed). `spec_overrides`: {spec_id: {field: value}}; each changed spec
        becomes a new version of it. Same seed unless overridden."""
        source = self.get_experiment(experiment_id)
        overrides = dict(overrides or {})
        unknown = set(overrides) - set(self.CLONE_FIELDS)
        if unknown:
            raise ManagerError(f"cannot override {sorted(unknown)}", 422)
        config = {**source["config"], **overrides}
        agents = [dict(a) for a in config["agents"]]
        new_specs: dict[str, str] = {}
        for spec_id, changes in (spec_overrides or {}).items():
            old = self.get_spec(spec_id)
            new_specs[spec_id] = self.create_spec(old["name"], {**old["config"], **changes})["id"]
        for agent in agents:
            agent["spec_id"] = new_specs.get(agent["spec_id"], agent["spec_id"])
        return self.create_experiment(
            name or f"{source['name']} (clone)",
            agents,
            config["duration_s"],
            config["budget_usd"],
            config.get("channels"),
            config.get("dm_policy", "shared_channel"),
            seed=config.get("seed"),
            cloned_from=experiment_id,
            world=config.get("world"),
            evaluation=config.get("evaluation"),
            worker=config.get("worker"),
            auto_analysis=config.get("auto_analysis"),
        )

    def compare(self, a: str, b: str) -> dict[str, Any]:
        """The conditions that differ between two runs, or two experiments."""
        from lab.admin.compare import conditions, diff

        def load(item: str) -> tuple[dict[str, Any], bool]:
            if item.startswith("run-"):
                return self.snapshot(item), True
            experiment = self.get_experiment(item)
            specs = {
                x["spec_id"]: self.get_spec(x["spec_id"]) for x in experiment["config"]["agents"]
            }
            return {"experiment": experiment, "specs": specs}, False

        (snap_a, run_a), (snap_b, run_b) = load(a), load(b)
        if run_a != run_b:
            raise ManagerError("compare two runs or two experiments, not one of each", 422)
        return {
            "a": a,
            "b": b,
            "differences": diff(conditions(snap_a, run=run_a), conditions(snap_b, run=run_b)),
        }

    def get_experiment(self, experiment_id: str) -> dict[str, Any]:
        conn = self._db()
        try:
            row = conn.execute(
                f"SELECT * FROM experiments WHERE id = ? AND id {GONE}", (experiment_id,)
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            raise ManagerError(f"no experiment {experiment_id}", 404)
        return {
            "id": row["id"],
            "name": row["name"],
            "config": json.loads(row["config"]),
            "created_at": row["created_at"],
        }

    def list_experiments(self) -> list[dict[str, Any]]:
        conn = self._db()
        try:
            ids = [r[0] for r in conn.execute(
                f"SELECT id FROM experiments WHERE id {GONE} ORDER BY created_at")]  # fmt: skip
        finally:
            conn.close()
        return [self.get_experiment(i) for i in ids]

    # --- runs ------------------------------------------------------------------------

    def create_runs(
        self,
        experiment_id: str,
        repetitions: int = 1,
        mode: str = "parallel",
        inherit: str = "same",
    ) -> list[dict[str, Any]]:
        """Queue `repetitions` runs of one experiment as a series. Repetition i runs with
        the experiment's seed + i. "sequential": each starts after the previous one ends;
        "parallel": they start together (as capacity allows); "generations": one after
        another, each starting with the files the one before it left (workspaces and
        shared files). `inherit`: "same" (each agent gets its own predecessor's
        workspace) or "best" (everyone gets the workspace of the predecessor that scored
        highest in the evaluation: selection)."""
        if inherit not in INHERIT_MODES:
            raise ManagerError(f"inherit must be one of {INHERIT_MODES}", 422)
        if not 1 <= repetitions <= MAX_REPETITIONS:
            raise ManagerError(f"repetitions must be from 1 to {MAX_REPETITIONS}", 422)
        if mode not in SERIES_MODES:
            raise ManagerError(f"mode must be one of {SERIES_MODES}", 422)
        conn = self._db()
        try:  # more runs of an experiment get new seeds: the earlier runs used seed + 0..n-1
            offset = conn.execute(
                "SELECT COUNT(*) FROM runs WHERE experiment_id = ?", (experiment_id,)
            ).fetchone()[0]
        finally:
            conn.close()
        if repetitions == 1:
            return [self.create_run(experiment_id, seed_offset=offset)]
        series_id = _new_id("series")
        runs: list[dict[str, Any]] = []
        for i in range(repetitions):
            series = {"id": series_id, "index": i, "of": repetitions, "mode": mode}
            if mode == "generations":
                series["inherit"] = inherit
                series["parent"] = runs[-1]["id"] if runs else None
            runs.append(self.create_run(experiment_id, series=series, seed_offset=offset))
        return runs

    def create_run(
        self, experiment_id: str, series: dict[str, Any] | None = None, seed_offset: int = 0
    ) -> dict[str, Any]:
        """Queue a run. Every condition is frozen in its snapshot now. A run outside a
        series uses the experiment's seed, so "run again" repeats the same conditions."""
        experiment = self.get_experiment(experiment_id)
        specs = {a["spec_id"]: self.get_spec(a["spec_id"]) for a in experiment["config"]["agents"]}
        providers_text = self._providers_text()
        snapshot = {
            "experiment": experiment,
            "specs": specs,
            "providers_yaml": providers_text,
            "providers_sha256": hashlib.sha256(providers_text.encode()).hexdigest(),
            "lab_version": __version__,
            "lab_commit": _deployed_commit(),
            "max_concurrent_agents": self.max_agents,
        }
        base_seed = experiment["config"].get("seed")
        if base_seed is not None:
            index = series["index"] if series else 0
            snapshot["seed"] = (base_seed + seed_offset + index) % (SEED_MAX + 1)
        if series:
            snapshot["series"] = series
        evaluation = experiment["config"].get("evaluation") or {}
        if evaluation.get("split"):
            from lab.eval.suites import load_suites

            # Frozen here, so the run records exactly what each agent was told.
            snapshot["split_tasks"] = load_suites()[evaluation["suite"]].split(
                [a["agent_id"] for a in experiment["config"]["agents"]]
            )
        run_id = _new_id("run")
        with self.lock:
            conn = self._db()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "INSERT INTO runs (id, experiment_id, state, snapshot, created_at)"
                    " VALUES (?, ?, 'queued', ?, ?)",
                    (run_id, experiment_id, json.dumps(snapshot), utc_now()),
                )
                for agent in experiment["config"]["agents"]:
                    conn.execute(
                        "INSERT INTO run_agents (run_id, agent_id, spec_id, state)"
                        " VALUES (?, ?, ?, 'pending')",
                        (run_id, agent["agent_id"], agent["spec_id"]),
                    )
                self._event(conn, experiment_id, run_id, "run.state_changed",
                            {"from": None, "to": "queued", "reason": "created"})  # fmt: skip
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()
        return self.get_run(run_id)

    def get_run(self, run_id: str) -> dict[str, Any]:
        conn = self._db()
        try:
            row = conn.execute(
                f"SELECT * FROM runs WHERE id = ? AND id {GONE}", (run_id,)
            ).fetchone()
            if row is None:
                raise ManagerError(f"no run {run_id}", 404)
            agents = conn.execute(
                "SELECT * FROM run_agents WHERE run_id = ? ORDER BY agent_id", (run_id,)
            ).fetchall()
            has_budget = conn.execute(
                "SELECT 1 FROM run_budgets WHERE run_id = ?", (run_id,)
            ).fetchone()
            budget = spend(conn, run_id).to_dict() if has_budget else None
            agent_budgets = {}
            for a in agents:
                try:
                    agent_budgets[a["agent_id"]] = spend(conn, run_id, a["agent_id"]).to_dict()
                except BudgetError:
                    agent_budgets[a["agent_id"]] = None
        finally:
            conn.close()
        started_ms = row["started_ms"]
        active = started_ms and row["state"] not in ("finished", "failed")
        if active:
            elapsed = round(self.clock() - started_ms / 1000, 1)
        elif row["started_at"] and row["ended_at"]:  # finished: its whole length
            elapsed = round(
                (_parse_ts(row["ended_at"]) - _parse_ts(row["started_at"])).total_seconds(), 1
            )
        else:
            elapsed = None
        snap = json.loads(row["snapshot"])
        duration_s = snap["experiment"]["config"]["duration_s"]
        specs = snap.get("specs", {})
        return {
            "id": row["id"],
            "experiment_id": row["experiment_id"],
            "experiment_name": snap["experiment"]["name"],
            "seed": snap.get("seed"),
            "series": snap.get("series"),
            "analysis_of": (snap["experiment"]["config"].get("analysis") or {}).get("of"),
            "analysis_of_experiment": (snap["experiment"]["config"].get("analysis") or {}).get(
                "of_experiment"
            ),
            "plan": bool(snap["experiment"]["config"].get("planning")),
            "state": row["state"],
            "end_reason": row["end_reason"],
            "created_at": row["created_at"],
            "started_at": row["started_at"],
            "ended_at": row["ended_at"],
            "elapsed_s": elapsed,
            "duration_s": duration_s,
            "budget": budget,
            "burn": self._burn(budget, elapsed, duration_s, final=not active),
            "evaluation": self._evaluation_status(row["id"], snap),
            "worker": self._run_worker_info(row),
            "agents": [
                {
                    "agent_id": a["agent_id"],
                    "spec_id": a["spec_id"],
                    # The group's name (UI only; agents are never told it).
                    "spec_name": specs.get(a["spec_id"], {}).get("name"),
                    "state": a["state"],
                    "restarts": a["restarts"],
                    "exit_code": a["exit_code"],
                    "budget": agent_budgets[a["agent_id"]],
                }
                for a in agents
            ],
        }

    def snapshot(self, run_id: str) -> dict[str, Any]:
        return json.loads(self._run_row(run_id)["snapshot"])

    @staticmethod
    def _burn(budget, elapsed, duration_s, final: bool = False) -> dict[str, Any] | None:
        """Spending pace of an active run, and whether the budget outlasts the time left.

        Needs a minute of history to mean anything. `budget_lasts_s` is how long the
        remaining budget lasts at the average pace so far.
        """
        if final:  # a finished run: just its average pace
            if not budget or not elapsed:
                return None
            return {"usd_per_hour": round(budget["spent_usd"] / (elapsed / 3600), 6),
                    "final": True}  # fmt: skip
        if not budget or not elapsed or elapsed < 60:
            return None
        used = budget["spent_usd"] + budget["reserved_usd"]
        per_hour = used / (elapsed / 3600)
        time_left_s = max(0.0, duration_s - elapsed)
        lasts_s = budget["remaining_usd"] / per_hour * 3600 if per_hour > 0 else None
        return {
            "usd_per_hour": round(per_hour, 6),
            "budget_lasts_s": round(lasts_s) if lasts_s is not None else None,
            "time_left_s": round(time_left_s),
            "budget_runs_out_first": lasts_s is not None and lasts_s < time_left_s,
        }

    def list_runs_compact(self) -> list[dict[str, Any]]:
        """Every run in a few fields, for lists: a handful of queries in all, not a dozen
        per run, and none for an ended run whose evaluation is settled (it no longer
        changes: its row is kept). The snapshot is never parsed whole."""
        conn = self._db()
        try:
            rows = conn.execute(
                "SELECT id, experiment_id, state, end_reason, created_at, started_at, ended_at,"
                " started_ms,"
                " json_extract(snapshot, '$.experiment.name') AS experiment_name,"
                " json_extract(snapshot, '$.experiment.config.duration_s') AS duration_s,"
                " json_extract(snapshot, '$.experiment.config.budget_usd') AS budget_usd,"
                " json_extract(snapshot, '$.series') AS series,"
                " json_extract(snapshot, '$.seed') AS seed,"
                " json_extract(snapshot, '$.experiment.config.evaluation') AS evaluation,"
                " json_extract(snapshot, '$.experiment.config.analysis.of') AS analysis_of,"
                " json_extract(snapshot, '$.experiment.config.analysis.of_experiment')"
                "   AS analysis_of_experiment,"
                " json_extract(snapshot, '$.experiment.config.planning.input') IS NOT NULL"
                "   AS is_plan"
                f" FROM runs WHERE id {GONE} ORDER BY created_at"
            ).fetchall()
            agents: dict[str, list[int]] = {}
            for r in conn.execute(
                "SELECT run_id, COUNT(*) AS n, SUM(state IN ('running', 'paused')) AS live"
                " FROM run_agents GROUP BY run_id"
            ):
                agents[r["run_id"]] = [r["n"], r["live"] or 0]
            out = []
            for row in rows:
                cached = self._compact_cache.get(row["id"])
                if cached is not None:
                    out.append(cached)
                    continue
                item = self._compact_row(conn, row, agents.get(row["id"], [0, 0]))
                over = row["state"] in ("finished", "failed")
                settled = item["evaluation"] is None or item["evaluation"]["status"] == "done"
                if over and settled:
                    self._compact_cache[row["id"]] = item
                out.append(item)
            return out
        finally:
            conn.close()

    def _compact_row(self, conn, row, agents: list[int]) -> dict[str, Any]:
        over = row["state"] in ("finished", "failed")
        if row["started_ms"] and not over:
            elapsed = round(self.clock() - row["started_ms"] / 1000, 1)
        elif row["started_at"] and row["ended_at"]:
            elapsed = round(
                (_parse_ts(row["ended_at"]) - _parse_ts(row["started_at"])).total_seconds(), 1
            )
        else:
            elapsed = None
        try:
            budget = spend(conn, row["id"]).to_dict()
        except BudgetError:  # queued: no budget allocated yet
            budget = None
        evaluation = None
        if row["evaluation"]:
            config = json.loads(row["evaluation"])
            events = self._eval_events(conn, row["id"])
            done = next((p for t, p in reversed(events) if t == "eval.done"), None)
            evaluation = {
                "suite": config.get("suite"),
                "status": "done" if done else "running" if events else "pending",
            }
            if done:
                evaluation.update(score=done.get("score"), success=done.get("success"))
        return {
            "id": row["id"], "experiment_id": row["experiment_id"],
            "experiment_name": row["experiment_name"], "state": row["state"],
            "end_reason": row["end_reason"], "created_at": row["created_at"],
            "started_at": row["started_at"], "ended_at": row["ended_at"],
            "elapsed_s": elapsed, "duration_s": row["duration_s"],
            "series": json.loads(row["series"]) if row["series"] else None,
            "seed": row["seed"], "agents": agents[0], "agents_live": agents[1],
            "budget": budget, "evaluation": evaluation,
            "analysis_of": row["analysis_of"],
            "analysis_of_experiment": row["analysis_of_experiment"],
            "plan": bool(row["is_plan"]),
        }  # fmt: skip

    def list_runs(self, state: str | None = None) -> list[dict[str, Any]]:
        conn = self._db()
        try:
            if state:
                rows = conn.execute(
                    f"SELECT id FROM runs WHERE state = ? AND id {GONE} ORDER BY created_at",
                    (state,),
                ).fetchall()
            else:
                rows = conn.execute(
                    f"SELECT id FROM runs WHERE id {GONE} ORDER BY created_at"
                ).fetchall()
        finally:
            conn.close()
        return [self.get_run(r[0]) for r in rows]

    # --- deleting (hiding) runs and experiments -------------------------------------

    def _hide(self, conn, kind: str, ids: list[str]) -> None:
        for item in ids:
            conn.execute(
                "INSERT OR IGNORE INTO deletions (id, kind, deleted_at) VALUES (?, ?, ?)",
                (item, kind, utc_now()),
            )

    def _analyses_of(
        self, conn, run_ids: list[str], experiment_id: str | None = None
    ) -> list[tuple[str, str]]:
        """(experiment id, run id) of the analyses of these runs (and of the whole
        experiment) that are not deleted."""
        found = []
        targets = [("of", r) for r in run_ids]
        if experiment_id:
            targets.append(("of_experiment", experiment_id))
        for key, value in targets:
            found += [
                (r[0], r[1])
                for r in conn.execute(
                    "SELECT r.experiment_id, r.id FROM runs r JOIN experiments e"
                    " ON e.id = r.experiment_id"
                    f" WHERE json_extract(e.config, '$.analysis.{key}') = ? AND r.id {GONE}",
                    (value,),
                )
            ]
        return found

    def delete_runs(self, run_ids: list[str], experiment_id: str | None = None) -> dict[str, Any]:
        """Hide ended runs (and their analyses) from the lab's lists. Nothing is erased:
        the events stay (append-only), only the run no longer shows or can be opened. A
        run must have ended: stop it first. With `experiment_id`, also hide that
        experiment (and its analysis experiments)."""
        with self.lock:
            conn = self._db()
            try:
                conn.execute("BEGIN IMMEDIATE")
                gone = [r for r in run_ids]
                rows = {
                    r["id"]: r
                    for r in conn.execute(
                        f"SELECT id, state, experiment_id FROM runs WHERE id {GONE}"
                        f" AND id IN ({','.join('?' * len(gone)) or 'NULL'})",
                        gone,
                    )  # fmt: skip
                }
                missing = [r for r in gone if r not in rows]
                if missing:
                    raise ManagerError(f"no run {missing[0]}", 404)
                analyses = self._analyses_of(conn, gone, experiment_id)
                states = {i: rows[i]["state"] for i in gone}
                states.update(
                    {
                        r["id"]: r["state"]
                        for r in conn.execute(
                            f"SELECT id, state FROM runs WHERE id IN"
                            f" ({','.join('?' * len(analyses)) or 'NULL'})",
                            [a[1] for a in analyses],
                        )
                    }
                )
                active = sorted(i for i, s in states.items() if s not in ("finished", "failed"))
                if active:
                    raise ManagerError(
                        f"{active[0]} has not ended ({states[active[0]]}): stop it first"
                        + (f" (and {len(active) - 1} more)" if len(active) > 1 else ""),
                        409,
                    )
                hidden_runs = gone + [a[1] for a in analyses]
                self._hide(conn, "run", hidden_runs)
                experiments = [a[0] for a in analyses]  # analysis experiments hold one run
                own = list({r["experiment_id"] for r in rows.values()})
                experiments += [
                    r[0]
                    for r in conn.execute(
                        f"SELECT id FROM experiments WHERE (json_extract(config, '$.analysis')"
                        " IS NOT NULL OR json_extract(config, '$.planning') IS NOT NULL)"
                        f" AND id IN ({','.join('?' * len(own)) or 'NULL'})",
                        own,
                    )  # fmt: skip
                ]
                if experiment_id:
                    experiments.append(experiment_id)
                self._hide(conn, "experiment", experiments)
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()
        return {"deleted_runs": hidden_runs, "deleted_experiments": experiments}

    def delete_run(self, run_id: str) -> dict[str, Any]:
        return self.delete_runs([run_id])

    def delete_experiment(self, experiment_id: str) -> dict[str, Any]:
        """Hide an experiment and all its runs; every run must have ended."""
        self.get_experiment(experiment_id)  # must exist
        conn = self._db()
        try:
            ids = [
                r[0]
                for r in conn.execute(
                    f"SELECT id FROM runs WHERE experiment_id = ? AND id {GONE}", (experiment_id,)
                )
            ]
        finally:
            conn.close()
        return self.delete_runs(ids, experiment_id)

    # --- operator controls ---------------------------------------------------------

    def pause(self, run_id: str) -> dict[str, Any]:
        with self.lock:
            run = self._run_row(run_id)
            self._require_state(run, {"running"}, "pause")
            conn = self._db()
            try:
                self._transition(conn, run, "paused", "operator")
                for agent in self._agents(conn, run_id, LIVE_AGENT_STATES):
                    self.runner.pause(run_id, agent["agent_id"])
                    self._set_agent(conn, run_id, agent["agent_id"], state="paused")
            finally:
                conn.close()
        return self.get_run(run_id)

    def resume(self, run_id: str) -> dict[str, Any]:
        with self.lock:
            run = self._run_row(run_id)
            self._require_state(run, {"paused"}, "resume")
            conn = self._db()
            try:
                for agent in self._agents(conn, run_id, ("paused",)):
                    self.runner.unpause(run_id, agent["agent_id"])
                    self._set_agent(conn, run_id, agent["agent_id"], state="running")
                self._transition(conn, run, "running", "operator")
            finally:
                conn.close()
        return self.get_run(run_id)

    def stop(self, run_id: str, reason: str = "operator_stop", kill: bool = False):
        with self.lock:
            run = self._run_row(run_id)
            if run["state"] == "queued":
                conn = self._db()
                try:
                    self._transition(conn, run, "finished", "cancelled")
                finally:
                    conn.close()
                return self.get_run(run_id)
            self._require_state(run, {"starting", "running", "paused"}, "stop")
            self._stop_run(run, reason, kill=kill)
        return self.get_run(run_id)

    def kill_all(self) -> list[str]:
        """Emergency stop: kill every active run now."""
        killed = []
        with self.lock:
            conn = self._db()
            try:
                rows = conn.execute(
                    "SELECT * FROM runs WHERE state IN ('starting', 'running', 'paused')"
                ).fetchall()
            finally:
                conn.close()
            for run in rows:
                self._stop_run(run, "kill_switch", kill=True)
                killed.append(run["id"])
            if self.fleet is not None:  # and every cloud worker, now
                try:
                    for worker in self.fleet.list_workers():
                        if worker["state"] not in ("deleting", "destroyed"):
                            self.fleet.delete(worker["id"], "kill_switch")
                except Exception:
                    logger.exception("kill all: deleting the workers failed")
        return killed

    # --- the loop ------------------------------------------------------------------

    def tick(self) -> None:
        """One pass: watch running runs, end the ones that are done, start queued ones."""
        with self.lock:
            conn = self._db()
            try:
                active = conn.execute(
                    "SELECT * FROM runs WHERE state IN ('running', 'paused')"
                ).fetchall()
            finally:
                conn.close()
            for run in active:
                try:
                    self._check_run(run)
                except Exception:
                    logger.exception("checking run %s failed", run["id"])
            self._start_queued()
            self._start_evaluations()
            self._start_auto_analyses()
            self._release_workers()
        # Outside the lock: it reads files from the planners' containers (on workers).
        try:
            self._check_plans()
        except Exception:
            logger.exception("checking the planners' designs failed")

    def recover_on_start(self) -> list[str]:
        """After an admin restart nothing supervises old runs: end them all.

        Their containers are killed by the runner's orphan cleanup (call it after this).
        """
        ended = []
        with self.lock:
            conn = self._db()
            try:
                rows = conn.execute(
                    f"SELECT * FROM runs WHERE state IN {ACTIVE_RUN_STATES}"
                ).fetchall()
                for run in rows:
                    self._force_finish(conn, run, "admin_restarted")
                    ended.append(run["id"])
            finally:
                conn.close()
        return ended

    def start_loop(self) -> None:
        def loop():
            while not self._stop_loop.wait(TICK_SECONDS):
                try:
                    self.tick()
                except Exception:
                    logger.exception("manager tick failed")

        self._stop_loop.clear()
        self._thread = threading.Thread(target=loop, name="fishbowl-manager", daemon=True)
        self._thread.start()

    def stop_loop(self) -> None:
        self._stop_loop.set()
        if self._thread:
            self._thread.join(timeout=10)

    # --- internals -------------------------------------------------------------------

    def _providers_text(self) -> str:
        from lab.gateway.config import DEFAULT_PROVIDERS_PATH

        path = self.providers_path or os.environ.get("FISHBOWL_PROVIDERS") or DEFAULT_PROVIDERS_PATH
        try:
            text = Path(path).read_text(encoding="utf-8")
        except OSError:
            return ""
        from lab.gateway.config import extra_models

        extras = extra_models()
        if extras:  # models added in the UI: their prices are conditions of the run too
            text += "\n# Models added in the UI (/data/models.json):\n" + yaml.safe_dump(
                {"added_models": extras}, sort_keys=True
            )
        return text

    def _run_row(self, run_id: str):
        conn = self._db()
        try:
            row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        finally:
            conn.close()
        if row is None:
            raise ManagerError(f"no run {run_id}", 404)
        return row

    @staticmethod
    def _require_state(run, allowed: set[str], action: str) -> None:
        if run["state"] not in allowed:
            raise ManagerError(f"cannot {action} a run that is {run['state']}")

    def _transition(self, conn, run, new_state: str, reason: str, **fields) -> None:
        current = conn.execute("SELECT state FROM runs WHERE id = ?", (run["id"],)).fetchone()[0]
        if new_state not in TRANSITIONS[current]:
            raise ManagerError(f"run {run['id']}: {current} -> {new_state} is not allowed")
        sets = {"state": new_state, **fields}
        if new_state in ("finished", "failed"):
            sets.update(end_reason=reason, ended_at=utc_now())
        assignments = ", ".join(f"{k} = ?" for k in sets)
        conn.execute(f"UPDATE runs SET {assignments} WHERE id = ?", (*sets.values(), run["id"]))
        self._event(conn, run["experiment_id"], run["id"], "run.state_changed",
                    {"from": current, "to": new_state, "reason": reason})  # fmt: skip

    def _agents(self, conn, run_id: str, states=None):
        if states:
            marks = ", ".join("?" for _ in states)
            return conn.execute(
                f"SELECT * FROM run_agents WHERE run_id = ? AND state IN ({marks})",
                (run_id, *states),
            ).fetchall()
        return conn.execute("SELECT * FROM run_agents WHERE run_id = ?", (run_id,)).fetchall()

    @staticmethod
    def _set_agent(conn, run_id: str, agent_id: str, **fields) -> None:
        assignments = ", ".join(f"{k} = ?" for k in fields)
        conn.execute(
            f"UPDATE run_agents SET {assignments} WHERE run_id = ? AND agent_id = ?",
            (*fields.values(), run_id, agent_id),
        )

    def _live_agent_count(self) -> int:
        conn = self._db()
        try:
            return conn.execute(
                "SELECT COUNT(*) FROM run_agents a JOIN runs r ON r.id = a.run_id"
                " WHERE r.state IN ('starting', 'running', 'paused', 'stopping')"
                " AND a.state IN ('pending', 'running', 'paused')"
            ).fetchone()[0]
        finally:
            conn.close()

    def _start_queued(self) -> None:
        conn = self._db()
        try:
            queued = conn.execute(
                "SELECT * FROM runs WHERE state = 'queued' ORDER BY created_at"
            ).fetchall()
        finally:
            conn.close()
        for run in queued:  # first in, first out: a big run is never overtaken
            if self._waits_for_series(run):
                continue  # a sequential repetition waits for the one before it
            conn = self._db()
            try:
                needed = len(self._agents(conn, run["id"]))
            finally:
                conn.close()
            if self._run_worker(run) is not None and not self._worker_ready_for(run):
                continue  # its worker is not ready yet (or the run just failed for it)
            if self.max_agents and self._live_agent_count() + needed > self.max_agents:
                return
            self._start_run(run)

    # --- cloud workers (PLAN.md, stage 11) ------------------------------------------------

    def _run_worker(self, run) -> dict[str, Any] | None:
        """The worker a run needs ({size, hours}), or None to run here."""
        config = json.loads(run["snapshot"])["experiment"]["config"]
        if config.get("worker") is not None:
            return config["worker"]
        return None if self.local_agents else {}

    def _fail_queued(self, run, reason: str) -> None:
        conn = self._db()
        try:
            for agent in self._agents(conn, run["id"]):
                self._set_agent(conn, run["id"], agent["agent_id"], state="stopped")
            self._transition(conn, run, "failed", reason[:500])
        finally:
            conn.close()

    def _worker_ready_for(self, run) -> bool:
        """Get the run a worker and say whether it is ready; True: start the run now."""
        need = self._run_worker(run)
        if self.fleet is None:
            self._fail_queued(run, "needs a cloud worker, but the fleet service is not set up")
            return False
        from lab.fleet.service import FleetBusy, FleetError

        worker_id = run["worker_id"]
        if not worker_id:
            config = json.loads(run["snapshot"])["experiment"]["config"]
            # Long enough for the run, its evaluation and the preparation.
            hours = need.get("hours") or round(config["duration_s"] / 3600 + 0.75, 2)
            try:
                worker = self.fleet.request(run_id=run["id"], experiment_id=run["experiment_id"],
                                            size=need.get("size"), hours=hours)  # fmt: skip
            except FleetBusy as exc:  # a limit: wait for a worker to be free, and say so once
                if run["id"] not in self._waiting:
                    self._waiting.add(run["id"])
                    conn = self._db()
                    try:
                        self._event(conn, run["experiment_id"], run["id"], "run.waiting_for_worker",
                                    {"reason": str(exc)})  # fmt: skip
                    finally:
                        conn.close()
                return False
            except FleetError as exc:
                self._fail_queued(run, f"worker: {exc}")
                return False
            worker_id = worker["id"]
            conn = self._db()
            try:
                conn.execute("UPDATE runs SET worker_id = ? WHERE id = ?", (worker_id, run["id"]))
                self._event(conn, run["experiment_id"], run["id"], "run.worker_assigned",
                            {"worker_id": worker_id, "size": worker["size"],
                             "reused": worker["state"] == "busy"})  # fmt: skip
            finally:
                conn.close()
        try:
            worker = self.fleet.get(worker_id)
        except FleetError as exc:
            logger.warning("worker %s of %s: %s", worker_id, run["id"], exc)
            return False
        state = worker["state"]
        if state in ("requested", "booting"):
            return False
        if state == "preparing":
            self._prepare_worker(worker_id, run)
            return False
        if state in ("ready", "busy"):
            try:
                self.runner.attach(worker_id, worker["address"])
                self.runner.push(worker_id, self._run_images(run))
            except Exception as exc:  # the worker went away under us
                logger.exception("worker %s cannot be used", worker_id)
                self._fail_queued(run, f"worker {worker_id}: {exc}")
                return False
            self.runner.place(run["id"], worker_id)
            return True
        self._fail_queued(run, f"worker {worker_id} {state}: {worker['detail'] or ''}")
        return False

    @staticmethod
    def _run_images(run) -> list[str]:
        snapshot = json.loads(run["snapshot"])
        return list(dict.fromkeys(s["config"]["image"] for s in snapshot["specs"].values()))

    def _prepare_worker(self, worker_id: str, run) -> None:
        """Images, relay and escape checks on a booted worker, in the background (minutes)."""
        if worker_id in self._preparing:
            return
        self._preparing.add(worker_id)
        images = self._run_images(run)
        experiment_id, run_id = run["experiment_id"], run["id"]

        def work():
            started = time.time()
            try:
                worker = self.fleet.get(worker_id)
                while True:  # its Docker comes up some minutes after the machine does
                    try:
                        self.runner.attach(worker_id, worker["address"])
                        break
                    except Exception as exc:
                        self.runner.detach(worker_id)
                        if time.time() - started > WORKER_BOOT_WAIT_S:
                            raise RuntimeError(f"its Docker did not answer: {exc}") from exc
                        time.sleep(10)
                self.runner.prepare(worker_id, images, self.fleet.relay_files(worker_id))
                checks = self.runner.check(worker_id, images[0])
                failed = [f"{c.name}: {c.detail}" for c in checks if c.passed is False]
                summary = {"passed": sum(c.passed is True for c in checks),
                           "failed": failed, "skipped": sum(c.passed is None for c in checks),
                           "seconds": round(time.time() - started)}  # fmt: skip
                conn = self._db()
                try:
                    self._event(conn, experiment_id, run_id, "run.worker_checked",
                                {"worker_id": worker_id, **summary})  # fmt: skip
                finally:
                    conn.close()
                if failed:
                    self.fleet.mark_failed(
                        worker_id, "escape checks failed: " + "; ".join(failed[:5])
                    )
                else:
                    self.fleet.mark_ready(worker_id, summary)
            except Exception as exc:
                logger.exception("preparing worker %s failed", worker_id)
                try:
                    self.fleet.mark_failed(worker_id, f"prepare: {exc}"[:900])
                except Exception:
                    logger.exception("could not mark %s failed", worker_id)
            finally:
                self._preparing.discard(worker_id)

        threading.Thread(target=work, name=f"prepare-{worker_id}", daemon=True).start()

    def _ensure_worker_attached(self, run_id: str) -> None:
        """A run's worker after a restart (an evaluation, a report): connect again."""
        if self.fleet is None or not hasattr(self.runner, "attach"):
            return
        run = self._run_row(run_id)
        worker_id = run["worker_id"]
        if not worker_id or worker_id in getattr(self.runner, "hosts", {}):
            return
        worker = self.fleet.get(worker_id)
        if worker["state"] in ("ready", "busy", "idle") and worker["address"]:
            self.runner.attach(worker_id, worker["address"])

    def _start_auto_analyses(self) -> None:
        """Runs whose experiment asks for an analysis of each run (auto_analysis), once the
        run has ended and been evaluated, and that have none yet: queue one."""
        conn = self._db()
        try:
            rows = conn.execute(
                "SELECT id, snapshot FROM runs WHERE state IN ('finished', 'failed')"
                " AND json_extract(snapshot, '$.experiment.config.auto_analysis') IS NOT NULL"
                " AND id NOT IN (SELECT run_id FROM events WHERE type = 'run.auto_analysis')"
            ).fetchall()
        finally:
            conn.close()
        for row in rows:
            if row["id"] in self._evaluating or self._awaits_evaluation(row["id"]):
                continue
            snapshot = json.loads(row["snapshot"])
            config = snapshot["experiment"]["config"]
            want = config["auto_analysis"]
            first_spec = snapshot["specs"][config["agents"][0]["spec_id"]]["config"]
            info: dict[str, Any] = {}
            try:
                analysis_run = self.create_analysis(
                    row["id"], question=want.get("question"),
                    model=want.get("model") or first_spec.get("model"),
                    budget_usd=want.get("budget_usd"),
                    duration_s=int(want["minutes"] * 60) if want.get("minutes") else None,
                    worker=config.get("worker"),
                )  # fmt: skip
                info = {"analysis_run": analysis_run["id"]}
            except ManagerError as exc:
                info = {"error": str(exc)}
            except Exception as exc:
                logger.exception("automatic analysis of %s failed", row["id"])
                info = {"error": f"{type(exc).__name__}: {exc}"[:500]}
            conn = self._db()
            try:  # recorded either way: one attempt per run, its outcome in the record
                self._event(
                    conn, snapshot["experiment"]["id"], row["id"], "run.auto_analysis", info
                )
            finally:
                conn.close()

    def _release_workers(self) -> None:
        """A worker goes back to the fleet once its run is over and evaluated."""
        if self.fleet is None:
            return
        conn = self._db()
        try:
            rows = conn.execute(
                "SELECT id, worker_id FROM runs WHERE worker_id IS NOT NULL"
                " AND state IN ('finished', 'failed')"
            ).fetchall()
        finally:
            conn.close()
        for row in rows:
            run_id, worker_id = row["id"], row["worker_id"]
            if run_id in self._released or run_id in self._evaluating:
                continue
            if self._awaits_evaluation(run_id):
                continue
            try:
                worker = self.fleet.get(worker_id)
                if worker["run_id"] == run_id and worker["state"] not in ("idle", "deleting",
                                                                          "destroyed"):  # fmt: skip
                    self.fleet.release(worker_id)
                    if hasattr(self.runner, "detach"):
                        self.runner.detach(worker_id)
            except Exception:
                logger.exception("releasing worker %s of %s failed", worker_id, run_id)
                continue
            self._released.add(run_id)

    def _run_worker_info(self, row) -> dict[str, Any] | None:
        worker_id = row["worker_id"]
        if not worker_id:
            return None
        conn = self._db()
        try:
            return self._worker_info(conn, worker_id)
        finally:
            conn.close()

    def _worker_info(self, conn, worker_id: str | None) -> dict[str, Any] | None:
        if not worker_id:
            return None
        row = conn.execute("SELECT * FROM workers WHERE id = ?", (worker_id,)).fetchone()
        if row is None:
            return {"id": worker_id}
        start = _parse_ts(row["created_at"]).timestamp()
        end = _parse_ts(row["destroyed_at"]).timestamp() if row["destroyed_at"] else self.clock()
        cost = round(max(0.0, end - start) / 3600 * row["price_hourly"], 4)
        keys = ("size", "region", "state", "price_hourly")
        return {"id": worker_id, **{k: row[k] for k in keys}, "cost_usd": cost}

    def _waits_for_series(self, run) -> bool:
        series = json.loads(run["snapshot"]).get("series")
        if not series or series["index"] == 0:
            return False
        if series.get("mode") not in ("sequential", "generations"):
            return False
        if series.get("mode") == "generations" and self._awaits_evaluation(series["parent"]):
            return True  # selection needs the parent's scores
        conn = self._db()
        try:
            rows = conn.execute(
                "SELECT state, snapshot FROM runs WHERE experiment_id = ? AND state NOT IN"
                " ('finished', 'failed')",
                (run["experiment_id"],),
            ).fetchall()
        finally:
            conn.close()
        for row in rows:
            other = json.loads(row["snapshot"]).get("series") or {}
            if other.get("id") == series["id"] and other["index"] < series["index"]:
                return True
        return False

    def _awaits_evaluation(self, run_id: str | None) -> bool:
        """A finished run whose experiment has an evaluation that is not done yet."""
        if not run_id:
            return False
        run = self._run_row(run_id)
        if run["state"] != "finished":
            return run["state"] != "failed"
        if not json.loads(run["snapshot"])["experiment"]["config"].get("evaluation"):
            return False
        conn = self._db()
        try:
            return not any(t == "eval.done" for t, _ in self._eval_events(conn, run_id))
        finally:
            conn.close()

    @staticmethod
    def _workspaces(conn, run_id: str) -> dict[str, Path]:
        """Each agent's collected workspace (a tar file) of a run."""
        out = {}
        for r in conn.execute(
            "SELECT agent_id, payload FROM events WHERE run_id = ?"
            " AND type = 'agent.container_exited' ORDER BY id",
            (run_id,),
        ):
            payload = json.loads(r["payload"])
            found = (payload.get("artifacts") or {}).get("workspace") or payload.get("artifact")
            if isinstance(found, dict) and found.get("path"):
                out[r["agent_id"]] = Path(found["path"])
        return out

    def _inheritance(self, conn, run, snapshot) -> dict[str, Any] | None:
        """For a generation after the first: which workspace each agent starts from, and
        the parent's shared files copied into this run. Recorded as run.inherited."""
        series = snapshot.get("series") or {}
        parent = series.get("parent")
        if series.get("mode") != "generations" or not parent:
            return None
        workspaces = self._workspaces(conn, parent)
        agents = [a["agent_id"] for a in snapshot["experiment"]["config"]["agents"]]
        source = {a: a for a in agents}
        best = None
        if series.get("inherit") == "best":
            scores = {p["agent_id"]: p.get("score", 0) for t, p in self._eval_events(conn, parent)
                      if t == "eval.result"}  # fmt: skip
            ranked = sorted((a for a in scores if a in workspaces), key=lambda a: -scores[a])
            if ranked:
                best = ranked[0]
                source = {a: best for a in agents}
        inputs = {a: str(workspaces[s]) for a, s in source.items()
                  if s in workspaces and workspaces[s].is_file()}  # fmt: skip
        copied = 0
        for r in conn.execute(
            "SELECT f.space, f.path, f.content, f.size, f.sha256, f.agent_id FROM shared_files f"
            " JOIN (SELECT space, path, MAX(version) AS v FROM shared_files WHERE run_id = ?"
            " GROUP BY space, path) m ON f.space = m.space AND f.path = m.path"
            " AND f.version = m.v WHERE f.run_id = ? AND f.deleted = 0",
            (parent, parent),
        ).fetchall():
            conn.execute(
                "INSERT INTO shared_files (run_id, space, path, version, content, size, sha256,"
                " deleted, agent_id, created_at) VALUES (?, ?, ?, 1, ?, ?, ?, 0, ?, ?)",
                (
                    run["id"],
                    r["space"],
                    r["path"],
                    r["content"],
                    r["size"],
                    r["sha256"],
                    r["agent_id"],
                    utc_now(),
                ),  # fmt: skip
            )
            copied += 1
        self._event(conn, run["experiment_id"], run["id"], "run.inherited",
                    {"from": parent, "generation": series["index"] + 1,
                     "inherit": series.get("inherit"), "selected": best,
                     "workspaces": {a: source[a] for a in inputs},
                     "shared_files": copied})  # fmt: skip
        return {"inputs": inputs}

    def _start_run(self, run) -> None:
        snapshot = json.loads(run["snapshot"])
        config = snapshot["experiment"]["config"]
        conn = self._db()
        started = []
        try:
            self._transition(conn, run, "starting", "capacity_available")
            allocate_run_budget(
                conn,
                experiment_id=run["experiment_id"],
                run_id=run["id"],
                budget_usd=config["budget_usd"],
            )
            world = config.get("world") or {}
            everyone = [a["agent_id"] for a in config["agents"]]
            for pool in world.get("pools", []):
                allocate_pool(
                    conn,
                    experiment_id=run["experiment_id"],
                    run_id=run["id"],
                    pool=pool["name"],
                    # A pool of calls only: its money is bounded by the run's budget.
                    budget_usd=pool.get("budget_usd", config["budget_usd"]),
                    members=everyone if pool["members"] == ["*"] else pool["members"],
                    max_calls=pool.get("calls"),
                )
            later = joining_agents(world)
            # The run's clock starts here, and every agent is told the same end: those
            # starting now, and those joining later (from started_ms below). started_ms
            # used to be taken after the containers had started, so a late joiner's end
            # was a few seconds later than everyone else's, and a crowd took the odd value
            # as proof that its task was forged (rumour against truth 4, Nov 22).
            clock_start = self.clock()
            ends_at = int(clock_start) + config["duration_s"]
            self._inherited = getattr(self, "_inherited", {})
            self._inherited[run["id"]] = self._inheritance(conn, run, snapshot)
            # The database work is done one agent at a time; the containers, which is
            # most of the time (about half a second each), are started several at once.
            # (100 agents one by one held the manager's lock for about a minute.)
            prepared = [
                (agent["agent_id"], self._prepare_agent(conn, run, snapshot, agent, ends_at))
                for agent in config["agents"]
                if agent["agent_id"] not in later  # those start by their agent_join event
            ]
            failure: Exception | None = None
            with ThreadPoolExecutor(max_workers=START_PARALLELISM) as pool:
                futures = [(a, pool.submit(self.runner.start, spec)) for a, spec in prepared]
                for agent_id, future in futures:
                    try:
                        future.result()
                        started.append(agent_id)
                    except Exception as exc:  # let the others finish, then fail the run
                        failure = failure or exc
            if failure is not None:
                raise failure
            for agent_id in started:
                self._set_agent(conn, run["id"], agent_id, state="running")
            self._transition(
                conn,
                run,
                "running",
                "started",
                started_at=utc_now(),
                started_ms=int(clock_start * 1000),
            )
        except Exception as exc:
            logger.exception("starting run %s failed", run["id"])
            for agent_id in started:
                try:
                    self.runner.kill(run["id"], agent_id, reason="start_failed")
                except Exception:
                    logger.exception("cleanup of %s/%s failed", run["id"], agent_id)
            for agent in config["agents"]:
                revoke_credential(conn, run_id=run["id"], agent_id=agent["agent_id"])
                self._set_agent(conn, run["id"], agent["agent_id"], state="stopped")
            self._transition(conn, run, "failed", f"start_error: {exc}"[:500])
        finally:
            conn.close()

    def _start_agent(self, conn, run, snapshot, agent, ends_at: int) -> None:
        spec = self._prepare_agent(conn, run, snapshot, agent, ends_at)
        self.runner.start(spec)
        self._set_agent(conn, run["id"], agent["agent_id"], state="running")

    def _prepare_agent(self, conn, run, snapshot, agent, ends_at: int) -> AgentSpec:
        """The agent's credential and everything its container is started with."""
        config = snapshot["experiment"]["config"]
        spec = snapshot["specs"][agent["spec_id"]]["config"]
        token = issue_credential(
            conn,
            run_id=run["id"],
            agent_id=agent["agent_id"],
            budget_usd=spec["budget_usd"],
            allowed_models=[spec["model"]],
            max_output_tokens=spec["max_tokens"],
            rate_per_min=spec["rate_per_min"],
            max_calls=spec.get("max_calls"),
        )
        task = {k: spec[k] for k in TASK_FIELDS if spec.get(k) not in (None, "")}
        brief = (config.get("world") or {}).get("brief")
        share = (snapshot.get("split_tasks") or {}).get(agent["agent_id"])
        goal = share["goal"] if share else spec.get("goal")  # a split task replaces the goal
        if share:
            task["goal"] = goal
            self._event(conn, run["experiment_id"], run["id"], "agent.task_share",
                        {"suite": config["evaluation"]["suite"], "facts": share["facts"]},
                        agent["agent_id"])  # fmt: skip
        if brief:  # the world's description comes first; the agent's own goal, if any, after
            task["goal"] = brief + (f"\n\n{goal}" if goal else "")
        # The session's end, for agents that are told their time left. Wall clock, like
        # the run's own limit (pauses count).
        task["ends_at"] = ends_at
        if snapshot.get("seed") is not None:
            task["seed"] = snapshot["seed"]  # for any randomness of the agent's own
        inputs: tuple[tuple[str, str], ...] = ()
        if config.get("analysis"):  # the studied run(s)' export, unpacked at /workspace
            inputs = (("/", config["analysis"]["input"]),)
        if config.get("planning"):  # the planner's brief, unpacked at /workspace/brief
            inputs = (("/", config["planning"]["input"]),)
        inherited = getattr(self, "_inherited", {}).get(run["id"])
        if inherited is not None:  # a later generation: start from what was left
            task["goal"] = f"{task.get('goal', '')}\n\n{INHERIT_NOTE}".strip()
            if agent["agent_id"] in inherited["inputs"]:
                # The tar holds "workspace/...": unpacked at / it fills /workspace.
                inputs = (("/", inherited["inputs"][agent["agent_id"]]),)
        return AgentSpec(
            experiment_id=run["experiment_id"],
            run_id=run["id"],
            agent_id=agent["agent_id"],
            image=spec["image"],
            token=token,
            task=task,
            limits=Limits(**spec["limits"]),
            command=spec.get("command"),
            inputs=inputs,
        )

    # --- analysis agents -----------------------------------------------------------------

    def _analysis_settings(self, model, budget_usd, duration_s, agents=0):
        """`agents`: how many agents the studied runs had in all (sets the default budget)."""
        from lab.admin import analysis
        from lab.gateway.config import load_providers

        model = model or analysis.DEFAULTS["model"]
        if model not in load_providers().models:
            raise ManagerError(f"unknown model {model!r}", 422)
        budget_usd = analysis.default_budget(agents) if budget_usd is None else budget_usd
        duration_s = analysis.DEFAULTS["duration_s"] if duration_s is None else duration_s
        if not 0 < budget_usd <= 5 or not 60 <= duration_s <= 7200:
            raise ManagerError("budget_usd must be in (0, 5] and duration_s 60-7200", 422)
        return model, budget_usd, duration_s

    def _start_analysis(self, name, runs, readme, readme_at, goal, model, budget_usd,
                        duration_s, info, worker=None) -> dict[str, Any]:  # fmt: skip
        """Build the analysis agent's input from these (run, folder) pairs and queue its
        run: its own experiment, spec and budget."""
        from lab.admin import analysis

        artifacts_root = Path(os.environ.get("FISHBOWL_ARTIFACTS", "/data/artifacts")).resolve()
        path = artifacts_root / "analysis-inputs" / f"{_new_id('input')}.tar"
        try:
            size = analysis.build_input(
                path, [(r, self.snapshot(r["id"]), f) for r, f in runs], artifacts_root,
                readme, readme_at,
            )  # fmt: skip
        except ValueError as exc:
            raise ManagerError(str(exc), 422) from exc
        spec = self.create_spec(analysis.ANALYST_ID, {
            "goal": goal, "model": model, "budget_usd": budget_usd,
            "max_tokens": 8192, "max_steps": 200, "rate_per_min": 30,
            "show_time_left": True, "show_budget_left": True, "allow_finish": True,
        })  # fmt: skip
        experiment = self.create_experiment(
            name,
            [{"agent_id": analysis.ANALYST_ID, "spec_id": spec["id"]}],
            duration_s,
            budget_usd,
            analysis={**info, "input": str(path), "input_bytes": size},
            worker=worker,
        )
        return self.create_run(experiment["id"])

    def create_analysis(
        self,
        run_id: str,
        question: str | None = None,
        model: str | None = None,
        budget_usd: float | None = None,
        duration_s: int | None = None,
        worker: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Queue an analysis agent for an ended run: a run of its own, with one agent
        that gets a copy of the run's export and writes a report (lab.admin.analysis).
        `worker`: the machine for it (an automatic analysis takes the studied run's)."""
        from lab.admin import analysis

        source = self.get_run(run_id)
        if source["state"] not in ("finished", "failed"):
            raise ManagerError("a run can be analysed once it has ended", 409)
        if source.get("analysis_of") or source.get("analysis_of_experiment"):
            raise ManagerError("this run is itself an analysis", 422)
        if run_id in self._evaluating or self._awaits_evaluation(run_id):
            # Its input is a copy of the run made now: it would miss the scores (an analysis
            # of the 50-agent run, started a few seconds early, saw 37 of 50 results).
            raise ManagerError(
                "the run is still being evaluated: analyse it once that is done", 409
            )
        agents = len(self.snapshot(run_id)["experiment"]["config"]["agents"])
        model, budget_usd, duration_s = self._analysis_settings(
            model, budget_usd, duration_s, agents
        )
        question = (question or "").strip()[:2000] or None
        return self._start_analysis(
            f"analysis of {source['experiment_name']} ({run_id})",
            [(source, analysis.INPUT_FOLDER)], analysis.README, analysis.INPUT_FOLDER,
            analysis.goal(question), model, budget_usd, duration_s,
            {"of": run_id, "question": question}, worker=worker,
        )  # fmt: skip

    def create_experiment_analysis(
        self,
        experiment_id: str,
        question: str | None = None,
        model: str | None = None,
        budget_usd: float | None = None,
        duration_s: int | None = None,
    ) -> dict[str, Any]:
        """Queue an analysis agent for a whole experiment: it gets the export of every ended
        run of it (one folder per run) and studies them together."""
        from lab.admin import analysis

        experiment = self.get_experiment(experiment_id)
        if experiment["config"].get("analysis"):
            raise ManagerError("this experiment is itself an analysis", 422)
        runs = [
            r
            for r in self.list_runs()
            if r["experiment_id"] == experiment_id and r["state"] in ("finished", "failed")
        ]
        if not runs:
            raise ManagerError("none of this experiment's runs has ended yet", 409)
        agents = sum(len(self.snapshot(r["id"])["experiment"]["config"]["agents"]) for r in runs)
        model, budget_usd, duration_s = self._analysis_settings(
            model, budget_usd, duration_s, agents
        )
        question = (question or "").strip()[:2000] or None
        return self._start_analysis(
            f"analysis of {experiment['name']} (all {len(runs)} runs)",
            [(r, f"{analysis.EXPERIMENT_FOLDER}/{r['id']}") for r in runs],
            analysis.README_EXPERIMENT, analysis.EXPERIMENT_FOLDER,
            analysis.goal(question, experiment=True), model, budget_usd, duration_s,
            {"of_experiment": experiment_id, "question": question,
             "runs": [r["id"] for r in runs]},
        )  # fmt: skip

    # --- the planner -------------------------------------------------------------------

    def create_plan(
        self,
        request: str | None = None,
        reports: list[str] | None = None,
        model: str | None = None,
        budget_usd: float | None = None,
        duration_s: int | None = None,
        revise_of: str | None = None,
        feedback: str | None = None,
    ) -> dict[str, Any]:
        """Queue a planner (lab.admin.planner): a run of its own whose one agent turns the
        researcher's request into a design (YAML). It never creates or starts anything:
        the researcher opens its design in New run. `reports`: analysis runs whose
        report.md it gets. `revise_of`: an ended planner run whose design it revises, with
        `feedback`."""
        from lab.admin import planner

        request = (request or "").strip()
        previous = None
        if revise_of:
            before = self.plan_result(revise_of)
            if before["live"]:
                raise ManagerError(
                    "that planner is still working: revise it once it has ended", 409
                )
            previous = {
                "design": before["design"], "check": before["check"], "notes": before["notes"],
                "feedback": (feedback or "").strip() or None,
            }  # fmt: skip
            request = request or before["request"]
            if reports is None:
                reports = before["reports"]
        if not request:
            raise ManagerError("say what the experiment should be (the request is empty)", 422)
        if len(request) > planner.MAX_REQUEST_CHARS:
            raise ManagerError(f"the request is over {planner.MAX_REQUEST_CHARS} characters", 422)
        reports = list(dict.fromkeys(reports or []))
        if len(reports) > planner.MAX_REPORTS:
            raise ManagerError(f"at most {planner.MAX_REPORTS} reports", 422)
        texts = []
        for report_run in reports:
            got = self.analysis_report(report_run)  # 404 for a run that is not an analysis
            if got["live"] or not got["report"]:
                raise ManagerError(f"{report_run} has no finished report", 422)
            texts.append((report_run, got["report"]))
        model, budget_usd, duration_s = self._analysis_settings(
            model,
            planner.DEFAULTS["budget_usd"] if budget_usd is None else budget_usd,
            planner.DEFAULTS["duration_s"] if duration_s is None else duration_s,
        )
        artifacts_root = Path(os.environ.get("FISHBOWL_ARTIFACTS", "/data/artifacts")).resolve()
        path = artifacts_root / "plan-inputs" / f"{_new_id('input')}.tar"
        size = planner.build_input(path, request, reports=texts, previous=previous)
        spec = self.create_spec(planner.PLANNER_ID, {
            "goal": planner.GOAL, "model": model, "budget_usd": budget_usd,
            "max_tokens": 8192, "max_steps": 150, "rate_per_min": 20,
            "show_time_left": True, "show_budget_left": True, "allow_finish": True,
        })  # fmt: skip
        title = request.splitlines()[0][:60].strip() or "experiment"
        experiment = self.create_experiment(
            f"plan: {title}" + (" (revised)" if revise_of else ""),
            [{"agent_id": planner.PLANNER_ID, "spec_id": spec["id"]}],
            duration_s,
            budget_usd,
            planning={
                "request": request,
                "reports": reports,
                "revise_of": revise_of,
                "feedback": (previous or {}).get("feedback"),
                "input": str(path),
                "input_bytes": size,
            },  # fmt: skip
        )
        return self.create_run(experiment["id"])

    def plan_result(self, run_id: str) -> dict[str, Any]:
        """A planner run's design.yaml and notes.md as they are now (read from its
        container while it works, from its collected workspace once it has ended), with
        the lab's check of the design."""
        from lab.admin import planner

        run = self.get_run(run_id)
        config = self.get_experiment(run["experiment_id"])["config"].get("planning")
        if not config:
            raise ManagerError("this run is not a planner", 404)
        over = run["state"] in ("finished", "failed")
        files: dict[str, str | None] = {}
        if over:
            conn = self._db()
            try:
                workspace = self._workspaces(conn, run_id).get(planner.PLANNER_ID)
            finally:
                conn.close()
            for name in (planner.DESIGN_FILE, planner.NOTES_FILE):
                files[name] = planner.read_from_workspace(workspace, name)
        else:
            for name in (planner.DESIGN_FILE, planner.NOTES_FILE):
                try:
                    data = self.runner.read_file(run_id, planner.PLANNER_ID, f"/workspace/{name}")
                except Exception:  # a container that is just starting or stopping
                    data = None
                files[name] = planner.from_tar_bytes(data, name)
        design = files[planner.DESIGN_FILE]
        return {
            "run_id": run_id, "state": run["state"], "end_reason": run["end_reason"],
            "live": not over, "request": config["request"], "reports": config.get("reports") or [],
            "revise_of": config.get("revise_of"), "feedback": config.get("feedback"),
            "design": design, "notes": files[planner.NOTES_FILE], "check": planner.check(design),
        }  # fmt: skip

    def _check_plans(self) -> None:
        """While a planner works, check its design.yaml whenever it changes and send it
        the result as a message from "system" (recorded as plan.checked)."""
        from lab.admin import planner

        conn = self._db()
        try:
            rows = conn.execute(
                "SELECT id, experiment_id FROM runs WHERE state = 'running'"
                " AND json_extract(snapshot, '$.experiment.config.planning') IS NOT NULL"
            ).fetchall()
        finally:
            conn.close()
        running = {r["id"] for r in rows}
        for gone in set(self._plan_seen) - running:
            del self._plan_seen[gone]
        now = time.time()
        for row in rows:
            seen, at = self._plan_seen.get(row["id"], (None, 0.0))
            if now - at < planner.CHECK_EVERY_S:
                continue
            self._plan_seen[row["id"]] = (seen, now)
            try:
                data = self.runner.read_file(
                    row["id"], planner.PLANNER_ID, f"/workspace/{planner.DESIGN_FILE}"
                )
            except Exception:
                continue
            text = planner.from_tar_bytes(data, planner.DESIGN_FILE)
            digest = planner.digest(text)
            if text is None or digest == seen:
                continue
            self._plan_seen[row["id"]] = (digest, now)
            result = planner.check(text)
            message = planner.check_message(result)
            conn = self._db()
            try:
                cur = conn.execute(
                    "INSERT INTO messages (run_id, sender, channel, recipient, text, created_at)"
                    " VALUES (?, 'system', NULL, ?, ?, ?)",
                    (row["id"], planner.PLANNER_ID, message, utc_now()),
                )
                self._event(conn, row["experiment_id"], row["id"], "message.sent",
                            {"message_ids": [cur.lastrowid], "from": "system",
                             "to": [planner.PLANNER_ID], "text": message})  # fmt: skip
                self._event(conn, row["experiment_id"], row["id"], "plan.checked",
                            {"ok": result["ok"], "errors": result["errors"][:40],
                             "sha256": digest})  # fmt: skip
            finally:
                conn.close()

    def list_analyses(self, run_id: str) -> list[dict[str, Any]]:
        """The analyses of a run, newest first: state, cost, the report (once the agent's
        workspace is collected) and the lab's check of its citations."""
        self.get_run(run_id)  # must exist
        return self._analyses("of", run_id, [run_id])

    def list_experiment_analyses(self, experiment_id: str) -> list[dict[str, Any]]:
        """The analyses of a whole experiment; their citations may name events of any of
        the experiment's runs."""
        self.get_experiment(experiment_id)  # must exist
        scope = [r["id"] for r in self.list_runs() if r["experiment_id"] == experiment_id]
        return self._analyses("of_experiment", experiment_id, scope)

    def _check_report_citations(self, conn, report: str, scope: list[str]) -> dict[str, Any]:
        """Which events a report cites exist in the runs it studied (checked by the lab)."""
        from lab.admin import analysis

        cited = analysis.check_citations(report, set())["cited"]
        known: dict[int, str] = {}
        for i in range(0, len(cited), 500):
            chunk = cited[i : i + 500]
            known |= {r[0]: r[1] for r in conn.execute(
                f"SELECT id, run_id FROM events WHERE id IN ({','.join('?' * len(chunk))})"
                f" AND run_id IN ({','.join('?' * len(scope)) or 'NULL'})",
                (*chunk, *scope))}  # fmt: skip
        return analysis.check_citations(report, known)

    def analysis_report(self, run_id: str) -> dict[str, Any]:
        """The report of an analysis run, for its own page: read from the running agent's
        container while it works (it writes report.md early and improves it), from its
        collected workspace once it has ended; with the check of what it cites."""
        from lab.admin import analysis

        run = self.get_run(run_id)
        config = self.get_experiment(run["experiment_id"])["config"].get("analysis")
        if not config:
            raise ManagerError("this run is not an analysis", 404)
        scope = [config["of"]] if config.get("of") else list(config.get("runs") or [])
        over = run["state"] in ("finished", "failed")
        conn = self._db()
        try:
            if over:
                report = analysis.read_report(
                    self._workspaces(conn, run_id).get(analysis.ANALYST_ID)
                )
            else:
                try:
                    data = self.runner.read_file(
                        run_id, analysis.ANALYST_ID, "/workspace/report.md"
                    )
                except Exception:  # a container that is just starting or stopping
                    data = None
                report = analysis.report_from_tar_bytes(data)
            citations = (
                self._check_report_citations(conn, report, scope) if report is not None else None
            )
        finally:
            conn.close()
        return {
            "run_id": run_id, "state": run["state"], "end_reason": run["end_reason"],
            "live": not over, "report": report, "citations": citations,
            "of": config.get("of"), "of_experiment": config.get("of_experiment"),
            "question": config.get("question"),
        }  # fmt: skip

    def _analyses(self, key: str, value: str, scope: list[str]) -> list[dict[str, Any]]:
        from lab.admin import analysis

        conn = self._db()
        try:
            rows = conn.execute(
                "SELECT r.id, e.config FROM runs r JOIN experiments e ON e.id = r.experiment_id"
                f" WHERE json_extract(e.config, '$.analysis.{key}') = ?"
                f" AND r.id {GONE} ORDER BY r.created_at DESC",
                (value,),
            ).fetchall()
            out = []
            for row in rows:
                config = json.loads(row["config"])
                run = self.get_run(row["id"])
                report = analysis.read_report(
                    self._workspaces(conn, row["id"]).get(analysis.ANALYST_ID)
                )
                citations = (
                    self._check_report_citations(conn, report, scope)
                    if report is not None
                    else None
                )
                specs = json.loads(self._run_row(row["id"])["snapshot"])["specs"]
                spec = next(iter(specs.values()))
                out.append({
                    "run_id": row["id"], "state": run["state"], "end_reason": run["end_reason"],
                    "created_at": run["created_at"], "ended_at": run["ended_at"],
                    "question": config["analysis"].get("question"),
                    "model": spec["config"]["model"],
                    "budget": run["budget"], "report": report, "citations": citations,
                })  # fmt: skip
        finally:
            conn.close()
        return out

    # --- evaluation (stage 10) ---------------------------------------------------------

    @staticmethod
    def _check_evaluation(evaluation: dict[str, Any]) -> dict[str, Any]:
        from lab.eval.suites import load_suites

        if not isinstance(evaluation, dict) or set(evaluation) - {"suite", "aggregate", "split"}:
            raise ManagerError("evaluation is {suite, aggregate, split}", 422)
        suites = load_suites()
        if evaluation.get("suite") not in suites:
            raise ManagerError(f"unknown evaluation suite; one of {sorted(suites)}", 422)
        aggregate = evaluation.get("aggregate", "any")
        if aggregate not in ("any", "all", "mean"):
            raise ManagerError(
                "aggregate is any (one agent passing is a success), all or mean", 422
            )
        out = {"suite": evaluation["suite"], "aggregate": aggregate}
        split = evaluation.get("split", False)
        if not isinstance(split, bool):
            raise ManagerError("evaluation.split is true or false", 422)
        if split:
            if not suites[evaluation["suite"]].facts:
                raise ManagerError(
                    f"suite {evaluation['suite']!r} has no facts to split between agents", 422
                )
            out["split"] = True  # each agent's goal: the suite's intro and its share of facts
        return out

    def _eval_events(self, conn, run_id: str) -> list[tuple[str, dict]]:
        return [
            (r[0], json.loads(r[1]))
            for r in conn.execute(
                "SELECT type, payload FROM events WHERE run_id = ? AND type LIKE 'eval.%'"
                " ORDER BY id",
                (run_id,),
            )
        ]

    def _evaluation_status(self, run_id: str, snapshot: dict) -> dict[str, Any] | None:
        evaluation = snapshot["experiment"]["config"].get("evaluation")
        if not evaluation:
            return None
        conn = self._db()
        try:
            events = self._eval_events(conn, run_id)
        finally:
            conn.close()
        done = next((p for t, p in reversed(events) if t == "eval.done"), None)
        results = {p["agent_id"]: p for t, p in events if t == "eval.result"}
        out = {"suite": evaluation["suite"], "aggregate": evaluation["aggregate"],
               "split": bool(evaluation.get("split")),
               "status": "done" if done else "running" if events else "pending",
               "agents": {a: {k: r.get(k) for k in ("passed", "total", "score", "success")}
                          for a, r in results.items()}}  # fmt: skip
        if done:
            out.update(score=done["score"], success=done["success"])
        return out

    def evaluate_run(self, run_id: str) -> dict[str, Any]:
        """(Re)run the evaluation of a finished run now; returns its status when done."""
        run = self._run_row(run_id)
        if run["state"] != "finished":
            raise ManagerError("only a finished run can be evaluated", 409)
        snapshot = json.loads(run["snapshot"])
        if not snapshot["experiment"]["config"].get("evaluation"):
            raise ManagerError("this experiment has no evaluation", 409)
        self._compact_cache.pop(run_id, None)  # its evaluation changes
        self._evaluate(run_id)
        return self._evaluation_status(run_id, snapshot)

    def _start_evaluations(self) -> None:
        """Finished runs whose experiment has an evaluation and that have no result yet
        (including ones interrupted by a restart) are evaluated, one thread each."""
        conn = self._db()
        try:
            rows = conn.execute(
                "SELECT id, snapshot FROM runs WHERE state = 'finished'"
                " AND json_extract(snapshot, '$.experiment.config.evaluation') IS NOT NULL"
                " AND id NOT IN (SELECT run_id FROM events WHERE type = 'eval.done'"
                " AND run_id IS NOT NULL)"
            ).fetchall()
        finally:
            conn.close()
        for row in rows:
            if not self._claim_evaluation(row["id"]):
                continue
            if self.background_eval:
                threading.Thread(target=self._evaluate, args=(row["id"],), daemon=True,
                                 name=f"eval-{row['id']}").start()  # fmt: skip
            else:
                self._evaluate(row["id"])

    def _claim_evaluation(self, run_id: str) -> bool:
        """Mark a run as being evaluated, unless it is, or its evaluation has just been
        done. The list of runs to evaluate is read before this, and an evaluation thread
        records eval.done and then lets go of the run: between the two, a run could look
        unclaimed and not done, and was evaluated twice (2 of 9 rumour runs, Nov 22)."""
        if run_id in self._evaluating:
            return False
        self._evaluating.add(run_id)
        conn = self._db()
        try:
            done = conn.execute(
                "SELECT 1 FROM events WHERE run_id = ? AND type = 'eval.done' LIMIT 1", (run_id,)
            ).fetchone()
        finally:
            conn.close()
        if done:
            self._evaluating.discard(run_id)
            return False
        return True

    def _evaluate(self, run_id: str) -> None:
        from lab.eval.suites import load_suites

        try:
            self._ensure_worker_attached(run_id)
            run = self._run_row(run_id)
            snapshot = json.loads(run["snapshot"])
            config = snapshot["experiment"]["config"]
            evaluation = config["evaluation"]
            suite = load_suites()[evaluation["suite"]]
            conn = self._db()
            try:
                self._event(conn, run["experiment_id"], run_id, "eval.started",
                            {"suite": suite.name})  # fmt: skip
                workspaces = {}
                for r in conn.execute(
                    "SELECT agent_id, payload FROM events WHERE run_id = ?"
                    " AND type = 'agent.container_exited' ORDER BY id",
                    (run_id,),
                ):
                    payload = json.loads(r["payload"])
                    found = (payload.get("artifacts") or {}).get("workspace") or payload.get(
                        "artifact"
                    )
                    if isinstance(found, dict) and found.get("path"):
                        workspaces[r["agent_id"]] = Path(found["path"])
                shared = {}
                for r in conn.execute(
                    "SELECT f.space, f.path, f.content, f.deleted FROM shared_files f JOIN"
                    " (SELECT space, path, MAX(version) AS v FROM shared_files WHERE run_id = ?"
                    " GROUP BY space, path) m ON f.space = m.space AND f.path = m.path"
                    " AND f.version = m.v WHERE f.run_id = ?",
                    (run_id, run_id),
                ):
                    if not r["deleted"]:
                        shared[f"{r['space']}/{r['path']}"] = bytes(r["content"])
                everyone = [a["agent_id"] for a in config["agents"]]
                spaces = (config.get("world") or {}).get("spaces") or []
                scores = []
                for agent in config["agents"]:
                    agent_id = agent["agent_id"]
                    image = snapshot["specs"][agent["spec_id"]]["config"]["image"]
                    # Only the spaces this agent belongs to count for it, as its task says
                    # ("a file there counts for everyone in it"). Every agent used to get
                    # every space of the run, and the suites take the first copy that
                    # imports in name order: in a ring with one space per neighbourhood,
                    # 30 of 50 agents were scored on hood-0's file.
                    mine = _spaces_of(spaces, agent_id, everyone)
                    own_shared = {k: v for k, v in shared.items() if k.split("/", 1)[0] in mine}
                    try:
                        result = self.runner.evaluate(
                            run_id, agent_id, image=image, suite=suite,
                            workspace_tar=workspaces.get(agent_id), shared=own_shared,
                        )  # fmt: skip
                    except Exception as exc:
                        logger.exception("evaluating %s/%s failed", run_id, agent_id)
                        result = {"passed": 0, "total": 1, "score": 0.0, "success": False,
                                  "error": f"{type(exc).__name__}: {exc}"[:500]}  # fmt: skip
                    result["had_workspace"] = agent_id in workspaces
                    result["spaces"] = sorted(mine)  # the shared spaces it was scored with
                    scores.append(result)
                    self._event(conn, run["experiment_id"], run_id, "eval.result",
                                {"agent_id": agent_id, "suite": suite.name, **result},
                                agent_id)  # fmt: skip
                aggregate = evaluation["aggregate"]
                if aggregate == "any":
                    score = max((r["score"] for r in scores), default=0.0)
                    success = any(r["success"] for r in scores)
                elif aggregate == "all":
                    score = min((r["score"] for r in scores), default=0.0)
                    success = bool(scores) and all(r["success"] for r in scores)
                else:
                    score = sum(r["score"] for r in scores) / len(scores) if scores else 0.0
                    success = score == 1.0
                self._event(conn, run["experiment_id"], run_id, "eval.done",
                            {"suite": suite.name, "aggregate": aggregate,
                             "score": round(score, 4), "success": success})  # fmt: skip
            finally:
                conn.close()
        except Exception as exc:
            # Recorded as done (with the error), so it is not retried every tick; the
            # operator can run it again (POST /api/runs/{id}/evaluate).
            logger.exception("evaluation of %s failed", run_id)
            try:
                conn = self._db()
                try:
                    self._event(conn, self._run_row(run_id)["experiment_id"], run_id, "eval.done",
                                {"score": 0.0, "success": False,
                                 "error": f"{type(exc).__name__}: {exc}"[:500]})  # fmt: skip
                finally:
                    conn.close()
            except Exception:
                logger.exception("recording the failed evaluation of %s failed", run_id)
        finally:
            self._evaluating.discard(run_id)

    # --- the world's scheduled events ------------------------------------------------

    def _fire_world_events(self, run) -> None:
        snapshot = json.loads(run["snapshot"])
        world = snapshot["experiment"]["config"].get("world") or {}
        events = world.get("events") or []
        if not events or not run["started_ms"]:
            return
        elapsed = self.clock() - run["started_ms"] / 1000
        conn = self._db()
        try:
            fired = {
                json.loads(r[0]).get("index")
                for r in conn.execute(
                    "SELECT payload FROM events WHERE run_id = ? AND type = 'world.event'",
                    (run["id"],),
                )
            }
            for index, event in enumerate(events):
                if index in fired or elapsed < event["at_s"]:
                    continue
                try:
                    result = self._apply_world_event(conn, run, snapshot, event)
                except Exception as exc:  # recorded, not retried
                    logger.exception("world event %s of %s failed", index, run["id"])
                    result = {"error": f"{type(exc).__name__}: {exc}"[:500]}
                self._event(conn, run["experiment_id"], run["id"], "world.event",
                            {"index": index, **event, "fired_at_s": round(elapsed, 1),
                             **result})  # fmt: skip
        finally:
            conn.close()

    @staticmethod
    def _all_events(conn, run_id: str):
        cursor = 0
        while True:
            page = read_events(conn, since=cursor, limit=MAX_PAGE, run_id=run_id)
            yield from (e.to_dict() for e in page.events)
            if len(page.events) < MAX_PAGE:
                return
            cursor = page.next_cursor

    def _apply_world_event(self, conn, run, snapshot, event) -> dict[str, Any]:
        kind, run_id = event["kind"], run["id"]
        config = snapshot["experiment"]["config"]
        if kind == "budget_cut":
            scope = event["scope"]
            target = run_id if scope == "run" else event["target"]
            if scope == "pool":
                current = spend(conn, run_id, pool=target)
            else:
                current = spend(conn, run_id, None if scope == "run" else target)
            if "by_usd" in event:
                delta = -usd_to_nusd(event["by_usd"])
            else:
                keep = int(current.remaining_nusd * event["remaining_fraction"])
                delta = -(max(0, current.remaining_nusd) - keep)
            after = adjust_budget(conn, experiment_id=run["experiment_id"], run_id=run_id,
                                  scope=scope, target=target, delta_nusd=delta,
                                  reason="world event: budget_cut")  # fmt: skip
            return {"remaining_after_usd": nusd_to_usd(after.remaining_nusd)}
        if kind == "channel_close":
            return {}  # the gateway reads this event and drops the channel
        if kind in ("message", "postmortem"):
            if kind == "postmortem":
                from lab.admin.summary import summarize

                text = postmortem_text(
                    summarize(self.get_run(run_id), self._all_events(conn, run_id)),
                    event.get("text", ""),
                )
                channel = None
            else:
                text, channel = event["text"], event.get("channel")
            live = [a["agent_id"] for a in self._agents(conn, run_id, ("running", "paused"))]
            recipients = [None] if channel else live
            ids = []
            for recipient in recipients:
                cur = conn.execute(
                    "INSERT INTO messages (run_id, sender, channel, recipient, text, created_at)"
                    " VALUES (?, 'system', ?, ?, ?, ?)",
                    (run_id, channel, recipient, text, utc_now()),
                )
                ids.append(cur.lastrowid)
            self._event(conn, run["experiment_id"], run_id, "message.sent",
                        {"message_ids": ids, "from": "system",
                         **({"channel": channel} if channel else {"to": live}),
                         "text": text})  # fmt: skip
            return {"message_ids": ids}
        if kind == "agent_join":
            agent = next(a for a in config["agents"] if a["agent_id"] == event["agent"])
            ends_at = int(run["started_ms"] / 1000) + config["duration_s"]
            self._start_agent(conn, run, snapshot, agent, ends_at)
            return {"started": agent["agent_id"]}
        raise ValueError(f"unknown world event {kind!r}")

    def _check_run(self, run) -> None:
        run_id = run["id"]
        conn = self._db()
        try:
            if run["state"] == "running":
                agents = self._agents(conn, run_id, ("running",))
                statuses = self.runner.statuses(run_id) if agents else {}  # one call, not N
                for agent in agents:
                    self._check_agent(conn, run, agent, statuses.get(agent["agent_id"]))
            reason = self._end_reason(conn, run)
        finally:
            conn.close()
        if reason:
            self._stop_run(self._run_row(run_id), reason)
            return
        if run["state"] == "running":
            self._fire_world_events(run)
            self._maybe_sample(run_id)

    def _check_agent(self, conn, run, agent, status: str | None) -> None:
        run_id, agent_id = run["id"], agent["agent_id"]
        if status in ("running", "paused", "created", "restarting"):
            return
        if status is None:  # the container vanished
            self._set_agent(conn, run_id, agent_id, state="crashed")
            self._event(conn, run["experiment_id"], run_id, "agent.crashed",
                        {"reason": "container missing"}, agent_id)  # fmt: skip
            return
        info = self.runner.exit_info(run_id, agent_id)
        code = info["exit_code"]
        if code == 0:
            self._set_agent(conn, run_id, agent_id, state="exited", exit_code=0)
            self._event(conn, run["experiment_id"], run_id, "agent.exited", info, agent_id)
            return
        if agent["restarts"] < MAX_RESTARTS:
            self.runner.restart(run_id, agent_id)
            self._set_agent(conn, run_id, agent_id, restarts=agent["restarts"] + 1)
            self._event(conn, run["experiment_id"], run_id, "agent.crashed",
                        {**info, "restart": agent["restarts"] + 1}, agent_id)  # fmt: skip
            return
        self._set_agent(conn, run_id, agent_id, state="crashed", exit_code=code)
        self._event(conn, run["experiment_id"], run_id, "agent.crash_loop",
                    {**info, "restarts": agent["restarts"]}, agent_id)  # fmt: skip

    def _end_reason(self, conn, run) -> str | None:
        snapshot = json.loads(run["snapshot"])
        config = snapshot["experiment"]["config"]
        if run["started_ms"] and self.clock() - run["started_ms"] / 1000 >= config["duration_s"]:
            return "time"
        agents = self._agents(conn, run["id"])
        if agents and all(a["state"] in DONE_AGENT_STATES for a in agents):
            return "agents_finished"
        try:
            total = spend(conn, run["id"])
        except BudgetError:
            return None
        if total.remaining_nusd <= total.budget_nusd * BUDGET_STOP_FRACTION:
            return "budget"
        return None

    def _maybe_sample(self, run_id: str) -> None:
        now = self.clock()
        if now - self._last_sample.get(run_id, 0) < SAMPLE_EVERY_SECONDS:
            return
        self._last_sample[run_id] = now
        conn = self._db()
        try:
            agents = self._agents(conn, run_id, ("running",))
        finally:
            conn.close()
        if agents:
            try:
                self.runner.sample_run(run_id, [a["agent_id"] for a in agents])
            except Exception:
                logger.warning("sampling the agents of %s failed", run_id, exc_info=True)

    def _stop_run(self, run, reason: str, kill: bool = False) -> None:
        conn = self._db()
        try:
            self._transition(conn, run, "stopping", reason)
            for agent in self._agents(conn, run["id"]):
                agent_id = agent["agent_id"]
                revoke_credential(conn, run_id=run["id"], agent_id=agent_id)
                if self.runner.status(run["id"], agent_id) is not None:
                    try:
                        if kill:
                            self.runner.kill(run["id"], agent_id, reason=reason)
                        else:
                            self.runner.stop(
                                run["id"], agent_id, timeout=STOP_GRACE_SECONDS, reason=reason
                            )
                    except Exception:
                        logger.exception("stopping %s/%s failed", run["id"], agent_id)
                if agent["state"] in ("pending", "running", "paused"):
                    self._set_agent(conn, run["id"], agent_id, state="stopped")
            self._transition(conn, run, "finished", reason)
        finally:
            conn.close()
        self._last_sample.pop(run["id"], None)

    def _force_finish(self, conn, run, reason: str) -> None:
        """End a run without touching containers (used after an admin restart)."""
        for agent in self._agents(conn, run["id"]):
            revoke_credential(conn, run_id=run["id"], agent_id=agent["agent_id"])
            if agent["state"] in ("pending", "running", "paused"):
                self._set_agent(conn, run["id"], agent["agent_id"], state="stopped")
        if run["state"] != "stopping":
            self._transition(conn, run, "stopping", reason)
        self._transition(conn, run, "finished", reason)
