# CAD Agent

Generate CAD models from text and check their dimensions.

[![CAD Agent · Saved geometry](demo/preview.png)](https://github.com/A-G0D/cad-agent/raw/refs/heads/main/demo/index.html)

[Download plate comparison](https://github.com/A-G0D/cad-agent/raw/refs/heads/main/demo/index.html) · [Run the verifier](IMPLEMENTATION.md)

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

In a [200-part CADPrompt run](results/INDEX.md), 162 models met the shape threshold after alignment. Only 121 met it without alignment. These measurements predate the current verifier.

| Run | Pose-invariant chamfer < 0.05 | Strict, no ICP | Gate pass | Median time | Cost |
|---|---|---|---|---|---|
| Baseline (no fixes) | 157/200 (78.5%) | 110 | 152 | 4.77 s | $0.23 |
| Fixes 2+3 | 161/200 (80.5%) | 117 | 147 | 3.51 s | $0.15 |
| Fixes 1+2+3 (default) | 162/200 (81.0%) | 121 | 147 | 3.68 s | $0.13 |

## Limits

- Generating models uses a paid API. Checking saved replies works offline.
- The spec comes from the same model as the code. A pass means the solid matches that spec, not that the request was understood.
- Hole positions are checked only when the spec lists them. A wrong fillet, or a misplaced feature that is not a round hole, still passes if bbox and volume agree. A typed certificate to catch this scored AUC 0.542, below the pre-registered 0.65, so it is not used.
- The 44-case truth is hand-written. Earlier notes say the misses on suites A and B were wrong expected values; that was not re-run.
- A "fine-tuned 4B 41.5%" figure appears in earlier project notes. There is no evidence for it in this repo, so it is not claimed.
- Parts are prismatic and revolve shapes; no assemblies, threads or splines.
- The CadQuery fix was checked on 2.8.0 only. CI is not set up: CadQuery's OCP wheels are large and I could not run Actions here.

## License

MIT
