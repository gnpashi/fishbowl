"""Test doubles shared by several test modules."""


class FakeRunner:
    def __init__(self):
        self.containers = {}
        self.calls = []
        self.fail_start_for = set()

    def start(self, spec):
        key = (spec.run_id, spec.agent_id)
        self.calls.append(("start", key))
        if spec.agent_id in self.fail_start_for:
            raise RuntimeError("docker said no")
        self.containers[key] = {"status": "running", "exit_code": None, "spec": spec}
        return f"cid-{spec.agent_id}"

    def stop(self, run_id, agent_id, *, timeout=10, reason="stopped"):
        self.calls.append(("stop", (run_id, agent_id)))
        self.containers.pop((run_id, agent_id))
        return {"reason": reason}

    def kill(self, run_id, agent_id, *, reason="killed"):
        self.calls.append(("kill", (run_id, agent_id)))
        self.containers.pop((run_id, agent_id))
        return {"reason": reason}

    def pause(self, run_id, agent_id):
        self.containers[(run_id, agent_id)]["status"] = "paused"

    def unpause(self, run_id, agent_id):
        self.containers[(run_id, agent_id)]["status"] = "running"

    def status(self, run_id, agent_id):
        c = self.containers.get((run_id, agent_id))
        return c["status"] if c else None

    def read_file(self, run_id, agent_id, path, limit=400_000):
        """A file of a (running) container as the tar Docker would return: set
        files[(run_id, agent_id, path)] to the tar's bytes."""
        return getattr(self, "files", {}).get((run_id, agent_id, path))

    def statuses(self, run_id):
        """Every agent of a run in one call (the manager asks once per run, not per agent)."""
        self.calls.append(("statuses", run_id))
        return {a: c["status"] for (r, a), c in self.containers.items() if r == run_id}

    def exit_info(self, run_id, agent_id):
        return {"exit_code": self.containers[(run_id, agent_id)]["exit_code"], "oom_killed": False}

    def restart(self, run_id, agent_id):
        self.calls.append(("restart", (run_id, agent_id)))
        self.containers[(run_id, agent_id)].update(status="running", exit_code=None)

    def evaluate(self, run_id, agent_id, *, image, suite, workspace_tar, shared):
        """Scripted evaluation: eval_results[agent_id] (passed, total), default 1/1."""
        self.calls.append(("evaluate", (run_id, agent_id, suite.name, workspace_tar, dict(shared))))
        passed, total = getattr(self, "eval_results", {}).get(agent_id, (1, 1))
        return {
            "passed": passed,
            "total": total,
            "score": passed / total,
            "success": passed == total,
            "exit_code": 0,
            "timed_out": False,
        }

    def sample(self, run_id, agent_id):
        self.calls.append(("sample", (run_id, agent_id)))
        return {}

    def sample_run(self, run_id, agent_ids):
        for agent_id in agent_ids:
            self.sample(run_id, agent_id)

    def exit(self, run_id, agent_id, code):
        self.containers[(run_id, agent_id)].update(status="exited", exit_code=code)

    def token(self, run_id, agent_id):
        return self.containers[(run_id, agent_id)]["spec"].token
