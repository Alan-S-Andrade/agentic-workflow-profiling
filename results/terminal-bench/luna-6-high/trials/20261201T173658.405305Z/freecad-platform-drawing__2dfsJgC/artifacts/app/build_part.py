"""Parametric reconstruction of the round platform housing from the supplied drawing.
All dimensions are millimetres.  The side elevations suggest a 29.9 mm round
platform, 10.1 mm platform thickness, 14.85 mm housing diameter, and 34.65 mm
overall height.  The detail callout indicates a 3 mm axial recess; the small
central bore is interpreted as 4.8 mm and the four repeated fixing holes as 3 mm.
"""
import os
import FreeCAD as App
import Part
import Sketcher

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "part.FCStd")

# Dimension readings from the drawing
PLATFORM_D = 29.9
PLATFORM_T = 10.1
OVERALL_H = 34.65
HOUSING_D = 14.85
HOUSING_H = OVERALL_H - PLATFORM_T
CENTER_BORE_D = 4.8
COUNTERBORE_D = 10.1
COUNTERBORE_DEPTH = 3.0
FIXING_HOLE_D = 3.0
FIXING_HOLE_COUNT = 4
EDGE_RADIUS = 0.30
BOLT_CIRCLE_R = 11.2

# Start from a clean document, also making the script safe to rerun.
try:
    old = App.getDocument("RoundPlatformHousing")
    if old:
        App.closeDocument(old.Name)
except Exception:
    pass

doc = App.newDocument("RoundPlatformHousing", "Round platform housing")
body = doc.addObject("PartDesign::Body", "PlatformHousing")
body.Label = "Round platform housing"


def circle_sketch(name, label, z, circles):
    """Create an XY sketch at z. circles = [(x,y,r), ...]."""
    sk = doc.addObject("Sketcher::SketchObject", name)
    sk.Label = label
    body.addObject(sk)
    sk.Placement = App.Placement(App.Vector(0, 0, z), App.Rotation())
    for x, y, r in circles:
        i = sk.addGeometry(Part.Circle(App.Vector(x, y, 0),
                                       App.Vector(0, 0, 1), r), False)
        # Expose the design radii as sketch constraints where possible.
        try:
            sk.addConstraint(Sketcher.Constraint("Radius", i, r))
        except Exception:
            pass
    doc.recompute()
    return sk

# Central housing stem.  It meets the platform across a full circular face.
stem_profile = circle_sketch(
    "HousingProfile", "Housing profile (Ø14.85)", 0.0,
    [(0.0, 0.0, HOUSING_D / 2.0)])
stem_pad = body.newObject("PartDesign::Pad", "HousingPad")
stem_pad.Label = "Cylindrical housing, 24.55 mm"
stem_pad.Profile = stem_profile
stem_pad.Length = HOUSING_H
stem_pad.ReferenceAxis = (stem_profile, ["N_Axis"])
stem_pad.Reversed = False
stem_pad.Midplane = False
doc.recompute()
stem_profile.Visibility = False

# Round platform at the upper end of the housing; the overall height is 34.65.
platform_profile = circle_sketch(
    "PlatformProfile", "Platform profile (Ø29.9)", HOUSING_H,
    [(0.0, 0.0, PLATFORM_D / 2.0)])
platform_pad = body.newObject("PartDesign::Pad", "PlatformPad")
platform_pad.Label = "Round platform, 10.1 mm thick"
platform_pad.Profile = platform_profile
platform_pad.Length = PLATFORM_T
platform_pad.ReferenceAxis = (platform_profile, ["N_Axis"])
platform_pad.Reversed = False
platform_pad.Midplane = False
doc.recompute()
stem_pad.Visibility = False
platform_profile.Visibility = False

# Axial bore and four equally spaced fixing holes in the platform.
# The 3 mm fixing-hole diameter is an interpretation of the small repeated
# detail; the fourfold pattern is consistent with the plan view.
fix_r = PLATFORM_D / 2.0 - BOLT_CIRCLE_R
holes = [(0.0, 0.0, CENTER_BORE_D / 2.0)]
import math
for j in range(FIXING_HOLE_COUNT):
    a = 2.0 * math.pi * j / FIXING_HOLE_COUNT + math.pi / 4.0
    holes.append((BOLT_CIRCLE_R * math.cos(a),
                  BOLT_CIRCLE_R * math.sin(a), FIXING_HOLE_D / 2.0))
hole_sketch = circle_sketch(
    "BoreAndFixingHoles", "Axial bore and 4 fixing holes", OVERALL_H, holes)
hole_pocket = body.newObject("PartDesign::Pocket", "ThroughHoles")
hole_pocket.Label = "Through bore and fixing holes"
hole_pocket.Profile = hole_sketch
hole_pocket.Length = OVERALL_H + 0.5
hole_pocket.Reversed = False
hole_pocket.Midplane = False
doc.recompute()
platform_pad.Visibility = False
hole_sketch.Visibility = False

# Counterbore in the platform face, 3 mm axial depth (Detail A).
cb_sketch = circle_sketch(
    "CounterboreProfile", "Counterbore profile (Ø10.1)", OVERALL_H,
    [(0.0, 0.0, COUNTERBORE_D / 2.0)])
cb_pocket = body.newObject("PartDesign::Pocket", "AxialCounterbore")
cb_pocket.Label = "Axial recess, 3 mm deep"
cb_pocket.Profile = cb_sketch
cb_pocket.Length = COUNTERBORE_DEPTH
cb_pocket.Reversed = False
cb_pocket.Midplane = False
doc.recompute()
hole_pocket.Visibility = False
cb_sketch.Visibility = False

# Apply the small R0.30 edge treatment to the exposed outer platform rim and
# stem/platform junction.  Select only circular edges of those radii/heights.
edge_names = []
try:
    for idx, edge in enumerate(cb_pocket.Shape.Edges, 1):
        curve = edge.Curve
        if not hasattr(curve, "Radius"):
            continue
        rad = float(curve.Radius)
        if abs(rad - PLATFORM_D / 2.0) > 1e-5 and abs(rad - HOUSING_D / 2.0) > 1e-5:
            continue
        zs = [v.Point.z for v in edge.Vertexes]
        if not zs:
            continue
        # Top and bottom platform rims, plus the shoulder at the stem root.
        if (all(abs(z - HOUSING_H) < 1e-5 for z in zs) or
            all(abs(z - OVERALL_H) < 1e-5 for z in zs)):
            edge_names.append("Edge%d" % idx)
except Exception:
    edge_names = []

final_feature = cb_pocket
if edge_names:
    try:
        fillet = body.newObject("PartDesign::Fillet", "PlatformEdgeRounds")
        fillet.Label = "R0.30 platform edge rounds"
        fillet.Base = (cb_pocket, edge_names)
        fillet.Radius = EDGE_RADIUS
        doc.recompute()
        if (not fillet.Shape.isNull() and fillet.Shape.isValid()
                and len(fillet.Shape.Solids) == 1):
            final_feature = fillet
            cb_pocket.Visibility = False
        else:
            body.removeObject(fillet)
            doc.removeObject(fillet.Name)
            doc.recompute()
    except Exception:
        try:
            body.removeObject(fillet)
            doc.removeObject(fillet.Name)
            doc.recompute()
        except Exception:
            pass
        final_feature = cb_pocket

body.Tip = final_feature
doc.recompute()

# Ensure visibility and a healthy single-solid result before saving.
for obj in body.Group:
    if hasattr(obj, "Visibility"):
        obj.Visibility = (obj == final_feature)
shape = final_feature.Shape
if shape.isNull() or not shape.isValid():
    raise RuntimeError("Final PartDesign feature has an invalid shape")
if len(shape.Solids) != 1:
    raise RuntimeError("Expected exactly one solid; found %d" % len(shape.Solids))

doc.recompute()
doc.saveAs(OUT)
print("SAVED", OUT)
print("TIP", final_feature.Name, final_feature.Label)
print("SOLIDS", len(shape.Solids), "VOLUME", shape.Volume)
print("BOUNDS", shape.BoundBox)
print("BODY_OBJECTS", [(o.Name, o.TypeId) for o in body.Group])
