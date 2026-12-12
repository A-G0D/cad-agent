Deliberately wrong sample for `python agent.py --check examples/plate_wrong_position.md`: size, hole count and volume all agree with the spec, but the
holes are 8 mm from the long edges instead of 5. Only `hole_at` should fail, with exit code 1.

```json
{"bbox":[60,30,5],"holes":{"4":4},"volume":"60*30*5 - 4*pi*2**2*5","solids":1,"hole_at":{"4":[["Z",-25,-10],["Z",25,-10],["Z",-25,10],["Z",25,10]]}}
```
```python
import cadquery as cq
result = (cq.Workplane("XY").box(60, 30, 5)
          .faces(">Z").workplane().rect(50, 14, forConstruction=True).vertices().hole(4))
```
