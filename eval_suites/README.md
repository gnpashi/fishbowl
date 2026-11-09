# Evaluation suites

Each directory is a suite: a task given to agents and **hidden tests** that never enter
an agent's container. They live only on the lab side (the admin service's image) and are
copied, after a run ends, into a separate evaluator container with no network, together
with a copy of the agent's collected workspace and the run's shared files.

```
<suite>/
  suite.yaml   name, description, task (the goal agents get), command, timeout_s
  hidden/      the tests; copied to /eval in the evaluator only
```

Inside the evaluator: the agent's workspace is at `/work/workspace`, shared files at
`/work/shared/<space>/<path>`, the hidden files at `/eval`; the command runs as uid 1000
with `/work/workspace` as its working directory. It must print one line
`FISHBOWL_RESULT {"passed": N, "total": M, "failures": [...]}` (failures: short strings).
Without that line the result is `passed = 1 if the command exited 0 else 0`, `total = 1`.

The tests must not trust the agent's code: it runs in the evaluator, which has no
network, no capabilities and a time limit, and whatever it prints is only recorded.
