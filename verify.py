"""Deterministic checks of measured geometry against the model's spec, retry feedback, and the per-part report.
Standard library only, no model calls, no CadQuery: input is the spec dict and the metrics dict from kernel.py.

A check is {"name", "status", "detail", "fix"}; status is pass, warn, fail or unchecked. Only "fail" blocks a part.
The spec is written by the same model as the code, so a pass means "the solid is what the model said it would be", not "the request was understood"."""
import ast, itertools, json, math, operator

FULL, WIDE = 0.98, 0.52  # fraction of a turn for a closed bore and for excluding slot ends
VOL_FAIL, VOL_WARN = 0.02, 0.005
NOT_COVERED = ["whether the spec itself matches the request", "fillet and chamfer sizes", "positions of features other than round holes", "blind or through (only indirectly, via volume)"]

def g(x): return f"{x + 0.0:.6g}"  # + 0.0 turns -0.0 into 0
def check(name, status, detail, fix=""): return {"name": name, "status": status, "detail": detail, "fix": fix}
def fails(checks): return [c["detail"] for c in checks if c["status"] == "fail"]

# --- spec parsing ---------------------------------------------------------------------------------------------------
_BIN = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv, ast.Pow: operator.pow}
_FUN = {"sqrt": math.sqrt, "sin": math.sin, "cos": math.cos, "tan": math.tan, "radians": math.radians}
def _ev(n):
    if isinstance(n, ast.Constant) and type(n.value) in (int, float): return float(n.value)
    if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.USub, ast.UAdd)): return -_ev(n.operand) if isinstance(n.op, ast.USub) else _ev(n.operand)
    if isinstance(n, ast.BinOp) and type(n.op) in _BIN: return _BIN[type(n.op)](_ev(n.left), _ev(n.right))
    name = n.func if isinstance(n, ast.Call) else n
    name = name.attr if isinstance(name, ast.Attribute) and isinstance(name.value, ast.Name) and name.value.id == "math" else getattr(name, "id", None)
    if isinstance(n, ast.Call) and name in _FUN and len(n.args) == 1 and not n.keywords: return _FUN[name](_ev(n.args[0]))
    if not isinstance(n, ast.Call) and name == "pi": return math.pi
    raise ValueError("only numbers, + - * / **, pi and sqrt/sin/cos/tan/radians are allowed")
def number(x):
    """Number, or arithmetic string such as "40*20*10 - 2*pi*2.5**2*10". Never evaluates anything else."""
    if isinstance(x, bool) or not isinstance(x, (int, float, str)): raise ValueError(f"{x!r} is not a number")
    try:
        if isinstance(x, str) and len(x) > 600: raise ValueError("expression too long")
        v = _ev(ast.parse(x.strip(), mode="eval").body) if isinstance(x, str) else float(x)
        if isinstance(v, complex) or not math.isfinite(v): raise ValueError("not a finite real number")
    except (ValueError, TypeError, SyntaxError, ArithmeticError, RecursionError, MemoryError) as e: raise ValueError(f"cannot read {str(x)[:80]!r}: {e}") from None
    return v

def normalize(spec):
    """-> ({"bbox", "holes", "volume", "hole_at"}, [(field, problem)]). Bad fields come back empty plus a problem, never an exception."""
    s = {"bbox": None, "holes": {}, "volume": None, "hole_at": {}}; bad = []
    if not isinstance(spec, dict): return s, [("spec", "spec is not a JSON object")]
    try:
        b = spec.get("bbox")
        if not isinstance(b, (list, tuple)) or len(b) != 3: raise ValueError("need [X,Y,Z], three overall sizes")
        b = [number(x) for x in b]
        if min(b) <= 0: raise ValueError("sizes must be positive")
        s["bbox"] = b
    except ValueError as e: bad.append(("bbox", f"spec bbox missing or unusable: {e}"))
    try:
        h = spec.get("holes") or {}; out = {}
        if not isinstance(h, dict): raise ValueError("need {diameter: count}")
        for k, v in h.items():
            d, n = number(k), number(v)
            if d <= 0 or n < 0 or n != int(n): raise ValueError(f"bad entry {k!r}: {v!r}")
            out[d] = out.get(d, 0) + int(n)
        s["holes"] = out
    except ValueError as e: bad.append(("holes", f"spec holes unusable: {e}"))
    try:
        v = spec.get("volume")
        v = None if v is None else number(v)
        if v is not None and v < 0: raise ValueError("volume is negative")
        s["volume"] = v or None
    except ValueError as e: bad.append(("volume", f"spec volume unusable: {e}"))
    try:
        at = spec.get("hole_at") or {}; out = {}
        if not isinstance(at, dict): raise ValueError("need {diameter: [[axis, a, b], ...]}")
        for k, ps in at.items():
            if not isinstance(ps, (list, tuple)): raise ValueError(f"bad entry {k!r}")
            for p in ps:
                if not isinstance(p, (list, tuple)) or len(p) != 3 or str(p[0]).upper() not in ("X", "Y", "Z"): raise ValueError(f"bad position {p!r}")
                out.setdefault(number(k), []).append((str(p[0]).upper(), number(p[1]), number(p[2])))
        s["hole_at"] = out
    except ValueError as e: bad.append(("hole_at", f"spec hole_at unusable: {e}"))
    return s, bad

# --- individual checks ----------------------------------------------------------------------------------------------
def _dia_tol(d, legacy=False): return min(0.02, 0.003 * d) + (0.005 if legacy else 0)
def _bbox(m): return (m.get("exact") or m)["bbox"]
def _features(m):
    """Measured concave cylinders. Metrics without hole_features (older kernel output) fall back to the diameter:count table."""
    if m.get("hole_features") is not None: return m["hole_features"], False
    return [{"d": float(k), "sweep": 1.0, "line": (k, i)} for k, n in (m.get("holes") or {}).items() for i in range(n)], True
def _where(f):
    if "at" not in f: return f"dia {g(f['d'])}"
    ax = f["axis"] if isinstance(f["axis"], str) else "axis(" + ",".join(g(x) for x in f["axis"]) + ")"
    return f"dia {g(f['d'])} {ax} at ({', '.join(g(x) for x in f['at'])}) depth {g(f['depth'])}" + ("" if f["sweep"] >= FULL else f", open arc {f['sweep'] * 360:.0f} deg")
def _list(fs, n=12): return "; ".join(_where(f) for f in fs[:n]) + (f"; and {len(fs) - n} more" if len(fs) > n else "") if fs else "none"

def _check_solids(m):
    out = [check("valid", "pass", "solid is valid") if m["valid"] else check("valid", "fail", "solid invalid", "A boolean, shell or fillet left broken topology. Avoid coincident faces and self-intersecting sketches, and shrink fillets.")]
    if m["solids"] == 1: out.append(check("solids", "pass", "exactly 1 solid"))
    else:
        ps = "; ".join(f"volume {g(p['volume'])} centered at ({', '.join(g(x) for x in p['center'])})" for p in m.get("pieces", []))
        out.append(check("solids", "fail", f"{m['solids']} solids, need exactly 1" + (f" ({ps})" if ps else ""),
            "Build a closed solid: extrude or revolve a closed wire." if m["solids"] == 0 else "Pieces do not touch, or were stacked without a union. Make them overlap slightly or share a face, then .union() them; check that no cut splits the body."))
    if m["solids"] and (m.get("exact") or m)["volume"] <= 0 and m["volume"] <= 0: out.append(check("material", "fail", "volume is not positive", "The solid is empty or inside out. Rebuild it from a closed sketch."))
    if m.get("voids"): out.append(check("cavity", "warn", f"{m['voids']} sealed internal cavity (not reachable from outside)", "Open the cavity if it was meant to be a pocket or bore."))
    return out

def _check_bbox(sb, m):
    mb = _bbox(m); floor = min(0.05, 0.001 * max(sb)) + (0 if m.get("exact") else 0.0005)  # absolute floor scales down with the part
    tol = [max(floor, 0.002 * b) for b in sb]
    def off(p): return [i for i in range(3) if abs(mb[i] - sb[p[i]]) > tol[p[i]]]
    p = min(itertools.permutations(range(3)), key=lambda p: (len(off(p)), sum(abs(mb[i] - sb[p[i]]) for i in range(3)))); bad = off(p)
    sizes = f"measured [{', '.join(map(g, mb))}] but spec [{', '.join(map(g, sb))}]"
    if not bad:
        if off((0, 1, 2)): return check("bbox", "fail", f"sizes match but on different axes: bbox {sizes}", "Rotate the part or reorder the spec so X, Y, Z agree.")
        return check("bbox", "pass", f"[{', '.join(map(g, mb))}] within {g(min(tol))} to {g(max(tol))}")
    r = [mb[i] / sb[p[i]] for i in range(3)]; k = sum(r) / 3; fix = ""
    if max(r) - min(r) < 0.01 * k:
        if any(abs(k / u - 1) < 0.01 for u in (1000, 0.001, 25.4, 1 / 25.4, 10, 0.1)): fix = f"Every size is {g(k)}x the spec: a unit conversion was applied on one side. Use the request's numbers as given."
        elif any(abs(k / u - 1) < 0.01 for u in (2, 0.5)): fix = f"Every size is {g(k)}x the spec: a full size was used as a half size or radius, or the reverse."
    if not fix: fix = " ".join(f"{'XYZ'[i]} is exactly {'double' if r[i] > 1 else 'half'}: check radius vs diameter, or a two-sided extrude." if abs(r[i] - 2) < 0.005 or abs(r[i] - 0.5) < 0.0013 else f"{'XYZ'[i]} is {'too long: a feature sticks out or is offset along it' if r[i] > 1 else 'too short: a feature is missing, sunk into the body or cut away along it'}." for i in bad)
    return check("bbox", "fail", f"bbox {sizes}: " + ", ".join(f"{'XYZ'[i]} {mb[i] - sb[p[i]]:+.4g}" for i in bad), fix)

def _check_holes(sh, m):
    fs, legacy = _features(m); got = {d: [] for d in sh}; extra = []; bad, note, fix = [], [], []
    for f in fs:
        d = min(sh, key=lambda d: abs(d - f["d"]), default=None)
        (got[d] if d is not None and abs(d - f["d"]) <= _dia_tol(d, legacy) else extra).append(f)
    full_extra = [f for f in extra if f["sweep"] >= FULL]; wide_extra = [f for f in extra if WIDE < f["sweep"] < FULL]
    for d, n in sh.items():
        full = [f for f in got[d] if f["sweep"] >= FULL]; part = [f for f in got[d] if WIDE < f["sweep"] < FULL]
        if n == len(full): continue
        if n and n == len({f["line"] for f in full}):
            bad.append(f"dia {g(d)}: {len(full)} separate bore segments on {n} axes")
            fix.append("Check for coaxial blind holes or a web blocking a through cut. If the gap is intended (a hole through two walls), count each segment in the spec.")
        elif n and part and n == len(full) + len(part): note.append(f"dia {g(d)}: count {n} includes round cuts that are open on one side: {_list(part, 4)}")
        else:
            bad.append(f"dia {g(d)}: {len(full)} built, spec {n}")
            swap = next((f["d"] for f in full_extra if any(abs(f["d"] / d - u) < 0.01 for u in (2, 0.5))), None)
            fix.append(f"Dia {g(swap)} was built where {g(d)} is expected: radius and diameter are swapped (hole() takes a diameter, circle() a radius)." if swap and len(full) < n else
                f"Dia {g(d)} exists only as an open arc. A half-round cut, slot end or fillet is not a hole: leave it out of holes, or complete the bore if a full hole was requested." if not full and n and got[d] else
                f"No dia {g(d)} bore exists: the cut may miss the body (check workplane, direction, depth; prefer cutThruAll) or the boss was never drilled." if not full and n else
                f"Only {len(full)} of {n} dia {g(d)} holes are complete: check the position list for points off the body, duplicates or overlaps." if len(full) < n else
                f"More dia {g(d)} bores than the spec: check for repeated cuts or an undercounted spec.")
    if full_extra:
        ds = {}
        for f in full_extra: ds[round(f["d"], 4)] = ds.get(round(f["d"], 4), 0) + 1
        bad += [f"dia {g(d)}: {n} built, not in spec" for d, n in ds.items()]
        if not any("swapped" in x for x in fix): fix.append("Every full round bore must be in the spec: counterbores and tube bores have their own diameter entry.")
    if wide_extra: note.append(f"round cut open on one side, not in spec: {_list(wide_extra, 4)}")
    if bad: return check("holes", "fail", "holes " + "; ".join(bad), " ".join(fix))
    if note: return check("holes", "warn", "holes " + "; ".join(note))
    return check("holes", "pass", ", ".join(f"{n} x dia {g(d)}" for d, n in sorted(sh.items()) if n) or "no round holes, none expected")

def _check_positions(at, sh, m):
    fs, legacy = _features(m)
    if not any(sh.values()) and not at: return []
    if not at: return [check("hole_at", "unchecked", "spec gives no hole positions")]
    if legacy: return [check("hole_at", "unchecked", "these metrics carry no hole positions")]
    tol = min(0.1, 0.002 * max(_bbox(m))); used = set(); miss = []
    for d, ps in at.items():
        for ax, a, b in ps:
            c = [(math.hypot(f["at"][0] - a, f["at"][1] - b), i) for i, f in enumerate(fs) if i not in used and f["axis"] == ax and abs(f["d"] - d) <= _dia_tol(d) and f["sweep"] > WIDE]
            if c and min(c)[0] <= tol: used.add(min(c)[1])
            else: miss.append(f"dia {g(d)} {ax} at ({g(a)}, {g(b)})")
    if miss: return [check("hole_at", "fail", f"no hole at: {'; '.join(miss[:8])}. Measured: {_list([f for f in fs if f['sweep'] > WIDE])}",
        "Positions are measured from the center of the overall bounding box. Check the workplane origin (centered or corner, and whether it moved to a face center) and which plane the points were drawn in; if the code is right, correct hole_at.")]
    short = [f"{len([1 for d2, ps in at.items() for _ in ps if abs(d2 - d) <= _dia_tol(d)])} of {n} dia {g(d)}" for d, n in sh.items() if sum(len(ps) for d2, ps in at.items() if abs(d2 - d) <= _dia_tol(d)) < n]
    if short: return [check("hole_at", "warn", "listed positions match, but only some holes are listed: " + ", ".join(short))]
    return [check("hole_at", "pass", f"{len(used)} hole positions within {g(tol)}")]

def _check_volume(v, sb, m, earlier):
    mv = (m.get("exact") or m)["volume"]
    if v is None: return check("volume", "warn", f"spec gives no volume, so it was not checked (measured {g(mv)})")
    e = (mv - v) / v; text = f"volume measured {g(mv)} but spec {g(v)} ({100 * e:+.3g}%)"
    if abs(e) <= VOL_WARN: return check("volume", "pass", f"{g(mv)} vs spec {g(v)} ({100 * e:+.3g}%)")
    if abs(e) <= VOL_FAIL: return check("volume", "warn", text + ", inside the 2% limit but more than rounding", "A small feature (fillet, chamfer, shallow cut) may be missing on one side.")
    if sb and v > 1.001 * sb[0] * sb[1] * sb[2]: fix = "The spec volume is larger than the spec's own bounding box, so the spec arithmetic is wrong. Recompute it."
    elif earlier: fix = "This may only follow from the failures above; fix those first."
    else: fix = f"Outer size and holes agree, so look for a {'cut, pocket or shell that is missing or too shallow' if e > 0 else 'boss or wall that is missing, or a cut that is too deep'}; otherwise redo the spec volume as an arithmetic string."
    return check("volume", "fail", text, fix)

def verify(spec, m):
    """All checks for one build. m is kernel.py output; older metrics without 'exact'/'hole_features' still work."""
    if not m.get("ok"): return [check("execution", "fail", m.get("error", "exec failed"))]
    s, bad = normalize(spec); broken = {k for k, _ in bad}
    out = [check("execution", "pass", "program ran")] + _check_solids(m)
    out += [check(k, "fail", msg, "Correct this field in the JSON spec.") for k, msg in bad]
    if s["bbox"]: out.append(_check_bbox(s["bbox"], m))
    if not broken & {"holes", "spec"}: out.append(_check_holes(s["holes"], m))
    if not broken & {"hole_at", "holes", "spec"}: out += _check_positions(s["hole_at"], s["holes"], m)
    if not broken & {"volume", "spec"}: out.append(_check_volume(s["volume"], s["bbox"], m, any(c["status"] == "fail" for c in out)))
    return out

def drift(history, spec, m):
    """Did the spec move to fit the build? history = [(spec, metrics)] of earlier builds of this candidate. Returns [] or one warning.
    Often legitimate (the first spec was wrong), so it warns; it is also how a model could talk its way past the gate."""
    if not history or not m.get("ok"): return []
    a, b = normalize(history[0][0])[0], normalize(spec)[0]; ch = []
    if a["bbox"] and b["bbox"] and any(abs(x - y) > 0.002 * x for x, y in zip(sorted(a["bbox"]), sorted(b["bbox"]))): ch.append(f"bbox {[float(g(x)) for x in a['bbox']]} -> {[float(g(x)) for x in b['bbox']]}")
    ha, hb = ({d: n for d, n in x["holes"].items() if n} for x in (a, b))
    if ha != hb: ch.append(f"holes {ha} -> {hb}")
    if a["volume"] and (not b["volume"] or abs(a["volume"] - b["volume"]) > VOL_WARN * a["volume"]): ch.append(f"volume {g(a['volume'])} -> {g(b['volume']) if b['volume'] else 'dropped'}")
    if a["hole_at"] and a["hole_at"] != b["hole_at"]: ch.append("hole_at changed" if b["hole_at"] else "hole_at dropped")
    if not ch: return []
    pm = history[-1][1]; same = bool(pm.get("ok")) and all(pm.get(k) == m.get(k) for k in ("exact", "bbox", "volume", "holes"))
    return [check("spec_changed", "warn", "spec was revised between attempts: " + "; ".join(ch) + (". The geometry did not change, only the spec did" if same else ""), "Compare the final spec with your request.")]

def export_checks(files):
    """Checks for the read-back of each exported file (kernel.py export())."""
    if not files: return [check("export", "fail", "no files were exported")]
    out = []
    for k, f in files.items():
        if not f["ok"]: out.append(check(f"export_{k}", "fail", f"{k.upper()} export: " + "; ".join(f["issues"])))
        elif f.get("watertight") is False: out.append(check(f"export_{k}", "warn", f"{k.upper()} mesh is not watertight", "Slice or repair-check the STL before printing; the STEP file is the reference."))
        else: out.append(check(f"export_{k}", "pass", f"{k.upper()} re-read and matches the solid"))
    return out

# --- retry message --------------------------------------------------------------------------------------------------
def feedback(checks, m, hint="", repeated=False):
    bad = [c for c in checks if c["status"] == "fail"]; warn = [c for c in checks if c["status"] == "warn"]
    L = ["Verification failed:"] + [f"- {c['detail']}" + (f" | {c['fix']}" if c["fix"] else "") for c in bad]
    if hint: L.append("Hint: " + hint)
    if m.get("ok"):
        good = [c["name"] for c in checks if c["status"] == "pass" and c["name"] != "execution"]
        if good: L.append("Already correct, keep: " + ", ".join(good) + ".")
        if warn: L.append("Also check: " + "; ".join(c["detail"] for c in warn) + ".")
        L.append(f"Measured: bbox {[float(g(x)) for x in _bbox(m)]}, volume {g((m.get('exact') or m)['volume'])}, solids {m['solids']}, round bores: {_list([f for f in _features(m)[0] if f['sweep'] > WIDE])}.")
        L.append("Re-read the request and decide whether the code or the spec is wrong, then fix only that side. Do not copy measured values into the spec or drop a field to make the check pass.")
    if repeated: L.append("This is the same failure as your previous attempt, so that change did not address it. Use a different construction, or recompute the spec.")
    return "\n".join(L + ["Resend both blocks."])

# --- report ---------------------------------------------------------------------------------------------------------
def build_report(prompt, spec, code, m, checks, attempts=(), fallback=False):
    st = {c["status"] for c in checks}
    verdict = "unverified_fallback" if fallback else "failed" if "fail" in st or not checks else "passed_with_warnings" if "warn" in st else "passed"
    keep = ("bbox", "bbox_min", "volume", "solids", "valid", "faces", "face_types", "voids", "hole_features", "exact", "pieces")
    return {"report_version": 1, "prompt": prompt, "verdict": verdict, "spec": spec, "checks": checks, "measured": {k: m[k] for k in keep if k in m} if m.get("ok") else None,
        "export": m.get("export"), "attempts": list(attempts), "not_covered": NOT_COVERED, "program": code}
def render(rep):
    """Plain-text summary for the terminal."""
    mark = {"pass": "ok  ", "warn": "WARN", "fail": "FAIL", "unchecked": "--  "}
    L = ["Verification: " + {"passed": "PASSED", "passed_with_warnings": "PASSED WITH WARNINGS", "failed": "FAILED", "unverified_fallback": "NOT VERIFIED (best program that ran, exported for inspection only)"}[rep["verdict"]]]
    L += [f"  {mark[c['status']]} {c['name']:<15} {c['detail']}" for c in rep["checks"]]
    for k, f in (rep["export"] or {}).items():
        if f.get("bytes"): L.append(f"  file {f['path']} ({f['bytes']} bytes)")
    return "\n".join(L + ["  Not covered: " + "; ".join(rep["not_covered"]) + "."])
def write_report(rep, path):
    with open(path, "w") as f: json.dump(rep, f, indent=1)
