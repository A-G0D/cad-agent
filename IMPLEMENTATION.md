# Geometry verification: implementation notes

**Status: written and reviewed statically. Nothing has been run**: no CadQuery build, no existing tests, no model call, no benchmark. No accuracy claim changes.

## Plan and what was done

| Goal | Change | Where |
|---|---|---|
| Fewer false passes | The absolute 0.05 bbox allowance now shrinks with the part; a spec without a usable bbox fails; optional hole positions are checked; sizes on the wrong axes and unexpectedly split bores fail; exported files are read back | `verify.py`, `kernel.py` |
| Fewer false rejects (31 of 48 gate failures in `results/failure_analysis.md` had correct geometry) | Full-precision measurements instead of 2 to 3 decimals; diameters compared with a tolerance; corner fillets, slot ends and half-round cuts are not holes; a bore split into faces counts once; volume can be an arithmetic string, evaluated without `eval` | `verify.py`, `kernel.py`, `fixes.SPEC_RULE` |
| Useful retries | Each failure comes with its size and a likely cause (unit factor, radius/diameter swap, cut that missed, pieces not joined), what is already right, the measured bores, and a notice when the same failure repeats | `verify.feedback` |
| No lost work | A passing part survives a worse reply to the "missing numbers" nudge; the fallback is the program with the fewest failed checks; after a timeout the best build so far is used; a failed model call no longer stalls the race | `agent.attempt`, `agent.design` |
| Transparency | `PATH.report.json` and a terminal summary: verdict, checks, measurements, file hashes, attempts, whether the spec was changed between attempts, and what is not covered | `agent.deliver`, `verify.build_report` |

Path: `agent.py` -> `design` -> `attempt` (build, verify, feedback) -> `deliver` (export, re-verify that build, read files back, report).

## Usage

```
python agent.py "a 40x20x10 mm block with two 5 mm through holes"     # needs a model key
python agent.py --out out/bracket --strict "..."                       # own path, exit 1 if not verified
python agent.py --out out/plate --check examples/plate.md              # offline, no model
```

Verdicts: `passed`, `passed_with_warnings`, `failed`, `unverified_fallback`. The README has the table of checks and limits.

## Behaviour changes to know about

- `ok` from `design(..., out)` now also requires the STEP and STL to match the solid. Gate pass counts are not comparable with the runs in `results/`.
- The default system prompt is longer (`CAD_NO_FIX4=1` restores the old text, not the old checks). Its effect on accuracy and cost is unmeasured.
- Files from an earlier run at the same output path are deleted when a new result is delivered, even if the new design fails.
- On an unverified fallback, `code` is now the exported program, not the last reply.
- Unchanged: function signatures (new arguments are optional), rounded `kernel.metrics` fields, stdout layout, and exit code 0 without `--strict`.

## Limits

- Spec and code come from the same model. If both misread the request in the same way, the part passes. `prompt_numbers` and `spec_changed` only warn.
- Fillet sizes, positions of features other than round holes, and blind versus through are not checked directly.
- Volume errors up to 2% pass, with a warning above 0.5%. Tolerances were chosen by reasoning, not calibrated.
- A hole through two walls must be counted once per wall. A spec that counts it once costs a retry.
- STL comparison is approximate (3% volume). Very thin parts could be rejected wrongly.
- Generated programs run without a sandbox.

## Next validation, in order

1. `python -m pytest tests`. Plain `pytest` may not find `fixes`, because only `test_gate.py` adds the repo to the path.
2. Both examples: `plate.md` should exit 0 with verdict `passed`; `plate_wrong_position.md` should fail only `hole_at` and exit 1.
3. `scripts/bench_kernel.py` on CADPrompt, for the time cost of the extra measurements.
4. Replay `results/outputs/*.py` through `kernel.py`: look for crashes, STL read-back failures and bores counted differently from the old `holes` field. The saved programs have no specs, so this cannot re-measure the gate.
5. With approval for the cost (about $0.13 to $0.23 per past 200-part run): CADPrompt-200 with and without `CAD_NO_FIX4`, counting wrong passes and correct parts rejected, not just gate passes.
