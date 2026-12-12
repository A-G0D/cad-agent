# CAD Agent

A text-to-CAD agent that generates CadQuery code and checks the resulting solid against its proposed dimensions.

[![CAD Agent · Saved geometry](demo/preview.png)](demo/index.html)

**[Download the demo](https://github.com/A-G0D/cad-agent/raw/refs/heads/main/demo/index.html)** and open it in a browser. No installation or API key required.

Find the plate whose holes are 3 mm off. Both plates have the right volume and hole count. The drawing compares two [handwritten examples](examples/) in your browser. Use the [kernel verifier](IMPLEMENTATION.md) for actual builds.

## Generated parts

Prompt, CADPrompt reference, and the agent's own output, rendered headlessly by `scripts/render_parts.py --compare` from `results/outputs` (the default-settings run, no model calls). "Ours" is drawn in the same best-of-24 axis rotation the pose-invariant scorer picked, at the same camera and scale. The first four are the most complex parts the default run got right that also look alike by eye after alignment (reference faces: 26, 22, 18, 18). Parts that scored well but visibly differ (e.g. 00853706 lacks the per-layer rotation, 00851553 misses the hollow) are left out. The last is an honest failure: the prompt's crescent became a full cylinder (chamfer 0.157).

![00522865](docs/compare_00522865.png)

![00997878](docs/compare_00997878.png)

![00997753](docs/compare_00997753.png)

![00001817](docs/compare_00001817.png)

![00673733](docs/compare_00673733.png)

## Quickstart

```
pip install cadquery trimesh scipy numpy pytest
export DEEPSEEK_API_KEY=...        # optional: DEEPSEEK_BASE_URL, CAD_MODEL; or point CAD_ENV at a dotenv file
python agent.py "a 40x20x10 mm block with two 5 mm through holes"
python -m pytest tests             # offline, no key needed
python scripts/bench_kernel.py /path/to/CADPrompt   # offline kernel timing
```

Each design writes `out_last.step`, `out_last.stl` and `out_last.report.json` (change the path with a leading `--out PATH`; files from an earlier run at that path are replaced). The check summary goes to stderr. `--strict` exits 1 when the part is not verified.

To build, verify and export a saved reply without any model call:

```
python agent.py --out out/plate --check examples/plate.md
python agent.py --out out/wrong --check examples/plate_wrong_position.md   # hole_at should fail, exit 1
```

Generated programs, including `--check` files, run with your permissions; there is no sandbox.

`CAD_PY` selects the interpreter that has CadQuery (default: the current one). `CAD_LOCAL` (mlx) and `CAD_CLI` (Claude Code CLI) switch the model backend. The CADPrompt scripts read `CADPROMPT_DIR`.

## How it works

1. The model returns a JSON spec (bbox, hole diameter:count, optional volume as a number or arithmetic string, optional hole positions) and a CadQuery program.
2. `kernel.py` runs it in a persistent subprocess (CadQuery imports once, then about 10 ms per run) and measures validity, solids, bbox, volume and every round bore (diameter, axis, position, depth, how much of the circle is closed).
3. `verify.py` compares the two. Each check is pass, warn, fail or unchecked; `gate()` returns the failures:

| Check | Fails when | Warns when |
|---|---|---|
| solids | not exactly 1 valid solid | sealed internal cavity |
| bbox | missing from the spec, sizes on the wrong axes, or a size off by more than max(0.2%, 0.1% of the largest size capped at 0.05) | never |
| holes | a full bore is missing, extra, split into more segments than the spec counts, or off in diameter by more than 0.3% (at most 0.02) | a bore is open on one side (more than about 187 degrees closed). Slot ends, half-round cuts and fillets are not holes |
| hole_at (optional) | malformed, or no bore at a listed position, within 0.2% of the part size (at most 0.1) | only some holes are listed |
| volume | off by more than 2% | off by more than 0.5%, or not in the spec |
| spec_changed | never | the spec changed between attempts |
| prompt_numbers | never | a number in the request is not in the program |
| export | STEP or STL does not read back as the same solid | STL is not watertight |

4. On failure the model gets each failed check with a likely cause, what is already right, and the measured bores, up to 3 tries. Two candidates (temperature 0 and 0.8) race and the first to pass wins. If none passes, the program with the fewest failed checks is exported as an unverified fallback and `ok` stays false.
5. The winning program is exported, checked again on that exact build, and reported in `*.report.json`: verdict, every check, measurements, file hashes, the attempts of the reported candidate, and what is not covered.

## Results

All CADPrompt numbers are on the 200 items in `results/`, DeepSeek flash unless stated. Each number maps to a file in `results/INDEX.md`. Three paid full runs, one each. The fixes (error-specific retry hints, polygon and unit rules, one retry when a prompt number is missing from the code) are now the default; `CAD_NO_FIX1/2/3=1` turns each off.

These runs predate `verify.py`. Nothing below has been re-measured since, and gate pass counts from new runs are not comparable because the gate's rules changed. `CAD_NO_FIX4=1` drops the added spec instructions from the system prompt, not the new checks.

| Run | Pose-invariant chamfer < 0.05 | Strict, no ICP | Gate pass | Median time | Cost |
|---|---|---|---|---|---|
| Baseline (no fixes) | 157/200 (78.5%) | 110 | 152 | 4.77 s | $0.23 |
| Fixes 2+3 | 161/200 (80.5%) | 117 | 147 | 3.51 s | $0.15 |
| Fixes 1+2+3 (default) | 162/200 (81.0%) | 121 | 147 | 3.68 s | $0.13 |

Files: `cadprompt_fresh*`, `cadprompt_fix23*`, `cadprompt_fix123*` in `results/`. Honest read: one run each, no repeats, so a few items of difference are within run-to-run noise (the earlier baseline run alone scored 151 against 157). Strict no-ICP went 110 to 121 (+10%); pose-invariant went 157 to 162 (+3.2% relative). Gate pass fell from 152 to 147. Cost differences also include API-side variation. The goal below is not met on pose-invariant accuracy: 1.5x fewer errors than 78.5% would be 85.7%.

| Metric | Ours | Published best | Goal (1.5x fewer errors) | Met |
|---|---|---|---|---|
| CADPrompt compile rate (earlier run) | 95.5% | 96.5% (CADCodeVerify, GPT-4 few-shot) [1] | 97.7% | no |
| CADPrompt median point-cloud distance (earlier run) | 0.036 (no ICP) | 0.127 (same row) [1] | 0.085 | yes, but see note |
| Median time per part (earlier run) | 3.83 s (p90 6.83 s) | not reported | none | n/a |
| Kernel metrics time per part (offline) | 6.58 ms, was 13.20 ms | not reported | none | 2.0x faster |

Note on distance: both normalise to a unit box and use chamfer-style distance, but the code is not the paper's. The published figure is a median of GPT-4 outputs with failures scored at the maximum; ours scores failures at 3*sqrt(3). Treat the comparison as indicative.

Other CADPrompt numbers: failure causes are in `results/failure_analysis.md`. Qwen3-30B-A3B local: 106/200 (53%). Qwen3-4B, not fine-tuned: 17/30.

Own 44-case suite (hand-written truth, one run):

| Model | Pass | Median | Tokens |
|---|---|---|---|
| deepseek flash | 41/44 | 2.05 s | 18,530 |
| deepseek v4 pro | 36/44 | 3.0 s | 23,482 |
| haiku 5.5 | 44/44 | 8.67 s | 47,615 |
| sonnet 5.5 | 44/44 | 8.86 s | 14,918 |
| opus 5.5 | 44/44 | 6.97 s | 11,478 |

Kernel speed: `scripts/bench_kernel.py` replays the 200 reference programs and takes the best-of-7 median of `kernel.metrics`: 13.20 ms before, 6.58 ms after (`Faces()` was called repeatedly; now once). A second before-run gave 13.95 ms. This is about 1% of end-to-end latency, which the LLM call dominates. The same change set fixes a crash on CadQuery 2.8 (17 of 200 reference parts raised in `metrics`).

Sources: [1] CADCodeVerify, Alrashedy et al., https://arxiv.org/abs/2410.05340 (Table 2, best-refine medians). Not comparable, different benchmark (Text2CAD test set, invalid ratio): CAD-Coder 98.55% valid, https://arxiv.org/abs/2505.19713; Text-to-CadQuery, https://arxiv.org/abs/2505.06507.

## Limits

- Accuracy needs a paid rerun to improve: a fresh CADPrompt-200 pass at about $0.002 per part is about $0.40 per candidate, about $0.80 with the race. No such run was done here, so no accuracy number changed.
- The spec comes from the same model as the code. A pass means the solid matches that spec, not that the request was understood.
- Hole positions are checked only when the spec lists them. A wrong fillet, or a misplaced feature that is not a round hole, still passes if bbox and volume agree. A typed certificate to catch this scored AUC 0.542, below the pre-registered 0.65, so it is not used.
- The 44-case truth is hand-written. Earlier notes say the misses on suites A and B were wrong expected values; that was not re-run.
- A "fine-tuned 4B 41.5%" figure appears in earlier project notes. There is no evidence for it in this repo, so it is not claimed.
- Parts are prismatic and revolve shapes; no assemblies, threads or splines.
- The CadQuery fix was checked on 2.8.0 only. CI is not set up: CadQuery's OCP wheels are large and I could not run Actions here.

## License

MIT
