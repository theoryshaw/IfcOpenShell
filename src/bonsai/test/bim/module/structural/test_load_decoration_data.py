# Bonsai - OpenBIM Blender Add-on
# Copyright (C) 2026
#
# This file is part of Bonsai.
#
# Bonsai is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# Bonsai is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with Bonsai.  If not, see <http://www.gnu.org/licenses/>.
#
# This file was generated with the assistance of an AI coding tool.

import math
import re
from types import SimpleNamespace
from unittest import mock
from unittest.mock import MagicMock

import blf
import bpy
import ifcopenshell
import ifcopenshell.api.context
import ifcopenshell.api.group
import ifcopenshell.api.root
import ifcopenshell.api.structural
import ifcopenshell.guid
import ifcopenshell.util.structural
import numpy as np
from mathutils import Matrix, Vector

import bonsai.bim.module.structural.decorator as decorator_module
import bonsai.tool as tool
from bonsai.bim.module.structural.decorator import LoadsDecorator
from bonsai.bim.module.structural.load_decoration_data import (
    PLANAR_LOAD_COLOR,
    ScreenGrid,
    ShaderInfo,
    box_crosses_segments,
)
from bonsai.bim.module.structural.shader import ARROW_HEAD_FLARE, DecorationShader
from test.bim.bootstrap import NewFile, NewIfc


class TestLinearLoadsForMemberWithoutMesh(NewFile):
    def _shader_info(self, ifc):
        member = ifc.createIfcStructuralCurveMember(
            GlobalId=ifcopenshell.guid.new(), PredefinedType="RIGID_JOINED_MEMBER"
        )
        action = ifc.createIfcStructuralLinearAction(GlobalId=ifcopenshell.guid.new(), PredefinedType="CONST")
        info = ShaderInfo()
        info.curve_members = {"1": {"member": member, "activities": [(action, 1.0)]}}
        return info, member

    def test_member_without_object(self):
        ifc = ifcopenshell.file()
        tool.Ifc.set(ifc)
        info, _ = self._shader_info(ifc)
        info.get_linear_loads()
        assert info.info == []

    def test_member_with_empty_mesh(self):
        ifc = ifcopenshell.file()
        tool.Ifc.set(ifc)
        info, member = self._shader_info(ifc)
        tool.Ifc.link(member, bpy.data.objects.new("Member", bpy.data.meshes.new("Member")))
        info.get_linear_loads()
        assert info.info == []


class TestMomentDetail(NewFile):
    """Moments about A at the origin: two inclined forces at P (4, 3), a level one at Q (0, 2), whose arm is its Δz,
    and a plumb one at Q, whose line of action passes through A"""

    def add_point(self, ifc, name, x, z):
        point = ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcStructuralPointConnection", name=name)
        mesh = bpy.data.meshes.new(name)
        mesh.from_pydata([(0.0, 0.0, 0.0)], [], [])
        obj = bpy.data.objects.new(name, mesh)
        obj.location = (x, 0.0, z)
        bpy.context.scene.collection.objects.link(obj)
        tool.Ifc.link(point, obj)
        return point

    def setup_case(self):
        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcProject")
        points = {name: self.add_point(ifc, name, x, z) for name, x, z in (("A", 0, 0), ("P", 4, 3), ("Q", 0, 2))}
        bpy.context.view_layer.update()
        case = ifcopenshell.api.structural.add_structural_load_case(ifc, name="About A")
        tool.Structural.set_moment_centre(case, points["A"])
        self.activities = {}
        for name, point, x, z in (
            ("F1", "P", 3.0, 4.0),
            ("F2", "P", 1.0, -1.0),
            ("F3", "Q", 5.0, 0.0),
            ("F4", "Q", 0.0, -1.0),
        ):
            load = ifcopenshell.api.structural.add_structural_load(
                ifc, name=name, ifc_class="IfcStructuralLoadSingleForce"
            )
            ifcopenshell.api.structural.edit_structural_load(
                ifc, structural_load=load, attributes={"ForceX": x, "ForceZ": z}
            )
            activity = ifcopenshell.api.structural.add_structural_activity(
                ifc, applied_load=load, structural_member=points[point], ifc_class="IfcStructuralPointAction"
            )
            ifcopenshell.api.group.assign_group(ifc, products=[activity], group=case)
            self.activities[name] = activity.id()
        return case

    def draw(self, case, detail):
        """The moment diagram drawn for a report at a Moment Detail, as its entries and its labels' texts"""
        tool.Structural.get_structural_props().moment_detail = detail
        with mock.patch.object(DecorationShader, "new", return_value=None):
            drawing = ShaderInfo(case)
            drawing.update()
        moments = [e for e in drawing.info + drawing.text_info if str(e.get("object", "")).endswith(" moments")]
        return moments, [t["text"] for t in drawing.text_info if any(t is m for m in moments)]

    def test_full_draws_r_once_per_point_and_no_triangle_for_level_or_plumb_forces(self):
        moments, texts = self.draw(self.setup_case(), "FULL")
        # r to P, shared by F1 and F2, once; none to Q, whose level and plumb forces need no triangle.
        assert len([t for t in texts if re.match(r"r. = ", t)]) == 1
        assert len([t for t in texts if t.startswith("α")]) == 2  # Each inclined force's own angles.
        assert any(re.match(r"d. = Δz. = 2\.00", t) for t in texts)  # F3's arm.

    def test_a_force_through_the_centre_says_its_moment_is_zero(self):
        moments, texts = self.draw(self.setup_case(), "MINIMAL")
        assert any(re.fullmatch(r"M. = 0", t) for t in texts)

    def test_arms_leaves_out_the_triangles_and_minimal_the_arms(self):
        case = self.setup_case()
        moments, texts = self.draw(case, "ARMS")
        assert not any(re.match(r"[rs]. = ", t) or t.startswith(("α", "φ")) for t in texts)
        assert len([t for t in texts if re.match(r"d. = \d", t)]) == 2  # The inclined forces' arms.
        assert any(re.match(r"d. = Δz. = ", t) for t in texts)
        moments, texts = self.draw(case, "MINIMAL")
        assert not any(t.startswith(("d", "Δ")) for t in texts)
        # No construction, which is dashed: a report draws the members along the points too, solid.
        assert not any(e.get("primitive", {}).get("dashed") for e in moments)
        assert len([t for t in texts if re.match(r"M. = ", t)]) == 4
        assert any(t.startswith("ΣM") for t in texts)

    def test_a_sum_of_zero_is_drawn_as_a_full_circle_round_the_centre(self):
        case = self.setup_case()
        for activity in tool.Ifc.get().by_type("IfcStructuralActivity"):
            if activity.id() != self.activities["F4"]:  # Only the plumb force through A is left.
                ifcopenshell.api.group.unassign_group(tool.Ifc.get(), products=[activity], group=case)
        moments, texts = self.draw(case, "MINIMAL")
        assert any(re.fullmatch(r"M. = 0", t) for t in texts)
        lines = [e["primitive"] for e in moments if e.get("primitive", {}).get("type") == "LINE"]
        radii = {round(float(math.dist(line["start"], (0, 0, 0))), 6) for line in lines}
        assert len(lines) == 36 and len(radii) == 1  # A closed circle round A: an arc with a head has 26.

    def test_hovering_a_force_shows_all_of_its_own_detail(self):
        self.setup_case()
        props = tool.Structural.get_structural_props()
        props.moment_detail = "ARMS"
        entry = {"detail": 2, "detail_of": [self.activities["F1"]]}
        try:
            LoadsDecorator.hovered = None
            assert not LoadsDecorator.is_visible(entry)
            LoadsDecorator.hovered = {"moment_activity": self.activities["F2"]}
            assert not LoadsDecorator.is_visible(entry)
            LoadsDecorator.hovered = {"activity": self.activities["F1"]}
            assert LoadsDecorator.is_visible(entry)
            assert LoadsDecorator.is_visible({"detail": 1, "detail_of": [self.activities["F2"]]})
        finally:
            LoadsDecorator.hovered = None


class TestAppliedMomentArcInReports(NewFile):
    def test_a_couple_at_a_point_gets_an_arc_turning_its_way_in_reports_only(self):
        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcProject")
        point = ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcStructuralPointConnection", name="A")
        mesh = bpy.data.meshes.new("A")
        mesh.from_pydata([(0.0, 0.0, 0.0)], [], [])
        obj = bpy.data.objects.new("A", mesh)
        bpy.context.scene.collection.objects.link(obj)
        tool.Ifc.link(point, obj)
        bpy.context.view_layer.update()
        case = ifcopenshell.api.structural.add_structural_load_case(ifc, name="Force and couple")
        load = ifcopenshell.api.structural.add_structural_load(ifc, name="F", ifc_class="IfcStructuralLoadSingleForce")
        # 90 down with a clockwise couple, as statics texts see the X-Z plane: IFC's MomentY turns Z to X.
        ifcopenshell.api.structural.edit_structural_load(
            ifc, structural_load=load, attributes={"ForceZ": -90.0, "MomentY": 27.45}
        )
        activity = ifcopenshell.api.structural.add_structural_activity(
            ifc, applied_load=load, structural_member=point, ifc_class="IfcStructuralPointAction"
        )
        ifcopenshell.api.group.assign_group(ifc, products=[activity], group=case)
        with mock.patch.object(DecorationShader, "new", return_value=None):
            drawing = ShaderInfo(case)
            drawing.update()
        arc = [e for e in drawing.info if e.get("report_only")]
        assert arc and all(e.get("object") == "A" for e in arc)
        (head,) = [e["primitive"] for e in arc if e["primitive"]["type"] == "ARROW"]
        # Turning clockwise from below right, it ends above right, at 45 degrees.
        assert head["tip"][0] > 0 and head["tip"][2] > 0
        assert not LoadsDecorator.is_visible(arc[0])


class TestArrowThickness(NewFile):
    def get_spacing(self) -> float:
        info = ShaderInfo()
        info.shader = SimpleNamespace(new=lambda name: None)  # Headless, there is no GPU to make shaders with.
        info.add_force_arrow(np.zeros(3), np.array((0.0, 0.0, 1.0)), (1, 0, 0, 1), "1 kN", 1.0)
        return dict(info.info[-1]["uniforms"])["spacing"]

    def test_scaling_the_shaft_and_head_together(self):
        tool.Ifc.set(ifcopenshell.file())
        default = self.get_spacing()
        tool.Structural.get_structural_props().arrow_thickness = 2.0
        assert math.isclose(self.get_spacing(), 2 * default)


def get_headless_shader_info() -> ShaderInfo:
    tool.Ifc.set(ifcopenshell.file())
    info = ShaderInfo()
    info.shader = SimpleNamespace(new=lambda name: None)  # Headless, there is no GPU to make shaders with.
    return info


class TestArrowHeads(NewFile):
    def test_a_heads_triangle_is_wide_enough_for_its_flare_at_any_length(self):
        for length in (0.1, 1.0, 10.0):
            info = get_headless_shader_info()
            info.add_force_arrow(np.zeros(3), np.array((0.0, 0.0, length)), (1, 0, 0, 1), "1 kN", 1.0)
            # At the base, the triangle reaches this far to either side, in lengths of the arrow.
            across, along = info.info[-1]["args"]["coord"][1][:2]
            assert across / along >= ARROW_HEAD_FLARE


class TestDashedLinesDrawnFirst(NewFile):
    def test_dashed_lines_are_marked_to_be_drawn_first(self):
        info = get_headless_shader_info()
        info.add_dashed_line(np.zeros(3), np.array((1.0, 0.0, 0.0)), 1.0, (1, 1, 1, 1))
        info.add_dashed_line(np.zeros(3), np.array((1.0, 0.0, 0.0)), 1.0, (1, 1, 1, 1), dashed=False)
        # The calculator keeps it with the line it draws, which reports draw too.
        assert [entry["primitive"]["dashed"] for entry in info.info] == [True, False]


class TestBoxCrossesSegments:
    # A label's box from (0, 0), 10 wide and 5 high.
    def test_lines_crossing_or_inside(self):
        assert box_crosses_segments(0, 0, 10, 5, [((-5, 2), (15, 2))])
        assert box_crosses_segments(0, 0, 10, 5, [((2, 1), (3, 2))])
        assert box_crosses_segments(0, 0, 10, 5, [((-1, 4), (1, 6))])  # Across a corner.

    def test_lines_clear_of_it(self):
        assert not box_crosses_segments(0, 0, 10, 5, [((-5, 8), (15, 8))])
        assert not box_crosses_segments(0, 0, 10, 5, [((12, 0), (20, 10))])
        assert not box_crosses_segments(0, 0, 10, 5, [])

    def test_any_of_several(self):
        assert box_crosses_segments(0, 0, 10, 5, [((-5, 8), (15, 8)), ((5, -5), (5, 10))])


class TestScreenGrid:
    def test_boxes_in_other_cells_or_beyond_the_margin_are_clear(self):
        grid = ScreenGrid(cell=10)
        grid.add_box(0, 0, 25, 5)  # Across three cells.
        assert grid.overlaps_box(20, 2, 4, 4)
        assert not grid.overlaps_box(30, 0, 4, 4)
        assert grid.overlaps_box(27, 0, 4, 4, margin=3)

    def test_a_line_through_cells_it_does_not_end_in(self):
        grid = ScreenGrid(cell=10)
        grid.add_segment((-50, 15), (50, 15))
        assert grid.crosses_segment(0, 10, 5, 10)
        assert not grid.crosses_segment(0, 20, 5, 5)


class TestPlaceLabelsBeside:
    def place(self, loads: list[tuple[float, float]], length: float = 30.0) -> tuple[list, list]:
        """Label downward arrows ending at the points given on screen, at their tips, as point loads are"""
        arrows = [((x, y + length), (x, y)) for x, y in loads]
        placed = ScreenGrid()
        for arrow in arrows:
            placed.add_segment(*arrow)
        context = SimpleNamespace(region=None, region_data=None)
        decorator = LoadsDecorator.__new__(LoadsDecorator)
        boxes = []
        # On screen as in the X-Z plane, so that a position (x, 0, y) is drawn at (x, y).
        with mock.patch.object(decorator_module, "location_3d_to_region_2d", lambda r, v, p: Vector((p[0], p[2]))):
            for x, y in loads:
                bx, by = decorator.place_beside((x, 0, y), (0, 0, -1), x, y, "12.5 kN", context, placed)
                boxes.append((bx, by, *blf.dimensions(0, "12.5 kN")))
        return arrows, boxes

    def test_labels_keep_off_the_arrows_beside_them(self):
        # Rows of loads closer than a label is wide, as along a beam, whose labels would fall on the next row's arrows.
        arrows, boxes = self.place([(40.0 * i, 35.0 * j) for i in range(8) for j in range(4)])
        assert not any(box_crosses_segments(*box, arrows) for box in boxes)

    def test_labels_keep_off_each_other(self):
        _, boxes = self.place([(10.0 * i, 0.0) for i in range(6)])
        for i, (x1, y1, w1, h1) in enumerate(boxes):
            for x2, y2, w2, h2 in boxes[i + 1 :]:
                assert not (x1 < x2 + w2 and x2 < x1 + w1 and y1 < y2 + h2 and y2 < y1 + h1)


class TestTemperatureLoads(NewFile):
    def test_curve_member_temperature_load(self):
        ifc = ifcopenshell.file()
        tool.Ifc.set(ifc)
        member = ifc.createIfcStructuralCurveMember(
            GlobalId=ifcopenshell.guid.new(), PredefinedType="RIGID_JOINED_MEMBER"
        )
        load = ifc.createIfcStructuralLoadTemperature(DeltaTConstant=25.0, DeltaTY=-5.0, DeltaTZ=0.0)
        action = ifc.createIfcStructuralLinearAction(
            GlobalId=ifcopenshell.guid.new(), AppliedLoad=load, PredefinedType="CONST"
        )
        mesh = bpy.data.meshes.new("Member")
        mesh.from_pydata([(0.0, 0.0, 0.0), (4.0, 0.0, 0.0)], [(0, 1)], [])
        obj = bpy.data.objects.new("Member", mesh)
        tool.Ifc.link(member, obj)

        # Two decimals, as v0.9.0 defaults to: the calculator defaults to whole values.
        tool.Structural.get_structural_props().force_decimals = 2
        info = ShaderInfo()
        info.shader.new = lambda pattern: None
        info.temperature_unit = "K"
        info.curve_members = {"1": {"member": member, "activities": [(action, 1.0)]}}
        info.get_temperature_loads()

        assert len(info.info) == 1
        assert len(info.text_info) == 1
        assert "ΔT=+25.00 K" in info.text_info[0]["text"]
        assert "ΔTy=-5.00 K" in info.text_info[0]["text"]

    def test_member_without_mesh_skips_cleanly(self):
        ifc = ifcopenshell.file()
        tool.Ifc.set(ifc)
        member = ifcopenshell.create_entity("IfcStructuralCurveMember", GlobalId=ifcopenshell.guid.new())
        load = ifc.createIfcStructuralLoadTemperature(DeltaTConstant=10.0)
        action = ifc.createIfcStructuralLinearAction(GlobalId=ifcopenshell.guid.new(), AppliedLoad=load)
        info = ShaderInfo()
        info.curve_members = {"1": {"member": member, "activities": [(action, 1.0)]}}
        info.get_temperature_loads()
        assert info.info == []
        assert info.text_info == []


class TestLoadsInATurnedModel(NewFile):
    """Global loads are given in their analysis model's axes, which RFEM points Z down, and drawn in Blender's"""

    def make_activity(self, item_class, activity_class, load_class, attributes, global_or_local="GLOBAL_COORDS"):
        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcProject")
        model = ifcopenshell.api.structural.add_structural_analysis_model(ifc)
        model.SharedPlacement = ifc.createIfcLocalPlacement(
            None,
            ifc.createIfcAxis2Placement3D(
                ifc.createIfcCartesianPoint((0.0, 0.0, 0.0)),
                ifc.createIfcDirection((0.0, 0.0, -1.0)),
                ifc.createIfcDirection((1.0, 0.0, 0.0)),
            ),
        )
        item = ifcopenshell.api.root.create_entity(ifc, ifc_class=item_class)
        ifcopenshell.api.structural.assign_structural_analysis_model(
            ifc, products=[item], structural_analysis_model=model
        )
        load = ifcopenshell.api.structural.add_structural_load(ifc, ifc_class=load_class)
        ifcopenshell.api.structural.edit_structural_load(ifc, structural_load=load, attributes=attributes)
        activity = ifcopenshell.api.structural.add_structural_activity(
            ifc, ifc_class=activity_class, applied_load=load, structural_member=item, global_or_local=global_or_local
        )
        tool.Structural.get_structural_props().reference_frame = "GLOBAL_COORDS"
        return activity

    def test_a_line_load_down_in_the_model_is_drawn_down(self):
        activity = self.make_activity(
            "IfcStructuralCurveMember",
            "IfcStructuralLinearAction",
            "IfcStructuralLoadLinearForce",
            {"LinearForceZ": 5.0, "LinearMomentY": 1.0},
        )
        values = ShaderInfo().parse_linear_loads_to_dict([(activity, 1.0)], np.eye(3))["constant force"]
        assert np.allclose(values, (0.0, 0.0, -5.0, 0.0, -1.0, 0.0))

    def test_an_area_load_down_in_the_model_is_drawn_down(self):
        activity = self.make_activity(
            "IfcStructuralSurfaceMember",
            "IfcStructuralPlanarAction",
            "IfcStructuralLoadPlanarForce",
            {"PlanarForceZ": 5.0},
        )
        assert np.allclose(ShaderInfo().get_planar_loads_values([(activity, 1.0)], np.eye(3)), (0.0, 0.0, -5.0))

    def test_a_point_load_is_turned_once(self):
        activity = self.make_activity(
            "IfcStructuralPointConnection",
            "IfcStructuralPointAction",
            "IfcStructuralLoadSingleForce",
            {"ForceZ": 5.0},
        )
        values = ShaderInfo().get_point_loads_values([(activity, 1.0)], np.eye(3))
        assert np.allclose(values[:3], (0.0, 0.0, -5.0))

    def test_a_local_load_is_not_turned_into_the_model_axes(self):
        activity = self.make_activity(
            "IfcStructuralSurfaceMember",
            "IfcStructuralPlanarAction",
            "IfcStructuralLoadPlanarForce",
            {"PlanarForceZ": 5.0},
            global_or_local="LOCAL_COORDS",
        )
        tool.Structural.get_structural_props().reference_frame = "LOCAL_COORDS"
        assert np.allclose(ShaderInfo().get_planar_loads_values([(activity, 1.0)], np.eye(3)), (0.0, 0.0, 5.0))


class TestAMomentTakesItsForcesColour(NewFile):
    """A couple applied with a force, in the same load, is drawn in the colour its force is drawn in"""

    def make_point(self, *attributes):
        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcProject")
        model = ifcopenshell.api.structural.add_structural_analysis_model(ifc)
        point = ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcStructuralPointConnection")
        ifcopenshell.api.structural.assign_structural_analysis_model(
            ifc, products=[point], structural_analysis_model=model
        )
        activities = []
        for values in attributes:
            load = ifcopenshell.api.structural.add_structural_load(ifc, ifc_class="IfcStructuralLoadSingleForce")
            ifcopenshell.api.structural.edit_structural_load(ifc, structural_load=load, attributes=values)
            activities.append(
                ifcopenshell.api.structural.add_structural_activity(
                    ifc, ifc_class="IfcStructuralPointAction", applied_load=load, structural_member=point
                )
            )
        props = tool.Structural.get_structural_props()
        props.reference_frame = "GLOBAL_COORDS"
        props.force_scale = 0.0
        return [(a, 1.0) for a in activities]

    def draw(self, items, mode):
        tool.Structural.get_structural_props().force_display = mode
        info = ShaderInfo()
        info.shader = MagicMock()
        info.shader.new.side_effect = lambda pattern: pattern
        info.force_colors = {}
        info.get_point_force_args(items, Vector((0.0, 0.0, 0.0)), np.eye(3))
        return info

    def draw_moments(self, info, items):
        info.info, info.text_info, info.pickables = [], [], []
        sources = info.get_point_moment_sources(items, np.eye(3))
        moments = info.get_point_loads_values(items, np.eye(3))[3:]
        info.get_point_moment_args(moments, np.zeros(3), np.eye(3), "", 1.0, sources)
        return sources

    def test_a_couple_with_its_force_is_drawn_in_its_colour(self):
        items = self.make_point({"ForceZ": -10.0, "MomentY": -5.0}, {"ForceX": 4.0})
        info = self.draw(items, "TIP_TO_TAIL")
        color = info.force_colors[items[0][0].id()]
        assert self.draw_moments(info, items) == [0, items[0][0].id(), 0]
        assert [i["uniforms"][0][1] for i in info.info if i["shader"] == "SINGLE MOMENT"] == [color]
        assert info.text_info[-1]["color"] == color

    def test_a_couple_can_be_clicked_to_edit_its_load(self):
        items = self.make_point({"ForceZ": -10.0, "MomentY": -5.0}, {"ForceX": 4.0})
        info = self.draw(items, "TIP_TO_TAIL")
        self.draw_moments(info, items)
        (pickable,) = info.pickables
        assert pickable["activity"] == items[0][0].id()
        assert pickable["focus"] == "moment"
        assert info.info[pickable["info"]]["shader"] == "SINGLE MOMENT"
        # Picked along its ring round the point, not at the point itself.
        assert all(np.isclose(np.linalg.norm(a), 0.3) for a, _ in pickable["segments"])
        # Its value too, which opens the dialog with the moment ready to type over.
        assert info.text_info[-1]["pickable"] == 0
        assert info.text_info[-1]["focus"] == "moment"

    def test_couples_from_two_loads_keep_the_axis_colour(self):
        items = self.make_point({"ForceZ": -10.0, "MomentY": -5.0}, {"ForceX": 4.0, "MomentY": 2.0})
        info = self.draw(items, "TIP_TO_TAIL")
        assert self.draw_moments(info, items) == [0, 0, 0]
        assert [i["uniforms"][0][1] for i in info.info if i["shader"] == "SINGLE MOMENT"] == [(0, 1, 0, 1)]
        assert info.pickables == []  # Their sum is no one load's to edit.

    def test_forces_drawn_in_components_give_no_colour(self):
        items = self.make_point({"ForceZ": -10.0, "MomentY": -5.0}, {"ForceX": 4.0})
        info = self.draw(items, "COMPONENTS")
        assert info.force_colors == {}
        self.draw_moments(info, items)
        assert [i["uniforms"][0][1] for i in info.info if i["shader"] == "SINGLE MOMENT"] == [(0, 1, 0, 1)]
        assert len(info.pickables) == 1  # Still its load's, to edit.


class TestLocalAxesTurnWithTheItem(NewFile):
    """An item's topology, Axis and face plane are in its own coordinates: its local axes turn with its object"""

    def make_item(self, ifc_class, item=None, rotation=None):
        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcProject")
        context = ifcopenshell.api.context.add_context(ifc, context_type="Model")
        element = ifcopenshell.api.root.create_entity(ifc, ifc_class=ifc_class)
        if item:
            element.Representation = ifc.createIfcProductDefinitionShape(
                Representations=[ifc.createIfcTopologyRepresentation(context, "Reference", "Edge", [item(ifc)])]
            )
        obj = bpy.data.objects.new("Item", None)
        bpy.context.scene.collection.objects.link(obj)
        if rotation:
            obj.matrix_world = Matrix.Rotation(math.radians(rotation[0]), 4, rotation[1])
        tool.Ifc.link(element, obj)
        return ifc, element

    def edge(self, ifc):
        start, end = (
            ifc.createIfcVertexPoint(ifc.createIfcCartesianPoint(p)) for p in ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0))
        )
        return ifc.createIfcEdge(start, end)

    def face(self, ifc):
        plane = ifc.createIfcPlane(ifc.createIfcAxis2Placement3D(ifc.createIfcCartesianPoint((0.0, 0.0, 0.0))))
        return ifc.createIfcFaceSurface(Bounds=[], FaceSurface=plane, SameSense=True)

    def test_a_curve_member(self):
        ifc, member = self.make_item("IfcStructuralCurveMember", self.edge, (90, "Z"))
        member.Axis = ifc.createIfcDirection((0.0, 0.0, 1.0))
        rotation = ShaderInfo().get_curve_member_rotation(member)
        assert np.allclose(rotation, ((0, -1, 0), (1, 0, 0), (0, 0, 1)), atol=1e-5)

    def test_a_surface_member(self):
        ifc, surface = self.make_item("IfcStructuralSurfaceMember", self.face, (90, "X"))
        rotation = ShaderInfo().get_surface_member_rotation(surface)
        assert np.allclose(rotation[:, 2], (0, -1, 0), atol=1e-5)

    def test_a_point_connection(self):
        ifc, point = self.make_item("IfcStructuralPointConnection", rotation=(90, "Z"))
        rotation = ShaderInfo().get_point_connection_rotation(point)
        assert np.allclose(rotation[:, 0], (0, 1, 0), atol=1e-5)

    def test_a_local_line_load_is_drawn_in_the_turned_axes(self):
        ifc, member = self.make_item("IfcStructuralCurveMember", self.edge, (90, "Z"))
        member.Axis = ifc.createIfcDirection((0.0, 0.0, 1.0))
        load = ifcopenshell.api.structural.add_structural_load(ifc, ifc_class="IfcStructuralLoadLinearForce")
        ifcopenshell.api.structural.edit_structural_load(ifc, structural_load=load, attributes={"LinearForceX": 5.0})
        activity = ifcopenshell.api.structural.add_structural_activity(
            ifc,
            ifc_class="IfcStructuralLinearAction",
            applied_load=load,
            structural_member=member,
            global_or_local="LOCAL_COORDS",
        )
        tool.Structural.get_structural_props().reference_frame = "GLOBAL_COORDS"
        info = ShaderInfo()
        rotation = info.get_curve_member_rotation(member)
        values = info.parse_linear_loads_to_dict([(activity, 1.0)], rotation)["constant force"]
        assert np.allclose(values[:3], (0.0, 5.0, 0.0), atol=1e-5)


class TestLoadsPerProjectedLength(NewFile):
    """Snow on a rafter is given per horizontal length: per length of the member projected across the load"""

    def make_load(self, projected_or_true="PROJECTED_LENGTH", global_or_local="GLOBAL_COORDS"):
        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcProject")
        context = ifcopenshell.api.context.add_context(ifc, context_type="Model")
        member = ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcStructuralCurveMember")
        # A rafter at 60 degrees to the horizontal: its horizontal projection is half its length.
        start, end = (
            ifc.createIfcVertexPoint(ifc.createIfcCartesianPoint(p))
            for p in ((0.0, 0.0, 0.0), (1.0, 0.0, math.sqrt(3.0)))
        )
        member.Representation = ifc.createIfcProductDefinitionShape(
            Representations=[
                ifc.createIfcTopologyRepresentation(context, "Reference", "Edge", [ifc.createIfcEdge(start, end)])
            ]
        )
        member.Axis = ifc.createIfcDirection((0.0, 1.0, 0.0))
        obj = bpy.data.objects.new("Member", None)
        bpy.context.scene.collection.objects.link(obj)
        tool.Ifc.link(member, obj)
        load = ifcopenshell.api.structural.add_structural_load(ifc, ifc_class="IfcStructuralLoadLinearForce")
        ifcopenshell.api.structural.edit_structural_load(ifc, structural_load=load, attributes={"LinearForceZ": -2.0})
        activity = ifcopenshell.api.structural.add_structural_activity(
            ifc,
            ifc_class="IfcStructuralLinearAction",
            applied_load=load,
            structural_member=member,
            global_or_local=global_or_local,
        )
        activity.ProjectedOrTrue = projected_or_true
        tool.Structural.get_structural_props().reference_frame = "GLOBAL_COORDS"
        info = ShaderInfo()
        return info, activity, info.get_curve_member_rotation(member)

    def test_it_is_added_to_others_per_true_length(self):
        info, activity, rotation = self.make_load()
        values = info.parse_linear_loads_to_dict([(activity, 1.0)], rotation)["constant force"]
        assert np.allclose(values[:3], (0.0, 0.0, -1.0))

    def test_it_is_drawn_on_its_own_as_given(self):
        info, activity, rotation = self.make_load()
        values = info.parse_linear_loads_to_dict([(activity, 1.0)], rotation, per_true_length=False)
        assert np.allclose(values["constant force"][:3], (0.0, 0.0, -2.0))

    def test_a_load_per_true_length_is_as_given(self):
        info, activity, rotation = self.make_load(projected_or_true="TRUE_LENGTH")
        values = info.parse_linear_loads_to_dict([(activity, 1.0)], rotation)["constant force"]
        assert np.allclose(values[:3], (0.0, 0.0, -2.0))


class TestAreaLoadsPerProjectedArea(NewFile):
    """Snow on a pitched roof is given per plan area: per area of the member projected across the load"""

    def make_load(self, projected_or_true="PROJECTED_LENGTH"):
        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcProject")
        member = ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcStructuralSurfaceMember")
        load = ifcopenshell.api.structural.add_structural_load(ifc, ifc_class="IfcStructuralLoadPlanarForce")
        ifcopenshell.api.structural.edit_structural_load(ifc, structural_load=load, attributes={"PlanarForceZ": -2.0})
        activity = ifcopenshell.api.structural.add_structural_activity(
            ifc, ifc_class="IfcStructuralPlanarAction", applied_load=load, structural_member=member
        )
        activity.ProjectedOrTrue = projected_or_true
        tool.Structural.get_structural_props().reference_frame = "GLOBAL_COORDS"
        # A roof pitched at 60 degrees: its plan area is half its area. Its normal is the third column.
        s, c = math.sin(math.radians(60)), math.cos(math.radians(60))
        rotation = np.array(((c, 0.0, -s), (0.0, 1.0, 0.0), (s, 0.0, c)))
        return ShaderInfo(), activity, rotation

    def test_it_is_added_to_others_per_true_area(self):
        info, activity, rotation = self.make_load()
        assert np.allclose(info.get_planar_loads_values([(activity, 1.0)], rotation), (0.0, 0.0, -1.0))

    def test_it_is_drawn_as_given(self):
        info, activity, rotation = self.make_load()
        values = info.get_planar_loads_values([(activity, 1.0)], rotation, per_true_area=False)
        assert np.allclose(values, (0.0, 0.0, -2.0))

    def test_a_load_per_true_area_is_as_given(self):
        info, activity, rotation = self.make_load(projected_or_true="TRUE_LENGTH")
        assert np.allclose(info.get_planar_loads_values([(activity, 1.0)], rotation), (0.0, 0.0, -2.0))


class TestLineForcesAlongTheirResultant(NewIfc):
    """A line load's force components are drawn as one load along their resultant, as an area load is"""

    def load(self, constant=0.0, polyline=()):
        return {"constant": constant, "quadratic": 0.0, "sinus": 0.0, "polyline": [list(p) for p in polyline]}

    def test_a_uniform_load(self):
        loads = {"fx": self.load(3.0), "fy": self.load(), "fz": self.load(4.0)}
        direction, resultant, largest = ShaderInfo().resolve_linear_forces(loads)
        assert np.allclose(direction, (0.6, 0.0, 0.8))
        assert resultant["constant"] == 5.0 and largest == 5.0

    def test_a_load_turning_along_the_member_stays_in_components(self):
        loads = {
            "fx": self.load(polyline=((0.0, 1.0), (1.0, 0.0))),
            "fy": self.load(),
            "fz": self.load(polyline=((0.0, 0.0), (1.0, 1.0))),
        }
        assert ShaderInfo().resolve_linear_forces(loads) is None

    def make_member(self):
        props = tool.Structural.get_structural_props()
        props.structural_item_class = "IfcStructuralCurveMember"
        bpy.ops.bim.add_structural_item()
        obj = bpy.context.active_object
        bpy.ops.object.select_all(action="DESELECT")
        obj.select_set(True)
        return tool.Ifc.get_entity(obj)

    def get_force_diagrams(self):
        info = ShaderInfo()
        info.shader = MagicMock()
        info.shader.new.side_effect = lambda pattern: pattern
        info.curve_members = {}
        info.get_structural_elements_and_activities()
        info.get_linear_loads()
        return [i["uniforms"][0][1] for i in info.info if i["shader"] != "DISTRIBUTED MOMENT"]

    def test_a_local_load_on_a_tilted_member_is_drawn_once(self):
        member = self.make_member()
        bpy.ops.bim.apply_structural_load(load_group="0", axes="LOCAL_COORDS", y=-5.0)
        ifcopenshell.api.structural.edit_structural_item_axis(tool.Ifc.get(), structural_item=member, axis=(0, -1, 1))
        props = tool.Structural.get_structural_props()
        props.reference_frame = "GLOBAL_COORDS"
        assert self.get_force_diagrams() == [(1, 1, 1, 1)]
        props.force_display = "COMPONENTS"
        assert self.get_force_diagrams() == [(0, 1, 0, 1), (0, 0, 1, 1)]

    def test_each_applied_load_is_drawn_on_its_own(self):
        self.make_member()
        bpy.ops.bim.apply_structural_load(load_group="0", axes="LOCAL_COORDS", y=-5.0)
        (case,) = tool.Ifc.get().by_type("IfcStructuralLoadCase")
        bpy.ops.bim.apply_structural_load(load_group=str(case.id()), axes="GLOBAL_COORDS", y=-3.0, z=-4.0)
        props = tool.Structural.get_structural_props()
        props.reference_frame = "GLOBAL_COORDS"
        assert self.get_force_diagrams() == [(1, 1, 1, 1), (1, 1, 1, 1)]
        props.force_display = "COMPONENTS"
        assert self.get_force_diagrams() == [(0, 1, 0, 1), (0, 0, 1, 1)]

    def get_scale(self):
        info = ShaderInfo()
        info.shader = MagicMock()
        info.get_structural_elements_and_activities()
        info.get_linear_loads()
        return {u[1] for i in info.info for u in i["uniforms"] if u[0] == "maxload"}

    def test_a_load_keeps_its_length_as_another_turns(self):
        member = self.make_member()
        bpy.ops.bim.apply_structural_load(load_group="0", axes="LOCAL_COORDS", y=-5.0)
        (case,) = tool.Ifc.get().by_type("IfcStructuralLoadCase")
        bpy.ops.bim.apply_structural_load(load_group=str(case.id()), axes="GLOBAL_COORDS", z=-4.0)
        tool.Structural.get_structural_props().reference_frame = "GLOBAL_COORDS"
        assert self.get_scale() == {5.0}
        # Local Y now points down, along the global load: their sum would be 9.
        ifcopenshell.api.structural.edit_structural_item_axis(tool.Ifc.get(), structural_item=member, axis=(0, -1, 0))
        assert self.get_scale() == {5.0}

    def get_labels(self):
        info = ShaderInfo()
        info.shader = MagicMock()
        info.get_structural_elements_and_activities()
        info.get_linear_loads()
        return {t["text"] for t in info.text_info}

    def test_a_load_per_projected_length_is_labelled_so(self):
        self.make_member()
        bpy.ops.bim.apply_structural_load(load_group="0", projected=True, z=-2.0)
        props = tool.Structural.get_structural_props()
        props.reference_frame = "GLOBAL_COORDS"
        labels = self.get_labels()
        assert labels and all(label.endswith(" projected") for label in labels)
        props.force_display = "COMPONENTS"
        # Added to others, it is per true length, and not labelled.
        assert not any(label.endswith(" projected") for label in self.get_labels())

    def test_loads_on_different_members_share_a_scale(self):
        self.make_member()
        bpy.ops.bim.apply_structural_load(load_group="0", z=-4.0)
        (case,) = tool.Ifc.get().by_type("IfcStructuralLoadCase")
        bpy.context.scene.cursor.location = (0.0, 5.0, 0.0)
        self.make_member()
        bpy.ops.bim.apply_structural_load(load_group=str(case.id()), z=-10.0)
        tool.Structural.get_structural_props().reference_frame = "GLOBAL_COORDS"
        assert len(self.get_force_diagrams()) == 2
        assert self.get_scale() == {10.0}

    def test_each_component_has_its_own_points(self):
        self.make_member()
        bpy.ops.bim.apply_structural_load(load_group="0", y=-3.0, z=-4.0)
        member_length = 1.0
        info = ShaderInfo()
        info.get_structural_elements_and_activities()
        (value,) = info.curve_members.values()
        loads = info.process_total_linear_loads(value["activities"], np.eye(3), member_length)["linear loads"]
        assert len(loads["fy"]["polyline"]) == len(loads["fz"]["polyline"]) == 2


class TestPointMoments(NewFile):
    def test_a_negligible_moment_is_not_drawn(self):
        # RFEM writes leftovers such as 1.9e-308 where a component is unset, too small to give a direction.
        info = ShaderInfo()
        info.shader = MagicMock()  # No GPU in background mode.
        with np.errstate(divide="raise", invalid="raise"):
            info.get_point_moment_args((1.94069306614094e-308, 0.0, 5.0), (0.0, 0.0, 0.0), np.eye(3))
        assert [i["uniforms"][0][1] for i in info.info] == [(0, 0, 1, 1)]


class TestPickingLineAndAreaLoads(NewIfc):
    """A line or area load's drawing can be clicked to edit its load, as a point force's arrow can"""

    def make_item(self, ifc_class, location=(0.0, 0.0, 0.0)):
        props = tool.Structural.get_structural_props()
        props.structural_item_class = ifc_class
        bpy.context.scene.cursor.location = location
        bpy.ops.bim.add_structural_item()
        obj = bpy.context.active_object
        bpy.ops.object.select_all(action="DESELECT")
        obj.select_set(True)
        return tool.Ifc.get_entity(obj)

    def apply(self, **values):
        cases = tool.Ifc.get().by_type("IfcStructuralLoadCase")
        bpy.ops.bim.apply_structural_load(load_group=str(cases[0].id()) if cases else "0", **values)

    def draw(self, linear=True):
        info = ShaderInfo()
        info.shader = MagicMock()
        info.get_force_units()
        info.get_structural_elements_and_activities()
        info.get_linear_loads() if linear else info.get_planar_loads()
        return info

    def activities(self, item):
        return [a.id() for a in ifcopenshell.util.structural.get_item_activities(item)]

    def test_a_line_load_is_picked_along_its_edge(self):
        member = self.make_item("IfcStructuralCurveMember")
        self.apply(z=-5.0)
        tool.Structural.get_structural_props().reference_frame = "GLOBAL_COORDS"
        info = self.draw()
        (pickable,) = info.pickables
        assert pickable["activity"] in self.activities(member)
        assert pickable["anywhere"] and pickable["segments"]
        assert info.info[pickable["info"]]["shader"] is not None
        # Along the edge of the load, where its value is labelled, not along the member.
        label = next(t["position"] for t in info.text_info if t["text"].startswith("5"))
        points = [np.array(p) for segment in pickable["segments"] for p in segment]
        assert min(np.linalg.norm(p - np.array(label)) for p in points) < 1e-6

    def test_each_line_load_drawn_on_its_own_is_its_own(self):
        member = self.make_item("IfcStructuralCurveMember")
        self.apply(z=-5.0)
        self.apply(x=3.0, z=-4.0)
        props = tool.Structural.get_structural_props()
        props.reference_frame = "GLOBAL_COORDS"
        props.force_display = "BOTH"
        assert sorted(p["activity"] for p in self.draw().pickables) == sorted(self.activities(member))

    def test_line_loads_drawn_as_their_sum_are_no_one_load(self):
        self.make_item("IfcStructuralCurveMember")
        self.apply(z=-5.0)
        props = tool.Structural.get_structural_props()
        props.reference_frame = "GLOBAL_COORDS"
        props.force_display = "COMPONENTS"
        assert len(self.draw().pickables) == 1  # One load: its components are it.
        self.apply(z=-4.0)
        assert self.draw().pickables == []

    def test_an_area_load_is_picked_along_its_outline(self):
        surface = self.make_item("IfcStructuralSurfaceMember")
        self.apply(z=-2.0)
        tool.Structural.get_structural_props().reference_frame = "GLOBAL_COORDS"
        info = self.draw(linear=False)
        (pickable,) = info.pickables
        assert pickable["activity"] in self.activities(surface)
        assert pickable["anywhere"] and len(pickable["segments"]) >= 4  # Round the surface, at the load's edge.
        assert all(not np.allclose(a, b) for a, b in pickable["segments"])

    def test_an_area_load_drawn_with_another_is_no_one_load(self):
        self.make_item("IfcStructuralSurfaceMember")
        self.apply(z=-2.0)
        self.apply(z=-1.0)
        tool.Structural.get_structural_props().reference_frame = "GLOBAL_COORDS"
        assert self.draw(linear=False).pickables == []


class TestAreaLoadLabels(NewIfc):
    def make_surface(self, location=(0.0, 0.0, 0.0), rotation=(0.0, 0.0, 0.0)):
        props = tool.Structural.get_structural_props()
        props.force_decimals = 2  # As Bonsai's default; the calculator's is the book's, 0.
        props.structural_item_class = "IfcStructuralSurfaceMember"
        bpy.context.scene.cursor.location = location
        bpy.ops.bim.add_structural_item()
        obj = bpy.context.active_object
        obj.rotation_euler = rotation
        bpy.context.view_layer.update()
        bpy.ops.object.select_all(action="DESELECT")
        obj.select_set(True)
        return obj

    def get_planar_loads(self) -> ShaderInfo:
        info = ShaderInfo()
        info.shader = MagicMock()
        info.planar_force_unit = "kN/m2"
        info.get_structural_elements_and_activities()
        info.get_planar_loads()
        return info

    def test_a_load_normal_to_a_wall_is_labelled_in_either_frame(self):
        # Local Z of the wall is global -Y: wind on it is horizontal, so its global Z is 0.
        self.make_surface(rotation=(math.pi / 2, 0.0, 0.0))
        bpy.ops.bim.apply_structural_load(load_group="0", axes="LOCAL_COORDS", z=-0.8)
        props = tool.Structural.get_structural_props()
        props.reference_frame = "LOCAL_COORDS"
        assert [t["text"] for t in self.get_planar_loads().text_info] == ["Z -0.80 kN/m2"]
        props.reference_frame = "GLOBAL_COORDS"
        assert [t["text"] for t in self.get_planar_loads().text_info] == ["Y 0.80 kN/m2"]

    def test_a_load_with_several_components_gives_each(self):
        self.make_surface()
        bpy.ops.bim.apply_structural_load(load_group="0", x=0.5, z=-2.0)
        tool.Structural.get_structural_props().reference_frame = "GLOBAL_COORDS"
        assert [t["text"] for t in self.get_planar_loads().text_info] == ["X 0.50, Z -2.00 kN/m2"]

    def test_the_label_follows_force_decimals_and_the_load_colour(self):
        self.make_surface()
        bpy.ops.bim.apply_structural_load(load_group="0", z=-2.0)
        props = tool.Structural.get_structural_props()
        props.reference_frame = "GLOBAL_COORDS"
        props.force_decimals = 1
        (label,) = self.get_planar_loads().text_info
        assert label["text"] == "Z -2.0 kN/m2"
        assert label["color"] == PLANAR_LOAD_COLOR
        props.force_decimals = 0
        bpy.ops.bim.apply_structural_load(
            load_group=str(tool.Ifc.get().by_type("IfcStructuralLoadCase")[0].id()), z=1.8
        )
        # The sum, -0.2, rounds to nothing: its largest component is still given.
        assert [t["text"] for t in self.get_planar_loads().text_info] == ["Z -0.2 kN/m2"]

    def test_loads_on_different_surfaces_share_a_scale(self):
        self.make_surface()
        bpy.ops.bim.apply_structural_load(load_group="0", z=-2.0)
        (case,) = tool.Ifc.get().by_type("IfcStructuralLoadCase")
        self.make_surface(location=(5.0, 0.0, 0.0))
        bpy.ops.bim.apply_structural_load(load_group=str(case.id()), z=-10.0)
        tool.Structural.get_structural_props().reference_frame = "GLOBAL_COORDS"
        heights = []
        for drawn in self.get_planar_loads().info:
            positions = drawn["args"]["position"]
            heights.append(round(float(positions[1][2] - positions[0][2]), 6))
        # Drawn on the side the load comes from, the larger 0.2 high.
        assert sorted(heights) == [0.04, 0.2]

    def test_a_negligible_load_is_not_drawn(self):
        # RFEM writes leftovers such as 1.9e-308 where a component is unset.
        self.make_surface()
        bpy.ops.bim.apply_structural_load(load_group="0", x=1.0)
        # Set in the file: the operator's float properties are single precision, and would make it 0.
        (load,) = tool.Ifc.get().by_type("IfcStructuralLoadPlanarForce")
        load.PlanarForceX = 1.94069306614094e-308
        tool.Structural.get_structural_props().reference_frame = "GLOBAL_COORDS"
        info = self.get_planar_loads()
        assert info.text_info == []
        assert info.info == []
