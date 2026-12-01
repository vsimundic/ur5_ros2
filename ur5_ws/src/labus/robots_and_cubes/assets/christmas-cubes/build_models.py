"""Build the editable FreeCAD bodies and printable STL files."""

import json
from pathlib import Path

import FreeCAD as App
import MeshPart
import Part
import Sketcher


CUBE_SIZE = 50.0
MOTIF_SPAN = 35.0
RELIEF_HEIGHT = 2.5


def build_motif(motif, output: Path) -> None:
    """Create one solid from an editable box, outline sketch, and relief pad."""
    doc = App.newDocument('ChristmasCube')
    try:
        doc.Label = motif['name']
        body = doc.addObject('PartDesign::Body', 'ChristmasCube')
        body.Label = motif['name']

        base = body.newObject('PartDesign::AdditiveBox', 'Base')
        base.Label = 'Baza kocke'
        base.Length = CUBE_SIZE
        base.Width = CUBE_SIZE
        base.Height = CUBE_SIZE

        outline = body.newObject('Sketcher::SketchObject', 'Outline')
        outline.Label = 'Obris motiva'
        outline.setExpression('Placement.Base.x', 'Base.Length / 2')
        outline.setExpression('Placement.Base.y', 'Base.Width / 2')
        outline.setExpression('Placement.Base.z', 'Base.Height')

        coordinates = motif['points']
        xs, ys = zip(*coordinates)
        scale = MOTIF_SPAN / max(max(xs) - min(xs), max(ys) - min(ys))
        center_x = (max(xs) + min(xs)) / 2
        center_y = (max(ys) + min(ys)) / 2
        vertices = [
            App.Vector((x - center_x) * scale, (center_y - y) * scale, 0)
            for x, y in coordinates
        ]
        segments = list(zip(vertices, vertices[1:] + vertices[:1]))
        outline.addGeometry([Part.LineSegment(start, end) for start, end in segments], False)
        outline.addConstraint([
            Sketcher.Constraint('Coincident', index, 2, (index + 1) % len(segments), 1)
            for index in range(len(segments))
        ])

        pad = body.newObject('PartDesign::Pad', 'Relief')
        pad.Label = 'Reljef'
        pad.Profile = outline
        pad.Length = RELIEF_HEIGHT
        doc.recompute()
        if App.GuiUp:
            base.Visibility = False
            outline.Visibility = False
            body.Visibility = True

        shape = body.Shape
        if not shape.isValid() or len(shape.Solids) != 1:
            raise ValueError(f"{motif['name']} did not produce one valid solid")
        mesh = MeshPart.meshFromShape(
            Shape=shape, LinearDeflection=0.05, AngularDeflection=0.1, Relative=False,
        )
        if not mesh.isSolid() or mesh.countComponents() != 1 or mesh.hasNonManifolds():
            raise ValueError(f"{motif['name']} did not produce one watertight mesh")

        filename = motif['file']
        doc.saveAs(str(output / 'cad' / f'{filename}.FCStd'))
        mesh.write(str(output / 'stl' / f'{filename}.stl'))
        print(f'{filename} · {mesh.CountFacets} STL triangles')
    finally:
        App.closeDocument(doc.Name)


def main() -> None:
    """Read the same silhouettes shown by the app and export all five models."""
    output = Path(__file__).resolve().parent
    source = output.parents[1] / 'web' / 'robots_and_cubes_web' / 'src' / 'christmas.json'
    motifs = json.loads(source.read_text(encoding='utf-8'))['motifs']
    for directory in ('cad', 'stl'):
        (output / directory).mkdir(exist_ok=True)
    for motif in motifs.values():
        build_motif(motif, output)


if __name__ == '__main__':
    main()
