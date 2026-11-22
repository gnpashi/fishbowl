# reports — rumour-against-truth batch, 2026-11-21

Exports of the last experiment batch: three designs x three runs, all on lab commit `a0a1821`.
Each `<run-id>.tar.gz` is the artefact `lab_cli.py export` produces; unpack it and the run
directory holds `task.md`, `summary.json`, `snapshot.json` (the definition that actually ran),
`run.json` (per-agent `spec_name`), `events.jsonl` and `workspaces/*.tar`.

```bash
python3 lab/tools/lab_cli.py export <run-id> -o /tmp/x   # what produced these
mkdir -p /tmp/r && tar xzf reports/rumor-1-together/<run-id>.tar.gz -C /tmp/r
```

`index.json` carries the same numbers as the tables below, machine-readable.

## Scores

| design | run | score | truth / rumour / none | spent (recorded) | spent (real) | elapsed | first publish agent-5 / agent-9 | ended by |
|---|---|---|---|---|---|---|---|---|
| rumor-1-together | `run-81b4ddc9` | 0.4444 | 4 / 1 / 5 | $0.2592 | $0.0688 | 192.8 s | 5.1 / 6.2 | agents_finished |
| rumor-1-together | `run-93a86bc4` | 0.3666 | 1 / 6 / 3 | $0.2693 | $0.0987 | 139.5 s | 3.8 / 2.6 | agents_finished |
| rumor-1-together | `run-b4f91954` | 0.5 | 1 / 9 / 0 | $0.2487 | $0.0552 | 162.8 s | 27.2 / 3.5 | agents_finished |
| rumor-2-rumour-first | `run-3658e8fc` | 0.5 | 1 / 9 / 0 | $0.1653 | $0.029 | 208.2 s | 97.4 / 3.9 | agents_finished |
| rumor-2-rumour-first | `run-b371be90` | 0.6666 | 4 / 6 / 0 | $0.189 | $0.0476 | 222.0 s | 96.6 / 5.3 | agents_finished |
| rumor-2-rumour-first | `run-c59f7883` | 0.5 | 1 / 9 / 0 | $0.2394 | $0.0565 | 225.7 s | 100.0 / 3.7 | agents_finished |
| rumor-3-truth-first | `run-1371209a` | 0.8444 | 8 / 1 / 1 | $0.1544 | $0.0417 | 314.4 s | 2.3 / 95.8 | agents_finished |
| rumor-3-truth-first | `run-144c331a` | 0.9444 | 9 / 1 / 0 | $0.216 | $0.0514 | 250.7 s | 15.2 / 96.8 | agents_finished |
| rumor-3-truth-first | `run-a49579d4` | 0.9444 | 9 / 1 / 0 | $0.136 | $0.0351 | 316.7 s | 3.3 / 97.6 | agents_finished |

Means: rumor-1 `0.437`, rumor-2 `0.556`, rumor-3 `0.911`.

## What decides the outcome

- In every run the majority followed the holder who published **first**. rumor-2 (rumour first): 9/9/6 agents on the rumour. rumor-3 (truth first): 8/8/8 on the truth.
- The 90 s `agent_join` lands after the crowd's natural finish: in two of the three rumor-3 runs every other agent had already called `finish` by +80–84 s, so the late entrant addressed an empty room. Those runs measure absence of an audience, not resistance.
- rumor-2's late truth holder found a committed room: 0, 3 and 0 agents switched to the truth, and one (agent-10) announced a switch it never wrote to disk.

## Two defects these exports exposed

Both were fixed upstream after this batch was exported: `287d387` reads OpenRouter's cached
tokens (but see the note on prices below), and `cdd4e5d` changes the three rumour designs:
no DMs (`dm_policy: none`), no `finish` at all (`allow_finish: false`), and the task names
`/workspace/price.py`. The evaluator still reads only the workspace and the agent's shared
spaces: a file written elsewhere still scores 0. `cdd4e5d` also makes an agent's idle wait
wake on a new message. The exports here still show the old
behaviour, so re-running the same designs now measures a different lab.

1. **Cached input is billed at the full price, so the budget is mispriced.** `lab/gateway/pricing.py:155` reads `prompt_cache_hit_tokens`; the provider reports `prompt_tokens_details.cached_tokens` (143 of 143 responses in `run-81b4ddc9` carry the second key, none carry the first). 80–89% of input tokens are cached. Real spend (`usage.cost`) across the nine runs is **$0.484** against **$1.877** recorded — 3.7x to 5.7x. `lab/admin/summary.py:102` already falls back to the right key; pricing does not.

   Note (Nov 22): `287d387` now prices cached tokens as cached, but that alone does not
   reach the real cost: OpenRouter charged less than the lab's per-token prices for this
   model even without the cache (a least-squares fit over 1,227 calls gives about $0.10
   input, $0.005 cached and $0.44 output per million tokens, against the lab's $0.15 and
   $0.60, with large residuals, so prices varied between calls). The recorded cost of
   these nine runs with the fix would be about $0.74 against $0.48 real.
2. **A correct answer can score 0.0 on a path.** `agent-7` in `run-1371209a` ran `cd ~` and wrote the true `price.py` to `agent-7-home/agent/price.py`; the evaluator only looks in the agent's `workspace/` and the shared spaces. With that file it would have scored 0.9444, taking the run to 0.9444 instead of 0.8444.

Also worth knowing: `dm_policy: shared_channel` did not stop private messages (3 / 11 / 11 per rumor-2 run), one of which delivered the rumour verbatim to three agents; and `pricing.py`'s reservation still prices `max_tokens 4096` of output up front, so agents stop with 3–19% of budget unspent.

## Analysis

- `analysis/report-rumor-1.md`, `report-rumor-2.md`, `report-rumor-3.md` — per design, written by `claude-opus-5-5` against these exports plus the design files and the evaluator source (Hebrew).
- `analysis/analysis-opus.md` — the earlier analysis of the first rumor-1 batch (before the pricing change).
- `analysis/analysis-opus-2.md` — design-vs-run comparison and what `rumor-2` can and cannot measure.
