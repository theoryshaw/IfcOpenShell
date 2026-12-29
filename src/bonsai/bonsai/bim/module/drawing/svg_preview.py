# Bonsai - OpenBIM Blender Add-on
# Copyright (C) 2026
# SPDX-License-Identifier: GPL-3.0-or-later
# This file was generated with the assistance of an AI coding tool.

"""Shows where the cut lines of edited elements will be, until the linework itself has been updated.

This only cuts the meshes of the elements that were edited, so it keeps up with an object being moved.
Nothing is hidden behind anything else, and there are no fills: that's up to the real linework.
"""

from collections.abc import Iterator
from typing import Optional

import bmesh
import bpy
import gpu
import numpy as np
from gpu_extras.batch import batch_for_shader
from mathutils import Matrix, Vector

import bonsai.tool as tool


def get_cut(mesh: bpy.types.Mesh, plane_co: Vector, plane_no: Vector) -> list[Vector]:
    """Get pairs of points, in the mesh's own coordinates."""
    if not mesh.polygons:  # A symbol, which is drawn as it is.
        return [mesh.vertices[i].co.copy() for edge in mesh.edges for i in edge.vertices]
    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        geom = bm.verts[:] + bm.edges[:] + bm.faces[:]
        cut = bmesh.ops.bisect_plane(bm, geom=geom, dist=0.0001, plane_co=plane_co, plane_no=plane_no)["geom_cut"]
        return [vert.co.copy() for edge in cut if isinstance(edge, bmesh.types.BMEdge) for vert in edge.verts]
    finally:
        bm.free()


class Preview:
    COLOR = (0.0, 0.35, 1.0, 1.0)
    LINE_WIDTH = 2.0
    MAX_ELEMENTS = 50  # More than this isn't an edit that needs a preview, such as an undo.
    MAX_POLYGONS = 20000

    def __init__(self):
        self.moved: dict[int, Matrix] = {}  # Where elements are in the linework that is on screen.
        self.reshaped: set[int] = set()  # Elements that are new, or have another shape than on screen.
        self.started: tuple[dict[int, Matrix], set[int]] = ({}, set())  # What an update takes into account.
        self.finished: Optional[int] = None  # The page with that update, until it's on screen.
        self.cuts: dict[int, tuple] = {}

    def note_move(self, element_id: int, previous: Matrix) -> None:
        self.moved.setdefault(element_id, previous)

    def note_shape(self, element_id: int) -> None:
        self.reshaped.add(element_id)
        self.started[1].discard(element_id)
        self.cuts.pop(element_id, None)

    def start(self) -> None:
        """An update of the linework starts now."""
        matrices = {i: obj.matrix_world.copy() for i in self.moved if (obj := self.get_object(i))}
        self.started = (matrices, set(self.reshaped))
        self.finished = None

    def finish(self, serial: int) -> None:
        """That update is done, but it isn't on screen until its page has been rendered."""
        self.finished = serial

    def note_render(self, serial: int) -> None:
        if self.finished is None or serial < self.finished:
            return
        matrices, reshaped = self.started
        # Elements may have been moved again in the meantime.
        self.moved = {i: matrices.get(i, matrix) for i, matrix in self.moved.items()}
        self.moved = {
            i: m for i, m in self.moved.items() if (obj := self.get_object(i)) and self.has_moved(obj.matrix_world, m)
        }
        self.reshaped -= reshaped
        self.started, self.finished = ({}, set()), None
        self.cuts = {i: cut for i, cut in self.cuts.items() if i in self.moved or i in self.reshaped}

    def forget_shapes(self) -> None:
        """Blender also reports objects whose shape didn't change. If so, no update follows."""
        if self.finished is None:
            self.reshaped = set()

    @staticmethod
    def has_moved(a: Matrix, b: Matrix) -> bool:
        return any(abs(x - y) > 1e-5 for u, v in zip(a, b) for x, y in zip(u, v))

    @staticmethod
    def get_object(element_id: int) -> Optional[bpy.types.Object]:
        obj = tool.Ifc.get_object_by_identifier(element_id)
        if isinstance(obj, bpy.types.Object) and tool.Blender.is_valid_data_block(obj):
            return obj

    def get_objects(self) -> Iterator[tuple[int, bpy.types.Object]]:
        reshaped = self.reshaped if len(self.reshaped) <= self.MAX_ELEMENTS else set()
        count = 0
        for element_id in [*self.moved, *(reshaped - self.moved.keys())]:
            if (obj := self.get_object(element_id)) is None or not isinstance(obj.data, bpy.types.Mesh):
                continue
            if element_id not in reshaped and not self.has_moved(obj.matrix_world, self.moved[element_id]):
                continue
            element = tool.Ifc.get_entity(obj)
            if not element or not element.is_a("IfcElement") or element.is_a("IfcFeatureElement"):
                continue
            if not obj.visible_get() or len(obj.data.polygons) > self.MAX_POLYGONS:
                continue
            count += 1
            if count > self.MAX_ELEMENTS:
                return
            yield element_id, obj

    def get_lines(self, camera: bpy.types.Object) -> Iterator[tuple[Matrix, list[Vector]]]:
        """Get the lines of each element, and what puts them flat in front of the camera."""
        flatten = Matrix.Translation((0, 0, -(camera.data.clip_start + camera.data.clip_end) / 2))
        flatten = camera.matrix_world @ flatten @ Matrix.Diagonal((1, 1, 0, 1)) @ camera.matrix_world.inverted()
        for element_id, obj in self.get_objects():
            plane = obj.matrix_world.inverted_safe() @ camera.matrix_world
            normal = plane.col[2].xyz.normalized()
            if not obj.data.polygons and not self.is_in_view(obj, camera):
                continue
            # Sliding along the plane doesn't change the cut, which is by far the most common.
            key = (obj.data.name, *(round(v, 5) for v in (*normal, normal.dot(plane.translation))))
            if self.cuts.get(element_id, (None,))[0] != key:
                self.cuts[element_id] = (key, get_cut(obj.data, plane.translation, normal))
            if lines := self.cuts[element_id][1]:
                yield flatten @ obj.matrix_world, lines

    @staticmethod
    def is_in_view(obj: bpy.types.Object, camera: bpy.types.Object) -> bool:
        to_camera = camera.matrix_world.inverted() @ obj.matrix_world
        depths = [-(to_camera @ Vector(corner)).z for corner in obj.bound_box]
        return max(depths) >= 0 and min(depths) <= camera.data.clip_end

    def draw(self, camera: bpy.types.Object, size: tuple[float, float]) -> None:
        if not self.moved and not self.reshaped:
            return
        shader = gpu.shader.from_builtin("POLYLINE_UNIFORM_COLOR")
        shader.bind()
        shader.uniform_float("viewportSize", size)
        shader.uniform_float("lineWidth", self.LINE_WIDTH * bpy.context.preferences.system.ui_scale)
        shader.uniform_float("color", self.COLOR)
        for matrix, lines in self.get_lines(camera):
            points = np.array([matrix @ point for point in lines], dtype=np.float32)
            batch_for_shader(shader, "LINES", {"pos": points}).draw(shader)
