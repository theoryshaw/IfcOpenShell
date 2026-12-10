# This file was generated with the assistance of an AI coding tool.

import math
from types import SimpleNamespace
from unittest import mock

import bpy
import ifcopenshell
import ifcopenshell.api.group
import ifcopenshell.api.root
import ifcopenshell.api.structural
import ifcopenshell.api.unit
import ifcopenshell.guid
import ifcopenshell.util.element
import ifcopenshell.util.placement
import ifcopenshell.util.representation
import ifcopenshell.util.structural
import ifcopenshell.util.unit
import pytest
from mathutils import Vector

import bonsai.bim.module.structural.ui as ui
import bonsai.tool as tool
from bonsai.bim.module.structural.data import LoadGroupDecorationData, StructuralLoadCasesData, StructuralLoadsData
from bonsai.bim.module.structural.decorator import LoadsDecorator
from bonsai.bim.module.structural.operator import PickStructuralLoads, StructuralForceInput, get_load_unit_symbol
from bonsai.bim.module.structural.ui import BIM_PT_structural_loads
from test.bim.bootstrap import NewFile


class TestLoadBoundaryConditions(NewFile):
    def test_filtering_duplicate_names(self):
        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        ifc.createIfcBoundaryNodeCondition(Name="Fixed")
        ifc.createIfcBoundaryNodeCondition(Name="Fixed")
        ifc.createIfcBoundaryNodeCondition(Name="Pinned")
        props = tool.Structural.get_structural_props()
        props.filtered_boundary_conditions = True
        bpy.ops.bim.load_boundary_conditions()
        assert sorted(c.name for c in props.boundary_conditions) == ["Pinned"]


class TestEnableEditingStructuralItemAxis(NewFile):
    def test_starting_square_to_a_member_stood_up_along_its_axis(self):
        bpy.ops.bim.create_project()
        props = tool.Root.get_root_props()
        props.ifc_product, props.ifc_class, props.representation_template = (
            "IfcStructuralItem",
            "IfcStructuralCurveMember",
            "EDGE",
        )
        bpy.ops.bim.add_element(skip_dialog=True)
        member = tool.Ifc.get().by_type("IfcStructuralCurveMember")[0]
        obj = tool.Ifc.get_object(member)
        bpy.context.view_layer.objects.active = obj
        obj.data.vertices[1].co = obj.data.vertices[0].co + Vector((0.0, 0.0, 3.0))
        assert member.Axis.DirectionRatios == (0.0, 0.0, 1.0)  # Now parallel to the member.

        bpy.ops.bim.enable_editing_structural_item_axis()
        empty = tool.Structural.get_object_structural_props(obj).axis_empty
        x, y, z = (empty.matrix_world.col[i].to_3d() for i in range(3))
        assert abs(x.dot(Vector((0.0, 0.0, 1.0)))) == pytest.approx(1.0)
        assert y.length == pytest.approx(1.0)
        assert abs(z.dot(x)) < 1e-6

        bpy.ops.bim.edit_structural_item_axis()
        assert abs(Vector(member.Axis.DirectionRatios).normalized().z) < 1e-6

    def add_member(self) -> tuple:
        props = tool.Root.get_root_props()
        props.ifc_product, props.ifc_class, props.representation_template = (
            "IfcStructuralItem",
            "IfcStructuralCurveMember",
            "EDGE",
        )
        bpy.ops.bim.add_element(skip_dialog=True)
        member = tool.Ifc.get().by_type("IfcStructuralCurveMember")[-1]
        obj = tool.Ifc.get_object(member)
        bpy.context.view_layer.objects.active = obj
        return member, obj

    def test_keeping_the_axis_of_a_member_rotated_as_a_whole(self):
        # Axis is relative to the member's placement, as its edge is, so it turns with the member.
        bpy.ops.bim.create_project()
        member, obj = self.add_member()
        obj.rotation_euler = (0.0, math.radians(90), 0.0)
        obj.location = (2.0, 3.0, 4.0)
        bpy.context.view_layer.update()
        bpy.ops.bim.enable_editing_structural_item_axis()
        empty = tool.Structural.get_object_structural_props(obj).axis_empty
        assert tool.Structural.get_object_structural_props(obj).axis_angle == pytest.approx(0.0)
        # At the edge's start, wherever the member is.
        assert (empty.matrix_world.translation - obj.matrix_world @ obj.data.vertices[0].co).length < 1e-6
        bpy.ops.bim.edit_structural_item_axis()
        assert tuple(Vector(member.Axis.DirectionRatios)) == pytest.approx((0.0, 0.0, 1.0), abs=1e-6)

    def test_projecting_an_axis_nearly_along_the_member(self):
        bpy.ops.bim.create_project()
        member, obj = self.add_member()
        angle = math.radians(1)
        ifcopenshell.api.structural.edit_structural_item_axis(
            tool.Ifc.get(), structural_item=member, axis=(math.cos(angle), 0.0, math.sin(angle))
        )
        bpy.ops.bim.enable_editing_structural_item_axis()
        bpy.ops.bim.edit_structural_item_axis()
        assert tuple(Vector(member.Axis.DirectionRatios)) == pytest.approx((0.0, 0.0, 1.0), abs=1e-6)

    def test_rolling_the_axis_about_the_member(self):
        bpy.ops.bim.create_project()
        member, obj = self.add_member()
        obj.rotation_euler = (0.0, 0.0, math.radians(90))  # Along world Y; the roll is about the member itself.
        bpy.context.view_layer.update()
        bpy.ops.bim.enable_editing_structural_item_axis()
        tool.Structural.get_object_structural_props(obj).axis_angle = 90.0
        bpy.ops.bim.edit_structural_item_axis()
        assert tuple(Vector(member.Axis.DirectionRatios)) == pytest.approx((0.0, -1.0, 0.0), abs=1e-6)


class TestAddCurveItem(NewFile):
    def test_adding_a_curve_member_in_ifc2x3_which_has_no_axis(self):
        tool.Project.get_project_props().export_schema = "IFC2X3"
        bpy.ops.bim.create_project()
        props = tool.Root.get_root_props()
        props.ifc_product, props.ifc_class, props.representation_template = (
            "IfcStructuralItem",
            "IfcStructuralCurveMember",
            "EDGE",
        )
        bpy.ops.bim.add_element(skip_dialog=True)
        assert tool.Ifc.get().by_type("IfcStructuralCurveMember")


class TestSelectStructuralAnalysisModelItems(NewFile):
    def add_member(self):
        props = tool.Root.get_root_props()
        props.ifc_product, props.ifc_class, props.representation_template = (
            "IfcStructuralItem",
            "IfcStructuralCurveMember",
            "EDGE",
        )
        bpy.ops.bim.add_element(skip_dialog=True)
        return tool.Ifc.get_entity(bpy.context.active_object)

    def deselect(self):
        for obj in bpy.data.objects:
            obj.select_set(False)

    def selected(self):
        return {tool.Ifc.get_entity(o) for o in bpy.data.objects if o.select_get()}

    def test_selecting_the_items_of_a_model_or_of_none(self):
        bpy.ops.bim.create_project()
        in_model, in_none = self.add_member(), self.add_member()
        ifc_file = tool.Ifc.get()
        model = ifcopenshell.api.structural.add_structural_analysis_model(ifc_file)
        ifcopenshell.api.structural.assign_structural_analysis_model(
            ifc_file, products=[in_model], structural_analysis_model=model
        )

        self.deselect()
        bpy.ops.bim.select_structural_analysis_model_items(structural_analysis_model=model.id())
        assert self.selected() == {in_model}

        self.deselect()
        bpy.ops.bim.select_structural_analysis_model_items(structural_analysis_model=0)
        assert self.selected() == {in_none}


class TestLoadStructuralLoads(NewFile):
    def test_unused_only(self):
        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        point = ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcStructuralPointConnection")
        used = ifcopenshell.api.structural.add_structural_load(
            ifc, name="Used", ifc_class="IfcStructuralLoadSingleForce"
        )
        ifcopenshell.api.structural.add_structural_load(ifc, name="Unused", ifc_class="IfcStructuralLoadSingleForce")
        activity = ifcopenshell.api.structural.add_structural_activity(
            ifc, applied_load=used, structural_member=point, ifc_class="IfcStructuralPointAction"
        )
        case = ifcopenshell.api.structural.add_structural_load_case(ifc, name="Case")
        ifcopenshell.api.group.assign_group(ifc, products=[activity], group=case)
        props = tool.Structural.get_structural_props()
        props.show_unused_loads_only = True  # Which lists the loads again.
        assert [load.name for load in props.structural_loads] == ["Unused"]
        props.show_unused_loads_only = False
        assert sorted(load.name for load in props.structural_loads) == ["Unused", "Used"]

    def test_clicking_a_load_selects_the_items_it_is_applied_to(self):
        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        shared = ifcopenshell.api.structural.add_structural_load(
            ifc, name="Shared", ifc_class="IfcStructuralLoadSingleForce"
        )
        ifcopenshell.api.structural.add_structural_load(ifc, name="Unused", ifc_class="IfcStructuralLoadSingleForce")
        objects = {}
        for name in ("A", "B", "C"):
            element = ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcStructuralPointConnection", name=name)
            obj = bpy.data.objects.new(name, None)
            bpy.context.scene.collection.objects.link(obj)
            tool.Ifc.link(element, obj)
            objects[name] = obj
        for name in ("A", "B"):
            ifcopenshell.api.structural.add_structural_activity(
                ifc,
                applied_load=shared,
                structural_member=tool.Ifc.get_entity(objects[name]),
                ifc_class="IfcStructuralPointAction",
            )
        objects["C"].select_set(True)
        bpy.ops.bim.load_structural_loads()
        props = tool.Structural.get_structural_props()
        names = [load.name for load in props.structural_loads]
        props.active_structural_load_index = names.index("Shared")
        assert sorted(obj.name for obj in bpy.context.selected_objects) == ["A", "B"]
        assert bpy.context.view_layer.objects.active in (objects["A"], objects["B"])
        props.active_structural_load_index = names.index("Unused")
        assert sorted(obj.name for obj in bpy.context.selected_objects) == ["A", "B"]  # Kept, as nothing to select.
        bpy.ops.bim.select_structural_load_items(index=names.index("Shared"))
        assert sorted(obj.name for obj in bpy.context.selected_objects) == ["A", "B"]
        objects["C"].select_set(True)  # Clicked again, the same load selects its items again.
        bpy.ops.bim.select_structural_load_items(index=names.index("Shared"))
        assert sorted(obj.name for obj in bpy.context.selected_objects) == ["A", "B"]

        bpy.ops.bim.click_structural_load(index=names.index("Shared"))  # The calculator's button, as it.
        assert sorted(obj.name for obj in bpy.context.selected_objects) == ["A", "B"]


class TestSoloingALoad(NewFile):
    """Problem 2.24's 10 k square to the chord at P, 14 out and 8 down from A, level with B: one load definition in
    "About A" and "About B", with 4 k down at Q, 14 out and 16 down, in "About A" only"""

    def add_point(self, ifc, name, x, z):
        point = ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcStructuralPointConnection", name=name)
        mesh = bpy.data.meshes.new(name)
        mesh.from_pydata([(0.0, 0.0, 0.0)], [], [])
        obj = bpy.data.objects.new(name, mesh)
        obj.location = (x, 0.0, z)
        bpy.context.scene.collection.objects.link(obj)
        tool.Ifc.link(point, obj)
        return point

    def apply(self, ifc, load, point, case):
        activity = ifcopenshell.api.structural.add_structural_activity(
            ifc, applied_load=load, structural_member=point, ifc_class="IfcStructuralPointAction"
        )
        ifcopenshell.api.group.assign_group(ifc, products=[activity], group=case)

    def setup_cases(self):
        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcProject")
        points = {
            "A": self.add_point(ifc, "A", 0.0, 0.0),
            "B": self.add_point(ifc, "B", 0.0, -8.0),
            "P": self.add_point(ifc, "P", 14.0, -8.0),
            "Q": self.add_point(ifc, "Q", 14.0, -16.0),
        }
        bpy.context.view_layer.update()
        about_a = ifcopenshell.api.structural.add_structural_load_case(ifc, name="About A")
        about_b = ifcopenshell.api.structural.add_structural_load_case(ifc, name="About B")
        tool.Structural.set_moment_centre(about_a, points["A"])
        tool.Structural.set_moment_centre(about_b, points["B"])
        ten = ifcopenshell.api.structural.add_structural_load(
            ifc, name="10 k", ifc_class="IfcStructuralLoadSingleForce"
        )
        c = 10.0 / math.sqrt(2)
        ifcopenshell.api.structural.edit_structural_load(
            ifc, structural_load=ten, attributes={"ForceX": c, "ForceZ": c}
        )
        four = ifcopenshell.api.structural.add_structural_load(
            ifc, name="4 k", ifc_class="IfcStructuralLoadSingleForce"
        )
        ifcopenshell.api.structural.edit_structural_load(ifc, structural_load=four, attributes={"ForceZ": -4.0})
        for case in (about_a, about_b):
            self.apply(ifc, ten, points["P"], case)
        self.apply(ifc, four, points["Q"], about_a)
        LoadGroupDecorationData.is_loaded = False
        bpy.ops.bim.load_structural_loads()
        props = tool.Structural.get_structural_props()
        index = [load.name for load in props.structural_loads].index("10 k")
        return ifc, about_a, about_b, ten, four, index

    def test_shift_click_solos_and_again_brings_back_what_was_shown(self):
        ifc, about_a, about_b, ten, four, index = self.setup_cases()
        props = tool.Structural.get_structural_props()
        assert not props.show_loads
        with mock.patch.object(LoadsDecorator, "update"):
            bpy.ops.bim.click_structural_load(index=index, solo=True)
            assert tool.Structural.get_solo_load() == ten
            assert props.show_loads
            assert [obj.name for obj in bpy.context.selected_objects] == ["P"]  # Its item selected and active.
            assert bpy.context.view_layer.objects.active.name == "P"
            bpy.ops.bim.click_structural_load(index=index, solo=True)
            assert tool.Structural.get_solo_load() is None
            assert not props.show_loads

    def test_an_applied_loads_button_selects_its_item_and_with_shift_solos_its_load(self):
        ifc, about_a, about_b, ten, four, index = self.setup_cases()
        activity = next(a for a in ifc.by_type("IfcStructuralActivity") if a.AppliedLoad == four)
        with mock.patch.object(LoadsDecorator, "update"):
            bpy.ops.bim.click_structural_activity(activity=activity.id())
            assert [obj.name for obj in bpy.context.selected_objects] == ["Q"]
            assert bpy.context.view_layer.objects.active.name == "Q"
            assert tool.Structural.get_solo_load() is None
            bpy.ops.bim.click_structural_activity(activity=activity.id(), solo=True)
            assert tool.Structural.get_solo_load() == four
            bpy.ops.bim.click_structural_activity(activity=activity.id(), solo=True)
            assert tool.Structural.get_solo_load() is None

    def test_showing_a_load_case_ends_the_solo(self):
        ifc, about_a, about_b, ten, four, index = self.setup_cases()
        with mock.patch.object(LoadsDecorator, "update"):
            bpy.ops.bim.click_structural_load(index=index, solo=True)
            bpy.ops.bim.show_structural_load_case(load_case=about_b.id())
            assert tool.Structural.get_solo_load() is None
            props = tool.Structural.get_structural_props()
            assert props.show_loads and props.load_group_to_show == str(about_b.id())
            bpy.ops.bim.click_structural_load(index=index, solo=True)
            bpy.ops.bim.end_structural_load_solo()
            assert props.show_loads and props.load_group_to_show == str(about_b.id())  # As it was before.

    def test_the_soloed_load_is_drawn_alone_and_once_naming_its_load_cases(self):
        from bonsai.bim.module.structural.shader import DecorationShader

        ifc, about_a, about_b, ten, four, index = self.setup_cases()
        with mock.patch.object(DecorationShader, "new", return_value=None):
            LoadsDecorator.update_solo(ten)
        values = [t["text"] for t in LoadsDecorator.text_info if t.get("force_of")]
        assert len(values) == 1 and values[0].startswith("About A, About B: ")
        assert any(e.get("primitive", {}).get("type") == "ARROW" for e in LoadsDecorator.shader_info)
        # Only the 10 k at P: not the 4 k at Q, nor either load case's moments, which are drawn about A and B.
        drawn = LoadsDecorator.shader_info + LoadsDecorator.text_info
        assert {e.get("object") for e in drawn} == {"P"}
        LoadsDecorator.shader_info, LoadsDecorator.text_info, LoadsDecorator.pickables = [], [], []


class TestShowingSeveralLoadCases(NewFile):
    """Eyes show several load cases at once, one of them active, whose moments are drawn"""

    def setup_cases(self):
        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        model = ifcopenshell.api.structural.add_structural_analysis_model(ifc)
        cases = [ifcopenshell.api.structural.add_structural_load_case(ifc, name=n) for n in ("A", "B", "C")]
        model.LoadedBy = cases
        LoadGroupDecorationData.is_loaded = False
        props = tool.Structural.get_structural_props()
        props.activity_type = "Action"
        props.show_loads = False
        tool.Structural.set_also_shown_ids([])
        return cases, props

    def click(self, case, mode="CLICK"):
        bpy.ops.bim.show_structural_load_case(load_case=case.id(), mode=mode)

    def state(self, props):
        active = props.load_group_to_show if props.show_loads else None
        return active, tool.Structural.get_also_shown_ids() if props.show_loads else []

    def test_clicking_eyes_shows_several_with_the_last_active(self):
        (a, b, c), props = self.setup_cases()
        self.click(a)
        assert self.state(props) == (str(a.id()), [])
        self.click(b)  # Shown with A, as the active one.
        assert self.state(props) == (str(b.id()), [a.id()])
        self.click(a)  # Shown already: made active again.
        assert self.state(props) == (str(a.id()), [b.id()])
        self.click(a)  # The active one hidden: B takes its place.
        assert self.state(props) == (str(b.id()), [])

    def test_shift_shows_or_hides_without_changing_the_active_one(self):
        (a, b, c), props = self.setup_cases()
        self.click(a)
        self.click(b, "TOGGLE")
        self.click(c, "TOGGLE")
        assert self.state(props) == (str(a.id()), [b.id(), c.id()])
        self.click(b, "TOGGLE")
        assert self.state(props) == (str(a.id()), [c.id()])

    def test_ctrl_shows_only_one_and_hide_all_hides_all(self):
        (a, b, c), props = self.setup_cases()
        self.click(a)
        self.click(b)
        self.click(c, "ONLY")
        assert self.state(props) == (str(c.id()), [])
        self.click(a, "TOGGLE")
        bpy.ops.bim.hide_structural_load_cases()
        assert not props.show_loads and tool.Structural.get_also_shown_ids() == []

    def test_a_removed_load_case_is_no_longer_shown(self):
        (a, b, c), props = self.setup_cases()
        self.click(a)
        self.click(b, "TOGGLE")
        ifcopenshell.api.structural.remove_structural_load_case(tool.Ifc.get(), load_case=b)
        assert tool.Structural.get_also_shown_load_groups() == []


class TestLoadConfiguration(NewFile):
    """An RFEM 6 member load: a configuration of a linear force at each end"""

    def setup_configuration(self):
        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcProject")
        ifcopenshell.api.unit.assign_unit(ifc)  # Millimetres.
        start = ifc.createIfcStructuralLoadLinearForce(None, 2000.0, 0.0, 0.0, 0.0, 0.0, 0.0)
        end = ifc.createIfcStructuralLoadLinearForce("End", 1500.0, 0.0, -2.5, 0.0, 0.0, 0.0)
        configuration = ifc.createIfcStructuralLoadConfiguration(None, (start, end), ((0.0,), (3500.0,)))
        return ifc, configuration, start, end

    def test_the_data_gives_each_load_its_location_and_values(self):
        ifc, configuration, start, end = self.setup_configuration()
        StructuralLoadsData.load()
        assert StructuralLoadsData.data["configurations"][configuration.id()] == [
            {
                "id": start.id(),
                "name": None,
                "ifc_class": "IfcStructuralLoadLinearForce",
                "location": "0 mm",
                "values": "LinearForceX 2000",
            },
            {
                "id": end.id(),
                "name": "End",
                "ifc_class": "IfcStructuralLoadLinearForce",
                "location": "3500 mm",
                "values": "LinearForceX 1500, LinearForceZ -2.5",
            },
        ]

    def test_a_configuration_without_locations(self):
        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcProject")
        planar = ifc.createIfcStructuralLoadPlanarForce(None, 0.0, 0.0, 0.0)
        configuration = ifc.createIfcStructuralLoadConfiguration(None, (planar,), None)
        StructuralLoadsData.load()
        (part,) = StructuralLoadsData.data["configurations"][configuration.id()]
        assert part["location"] is None
        assert part["values"] == "No values"

    def test_editing_a_configuration_shows_its_loads(self):
        ifc, configuration, start, end = self.setup_configuration()
        # Configurations have no force dialog, so the operator hands them to the Load Definitions panel.
        bpy.ops.bim.edit_structural_load_values(structural_load=configuration.id())
        props = tool.Structural.get_structural_props()
        assert props.active_structural_load_id == configuration.id()
        StructuralLoadsData.load()
        panel = SimpleNamespace(layout=mock.MagicMock(), props=props)
        panel.draw_configuration_ui = lambda parts: BIM_PT_structural_loads.draw_configuration_ui(panel, parts)
        BIM_PT_structural_loads.draw(panel, bpy.context)
        box = panel.layout.box.return_value
        labels = [c.kwargs["text"] for c in box.label.call_args_list + box.row.return_value.label.call_args_list]
        assert labels == [
            "2 Loads in This Configuration",
            "At 0 mm: LinearForce",
            "At 3500 mm: LinearForce End",
            "LinearForceX 2000",
            "LinearForceX 1500, LinearForceZ -2.5",
        ]


class TestShowStructuralLoadCase(NewFile):
    def test_showing_and_hiding_a_load_case(self):
        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        model = ifcopenshell.api.structural.add_structural_analysis_model(ifc)
        case = ifcopenshell.api.structural.add_structural_load_case(ifc, name="Case")
        model.LoadedBy = [case]
        LoadGroupDecorationData.is_loaded = False
        props = tool.Structural.get_structural_props()
        props.activity_type = "Action"
        bpy.ops.bim.show_structural_load_case(load_case=case.id())
        assert props.show_loads and props.load_group_to_show == str(case.id())
        # Clicking the open eye of the case shown hides the loads.
        bpy.ops.bim.show_structural_load_case(load_case=case.id())
        assert not props.show_loads

    def test_apply_load_offers_the_load_case_shown_first(self):
        from bonsai.bim.module.structural.operator import get_shown_apply_load_group

        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        model = ifcopenshell.api.structural.add_structural_analysis_model(ifc)
        first = ifcopenshell.api.structural.add_structural_load_case(ifc, name="About B")
        second = ifcopenshell.api.structural.add_structural_load_case(ifc, name="Pair at B")
        model.LoadedBy = [first, second]
        LoadGroupDecorationData.is_loaded = False
        props = tool.Structural.get_structural_props()
        props.activity_type = "Action"
        assert get_shown_apply_load_group(None, bpy.context) is None  # No eye open.
        bpy.ops.bim.show_structural_load_case(load_case=second.id())
        assert get_shown_apply_load_group(None, bpy.context) == str(second.id())
        bpy.ops.bim.show_structural_load_case(load_case=second.id())  # Hidden again.
        assert get_shown_apply_load_group(None, bpy.context) is None


def region(type, x, y, width, height, data=None):
    return SimpleNamespace(type=type, x=x, y=y, width=width, height=height, data=data)


class TestGetViewUnderMouse:
    def get(self, regions, x, y):
        area = SimpleNamespace(type="VIEW_3D", regions=regions)
        context = SimpleNamespace(window=SimpleNamespace(screen=SimpleNamespace(areas=[area])))
        return PickStructuralLoads.get_view_under_mouse(None, context, SimpleNamespace(mouse_x=x, mouse_y=y))

    def test_the_view_of_the_quarter_of_a_quad_view_under_the_mouse(self):
        left, right = region("WINDOW", 0, 0, 100, 100, "left"), region("WINDOW", 100, 0, 100, 100, "right")
        assert self.get([left, right], 150, 50)[1:] == (right, "right")

    def test_not_under_a_sidebar_lying_over_the_view(self):
        view = region("WINDOW", 0, 0, 200, 100, "view")
        sidebar = region("UI", 150, 0, 50, 100)
        assert self.get([view, sidebar], 175, 50) is None
        assert self.get([view, sidebar], 75, 50)[1] is view

    def test_a_hidden_sidebar_takes_nothing(self):
        view = region("WINDOW", 0, 0, 200, 100, "view")
        assert self.get([view, region("UI", 199, 0, 1, 100)], 199, 50)[1] is view


class TestPickLoads:
    def pick(self, x, y):
        LoadsDecorator.shader_info = [{}]
        LoadsDecorator.pickables = [{"tail": (0.0, 0.0, 0.0), "tip": (100.0, 0.0, 0.0), "activity": 7, "info": 0}]
        # Viewed from the front, as if X and Z were the region's x and y.
        project = lambda region, rv3d, point: Vector((point.x, point.z))
        with mock.patch("bonsai.bim.module.structural.decorator.location_3d_to_region_2d", project):
            try:
                # A region with no labels drawn in it, so that only arrows are picked.
                return LoadsDecorator.pick(mock.Mock(as_pointer=lambda: 0), None, x, y)
            finally:
                LoadsDecorator.pickables, LoadsDecorator.shader_info = [], []

    def test_an_arrow_within_a_few_pixels(self):
        assert self.pick(60, 5)["activity"] == 7
        assert self.pick(60, 15) is None

    def test_not_at_its_tail_where_its_point_is_selected(self):
        assert self.pick(5, 0) is None

    def test_a_drawing_of_several_lines_anywhere_along_them(self):
        # A line or area load's outline: picked along any of its lines, even at their ends.
        segments = [((0.0, 0.0, 50.0), (100.0, 0.0, 50.0)), ((100.0, 0.0, 50.0), (100.0, 0.0, 0.0))]
        LoadsDecorator.shader_info = [{}]
        pickable = {"tail": segments[0][0], "tip": segments[0][1], "segments": segments, "anywhere": True}
        LoadsDecorator.pickables = [pickable | {"activity": 9, "info": 0}]
        project = lambda region, rv3d, point: Vector((point.x, point.z))
        region = mock.Mock(as_pointer=lambda: 0)  # With no labels drawn in it.
        with mock.patch("bonsai.bim.module.structural.decorator.location_3d_to_region_2d", project):
            try:
                assert LoadsDecorator.pick(region, None, 2, 52)["activity"] == 9
                assert LoadsDecorator.pick(region, None, 103, 20)["activity"] == 9
                assert LoadsDecorator.pick(region, None, 50, 20) is None
            finally:
                LoadsDecorator.pickables, LoadsDecorator.shader_info = [], []


class TestLoadCaseSelfWeight(NewFile):
    def test_edit_and_clear_self_weight(self):
        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        load_case = ifc.createIfcStructuralLoadCase(
            GlobalId=ifcopenshell.guid.new(),
            Name="Dead Load",
            PredefinedType="LOAD_CASE",
            ActionType="PERMANENT_G",
            ActionSource="DEAD_LOAD_G",
        )
        props = tool.Structural.get_structural_props()

        bpy.ops.bim.enable_editing_structural_load_case(load_case=load_case.id())
        assert props.load_case_has_self_weight is False
        assert tuple(props.load_case_self_weight) == (0.0, 0.0, -1.0)

        props.load_case_has_self_weight = True
        props.load_case_self_weight = (0.5, 0.0, -1.0)
        bpy.ops.bim.edit_structural_load_case()
        assert list(load_case.SelfWeightCoefficients) == [0.5, 0.0, -1.0]

        bpy.ops.bim.enable_editing_structural_load_case(load_case=load_case.id())
        assert props.load_case_has_self_weight is True
        assert tuple(props.load_case_self_weight) == (0.5, 0.0, -1.0)

        props.load_case_has_self_weight = False
        bpy.ops.bim.edit_structural_load_case()
        assert load_case.SelfWeightCoefficients is None

    def test_a_load_group_typed_load_case_has_no_self_weight(self):
        # RFEM writes load cases as IfcStructuralLoadGroup, which has no SelfWeightCoefficients.
        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        load_case = ifc.createIfcStructuralLoadGroup(
            GlobalId=ifcopenshell.guid.new(),
            Name="Q",
            PredefinedType="LOAD_CASE",
            ActionType="VARIABLE_Q",
            ActionSource="LIVE_LOAD_Q",
        )
        StructuralLoadCasesData.load()
        (data,) = StructuralLoadCasesData.data["load_cases"]
        assert data["self_weight"] is None
        assert data["has_self_weight_attribute"] is False
        props = tool.Structural.get_structural_props()
        bpy.ops.bim.enable_editing_structural_load_case(load_case=load_case.id())
        props.load_case_attributes["Name"].string_value = "Imposed"
        bpy.ops.bim.edit_structural_load_case()
        assert load_case.Name == "Imposed"


class TestGetLoadUnitSymbol(NewFile):
    def make_file(self) -> ifcopenshell.file:
        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcProject")
        ifcopenshell.api.unit.assign_unit(ifc)  # millimetres
        return ifc

    def test_composing_force_over_length_when_no_load_units_are_declared(self):
        self.make_file()
        assert get_load_unit_symbol("IfcStructuralPointConnection") == "N"
        assert get_load_unit_symbol("IfcStructuralCurveMember") == "N/mm"
        assert get_load_unit_symbol("IfcStructuralSurfaceMember") == "N/mm2"

    def test_using_the_declared_load_units(self):
        ifc = self.make_file()
        bpy.context.scene.unit_settings.system = "METRIC"
        ifcopenshell.api.unit.assign_unit(ifc, units=tool.Unit.add_structural_units())
        assert get_load_unit_symbol("IfcStructuralPointConnection") == "kN"
        assert get_load_unit_symbol("IfcStructuralCurveMember") == "kN/m"
        assert get_load_unit_symbol("IfcStructuralSurfaceMember") == "kN/m2"


class TestSolveFactoredResultant(NewFile):
    def setup_case(self):
        """A load case with a Coefficient of 1.5. One force is in it directly; the other through a load group
        assigned to it by a factor of 2, so it is drawn at 1.5 x 2 = 3 times its value."""
        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        point = ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcStructuralPointConnection")
        case = ifcopenshell.api.structural.add_structural_load_case(ifc, name="Case")
        case.Coefficient = 1.5
        group = ifcopenshell.api.structural.add_structural_load_group(ifc, name="Group")
        ifcopenshell.api.group.assign_group(ifc, products=[group], group=case)
        activities = []
        for name, force in (("Known", (10.0, 0.0, 0.0)), ("Unknown", (0.0, 0.0, 1.0))):
            load = ifcopenshell.api.structural.add_structural_load(
                ifc, name=name, ifc_class="IfcStructuralLoadSingleForce"
            )
            load.ForceX, load.ForceY, load.ForceZ = force
            activities.append(
                ifcopenshell.api.structural.add_structural_activity(
                    ifc, applied_load=load, structural_member=point, ifc_class="IfcStructuralPointAction"
                )
            )
        ifcopenshell.api.group.assign_group(ifc, products=[activities[0]], group=case)
        ifc.createIfcRelAssignsToGroupByFactor(
            ifcopenshell.guid.new(), RelatedObjects=[activities[1]], RelatingGroup=group, Factor=2.0
        )
        return case, activities

    def test_factor_of_each_activity_in_its_load_case(self):
        case, (known, unknown) = self.setup_case()
        assert tool.Structural.get_activity_factor(known, case) == pytest.approx(1.5)
        assert tool.Structural.get_activity_factor(unknown, case) == pytest.approx(3.0)

    def test_solving_in_the_forces_drawn(self):
        from bonsai.bim.module.structural.operator import solve_factored

        case, activities = self.setup_case()
        # Drawn, the known force is 15 along X; for a resultant at 45 deg the unknown must be drawn 15 along Z,
        # which is 5 of its own value, times 3.
        solved, resultant, error = solve_factored(
            activities,
            [(10.0, 0.0, 0.0), (0.0, 0.0, 1.0)],
            [(True, True), (False, True)],
            (1.0, 0.0, 1.0),
            (False, True),
        )
        assert not error
        assert solved[0] == pytest.approx((10.0, 0.0, 0.0))
        assert solved[1] == pytest.approx((0.0, 0.0, 5.0))
        assert resultant == pytest.approx((15.0, 0.0, 15.0))

    def test_refusing_an_unknown_with_a_factor_of_zero(self):
        from bonsai.bim.module.structural.operator import solve_factored

        case, activities = self.setup_case()
        case.Coefficient = 0.0
        _, _, error = solve_factored(
            activities,
            [(10.0, 0.0, 0.0), (0.0, 0.0, 1.0)],
            [(True, True), (False, True)],
            (1.0, 0.0, 1.0),
            (False, True),
        )
        assert "factor of 0" in error


class TestSolvingAtOneItemOnly(NewFile):
    def setup_shared_load(self):
        """Point A has a known force along X and an unknown force up; the unknown's load is also applied at B."""
        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcProject")
        case = ifcopenshell.api.structural.add_structural_load_case(ifc, name="Case")
        a, b = (ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcStructuralPointConnection") for _ in range(2))
        loads = {}
        for name, force in (("Known", (10.0, 0.0, 0.0)), ("Shared", (0.0, 0.0, 1.0))):
            load = ifcopenshell.api.structural.add_structural_load(
                ifc, name=name, ifc_class="IfcStructuralLoadSingleForce"
            )
            load.ForceX, load.ForceY, load.ForceZ = force
            loads[name] = load
        add = lambda load, point: ifcopenshell.api.structural.add_structural_activity(
            ifc, applied_load=load, structural_member=point, ifc_class="IfcStructuralPointAction"
        )
        known_at_a, shared_at_a, shared_at_b = add(loads["Known"], a), add(loads["Shared"], a), add(loads["Shared"], b)
        ifcopenshell.api.group.assign_group(ifc, products=[known_at_a, shared_at_a, shared_at_b], group=case)
        tool.Structural.set_locks(shared_at_a, False, True)  # Its magnitude is to be found.
        tool.Structural.set_resultant(a, case, False, True, (1.0, 0.0, 1.0))  # At 45 degrees.
        return loads["Shared"], shared_at_a, shared_at_b

    def test_a_load_shared_with_another_item_is_copied_before_it_changes(self):
        from bonsai.bim.module.structural.operator import get_resolved_forces, write_activity_forces

        shared, shared_at_a, shared_at_b = self.setup_shared_load()
        forces, error = get_resolved_forces(shared_at_a)
        assert not error and forces[shared_at_a] == pytest.approx((0.0, 0.0, 10.0))
        write_activity_forces(forces)
        assert shared_at_a.AppliedLoad != shared
        assert tool.Structural.get_force(shared_at_a.AppliedLoad) == pytest.approx((0.0, 0.0, 10.0))
        # B keeps the load, unchanged.
        assert shared_at_b.AppliedLoad == shared
        assert tool.Structural.get_force(shared) == pytest.approx((0.0, 0.0, 1.0))

    def test_the_most_a_pair_of_cables_holds_is_kept_with_its_capacities(self):
        from bonsai.bim.module.structural.load_decoration_data import ShaderInfo
        from bonsai.bim.module.structural.operator import get_resolved_forces, write_activity_forces
        from bonsai.bim.module.structural.report import get_capacity_steps

        # Example 2.24 at C: CA on a 12:5 slope, CB on 3:4, each good for 3 kN, and W as large as they allow.
        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcProject")
        case = ifcopenshell.api.structural.add_structural_load_case(ifc, name="Case")
        c = ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcStructuralPointConnection", name="C")
        activities = {}
        for name, force in (("CA", (-5 / 13, 0.0, 12 / 13)), ("CB", (0.8, 0.0, 0.6)), ("W", (0.0, 0.0, -1.0))):
            load = ifcopenshell.api.structural.add_structural_load(
                ifc, name=name, ifc_class="IfcStructuralLoadSingleForce"
            )
            load.ForceX, load.ForceY, load.ForceZ = force
            activities[name] = ifcopenshell.api.structural.add_structural_activity(
                ifc, applied_load=load, structural_member=c, ifc_class="IfcStructuralPointAction"
            )
            tool.Structural.set_locks(activities[name], False, True)
        ifcopenshell.api.group.assign_group(ifc, products=list(activities.values()), group=case)
        tool.Structural.set_capacity(activities["CA"], 3.0)
        tool.Structural.set_capacity(activities["CB"], 3.0)
        tool.Structural.set_resultant(c, case, True, True, (0.0, 0.0, 0.0), activities["W"].GlobalId)
        forces, error = get_resolved_forces(activities["W"])
        assert not error
        write_activity_forces(forces)
        size = lambda name: math.hypot(*tool.Structural.get_force(activities[name].AppliedLoad))
        assert (size("CA"), size("CB"), size("W")) == pytest.approx((3.0, 3.0 / 2.08, 3.6346), abs=1e-3)
        # CA governs, as its label and the report say.
        assert ShaderInfo().get_unknown_marks(activities["CA"].id())[0] == " 🔓 = capacity"
        assert "capacity" not in ShaderInfo().get_unknown_marks(activities["CB"].id())[0]
        steps = get_capacity_steps(
            list(activities.values()), [{"symbol": f"F_{{{i}}}"} for i in (1, 2, 3)], "\\ \\text{kN}"
        )
        assert any("governs" in step and "3.63" in step for step in steps)
        # A larger capacity for CA, and CB governs: W = (12/13 x 2.08 + 3/5) CB = 2.52 x 3 = 7.56.
        tool.Structural.set_capacity(activities["CA"], 10.0)
        write_activity_forces(get_resolved_forces(activities["W"])[0])
        assert size("CB") == pytest.approx(3.0) and size("W") == pytest.approx(7.56, abs=1e-3)

    def test_a_cable_force_found_at_one_end_is_carried_over_to_the_other(self):
        from bonsai.bim.module.structural.operator import (
            follow_carried_forces,
            get_resolved_forces,
            write_activity_forces,
        )
        from bonsai.bim.module.structural.report import get_carried_steps

        # Example 2.26: at B, W = 100 down, AB to the left and BC up at 30 degrees; at C, CB back to B, CD to the right
        # and CE up and left on a 4:3 slope.
        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcProject")
        case = ifcopenshell.api.structural.add_structural_load_case(ifc, name="Case")
        cos, sin = math.cos(math.radians(30)), 0.5
        found = {}
        for point_name, forces in (
            ("B", (("W", (0.0, 0.0, -100.0), True), ("AB", (-1.0, 0.0, 0.0), False), ("BC", (cos, 0.0, sin), False))),
            ("C", (("CB", (-cos, 0.0, -sin), True), ("CD", (1.0, 0.0, 0.0), False), ("CE", (-0.6, 0.0, 0.8), False))),
        ):
            point = ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcStructuralPointConnection", name=point_name)
            for name, force, known in forces:
                load = ifcopenshell.api.structural.add_structural_load(
                    ifc, name=name, ifc_class="IfcStructuralLoadSingleForce"
                )
                load.ForceX, load.ForceY, load.ForceZ = force
                found[name] = ifcopenshell.api.structural.add_structural_activity(
                    ifc, applied_load=load, structural_member=point, ifc_class="IfcStructuralPointAction"
                )
                ifcopenshell.api.group.assign_group(ifc, products=[found[name]], group=case)
                tool.Structural.set_locks(found[name], known, True)
            tool.Structural.set_resultant(point, case, True, True, (0.0, 0.0, 0.0))
        tool.Structural.set_magnitude_link(found["CB"], found["BC"])  # The same cable's tension, at its other end.
        size = lambda name: math.hypot(*tool.Structural.get_force(found[name].AppliedLoad))
        write_activity_forces(get_resolved_forces(found["W"])[0])
        follow_carried_forces()
        assert (size("AB"), size("BC")) == pytest.approx((173.2, 200.0), abs=0.05)
        assert (size("CB"), size("CE"), size("CD")) == pytest.approx((200.0, 125.0, 248.2), abs=0.05)
        steps = get_carried_steps(
            [found["CB"], found["CD"], found["CE"]], [{"symbol": f"F_{{{i}}}"} for i in (1, 2, 3)], " lbf"
        )
        assert steps == ["F_{1} = \\text{BC at B} = 200.00 lbf\\quad\\text{(carried over)}"]
        # Half as much again at B, and C follows: CB 300, CE 187.5, CD 372.3.
        found["W"].AppliedLoad.ForceZ = -150.0
        write_activity_forces(get_resolved_forces(found["W"])[0])
        follow_carried_forces()
        assert (size("CB"), size("CE"), size("CD")) == pytest.approx((300.0, 187.5, 372.3), abs=0.05)

    def test_a_load_used_once_is_changed_in_place(self):
        from bonsai.bim.module.structural.operator import get_resolved_forces, write_activity_forces

        shared, shared_at_a, shared_at_b = self.setup_shared_load()
        ifcopenshell.api.root.remove_product(tool.Ifc.get(), product=shared_at_b)
        forces, _ = get_resolved_forces(shared_at_a)
        write_activity_forces(forces)
        assert shared_at_a.AppliedLoad == shared
        assert tool.Structural.get_force(shared) == pytest.approx((0.0, 0.0, 10.0))


class TestKeepingTheDirectionOfAForceOfNone(NewFile):
    def setup_point(self):
        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcProject")
        case = ifcopenshell.api.structural.add_structural_load_case(ifc, name="Case")
        point = ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcStructuralPointConnection")
        return ifc, case, point

    def add_force(self, ifc, case, point, name, force):
        load = ifcopenshell.api.structural.add_structural_load(ifc, name=name, ifc_class="IfcStructuralLoadSingleForce")
        load.ForceX, load.ForceY, load.ForceZ = force
        activity = ifcopenshell.api.structural.add_structural_activity(
            ifc, applied_load=load, structural_member=point, ifc_class="IfcStructuralPointAction"
        )
        ifcopenshell.api.group.assign_group(ifc, products=[activity], group=case)
        return load, activity

    def test_naming_a_force_of_none_in_the_direction_it_had(self):
        from bonsai.bim.module.structural.operator import get_named_force_direction, write_forces

        ifc, case, point = self.setup_point()
        c, s = math.cos(math.radians(30)), math.sin(math.radians(30))
        load, _ = self.add_force(ifc, case, point, "10 N at 30 deg Q8", (10 * c, 0.0, -10 * s))
        write_forces({load: (1e-15, 0.0, 0.0)})  # Found to be none, as a solve finds it, give or take rounding.
        assert load.Name == "0 N at 30 deg Q8"
        assert tool.Structural.get_force(load) == (0.0, 0.0, 0.0)
        assert get_named_force_direction(load) == pytest.approx((c, 0.0, -s))

    def test_solving_a_force_of_none_along_its_named_direction(self):
        from bonsai.bim.module.structural.operator import get_resolved_forces

        ifc, case, point = self.setup_point()
        _, along_x = self.add_force(ifc, case, point, "X 1 N", (1.0, 0.0, 0.0))
        _, none = self.add_force(ifc, case, point, "0 N at 30 deg Q8", (0.0, 0.0, 0.0))
        for activity in (along_x, none):
            tool.Structural.set_locks(activity, False, True)  # Both magnitudes to be found.
        tool.Structural.set_resultant(point, case, True, True, (20.0, 0.0, -5.0))
        forces, error = get_resolved_forces(none)
        assert not error
        # Down 5 at 30 deg below +X is 10 along that line: 8.66 along X, the other force the rest of 20.
        # By load here; by applied load once solving at one item only is in.
        assert forces.get(none, forces.get(none.AppliedLoad)) == pytest.approx(
            (10 * math.cos(math.radians(30)), 0.0, -5.0)
        )


class TestNamingTheMomentCentre(NewFile):
    def test_the_centre_is_written_by_its_points_name(self):
        from bonsai.bim.module.structural.report import get_centre_symbols

        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        case = ifcopenshell.api.structural.add_structural_load_case(ifc, name="Case")
        assert tool.Structural.get_centre_symbol(case) == "A"  # No centre: the textbook's A.
        point = ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcStructuralPointConnection", name="B")
        tool.Structural.set_moment_centre(case, point)
        assert tool.Structural.get_centre_symbol(case) == "B"
        assert get_centre_symbols(case) == ("B", "B")
        point.Name = "Joint 1"  # Too long for a subscript of letters: set as text.
        assert get_centre_symbols(case) == (r"\text{Joint 1}", "Joint 1")
        point.Name = None  # Unnamed: A, as statics texts write a moment centre.
        assert tool.Structural.get_centre_symbol(case) == "A"

    def drawn_inputs(self, category, applied):
        """The properties and labels the force inputs draw"""
        layout = mock.MagicMock()
        # With the calculator's inputs, as given by components, of no point.
        dialog = SimpleNamespace(axes="GLOBAL_COORDS", force_point=0, input_mode="COMPONENTS", has_axes=False, focus="")
        StructuralForceInput.draw_force_inputs(dialog, layout, category, applied=applied)
        props = [c.args[1] for c in layout.prop.call_args_list + layout.row.return_value.prop.call_args_list]
        labels = [c.kwargs["text"] for c in layout.label.call_args_list]
        return props, labels

    @pytest.mark.parametrize("category", ["IfcStructuralCurveMember", "IfcStructuralSurfaceMember"])
    def test_a_load_applied_to_nothing_offers_no_axes(self, category):
        # The axes and ProjectedOrTrue are the applied loads': a load none applies has nowhere to keep them.
        props, labels = self.drawn_inputs(category, applied=False)
        assert "axes" not in props and "projected" not in props
        assert labels == ["Axes are chosen when the load is applied"]
        props, _ = self.drawn_inputs(category, applied=True)
        assert "axes" in props and "projected" in props


class TestApplyingAChosenLoad(NewFile):
    def setup_points(self):
        """D carries a single force in a load case; B and C carry nothing; a curve member M can't take a single force."""
        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcProject")
        case = ifcopenshell.api.structural.add_structural_load_case(ifc, name="Case")
        load = ifcopenshell.api.structural.add_structural_load(
            ifc, name="1300 lbf", ifc_class="IfcStructuralLoadSingleForce"
        )
        objects = {}
        for name, ifc_class in (
            ("B", "IfcStructuralPointConnection"),
            ("C", "IfcStructuralPointConnection"),
            ("D", "IfcStructuralPointConnection"),
            ("M", "IfcStructuralCurveMember"),
        ):
            element = ifcopenshell.api.root.create_entity(ifc, ifc_class=ifc_class, name=name)
            obj = bpy.data.objects.new(name, None)
            bpy.context.scene.collection.objects.link(obj)
            tool.Ifc.link(element, obj)
            objects[name] = obj
        activity = ifcopenshell.api.structural.add_structural_activity(
            ifc,
            applied_load=load,
            structural_member=tool.Ifc.get_entity(objects["D"]),
            ifc_class="IfcStructuralPointAction",
        )
        ifcopenshell.api.group.assign_group(ifc, products=[activity], group=case)
        return ifc, case, load, objects

    def select(self, objects, names, active):
        for obj in bpy.context.scene.objects:
            obj.select_set(obj.name in names)
        bpy.context.view_layer.objects.active = objects[active]

    def test_targets_are_items_that_can_take_the_load_and_lack_it(self):
        ifc, case, load, objects = self.setup_points()
        targets = tool.Structural.get_load_targets(list(objects.values()), load, case)
        assert sorted(t.Name for t in targets) == ["B", "C"]  # Not D, which has it; not M, a curve member.

    def test_applying_skips_an_item_that_has_the_load_already(self):
        ifc, case, load, objects = self.setup_points()
        props = tool.Structural.get_structural_props()
        self.select(objects, {"B", "D"}, "D")
        props.applicable_structural_load_types = "IfcStructuralLoadSingleForce"
        props.applicable_structural_loads = str(load.id())
        bpy.ops.bim.add_structural_activity(load_group=case.id())
        users = [i for i in ifc.get_inverse(load) if i.is_a("IfcStructuralActivity")]
        assert sorted(u.AssignedToStructuralItem[0].RelatingElement.Name for u in users) == ["B", "D"]

    def test_the_picker_follows_the_active_items_load(self):
        ifc, case, load, objects = self.setup_points()
        other = ifcopenshell.api.structural.add_structural_load(
            ifc, name="Other", ifc_class="IfcStructuralLoadSingleForce"
        )
        props = tool.Structural.get_structural_props()
        props.active_load_case_id = case.id()
        self.select(objects, {"D"}, "D")
        props.applicable_structural_load_types = "IfcStructuralLoadSingleForce"
        props.applicable_structural_loads = str(other.id())
        tool.Structural.follow_active_item_load()
        assert props.applicable_structural_loads == str(load.id())
        # An item with no load here leaves the picker alone.
        self.select(objects, {"B"}, "B")
        props.applicable_structural_loads = str(other.id())
        tool.Structural.follow_active_item_load()
        assert props.applicable_structural_loads == str(other.id())

    def test_picking_a_loads_arrow_sets_the_picker_to_its_load(self):
        from bonsai.bim.module.structural.operator import pick_load_to_apply

        ifc, case, load, objects = self.setup_points()
        other = ifcopenshell.api.structural.add_structural_load(
            ifc, name="Other", ifc_class="IfcStructuralLoadSingleForce"
        )
        activity = next(i for i in ifc.get_inverse(load) if i.is_a("IfcStructuralActivity"))
        props = tool.Structural.get_structural_props()
        self.select(objects, {"B"}, "B")
        props.applicable_structural_load_types = "IfcStructuralLoadSingleForce"
        props.applicable_structural_loads = str(other.id())
        assert pick_load_to_apply({"activity": activity.id()}) == (
            True,
            f"Picked {load.Name or f'Unnamed #{load.id()}'}",
        )
        assert props.applicable_structural_loads == str(load.id())

    def test_picking_a_load_with_nothing_selected(self):
        # A load can be picked first, and where it goes chosen after.
        from bonsai.bim.module.structural.operator import pick_load_to_apply

        ifc, case, load, objects = self.setup_points()
        activity = next(i for i in ifc.get_inverse(load) if i.is_a("IfcStructuralActivity"))
        for obj in bpy.context.scene.objects:
            obj.select_set(False)
        assert pick_load_to_apply({"activity": activity.id()})[0]
        props = tool.Structural.get_structural_props()
        assert props.applicable_structural_loads == str(load.id())

    def test_picking_what_is_not_a_load_or_cannot_be_applied_leaves_the_picker(self):
        from bonsai.bim.module.structural.operator import pick_load_to_apply

        ifc, case, load, objects = self.setup_points()
        other = ifcopenshell.api.structural.add_structural_load(
            ifc, name="Other", ifc_class="IfcStructuralLoadSingleForce"
        )
        activity = next(i for i in ifc.get_inverse(load) if i.is_a("IfcStructuralActivity"))
        props = tool.Structural.get_structural_props()
        self.select(objects, {"B"}, "B")
        props.applicable_structural_load_types = "IfcStructuralLoadSingleForce"
        props.applicable_structural_loads = str(other.id())
        # A resultant's arrow, which stands for several loads.
        assert not pick_load_to_apply({"activity": 0, "activities": [activity.id()]})[0]
        # A point load, with only a curve member selected, which cannot take it.
        self.select(objects, {"M"}, "M")
        assert not pick_load_to_apply({"activity": activity.id()})[0]
        self.select(objects, {"B"}, "B")
        assert props.applicable_structural_loads == str(other.id())


class TestApplyingALineLoadInChosenAxes(NewFile):
    """A line or area load's axes and length are kept on each applied load, so Apply in Applied Loads chooses them"""

    def setup_member(self, load_class="IfcStructuralLoadLinearForce"):
        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcProject")
        case = ifcopenshell.api.structural.add_structural_load_case(ifc, name="Case")
        load = ifcopenshell.api.structural.add_structural_load(ifc, name="Load", ifc_class=load_class)
        element = ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcStructuralCurveMember", name="M")
        obj = bpy.data.objects.new("M", None)
        bpy.context.scene.collection.objects.link(obj)
        tool.Ifc.link(element, obj)
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj
        props = tool.Structural.get_structural_props()
        props.applicable_structural_load_types = load_class
        props.applicable_structural_loads = str(load.id())
        return ifc, case, load

    def apply(self, ifc, case, load, **kwargs):
        bpy.ops.bim.add_structural_activity(load_group=case.id(), **kwargs)
        (activity,) = [i for i in ifc.get_inverse(load) if i.is_a("IfcStructuralActivity")]
        return activity

    def test_a_line_load_is_applied_in_global_axes_per_true_length_by_default(self):
        activity = self.apply(*self.setup_member())
        assert (activity.GlobalOrLocal, activity.ProjectedOrTrue) == ("GLOBAL_COORDS", None)

    def test_a_line_load_is_applied_in_local_axes(self):
        activity = self.apply(*self.setup_member(), axes="LOCAL_COORDS")
        assert activity.GlobalOrLocal == "LOCAL_COORDS"

    def test_a_line_load_is_applied_per_projected_length(self):
        activity = self.apply(*self.setup_member(), projected=True)
        assert (activity.GlobalOrLocal, activity.ProjectedOrTrue) == ("GLOBAL_COORDS", "PROJECTED_LENGTH")

    def test_a_load_in_local_axes_is_never_per_projected_length(self):
        # IFC allows a projected length in global axes only.
        activity = self.apply(*self.setup_member(), axes="LOCAL_COORDS", projected=True)
        assert (activity.GlobalOrLocal, activity.ProjectedOrTrue) == ("LOCAL_COORDS", None)

    def test_a_temperature_load_takes_neither(self):
        activity = self.apply(*self.setup_member("IfcStructuralLoadTemperature"), axes="LOCAL_COORDS", projected=True)
        assert (activity.GlobalOrLocal, activity.ProjectedOrTrue) == ("GLOBAL_COORDS", None)

    def draw_apply_button(self, case):
        layout = mock.MagicMock()
        ui.draw_apply_load_button(layout, tool.Structural.get_structural_props(), case.id())
        props_drawn = [c.args[1] for c in layout.mock_calls if c[0].endswith("prop") and len(c.args) > 1]
        return props_drawn, layout.row.return_value.operator.return_value

    def test_the_apply_button_passes_on_the_axes_and_length_chosen(self):
        ifc, case, load = self.setup_member()
        props = tool.Structural.get_structural_props()
        props.apply_load_axes = "GLOBAL_COORDS"
        props.apply_load_projected = True
        props_drawn, op = self.draw_apply_button(case)
        assert props_drawn == ["apply_load_axes", "apply_load_projected"]
        assert (op.axes, op.projected) == ("GLOBAL_COORDS", True)
        props.apply_load_axes = "LOCAL_COORDS"
        props_drawn, op = self.draw_apply_button(case)
        # Per projected length is for global axes only, so it is not offered.
        assert props_drawn == ["apply_load_axes"]
        assert op.axes == "LOCAL_COORDS"

    def test_the_apply_button_offers_no_axes_for_a_temperature_load(self):
        ifc, case, load = self.setup_member("IfcStructuralLoadTemperature")
        props_drawn, op = self.draw_apply_button(case)
        assert props_drawn == []


class TestApplyingAnUnnamedLoad(TestApplyingAChosenLoad):
    """RFEM 6 exports name none of their loads"""

    def setup_points(self):
        ifc, case, load, objects = super().setup_points()
        load.Name = None
        return ifc, case, load, objects

    def test_the_picker_offers_an_unnamed_load_by_its_id(self):
        ifc, case, load, objects = self.setup_points()
        self.select(objects, {"B"}, "B")
        props = tool.Structural.get_structural_props()
        props.applicable_structural_load_types = "IfcStructuralLoadSingleForce"
        assert StructuralLoadCasesData.data["applicable_structural_loads"] == [
            (str(load.id()), f"Unnamed #{load.id()}", "")
        ]
        props.applicable_structural_loads = str(load.id())
        assert StructuralLoadCasesData.chosen_load_id(props) == load.id()


class TestChosenLoadWithNothingToChoose(NewFile):
    def test_there_is_no_chosen_load_when_none_is_of_the_type(self):
        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        ifcopenshell.api.structural.add_structural_load(ifc, name="F", ifc_class="IfcStructuralLoadSingleForce")
        props = tool.Structural.get_structural_props()
        StructuralLoadCasesData.load()
        # Nothing selected offers only temperature loads, and there are none.
        assert props.applicable_structural_load_types == "IfcStructuralLoadTemperature"
        assert StructuralLoadCasesData.data["applicable_structural_loads"] == []
        assert StructuralLoadCasesData.chosen_load_id(props) is None
        case = ifcopenshell.api.structural.add_structural_load_case(ifc, name="Case")
        with pytest.raises(RuntimeError, match="No structural load of the chosen type"):
            bpy.ops.bim.add_structural_activity(load_group=case.id())


class TestAssigningAStructuralClassToAMesh(NewFile):
    def add_mesh(self, verts, edges=(), faces=(), location=(0.0, 0.0, 0.0)) -> bpy.types.Object:
        mesh = bpy.data.meshes.new("Mesh")
        mesh.from_pydata(verts, edges, faces)
        obj = bpy.data.objects.new("Mesh", mesh)
        obj.location = location
        bpy.context.scene.collection.objects.link(obj)
        bpy.context.view_layer.update()
        return obj

    def assign(self, obj, ifc_class, predefined_type=""):
        bpy.ops.bim.assign_class(obj=obj.name, ifc_class=ifc_class, predefined_type=predefined_type)
        return tool.Ifc.get_entity(obj)

    def topology(self, element):
        representation = ifcopenshell.util.representation.get_representation(
            element, "Model", "Reference", "GRAPH_VIEW"
        )
        assert representation and representation.is_a("IfcTopologyRepresentation")
        assert len(representation.Items) == 1
        return representation.Items[0]

    def world(self, element, point) -> Vector:
        # In metres, as the project's unit is millimetres.
        matrix = ifcopenshell.util.placement.get_placement(element.ObjectPlacement)
        return Vector((matrix @ (*point, 1.0))[:3]) * ifcopenshell.util.unit.calculate_unit_scale(tool.Ifc.get())

    def test_a_vertex_becomes_a_point_connection(self):
        bpy.ops.bim.create_project()
        obj = self.add_mesh([(0.0, 0.0, 0.0)], location=(1.0, 2.0, 3.0))
        element = self.assign(obj, "IfcStructuralPointConnection")
        vertex = self.topology(element)
        assert vertex.is_a("IfcVertexPoint")
        assert self.world(element, vertex.VertexGeometry.Coordinates) == Vector((1.0, 2.0, 3.0))

    def test_an_edge_becomes_a_curve_member_with_an_axis(self):
        bpy.ops.bim.create_project()
        obj = self.add_mesh([(0.0, 0.0, 0.0), (0.0, 0.0, 3.0)], [(0, 1)], location=(1.0, 2.0, 0.0))
        obj.scale = (1.0, 1.0, 2.0)
        element = self.assign(obj, "IfcStructuralCurveMember", "RIGID_JOINED_MEMBER")
        edge = self.topology(element)
        assert edge.is_a("IfcEdge")
        start, end = (self.world(element, v.VertexGeometry.Coordinates) for v in (edge.EdgeStart, edge.EdgeEnd))
        assert (start - Vector((1.0, 2.0, 0.0))).length < 1e-6
        assert (end - Vector((1.0, 2.0, 6.0))).length < 1e-6  # Scaled.
        assert abs(Vector(element.Axis.DirectionRatios).normalized().z) < 1e-6  # Square to the column.

    def test_a_loop_of_four_edges_becomes_a_surface_member(self):
        bpy.ops.bim.create_project()
        verts = [(0.0, 0.0, 0.0), (2.0, 0.0, 0.0), (2.0, 1.0, 0.0), (0.0, 1.0, 0.0)]
        obj = self.add_mesh(verts, [(0, 1), (2, 3), (1, 2), (3, 0)])
        element = self.assign(obj, "IfcStructuralSurfaceMember", "SHELL")
        face = self.topology(element)
        assert face.is_a("IfcFaceSurface")
        assert len(face.Bounds) == 1
        assert len(face.Bounds[0].Bound.EdgeList) == 4

    def test_faces_with_a_hole_become_a_surface_connection(self):
        bpy.ops.bim.create_project()
        # A grid of 3 by 3 squares without the middle one.
        verts = [(float(x), float(y), 0.0) for y in range(4) for x in range(4)]
        faces = [(4 * y + x, 4 * y + x + 1, 4 * y + x + 5, 4 * y + x + 4) for y in range(3) for x in range(3)]
        del faces[4]
        obj = self.add_mesh(verts, faces=faces)
        element = self.assign(obj, "IfcStructuralSurfaceConnection")
        face = self.topology(element)
        assert face.is_a("IfcFaceSurface")
        assert sorted(len(b.Bound.EdgeList) for b in face.Bounds) == [4, 12]

    @pytest.mark.parametrize(
        "ifc_class, predefined_type, verts, edges, faces",
        [
            ("IfcStructuralPointConnection", "", [(0, 0, 0), (1, 0, 0)], [(0, 1)], []),
            (
                "IfcStructuralCurveMember",
                "RIGID_JOINED_MEMBER",
                [(0, 0, 0), (1, 0, 0), (1, 1, 0)],
                [(0, 1), (1, 2)],
                [],
            ),
            ("IfcStructuralSurfaceMember", "SHELL", [(0, 0, 0), (1, 0, 0), (1, 1, 0)], [(0, 1), (1, 2)], []),
            ("IfcStructuralSurfaceMember", "SHELL", [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 1)], [], [(0, 1, 2, 3)]),
        ],
    )
    def test_refusing_a_mesh_that_does_not_fit_the_class(self, ifc_class, predefined_type, verts, edges, faces):
        bpy.ops.bim.create_project()
        obj = self.add_mesh(verts, edges, faces)
        total = len(list(tool.Ifc.get()))
        with pytest.raises(RuntimeError, match=f"Object 'Mesh' .*{ifc_class}"):
            self.assign(obj, ifc_class, predefined_type)
        assert tool.Ifc.get_entity(obj) is None
        assert len(list(tool.Ifc.get())) == total


class TestKeepingMomentsAfterMoves(NewFile):
    """A kept sum of moments about A, with B's downward force to find: moving B along X changes its arm, so the
    force solves again to keep the sum, written once a move through IFC Move is confirmed"""

    def add_point(self, ifc, name, x):
        point = ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcStructuralPointConnection", name=name)
        mesh = bpy.data.meshes.new(name)
        mesh.from_pydata([(0.0, 0.0, 0.0)], [], [])
        obj = bpy.data.objects.new(name, mesh)
        obj.location = (x, 0.0, 0.0)
        bpy.context.scene.collection.objects.link(obj)
        tool.Ifc.link(point, obj)
        return point, obj

    def setup_case(self):
        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcProject")
        case = ifcopenshell.api.structural.add_structural_load_case(ifc, name="Case")
        centre, _ = self.add_point(ifc, "A", 0.0)
        point, obj = self.add_point(ifc, "B", 2.0)
        bpy.context.view_layer.update()
        load = ifcopenshell.api.structural.add_structural_load(
            ifc, name="Z -10 N", ifc_class="IfcStructuralLoadSingleForce"
        )
        load.ForceX, load.ForceY, load.ForceZ = 0.0, 0.0, -10.0
        activity = ifcopenshell.api.structural.add_structural_activity(
            ifc, applied_load=load, structural_member=point, ifc_class="IfcStructuralPointAction"
        )
        ifcopenshell.api.group.assign_group(ifc, products=[activity], group=case)
        tool.Structural.set_locks(activity, False, True)  # Its magnitude is the unknown.
        tool.Structural.set_moment_centre(case, centre)
        from bonsai.bim.module.structural.operator import get_case_moment_forces

        _, arms, forces = get_case_moment_forces(case)
        tool.Structural.set_resultant_moment(case, float(arms[0][0] * forces[0][2] - arms[0][2] * forces[0][0]))
        return point, obj, load

    def move(self, obj, x):
        obj.location.x = x
        bpy.context.view_layer.update()

    def report_move(self, obj):
        """As the depsgraph reports a move while loads are shown"""
        from bonsai.bim.module.structural.decorator import update_loads_after_moves

        update = SimpleNamespace(is_updated_transform=True, id=obj)
        with mock.patch.object(LoadsDecorator, "update"):
            update_loads_after_moves(bpy.context.scene, SimpleNamespace(updates=[update]))

    def test_the_kept_moment_is_written_after_a_move_is_confirmed(self):
        from bonsai.bim.module.geometry.operator import OverrideMoveFinish
        from bonsai.bim.module.structural.operator import keep_moments_after_move

        assert keep_moments_after_move in OverrideMoveFinish.callbacks
        point, obj, load = self.setup_case()
        self.move(obj, 4.0)
        bpy.ops.object.select_all(action="DESELECT")
        obj.select_set(True)
        bpy.ops.bim.override_move_finish()  # The step IFC Move runs once a move is confirmed.
        assert tool.Structural.get_force(load) == pytest.approx((0.0, 0.0, -5.0))  # Twice the arm, half the force.

    def test_a_move_by_other_means_is_kept_on_request(self):
        from bonsai.bim.module.structural.decorator import UNKEPT_ITEMS
        from bonsai.bim.module.structural.load_decoration_data import ShaderInfo

        point, obj, load = self.setup_case()
        self.move(obj, 4.0)  # As the gizmo or a typed location moves it: no IFC Move to confirm.
        self.report_move(obj)
        assert UNKEPT_ITEMS == {point.id()}
        assert tool.Structural.get_force(load) == pytest.approx((0.0, 0.0, -10.0))  # Not written yet,
        assert ShaderInfo.preview[load.id()]["ForceZ"] == pytest.approx(-5.0)  # but drawn as it solves.
        bpy.ops.bim.keep_structural_moments(items=str(point.id()))
        assert tool.Structural.get_force(load) == pytest.approx((0.0, 0.0, -5.0))
        assert not UNKEPT_ITEMS

    def test_moving_back_is_kept_without_writing(self):
        from bonsai.bim.module.structural.decorator import UNKEPT_ITEMS
        from bonsai.bim.module.structural.load_decoration_data import ShaderInfo

        point, obj, load = self.setup_case()
        self.move(obj, 4.0)
        self.report_move(obj)
        self.move(obj, 2.0)  # As an undo or a cancelled move puts it back.
        self.report_move(obj)
        assert not UNKEPT_ITEMS
        assert not ShaderInfo.preview
        assert tool.Structural.get_force(load) == pytest.approx((0.0, 0.0, -10.0))


class TestApplyStructuralLoadAxes(NewFile):
    def make_item(self, ifc_class, z_down=False):
        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcProject")
        model = ifcopenshell.api.structural.add_structural_analysis_model(ifc)
        if z_down:
            # As RFEM places its models: Z down.
            model.SharedPlacement = ifc.createIfcLocalPlacement(
                None,
                ifc.createIfcAxis2Placement3D(
                    ifc.createIfcCartesianPoint((0.0, 0.0, 0.0)),
                    ifc.createIfcDirection((0.0, 0.0, -1.0)),
                    ifc.createIfcDirection((1.0, 0.0, 0.0)),
                ),
            )
        item = ifcopenshell.api.root.create_entity(ifc, ifc_class=ifc_class)
        ifcopenshell.api.structural.assign_structural_analysis_model(
            ifc, products=[item], structural_analysis_model=model
        )
        obj = bpy.data.objects.new("Item", None)
        bpy.context.scene.collection.objects.link(obj)
        tool.Ifc.link(item, obj)
        bpy.ops.object.select_all(action="DESELECT")
        obj.select_set(True)
        return ifc, item

    def get_activity(self, item):
        return ifcopenshell.util.structural.get_item_activities(item)[0]

    def test_a_force_normal_to_a_surface(self):
        ifc, surface = self.make_item("IfcStructuralSurfaceMember")
        bpy.ops.bim.apply_structural_load(load_group="0", axes="LOCAL_COORDS", z=-2.0)
        activity = self.get_activity(surface)
        assert activity.GlobalOrLocal == "LOCAL_COORDS"
        assert activity.AppliedLoad.PlanarForceZ == -2.0
        assert activity.AppliedLoad.Name.endswith(" local")

    def test_global_by_default(self):
        ifc, surface = self.make_item("IfcStructuralSurfaceMember")
        bpy.ops.bim.apply_structural_load(load_group="0", z=-2.0)
        assert self.get_activity(surface).GlobalOrLocal == "GLOBAL_COORDS"

    def test_local_values_are_not_turned_into_the_model_axes(self):
        ifc, surface = self.make_item("IfcStructuralSurfaceMember", z_down=True)
        bpy.ops.bim.apply_structural_load(load_group="0", axes="LOCAL_COORDS", z=-2.0)
        assert self.get_activity(surface).AppliedLoad.PlanarForceZ == -2.0

    def test_global_values_are_turned_into_the_model_axes(self):
        ifc, surface = self.make_item("IfcStructuralSurfaceMember", z_down=True)
        bpy.ops.bim.apply_structural_load(load_group="0", axes="GLOBAL_COORDS", z=-2.0)
        assert self.get_activity(surface).AppliedLoad.PlanarForceZ == 2.0

    def test_a_point_connection_takes_global_axes(self):
        ifc, point = self.make_item("IfcStructuralPointConnection")
        bpy.ops.bim.apply_structural_load(load_group="0", axes="LOCAL_COORDS", z=-2.0)
        activity = self.get_activity(point)
        assert activity.GlobalOrLocal == "GLOBAL_COORDS"
        assert not activity.AppliedLoad.Name.endswith(" local")

    def test_editing_a_load_changes_its_axes(self):
        ifc, surface = self.make_item("IfcStructuralSurfaceMember")
        bpy.ops.bim.apply_structural_load(load_group="0", axes="LOCAL_COORDS", z=-2.0)
        activity = self.get_activity(surface)
        case = str(ifcopenshell.util.structural.get_activity_load_cases(activity)[0].id())
        bpy.ops.bim.edit_structural_load_values(
            activity=activity.id(), load_group=case, initial_load_group=case, axes="GLOBAL_COORDS", z=-3.0
        )
        assert activity.GlobalOrLocal == "GLOBAL_COORDS"
        assert activity.AppliedLoad.PlanarForceZ == -3.0
        assert not activity.AppliedLoad.Name.endswith(" local")

    def test_an_angle_in_local_axes(self):
        # The calculator's angle and slope inputs give a force in a member's own axes as well as in global ones.
        ifc, surface = self.make_item("IfcStructuralSurfaceMember", z_down=True)
        bpy.ops.bim.apply_structural_load(
            load_group="0", axes="LOCAL_COORDS", input_mode="ANGLE", magnitude=2.0, angle=30.0
        )
        activity = self.get_activity(surface)
        assert activity.GlobalOrLocal == "LOCAL_COORDS"
        # 30 degrees from +X towards +Z, in the member's axes, so not turned into the model's.
        assert activity.AppliedLoad.PlanarForceX == pytest.approx(2.0 * math.cos(math.radians(30)))
        assert activity.AppliedLoad.PlanarForceZ == pytest.approx(1.0)
        assert activity.AppliedLoad.Name == "2 N/m2 at 30 deg local"

    def test_a_line_load_per_projected_length(self):
        ifc, member = self.make_item("IfcStructuralCurveMember")
        bpy.ops.bim.apply_structural_load(load_group="0", projected=True, z=-2.0)
        activity = self.get_activity(member)
        assert activity.ProjectedOrTrue == "PROJECTED_LENGTH"
        assert activity.GlobalOrLocal == "GLOBAL_COORDS"
        assert activity.AppliedLoad.Name.endswith(" projected")

    def test_a_line_load_per_true_length_by_default(self):
        ifc, member = self.make_item("IfcStructuralCurveMember")
        bpy.ops.bim.apply_structural_load(load_group="0", z=-2.0)
        assert self.get_activity(member).ProjectedOrTrue is None

    def test_a_local_line_load_is_per_true_length(self):
        # IFC allows a load per projected length in global axes only.
        ifc, member = self.make_item("IfcStructuralCurveMember")
        bpy.ops.bim.apply_structural_load(load_group="0", axes="LOCAL_COORDS", projected=True, z=-2.0)
        activity = self.get_activity(member)
        assert activity.ProjectedOrTrue is None
        assert activity.AppliedLoad.Name.endswith(" local")

    def test_an_area_load_per_projected_area(self):
        ifc, surface = self.make_item("IfcStructuralSurfaceMember")
        bpy.ops.bim.apply_structural_load(load_group="0", projected=True, z=-2.0)
        activity = self.get_activity(surface)
        assert activity.ProjectedOrTrue == "PROJECTED_LENGTH"
        assert activity.GlobalOrLocal == "GLOBAL_COORDS"
        assert activity.AppliedLoad.Name.endswith(" projected")

    def test_a_local_area_load_is_per_true_area(self):
        ifc, surface = self.make_item("IfcStructuralSurfaceMember")
        bpy.ops.bim.apply_structural_load(load_group="0", axes="LOCAL_COORDS", projected=True, z=-2.0)
        activity = self.get_activity(surface)
        assert activity.ProjectedOrTrue is None
        assert activity.AppliedLoad.Name.endswith(" local")

    def test_a_point_load_is_never_projected(self):
        ifc, point = self.make_item("IfcStructuralPointConnection")
        bpy.ops.bim.apply_structural_load(load_group="0", projected=True, z=-2.0)
        assert not self.get_activity(point).AppliedLoad.Name.endswith(" projected")

    def edit_activity(self, activity, **values):
        case = str(ifcopenshell.util.structural.get_activity_load_cases(activity)[0].id())
        bpy.ops.bim.edit_structural_load_values(
            activity=activity.id(), load_group=case, initial_load_group=case, **values
        )

    def test_editing_a_load_to_per_true_length(self):
        ifc, member = self.make_item("IfcStructuralCurveMember")
        bpy.ops.bim.apply_structural_load(load_group="0", projected=True, z=-2.0)
        activity = self.get_activity(member)
        self.edit_activity(activity, projected=False, z=-3.0)
        assert activity.ProjectedOrTrue == "TRUE_LENGTH"
        assert not activity.AppliedLoad.Name.endswith(" projected")

    def test_editing_a_load_to_per_projected_length(self):
        ifc, member = self.make_item("IfcStructuralCurveMember")
        bpy.ops.bim.apply_structural_load(load_group="0", z=-2.0)
        activity = self.get_activity(member)
        self.edit_activity(activity, projected=True, z=-2.0)
        assert activity.ProjectedOrTrue == "PROJECTED_LENGTH"
        assert activity.AppliedLoad.Name.endswith(" projected")

    def test_editing_a_projected_load_into_local_axes(self):
        ifc, member = self.make_item("IfcStructuralCurveMember")
        bpy.ops.bim.apply_structural_load(load_group="0", projected=True, z=-2.0)
        activity = self.get_activity(member)
        self.edit_activity(activity, axes="LOCAL_COORDS", projected=True, z=-2.0)
        assert activity.GlobalOrLocal == "LOCAL_COORDS"
        assert activity.ProjectedOrTrue == "TRUE_LENGTH"


class TestPlacingAPoint(NewFile):
    """Place Point moves a structural point to a distance and direction from another, as the book dimensions one:
    C, 200 mm at 60 degrees from B"""

    def add_point(self, ifc, name, x, z=0.0):
        point = ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcStructuralPointConnection", name=name)
        mesh = bpy.data.meshes.new(name)
        mesh.from_pydata([(0.0, 0.0, 0.0)], [], [])
        obj = bpy.data.objects.new(name, mesh)
        obj.location = (x, 0.0, z)
        bpy.context.scene.collection.objects.link(obj)
        tool.Ifc.link(point, obj)
        return point, obj

    def setup_points(self):
        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcProject")
        b, b_obj = self.add_point(ifc, "B", 1.0, 0.5)
        c, c_obj = self.add_point(ifc, "C", 3.0)
        bpy.context.view_layer.update()
        bpy.context.view_layer.objects.active = c_obj
        return ifc, b, c, c_obj

    def test_placing_by_distance_and_angle(self):
        _, b, c, c_obj = self.setup_points()
        bpy.ops.bim.place_structural_point(
            point_id=c.id(), from_point=str(b.id()), input_mode="ANGLE", distance=0.2, direction="Q1", angle=60.0
        )
        at = c_obj.matrix_world @ c_obj.data.vertices[0].co
        assert (at.x, at.y, at.z) == pytest.approx(
            (1.0 + 0.2 * math.cos(math.radians(60)), 0.0, 0.5 + 0.2 * math.sin(math.radians(60)))
        )
        # Written to the IFC, not only moved in Blender.
        assert c.ObjectPlacement.RelativePlacement.Location.Coordinates == pytest.approx((at.x, 0.0, at.z))

    def get_force_props(self, c, **values):
        props = SimpleNamespace(
            input_mode="ANGLE", magnitude=500.0, direction="Q1", angle=0.0, rise=1.0, run=1.0, x=0.0, y=0.0, z=0.0
        )
        props.__dict__.update(force_point=c.id(), has_axes=False, on_axes=False, direction_locked=False, **values)
        props.get_components = lambda: (props.x, props.y, props.z)
        return props

    def get_force_direction(self, props):
        x, z = tool.Structural.get_in_plane_components(
            props.input_mode,
            magnitude=props.magnitude,
            angle=props.angle,
            rise=props.rise,
            run=props.run,
            direction=props.direction,
        )
        return x, z

    def test_a_force_pointed_toward_another_point(self):
        """Problem 2.29: the force at C in member BC, along the line from C to B"""
        from bonsai.bim.module.structural.operator import update_toward_point

        _, b, c, _ = self.setup_points()
        props = self.get_force_props(c, toward_point=str(b.id()))
        update_toward_point(props, bpy.context)
        # From C at (3, 0) to B at (1, 0.5), keeping its magnitude, its direction now known.
        x, z = self.get_force_direction(props)
        assert (x, z) == pytest.approx((-2.0 * 500 / math.hypot(2, 0.5), 0.5 * 500 / math.hypot(2, 0.5)))
        assert props.direction_locked

    def test_a_force_pointed_toward_another_point_from_its_components(self):
        from bonsai.bim.module.structural.operator import update_toward_point

        _, b, c, _ = self.setup_points()
        props = self.get_force_props(c, toward_point=str(b.id()), input_mode="COMPONENTS", x=0.0, z=-300.0)
        update_toward_point(props, bpy.context)
        assert props.input_mode == "ANGLE"
        assert props.magnitude == pytest.approx(300.0)
        x, z = self.get_force_direction(props)
        assert z / x == pytest.approx(-0.25) and x < 0

    def test_toward_lists_the_other_points(self):
        from bonsai.bim.module.structural.operator import get_toward_point_items

        _, b, c, _ = self.setup_points()
        items = get_toward_point_items(self.get_force_props(c), bpy.context)
        assert [i[1] for i in items] == ["None", "B"]

    def apply_toward(self, b, c, c_obj, **values):
        """A force at C pointed toward B, as along member BC"""
        bpy.ops.object.select_all(action="DESELECT")
        c_obj.select_set(True)
        bpy.ops.bim.apply_structural_load(
            load_group="0", input_mode="COMPONENTS", force_point=c.id(), toward_point=str(b.id()), **values
        )
        (activity,) = ifcopenshell.util.structural.get_item_activities(c)
        return activity

    def test_a_force_follows_the_point_it_is_pointed_toward(self):
        from bonsai.bim.module.structural.operator import follow_toward_points

        _, b, c, c_obj = self.setup_points()
        # Toward B, at (1, 0.5) from C at (3, 0): 2 left and 0.5 up.
        activity = self.apply_toward(b, c, c_obj, x=-200.0, z=50.0)
        assert tool.Structural.get_toward(activity) == b
        assert tool.Structural.get_toward_force(activity) is None  # On the line already.
        # B moves to straight above C: the force turns to point up, its size kept.
        b_obj = tool.Ifc.get_object(b)
        b_obj.location = (3.0, 0.0, 2.0)
        bpy.context.view_layer.update()
        assert tool.Structural.are_toward_forces_stale()
        follow_toward_points()
        size = math.hypot(200.0, 50.0)
        assert tool.Structural.get_force(activity.AppliedLoad) == pytest.approx((0.0, 0.0, size))
        assert not tool.Structural.are_toward_forces_stale()

    def test_a_push_toward_a_point_stays_a_push(self):
        from bonsai.bim.module.structural.operator import follow_toward_points

        _, b, c, c_obj = self.setup_points()
        # A strut's push at C, from B's side: the force acts away from B.
        from bonsai.bim.module.structural.operator import write_activity_forces

        activity = self.apply_toward(b, c, c_obj, x=-200.0, z=50.0)
        write_activity_forces({activity: (200.0, 0.0, -50.0)})
        tool.Structural.set_push(activity, True)
        assert tool.Structural.get_toward_force(activity) is None  # Still on the line, the other way along it.
        b_obj = tool.Ifc.get_object(b)
        b_obj.location = (3.0, 0.0, 2.0)
        bpy.context.view_layer.update()
        follow_toward_points()
        assert tool.Structural.get_force(activity.AppliedLoad) == pytest.approx((0.0, 0.0, -math.hypot(200.0, 50.0)))

    def test_no_point_toward_no_link(self):
        _, b, c, c_obj = self.setup_points()
        activity = self.apply_toward(b, c, c_obj, x=-200.0, z=50.0)
        tool.Structural.set_toward(activity, None)
        assert tool.Structural.get_toward(activity) is None

    def setup_cables(self):
        """Example 2.23: C hung from A by a cable down at 60 degrees, and from B, 2 to its right, at 30"""
        ifc, b, c, c_obj = self.setup_points()
        a, _ = self.add_point(ifc, "A", 0.0)
        b_obj = tool.Ifc.get_object(b)
        b_obj.location = (2.0, 0.0, 0.0)
        bpy.context.view_layer.update()
        return ifc, a, b, c, c_obj

    def test_placing_where_two_lines_meet(self):
        from bonsai.bim.module.structural.load_decoration_data import ShaderInfo

        _, a, b, c, c_obj = self.setup_cables()
        bpy.ops.bim.place_structural_point(
            point_id=c.id(),
            from_point=str(a.id()),
            input_mode="ANGLE",
            direction="Q8",
            angle=60.0,
            known="MEETS",
            meet_point=str(b.id()),
            meet_input_mode="ANGLE",
            meet_direction="Q5",
            meet_angle=30.0,
        )
        at = c_obj.matrix_world @ c_obj.data.vertices[0].co
        # 1 along the cable from A and 1.73 along the one from B.
        assert (at.x, at.y, at.z) == pytest.approx((0.5, 0.0, -math.sqrt(3) / 2))
        assert c.ObjectPlacement.RelativePlacement.Location.Coordinates == pytest.approx((at.x, 0.0, at.z))
        assert not ShaderInfo.guide_lines  # Drawn only while the dialog is open.

    def test_lines_that_never_meet_ahead_of_both_points_place_nothing(self):
        _, a, b, c, c_obj = self.setup_cables()
        before = tuple(c_obj.matrix_world @ c_obj.data.vertices[0].co)
        for direction, angle in (("Q8", 60.0), ("Q1", 30.0)):  # Parallel; and away from A's, meeting behind B.
            with pytest.raises(RuntimeError, match="never meet"):
                bpy.ops.bim.place_structural_point(
                    point_id=c.id(),
                    from_point=str(a.id()),
                    input_mode="ANGLE",
                    direction="Q8",
                    angle=60.0,
                    known="MEETS",
                    meet_point=str(b.id()),
                    meet_input_mode="ANGLE",
                    meet_direction=direction,
                    meet_angle=angle,
                )
        assert tuple(c_obj.matrix_world @ c_obj.data.vertices[0].co) == pytest.approx(before)

    def test_placing_by_components(self):
        _, b, c, c_obj = self.setup_points()
        bpy.ops.bim.place_structural_point(
            point_id=c.id(), from_point=str(b.id()), input_mode="COMPONENTS", dx=-0.3, dz=0.4
        )
        at = c_obj.matrix_world @ c_obj.data.vertices[0].co
        assert (at.x, at.z) == pytest.approx((0.7, 0.9))

    def test_a_kept_moment_follows_the_point_placed(self):
        ifc, b, c, c_obj = self.setup_points()
        centre, _ = self.add_point(ifc, "A", 0.0)
        bpy.context.view_layer.update()
        case = ifcopenshell.api.structural.add_structural_load_case(ifc, name="Case")
        load = ifcopenshell.api.structural.add_structural_load(
            ifc, name="Z -10 N", ifc_class="IfcStructuralLoadSingleForce"
        )
        load.ForceX, load.ForceY, load.ForceZ = 0.0, 0.0, -10.0
        activity = ifcopenshell.api.structural.add_structural_activity(
            ifc, applied_load=load, structural_member=c, ifc_class="IfcStructuralPointAction"
        )
        ifcopenshell.api.group.assign_group(ifc, products=[activity], group=case)
        tool.Structural.set_locks(activity, False, True)
        tool.Structural.set_moment_centre(case, centre)
        tool.Structural.set_resultant_moment(case, -30.0)  # C at x = 3: 3 x -10, clockwise.
        # C to x = 1 + 0.5 = 1.5, from B: half the arm, so twice the force.
        bpy.ops.bim.place_structural_point(
            point_id=c.id(), from_point=str(b.id()), input_mode="COMPONENTS", dx=0.5, dz=0.0
        )
        assert tool.Structural.get_force(load) == pytest.approx((0.0, 0.0, -20.0))

    def test_placing_from_the_origin(self):
        _, _, c, c_obj = self.setup_points()
        bpy.ops.bim.place_structural_point(
            point_id=c.id(), from_point="ORIGIN", input_mode="ANGLE", distance=0.2, direction="Q4", angle=30.0
        )
        at = c_obj.matrix_world @ c_obj.data.vertices[0].co
        # 30 degrees up from -X: 150 degrees from +X.
        assert (at.x, at.z) == pytest.approx((0.2 * math.cos(math.radians(150)), 0.2 * math.sin(math.radians(150))))

    def test_placing_from_the_3d_cursor(self):
        _, _, c, c_obj = self.setup_points()
        bpy.context.scene.cursor.location = (-1.0, 0.0, 2.0)
        bpy.ops.bim.place_structural_point(
            point_id=c.id(), from_point="CURSOR", input_mode="COMPONENTS", dx=0.5, dz=-0.5
        )
        at = c_obj.matrix_world @ c_obj.data.vertices[0].co
        assert (at.x, at.z) == pytest.approx((-0.5, 1.5))

    def test_placing_from_a_picked_object(self):
        _, _, c, c_obj = self.setup_points()
        empty = bpy.data.objects.new("Corner", None)  # Any object: its origin.
        empty.location = (2.0, 0.0, 1.0)
        bpy.context.scene.collection.objects.link(empty)
        bpy.context.view_layer.update()
        tool.Structural.get_structural_props().place_from_object = empty
        bpy.ops.bim.place_structural_point(
            point_id=c.id(), from_point="OBJECT", input_mode="COMPONENTS", dx=0.0, dz=0.25
        )
        at = c_obj.matrix_world @ c_obj.data.vertices[0].co
        assert (at.x, at.z) == pytest.approx((2.0, 1.25))

    def test_placing_by_components_with_dz_from_another_point(self):
        # As Example 2.19 dimensions a joint: Δx from B, but 4' above A.
        ifc, b, c, c_obj = self.setup_points()
        a, _ = self.add_point(ifc, "A", 0.0, 2.0)
        bpy.context.view_layer.update()
        bpy.ops.bim.place_structural_point(
            point_id=c.id(), from_point=str(b.id()), input_mode="COMPONENTS", dx=-0.3, dz=0.4, length_from=str(a.id())
        )
        at = c_obj.matrix_world @ c_obj.data.vertices[0].co
        assert (at.x, at.z) == pytest.approx((0.7, 2.4))

    def test_level_with_another_point(self):
        ifc, b, c, c_obj = self.setup_points()
        a, _ = self.add_point(ifc, "A", 0.0, 2.0)
        bpy.context.view_layer.update()
        bpy.ops.bim.place_structural_point(
            point_id=c.id(), from_point=str(b.id()), input_mode="COMPONENTS", dx=0.5, dz=0.0, length_from=str(a.id())
        )
        at = c_obj.matrix_world @ c_obj.data.vertices[0].co
        assert (at.x, at.z) == pytest.approx((1.5, 2.0))

    def test_the_inputs_read_dz_from_the_point_it_is_measured_from(self):
        from bonsai.bim.module.structural.operator import fill_place_inputs

        ifc, b, c, c_obj = self.setup_points()
        a, _ = self.add_point(ifc, "A", 0.0, 2.0)
        bpy.context.view_layer.update()
        props = SimpleNamespace(
            point_id=c.id(), from_point=str(b.id()), input_mode="COMPONENTS", length_from=str(a.id()), dx=0.0, dz=0.0
        )
        props.distance = props.direction = props.angle = props.rise = props.run = None
        props.known = "DISTANCE"
        fill_place_inputs(props)
        # C at (3, 0): 2 right of B, 2 below A.
        assert (props.dx, props.dz) == pytest.approx((2.0, -2.0))

    def test_placing_along_a_slope_until_a_dz(self):
        # As Example 2.19's D: along the member from B, rising 4 in 3 to the left, until it is a height above B.
        _, b, c, c_obj = self.setup_points()
        bpy.ops.bim.place_structural_point(
            point_id=c.id(),
            from_point=str(b.id()),
            input_mode="SLOPE",
            direction="Q4",
            rise=4.0,
            run=3.0,
            known="DZ",
            dz=1.0,
        )
        at = c_obj.matrix_world @ c_obj.data.vertices[0].co
        assert (at.x, at.z) == pytest.approx((1.0 - 0.75, 1.5))

    def test_placing_along_a_slope_until_a_height_above_another_point(self):
        ifc, b, c, c_obj = self.setup_points()
        a, _ = self.add_point(ifc, "A", 0.0, 2.0)
        bpy.context.view_layer.update()
        bpy.ops.bim.place_structural_point(
            point_id=c.id(),
            from_point=str(b.id()),
            input_mode="SLOPE",
            direction="Q4",
            rise=4.0,
            run=3.0,
            known="DZ",
            dz=0.4,
            length_from=str(a.id()),
        )
        at = c_obj.matrix_world @ c_obj.data.vertices[0].co
        # Up 2.4 - 0.5 = 1.9 from B, so 1.9 x 3/4 to the left.
        assert (at.x, at.z) == pytest.approx((1.0 - 1.425, 2.4))

    def test_placing_at_an_angle_until_a_dx(self):
        _, b, c, c_obj = self.setup_points()
        bpy.ops.bim.place_structural_point(
            point_id=c.id(), from_point=str(b.id()), input_mode="ANGLE", direction="Q1", angle=45.0, known="DX", dx=0.5
        )
        at = c_obj.matrix_world @ c_obj.data.vertices[0].co
        assert (at.x, at.z) == pytest.approx((1.5, 1.0))

    def test_a_direction_that_never_reaches_the_length_leaves_the_point(self):
        _, b, c, c_obj = self.setup_points()
        with pytest.raises(RuntimeError, match="never reaches"):
            bpy.ops.bim.place_structural_point(
                point_id=c.id(),
                from_point=str(b.id()),
                input_mode="ANGLE",
                direction="Q1",
                angle=0.0,
                known="DZ",
                dz=0.3,
            )
        at = c_obj.matrix_world @ c_obj.data.vertices[0].co
        assert (at.x, at.z) == pytest.approx((3.0, 0.0))


class TestDuplicateStructuralLoadCase(NewFile):
    def test_duplicating_a_load_case_and_telling_the_callbacks(self):
        from bonsai.bim.module.structural.operator import DuplicateStructuralLoadCase

        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcProject")
        load_case = ifcopenshell.api.structural.add_structural_load_case(ifc, name="About A")
        calls = []
        callback = lambda original, copy: calls.append((original, copy))
        DuplicateStructuralLoadCase.callbacks.append(callback)
        try:
            bpy.ops.bim.duplicate_structural_load_case(load_case=load_case.id())
        finally:
            DuplicateStructuralLoadCase.callbacks.remove(callback)
        copy = next(c for c in ifc.by_type("IfcStructuralLoadCase") if c != load_case)
        assert copy.Name == "About A (copy)"
        assert calls == [(load_case, copy)]


class TestDuplicatingALoadCaseKeepsTheCalculatorsState(NewFile):
    """A load case about A with a load group, a force on B linked to twice a force on C in the group, a locked
    resultant at B and a kept moment, duplicated to take moments about another point"""

    def test_the_copy_keeps_the_calculators_state_as_its_own(self):
        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcProject")
        case = ifcopenshell.api.structural.add_structural_load_case(ifc, name="About A")
        group = ifcopenshell.api.structural.add_structural_load_group(ifc, name="Wind")
        ifcopenshell.api.group.assign_group(ifc, products=[group], group=case)
        load = ifcopenshell.api.structural.add_structural_load(
            ifc, name="100 lbf", ifc_class="IfcStructuralLoadSingleForce"
        )
        points = {
            name: ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcStructuralPointConnection", name=name)
            for name in ("A", "B", "C")
        }
        activities = {}
        for name, target in (("B", case), ("C", group)):
            activity = ifcopenshell.api.structural.add_structural_activity(
                ifc, applied_load=load, structural_member=points[name], ifc_class="IfcStructuralPointAction"
            )
            ifcopenshell.api.group.assign_group(ifc, products=[activity], group=target)
            activities[name] = activity
        tool.Structural.set_magnitude_link(activities["B"], activities["C"], 2.0)
        tool.Structural.edit_bbim_structural(activities["B"], {"DirectionLocked": True})
        tool.Structural.edit_bbim_structural(case, {"MomentCentre": points["A"].GlobalId, "ResultantMoment": 0.0})
        tool.Structural.set_resultant(points["B"], case, True, False, (0.0, 0.0, -100.0))
        tool.Structural.set_resultant_eighth(points["B"], case, "Q4")

        bpy.ops.bim.duplicate_structural_load_case(load_case=case.id())
        copy = next(c for c in ifc.by_type("IfcStructuralLoadCase") if c != case)
        pset = ifcopenshell.util.element.get_pset(copy, "BBIM_Structural")
        assert pset["MomentCentre"] == points["A"].GlobalId and pset["ResultantMoment"] == 0.0
        assert tool.Structural.get_resultant(points["B"], copy) == tool.Structural.get_resultant(points["B"], case)
        assert tool.Structural.get_resultant_eighth(points["B"], copy) == "Q4"
        copied = tool.Structural.get_copied_activities(case, copy)
        on_b, on_c = copied[activities["B"]], copied[activities["C"]]
        assert ifcopenshell.util.element.get_pset(on_b, "BBIM_Structural", "DirectionLocked") is True
        # Linked to the copy's force on C, not the original's, which stays linked as it was.
        assert tool.Structural.get_magnitude_link(on_b) == on_c.GlobalId
        assert tool.Structural.get_magnitude_ratio(on_b) == 2.0
        assert tool.Structural.get_magnitude_link(activities["B"]) == activities["C"].GlobalId


class TestChoosingTheMomentCentreOfALoadCase(NewFile):
    """Choosing the point a load case's moments are taken about from the load case being edited, not only the one
    shown"""

    def setup_case(self):
        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcProject")
        case = ifcopenshell.api.structural.add_structural_load_case(ifc, name="About B")
        points = {
            name: ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcStructuralPointConnection", name=name)
            for name in ("A", "B")
        }
        return ifc, case, points

    def test_choosing_a_point_for_a_load_case(self):
        ifc, case, points = self.setup_case()
        bpy.ops.bim.set_structural_moment_centre(load_case=case.id(), point=str(points["B"].id()))
        assert tool.Structural.get_moment_centre(case) == points["B"]

    def test_choosing_none(self):
        ifc, case, points = self.setup_case()
        tool.Structural.set_moment_centre(case, points["A"])
        bpy.ops.bim.set_structural_moment_centre(load_case=case.id(), point="NONE")
        assert tool.Structural.get_moment_centre(case) is None

    def test_the_selected_point_by_default(self):
        ifc, case, points = self.setup_case()
        obj = bpy.data.objects.new("A", None)
        bpy.context.scene.collection.objects.link(obj)
        tool.Ifc.link(points["A"], obj)
        bpy.context.view_layer.objects.active = obj
        bpy.ops.bim.set_structural_moment_centre(load_case=case.id())
        assert tool.Structural.get_moment_centre(case) == points["A"]

    def test_picking_the_point_nearest_the_click(self):
        from bonsai.bim.module.structural import operator as structural_operator

        ifc, case, points = self.setup_case()
        for name, x in (("A", 0.0), ("B", 1.0)):
            mesh = bpy.data.meshes.new(name)
            mesh.from_pydata([(0.0, 0.0, 0.0)], [], [])
            obj = bpy.data.objects.new(name, mesh)
            obj.location = (x, 0.0, 0.0)
            bpy.context.scene.collection.objects.link(obj)
            tool.Ifc.link(points[name], obj)
        bpy.context.view_layer.update()

        # A view drawing X at 100 pixels a metre.
        def project(region, rv3d, co):
            return Vector((co.x * 100.0, co.z * 100.0))

        with mock.patch.object(structural_operator, "location_3d_to_region_2d", project):
            assert structural_operator.pick_point_connection(None, None, 95.0, 6.0) == points["B"]
            assert structural_operator.pick_point_connection(None, None, 50.0, 0.0) is None  # A miss.


class TestAppliedMoments(NewFile):
    """Example 2.20's force moved to B with its couple: 10 down at B and a moment of -50 applied at B, the same about
    B, about C below it and about A, 5 to its right, as 10 down at A alone is"""

    def add_point(self, ifc, name, x, z=0.0):
        point = ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcStructuralPointConnection", name=name)
        mesh = bpy.data.meshes.new(name)
        mesh.from_pydata([(0.0, 0.0, 0.0)], [], [])
        obj = bpy.data.objects.new(name, mesh)
        obj.location = (x, 0.0, z)
        bpy.context.scene.collection.objects.link(obj)
        tool.Ifc.link(point, obj)
        return point

    def setup_case(self, moment_y=50.0):
        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcProject")
        case = ifcopenshell.api.structural.add_structural_load_case(ifc, name="Force and couple at B")
        points = {"A": self.add_point(ifc, "A", 0.0), "B": self.add_point(ifc, "B", -5.0)}
        points["C"] = self.add_point(ifc, "C", -5.0, -15.0)
        bpy.context.view_layer.update()
        load = ifcopenshell.api.structural.add_structural_load(
            ifc, name="Z -10 N", ifc_class="IfcStructuralLoadSingleForce"
        )
        load.ForceZ = -10.0
        load.MomentY = moment_y  # By the right-hand rule about +Y: clockwise as the X-Z plane is seen from -Y.
        activity = ifcopenshell.api.structural.add_structural_activity(
            ifc, applied_load=load, structural_member=points["B"], ifc_class="IfcStructuralPointAction"
        )
        ifcopenshell.api.group.assign_group(ifc, products=[activity], group=case)
        return ifc, case, points, load, activity

    def test_an_applied_moment_is_counter_clockwise_positive(self):
        _, _, _, load, _ = self.setup_case()
        assert tool.Structural.get_applied_moment(load) == pytest.approx(-50.0)

    def test_an_applied_moment_counts_the_same_about_any_point(self):
        _, case, points, _, _ = self.setup_case()
        assert tool.Structural.get_moment_about(case, points["B"]) == pytest.approx(-50.0)
        assert tool.Structural.get_moment_about(case, points["C"]) == pytest.approx(-50.0)
        # The force's +50 about A, and the couple's -50.
        assert tool.Structural.get_moment_about(case, points["A"]) == pytest.approx(0.0)

    def test_a_kept_moment_solves_with_the_applied_moment_known(self):
        from bonsai.bim.module.structural.operator import solve_case_moment

        _, case, points, load, activity = self.setup_case(moment_y=20.0)  # -20 applied.
        tool.Structural.set_locks(activity, False, True)  # The force's magnitude is the unknown.
        tool.Structural.set_moment_centre(case, points["A"])
        # About A: the force at B, 5 to the left, makes the other -30, so 6 up.
        changed, error = solve_case_moment(case, -50.0)
        assert not error
        assert changed[load] == pytest.approx((0.0, 0.0, 6.0))

    def test_edit_load_keeps_the_moment_in_every_input_mode(self):
        from bonsai.bim.module.structural.operator import get_load_attributes

        _, _, _, load, _ = self.setup_case()
        props = SimpleNamespace(
            input_mode="ANGLE",
            magnitude=10.0,
            angle=0.0,
            rise=1.0,
            run=1.0,
            direction="Q7",
            x=0.0,
            y=0.0,
            z=0.0,
            moment_x=0.0,
            moment_y=0.0,
            moment_z=0.0,
            moment=-50.0,
            given="MAGNITUDE",
            given_value=0.0,
            on_axes=False,
            has_axes=False,
            axes_tilt=0.0,
        )
        attributes = get_load_attributes(props, "IfcStructuralPointConnection", load)
        assert attributes["MomentY"] == pytest.approx(50.0)
        assert attributes["ForceZ"] == pytest.approx(-10.0)

    def test_the_resultant_at_the_point_names_its_couple(self):
        from bonsai.bim.module.structural.data import StructuralItemLoadsData
        from bonsai.bim.module.structural.report import get_resultant_calculation

        _, _, _, _, activity = self.setup_case()
        calculation = get_resultant_calculation([activity], "N")
        summary = calculation["summary"]
        assert summary.startswith("R = 10.00 N")
        assert summary.endswith(", with a couple M = -50.00 N.m (clockwise)")
        # Listed with the force, before the resultant, as the diagram draws it.
        assert [row["symbol"] for row in calculation["forces"]] == ["F_{1}", "M_{1}", "R"]
        couple = calculation["forces"][1]
        assert couple["magnitude"] == "50.00 N.m" and couple["direction"] == "clockwise"
        label = StructuralItemLoadsData.get_resultant_label([(0.0, 0.0, -10.0)], -50.0)
        assert "M = -50" in label and label.startswith("R = 10")


class TestMovingLoadsToAPoint(NewFile):
    """Example 2.21's roof: 12 down 1 left of the column's axis and 10 down 1 right of it, moved to the axis: 22
    down with a couple of +12 - 10 = +2"""

    def add_point(self, ifc, name, x, z=0.0):
        point = ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcStructuralPointConnection", name=name)
        mesh = bpy.data.meshes.new(name)
        mesh.from_pydata([(0.0, 0.0, 0.0)], [], [])
        obj = bpy.data.objects.new(name, mesh)
        obj.location = (x, 0.0, z)
        bpy.context.scene.collection.objects.link(obj)
        tool.Ifc.link(point, obj)
        return point

    def setup_roof(self):
        ifc = ifcopenshell.file(schema="IFC4")
        tool.Ifc.set(ifc)
        ifcopenshell.api.root.create_entity(ifc, ifc_class="IfcProject")
        model = ifcopenshell.api.structural.add_structural_analysis_model(ifc)
        case = ifcopenshell.api.structural.add_structural_load_case(ifc, name="At Roof")
        model.LoadedBy = [case]
        points = {name: self.add_point(ifc, name, x, 26.0) for name, x in (("ROOF", 0.0), ("L", -1.0), ("R", 1.0))}
        bpy.context.view_layer.update()
        loads = {}
        for name, value in (("L", -12.0), ("R", -10.0)):
            load = ifcopenshell.api.structural.add_structural_load(
                ifc, name=f"{value} kip", ifc_class="IfcStructuralLoadSingleForce"
            )
            load.ForceZ = value
            activity = ifcopenshell.api.structural.add_structural_activity(
                ifc, applied_load=load, structural_member=points[name], ifc_class="IfcStructuralPointAction"
            )
            ifcopenshell.api.group.assign_group(ifc, products=[activity], group=case)
            loads[name] = load
        return ifc, model, case, points, loads

    def get_moved(self, ifc, source):
        target = next(c for c in ifc.by_type("IfcStructuralLoadCase") if c != source)
        (activity,) = [o for r in target.IsGroupedBy for o in r.RelatedObjects]
        return target, activity

    def test_moving_loads_to_a_point_makes_a_force_and_a_couple(self):
        ifc, model, case, points, _ = self.setup_roof()
        bpy.ops.bim.move_structural_loads_to_point(
            load_case=case.id(), point=str(points["ROOF"].id()), target="NEW", new_load_case_name="On the column axis"
        )
        target, activity = self.get_moved(ifc, case)
        assert target.Name == "On the column axis" and target in model.LoadedBy
        assert activity.AssignedToStructuralItem[0].RelatingElement == points["ROOF"]
        assert tool.Structural.get_force(activity.AppliedLoad) == pytest.approx((0.0, 0.0, -22.0))
        assert tool.Structural.get_applied_moment(activity.AppliedLoad) == pytest.approx(2.0)
        assert tool.Structural.get_moved_from(activity) == case

    def test_lists_name_where_a_moved_load_came_from(self):
        from bonsai.bim.module.structural.data import StructuralLoadCasesData, StructuralLoadsData

        ifc, model, case, points, loads = self.setup_roof()
        bpy.ops.bim.move_structural_loads_to_point(load_case=case.id(), point=str(points["ROOF"].id()), target="NEW")
        target, activity = self.get_moved(ifc, case)
        rows = {a["id"]: a for c in StructuralLoadCasesData.load_cases() for a in c["activities"]}
        assert rows[activity.id()]["name"].endswith(" ← At Roof") and rows[activity.id()]["moved"]
        source_rows = [a for c in StructuralLoadCasesData.load_cases() if c["id"] == case.id() for a in c["activities"]]
        assert source_rows and not any(a["moved"] or "←" in a["name"] for a in source_rows)
        assert StructuralLoadsData.moved_from() == {activity.AppliedLoad.id(): "At Roof"}

    def test_a_moved_load_follows_its_loads_after_any_ifc_operator(self):
        ifc, model, case, points, loads = self.setup_roof()
        bpy.ops.bim.move_structural_loads_to_point(load_case=case.id(), point=str(points["ROOF"].id()), target="NEW")
        _, activity = self.get_moved(ifc, case)
        loads["L"].ForceZ = -16.0  # As any edit might, then an IFC operator ends.
        bpy.ops.bim.set_structural_moment_centre(load_case=case.id(), point=str(points["ROOF"].id()))
        assert tool.Structural.get_force(activity.AppliedLoad) == pytest.approx((0.0, 0.0, -26.0))
        assert tool.Structural.get_applied_moment(activity.AppliedLoad) == pytest.approx(6.0)

    def test_a_moved_load_removed_is_forgotten(self):
        ifc, model, case, points, _ = self.setup_roof()
        bpy.ops.bim.move_structural_loads_to_point(load_case=case.id(), point=str(points["ROOF"].id()), target="NEW")
        target, activity = self.get_moved(ifc, case)
        ifcopenshell.api.structural.remove_structural_activity(ifc, activity=activity)
        tool.Structural.refresh_moved_loads()
        assert tool.Structural.get_moved_loads(target) == []

    def test_a_moved_load_case_removed_takes_its_load_definition(self):
        ifc, model, case, points, loads = self.setup_roof()
        bpy.ops.bim.move_structural_loads_to_point(load_case=case.id(), point=str(points["ROOF"].id()), target="NEW")
        target, activity = self.get_moved(ifc, case)
        load_id = activity.AppliedLoad.id()
        bpy.ops.bim.remove_structural_load_case(load_case=target.id())
        assert load_id not in {l.id() for l in ifc.by_type("IfcStructuralLoad")}
        assert set(ifc.by_type("IfcStructuralLoad")) == set(loads.values())

    def test_a_moved_load_removed_takes_its_load_definition(self):
        ifc, model, case, points, _ = self.setup_roof()
        bpy.ops.bim.move_structural_loads_to_point(load_case=case.id(), point=str(points["ROOF"].id()), target="NEW")
        _, activity = self.get_moved(ifc, case)
        load_id = activity.AppliedLoad.id()
        bpy.ops.bim.remove_structural_activity(activity=activity.id())
        assert load_id not in {l.id() for l in ifc.by_type("IfcStructuralLoad")}

    def test_a_moved_load_definition_applied_elsewhere_is_kept(self):
        ifc, model, case, points, _ = self.setup_roof()
        bpy.ops.bim.move_structural_loads_to_point(load_case=case.id(), point=str(points["ROOF"].id()), target="NEW")
        target, activity = self.get_moved(ifc, case)
        load = activity.AppliedLoad
        ifcopenshell.api.structural.add_structural_activity(
            ifc, applied_load=load, structural_member=points["L"], ifc_class="IfcStructuralPointAction"
        )
        bpy.ops.bim.remove_structural_load_case(load_case=target.id())
        assert load in ifc.by_type("IfcStructuralLoad")

    def test_an_unused_load_definition_not_from_a_move_is_kept(self):
        ifc, model, case, points, _ = self.setup_roof()
        bpy.ops.bim.move_structural_loads_to_point(load_case=case.id(), point=str(points["ROOF"].id()), target="NEW")
        target, _ = self.get_moved(ifc, case)
        spare = ifcopenshell.api.structural.add_structural_load(
            ifc, name="Spare", ifc_class="IfcStructuralLoadSingleForce"
        )
        bpy.ops.bim.remove_structural_load_case(load_case=target.id())
        assert spare in ifc.by_type("IfcStructuralLoad")

    def test_undoing_a_removed_moved_load_case_brings_back_its_load_definition(self):
        ifc, model, case, points, _ = self.setup_roof()
        bpy.ops.bim.move_structural_loads_to_point(load_case=case.id(), point=str(points["ROOF"].id()), target="NEW")
        target, activity = self.get_moved(ifc, case)
        load_id = activity.AppliedLoad.id()
        bpy.ops.bim.remove_structural_load_case(load_case=target.id())
        assert load_id not in {l.id() for l in ifc.by_type("IfcStructuralLoad")}
        ifc.undo()
        assert ifc.by_id(load_id).is_a("IfcStructuralLoadSingleForce")

    def test_moving_more_loads_into_the_same_load_case(self):
        ifc, model, case, points, _ = self.setup_roof()
        floor = ifcopenshell.api.structural.add_structural_load_case(ifc, name="On the column axis")
        bpy.ops.bim.move_structural_loads_to_point(
            load_case=case.id(), point=str(points["ROOF"].id()), target=str(floor.id())
        )
        bpy.ops.bim.move_structural_loads_to_point(
            load_case=case.id(), point=str(points["L"].id()), target=str(floor.id())
        )
        assert len(tool.Structural.get_moved_loads(floor)) == 2
        # About L itself: 10 down 2 to its right, clockwise.
        at_l = next(
            a
            for r in floor.IsGroupedBy
            for a in r.RelatedObjects
            if a.AssignedToStructuralItem[0].RelatingElement == points["L"]
        )
        assert tool.Structural.get_applied_moment(at_l.AppliedLoad) == pytest.approx(-20.0)

    def test_moved_and_shared_loads_are_marked(self):
        from bonsai.bim.module.structural.load_decoration_data import ShaderInfo

        ifc, model, case, points, loads = self.setup_roof()
        bpy.ops.bim.move_structural_loads_to_point(load_case=case.id(), point=str(points["ROOF"].id()), target="NEW")
        target, moved = self.get_moved(ifc, case)
        # The 12 at L also applied at R, by sharing its definition, in another load case.
        shared = ifcopenshell.api.structural.add_structural_activity(
            ifc, applied_load=loads["L"], structural_member=points["R"], ifc_class="IfcStructuralPointAction"
        )
        ifcopenshell.api.group.assign_group(ifc, products=[shared], group=target)
        marks = ShaderInfo(target).get_load_marks()
        assert marks[moved.id()] == ("At Roof", None)
        # At L and at R: both uses tagged alike. The 10 at R, at one point, is not.
        original = next(a for a in ifc.get_inverse(loads["L"]) if a.is_a("IfcStructuralActivity") and a != shared)
        assert marks[shared.id()] == marks[original.id()] == (None, "①")
        assert marks[next(a for a in ifc.get_inverse(loads["R"]) if a.is_a("IfcStructuralActivity")).id()] == (
            None,
            None,
        )
        # Reports mark them as the drawing does, and say what the marks mean.
        from bonsai.bim.module.structural.report import get_marked_name, get_marks_note

        assert get_marked_name("12 kip", shared.id(), marks) == "12 kip ①"
        assert get_marked_name("Moved", moved.id(), marks) == "Moved ← At Roof"
        note = get_marks_note([moved.id(), shared.id()], marks)
        assert "moved load" in note and "circled number" in note
        assert get_marks_note([], marks) == ""

    def setup_footing(self, at_b=-60.0, b_up=0.0):
        """Example 2.22's combined footing: 20 down at A and 60 down 12 to its right, moments about A"""
        bpy.ops.bim.create_project()  # With its collections, which a point added as Add Structural Item does needs.
        ifc = tool.Ifc.get()
        model = ifcopenshell.api.structural.add_structural_analysis_model(ifc)
        case = ifcopenshell.api.structural.add_structural_load_case(ifc, name="Footing")
        model.LoadedBy = [case]
        points = {name: self.add_point(ifc, name, x, z) for name, x, z in (("A", 0.0, 0.0), ("B", 12.0, b_up))}
        bpy.context.view_layer.update()
        for name, value in (("A", -20.0), ("B", at_b)):
            load = ifcopenshell.api.structural.add_structural_load(
                ifc, name=f"{value} k", ifc_class="IfcStructuralLoadSingleForce"
            )
            load.ForceZ = value
            activity = ifcopenshell.api.structural.add_structural_activity(
                ifc, applied_load=load, structural_member=points[name], ifc_class="IfcStructuralPointAction"
            )
            ifcopenshell.api.group.assign_group(ifc, products=[activity], group=case)
        bpy.ops.bim.set_structural_moment_centre(load_case=case.id(), point=str(points["A"].id()))
        return ifc, case, points

    def test_moving_loads_to_their_resultant_makes_one_force_with_no_couple(self):
        ifc, case, points = self.setup_footing()
        bpy.ops.bim.move_structural_loads_to_point(
            load_case=case.id(), point=str(points["A"].id()), target="NEW", at_resultant=True, new_point_name="R"
        )
        target, activity = self.get_moved(ifc, case)
        point = activity.AssignedToStructuralItem[0].RelatingElement
        assert point not in points.values() and point.Name == "R"
        obj = tool.Ifc.get_object(point)
        # M_A = -60(12) = -720, R = -80: 9 to the right of A.
        assert tuple(obj.matrix_world @ obj.data.vertices[0].co) == pytest.approx((9.0, 0.0, 0.0))
        assert tool.Structural.get_force(activity.AppliedLoad) == pytest.approx((0.0, 0.0, -80.0))
        assert (tool.Structural.get_applied_moment(activity.AppliedLoad) or 0.0) == pytest.approx(0.0, abs=1e-9)
        assert tool.Structural.get_resultant_moves(case) == [(activity, points["A"])]

    def test_on_a_sloping_footing_the_resultant_is_on_the_line_through_the_loads(self):
        ifc, case, points = self.setup_footing(b_up=2.0)
        offset, on_line = tool.Structural.get_resultant_placement(case, points["A"])
        # Still 9 along, M_A = -720 and R = -80, and on the line from A up to B there: 2 x 9 / 12 = 1.5 up.
        assert on_line and tuple(offset) == pytest.approx((9.0, 0.0, 1.5))

    def test_off_one_line_the_resultant_is_at_its_nearest_to_the_point(self):
        ifc, case, points = self.setup_footing()
        extra = self.add_point(ifc, "C", 6.0, 3.0)
        bpy.context.view_layer.update()
        load = ifcopenshell.api.structural.add_structural_load(
            ifc, name="0 k", ifc_class="IfcStructuralLoadSingleForce"
        )
        load.ForceZ = -10.0
        activity = ifcopenshell.api.structural.add_structural_activity(
            ifc, applied_load=load, structural_member=extra, ifc_class="IfcStructuralPointAction"
        )
        ifcopenshell.api.group.assign_group(ifc, products=[activity], group=case)
        offset, on_line = tool.Structural.get_resultant_placement(case, points["A"])
        # M_A = -720 - 60 = -780, R = -90: 8.67 along the level through A.
        assert not on_line and tuple(offset) == pytest.approx((780 / 90, 0.0, 0.0))

    def test_the_resultant_follows_its_loads_as_a_point_moves(self):
        ifc, case, points = self.setup_footing()
        bpy.ops.bim.move_structural_loads_to_point(
            load_case=case.id(), point=str(points["A"].id()), target="NEW", at_resultant=True
        )
        _, activity = self.get_moved(ifc, case)
        tool.Ifc.get_object(points["B"]).location.x = 16.0  # As a move would, then an IFC operator ends.
        bpy.context.view_layer.update()
        tool.Structural.refresh_moved_loads()
        obj = tool.Ifc.get_object(activity.AssignedToStructuralItem[0].RelatingElement)
        # M_A = -60(16) = -960, R = -80: 12 to the right of A, still with no couple.
        assert tuple(obj.matrix_world @ obj.data.vertices[0].co) == pytest.approx((12.0, 0.0, 0.0))
        assert (tool.Structural.get_applied_moment(activity.AppliedLoad) or 0.0) == pytest.approx(0.0, abs=1e-9)

    def test_the_resultant_follows_once_a_move_is_confirmed(self):
        from bonsai.bim.module.geometry.operator import OverrideMoveFinish
        from bonsai.bim.module.structural.operator import follow_moved_loads_after_move

        assert follow_moved_loads_after_move in OverrideMoveFinish.callbacks
        ifc, case, points = self.setup_footing()
        bpy.ops.bim.move_structural_loads_to_point(
            load_case=case.id(), point=str(points["A"].id()), target="NEW", at_resultant=True
        )
        _, activity = self.get_moved(ifc, case)
        b = tool.Ifc.get_object(points["B"])
        b.location.x = 16.0  # Dragged with G, which is no IFC operator.
        bpy.ops.object.select_all(action="DESELECT")
        b.select_set(True)
        bpy.context.view_layer.update()
        bpy.ops.bim.override_move_finish()  # The step IFC Move runs once a move is confirmed.
        obj = tool.Ifc.get_object(activity.AssignedToStructuralItem[0].RelatingElement)
        assert tuple(obj.matrix_world @ obj.data.vertices[0].co) == pytest.approx((12.0, 0.0, 0.0))

    def test_the_resultant_follows_a_move_by_the_gizmo_once_it_ends(self):
        from bonsai.bim.module.structural.decorator import refresh_moved_loads_after_moves

        ifc, case, points = self.setup_footing()
        bpy.ops.bim.move_structural_loads_to_point(
            load_case=case.id(), point=str(points["A"].id()), target="NEW", at_resultant=True
        )
        _, activity = self.get_moved(ifc, case)
        assert not tool.Structural.are_moved_loads_stale()
        tool.Ifc.get_object(points["B"]).location.x = 16.0  # Dragged with the gizmo: no IFC operator ends.
        bpy.context.view_layer.update()
        assert tool.Structural.are_moved_loads_stale()
        assert refresh_moved_loads_after_moves() is None  # The timer, once no move is going on.
        obj = tool.Ifc.get_object(activity.AssignedToStructuralItem[0].RelatingElement)
        assert tuple(obj.matrix_world @ obj.data.vertices[0].co) == pytest.approx((12.0, 0.0, 0.0))
        assert not tool.Structural.are_moved_loads_stale()  # So a later timer adds no empty undo step.

    def test_the_resultant_is_dimensioned_from_the_loads_points(self):
        from bonsai.bim.module.structural.load_decoration_data import ShaderInfo

        ifc, case, points = self.setup_footing()
        bpy.ops.bim.move_structural_loads_to_point(
            load_case=case.id(), point=str(points["A"].id()), target="NEW", at_resultant=True
        )
        target, _ = self.get_moved(ifc, case)
        with mock.patch("bonsai.bim.module.structural.load_decoration_data.DecorationShader"):
            drawing = ShaderInfo(target)
            drawing.update()
        scale = ifcopenshell.util.unit.calculate_unit_scale(ifc)
        texts = [t["text"] for t in drawing.text_info]
        # A to R 9, R to B 3, and A to B 12 overall.
        for length in (9.0, 3.0, 12.0):
            assert f"{length / scale:.2f} {drawing.length_unit}" in texts
        # None in the load case the loads were moved from.
        with mock.patch("bonsai.bim.module.structural.load_decoration_data.DecorationShader"):
            source = ShaderInfo(case)
            source.update()
        assert f"{3.0 / scale:.2f} {source.length_unit}" not in [t["text"] for t in source.text_info]

    def test_the_report_finds_where_the_resultant_acts(self):
        from bonsai.bim.module.structural.report import get_resultant_location_steps

        ifc, case, points = self.setup_footing()
        assert get_resultant_location_steps(case, points["A"], "M_{A}", -720.0, "k", " ft", "A") == []
        bpy.ops.bim.move_structural_loads_to_point(
            load_case=case.id(), point=str(points["A"].id()), target="NEW", at_resultant=True
        )
        steps = get_resultant_location_steps(case, points["A"], "M_{A}", -720.0, "k", " ft", "A")
        assert any("R = R_{z} = -80.00" in step for step in steps)
        assert any("\\Delta x = \\frac{M_{A}}{R_{z}}" in step and "9.00" in step for step in steps)

    def test_a_couple_has_no_single_resultant(self):
        ifc, case, points = self.setup_footing(at_b=20.0)  # 20 up at B against 20 down at A.
        before = len(ifc.by_type("IfcStructuralPointConnection"))
        assert tool.Structural.get_resultant_offset(case, points["A"]) is None
        with pytest.raises(RuntimeError, match="no single resultant"):
            bpy.ops.bim.move_structural_loads_to_point(
                load_case=case.id(), point=str(points["A"].id()), target="NEW", at_resultant=True
            )
        assert len(ifc.by_type("IfcStructuralPointConnection")) == before
