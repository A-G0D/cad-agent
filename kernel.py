# Persistent CadQuery worker: JSON lines in/out. Pre-imports cq once (1.25s) so each exec costs ~10ms.
import sys, os, re, json, math, struct, hashlib, time
import cadquery as cq
from OCP.BRepAdaptor import BRepAdaptor_Surface

def _hole_features(cyls, mid, size):
    """Concave cylinder faces -> bores. Faces on one axis with one radius are joined where they touch along the axis, so a bore split
    into faces counts once and two blind holes on one axis count twice. sweep = widest closed fraction of the circle at any depth
    (1 = full hole, 0.5 = slot end or arch, 0.25 = inside corner fillet)."""
    eps = max(1e-5 * size, 1e-7); lines = []
    for r, p, d, v0, v1, sw in cyls:
        k = max(range(3), key=lambda i: round(abs(d[i]), 6)); s = -1 if d[k] < 0 else 1
        t = sum(a * b for a, b in zip(p, d)); foot = [a - t * b for a, b in zip(p, d)]  # axis point nearest the origin
        d = [s * x for x in d]; lo, hi = sorted((s * (t + v0), s * (t + v1)))
        ln = next((l for l in lines if abs(l[0] - r) <= eps and max(abs(a - b) for a, b in zip(l[1], foot)) <= eps and max(abs(a - b) for a, b in zip(l[2], d)) <= 1e-5), None)
        if ln is None: ln = (r, foot, d, []); lines.append(ln)
        ln[3].append((lo, hi, sw))
    out = []
    for n, (r, foot, d, iv) in enumerate(lines):
        segs = []
        for lo, hi, sw in sorted(iv):
            if segs and lo <= segs[-1][1] + eps: segs[-1][1] = max(segs[-1][1], hi); segs[-1][2].append((lo, hi, sw))
            else: segs.append([lo, hi, [(lo, hi, sw)]])
        k = max(range(3), key=lambda i: abs(d[i])); straight = abs(d[k]) > 1 - 1e-9
        for lo, hi, fs in segs:
            cuts = sorted({x for f in fs for x in f[:2]})
            peak = max((sum(f[2] for f in fs if f[0] < (a + b) / 2 < f[1]) for a, b in zip(cuts, cuts[1:]) if b - a > eps), default=0)
            c = [f + (lo + hi) / 2 * x - m for f, x, m in zip(foot, d, mid)]  # bore center, relative to the bbox center
            out.append({"d": round(2 * r, 6), "axis": "XYZ"[k] if straight else [round(x, 4) for x in d], "at": [round(c[i], 6) for i in range(3) if not straight or i != k],
                "depth": round(hi - lo, 6), "sweep": round(min(1.0, peak / (2 * math.pi)), 3), "line": n})
    return sorted(out, key=lambda f: (f["d"], f["line"]))

def metrics(r):
    sol = r.val() if isinstance(r, cq.Workplane) else r
    shapes = r.vals() if isinstance(r, cq.Workplane) else [r]
    comp = cq.Compound.makeCompound(shapes) if len(shapes) > 1 else sol
    bb = comp.BoundingBox()
    holes, types, cyls = {}, {}, []
    faces = comp.Faces()  # wrapping faces costs ~3 ms; do it once
    for f in faces:
        kind = f.geomType(); types[kind] = types.get(kind, 0) + 1
        if kind != "CYLINDER": continue
        # hole = cylinder whose axis point lies outside material
        surf = BRepAdaptor_Surface(f.wrapped); cyl = surf.Cylinder()  # CadQuery 2.8 _geomAdaptor() can return a trimmed surface without .Cylinder()
        r_, loc, axis = cyl.Radius(), cyl.Location(), cyl.Axis().Direction()
        ap = cq.Vector(loc.X(), loc.Y(), loc.Z())
        ad = cq.Vector(axis.X(), axis.Y(), axis.Z())
        # project face center onto axis for a point on the axis
        sp = f.positionAt(0.5, 0.5); n = f.normalAt(sp)
        t = (sp - ap).dot(ad); p = ap + ad * t
        outside = n.dot(p - sp) > 0  # normal points toward axis => concave => hole
        if outside:
            k = round(2 * r_, 2); holes.setdefault(k, set()).add((round(ap.x, 1), round(ap.y, 1), round(ap.z, 1), round(abs(ad.x), 1), round(abs(ad.y), 1), round(abs(ad.z), 1)))
            cyls.append((r_, (ap.x, ap.y, ap.z), (ad.x, ad.y, ad.z), surf.FirstVParameter(), surf.LastVParameter(), abs(surf.LastUParameter() - surf.FirstUParameter())))
    lens, low = [bb.xlen, bb.ylen, bb.zlen], [bb.xmin, bb.ymin, bb.zmin]; solids = comp.Solids(); vol = comp.Volume()
    m = {"ok": True, "valid": bool(comp.isValid()), "solids": len(solids), "volume": round(vol, 3),
         "bbox": [round(x, 3) for x in lens], "bbox_min": [round(x, 3) for x in low],
         "faces": len(faces), "holes": {str(d): len(v) for d, v in sorted(holes.items())},
         # below: full precision for verify.py (the fields above are rounded in mm and lose sub-millimetre parts) and report detail
         "exact": {"bbox": lens, "bbox_min": low, "volume": vol}, "face_types": types, "voids": max(0, len(comp.Shells()) - len(solids)) if solids else 0,
         "hole_features": _hole_features(cyls, [a + b / 2 for a, b in zip(low, lens)], max(lens))}
    if len(solids) > 1: m["pieces"] = [{"volume": s.Volume(), "center": list(s.Center().toTuple())} for s in solids[:5]]
    return m, comp

def _read_step(path):
    v = cq.importers.importStep(path).vals(); c = cq.Compound.makeCompound(v) if len(v) > 1 else v[0]; bb = c.BoundingBox()
    return {"solids": len(c.Solids()), "volume": c.Volume(), "bbox": [bb.xlen, bb.ylen, bb.zlen]}
def _read_stl(path):
    data = open(path, "rb").read(); n = struct.unpack_from("<I", data, 80)[0] if len(data) >= 84 else -1
    if len(data) == 84 + 50 * n: tris = [(t[3:6], t[6:9], t[9:12]) for t in struct.iter_unpack("<12fH", data[84:])]
    else:
        v = [tuple(map(float, x.split())) for x in re.findall(r"vertex\s+(\S+\s+\S+\s+\S+)", data.decode("ascii", "ignore"))]; tris = list(zip(v[::3], v[1::3], v[2::3]))
    if not tris: raise ValueError("no triangles")
    o = tris[0][0]; vol = 0.0; edges = {}
    for a, b, c in tris:
        x, y, z = ([q - w for q, w in zip(p, o)] for p in (a, b, c))
        vol += x[0] * (y[1] * z[2] - y[2] * z[1]) - x[1] * (y[0] * z[2] - y[2] * z[0]) + x[2] * (y[0] * z[1] - y[1] * z[0])
        if a == b or b == c or a == c: continue  # collapsed triangle: its edges cancel
        for e in ((a, b), (b, c), (c, a)): edges[e] = edges.get(e, 0) + 1
    pts = [p for t in tris for p in t]
    return {"triangles": len(tris), "volume": vol / 6, "bbox": [max(p[i] for p in pts) - min(p[i] for p in pts) for i in range(3)],
            "watertight": all(edges.get((b, a)) == k for (a, b), k in edges.items())}

def export(comp, out, m):
    """Write out.step and out.stl, then read each back and compare with the solid that was measured. Errors are reported per file, not raised."""
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True); files = {}; ex = m["exact"]; big = max(ex["bbox"])
    for kind, read, ltol, vtol in (("step", _read_step, 1e-3, 1e-3), ("stl", _read_stl, 5e-3, 3e-2)):  # STL is a chordal approximation
        path = f"{out}.{kind}"; f = files[kind] = {"path": path, "ok": False, "written": False, "issues": []}
        try:
            cq.exporters.export(cq.Workplane(obj=comp), path); raw = open(path, "rb").read()
            f.update(written=True, bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest()); f.update(read(path))
            if f.get("solids", m["solids"]) != m["solids"]: f["issues"].append(f"file has {f['solids']} solids, part has {m['solids']}")
            if any(abs(a - b) > ltol * big for a, b in zip(f["bbox"], ex["bbox"])): f["issues"].append(f"file bbox {[round(x, 4) for x in f['bbox']]} differs from part {[round(x, 4) for x in ex['bbox']]}")
            if abs(f["volume"] - ex["volume"]) > vtol * abs(ex["volume"]): f["issues"].append(f"file volume {f['volume']:.6g} differs from part {ex['volume']:.6g}")
            f["ok"] = not f["issues"]
        except Exception as e: f["issues"].append(f"{type(e).__name__}: {e}"[:300])
    return files

def run(code, out=None):
    t = time.perf_counter(); g = {"cq": cq, "math": math}
    exec(code, g)
    r = g.get("result")
    if r is None: return {"ok": False, "error": "no `result` variable"}
    m, comp = metrics(r)
    if out:
        m["export"] = export(comp, out, m); lost = [f"{k}: {'; '.join(f['issues'])}" for k, f in m["export"].items() if not f["written"]]
        if lost: return {"ok": False, "error": ("export failed, " + " | ".join(lost))[:400], "export": m["export"]}
    m["exec_s"] = round(time.perf_counter() - t, 4); return m

if __name__ == "__main__":
    # Keep the protocol on a private copy of stdout; anything the program or OCCT prints to fd 1 is dropped instead of corrupting it.
    proto = os.fdopen(os.dup(1), "w"); os.dup2(os.open(os.devnull, os.O_WRONLY), 1)
    print("ready", file=proto, flush=True)
    for line in sys.stdin:
        req = json.loads(line)
        try: res = run(req["code"], req.get("out"))
        except (Exception, SystemExit) as e: res = {"ok": False, "error": f"{type(e).__name__}: {e}"[:400]}
        print(json.dumps(res), file=proto, flush=True)
