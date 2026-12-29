# Bonsai - OpenBIM Blender Add-on
# Copyright (C) 2026
# SPDX-License-Identifier: GPL-3.0-or-later
# This file was generated with the assistance of an AI coding tool.

import bpy
import ifcopenshell
import ifcopenshell.guid
import pytest
from mathutils import Matrix, Vector

import bonsai.tool as tool
from bonsai.bim.ifc import IfcStore
from bonsai.bim.module.drawing import svg_preview as subject


@pytest.fixture
def scene():
    """A 2 m cube and a camera that looks down on it, cutting it halfway."""
    file = ifcopenshell.file()
    tool.Ifc.set(file)
    data = []

    def create(ifc_class, verts, edges, faces):
        mesh = bpy.data.meshes.new("Mesh")
        mesh.from_pydata(verts, edges, faces)
        obj = bpy.data.objects.new("Object", mesh)
        bpy.context.scene.collection.objects.link(obj)
        element = file.create_entity(ifc_class, GlobalId=ifcopenshell.guid.new())
        tool.Ifc.link(element, obj)
        data.append((obj, mesh, bpy.data.meshes))
        return element.id(), obj

    camera_data = bpy.data.cameras.new("Camera")
    camera_data.clip_start, camera_data.clip_end = 0.002, 10
    camera = bpy.data.objects.new("Camera", camera_data)
    bpy.context.scene.collection.objects.link(camera)
    data.append((camera, camera_data, bpy.data.cameras))
    yield create, camera
    for obj, datablock, collection in data:
        bpy.data.objects.remove(obj)
        collection.remove(datablock)
    IfcStore.purge()


def create_cube(create, ifc_class="IfcWall"):
    verts = [(x, y, z) for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)]
    faces = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    return create(ifc_class, verts, [], faces)


def get_bounds(preview, camera):
    bpy.context.view_layer.update()
    points = [m @ p for m, lines in preview.get_lines(camera) for p in lines]
    if not points:
        return None
    return tuple(round(f(p[i] for p in points), 3) for i in (0, 1) for f in (min, max))


def move(preview, element_id, obj, *offset):
    preview.note_move(element_id, obj.matrix_world.copy())
    obj.matrix_world = Matrix.Translation(offset) @ obj.matrix_world


class TestPreview:
    def test_a_moved_element_is_cut_where_it_is_now(self, scene):
        create, camera = scene
        preview = subject.Preview()
        element_id, obj = create_cube(create)
        assert get_bounds(preview, camera) is None
        move(preview, element_id, obj, 3, 0, 0)
        assert get_bounds(preview, camera) == (2, 4, -1, 1)
        cut = preview.cuts[element_id]
        move(preview, element_id, obj, 1, 0, 0)
        assert get_bounds(preview, camera) == (3, 5, -1, 1)
        assert preview.cuts[element_id] is cut  # Only a move across the plane needs another cut.
        move(preview, element_id, obj, 0, 0, 5)
        assert get_bounds(preview, camera) is None

    def test_an_element_that_is_back_in_place_has_no_preview(self, scene):
        create, camera = scene
        preview = subject.Preview()
        element_id, obj = create_cube(create)
        move(preview, element_id, obj, 3, 0, 0)
        move(preview, element_id, obj, -3, 0, 0)
        assert get_bounds(preview, camera) is None

    def test_it_stays_until_the_update_is_on_screen(self, scene):
        create, camera = scene
        preview = subject.Preview()
        element_id, obj = create_cube(create)
        move(preview, element_id, obj, 3, 0, 0)
        preview.start()
        preview.finish(5)
        preview.note_render(4)  # Such as that of an annotation.
        assert get_bounds(preview, camera)
        preview.note_render(5)
        assert get_bounds(preview, camera) is None

    def test_edits_during_an_update_stay(self, scene):
        create, camera = scene
        preview = subject.Preview()
        element_id, obj = create_cube(create)
        reshaped_id, _ = create_cube(create)
        move(preview, element_id, obj, 3, 0, 0)
        preview.note_shape(reshaped_id)
        preview.start()
        move(preview, element_id, obj, 1, 0, 0)
        preview.note_shape(reshaped_id)
        preview.finish(5)
        preview.note_render(5)
        assert preview.moved[element_id].translation == Vector((3, 0, 0))
        assert preview.reshaped == {reshaped_id}
        assert get_bounds(preview, camera) == (-1, 5, -1, 1)

    def test_shapes_that_no_update_follows_are_forgotten(self, scene):
        create, camera = scene
        preview = subject.Preview()
        element_id, _ = create_cube(create)
        preview.note_shape(element_id)
        assert get_bounds(preview, camera) == (-1, 1, -1, 1)
        preview.forget_shapes()
        assert get_bounds(preview, camera) is None

    def test_a_symbol_is_shown_as_it_is_if_in_view(self, scene):
        create, camera = scene
        preview = subject.Preview()
        element_id, obj = create("IfcDoor", [(0, 0, -1), (1, 0, -1)], [(0, 1)], [])
        move(preview, element_id, obj, 0, 2, 0)
        assert get_bounds(preview, camera) == (0, 1, 2, 2)
        move(preview, element_id, obj, 0, 0, 5)
        assert get_bounds(preview, camera) is None

    def test_openings_and_large_edits_have_no_preview(self, scene, monkeypatch):
        create, camera = scene
        preview = subject.Preview()
        element_id, _ = create_cube(create, "IfcOpeningElement")
        preview.note_shape(element_id)
        assert get_bounds(preview, camera) is None
        monkeypatch.setattr(subject.Preview, "MAX_ELEMENTS", 1)
        for _ in range(2):
            preview.note_shape(create_cube(create)[0])
        assert get_bounds(preview, camera) is None
