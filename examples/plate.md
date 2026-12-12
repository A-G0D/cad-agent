Hand-written sample reply for `python agent.py --check examples/plate.md` (no model call).

```json
{"bbox":[60,30,5],"holes":{"4":4},"volume":"60*30*5 - 4*pi*2**2*5","solids":1,"hole_at":{"4":[["Z",-25,-10],["Z",25,-10],["Z",-25,10],["Z",25,10]]}}
```
```python
import cadquery as cq
result = (cq.Workplane("XY").box(60, 30, 5)
          .faces(">Z").workplane().rect(50, 20, forConstruction=True).vertices().hole(4))
```
