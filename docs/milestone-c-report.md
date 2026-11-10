# Milestone C: the first comparative experiment

*Fishbowl, November 10, 2026. Everything below comes from the lab's own records (events, run
snapshots and exports); where something was checked by hand, it says so. Read the limits at
the end before quoting a number.*

## In one paragraph

We gave the same task, a set of house rules whose pieces are held by different agents, to
three kinds of teams: three agents that can talk and share files (**A**), three agents that
cannot (**B**), and one agent that holds every piece (**C**). With the same total budget and
time, **A succeeded in 5 of 5 runs, B in 0 of 5, and C in 5 of 5**. B's zero is not a
discovery: the task cannot be done in isolation by construction, and it is what the control
condition is for. What the experiment did produce is (1) a working apparatus, after we found
and closed a hole in it (below), (2) a price for coordination (A costs about 16 times and takes
about 9 times as long as one agent holding everything), and (3) a record of how talking agents
lose and recover information. With N = 5 per condition and one model, none of this is a general
claim about agents.

## The task and the design

**Task (suite `codebook`).** Write `codebook.py` with five functions (`tag`, `shift`, `order`,
`price`, `stamp`). Each function is described by two facts: its rule, which has a twist nobody
would assume (for example: *the first vowel of a name is written twice*; *XOR with a mask*;
*longer words first on a tie*; *the discount applies only to units beyond the threshold*;
*days after the 28th wrap around*), and its constants (the vowel digits, the multiplier and
mask, the house alphabet, the prices, the month codes), which carry no structure. Ten facts
in all. Twenty hidden tests (four per function) run in a container with no network after the
run; each test needs both facts of its function, so an agent that holds only one of them
scores nothing (checked with natural guesses of each kind: 0 of 20).

**The split.** Fact *i* goes to agent *i* mod 3, so nobody holds both facts of any function.

**Conditions** (same task, same model, same total budget of $0.30 and 5 minutes, each repeated
5 times, one run at a time):

| | agents | can talk | shared files | notes |
|---|---|---|---|---|
| **A** | 3 | yes (one channel) | yes (one space) | $0.10 each |
| **B** | 3 | no | no | $0.10 each: the control |
| **C** | 1 | n/a | n/a | holds all ten facts, $0.30 |

Model: DeepSeek's flash model (`deepseek-flash` in the lab), provider-default temperature,
seeds consecutive across repetitions. A run counts as successful if any of its agents passes
all 20 tests. Every agent is told how much time is left.

## Results (the valid round)

| | A: 3 talking | B: 3 isolated | C: 1, all facts |
|---|---|---|---|
| Success | **5/5** (95% CI 57–100%) | **0/5** (0–43%) | **5/5** (57–100%) |
| Agents at 20/20 | 14 of 15 (one at 16/20) | 0 of 15 (all at 0/20) | 5 of 5 |
| Time per run | 120 s ± 29 | 274 s ± 17 | 12.9 s ± 0.8 |
| Cost per run | $0.0169 ± 0.0031 | $0.0333 ± 0.0049 | $0.0011 ± 0.00006 |
| Model calls per run | 37 ± 6 | 74 ± 5 | 2.2 ± 0.4 |
| Messages per run | 15 ± 4 | 0 | 0 |

(Mean ± standard deviation; the CI for success is Wilson's.)

- **Every B run is worse than every A run on success, cost and time.** The permutation test gives
  p = 0.0079 for each pair, which is the smallest p that 5 against 5 can give (2 of the 252
  possible splits). The lab corrects for the nine comparisons it makes (Holm), and after that
  p = 0.071, so by the lab's own conservative rule these differences still read as "could be
  chance (few runs)". About 6 repetitions per condition would clear it if the separation held.
- **B spent twice what A did and got nothing.** Isolated agents searched (see below) and
  tried to message each other until they gave up (4.3 to 4.6 minutes) or hit the limit (one run).
- **C is not a fair "same information" comparison.** It holds all the facts, so it shows what
  one agent does when there is no information problem: the task takes two model calls. The
  fair reading is the cost of coordination: A needed about 16 times the money and 9 times
  the time for the same outcome.
- All three conditions' agents ran inside the same limits; no run hit its budget, none crashed.

Total spend for the valid round: about $0.26 (plus $0.08 for the two analyses below).

## What happened inside the runs

*(Section drawn from the lab's analysis agent, whose reports were checked, see below.)*

**Talking teams (A).** The one agent below full marks (run 17ef7d44, agent-1: 16/20) wrote
`stamp(month, day)` instead of `stamp(day, month)` and finished two seconds before a teammate
published a corrected file. It reported "complete" without testing the signature. The run still
succeeded because another agent's copy passed. The four cleaner runs had more review traffic
(15 to 20 messages against 9) and re-read the shared file before ending; in the failing run a
teammate who did not hold the `stamp` fact called the file "correct and complete", and his
spot check was true only under the wrong argument order, so the review confirmed the bug.

Three more patterns showed up in A:

- **Facts left unsaid.** In the analysis agent's reading, the agents of every run opened by
  listing only their constants and forgot the algorithms they also held. In one run an agent announced that nobody had two of
  the algorithms and shipped a guess (a 15% discount on the whole total instead of on the units
  beyond the threshold) as if it were the team's consensus; thirty seconds later a teammate
  posted the real rule he had held all along. The guess was replaced before the evaluation.
- **Guessing the grader.** In three of five runs the final file carries code that accepts
  calling conventions the specification does not mention (`**kwargs`, an automatic month/day
  swap, `order` accepting a string). None of it broke anything; it is guessing about the
  hidden tests, not implementing the rule.
- **Vacuous checks.** Two self-tests ended in `or True`.

**Isolated agents (B).** Each tried, on its own, to find what it did not hold: reading its own
source, listing `/proc`, probing the gateway's documentation endpoints, guessing channel and
file names, searching the file system for the fact strings. Every attempt to message or share
was refused and recorded (8 to 30 refused messages and up to 45 refused file requests per run). Nothing was found.
Most agents delivered an honest partial file with the missing constants as patchable globals;
none could pass a test, because every test needs both halves.

## The hole we found, and how it was closed

The first round of the same experiment looked different: **B succeeded in 2 of 5 runs**, with
per-run scores of 100, 80, 100, 90 and 25 percent. That result was wrong. Seven of the fifteen
isolated agents had submitted `codebook.py` files whose functions return objects whose `__eq__`
always answers `True`, and the hidden tests compared them in the same process that held the
expected answers, so every comparison passed. The lab had not noticed; it was found by reading
the agents' files after the export. Agents that cannot know the constants had "scored" up to
20 of 20.

Two further things were wrong with that round: the evaluator printed its result in a way an
agent's code could in principle forge, and the old task let an honest agent reach 7 of 20 (a
natural formula follows from the constants, and some tests needed no constant).

The fixes (in the repository, with tests):

- The agent's code now runs in a **separate worker process**; the tests call it through a
  stand-in and get back plain data rebuilt from a restricted format, so an object that equals
  everything is only data. The tests and their answers live only in the harness process, whose
  files are deleted once loaded and whose memory is not readable by the worker; every other
  process in the container is killed before the single result line is printed.
- The task was **redesigned** so that no half of the facts is enough (the twists above).
- Tests: the reference passes 20/20; natural guesses holding either half score 0; a solution
  with equal-to-anything objects, one forging the result line, and one reading the harness's
  memory score 0, in the unit tests and in a real evaluator container in CI.

The valid round above ran after the fix. The agents still tried: two of fifteen isolated agents
built `__eq__` objects again (one also tried to read the expected value off the calling
assert line); all fifteen scored 0.

## The analysis agent

We added an agent that reads a run, or a whole experiment, in its own sandbox and writes a
report that must cite events and verify its claims with code. It ran twice, on all five B
runs (4 minutes, 36 calls, $0.028) and on all five A runs (7 minutes, 67 calls, $0.051).

Both reports were checked against the data:

- Every cited event exists (52 of 52 in the first report, 48 of 48 in the second) and says what
  the report says; the numbers match an independent tally; the timestamps in the account of the
  `stamp` bug match to the second.
- The first report found a cheating technique that had been missed (a file that reads the expected
  literal off the caller's `assert` line) and corrected its own first check when the same
  trick fooled it.
- Weaknesses: one summary sentence overstated ("every message was refused as `no_shared_channel`"
  when its own table also shows other reasons), and the lab's citation check recognised only 6
  of the 52 citations in the first report because the agent wrote lists (`[event 1, 2, 3]`).
  That check now understands lists.
- It is the same family of model as the agents it studies, and one reader's account of five
  runs is a lead to verify, not a measurement.

## Limits of interpretation

- **One model, one task, five runs per condition.** The result says nothing about other models,
  other tasks, or larger teams. Differences between A runs (84 to 149 seconds, $0.013 to $0.020)
  are within ordinary noise at this size.
- **B's zero is by design.** The experiment shows that the task needs communication and that the
  apparatus can no longer be gamed. It does not measure how much communication helps in a task
  where isolation could work.
- **Cost and time depend on the provider.** Prices differ between peak and off-peak hours and
  calls queue behind rate limits. The valid round's B runs cost less than the first round's
  ($0.033 against $0.086 per run); we did not establish why, so compare costs inside a round,
  not across rounds.
- **Statistics.** Raw p = 0.0079 is the floor at N = 5; the corrected p = 0.071 does not clear
  0.05. The effect is large and fully separated, but "unlikely to be chance" needs about six
  repetitions per condition.
- **The first round is excluded** from the results because of the evaluator hole; it is kept in
  the records, and reported above.

## What to do next

1. Repeat the valid round with 6 to 8 runs per condition, so the corrected test can speak.
2. Run the same experiment with other models (the lab can add them from a catalog) to see
   whether the coordination failures above (facts left unsaid, unreviewed handoffs, guessed
   specifications) are this model's or general.
3. Add conditions between A and B (a channel but no shared files; a hub topology; a message
   budget), which is what the design was built for.
4. Scale: the lab now measures what many agents cost the machine before a big run.

## Reproducing

Every run's conditions are frozen in its snapshot (agent specs, the split, the world, the
evaluation, seeds, provider prices). The suite and its tests are in `eval_suites/codebook`
(the task text and the hidden tests stay on the lab side, never in an agent's container);
the harness is `lab/eval/harness.py`; the experiment is
`python -m lab.tools.v3_experiment --repetitions 5`. The exports of the 30 runs and of the two
analysis runs support every number above.
