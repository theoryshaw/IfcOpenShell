# Bonsai - OpenBIM Blender Add-on
# Copyright (C) 2026
# SPDX-License-Identifier: GPL-3.0-or-later
# This file was generated with the assistance of an AI coding tool.

from contextlib import contextmanager

import bpy
import ifcopenshell
import ifcopenshell.api.feature
import ifcopenshell.api.geometry
import ifcopenshell.api.material
import ifcopenshell.api.pset
import ifcopenshell.api.root
import ifcopenshell.api.style
import ifcopenshell.api.type
import pytest
import shapely
from lxml import etree

from bonsai.bim.ifc import IfcStore
from bonsai.bim.module.drawing import svg_linework as subject
from bonsai.bim.module.drawing import svg_linework_cache as cache
from bonsai.bim.module.drawing import svg_linework_worker as worker
from bonsai.bim.module.drawing.svg_linework import Journal


@contextmanager
def edit(file):
    file.begin_transaction()
    yield
    file.end_transaction()


class TestJournal:
    @pytest.fixture
    def file(self, tmp_path, monkeypatch):
        file = ifcopenshell.file()
        file.create_entity("IfcWall", GlobalId=ifcopenshell.guid.new(), Name="0")
        path = tmp_path / "model.ifc"
        file.write(str(path))
        monkeypatch.setattr(IfcStore, "file", file)
        monkeypatch.setattr(IfcStore, "path", str(path))
        for name in (
            "file",
            "path",
            "stat",
            "entries",
            "seen",
            "saved_during",
            "is_complete",
            "unsent",
            "is_unsent_complete",
        ):
            monkeypatch.setattr(Journal, name, getattr(Journal, name))
        Journal.restart(str(path))
        # As if a hidden Blender that stays open has just loaded it.
        Journal.unsent, Journal.is_unsent_complete = [], True
        self.other = ifcopenshell.open(str(path))
        return file

    def assert_replays(self, file):
        """The file on disk plus the journal must be the same as the file in memory."""
        assert Journal.is_complete and Journal.is_unsent_complete
        fingerprint = subject.get_fingerprint(file)
        for other, journal in ((ifcopenshell.open(Journal.path), Journal.entries), (self.other, Journal.unsent)):
            worker.replay(other, {"journal": journal, "fingerprint": fingerprint})
            assert sorted(map(str, other)) == sorted(map(str, file))
        Journal.unsent = []

    def test_edits_undo_and_redo(self, file):
        wall = file.by_type("IfcWall")[0]
        for name in "123":
            with edit(file):
                wall.Name = name
                file.create_entity("IfcSlab", GlobalId=ifcopenshell.guid.new())
            Journal.sync()
        assert len(Journal.entries) == 3
        self.assert_replays(file)
        file.undo()
        file.undo()
        assert len(Journal.sync()) == 2
        assert wall.Name == "1"
        self.assert_replays(file)
        file.redo()
        Journal.sync()
        assert wall.Name == "2"
        self.assert_replays(file)

    def test_saving_during_a_transaction(self, file):
        wall = file.by_type("IfcWall")[0]
        with edit(file):
            wall.Name = "before"
            file.create_entity("IfcSlab", GlobalId=ifcopenshell.guid.new())
            file.write(Journal.path)
            Journal.restart(Journal.path)
            file.create_entity("IfcDoor", GlobalId=ifcopenshell.guid.new())
        Journal.sync()
        self.assert_replays(file)
        file.undo()
        Journal.sync()
        assert wall.Name == "0"
        self.assert_replays(file)

    def test_an_undone_edit_that_was_replaced_unseen_makes_it_incomplete(self, file):
        wall = file.by_type("IfcWall")[0]
        with edit(file):
            wall.Name = "1"
        Journal.sync()
        file.undo()
        with edit(file):
            wall.Name = "2"
        Journal.sync()
        assert not Journal.is_complete
        assert not Journal.is_unsent_complete

    def test_saving_outside_of_a_transaction_may_have_missed_edits(self, file):
        Journal.restart(Journal.path)
        assert Journal.is_complete
        assert not Journal.is_unsent_complete

    def test_only_some_edits_matter_to_linework(self, file):
        def touches(*classes):
            with edit(file):
                for ifc_class in classes:
                    file.create_entity(ifc_class)
            return Journal.touches_model(Journal.sync())

        assert touches("IfcCartesianPoint")
        assert not touches("IfcCartesianPoint", "IfcAnnotation")
        assert not touches("IfcDocumentReference")
        assert not touches()


class TestIsOutdated:
    def test_only_objects_whose_world_matrix_was_not_evaluated(self):
        obj = bpy.data.objects.new("Object", None)
        try:
            assert not subject.LineworkWorker.is_outdated(obj)
            obj.location = (1, 2, 3)  # As after undo, the world matrix is only updated by an evaluation.
            assert subject.LineworkWorker.is_outdated(obj)
            obj.matrix_world = obj.matrix_basis.copy()
            assert not subject.LineworkWorker.is_outdated(obj)
        finally:
            bpy.data.objects.remove(obj)


class TestGetAffected:
    @pytest.fixture
    def file(self):
        return ifcopenshell.file()

    def create(self, file, ifc_class):
        element = ifcopenshell.api.root.create_entity(file, ifc_class=ifc_class)
        if element.is_a("IfcProduct"):
            ifcopenshell.api.geometry.edit_object_placement(file, product=element)
        return element

    def test_a_shape_affects_every_occurrence_that_uses_it(self, file):
        point = file.create_entity("IfcCartesianPoint", (0.0, 0.0, 0.0))
        source = file.create_entity(
            "IfcRepresentationMap", MappedRepresentation=file.create_entity("IfcShapeRepresentation", Items=[point])
        )
        walls = [self.create(file, "IfcWall") for _ in range(3)]
        for wall in walls[:2]:
            item = file.create_entity("IfcMappedItem", MappingSource=source)
            representation = file.create_entity("IfcShapeRepresentation", Items=[item])
            wall.Representation = file.create_entity("IfcProductDefinitionShape", Representations=[representation])
        assert worker.get_affected(file, [point.id()]) == {w.id() for w in walls[:2]}

    def test_an_opening_affects_what_it_voids(self, file):
        wall, opening = self.create(file, "IfcWall"), self.create(file, "IfcOpeningElement")
        ifcopenshell.api.feature.add_feature(file, feature=opening, element=wall)
        assert worker.get_affected(file, [opening.ObjectPlacement.id()]) == {wall.id(), opening.id()}

    def test_a_property_only_affects_drawings(self, file):
        for ifc_class, is_affected in (("IfcWall", False), ("IfcAnnotation", True)):
            element = self.create(file, ifc_class)
            pset = ifcopenshell.api.pset.add_pset(file, product=element, name="EPset_Drawing")
            ifcopenshell.api.pset.edit_pset(file, pset=pset, properties={"Scale": "1/100"})
            assert worker.get_affected(file, [pset.HasProperties[0].id()]) == ({element.id()} if is_affected else set())

    def test_a_material_affects_the_occurrences_of_a_type(self, file):
        wall, wall_type, other = (self.create(file, c) for c in ("IfcWall", "IfcWallType", "IfcWall"))
        ifcopenshell.api.type.assign_type(file, related_objects=[wall], relating_type=wall_type)
        material = ifcopenshell.api.material.add_material(file)
        rel = ifcopenshell.api.material.assign_material(file, products=[wall_type], material=material)
        expected = {wall.id(), wall_type.id()}
        # Others that share the relationship don't change because of what else is assigned to it.
        assert worker.get_affected(file, [rel.id(), material.id()], with_materials=True) == set()
        context = file.create_entity("IfcGeometricRepresentationContext")
        style = ifcopenshell.api.style.add_style(file)
        ifcopenshell.api.style.assign_material_style(file, material=material, style=style, context=context)
        styled_item = file.by_type("IfcStyledItem")[0]
        assert worker.get_affected(file, [styled_item.id()], with_materials=True) == expected
        assert worker.get_affected(file, [styled_item.id()]) == set()

    def test_an_items_style_affects_its_element(self, file):
        wall = self.create(file, "IfcWall")
        item = file.create_entity("IfcCartesianPoint", (0.0, 0.0, 0.0))
        representation = file.create_entity("IfcShapeRepresentation", Items=[item])
        wall.Representation = file.create_entity("IfcProductDefinitionShape", Representations=[representation])
        styled_item = file.create_entity("IfcStyledItem", Item=item, Styles=[])
        assert worker.get_affected(file, [styled_item.id()]) == {wall.id()}

    def test_what_no_longer_exists_is_skipped(self, file):
        assert worker.get_affected(file, [123]) == set()

    def test_a_change_to_everything_is_a_reason_to_load_the_model_again(self, file, monkeypatch):
        style = file.create_entity("IfcSurfaceStyle")
        with pytest.raises(worker.Reload):
            worker.get_affected(file, [style.id()])
        monkeypatch.setattr(worker, "MAX_AFFECTED", 2)
        with pytest.raises(worker.Reload):
            worker.get_affected(file, [self.create(file, "IfcWall").id() for _ in range(3)])

    def test_which_materials_elements_have(self, file):
        walls = [self.create(file, "IfcWall") for _ in range(4)]
        materials = [file.create_entity("IfcMaterial", Name=name) for name in "AB"]
        layers = [file.create_entity("IfcMaterialLayer", Material=m, LayerThickness=1.0) for m in (materials[1], None)]
        for wall, material in zip(
            walls,
            (
                materials[0],
                file.create_entity("IfcMaterialLayerSet", MaterialLayers=layers),
                file.create_entity("IfcMaterialProfileSet"),
            ),
        ):
            ifcopenshell.api.material.assign_material(file, products=[wall], type=material.is_a(), material=material)
        expected = [(materials[0].id(),), (materials[1].id(),), (), ()]
        assert worker.get_material_ids(file, walls) == {w.id(): m for w, m in zip(walls, expected)}


class TestShapeCache:
    class Element:
        def __init__(self, id):
            self.id = id

    class Entity:
        def __init__(self, id):
            self.id = lambda: id

    def test_only_unknown_and_invalidated_shapes_are_created(self):
        shapes = cache.ShapeCache()
        entities = [self.Entity(i) for i in (1, 2, 3)]
        created = []

        def iterate(missing):
            created.append({e.id() for e in missing})
            return [
                self.Element(e.id()) for e in sorted(missing, key=lambda e: e.id()) if e.id() != 3
            ]  # The third has no shape.

        first = shapes.get(("a",), entities, iterate)
        assert [e.id for e in first] == [1, 2]
        assert shapes.get(("a",), entities, iterate) == first
        shapes.invalidate([2, 3])
        second = shapes.get(("a",), entities, iterate)
        assert second[0] is first[0] and second[1] is not first[1]
        shapes.get(("b",), entities[:1], iterate)
        assert created == [{1, 2, 3}, {2, 3}, {1}]
        assert len(shapes.by_element) == 3
        # What was created again stays where it was, as that decides what is drawn on top.
        shapes.invalidate([1])
        assert [e.id for e in shapes.get(("a",), entities[::-1], iterate)] == [1, 2]
        shapes.get(("b",), entities[:1], iterate)
        shapes.trim(1)
        assert list(shapes.shapes) == [("b",)] and len(shapes.by_element) == 1


class TestSerialiser:
    SVG = f'<svg xmlns="{cache.SVG[1:-1]}" xmlns:ifc="{cache.IFC[1:-1]}"><g ifc:plane="a" ifc:matrix3="b"/></svg>'

    class Real:
        def __init__(self):
            self.written = []

        def write(self, element):
            self.written.append(element)

        def finalize(self):
            pass

        def get_value(self):
            return TestSerialiser.SVG

    def test_nothing_is_written_if_no_shape_changed(self):
        file = ifcopenshell.file()
        wall = file.create_entity("IfcWall", GlobalId=ifcopenshell.guid.new())
        linework = cache.LineworkCache()
        element = TestShapeCache.Element(wall.id())
        linework.shapes.get(("a",), [wall], lambda missing: [element])
        written, results = [], []
        for signature in (1, 1, 2):
            real = self.Real()
            serialiser = cache.Serialiser(linework, file, signature, 0, lambda: (real, real))
            serialiser.write(element)
            serialiser.finalize()
            results.append(etree.tostring(etree.fromstring(serialiser.get_value())))
            written.append(len(real.written))
        assert written == [1, 0, 1]
        assert len(set(results)) == 1


class TestMerge:
    REGION = shapely.box(4, -1, 6, 1)

    def create(self, *groups, plane="[[1]]"):
        content = "".join(
            f'<g ifc:guid="{guid}" class="{classes}">' + "".join(f'<path d="{d}"/>' for d in paths) + "</g>"
            for guid, classes, *paths in groups
        )
        return etree.fromstring(
            f'<svg xmlns="{cache.SVG[1:-1]}" xmlns:ifc="{cache.IFC[1:-1]}">'
            f'<g class="section" ifc:plane="{plane}" ifc:matrix3="[[1]]">{content}</g></svg>'
        )

    def merge(self, old, new, changed=("X",), redone=("X", "A")):
        root = cache.merge(old, new, self.REGION, set(changed), set(redone))
        result = {}
        for group in cache.get_section(root):
            lines = [tuple(sorted(line)) for line in cache.get_lines([group])]
            result.setdefault(group.get(f"{cache.IFC}guid"), []).extend(sorted(lines))
        return result

    def test_a_line_that_is_no_longer_hidden_is_joined_again(self):
        old = self.create(("A", "projection IfcWall", "M0,0 L4.5,0", "M5.5,0 L10,0"), ("X", "IfcDoor", "M5,0 L5,1"))
        new = self.create(("A", "projection IfcWall", "M0,0 L10,0"))
        assert self.merge(old, new) == {"A": [((0.0, 0.0), (10.0, 0.0))]}

    def test_a_line_is_only_hidden_within_the_region(self):
        old = self.create(("A", "projection IfcWall", "M0,0 L10,0"))
        # What else hides the line, at 8, wasn't part of the update.
        new = self.create(("A", "projection IfcWall", "M0,0 L4.5,0", "M5.5,0 L8,0"), ("X", "IfcDoor", "M5,0 L5,1"))
        assert self.merge(old, new) == {
            "A": [((0.0, 0.0), (4.5, 0.0)), ((5.5, 0.0), (10.0, 0.0))],
            "X": [((5.0, 0.0), (5.0, 1.0))],
        }

    def test_what_is_elsewhere_or_cut_is_kept(self):
        old = self.create(("A", "IfcWall", "M5,0 L5,1"), ("B", "projection IfcWall", "M5,0 L5,1"))
        new = self.create(("A", "IfcWall", "M5,0 L5,0.5"))
        assert self.merge(old, new) == {"A": [((5.0, 0.0), (5.0, 1.0))], "B": [((5.0, 0.0), (5.0, 1.0))]}

    def test_removed_and_fully_hidden_elements_disappear(self):
        old = self.create(("X", "IfcDoor", "M5,0 L5,1"), ("A", "projection IfcWall", "M5,0 L5,0.5"))
        assert self.merge(old, self.create()) == {}

    def test_the_drawing_order_is_kept(self):
        old = self.create(("X", "IfcDoor", "M5,0 L5,1"), ("A", "IfcWall", "M5,0 L5,1"), ("A", "projection IfcWall"))
        new = self.create(("X", "IfcDoor", "M5,0 L5,1"), ("N", "IfcWall", "M5,0 L5,1"))
        root = cache.merge(old, new, self.REGION, {"X", "N"}, {"X", "N"}, ["X", "N", "A"])
        groups = [(g.get(f"{cache.IFC}guid"), cache.is_projection(g)) for g in cache.get_section(root)]
        assert groups == [("X", False), ("N", False), ("A", False), ("A", True)]

    @pytest.mark.parametrize(
        "new",
        (
            {"groups": [], "plane": "[[2]]"},
            {"groups": [("A", "projection IfcWall", "M0,0 A1,1 0 0 0 10,0")]},
        ),
    )
    def test_anything_unexpected_is_refused(self, new):
        old = self.create(("A", "projection IfcWall", "M0,0 L10,0"))
        with pytest.raises(cache.Uncertain):
            self.merge(old, self.create(*new["groups"], plane=new.get("plane", "[[1]]")))
