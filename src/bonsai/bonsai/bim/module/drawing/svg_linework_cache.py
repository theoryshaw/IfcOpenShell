# Bonsai - OpenBIM Blender Add-on
# Copyright (C) 2026
# SPDX-License-Identifier: GPL-3.0-or-later
# This file was generated with the assistance of an AI coding tool.

"""Used by the hidden Blender to only redo the part of a drawing's linework that an edit affects.

The shapes of elements that didn't change are kept. Hidden lines are only removed again around what did
change: an element can't show or hide anything outside of the area it takes up on the page, before and
after the edit. Whenever something about this isn't certain, everything is redone.
"""

import ast
import copy
import multiprocessing
from collections import defaultdict
from collections.abc import Callable, Iterable
from typing import Any, Optional

import ifcopenshell
import ifcopenshell.geom
import numpy as np
import shapely
from lxml import etree

SVG = "{http://www.w3.org/2000/svg}"
IFC = "{http://www.ifcopenshell.org/ns}"
MARGIN = 0.537  # On the page, in mm. Not round, so it's unlikely to coincide with linework.
TOLERANCE = 0.05  # Shapes are approximated by a mesh to find out where they are.
MAX_SHARE = 0.7  # Of elements to redo. Above this, redoing everything is about as fast.

Box = tuple[float, float, float, float]


class Uncertain(Exception):
    """The linework can't be updated in part."""


class Shape:
    def __init__(self, key: tuple, element: Any, iterator: Any):
        self.key = key
        self.id: int = element.id
        self.element = element
        self.iterator = iterator  # It owns the element.
        self.verts: Optional[np.ndarray] = None  # In model coordinates.
        self.has_verts = False
        self.view: Any = None  # Which view this was last checked against, and whether it's in it.
        self.is_in_view = False


class ShapeCache:
    def __init__(self):
        self.shapes: dict[tuple, dict[int, Optional[Shape]]] = {}
        self.by_element: dict[int, Shape] = {}  # By the Python id of what the iterator returned.
        self.order: dict[tuple, dict[int, int]] = {}  # Of creation. It decides what is drawn on top.

    def invalidate(self, ids: Iterable[int]) -> None:
        ids = set(ids)
        for shapes in self.shapes.values():
            for element_id in ids.intersection(shapes):
                if shape := shapes.pop(element_id):
                    self.by_element.pop(id(shape.element), None)

    def clear(self) -> None:
        self.shapes, self.by_element, self.order = {}, {}, {}

    def get(self, key: tuple, elements: Iterable[Any], iterate: Callable[[set[Any]], Any]) -> list[Any]:
        """Get shapes, using an iterator to create those that aren't known yet."""
        shapes = self.shapes.pop(key, {})
        self.shapes[key] = shapes  # Most recently used last.
        order = self.order.setdefault(key, {})
        elements = list(elements)
        if missing := {e for e in elements if e.id() not in shapes}:
            shapes.update(dict.fromkeys(e.id() for e in missing))  # Not everything has a shape.
            iterator = iterate(missing)
            for element in iterator:
                shape = Shape(key, element, iterator)
                shapes[shape.id] = shape
                self.by_element[id(element)] = shape
                order.setdefault(shape.id, len(order))
        found = [shape for e in elements if (shape := shapes[e.id()])]
        return [shape.element for shape in sorted(found, key=lambda shape: order[shape.id])]

    def trim(self, limit: int = 16) -> None:
        """Forget the shapes of drawings that haven't been used for a while."""
        while len(self.shapes) > limit:
            key = next(iter(self.shapes))
            self.order.pop(key, None)
            for shape in self.shapes.pop(key).values():
                if shape:
                    self.by_element.pop(id(shape.element), None)


def load_verts(file: ifcopenshell.file, shapes: Iterable[Shape]) -> None:
    """Find out where shapes are. Openings are left out, as those only make a shape smaller."""
    groups = defaultdict(dict)
    for shape in shapes:
        if not shape.has_verts:
            shape.has_verts = True
            groups[shape.key[:2]][shape.id] = shape
    for (context, offset), group in groups.items():
        settings = ifcopenshell.geom.settings()
        settings.set("dimensionality", ifcopenshell.ifcopenshell_wrapper.CURVES_SURFACES_AND_SOLIDS)
        settings.set("use-world-coords", True)
        settings.set("disable-opening-subtractions", True)
        settings.set("context-ids", list(context))
        if any(offset):
            settings.set("model-offset", offset)
        elements = [file.by_id(i) for i in group]
        for element in ifcopenshell.geom.iterator(settings, file, multiprocessing.cpu_count(), include=elements):
            verts = np.frombuffer(element.geometry.verts_buffer, dtype=np.float64).reshape(-1, 3)
            if len(verts):
                group[element.id].verts = verts.copy()


class Projection:
    """Converts model coordinates to the page, like the serialiser did."""

    def __init__(self, section: Any, is_mirrored: bool):
        try:
            self.source = (section.get(f"{IFC}plane"), section.get(f"{IFC}matrix3"), is_mirrored)
            self.inverse = np.linalg.inv(np.array(ast.literal_eval(self.source[0])))
            matrix = np.array(ast.literal_eval(self.source[1]))
        except (ValueError, SyntaxError, np.linalg.LinAlgError) as error:
            raise Uncertain("unknown projection") from error
        self.scale = np.array((matrix[0, 0], matrix[1, 1] * (1 if is_mirrored else -1)))
        self.offset = matrix[:2, 2]

    def get_box(self, shape: Shape) -> Optional[Box]:
        if shape.verts is None:
            return None
        local = shape.verts @ self.inverse[:3, :3].T + self.inverse[:3, 3]
        page = local[:, :2] * self.scale + self.offset
        return (*(page.min(axis=0) - TOLERANCE), *(page.max(axis=0) + TOLERANCE))


def get_section(root: Any) -> Any:
    sections = root.findall(f"{SVG}g")
    if len(sections) != 1:
        raise Uncertain("not a single section")
    return sections[0]


def is_projection(group: Any) -> bool:
    return "projection" in group.get("class", "").split()


def parse_path(path: Any) -> list[list[tuple[float, float]]]:
    lines = []
    for command in path.get("d", "").split():
        letter, _, rest = command[0], None, command[1:]
        if letter not in "ML":
            raise Uncertain("not only straight lines")
        x, y = rest.split(",")
        if letter == "M":
            lines.append([])
        lines[-1].append((float(x), float(y)))
    return lines


def get_lines(groups: Iterable[Any]) -> list[list[tuple[float, float]]]:
    lines = []
    for group in groups:
        for path in group:
            if path.tag != f"{SVG}path" or set(path.keys()) != {"d"}:
                raise Uncertain("linework has more than paths")
            lines.extend(parse_path(path))
    return lines


def split_lines(lines: list[list[tuple[float, float]]], region: Any, is_inside: bool) -> tuple[list, list]:
    """Get the parts of lines in or out of a region: those kept as they are, and those that were cut."""
    kept, cut = [], []
    if not lines:
        return kept, cut
    geometry = [shapely.LineString(line) if len(line) > 1 else shapely.Point(line[0]) for line in lines]
    is_within, is_touching = shapely.covers(region, geometry), shapely.intersects(region, geometry)
    for line, geom, within, touching in zip(lines, geometry, is_within, is_touching):
        if within or not touching:
            if bool(within) == is_inside:
                kept.append(line)
            continue
        part = geom.intersection(region) if is_inside else geom.difference(region)
        for piece in shapely.get_parts(part):
            if isinstance(piece, shapely.LineString) and piece.length > 1e-6:
                cut.append([tuple(c) for c in piece.coords])
    return kept, cut


def join_lines(outside: list, inside: list) -> list:
    """Join lines that were cut where they entered the region, if they're each other's continuation."""

    def get_direction(line, is_end):
        (x0, y0), (x1, y1) = line[-2:] if is_end else (line[1], line[0])
        length = np.hypot(x1 - x0, y1 - y0)
        return ((x1 - x0) / length, (y1 - y0) / length) if length else (0.0, 0.0)

    lines = [list(line) for line in outside]
    for piece in inside:
        piece = list(piece)
        # It may continue at both ends.
        for _ in range(2):
            for i, line in enumerate(lines):
                match = None
                for line_end in (True, False):
                    for piece_end in (True, False):
                        a, b = line[-1 if line_end else 0], piece[-1 if piece_end else 0]
                        if abs(a[0] - b[0]) > 1e-4 or abs(a[1] - b[1]) > 1e-4:
                            continue
                        u, v = get_direction(line, line_end), get_direction(piece, piece_end)
                        if u[0] * v[0] + u[1] * v[1] < -0.9999:
                            match = (line_end, piece_end)
                if match:
                    first = line if match[0] else line[::-1]
                    second = piece[::-1] if match[1] else piece
                    piece = first[:-1] + second[1:]
                    del lines[i]
                    break
            else:
                break
        lines.append(piece)
    return lines


def merge(
    old_root: Any, new_root: Any, region: Any, changed: set[str], redone: set[str], order: Iterable[str] = ()
) -> Any:
    """Combine a drawing's previous linework with that of the elements in or near the changed region.

    :param changed: GlobalIds of elements that changed, including any that were added or removed.
    :param redone: GlobalIds of every element in the new linework.
    :param order: GlobalIds in the order that elements are drawn in.
    """
    root = copy.deepcopy(old_root)
    section, new_section = get_section(root), get_section(new_root)
    if any(section.get(a) != new_section.get(a) for a in (f"{IFC}plane", f"{IFC}matrix3")):
        raise Uncertain("the projection changed")
    old_groups, new_groups = defaultdict(list), defaultdict(list)
    for groups, parent in ((old_groups, section), (new_groups, new_section)):
        for group in parent:
            guid = group.get(f"{IFC}guid")
            if guid is None:
                raise Uncertain("linework of an unknown element")
            groups[guid, is_projection(group)].append(group)

    for key in old_groups.keys() | new_groups.keys():
        guid, is_projected = key
        old, new = old_groups.get(key, []), new_groups.get(key, [])
        if guid in changed:
            for group in old:
                section.remove(group)
            section.extend(new)
            continue
        if guid not in redone or not is_projected:
            continue
        old_lines, new_lines = get_lines(old), get_lines(new)
        kept_outside, cut_outside = split_lines(old_lines, region, is_inside=False)
        kept_inside, cut_inside = split_lines(new_lines, region, is_inside=True)
        if len(kept_outside) == len(old_lines) and not kept_inside and not cut_inside:
            continue
        lines = kept_outside + kept_inside + join_lines(cut_outside, cut_inside)
        group = (old or new)[0]
        if not old:
            section.append(group)
        for other in old[1:]:
            section.remove(other)
        for path in list(group):
            group.remove(path)
        for line in lines:
            d = " ".join(f"{'L' if i else 'M'}{x!r},{y!r}" for i, (x, y) in enumerate(line))
            path = etree.SubElement(group, f"{SVG}path")
            path.set("d", d)
            path.tail = "\n"
        if not lines:
            section.remove(group)
    positions = {guid: i for i, guid in reversed(list(enumerate(order)))}
    section[:] = sorted(section, key=lambda g: (is_projection(g), positions.get(g.get(f"{IFC}guid"), len(positions))))
    return root


class Linework:
    """A drawing's linework as it came out of the serialiser, and the shapes that went into it."""

    def __init__(self, signature: Any, shapes: dict[tuple, Shape], root: Any, guids: dict[int, str]):
        self.signature = signature
        self.shapes = shapes
        self.root = root
        self.guids = guids


class Serialiser:
    """Stands in for the real serialiser, to decide what to give it once everything is known."""

    def __init__(
        self,
        cache: "LineworkCache",
        file: ifcopenshell.file,
        signature: Any,
        camera_id: int,
        create: Callable[[], tuple],
    ):
        self.cache = cache
        self.file = file
        self.signature = signature
        self.camera_id = camera_id
        self.create = create
        self.real, self.buffer = create()
        self.shapes: dict[tuple, Shape] = {}
        self.unknown: list[Any] = []

    def setFile(self, file: ifcopenshell.file) -> None:
        self.real.setFile(file)

    def write(self, element: Any) -> None:
        if shape := self.cache.shapes.by_element.get(id(element)):
            self.shapes[shape.key, shape.id] = shape
        else:
            self.unknown.append(element)
            self.real.write(element)

    def finalize(self) -> None:
        self.old = self.cache.linework.get(self.camera_id)
        try:
            self.plan = self.get_plan()
        except Uncertain as reason:
            print("Redoing all linework:", reason)
            self.plan = None
        if not self.is_unchanged:
            self.serialise(self.plan[1] if self.plan else self.shapes.values())

    @property
    def is_unchanged(self) -> bool:
        return self.plan is not None and not self.plan[2]

    def serialise(self, shapes: Iterable[Shape]) -> None:
        for shape in shapes:
            self.real.write(shape.element)
        self.real.finalize()

    def get_plan(self) -> tuple[Any, list[Shape], set[int]]:
        """Get the changed region, the shapes that need to be redone for it, and the changed elements."""
        if not self.old or self.old.signature != self.signature:
            raise Uncertain("no earlier linework")
        if self.unknown:
            raise Uncertain("unknown shapes")
        section = get_section(self.old.root)
        old, new = self.old.shapes, self.shapes
        # If the camera had really changed, then so had the signature.
        changed_shapes = [
            s for a, b in ((old, new), (new, old)) for k, s in a.items() if b.get(k) is not s and s.id != self.camera_id
        ]
        changed = {s.id for s in changed_shapes}
        if not changed:  # Such as when a layer's thickness was edited: that's drawn later on.
            print("No shapes changed")
            return None, [], changed
        load_verts(self.file, new.values())
        if any(not s.has_verts for s in changed_shapes):
            raise Uncertain("a shape's earlier place is unknown")
        projection = Projection(section, self.cache.is_mirrored)
        boxes = []
        for shape in changed_shapes:
            if (box := projection.get_box(shape)) is None:
                raise Uncertain("a changed shape's place is unknown")
            x0, y0, x1, y1 = box
            boxes.append(shapely.box(x0 - MARGIN, y0 - MARGIN, x1 + MARGIN, y1 + MARGIN))
        region = shapely.union_all(boxes)
        # Several shapes may belong to one element, and all of its linework is replaced.
        shapes = []
        for shape in new.values():
            box = projection.get_box(shape)
            if box is None or shape.id in changed or shape.id == self.camera_id or region.intersects(shapely.box(*box)):
                shapes.append(shape)
        if len(shapes) > max(20, len(new) * MAX_SHARE):
            raise Uncertain(f"{len(shapes)} of {len(new)} shapes are near")
        print(f"Redoing linework of {len(shapes)} out of {len(new)} shapes, for {len(changed)} that changed")
        return region, shapes, changed

    def get_value(self) -> str:
        if self.is_unchanged:
            self.old.shapes = self.shapes
            return etree.tostring(self.old.root, encoding="unicode")
        result = self.buffer.get_value()
        root = etree.fromstring(result)
        guids = {s.id: self.file.by_id(s.id).GlobalId for s in self.shapes.values()}
        if self.plan:
            region, shapes, changed = self.plan
            all_guids = {**self.old.guids, **guids}
            try:
                self.cache.check(root, shapes, guids)
                root = merge(
                    self.old.root,
                    root,
                    region,
                    {all_guids[i] for i in changed},
                    {guids[s.id] for s in shapes},
                    [guids[s.id] for s in self.shapes.values()],
                )
                result = etree.tostring(root, encoding="unicode")
            except Uncertain as reason:
                print("Redoing all linework after all:", reason)
                self.real, self.buffer = self.create()
                self.serialise(self.shapes.values())
                result = self.buffer.get_value()
                root = etree.fromstring(result)
        if self.unknown:
            self.cache.linework.pop(self.camera_id, None)
        else:
            self.cache.linework[self.camera_id] = Linework(self.signature, self.shapes, root, guids)
        return result


class LineworkCache:
    def __init__(self):
        self.shapes = ShapeCache()
        self.linework: dict[int, Linework] = {}
        self.is_mirrored = False

    def clear(self) -> None:
        self.shapes.clear()
        self.linework = {}

    def check(self, root: Any, shapes: Iterable[Shape], guids: dict[int, str]) -> None:
        """Check that linework is where its shapes should be."""
        section = get_section(root)
        projection = Projection(section, self.is_mirrored)
        boxes = defaultdict(list)
        for shape in shapes:
            boxes[guids[shape.id]].append(projection.get_box(shape))
        for group in section:
            element_boxes = boxes.get(group.get(f"{IFC}guid"))
            if not element_boxes or None in element_boxes:
                continue
            coords = np.array([c for path in group for line in parse_path(path) for c in line])
            if not len(coords):
                continue
            x0, y0 = np.min([b[:2] for b in element_boxes], axis=0)
            x1, y1 = np.max([b[2:] for b in element_boxes], axis=0)
            (ax, ay), (bx, by) = coords.min(axis=0), coords.max(axis=0)
            if ax < x0 - MARGIN / 2 or ay < y0 - MARGIN / 2 or bx > x1 + MARGIN / 2 or by > y1 + MARGIN / 2:
                raise Uncertain(f"linework of {group.get(f'{IFC}guid')} isn't where it should be")

    def prepare(self, file: ifcopenshell.file, camera_id: int) -> None:
        """Do what the next update needs, once this one has been delivered."""
        self.shapes.trim()
        while len(self.linework) > 4:
            self.linework.pop(next(iter(self.linework)))
        if not (linework := self.linework.get(camera_id)):
            return
        load_verts(file, linework.shapes.values())
        for self.is_mirrored in (self.is_mirrored, not self.is_mirrored):
            try:
                return self.check(linework.root, linework.shapes.values(), linework.guids)
            except Uncertain as error:
                reason = error
        print("Linework can't be updated in part:", reason)
        del self.linework[camera_id]
