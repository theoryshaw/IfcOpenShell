# Bonsai - OpenBIM Blender Add-on
# Copyright (C) 2021 Dion Moult <dion@thinkmoult.com>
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

from __future__ import annotations

import fractions
import json
import math
import re
from typing import TYPE_CHECKING, Any, Union

import bpy
import ifcopenshell
import ifcopenshell.api.context
import ifcopenshell.api.group
import ifcopenshell.api.pset
import ifcopenshell.api.structural
import ifcopenshell.util.attribute
import ifcopenshell.util.element
import ifcopenshell.util.placement
import ifcopenshell.util.representation
import ifcopenshell.util.shape_builder
import ifcopenshell.util.structural
import ifcopenshell.util.unit
import numpy as np
from mathutils import Matrix, Vector

import bonsai.bim.helper
import bonsai.core.tool
import bonsai.tool as tool

if TYPE_CHECKING:
    from ifcopenshell.api.structural.edit_structural_boundary_condition import (
        AttributeDict,
    )

    from bonsai.bim.module.structural.prop import (
        BIMObjectStructuralProperties,
        BIMStructuralProperties,
    )


class Structural(bonsai.core.tool.Structural):
    @classmethod
    def get_structural_props(cls) -> BIMStructuralProperties:
        return bpy.context.scene.BIMStructuralProperties

    @classmethod
    def get_object_structural_props(cls, obj: bpy.types.Object) -> BIMObjectStructuralProperties:
        return obj.BIMStructuralProperties

    @classmethod
    def get_default_item_axes(cls, edge: Vector) -> Matrix:
        """A curve item's local axes before any roll, as columns: x along its edge, z as near up as is square to it.

        :param edge: The edge's direction, in the item's own coordinates.
        """
        return edge.normalized().to_track_quat("X", "Z").to_matrix()

    @classmethod
    def get_item_axis_roll(cls, edge: Vector, axis: Vector) -> Union[float, None]:
        """The angle in degrees a curve item's local axes are rolled about its edge from their default, for its z
        axis to be its Axis, or None if its Axis gives no z axis, being along the edge.

        As IFC defines a curve item's local axes, z is Axis less its component along the edge, so an Axis a little
        off square is projected rather than refused. Both are in the item's own coordinates.
        """
        x = edge.normalized()
        z = axis.normalized()
        z = z - z.dot(x) * x
        if z.length < 1e-6:
            return None
        default = cls.get_default_item_axes(edge)
        # Rolled by a about x, z becomes cos(a) z0 - sin(a) y0.
        return math.degrees(math.atan2(-z.dot(default.col[1]), z.dot(default.col[2])))

    @classmethod
    def get_item_axes(cls, obj: bpy.types.Object, roll: float) -> Matrix:
        """The world matrix of a curve item's local axes at its edge's start, rolled about the edge by degrees"""
        start, end = obj.data.vertices[0].co, obj.data.vertices[1].co
        axes = cls.get_default_item_axes(end - start) @ Matrix.Rotation(math.radians(roll), 3, "X")
        return obj.matrix_world @ Matrix.Translation(start) @ axes.to_4x4()

    @classmethod
    def turn_axis_off_edge(
        cls, item: ifcopenshell.entity_instance, start: tuple[float, ...], end: tuple[float, ...]
    ) -> None:
        """Give a curve item its default Axis when its edge has come to lie along its Axis.

        An Axis along the edge gives no local z, as when the end of a new, horizontal edge is moved straight up to
        make a column. It is then replaced by the default local z, as Edit Axis shows it at 0 degrees. An Axis that
        gives a local z is kept, as is everything in IFC2X3, which has no Axis.

        :param item: An IfcStructuralCurveMember or IfcStructuralCurveConnection; other items are left alone.
        :param start: The edge's start, in the item's own coordinates.
        :param end: The edge's end, in the item's own coordinates.
        """
        if not (item.is_a("IfcStructuralCurveMember") or item.is_a("IfcStructuralCurveConnection")):
            return
        if tool.Ifc.get_schema() == "IFC2X3":
            return
        edge = Vector(end) - Vector(start)
        if edge.length < 1e-9:
            return
        if item.Axis and cls.get_item_axis_roll(edge, Vector(item.Axis.DirectionRatios)) is not None:
            return
        axis = cls.get_default_item_axes(edge).col[2]
        ifcopenshell.api.structural.edit_structural_item_axis(tool.Ifc.get(), structural_item=item, axis=tuple(axis))

    @classmethod
    def disable_editing_structural_analysis_model(cls) -> None:
        props = cls.get_structural_props()
        props.active_structural_analysis_model_id = 0

    @classmethod
    def disable_structural_analysis_model_editing_ui(cls) -> None:
        props = cls.get_structural_props()
        props.is_editing = False

    @classmethod
    def enable_editing_structural_analysis_model(cls, model: Union[int, None]) -> None:
        if model:
            props = cls.get_structural_props()
            props.active_structural_analysis_model_id = model

    @classmethod
    def enable_structural_analysis_model_editing_ui(cls) -> None:
        props = cls.get_structural_props()
        props.is_editing = True

    @classmethod
    def enabled_structural_analysis_model_editing_ui(cls) -> bool:
        props = cls.get_structural_props()
        return props.is_editing

    @classmethod
    def ensure_representation_contexts(cls) -> None:
        ifc_file = tool.Ifc.get()
        model = ifcopenshell.util.representation.get_context(ifc_file, "Model")
        if not model:
            model = ifcopenshell.api.context.add_context(
                ifc_file,
                context_type="Model",
                context_identifier="",
                target_view="",
                parent=0,
            )
        graph = ifcopenshell.util.representation.get_context(ifc_file, "Model", "Reference", "GRAPH_VIEW")
        if not graph:
            model = ifcopenshell.api.context.add_context(
                ifc_file,
                context_type="Model",
                context_identifier="Reference",
                target_view="GRAPH_VIEW",
                parent=model,
            )

    @classmethod
    def get_active_structural_analysis_model(cls) -> ifcopenshell.entity_instance:
        props = cls.get_structural_props()
        model = tool.Ifc.get().by_id(props.active_structural_analysis_model_id)
        return model

    @classmethod
    def get_in_plane_components(
        cls,
        mode: str,
        magnitude: float = 0.0,
        angle: float = 0.0,
        rise: float = 0.0,
        run: float = 0.0,
        direction: str = "Q1",
    ) -> tuple[float, float]:
        """Get the horizontal and vertical components of a force in a vertical plane.

        :param mode: ANGLE for an angle in degrees, or SLOPE for a rise over a run.
        :param direction: Q1 to Q8, the eighths of a circle counter-clockwise from +X.
            An angle is measured from the axis the eighth touches, turning into it:
            Q1 from +X towards +Z, Q2 from +Z towards +X, Q3 from +Z towards -X, and
            so on, so that 40 degrees Q4 points 140 degrees from +X. A slope's rise is
            always vertical and its run horizontal, as for a roof pitch, so the eighth
            only gives the quadrant: Q1 and Q2 are up and right, Q3 and Q4 up and left,
            and so on. Negative angles, rises or runs turn the other way.
        :return: The horizontal (X) and vertical (Z) components.
        """
        eighth = int(direction[1])
        if mode == "SLOPE":
            if not (length := math.hypot(rise, run)):
                return 0.0, 0.0
            sign_x = 1 if eighth in (1, 2, 7, 8) else -1
            sign_z = 1 if eighth <= 4 else -1
            return magnitude * sign_x * run / length, magnitude * sign_z * rise / length
        turned = math.radians(angle)
        theta = math.radians(90 * (eighth // 2)) + (turned if eighth % 2 else -turned)
        x, z = magnitude * math.cos(theta), magnitude * math.sin(theta)
        # Keep components along an axis exactly zero rather than rounding noise.
        return (0.0 if abs(x) < 1e-12 * magnitude else x), (0.0 if abs(z) < 1e-12 * magnitude else z)

    @classmethod
    def get_draw_order_key(cls, activity: ifcopenshell.entity_instance) -> tuple[int, int, int]:
        """A sort key for drawing applied loads tip to tail: by their set draw order, else in the order applied"""
        order = ifcopenshell.util.element.get_pset(activity, "BBIM_Structural", "DrawOrder")
        return (0, order, activity.id()) if order is not None else (1, 0, activity.id())

    @classmethod
    def get_chain_activities(
        cls, item: ifcopenshell.entity_instance, load_case: Union[ifcopenshell.entity_instance, None]
    ) -> list[ifcopenshell.entity_instance]:
        """The applied loads on an item in a load case, or in none, in the order they are drawn tip to tail"""

        def is_in_case(activity: ifcopenshell.entity_instance) -> bool:
            groups = [
                r.RelatingGroup
                for r in activity.HasAssignments
                if r.is_a("IfcRelAssignsToGroup") and r.RelatingGroup and r.RelatingGroup.is_a("IfcStructuralLoadGroup")
            ]
            if not load_case:
                return not groups
            # Directly, or through a load group within the case.
            return any(
                g == load_case
                or any(r.is_a("IfcRelAssignsToGroup") and r.RelatingGroup == load_case for r in g.HasAssignments)
                for g in groups
            )

        activities = [
            r.RelatedStructuralActivity for r in item.AssignedStructuralActivity if r.RelatedStructuralActivity
        ]
        return sorted(filter(is_in_case, activities), key=cls.get_draw_order_key)

    @classmethod
    def set_draw_order(cls, activities: list[ifcopenshell.entity_instance]) -> None:
        """Record the order applied loads are drawn tip to tail, which IFC does not order"""
        for order, activity in enumerate(activities, 1):
            cls.edit_bbim_structural(activity, {"DrawOrder": order})

    @classmethod
    def edit_bbim_structural(cls, activity: ifcopenshell.entity_instance, properties: dict[str, Any]) -> None:
        """Set properties of an applied load that Bonsai keeps for itself, in its BBIM_Structural property set"""
        ifc_file = tool.Ifc.get()
        if pset := ifcopenshell.util.element.get_pset(activity, "BBIM_Structural"):
            pset = ifc_file.by_id(pset["id"])
        else:
            pset = ifcopenshell.api.pset.add_pset(ifc_file, product=activity, name="BBIM_Structural")
        ifcopenshell.api.pset.edit_pset(ifc_file, pset=pset, properties=properties)

    @classmethod
    def get_resultant_found(
        cls, locks: list[tuple[bool, bool]], links: Union[list[Union[str, None]], None] = None
    ) -> list[str]:
        """What of a resultant was found, from how many force values were: Edit Resultant finds two unknowns in all.

        :param links: A key per force, the same for forces of equal magnitude, whose magnitudes count as one.
        """
        unknown = sum(not locked for lock in locks for locked in lock)
        # Linked magnitudes unknown together count once; linked to a known one, not at all.
        links = links or [None] * len(locks)
        for key in {k for k in links if k}:
            members = [lock for lock, k in zip(locks, links) if k == key]
            unknown -= sum(not lock[0] for lock in members) - (0 if any(lock[0] for lock in members) else 1)
        return [["magnitude", "direction"], ["magnitude"]][unknown] if unknown < 2 else []

    @classmethod
    def get_locks(cls, activity: ifcopenshell.entity_instance) -> tuple[bool, bool]:
        """Whether an applied load's magnitude and direction are known, so kept when solving for a resultant"""
        pset = ifcopenshell.util.element.get_pset(activity, "BBIM_Structural") or {}
        return pset.get("MagnitudeLocked", True), pset.get("DirectionLocked", True)

    @classmethod
    def set_locks(cls, activity: ifcopenshell.entity_instance, magnitude: bool, direction: bool) -> None:
        if (magnitude, direction) != cls.get_locks(activity):
            cls.edit_bbim_structural(activity, {"MagnitudeLocked": magnitude, "DirectionLocked": direction})

    @classmethod
    def get_capacity(cls, activity: ifcopenshell.entity_instance) -> Union[float, None]:
        """The most an applied load's force may be, as a cable's safe tension, in the project's force unit, if set"""
        value = ifcopenshell.util.element.get_pset(activity, "BBIM_Structural", "Capacity")
        return float(value) if isinstance(value, (int, float)) and value > 0 else None

    @classmethod
    def set_capacity(cls, activity: ifcopenshell.entity_instance, capacity: Union[float, None]) -> None:
        capacity = float(capacity) if capacity and capacity > 0 else None
        if capacity != cls.get_capacity(activity):
            cls.edit_bbim_structural(activity, {"Capacity": capacity})

    @classmethod
    def get_toward(cls, activity: ifcopenshell.entity_instance) -> Union[ifcopenshell.entity_instance, None]:
        """The point an applied load's force is pointed toward, along the line to it, as a member's force acts
        along the member, if it is and the point is still there"""
        guid = ifcopenshell.util.element.get_pset(activity, "BBIM_Structural", "Toward")
        try:
            point = tool.Ifc.get().by_guid(guid) if guid else None
        except RuntimeError:
            return None
        return point if point and point.is_a("IfcStructuralPointConnection") else None

    @classmethod
    def set_toward(
        cls, activity: ifcopenshell.entity_instance, point: Union[ifcopenshell.entity_instance, None]
    ) -> None:
        guid = point.GlobalId if point else None
        if guid != ifcopenshell.util.element.get_pset(activity, "BBIM_Structural", "Toward"):
            cls.edit_bbim_structural(activity, {"Toward": guid})

    @classmethod
    def get_toward_force(cls, activity: ifcopenshell.entity_instance) -> Union[tuple[float, float, float], None]:
        """An applied load's force turned back onto the line from its point to the point it is pointed toward, in
        Blender's axes, the size and sense it had kept, a pull or a push along the member, if it has come off that
        line, as after either point moved. None if it has not, or is pointed toward none."""
        if not (point := cls.get_toward(activity)) or not (connects := activity.AssignedToStructuralItem):
            return None
        if not activity.AppliedLoad or not activity.AppliedLoad.is_a("IfcStructuralLoadSingleForce"):
            return None
        has_point = lambda obj: obj and obj.type == "MESH" and obj.data.vertices
        at, to = tool.Ifc.get_object(connects[0].RelatingElement), tool.Ifc.get_object(point)
        if not has_point(at) or not has_point(to):
            return None
        line = (to.matrix_world @ to.data.vertices[0].co) - (at.matrix_world @ at.data.vertices[0].co)
        length = math.hypot(line.x, line.z)
        if length < 1e-9:
            return None
        ux, uz = line.x / length, line.z / length
        x, y, z = cls.get_force(activity.AppliedLoad)
        size = math.hypot(x, z)
        along = x * ux + z * uz
        sense = 1.0 if along > 0 else -1.0 if along < 0 else (-1.0 if cls.get_push(activity) else 1.0)
        force = (sense * size * ux, y, sense * size * uz)
        tolerance = 1e-9 * max(1.0, size)
        if math.isclose(force[0], x, abs_tol=tolerance) and math.isclose(force[2], z, abs_tol=tolerance):
            return None
        return force

    @classmethod
    def are_toward_forces_stale(cls) -> bool:
        """Whether any force pointed toward a point has come off the line to it, as after a move that ran no IFC
        operator to turn it"""
        ifc_file = tool.Ifc.get()
        if not ifc_file or not hasattr(ifc_file, "schema") or ifc_file.schema == "IFC2X3":
            return False
        return any(cls.get_toward_force(a) for a in ifc_file.by_type("IfcStructuralActivity"))

    @classmethod
    def get_known_component(cls, activity: ifcopenshell.entity_instance) -> Union[str, None]:
        """Which component of an applied load is known, X or Z, its magnitude following from it and its direction"""
        component = ifcopenshell.util.element.get_pset(activity, "BBIM_Structural", "KnownComponent")
        return component if component in ("X", "Z") else None

    @classmethod
    def set_known_component(cls, activity: ifcopenshell.entity_instance, component: Union[str, None]) -> None:
        if component != cls.get_known_component(activity):
            cls.edit_bbim_structural(activity, {"KnownComponent": component})

    @classmethod
    def get_push(cls, activity: ifcopenshell.entity_instance) -> bool:
        """Whether an applied load pushes on its item rather than pulls, which IFC's force vector cannot say"""
        return bool(ifcopenshell.util.element.get_pset(activity, "BBIM_Structural", "Push"))

    # Marks an eighth measured against a point's own axes in generated names, as in "Q8 (x′z′)".
    ON_AXES = " (x′z′)"

    @classmethod
    def get_eighth_on_axes(cls, name: Union[str, None]) -> Union[str, None]:
        """The eighth a generated load name gives against the point's own axes, as Q8 (x′z′), or Q8′ as names made
        before gave it, if it gives one"""
        match = re.search(r" (Q[1-8])(?:′| \(x′z′\))$", name or "")
        return match[1] if match else None

    @classmethod
    def get_opposite_eighth(cls, eighth: str) -> str:
        """The eighth opposite another, as Q8 is to Q4, for the side a push arrives from"""
        return f"Q{(int(eighth[1]) + 3) % 8 + 1}"

    @classmethod
    def set_push(cls, activity: ifcopenshell.entity_instance, push: bool) -> None:
        if push != cls.get_push(activity):
            cls.edit_bbim_structural(activity, {"Push": push})

    @classmethod
    def get_magnitude_link(cls, activity: ifcopenshell.entity_instance) -> Union[str, None]:
        """The GlobalId of the applied load an applied load's magnitude is linked to, if any"""
        return ifcopenshell.util.element.get_pset(activity, "BBIM_Structural", "SameMagnitudeAs") or None

    @classmethod
    def get_carried_link(
        cls,
        activity: ifcopenshell.entity_instance,
        activities: list[ifcopenshell.entity_instance],
        overrides: Union[dict[str, Any], None] = None,
    ) -> Union[tuple[ifcopenshell.entity_instance, float], None]:
        """The applied load an applied load's magnitude is linked to, and how many times it is, if that load acts
        elsewhere than among these, the forces at its own point: a force carried over from the point it was found
        at, as a cable's tension from one end to the other, known here. None if it is not.

        :param overrides: Links to take instead of applied loads' own, by GlobalId, as get_magnitude_links takes.
        """
        if overrides and activity.GlobalId in overrides:
            link = overrides[activity.GlobalId]
            guid, ratio = link if isinstance(link, tuple) else (link, 1.0)
        else:
            guid, ratio = cls.get_magnitude_link(activity), cls.get_magnitude_ratio(activity)
        if not guid or not ratio or guid in {a.GlobalId for a in activities}:
            return None
        try:
            other = tool.Ifc.get().by_guid(guid)
        except RuntimeError:
            return None
        if not other.is_a("IfcStructuralActivity") or not other.AppliedLoad:
            return None
        if not other.AppliedLoad.is_a("IfcStructuralLoadSingleForce"):
            return None
        return other, ratio

    @classmethod
    def get_magnitude_ratio(cls, activity: ifcopenshell.entity_instance) -> float:
        """How many times the magnitude of the applied load it is linked to an applied load's magnitude is, 1 if
        equal or unset"""
        return ifcopenshell.util.element.get_pset(activity, "BBIM_Structural", "MagnitudeRatio") or 1.0

    @classmethod
    def set_magnitude_link(
        cls,
        activity: ifcopenshell.entity_instance,
        other: Union[ifcopenshell.entity_instance, None],
        ratio: float = 1.0,
    ) -> None:
        """Link an applied load's magnitude to another's, as equal or a number of times it, as two equal tensions
        are or a quarter of a load, or unlink it"""
        guid = other.GlobalId if other else None
        ratio = None if not guid or math.isclose(ratio, 1.0) else ratio
        if guid != cls.get_magnitude_link(activity) or (ratio or 1.0) != cls.get_magnitude_ratio(activity):
            cls.edit_bbim_structural(activity, {"SameMagnitudeAs": guid, "MagnitudeRatio": ratio})

    @classmethod
    def get_magnitude_groups(
        cls, activities: list[ifcopenshell.entity_instance], overrides: Union[dict[str, Any], None] = None
    ) -> list[Union[str, None]]:
        """A key per applied load, the same for those whose magnitudes are linked, directly or through others
        among them, or None for one linked to none of them.

        :param overrides: Links to take instead of applied loads' own, by GlobalId, as while editing one: the
            other's GlobalId or None, or that and a ratio.
        """
        return cls.get_magnitude_links(activities, overrides)[0]

    @classmethod
    def get_magnitude_links(
        cls, activities: list[ifcopenshell.entity_instance], overrides: Union[dict[str, Any], None] = None
    ) -> tuple[list[Union[str, None]], list[float]]:
        """get_magnitude_groups, with each applied load's magnitude as a factor of a magnitude its group shares,
        from the ratios of their links, 1 for one linked to none"""
        overrides = overrides or {}
        guids = {a.GlobalId for a in activities}
        edges: dict[str, list[tuple[str, float]]] = {guid: [] for guid in guids}
        for activity in activities:
            if activity.GlobalId in overrides:
                link = overrides[activity.GlobalId]
                other, ratio = link if isinstance(link, tuple) else (link, 1.0)
            else:
                other, ratio = cls.get_magnitude_link(activity), cls.get_magnitude_ratio(activity)
            if other in guids and other != activity.GlobalId and ratio:
                # This one's magnitude is ratio times the other's, and the other's this one's over ratio.
                edges[activity.GlobalId].append((other, 1 / ratio))
                edges[other].append((activity.GlobalId, ratio))
        keys: dict[str, str] = {}
        factors: dict[str, float] = {}
        for activity in activities:
            if activity.GlobalId in keys:
                continue
            root, queue = activity.GlobalId, [activity.GlobalId]
            keys[root], factors[root] = root, 1.0
            while queue:
                guid = queue.pop()
                for other, ratio in edges[guid]:
                    if other not in keys:
                        keys[other], factors[other] = root, factors[guid] * ratio
                        queue.append(other)
        counts = {key: list(keys.values()).count(key) for key in set(keys.values())}
        groups = [keys[a.GlobalId] if counts[keys[a.GlobalId]] > 1 else None for a in activities]
        return groups, [factors[a.GlobalId] if group else 1.0 for a, group in zip(activities, groups)]

    @classmethod
    def get_axes_rotation(cls, item: ifcopenshell.entity_instance) -> np.ndarray:
        """A structural item's own axes, as the columns x', y' and z' of a rotation, global ones if it has none"""
        if ccs := getattr(item, "ConditionCoordinateSystem", None):
            return ifcopenshell.util.placement.get_placement(ccs)[:3, :3]
        return np.eye(3)

    @classmethod
    def get_axes_tilt(cls, item: ifcopenshell.entity_instance) -> Union[float, None]:
        """The degrees a structural item's own axes are tilted by in the X-Z plane, x' turning from +X towards +Z.

        :return: 0 if they are not set, or None if they are turned otherwise than in that plane.
        """
        if not getattr(item, "ConditionCoordinateSystem", None):
            return 0.0
        rotation = cls.get_axes_rotation(item)
        x, y = rotation[:, 0], rotation[:, 1]
        if abs(x[1]) > 1e-6 or abs(y[1] - 1) > 1e-6:
            return None
        return math.degrees(math.atan2(x[2], x[0]))

    @classmethod
    def get_axes_slope(cls, item: ifcopenshell.entity_instance) -> Union[tuple[float, float], None]:
        """The rise and run a point's axes were tilted by, if set as a slope and still matching their tilt"""
        pset = ifcopenshell.util.element.get_pset(item, "BBIM_Structural") or {}
        rise, run, tilt = pset.get("AxesRise"), pset.get("AxesRun"), cls.get_axes_tilt(item)
        if rise is None or run is None or tilt is None or not (rise or run):
            return None
        # Against the line's angle from the horizontal, as a slope falling to the right has the same one.
        line = abs(tilt) % 180
        if not math.isclose(math.degrees(math.atan2(abs(rise), abs(run))), min(line, 180 - line), abs_tol=1e-6):
            return None
        return rise, run

    @classmethod
    def set_axes_slope(cls, item: ifcopenshell.entity_instance, slope: Union[tuple[float, float], None]) -> None:
        """Remember the slope a point's axes were tilted by, as an incline is given, or forget it"""
        pset = ifcopenshell.util.element.get_pset(item, "BBIM_Structural") or {}
        rise, run = slope or (None, None)
        # Against what is stored, so that a slope gone stale is cleared too.
        if (rise, run) != (pset.get("AxesRise"), pset.get("AxesRun")):
            cls.edit_bbim_structural(item, {"AxesRise": rise, "AxesRun": run})

    @classmethod
    def get_axes_terms(
        cls, item: ifcopenshell.entity_instance
    ) -> tuple[str, Union[str, None], float, Union[tuple[float, float], None]]:
        """The terms a point's axes were set in, as Edit Axes takes them.

        :return: "THREE_D", or "ANGLE" or "SLOPE" in the X-Z plane, then the eighth x' points into, its angle
            from that eighth's axis, and the slope's rise and run if set as one.
        """
        if cls.get_axes_tilt(item) is None:
            return "THREE_D", None, 0.0, None
        rotation = cls.get_axes_rotation(item)
        eighth, angle, _, _ = cls.get_eighth(rotation[0, 0], rotation[2, 0])
        slope = cls.get_axes_slope(item)
        return ("SLOPE" if slope else "ANGLE"), eighth, angle, slope

    @classmethod
    def to_axes(cls, x: float, z: float, tilt: float) -> tuple[float, float]:
        """Global X and Z components as components along axes tilted by degrees in the X-Z plane, x' and z'"""
        c, s = math.cos(math.radians(tilt)), math.sin(math.radians(tilt))
        return x * c + z * s, -x * s + z * c

    @classmethod
    def from_axes(cls, x: float, z: float, tilt: float) -> tuple[float, float]:
        """Components along axes tilted by degrees in the X-Z plane, x' and z', as global X and Z components"""
        c, s = math.cos(math.radians(tilt)), math.sin(math.radians(tilt))
        return x * c - z * s, x * s + z * c

    @classmethod
    def get_activity_load_case(
        cls, activity: ifcopenshell.entity_instance
    ) -> Union[ifcopenshell.entity_instance, None]:
        """The load case an applied load is in, directly or through a load group within it"""
        cases = ifcopenshell.util.structural.get_activity_load_cases(activity)
        return cases[0] if cases else None

    @classmethod
    def get_activity_factor(
        cls, activity: ifcopenshell.entity_instance, load_case: Union[ifcopenshell.entity_instance, None]
    ) -> float:
        """What an applied load is multiplied by in a load case, as Show Loads draws it there: the Coefficient of
        each load group from the case down to the activity, the case's own included, times the Factor of each
        IfcRelAssignsToGroupByFactor on the way. 1 if the activity is not in the case."""

        def factor_up(obj: ifcopenshell.entity_instance, depth: int) -> Union[float, None]:
            if depth > 10:
                return None
            for rel in obj.HasAssignments or ():
                group = rel.RelatingGroup if rel.is_a("IfcRelAssignsToGroup") else None
                if not group or not group.is_a("IfcStructuralLoadGroup"):
                    continue
                rel_factor = rel.Factor if rel.is_a("IfcRelAssignsToGroupByFactor") and rel.Factor is not None else 1.0
                coefficient = group.Coefficient if group.Coefficient is not None else 1.0
                if group == load_case:
                    return rel_factor * coefficient
                if (above := factor_up(group, depth + 1)) is not None:
                    return above * rel_factor * coefficient
            return None

        if not load_case:
            return 1.0
        factor = factor_up(activity, 0)
        return 1.0 if factor is None else factor

    @classmethod
    def get_resultant(
        cls, item: ifcopenshell.entity_instance, load_case: ifcopenshell.entity_instance
    ) -> Union[dict[str, Any], None]:
        """The resultant locked at an item for a load case: MagnitudeLocked, DirectionLocked and Force, if any"""
        return cls.get_resultants(item).get(load_case.GlobalId)

    @classmethod
    def get_resultants(cls, item: ifcopenshell.entity_instance) -> dict[str, dict[str, Any]]:
        value = ifcopenshell.util.element.get_pset(item, "BBIM_Structural", "Resultants")
        try:
            return json.loads(value) if value else {}
        except ValueError:
            return {}

    @classmethod
    def set_resultant(
        cls,
        item: ifcopenshell.entity_instance,
        load_case: ifcopenshell.entity_instance,
        magnitude_locked: bool,
        direction_locked: bool,
        force: tuple[float, float, float],
        maximise: Union[str, None] = None,
    ) -> None:
        """Keep a resultant locked at an item for a load case, so that solving keeps it so, or forget it if unlocked.

        A resultant is no IFC entity, so it is kept on the item, by load case GlobalId.

        :param maximise: The GlobalId of the applied load made as large as the capacities allow, if one is.
        """
        resultants = cls.get_resultants(item)
        if magnitude_locked or direction_locked:
            resultants[load_case.GlobalId] = {
                "MagnitudeLocked": magnitude_locked,
                "DirectionLocked": direction_locked,
                "Force": [float(c) for c in force],
            }
            if maximise:
                resultants[load_case.GlobalId]["Maximise"] = maximise
        elif load_case.GlobalId not in resultants:
            return
        else:
            del resultants[load_case.GlobalId]
        cls.edit_bbim_structural(item, {"Resultants": json.dumps(resultants) if resultants else None})

    @classmethod
    def get_resultant_eighth(
        cls, item: ifcopenshell.entity_instance, load_case: ifcopenshell.entity_instance
    ) -> Union[str, None]:
        """The eighth a resultant's angle is chosen to be measured in at an item for a load case, if any"""
        value = ifcopenshell.util.element.get_pset(item, "BBIM_Structural", "ResultantEighths")
        try:
            eighth = (json.loads(value) if value else {}).get(load_case.GlobalId)
        except ValueError:
            return None
        return eighth if eighth in [f"Q{i}" for i in range(1, 9)] else None

    @classmethod
    def set_resultant_eighth(
        cls, item: ifcopenshell.entity_instance, load_case: ifcopenshell.entity_instance, eighth: Union[str, None]
    ) -> None:
        """Choose the eighth a resultant's angle is measured in, as from -X rather than +Z, or forget it.

        Kept on the item by load case GlobalId, apart from Resultants, which holds only locked ones.
        """
        if eighth == cls.get_resultant_eighth(item, load_case):
            return
        value = ifcopenshell.util.element.get_pset(item, "BBIM_Structural", "ResultantEighths")
        try:
            eighths = json.loads(value) if value else {}
        except ValueError:
            eighths = {}
        if eighth:
            eighths[load_case.GlobalId] = eighth
        else:
            eighths.pop(load_case.GlobalId, None)
        cls.edit_bbim_structural(item, {"ResultantEighths": json.dumps(eighths) if eighths else None})

    @classmethod
    def get_point_items(cls, case: ifcopenshell.entity_instance) -> list[ifcopenshell.entity_instance]:
        """The structural point connections with loads in a load case, directly or in its load groups, by name"""
        items, groups, seen = set(), [case], set()
        while groups:
            group = groups.pop()
            if group.id() in seen:
                continue
            seen.add(group.id())
            for rel in group.IsGroupedBy or []:
                for obj in rel.RelatedObjects:
                    if obj.is_a("IfcStructuralLoadGroup") and not cls.is_load_case(obj):
                        groups.append(obj)
                    elif obj.is_a("IfcStructuralActivity") and (connects := obj.AssignedToStructuralItem):
                        if (item := connects[0].RelatingElement) and item.is_a("IfcStructuralPointConnection"):
                            items.add(item)
        return sorted(items, key=lambda item: (item.Name or "", item.id()))

    @classmethod
    def get_moment_about(
        cls, case: ifcopenshell.entity_instance, centre: ifcopenshell.entity_instance
    ) -> Union[float, None]:
        """The sum of the moments of a load case's point forces about a point connection, and of the moments
        applied as loads at its points, which are the same about any point, counter-clockwise positive as the X-Z
        plane is seen from -Y, in its force unit times the project's length unit, or None if it has neither"""
        location = lambda obj: np.array(obj.matrix_world @ obj.data.vertices[0].co, dtype=float)
        has_point = lambda obj: obj and obj.type == "MESH" and obj.data.vertices
        if not has_point(centre_obj := tool.Ifc.get_object(centre)):
            return None
        at = location(centre_obj)
        length_scale = ifcopenshell.util.unit.calculate_unit_scale(tool.Ifc.get())
        total, found = 0.0, False
        for item in cls.get_point_items(case):
            if not has_point(obj := tool.Ifc.get_object(item)):
                continue
            for activity in cls.get_chain_activities(item, case):
                load = activity.AppliedLoad
                if not load or not load.is_a("IfcStructuralLoadSingleForce"):
                    continue
                force = np.array(cls.get_force(load))
                total += cls.get_moment(at, location(obj), force)[0] / length_scale
                found = True
        for _, moment in cls.get_case_applied_moments(case):
            total += moment
            found = True
        return total if found else None

    @classmethod
    def get_moment_centre(cls, load_group: ifcopenshell.entity_instance) -> Union[ifcopenshell.entity_instance, None]:
        """The point connection moments are taken about for a load case or load group, if one is chosen"""
        guid = ifcopenshell.util.element.get_pset(load_group, "BBIM_Structural", "MomentCentre")
        try:
            centre = tool.Ifc.get().by_guid(guid) if guid else None
        except RuntimeError:
            return None  # Removed since.
        return centre if centre and centre.is_a("IfcStructuralPointConnection") else None

    @classmethod
    def get_centre_symbol(cls, load_group: Union[ifcopenshell.entity_instance, None]) -> str:
        """How a load case's moment centre is written in labels and equations, as ΣM_B: its point's name, or A, as
        statics texts write a moment centre, if it has none"""
        centre = cls.get_moment_centre(load_group) if load_group else None
        return ((centre.Name or "").strip() or "A") if centre else "A"

    @classmethod
    def set_moment_centre(
        cls, load_group: ifcopenshell.entity_instance, centre: Union[ifcopenshell.entity_instance, None]
    ) -> None:
        """Choose the point connection to take moments about for a load case or load group, or none"""
        cls.edit_bbim_structural(load_group, {"MomentCentre": centre.GlobalId if centre else None})

    @classmethod
    def get_resultant_moment(cls, load_group: ifcopenshell.entity_instance) -> Union[float, None]:
        """The sum of moments about its moment centre a load case keeps, counter-clockwise positive, in its force
        unit times the project's length unit, if it is locked: forces changing re-solve the unknown to keep it"""
        value = ifcopenshell.util.element.get_pset(load_group, "BBIM_Structural", "ResultantMoment")
        return None if value is None else float(value)

    @classmethod
    def set_resultant_moment(cls, load_group: ifcopenshell.entity_instance, moment: Union[float, None]) -> None:
        """Keep a sum of moments about a load case's moment centre, or forget it"""
        cls.edit_bbim_structural(load_group, {"ResultantMoment": moment})

    @classmethod
    def get_moment_centre_unknown(
        cls, load_group: ifcopenshell.entity_instance
    ) -> tuple[Union[str, None], Union[ifcopenshell.entity_instance, None]]:
        """Which place a kept moment finds for a load case, if any. Of the moment centre's: ARM, a force's moment
        arm d, A sliding along it; REACH, its distance r from the force's point, A sliding along r; or SWING, the
        angle of r, phi and alpha with it, A swinging round the point. Or the force's own, its point moving and A
        staying: POINT_X or POINT_Z, along X or Z; POINT_REACH, along the line from A; or POINT_SWING, round A.
        With the applied load it is of."""
        value = ifcopenshell.util.element.get_pset(load_group, "BBIM_Structural", "MomentCentreUnknown")
        try:
            unknown = json.loads(value) if value else {}
            activity = tool.Ifc.get().by_guid(unknown["activity"]) if unknown else None
        except (ValueError, KeyError, RuntimeError):
            return None, None
        kind = unknown.get("kind")
        return (
            (kind, activity)
            if kind in ("ARM", "REACH", "SWING", "POINT_X", "POINT_Z", "POINT_REACH", "POINT_SWING") and activity
            else (None, None)
        )

    @classmethod
    def set_moment_centre_unknown(
        cls,
        load_group: ifcopenshell.entity_instance,
        kind: Union[str, None],
        activity: Union[ifcopenshell.entity_instance, None] = None,
    ) -> None:
        """Choose which of the moment centre's place a kept moment finds, from a force's point, or none"""
        value = json.dumps({"kind": kind, "activity": activity.GlobalId}) if kind and activity else None
        cls.edit_bbim_structural(load_group, {"MomentCentreUnknown": value})

    @classmethod
    def solve_force_point(
        cls,
        points: list[np.ndarray],
        forces: list[np.ndarray],
        centre: np.ndarray,
        moment: float,
        j: int,
        axis: str = "X",
    ) -> tuple[np.ndarray, str]:
        """Find where force j must act, the centre and the other forces staying, for the moments of point forces
        about the centre to sum to a moment, counter-clockwise positive as the X-Z plane is seen from -Y.

        Its moment is its Z component times its distance along X from the centre, less its X component times its
        distance along Z, so it is linear in where it acts along any line, and a sine of its angle round the centre.
        Along Y it would change no moment in the X-Z plane, so Y is not offered.

        :param axis: How its point moves: X or Z; REACH, along the line from the centre; or SWING, round the
            centre, its distance kept, to the nearer of the two places that serve.
        :return: Where it acts, and why not if it cannot be found.
        """
        cross = lambda a, b: a[0] * b[2] - a[2] * b[0]
        total = sum(cross(p - centre, f) for p, f in zip(points, forces))
        point = np.array(points[j], dtype=float)
        r = np.array((point[0] - centre[0], 0.0, point[2] - centre[2]))
        if axis in ("REACH", "SWING") and not np.linalg.norm(r):
            return points[j], f"F{j + 1} acts at the centre: no line from it to move along, or round"
        if axis == "SWING":
            reach, size = float(np.linalg.norm(r)), math.hypot(forces[j][0], forces[j][2])
            need = moment - (total - cross(r, forces[j]))  # Its own moment must make up the rest.
            if not size or abs(need) > reach * size * (1 + 1e-12):
                return points[j], f"No angle round the centre makes that moment with F{j + 1} where it is"
            # reach (cos t F_z - sin t F_x) = need: a cosine of t less the angle of (F_z, -F_x).
            towards = math.atan2(-forces[j][0], forces[j][2])
            turn = math.acos(max(-1.0, min(1.0, need / (reach * size))))
            now = math.atan2(r[2], r[0])
            apart = lambda angle: abs((angle - now + math.pi) % (2 * math.pi) - math.pi)
            angle = min((towards + turn, towards - turn), key=apart)
            point[0], point[2] = centre[0] + reach * math.cos(angle), centre[2] + reach * math.sin(angle)
            return point, ""
        if axis == "REACH":
            along = r / np.linalg.norm(r)
            per = cross(along, forces[j])
            if abs(per) < 1e-12:
                return points[j], f"F{j + 1} runs along the line from the centre: moving it along it changes no moment"
            point += (moment - total) / per * along
            return point, ""
        k, per = (0, forces[j][2]) if axis == "X" else (2, -forces[j][0])
        if abs(per) < 1e-12:
            return points[j], f"F{j + 1} runs along {axis}: moving it along {axis} changes no moment"
        point[k] += (moment - total) / per
        return point, ""

    @classmethod
    def solve_centre_position(
        cls,
        points: list[np.ndarray],
        forces: list[np.ndarray],
        centre: np.ndarray,
        moment: float,
        kind: str,
        j: int,
    ) -> tuple[np.ndarray, str]:
        """Find where the moment centre must be for the moments of point forces about it to sum to a moment,
        counter-clockwise positive as the X-Z plane is seen from -Y, moving it one way from where it is.

        Moving the centre changes every force's moment, as all are taken about it: about a centre A, they sum to
        the sum about the origin less A crossed with their resultant, so the sum is linear in where A is.

        :param points: Where each force acts.
        :param kind: How it moves, from force j: ARM, along j's moment arm, its foot kept on j's line of action;
            REACH, along r, from j's point to A; SWING, round j's point, r's length kept, to the nearer of the two
            places that serve.
        :return: The centre, and why not if it could not be found.
        """
        cross = lambda a, b: a[0] * b[2] - a[2] * b[0]
        resultant = sum(forces)
        about_origin = sum(cross(p, f) for p, f in zip(points, forces))
        # The sum about A is about_origin - cross(A, resultant); find A on its path for it to be the moment.
        point, force = points[j], forces[j]
        if kind == "SWING":
            r = np.array((centre[0] - point[0], 0.0, centre[2] - point[2]))
            reach = float(np.linalg.norm(r))
            size = math.hypot(resultant[0], resultant[2])
            if not reach or not size:
                return centre, "A is at the force's point, or the forces add to nothing: swinging A changes nothing"
            # r (cos t resultant_z - sin t resultant_x) must be this, a cosine of t less the resultant's angle.
            need = about_origin - cross(point, resultant) - moment
            if abs(need) > reach * size * (1 + 1e-12):
                return centre, "No angle of r makes that moment: move A further from the force's point, or closer"
            towards = math.atan2(-resultant[0], resultant[2])
            turn = math.acos(max(-1.0, min(1.0, need / (reach * size))))
            now = math.atan2(r[2], r[0])
            apart = lambda angle: abs((angle - now + math.pi) % (2 * math.pi) - math.pi)
            angle = min((towards + turn, towards - turn), key=apart)
            return np.array((point[0] + reach * math.cos(angle), centre[1], point[2] + reach * math.sin(angle))), ""
        if kind == "ARM":
            _, _, start = cls.get_moment(centre, point, force)
            along = np.array((centre[0] - start[0], 0.0, centre[2] - start[2]))
            if not np.linalg.norm(along):
                along = np.array((-force[2], 0.0, force[0]))  # On the line of action: either side of it.
        else:
            start = np.array(point, dtype=float)
            along = np.array((centre[0] - point[0], 0.0, centre[2] - point[2]))
        if not np.linalg.norm(along):
            return centre, "A is at the force's point: no direction to move it along"
        along /= np.linalg.norm(along)
        per = cross(along, resultant)
        if abs(per) < 1e-12 * max(1.0, np.linalg.norm(resultant)):
            return centre, "Moving A that way changes no moment: the forces' resultant runs along it"
        distance = (about_origin - cross(start, resultant) - moment) / per
        return np.array((start[0] + distance * along[0], centre[1], start[2] + distance * along[2])), ""

    @classmethod
    def solve_moment_unknown(
        cls,
        arms: list[np.ndarray],
        forces: list[np.ndarray],
        locks: list[tuple[bool, bool]],
        moment: float,
        links: Union[list[Union[str, None]], None] = None,
        factors: Union[list[float], None] = None,
    ) -> tuple[list[np.ndarray], str]:
        """Find the one unknown value of point forces for their moments about a centre to sum to a moment,
        counter-clockwise positive as the X-Z plane is seen from -Y. A moment is one equation, so finds one value:
        an unlocked magnitude, forces linked to it following by their ratios, or an unlocked direction, the one
        nearer its present direction of the two that make the moment.

        :param arms: Where each force acts, from the centre, in the units the moment's lengths are in.
        :param locks: Whether each force's magnitude and direction are known.
        :param links: A key per force, the same for forces whose magnitudes are linked, which count as one.
        :param factors: Each force's magnitude as a factor of the magnitude its link shares.
        :return: The forces, the unknown found, and why not if it could not be.
        """
        links = links or [None] * len(forces)
        factors = factors or [1.0] * len(forces)
        forces = [np.array(force, dtype=float) for force in forces]
        moment_of = lambda i, force: arms[i][0] * force[2] - arms[i][2] * force[0]
        unknowns, groups = [], set()
        for i, (magnitude, direction) in enumerate(locks):
            members = [j for j in range(len(forces)) if links[i] and links[j] == links[i]] or [i]
            if not magnitude and not any(locks[j][0] for j in members) and links[i] not in groups:
                unknowns.append(("MAGNITUDE", i, members))
                if links[i]:
                    groups.add(links[i])  # Linked magnitudes, all unknown, are one unknown.
            if not direction:
                unknowns.append(("DIRECTION", i, [i]))
        if len(unknowns) != 1:
            if not unknowns:
                return forces, "Unlock one force's magnitude or direction for the moment to find"
            names = ", ".join(f"F{i + 1} {kind.lower()}" for kind, i, _ in unknowns)
            return forces, f"Unlocked: {names}. A moment finds one value; lock the others"
        kind, j, members = unknowns[0]
        if kind == "MAGNITUDE":
            along = {}
            for i in members:
                if not (planar := math.hypot(forces[i][0], forces[i][2])):
                    return forces, f"F{i + 1} has no direction in the X-Z plane to find its magnitude along"
                along[i] = np.array((forces[i][0], 0.0, forces[i][2])) / planar
            per = sum(factors[i] / factors[j] * moment_of(i, along[i]) for i in members)
            if abs(per) < 1e-12:
                return forces, f"F{j + 1}'s line of action passes through the centre: its magnitude makes no moment"
            rest = sum(moment_of(i, force) for i, force in enumerate(forces) if i not in members)
            magnitude = (moment - rest) / per  # Negative reverses it, a pull becoming a push.
            for i in members:
                forces[i] = magnitude * factors[i] / factors[j] * along[i]
            return forces, ""
        magnitude = math.hypot(forces[j][0], forces[j][2])
        reach = math.hypot(arms[j][0], arms[j][2])
        if not magnitude or not reach:
            return forces, f"F{j + 1} acts at the centre or has no magnitude: no direction of it makes a moment"
        # Its moment is magnitude times reach times the sine of the angle from where it acts to its direction.
        need = moment - sum(moment_of(i, force) for i, force in enumerate(forces) if i != j)
        if abs(need) > magnitude * reach * (1 + 1e-12):
            return forces, f"F{j + 1} makes at most {magnitude * reach:.4g} where it acts, too little for that moment"
        towards = math.atan2(arms[j][2], arms[j][0])
        turn = math.asin(max(-1.0, min(1.0, need / (magnitude * reach))))
        now = math.atan2(forces[j][2], forces[j][0])
        apart = lambda angle: abs((angle - now + math.pi) % (2 * math.pi) - math.pi)
        angle = min((towards + turn, towards + math.pi - turn), key=apart)
        forces[j] = np.array((magnitude * math.cos(angle), 0.0, magnitude * math.sin(angle)))
        return forces, ""

    @classmethod
    def get_moment(cls, centre: np.ndarray, point: np.ndarray, force: np.ndarray) -> tuple[float, float, np.ndarray]:
        """The moment about a centre of a force acting at a point, counter-clockwise positive as the X-Z plane is
        seen from -Y, with its moment arm, the perpendicular distance from the centre to the force's line of
        action, and the foot of the arm on that line.

        It is the force's X and Z components times their distances from the centre, by Varignon's theorem.
        IFC's MomentY, by the right-hand rule about +Y, is its negative.
        """
        dx, dz = point[0] - centre[0], point[2] - centre[2]
        moment = dx * force[2] - dz * force[0]
        planar = math.hypot(force[0], force[2])
        if not planar:
            return 0.0, 0.0, np.array(point, dtype=float)
        along = np.array((force[0], 0.0, force[2])) / planar
        foot = point + float(np.dot(centre - point, along)) * along
        foot[1] = point[1]  # On the force's line of action, in its own X-Z plane.
        return moment, abs(moment) / planar, foot

    @classmethod
    def solve_unknowns(
        cls,
        forces: list[tuple[float, float, float]],
        locks: list[tuple[bool, bool]],
        resultant: tuple[float, float, float],
        resultant_locks: tuple[bool, bool],
        links: Union[list[Union[str, None]], None] = None,
        factors: Union[list[float], None] = None,
    ) -> tuple[Union[list[tuple[float, float, float]], None], Union[tuple[float, float, float], None], str]:
        """Find the two unknowns of concurrent forces and their resultant: magnitudes or directions not locked.

        :param forces: The forces, as they are. An unknown magnitude is solved along the force's direction.
        :param locks: Whether each force's magnitude and direction are known.
        :param resultant: The resultant. Only its direction counts if its magnitude is unknown.
        :param resultant_locks: Whether the resultant's magnitude and direction are known.
        :param links: A key per force, the same for forces of equal magnitude, as two equal cable tensions: their
            magnitudes count as one unknown, or follow one that is known.
        :param factors: Each force's magnitude as a factor of the one its links share, as a quarter of another's;
            all 1, equal, if not given.
        :return: The forces and resultant with the unknowns found, or why they cannot be.
        """
        if links and len({key for key in links if key is not None}) < sum(key is not None for key in links):
            return cls.solve_linked_unknowns(
                forces, locks, resultant, resultant_locks, links, factors or [1.0] * len(forces)
            )
        unknowns = [
            (i, kind)
            for i, lock in enumerate(locks)
            for kind, locked in zip(("MAGNITUDE", "DIRECTION"), lock)
            if not locked
        ]
        unknowns += [(None, kind) for kind, locked in zip(("MAGNITUDE", "DIRECTION"), resultant_locks) if not locked]
        if len(unknowns) != 2:
            # Name them as forces are numbered in reports, F1, F2 and so on, and say what to do.
            subscripts = str.maketrans("0123456789", "₀₁₂₃₄₅₆₇₈₉")
            named = [
                f"{'R' if i is None else 'F' + str(i + 1).translate(subscripts)} {kind.lower()}" for i, kind in unknowns
            ]
            if not unknowns:
                return None, None, "Nothing is unlocked: unlock two values to find"
            advice = "unlock one more" if len(unknowns) == 1 else f"lock {len(unknowns) - 2} of them"
            return None, None, f"Unlocked: {', '.join(named)}. Two can be found: {advice}"
        forces = list(forces)
        total = lambda vectors: tuple(sum(v[k] for v in vectors) for k in range(3))
        others = lambda i: total([f for k, f in enumerate(forces) if k != i])
        unit = lambda v: tuple(c / math.hypot(*v) for c in v) if math.hypot(*v) else None
        (i, first), (j, second) = unknowns
        if i is None and j is None:
            return forces, total(forces), ""  # Just their sum.
        if i == j:
            forces[i] = tuple(r - o for r, o in zip(resultant, others(i)))  # The force that makes up the rest.
            return forces, resultant, ""
        if "DIRECTION" in (first, second):
            return None, None, "Finding a direction with another unknown is not supported yet"
        if not (direction := unit(forces[i])) or (j is not None and not unit(forces[j])):
            return None, None, "A force with an unknown magnitude needs a direction: give it a magnitude first"
        if j is None:
            # A force's magnitude and the resultant's: others + a * direction = r * along.
            if not (along := unit(resultant)):
                return None, None, "The resultant needs a direction"
            magnitudes = cls.solve_two_force_magnitudes(tuple(-c for c in others(i)), direction, along)
            if magnitudes is None:
                return None, None, "The force and the resultant are parallel, so their magnitudes cannot be found"
            forces[i] = tuple(magnitudes[0] * c for c in direction)
            return forces, tuple(-magnitudes[1] * c for c in along), ""
        kept = total([f for k, f in enumerate(forces) if k not in (i, j)])
        target = tuple(r - k for r, k in zip(resultant, kept))
        magnitudes = cls.solve_two_force_magnitudes(target, direction, unit(forces[j]))
        if magnitudes is None:
            return None, None, "The two forces are parallel, so they cannot make this resultant"
        forces[i] = tuple(magnitudes[0] * c for c in direction)
        forces[j] = tuple(magnitudes[1] * c for c in unit(forces[j]))
        return forces, resultant, ""

    @classmethod
    def solve_maximised(
        cls,
        forces: list[tuple[float, float, float]],
        locks: list[tuple[bool, bool]],
        resultant: tuple[float, float, float],
        resultant_locks: tuple[bool, bool],
        maximise: int,
        capacities: list[Union[float, None]],
        links: Union[list[Union[str, None]], None] = None,
        factors: Union[list[float], None] = None,
    ) -> tuple[Union[list[tuple[float, float, float]], None], Union[tuple[float, float, float], None], str]:
        """solve_unknowns with one more unknown magnitude, the force maximise, made as large as the capacities let
        it: as the most weight two cables of a given safe tension can hold.

        Each other unknown follows it in proportion, as a + b W, so solving with it at 0 and at 1 gives them; each
        capacity then bounds W, and the least of those bounds is the answer, the force at its capacity governing.

        :param capacities: The most each force may be, in magnitude, or None for no limit.
        """
        unit = lambda v: tuple(c / math.hypot(*v) for c in v) if math.hypot(*v) else None
        if locks[maximise][0]:
            return None, None, "The force to make largest needs its magnitude unknown"
        if not locks[maximise][1] or not (along := unit(forces[maximise])):
            return None, None, "The force to make largest needs a known direction"

        def solve_at(w: float):
            trial, trial_locks = list(forces), list(locks)
            trial[maximise], trial_locks[maximise] = tuple(w * c for c in along), (True, True)
            return cls.solve_unknowns(trial, trial_locks, resultant, resultant_locks, links, factors)

        at_0, _, error = solve_at(0.0)
        if error:
            return None, None, error
        at_1, _, error = solve_at(1.0)
        if error:
            return None, None, error
        low, high = 0.0, math.inf
        for j, capacity in enumerate(capacities):
            if not capacity:
                continue
            if j == maximise:
                a, b = 0.0, 1.0
            else:
                # Along its own direction, so that a force reversing counts against its capacity too.
                direction = unit(forces[j]) or unit(at_1[j]) or (1.0, 0.0, 0.0)
                a = sum(p * q for p, q in zip(at_0[j], direction))
                b = sum(p * q for p, q in zip(at_1[j], direction)) - a
            if abs(b) < 1e-12:
                if abs(a) > capacity * (1 + 1e-9):
                    return None, None, f"F{j + 1} is beyond its capacity whatever the load"
                continue
            ends = sorted(((-capacity - a) / b, (capacity - a) / b))
            low, high = max(low, ends[0]), min(high, ends[1])
        if high == math.inf:
            return None, None, "Nothing limits it: give a force that grows with it a capacity"
        if high < low - 1e-9:
            return None, None, "No load keeps every force within its capacity"
        return solve_at(high)

    @classmethod
    def get_eighth(cls, x: float, z: float, preferred: Union[str, None] = None) -> tuple[str, float, float, float]:
        """Get which eighth of a circle (Q1 to Q8) in-plane components point into, and their angle from its axis.

        :param preferred: An eighth to use if the components lie in it, such as the one a
            load was entered with, as a force on a boundary lies in two.
        :return: The eighth, the angle in degrees from the axis it touches (0 to 45),
            and the components along and across that axis, as a run and a rise.
        """
        theta = math.degrees(math.atan2(z, x)) % 360

        def get_angle(eighth: int) -> float:
            turned = (theta - 90 * (eighth // 2) + 180) % 360 - 180
            return turned if eighth % 2 else -turned

        eighths = [int(preferred[1])] if preferred else []
        # On a diagonal, measure from the horizontal as statics texts do.
        eighths += [{1: 1, 2: 1, 3: 4, 4: 4, 5: 5, 6: 5, 7: 8, 8: 8}[min(int(theta // 45), 7) + 1]]
        eighths += [min(int(theta // 45), 7) + 1]
        eighth = next(e for e in eighths if -1e-6 <= get_angle(e) <= 45 + 1e-6)
        angle = min(max(get_angle(eighth), 0.0), 45.0) + 0.0  # Not -0.0
        length = math.hypot(x, z)
        return f"Q{eighth}", angle, length * math.cos(math.radians(angle)), length * math.sin(math.radians(angle))

    @classmethod
    def get_angle_from_eighth(cls, x: float, z: float, eighth: str) -> Union[float, None]:
        """The angle in degrees of in-plane components from the axis of an eighth, turning the way it turns, as Q4
        measures from -X turning up and Q6 from -Z turning left: 0 to under 360, or None for no direction"""
        if not (x or z):
            return None
        e = int(eighth[1])
        turned = math.degrees(math.atan2(z, x)) - 90 * (e // 2)
        angle = (turned if e % 2 else -turned) % 360
        return 0.0 if angle > 360 - 1e-6 else angle + 0.0

    @classmethod
    def solve_linked_unknowns(
        cls,
        forces: list[tuple[float, float, float]],
        locks: list[tuple[bool, bool]],
        resultant: tuple[float, float, float],
        resultant_locks: tuple[bool, bool],
        links: list[Union[str, None]],
        factors: list[float],
    ) -> tuple[Union[list[tuple[float, float, float]], None], Union[tuple[float, float, float], None], str]:
        """solve_unknowns for forces whose magnitudes are linked, as equal or in a ratio.

        A linked force follows a known magnitude among its links. Otherwise the linked forces stand in as one
        force along the sum of their directions, each weighted by its factor, whose one magnitude is found and
        given to each by its factor.
        """
        forces, locks = list(forces), list(locks)
        unit = lambda v: tuple(c / math.hypot(*v) for c in v) if math.hypot(*v) else None
        groups: dict[str, list[int]] = {}
        for i, key in enumerate(links):
            if key is not None:
                groups.setdefault(key, []).append(i)
        stand_ins: list[tuple[list[int], tuple[float, float, float]]] = []
        for members in (m for m in groups.values() if len(m) > 1):
            if any(not unit(forces[i]) or not locks[i][1] for i in members):
                return None, None, "Forces of equal magnitude need known directions"
            if known := [i for i in members if locks[i][0]]:
                shared = math.hypot(*forces[known[0]]) / factors[known[0]]
                for i in members:
                    forces[i], locks[i] = tuple(shared * factors[i] * c for c in unit(forces[i])), (True, True)
            else:
                along = tuple(sum(factors[i] * unit(forces[i])[k] for i in members) for k in range(3))
                if not math.hypot(*along):
                    return None, None, "Forces of equal magnitude cancel out, so their magnitude cannot be found"
                stand_ins.append((members, along))
        merged = {i for members, _ in stand_ins for i in members}
        kept = [i for i in range(len(forces)) if i not in merged]
        reduced_forces = [forces[i] for i in kept] + [along for _, along in stand_ins]
        reduced_locks = [locks[i] for i in kept] + [(False, True)] * len(stand_ins)
        solved, solved_resultant, error = cls.solve_unknowns(reduced_forces, reduced_locks, resultant, resultant_locks)
        if error:
            return None, None, error
        for n, i in enumerate(kept):
            forces[i] = solved[n]
        for n, (members, along) in enumerate(stand_ins):
            # The stand-in is the shared magnitude times the sum of the directions.
            shared = sum(s * a for s, a in zip(solved[len(kept) + n], along)) / sum(a * a for a in along)
            for i in members:
                forces[i] = tuple(shared * factors[i] * c for c in unit(forces[i]))
        return forces, solved_resultant, ""

    @classmethod
    def solve_two_force_magnitudes(
        cls, target: tuple[float, float, float], first: tuple[float, float, float], second: tuple[float, float, float]
    ) -> Union[tuple[float, float], None]:
        """Get the magnitudes along two unit directions whose forces add up to a target force.

        A negative magnitude reverses that direction. Returns None if the directions are
        parallel, or if together they cannot make the target, as when it is out of their plane.
        """
        dot = lambda a, b: sum(i * j for i, j in zip(a, b))
        cosine = dot(first, second)
        determinant = 1 - cosine * cosine
        if determinant < 1e-12:
            return None
        along_first, along_second = dot(first, target), dot(second, target)
        a = (along_first - cosine * along_second) / determinant
        b = (along_second - cosine * along_first) / determinant
        error = math.dist([a * i + b * j for i, j in zip(first, second)], target)
        if error > 1e-6 * max(1.0, math.hypot(*target)):
            return None
        return a, b

    @classmethod
    def is_load_case(cls, group: ifcopenshell.entity_instance) -> bool:
        """Whether a load group is a load case: an IfcStructuralLoadCase, or a load group typed LOAD_CASE, as
        some programs, such as RFEM, write them"""
        return group.is_a("IfcStructuralLoadCase") or (
            group.is_a("IfcStructuralLoadGroup") and group.PredefinedType == "LOAD_CASE"
        )

    @classmethod
    def get_load_cases(
        cls, model: Union[ifcopenshell.entity_instance, None] = None
    ) -> list[ifcopenshell.entity_instance]:
        """The load groups loading an analysis model. Without a model, every load case.

        These are the groups the model is loaded by. Some programs, such as RFEM, leave LoadedBy empty: then they
        are the load cases that no model lists and whose loads are all on items of this model and of no other,
        and the load combinations that no model lists and whose load cases are all among them. A case that could
        belong to more than one model is left out rather than guessed."""
        ifc_file = tool.Ifc.get()
        cases = [g for g in ifc_file.by_type("IfcStructuralLoadGroup") if cls.is_load_case(g)]
        if model is None:
            return cases
        if loaded_by := ifcopenshell.util.structural.get_model_load_groups(model):
            return loaded_by
        models = {
            m: set(ifcopenshell.util.structural.get_model_items(m))
            for m in ifc_file.by_type("IfcStructuralAnalysisModel")
        }
        inferred = []
        for case in cases:
            if case.LoadGroupFor:
                continue
            activities = ifcopenshell.util.structural.get_group_activities(case)
            loaded = {ifcopenshell.util.structural.get_activity_item(a) for a in activities} - {None}
            if loaded and [m for m, items in models.items() if loaded <= items] == [model]:
                inferred.append(case)
        for combination in ifc_file.by_type("IfcStructuralLoadGroup"):
            if combination.PredefinedType != "LOAD_COMBINATION" or combination.LoadGroupFor:
                continue
            combined = ifcopenshell.util.structural.get_combination_factors(combination)
            if combined and all(c in inferred for c in combined):
                inferred.append(combination)
        return inferred

    @classmethod
    def get_model_rotation(cls, load: ifcopenshell.entity_instance) -> Union[np.ndarray, None]:
        """The rotation from the axes of the analysis model a load acts in to Blender's, where they differ. IFC gives
        global load components in the model's axes, set by its SharedPlacement; RFEM, for one, points Z down."""
        for activity in tool.Ifc.get().get_inverse(load):
            if not activity.is_a("IfcStructuralActivity") or activity.GlobalOrLocal == "LOCAL_COORDS":
                continue
            rotation = ifcopenshell.util.structural.get_global_axes(activity)
            return None if np.allclose(rotation, np.eye(3)) else rotation
        return None

    @classmethod
    def to_blender_axes(cls, load: ifcopenshell.entity_instance, attributes: dict[str, Any]) -> dict[str, Any]:
        """Load attributes with their X, Y and Z components turned from the axes of the load's model to Blender's"""
        return cls.turn_load_attributes(load, attributes, to_model=False)

    @classmethod
    def to_model_axes(cls, load: ifcopenshell.entity_instance, attributes: dict[str, Any]) -> dict[str, Any]:
        """Load attributes with their X, Y and Z components turned from Blender's axes to those of the load's model"""
        return cls.turn_load_attributes(load, attributes, to_model=True)

    @classmethod
    def turn_load_attributes(
        cls, load: ifcopenshell.entity_instance, attributes: dict[str, Any], to_model: bool
    ) -> dict[str, Any]:
        attributes = dict(attributes)
        if (rotation := cls.get_model_rotation(load)) is None:
            return attributes
        for prefix in ("Force", "Moment", "LinearForce", "LinearMoment", "PlanarForce"):
            keys = [f"{prefix}{axis}" for axis in "XYZ"]
            if any(k in attributes for k in keys):
                vector = np.array([attributes.get(k) or 0.0 for k in keys])
                vector = (rotation.T if to_model else rotation) @ vector
                # A zero the file gave stays one; one it left unset stays unset.
                given = [attributes.get(k) is not None for k in keys]
                attributes.update({k: float(v) if (v or g) else None for k, v, g in zip(keys, vector, given)})
        return attributes

    @classmethod
    def get_force(cls, load: ifcopenshell.entity_instance) -> tuple[float, float, float]:
        """A single force load's force, in Blender's axes"""
        attributes = cls.to_blender_axes(load, {a: getattr(load, a) for a in ("ForceX", "ForceY", "ForceZ")})
        return tuple(attributes[a] or 0.0 for a in ("ForceX", "ForceY", "ForceZ"))

    # The applied load each kind of structural item takes, and the loads it can take.
    APPLIED_LOADS = {
        "IfcStructuralPointConnection": (
            "IfcStructuralPointAction",
            ("IfcStructuralLoadTemperature", "IfcStructuralLoadSingleForce", "IfcStructuralLoadSingleDisplacement"),
        ),
        "IfcStructuralCurveMember": (
            "IfcStructuralLinearAction",
            ("IfcStructuralLoadTemperature", "IfcStructuralLoadLinearForce"),
        ),
        "IfcStructuralSurfaceMember": (
            "IfcStructuralPlanarAction",
            ("IfcStructuralLoadTemperature", "IfcStructuralLoadPlanarForce"),
        ),
    }

    @classmethod
    def get_load_targets(
        cls,
        objects: list[bpy.types.Object],
        load: Union[ifcopenshell.entity_instance, None],
        group: Union[ifcopenshell.entity_instance, None],
    ) -> list[ifcopenshell.entity_instance]:
        """The structural items of these objects a load would be applied to in a load group: those that can take it
        and don't already have it there"""
        if not load or not group:
            return []
        targets = []
        for obj in objects:
            if not (element := tool.Ifc.get_entity(obj)) or element.is_a() not in cls.APPLIED_LOADS:
                continue
            if not any(load.is_a(c) for c in cls.APPLIED_LOADS[element.is_a()][1]):
                continue
            if any(a.AppliedLoad == load for a in cls.get_group_activities(element, group)):
                continue
            targets.append(element)
        return targets

    @classmethod
    def follow_active_item_load(cls) -> None:
        """While a load group's applied loads are being edited, set its load picker to the first load the active
        structural item has there, so the picker shows the load at the item selected. Only Blender properties change.
        """
        props = cls.get_structural_props()
        if props.load_group_editing_type == "ACTIVITY" and props.active_load_group_id:
            group_id = props.active_load_group_id
        else:
            group_id = props.active_load_case_id
        obj = bpy.context.active_object
        if not group_id or not obj or not (element := tool.Ifc.get_entity(obj)):
            return
        if element.is_a() not in cls.APPLIED_LOADS:
            return
        try:
            group = tool.Ifc.get().by_id(group_id)
        except RuntimeError:
            return
        load = next((a.AppliedLoad for a in cls.get_group_activities(element, group) if a.AppliedLoad), None)
        if load:
            cls.set_load_picker(load)

    @classmethod
    def get_load_items(cls, load: ifcopenshell.entity_instance) -> list[ifcopenshell.entity_instance]:
        """The structural items a load is applied to, directly or as part of a load configuration"""
        ifc_file = load.file
        loads, items = [load], []
        while loads:
            current = loads.pop()
            for inverse in ifc_file.get_inverse(current):
                if inverse.is_a("IfcStructuralLoadConfiguration"):
                    loads.append(inverse)
                elif inverse.is_a("IfcStructuralActivity") and inverse.AppliedLoad == current:
                    for rel in inverse.AssignedToStructuralItem:
                        if (item := rel.RelatingElement) and item not in items:
                            items.append(item)
        return items

    @classmethod
    def select_load_items(cls, load: ifcopenshell.entity_instance) -> None:
        """Select the objects of the structural items a load is applied to, in place of the current selection.
        A load applied to none leaves the selection as it is."""
        context = bpy.context
        view_layer = context.view_layer
        objects = [
            obj
            for item in cls.get_load_items(load)
            if (obj := tool.Ifc.get_object(item)) and view_layer.objects.get(obj.name)
        ]
        if objects:
            tool.Blender.set_objects_selection(context, objects[0], objects)

    @classmethod
    def get_group_activities(
        cls, item: ifcopenshell.entity_instance, group: ifcopenshell.entity_instance
    ) -> list[ifcopenshell.entity_instance]:
        """The applied loads on a structural item in a load case or load group, directly or through a load group
        within it"""

        def is_in_group(activity: ifcopenshell.entity_instance) -> bool:
            for rel in activity.HasAssignments:
                if not rel.is_a("IfcRelAssignsToGroup") or not (assigned := rel.RelatingGroup):
                    continue
                if assigned == group or any(
                    r.is_a("IfcRelAssignsToGroup") and r.RelatingGroup == group for r in assigned.HasAssignments
                ):
                    return True
            return False

        activities = [r.RelatedStructuralActivity for r in item.AssignedStructuralActivity]
        return [a for a in activities if a and is_in_group(a)]

    @classmethod
    def get_structural_item_predefined_types(cls, ifc_class: str) -> list[str]:
        """The predefined types an item of this class can be added with, USERDEFINED left out."""
        declaration = tool.Ifc.schema().declaration_by_name(ifc_class).as_entity()
        assert declaration
        for attribute in declaration.all_attributes():
            if attribute.name() == "PredefinedType":
                return [t for t in ifcopenshell.util.attribute.get_enum_items(attribute) if t != "USERDEFINED"]
        return []

    @classmethod
    def get_structural_item_representation_template(cls, ifc_class: str) -> str:
        """The Add Element representation template for the topology of a structural item."""
        if ifc_class.startswith("IfcStructuralPoint"):
            return "VERTEX"
        elif ifc_class.startswith("IfcStructuralCurve"):
            return "EDGE"
        elif ifc_class.startswith("IfcStructuralSurface"):
            return "FACE"
        raise ValueError(f"{ifc_class} is not a point, curve or surface structural item")

    @classmethod
    def add_mesh_topology_representation(cls, obj: bpy.types.Object, ifc_class: str) -> ifcopenshell.entity_instance:
        """The mesh of an object as the topology of a structural item of a class, in Model/Reference/GRAPH_VIEW

        A point item takes a mesh of one vertex, a curve item one of a single edge, and a surface item one of planar
        polygons or of a closed loop of edges. Nothing is added to the file when the mesh does not fit the class.

        :param obj: An object whose mesh has its modifiers and scale applied, in its own coordinates.
        :param ifc_class: The structural item's class.
        :return: IfcTopologyRepresentation
        :raises ValueError: Saying why the mesh is not the topology of the class.
        """
        mesh = obj.data
        assert isinstance(mesh, bpy.types.Mesh)
        template = cls.get_structural_item_representation_template(ifc_class)
        ifc_file = tool.Ifc.get()
        verts = tool.Blender.get_verts_coordinates(mesh.vertices).astype("d")
        if (coordinate_offset := tool.Geometry.get_cartesian_point_offset(obj)) is not None:
            verts += coordinate_offset
        verts /= ifcopenshell.util.unit.calculate_unit_scale(ifc_file)
        edges = [e.vertices[:] for e in mesh.edges]
        faces = [p.vertices[:] for p in mesh.polygons]
        builder = ifcopenshell.util.shape_builder.ShapeBuilder(ifc_file)

        if template == "VERTEX":
            if len(verts) != 1:
                raise ValueError(f"needs a mesh of one vertex to be an {ifc_class}, not {len(verts)}")
            item = builder.vertex(verts[0])
        elif template == "EDGE":
            if len(edges) != 1 or len(verts) != 2:
                raise ValueError(f"needs a mesh of one edge to be an {ifc_class}")
            start, end = edges[0]
            item = builder.edge(start=verts[start], end=verts[end])
        else:
            if not faces:
                loop = cls.get_edge_loop(len(verts), edges)
                if loop is None:
                    raise ValueError(f"needs a mesh of faces or of one closed loop of edges to be an {ifc_class}")
                faces = [loop]
            elif tool.Geometry.mesh_has_loose_geometry(mesh):
                raise ValueError(f"has loose vertices or edges, which an {ifc_class} cannot have")
            try:
                outer, inners = builder.get_mesh_boundaries(verts, faces)
                item = builder.face_surface(verts[outer], [verts[i] for i in inners])
            except ValueError as e:
                raise ValueError(f"cannot be an {ifc_class}: {e}") from e

        cls.ensure_representation_contexts()
        context = ifcopenshell.util.representation.get_context(ifc_file, "Model", "Reference", "GRAPH_VIEW")
        return builder.get_representation(context, [item])

    @classmethod
    def get_edge_loop(cls, total_verts: int, edges: list[tuple[int, int]]) -> Union[list[int], None]:
        """The vertices of edges in order round the one closed loop they make, or None if they make no single loop

        :param total_verts: How many vertices there are; every one of them must be on the loop.
        :param edges: Pairs of vertex indices.
        """
        if total_verts < 3 or len(edges) != total_verts:
            return None
        neighbours: dict[int, list[int]] = {}
        for a, b in edges:
            neighbours.setdefault(a, []).append(b)
            neighbours.setdefault(b, []).append(a)
        if len(neighbours) != total_verts or any(len(n) != 2 for n in neighbours.values()):
            return None
        loop = [edges[0][0], edges[0][1]]
        while len(loop) < total_verts:
            a, b = neighbours[loop[-1]]
            following = b if a == loop[-2] else a
            if following == loop[0]:
                return None  # A smaller loop: the edges make more than one.
            loop.append(following)
        return loop

    @classmethod
    def get_member_connections_to_add(
        cls, elements: list[ifcopenshell.entity_instance]
    ) -> list[tuple[ifcopenshell.entity_instance, ifcopenshell.entity_instance]]:
        """The (member, connection) pairs to connect among the elements, leaving out those already connected.

        Either one member is connected to every connection, or one connection to every member: with
        several of both it cannot be told which member meets which connection.

        :raises ValueError: if the elements are not members and connections, one of them alone.
        """
        members = [e for e in elements if e.is_a("IfcStructuralMember")]
        connections = [e for e in elements if e.is_a("IfcStructuralConnection")]
        if not members or not connections:
            raise ValueError("Select structural members and the connection that joins them.")
        if len(members) > 1 and len(connections) > 1:
            raise ValueError("Select one connection with its members, or one member with its connections.")
        pairs = []
        for member in members:
            connected = ifcopenshell.util.structural.get_member_connections(member)
            pairs.extend((member, c) for c in connections if c not in connected)
        return pairs

    @classmethod
    def get_structural_items(cls, elements: list[ifcopenshell.entity_instance]) -> list[ifcopenshell.entity_instance]:
        """The structural items among the elements."""
        return [e for e in elements if e.is_a("IfcStructuralItem")]

    @classmethod
    def is_in_structural_analysis_model(
        cls, element: ifcopenshell.entity_instance, model: ifcopenshell.entity_instance
    ) -> bool:
        """Whether the element is assigned to the structural analysis model."""
        return model in ifcopenshell.util.structural.get_analysis_models(element)

    @classmethod
    def get_torque_scale(cls) -> float:
        """What a moment given in the project's torque unit is in its force unit times its length unit, as the
        calculator sums moments: 1 if no torque unit is declared, as load drawings then take it to be"""
        ifc_file = tool.Ifc.get()
        if not ifc_file.by_type("IfcProject") or not ifcopenshell.util.unit.get_project_unit(ifc_file, "TORQUEUNIT"):
            return 1.0
        scale = ifcopenshell.util.unit.calculate_unit_scale
        return scale(ifc_file, "TORQUEUNIT") / (scale(ifc_file, "FORCEUNIT") * scale(ifc_file))

    @classmethod
    def get_applied_moment(cls, load: ifcopenshell.entity_instance) -> float:
        """A single force load's moment in the X-Z plane, applied as a load, as a couple is: counter-clockwise
        positive as the plane is seen from -Y, as statics texts take it, which is IFC's MomentY turned the other
        way, in the project's force unit times its length unit"""
        if not load or not load.is_a("IfcStructuralLoadSingleForce"):
            return 0.0
        attributes = cls.to_blender_axes(load, {a: getattr(load, a) for a in ("MomentX", "MomentY", "MomentZ")})
        if not (moment_y := attributes["MomentY"]):
            return 0.0
        return -moment_y * cls.get_torque_scale()

    @classmethod
    def get_also_shown_ids(cls) -> list[int]:
        """The ids of the load cases shown with the active one, their loads only, in the order they were shown"""
        props = cls.get_structural_props()
        ids = []
        for part in props.also_shown_load_groups.split(","):
            if part.strip().isdigit() and (i := int(part)) not in ids and str(i) != props.load_group_to_show:
                ids.append(i)
        return ids

    @classmethod
    def get_also_shown_load_groups(cls) -> list[ifcopenshell.entity_instance]:
        """The load cases shown with the active one, leaving out any since removed"""
        groups = []
        for i in cls.get_also_shown_ids():
            try:
                group = tool.Ifc.get().by_id(i)
            except RuntimeError:
                continue
            if group.is_a("IfcStructuralLoadGroup"):
                groups.append(group)
        return groups

    @classmethod
    def set_also_shown_ids(cls, ids: list[int]) -> None:
        cls.get_structural_props().also_shown_load_groups = ",".join(str(i) for i in ids)

    @classmethod
    def get_equivalent_at(
        cls, case: ifcopenshell.entity_instance, point: ifcopenshell.entity_instance
    ) -> tuple[np.ndarray, float]:
        """A load case's point loads moved to a point: their resultant force, in Blender's axes, and the couple
        that moving them there adds to the moments applied with them, their sum of moments about it, counter-
        clockwise positive, in force times length, as a force is resolved into a force and a couple"""
        force = np.zeros(3)
        for item in cls.get_point_items(case):
            for activity in cls.get_chain_activities(item, case):
                if (load := activity.AppliedLoad) and load.is_a("IfcStructuralLoadSingleForce"):
                    force += np.array(cls.get_force(load))
        return force, cls.get_moment_about(case, point) or 0.0

    @classmethod
    def get_resultant_offset(
        cls, case: ifcopenshell.entity_instance, point: ifcopenshell.entity_instance
    ) -> Union[np.ndarray, None]:
        """Where a load case's point loads act as one force, with no couple, from a point, in Blender's length, or
        None if they add to no force: see get_resultant_placement"""
        return cls.get_resultant_placement(case, point)[0]

    @classmethod
    def get_resultant_placement(
        cls, case: ifcopenshell.entity_instance, point: ifcopenshell.entity_instance
    ) -> tuple[Union[np.ndarray, None], bool]:
        """Where a load case's point loads act as one force, with no couple, on their resultant's line of action:
        where it crosses the line through their points, if they lie on one, as along a footing or a beam, and else
        at its nearest to a point. As the offset from that point in the X-Z plane, in Blender's length, or None if
        they add to no force, and whether it is on the line through their points."""
        force, moment = cls.get_equivalent_at(case, point)
        square = force[0] ** 2 + force[2] ** 2
        if square < 1e-18:
            return None, False  # A couple, or nothing: no single force is equivalent.
        # Its moment about the point, Δx Rz - Δz Rx, is theirs, M, along the line square to R through the point.
        length_scale = ifcopenshell.util.unit.calculate_unit_scale(tool.Ifc.get())
        nearest = moment * length_scale * np.array((force[2], 0.0, -force[0])) / square
        has_point = lambda obj: obj and obj.type == "MESH" and obj.data.vertices
        if not has_point(origin_obj := tool.Ifc.get_object(point)):
            return nearest, False
        origin = np.array(origin_obj.matrix_world @ origin_obj.data.vertices[0].co, dtype=float)
        locations = []
        for item in cls.get_point_items(case):
            if has_point(obj := tool.Ifc.get_object(item)) and any(
                (load := a.AppliedLoad) and load.is_a("IfcStructuralLoadSingleForce")
                for a in cls.get_chain_activities(item, case)
            ):
                locations.append(np.array(obj.matrix_world @ obj.data.vertices[0].co, dtype=float)[[0, 2]])
        if len(locations) < 2:
            return nearest, False
        first = locations[0]
        far = max(locations, key=lambda p: np.linalg.norm(p - first))
        span = np.linalg.norm(far - first)
        if span < 1e-9:
            return nearest, False
        along = (far - first) / span
        across = np.array((-along[1], along[0]))
        if any(abs(np.dot(p - first, across)) > 1e-6 * span for p in locations):
            return nearest, False  # Not on one line.
        direction = np.array((force[0], force[2])) / math.sqrt(square)
        crossing = along[0] * direction[1] - along[1] * direction[0]
        if abs(crossing) < 1e-9:
            return nearest, False  # Along R's own direction: its line of action does not cross theirs.
        # Where origin + nearest + s R crosses first + t along.
        start = origin[[0, 2]] + nearest[[0, 2]]
        s = ((first[0] - start[0]) * along[1] - (first[1] - start[1]) * along[0]) / (
            direction[0] * along[1] - direction[1] * along[0]
        )
        at = start + s * direction
        return np.array((at[0] - origin[0], 0.0, at[1] - origin[2])), True

    @classmethod
    def get_resultant_moves(
        cls, case: ifcopenshell.entity_instance
    ) -> list[tuple[ifcopenshell.entity_instance, ifcopenshell.entity_instance]]:
        """The loads moved from a load case to their resultant's line of action, each as its applied load and the
        point its offset was found from"""
        ifc_file = tool.Ifc.get()
        moves = []
        for group in ifc_file.by_type("IfcStructuralLoadGroup"):
            for entry in cls.get_moved_loads(group):
                if entry["From"] != case.GlobalId or not entry.get("Nearest"):
                    continue
                try:
                    moves.append((ifc_file.by_guid(entry["Activity"]), ifc_file.by_guid(entry["Nearest"])))
                except RuntimeError:
                    continue
        return moves

    @classmethod
    def get_moved_loads(cls, case: ifcopenshell.entity_instance) -> list[dict[str, str]]:
        """The loads moved into a load case from others, kept in step with them: each as its applied load's and
        its source load case's GlobalIds, Activity and From"""
        value = ifcopenshell.util.element.get_pset(case, "BBIM_Structural", "MovedLoads")
        try:
            entries = json.loads(value) if value else []
        except ValueError:
            return []
        return [e for e in entries if isinstance(e, dict) and e.get("Activity") and e.get("From")]

    @classmethod
    def set_moved_loads(cls, case: ifcopenshell.entity_instance, entries: list[dict[str, str]]) -> None:
        cls.edit_bbim_structural(case, {"MovedLoads": json.dumps(entries) if entries else None})

    @classmethod
    def get_load_marks(cls) -> dict[int, tuple[Union[str, None], Union[str, None]]]:
        """How each point load is told apart from loads applied at their own points, by its applied load's id: the
        name of the load case it was moved from, if it is a moved load, an equivalent of loads elsewhere; and a tag,
        ①, ② and on, shared by every use of a load definition that acts at more than one point, the same load
        there. The same load at the same point in several load cases, as one per moment centre, is not tagged."""
        ifc_file = tool.Ifc.get()
        moved = {}
        for group in ifc_file.by_type("IfcStructuralLoadGroup"):
            for entry in cls.get_moved_loads(group):
                try:
                    moved[ifc_file.by_guid(entry["Activity"]).id()] = ifc_file.by_guid(entry["From"]).Name or "Unnamed"
                except RuntimeError:
                    continue
        tags, marks = {}, {}
        for load in sorted(ifc_file.by_type("IfcStructuralLoadSingleForce"), key=lambda load: load.id()):
            users = [i for i in ifc_file.get_inverse(load) if i.is_a("IfcStructuralActivity")]
            items = {c[0].RelatingElement.id() for u in users if (c := u.AssignedToStructuralItem)}
            if len(items) > 1:
                n = len(tags) + 1
                tags[load.id()] = chr(0x245F + n) if n <= 20 else f"#{n}"  # ① to ⑳.
            for user in users:
                marks[user.id()] = (moved.get(user.id()), tags.get(load.id()))
        return marks

    @classmethod
    def get_moved_from(cls, activity: ifcopenshell.entity_instance) -> Union[ifcopenshell.entity_instance, None]:
        """The load case an applied load was moved from, if it is one kept in step with it"""
        for case in tool.Ifc.get().by_type("IfcStructuralLoadGroup"):
            for entry in cls.get_moved_loads(case):
                if entry["Activity"] == activity.GlobalId:
                    try:
                        return tool.Ifc.get().by_guid(entry["From"])
                    except RuntimeError:
                        return None
        return None

    @classmethod
    def move_loads_to_point(
        cls,
        source: ifcopenshell.entity_instance,
        point: ifcopenshell.entity_instance,
        target: ifcopenshell.entity_instance,
        nearest: Union[ifcopenshell.entity_instance, None] = None,
    ) -> ifcopenshell.entity_instance:
        """Add to a load case the equivalent at a point of another's point loads, a force and a couple, as one
        applied load kept in step with them, and return it. nearest: the point it was placed on their resultant's
        line of action from, if it was, where the couple is zero"""
        ifc_file = tool.Ifc.get()
        load = ifcopenshell.api.structural.add_structural_load(
            ifc_file,
            name=f"{source.Name or 'Unnamed'} at {point.Name or 'Unnamed'}",
            ifc_class="IfcStructuralLoadSingleForce",
        )
        activity = ifcopenshell.api.structural.add_structural_activity(
            ifc_file, ifc_class="IfcStructuralPointAction", applied_load=load, structural_member=point
        )
        ifcopenshell.api.group.assign_group(ifc_file, products=[activity], group=target)
        entry = {"Activity": activity.GlobalId, "From": source.GlobalId}
        if nearest:
            entry["Nearest"] = nearest.GlobalId
        cls.set_moved_loads(target, cls.get_moved_loads(target) + [entry])
        cls.write_moved_load(activity, source)
        return activity

    @classmethod
    def write_moved_load(
        cls, activity: ifcopenshell.entity_instance, source: ifcopenshell.entity_instance, dry_run: bool = False
    ) -> bool:
        """Write a moved load's force and couple from its source load case's loads, if they changed, returning
        whether they did, or with dry_run only whether they would"""
        connects = activity.AssignedToStructuralItem
        if not connects or not (load := activity.AppliedLoad) or not load.is_a("IfcStructuralLoadSingleForce"):
            return False
        force, moment = cls.get_equivalent_at(source, connects[0].RelatingElement)
        attributes = {a: float(v) or None for a, v in zip(("ForceX", "ForceY", "ForceZ"), force)}
        attributes |= {"MomentX": None, "MomentY": -moment / cls.get_torque_scale() or None, "MomentZ": None}
        attributes = cls.to_model_axes(load, attributes)
        current = [getattr(load, a) or 0.0 for a in attributes]
        if np.allclose(current, [v or 0.0 for v in attributes.values()]):
            return False
        if dry_run:
            return True
        ifcopenshell.api.structural.edit_structural_load(tool.Ifc.get(), structural_load=load, attributes=attributes)
        return True

    @classmethod
    def refresh_moved_loads(cls) -> None:
        """Keep every moved load in step with the loads it was moved from: run at the end of each IFC operator, as
        anything may have changed them. Moved loads whose applied load has gone are forgotten; one whose source has
        gone keeps its last values"""
        ifc_file = tool.Ifc.get()
        if not ifc_file or not hasattr(ifc_file, "schema") or ifc_file.schema == "IFC2X3":
            return
        cases = [
            (case, entries)
            for case in ifc_file.by_type("IfcStructuralLoadGroup")
            if (entries := cls.get_moved_loads(case))
        ]
        # Loads moved from loads moved from others settle in as many passes as the chain is long.
        for _ in range(5):
            changed = False
            for case, entries in cases:
                kept = []
                for entry in entries:
                    try:
                        activity = ifc_file.by_guid(entry["Activity"])
                    except RuntimeError:
                        continue
                    kept.append(entry)
                    try:
                        source = ifc_file.by_guid(entry["From"])
                    except RuntimeError:
                        continue
                    if nearest := entry.get("Nearest"):
                        changed |= cls.place_on_resultant(activity, source, nearest)
                    changed |= cls.write_moved_load(activity, source)
                if len(kept) != len(entries):
                    cls.set_moved_loads(case, kept)
                    entries[:] = kept
            if not changed:
                break
        cls.remove_orphaned_moved_loads(ifc_file, cases)

    @classmethod
    def are_moved_loads_stale(cls) -> bool:
        """Whether any moved load is out of step with the loads it was moved from, or off its resultant's line of
        action if it was moved there, as after a move that ran no IFC operator to refresh them"""
        ifc_file = tool.Ifc.get()
        if not ifc_file or not hasattr(ifc_file, "schema") or ifc_file.schema == "IFC2X3":
            return False
        for case in ifc_file.by_type("IfcStructuralLoadGroup"):
            for entry in cls.get_moved_loads(case):
                try:
                    activity, source = ifc_file.by_guid(entry["Activity"]), ifc_file.by_guid(entry["From"])
                except RuntimeError:
                    continue
                if (nearest := entry.get("Nearest")) and cls.place_on_resultant(activity, source, nearest, True):
                    return True
                if cls.write_moved_load(activity, source, dry_run=True):
                    return True
        return False

    @classmethod
    def place_on_resultant(
        cls,
        activity: ifcopenshell.entity_instance,
        source: ifcopenshell.entity_instance,
        nearest: str,
        dry_run: bool = False,
    ) -> bool:
        """Move the point of a load moved to its source's resultant back onto the resultant's line of action, at its
        nearest to the point it was found from, where the couple is zero, if the loads or the points have moved it
        off, returning whether it moved, or with dry_run only whether it would. Left where it is if that point has
        gone, or the loads add to no force."""
        import bonsai.core.geometry

        ifc_file = tool.Ifc.get()
        try:
            origin = ifc_file.by_guid(nearest)
        except RuntimeError:
            return False
        if not activity.AssignedToStructuralItem or (offset := cls.get_resultant_offset(source, origin)) is None:
            return False
        point = activity.AssignedToStructuralItem[0].RelatingElement
        has_point = lambda obj: obj and obj.type == "MESH" and obj.data.vertices
        if not has_point(obj := tool.Ifc.get_object(point)) or not has_point(origin_obj := tool.Ifc.get_object(origin)):
            return False
        at = obj.matrix_world @ obj.data.vertices[0].co
        target = origin_obj.matrix_world @ origin_obj.data.vertices[0].co + Vector(offset)
        if (target - at).length < 1e-9:
            return False
        if dry_run:
            return True
        obj.matrix_world.translation += target - at
        bpy.context.view_layer.update()
        bonsai.core.geometry.edit_object_placement(tool.Ifc, tool.Geometry, tool.Surveyor, obj=obj)
        return True

    # The load definitions of moved loads at the last refresh, by id, with their names, and the file they are in.
    moved_load_definitions: tuple[Union[ifcopenshell.file, None], dict[int, str]] = (None, {})

    @classmethod
    def remove_orphaned_moved_loads(
        cls, ifc_file: ifcopenshell.file, cases: list[tuple[ifcopenshell.entity_instance, list[dict[str, str]]]]
    ) -> None:
        """Remove the load definitions Move Loads to Point made whose moved load has gone since the last refresh,
        with its load case or by itself, unless something else now applies them. A load case removed takes its
        record of moved loads with it, so they are remembered from one refresh to the next"""
        current = {}
        for _, entries in cases:
            for entry in entries:
                try:
                    load = ifc_file.by_guid(entry["Activity"]).AppliedLoad
                except RuntimeError:
                    continue
                if load:
                    current[load.id()] = load.Name
        previous_file, previous = cls.moved_load_definitions
        cls.moved_load_definitions = (ifc_file, current)
        if previous_file is not ifc_file:
            return
        removed = set()
        for load_id, name in previous.items():
            if load_id in current:
                continue
            try:
                load = ifc_file.by_id(load_id)
            except RuntimeError:
                continue
            # The same id, class and name: not another entity made since with an id freed by an undo.
            if load.is_a("IfcStructuralLoad") and load.Name == name and not ifc_file.get_total_inverses(load):
                ifcopenshell.api.structural.remove_structural_load(ifc_file, structural_load=load)
                removed.add(load_id)
        if removed:
            loads = cls.get_structural_props().structural_loads
            for i in reversed(range(len(loads))):
                if loads[i].ifc_definition_id in removed:
                    loads.remove(i)

    @classmethod
    def get_case_applied_moments(
        cls, case: ifcopenshell.entity_instance
    ) -> list[tuple[ifcopenshell.entity_instance, float]]:
        """A load case's moments applied as loads at its points, as their applied loads and moments, in the order
        moments number them, leaving out those of none"""
        moments = []
        for item in cls.get_point_items(case):
            for activity in cls.get_chain_activities(item, case):
                if moment := cls.get_applied_moment(activity.AppliedLoad):
                    moments.append((activity, moment))
        return moments

    @classmethod
    def get_simple_slope(cls, x: float, z: float, max_denominator: int = 24) -> tuple[float, float]:
        """Get a rise and run along the in-plane components x and z, as small whole numbers if they make one.

        For example, components of -160 and -120 give a rise of -3 and a run of -4.
        No force gives a rise and run of 1 and 1.
        """
        if not x and not z:
            return 1.0, 1.0
        if not x or not z:
            return (math.copysign(1.0, z) if z else 0.0), (math.copysign(1.0, x) if x else 0.0)
        exact = abs(z) / abs(x)
        ratio = fractions.Fraction(exact).limit_denominator(max_denominator)
        if ratio and math.isclose(float(ratio), exact, rel_tol=1e-6):
            return math.copysign(ratio.numerator, z), math.copysign(ratio.denominator, x)
        length = math.hypot(x, z)
        return z / length, x / length

    # The applied load each kind of structural item takes, and the loads it can take.
    APPLIED_LOADS = {
        "IfcStructuralPointConnection": (
            "IfcStructuralPointAction",
            ("IfcStructuralLoadTemperature", "IfcStructuralLoadSingleForce", "IfcStructuralLoadSingleDisplacement"),
        ),
        "IfcStructuralCurveMember": (
            "IfcStructuralLinearAction",
            ("IfcStructuralLoadTemperature", "IfcStructuralLoadLinearForce"),
        ),
        "IfcStructuralSurfaceMember": (
            "IfcStructuralPlanarAction",
            ("IfcStructuralLoadTemperature", "IfcStructuralLoadPlanarForce"),
        ),
    }

    @classmethod
    def set_load_picker(cls, load: ifcopenshell.entity_instance) -> bool:
        """Set the load picker to the load, returning whether it could be: it lists loads of the classes the
        selected items take. Only Blender properties change."""
        props = cls.get_structural_props()
        try:
            if props.applicable_structural_load_types != load.is_a():
                props.applicable_structural_load_types = load.is_a()
            props.applicable_structural_loads = str(load.id())
        except TypeError:
            return False  # Not offered for the current selection.
        return True

    @classmethod
    def get_load_load_cases(cls, load: ifcopenshell.entity_instance) -> list[ifcopenshell.entity_instance]:
        """The load cases a load is applied in, by the outermost load group holding each of its applied loads"""

        def get_parent(group: ifcopenshell.entity_instance) -> Union[ifcopenshell.entity_instance, None]:
            for rel in group.HasAssignments:
                if rel.is_a("IfcRelAssignsToGroup") and (parent := rel.RelatingGroup):
                    if parent.is_a("IfcStructuralLoadGroup") and parent.PredefinedType != "LOAD_COMBINATION":
                        return parent

        ifc_file = load.file
        loads, cases = [load], []
        while loads:
            current = loads.pop()
            for inverse in ifc_file.get_inverse(current):
                if inverse.is_a("IfcStructuralLoadConfiguration"):
                    loads.append(inverse)
                    continue
                if not inverse.is_a("IfcStructuralActivity") or inverse.AppliedLoad != current:
                    continue
                for rel in inverse.HasAssignments:
                    if not rel.is_a("IfcRelAssignsToGroup") or not (group := rel.RelatingGroup):
                        continue
                    if not group.is_a("IfcStructuralLoadGroup"):
                        continue
                    seen = [group]
                    while (parent := get_parent(group)) and parent not in seen:
                        seen.append(parent)
                        group = parent
                    if group not in cases:
                        cases.append(group)
        return sorted(cases, key=lambda c: c.id())

    @classmethod
    def get_solo_load(cls) -> Union[ifcopenshell.entity_instance, None]:
        """The load definition soloed, drawn on its own wherever it is applied, if one is and it still exists"""
        props = cls.get_structural_props()
        if not props.solo_structural_load or not (ifc_file := tool.Ifc.get()):
            return None
        try:
            return ifc_file.by_id(props.solo_structural_load)
        except RuntimeError:
            return None

    @classmethod
    def set_solo_load(cls, load: Union[ifcopenshell.entity_instance, None]) -> None:
        """Solo a load definition, setting the load cases shown aside, or end the solo with None, bringing back
        Show Loads as it was before"""
        props = cls.get_structural_props()
        if load is None:
            if not props.solo_structural_load:
                return
            was_showing = props.solo_was_showing
            props.solo_structural_load = 0
            props.show_loads = was_showing
            return
        if not props.solo_structural_load:
            props.solo_was_showing = props.show_loads
        props.solo_structural_load = load.id()
        props.show_loads = True

    @classmethod
    def get_copied_activities(
        cls, load_case: ifcopenshell.entity_instance, copy: ifcopenshell.entity_instance
    ) -> dict[ifcopenshell.entity_instance, ifcopenshell.entity_instance]:
        """The applied loads of a copied load case, by the original's each was copied from: on the same item with
        the same load, in the same order"""

        def get_activities(group: ifcopenshell.entity_instance) -> list[ifcopenshell.entity_instance]:
            members = [o for rel in group.IsGroupedBy for o in rel.RelatedObjects]
            nested = [a for g in members if g.is_a("IfcStructuralLoadGroup") for a in get_activities(g)]
            return [o for o in members if o.is_a("IfcStructuralActivity")] + nested

        def key(activity: ifcopenshell.entity_instance) -> tuple:
            items = [r.RelatingElement for r in activity.AssignedToStructuralItem]
            return (items[0] if items else None, activity.AppliedLoad)

        copies: dict[tuple, list[ifcopenshell.entity_instance]] = {}
        for activity in get_activities(copy):
            copies.setdefault(key(activity), []).append(activity)
        return {a: copies[key(a)].pop(0) for a in get_activities(load_case) if copies.get(key(a))}

    @classmethod
    def copy_calculator_state(cls, load_case: ifcopenshell.entity_instance, copy: ifcopenshell.entity_instance) -> None:
        """Carry the calculator's state kept outside a duplicated load case over to its copy: resultants locked and
        their eighths, kept on items by load case, and magnitude links between its applied loads, which link the
        copy's to each other rather than to the original's"""
        for item in tool.Ifc.get().by_type("IfcStructuralItem"):
            if resultant := cls.get_resultant(item, load_case):
                cls.set_resultant(
                    item, copy, resultant["MagnitudeLocked"], resultant["DirectionLocked"], resultant["Force"]
                )
            if eighth := cls.get_resultant_eighth(item, load_case):
                cls.set_resultant_eighth(item, copy, eighth)
        copied = cls.get_copied_activities(load_case, copy)
        by_guid = {original.GlobalId: new for original, new in copied.items()}
        for original, new in copied.items():
            if (link := cls.get_magnitude_link(original)) and link in by_guid:
                cls.set_magnitude_link(new, by_guid[link], cls.get_magnitude_ratio(original))

    @classmethod
    def get_items_in_no_model(cls) -> list[ifcopenshell.entity_instance]:
        """The structural items that no structural analysis model groups, so no analysis includes"""
        items = tool.Ifc.get().by_type("IfcStructuralItem")
        return [i for i in items if not ifcopenshell.util.structural.get_analysis_models(i)]

    @classmethod
    def get_current_structural_analysis_model(cls) -> Union[ifcopenshell.entity_instance, None]:
        """Get the model that new structural items and load cases are assigned to.

        Falls back to the only model in the project when none has been chosen.
        """
        ifc_file = tool.Ifc.get()
        if model_id := cls.get_structural_props().current_structural_analysis_model_id:
            try:
                model = ifc_file.by_id(model_id)
                if model.is_a("IfcStructuralAnalysisModel"):
                    return model
            except RuntimeError:
                pass
        models = ifc_file.by_type("IfcStructuralAnalysisModel")
        return models[0] if len(models) == 1 else None

    @classmethod
    def set_current_structural_analysis_model(cls, model: ifcopenshell.entity_instance) -> None:
        cls.get_structural_props().current_structural_analysis_model_id = model.id()

    @classmethod
    def assign_to_current_structural_analysis_model(cls, element: ifcopenshell.entity_instance) -> None:
        if not (model := cls.get_current_structural_analysis_model()):
            return
        if element.is_a("IfcStructuralLoadGroup"):
            ifcopenshell.api.structural.assign_structural_load_group(
                tool.Ifc.get(), load_groups=[element], structural_analysis_model=model
            )
        elif element.is_a("IfcStructuralItem"):
            ifcopenshell.api.structural.assign_structural_analysis_model(
                tool.Ifc.get(), products=[element], structural_analysis_model=model
            )

    @classmethod
    def get_ifc_structural_analysis_model_attributes(cls, model: Union[int, None]) -> Union[dict[str, Any], None]:
        if model:
            ifc_model = tool.Ifc.get().by_id(model)
            data = ifc_model.get_info()

            del data["OwnerHistory"]

            loaded_by = []
            for load_group in ifc_model.LoadedBy or []:
                loaded_by.append(load_group.id())
            data["LoadedBy"] = loaded_by

            has_results = []
            for result_group in ifc_model.HasResults or []:
                has_results.append(result_group.id())
            data["HasResults"] = has_results

            data["OrientationOf2DPlane"] = (
                ifc_model.OrientationOf2DPlane.id() if ifc_model.OrientationOf2DPlane else None
            )
            data["SharedPlacement"] = ifc_model.SharedPlacement.id() if ifc_model.SharedPlacement else None
            return data

    @classmethod
    def get_ifc_structural_analysis_models(cls) -> dict[int, dict[str, Union[str, None]]]:
        models = {}
        for model in tool.Ifc.get().by_type("IfcStructuralAnalysisModel"):
            models[model.id()] = {"Name": model.Name}
        return models

    @classmethod
    def get_product_or_active_object(cls, product: str) -> Union[bpy.types.Object, None]:
        product = bpy.data.objects.get(product) if product else bpy.context.active_object
        try:
            props = tool.Blender.get_object_bim_props(product)
            if props.ifc_definition_id:
                return product
            else:
                return None
        except:
            return None

    @classmethod
    def get_structural_analysis_model_attributes(cls) -> dict[str, Any]:
        props = cls.get_structural_props()
        attributes = bonsai.bim.helper.export_attributes(props.structural_analysis_model_attributes)
        return attributes

    @classmethod
    def load_structural_analysis_model_attributes(cls, data: dict[str, Any]) -> None:
        props = cls.get_structural_props()
        props.structural_analysis_model_attributes.clear()
        schema = tool.Ifc.schema()
        assert (entity := schema.declaration_by_name("IfcStructuralAnalysisModel").as_entity())
        for attribute in entity.all_attributes():
            data_type = str(attribute.type_of_attribute)
            if "<entity" in data_type:
                continue
            new = props.structural_analysis_model_attributes.add()
            new.name = attribute.name()
            new.is_null = data[attribute.name()] is None
            new.is_optional = attribute.optional()
            if attribute.name() == "PredefinedType":
                new.enum_items = json.dumps(ifcopenshell.util.attribute.get_enum_items(attribute))
                new.data_type = "enum"
                if data[attribute.name()]:
                    new.enum_value = data[attribute.name()]
            else:
                new.string_value = "" if new.is_null else data[attribute.name()]
                new.data_type = "string"

    @classmethod
    def load_structural_analysis_models(cls) -> None:
        models = tool.Structural.get_ifc_structural_analysis_models()
        props = cls.get_structural_props()
        props.structural_analysis_models.clear()
        for ifc_definition_id, model in models.items():
            new = props.structural_analysis_models.add()
            new.ifc_definition_id = ifc_definition_id
            new.name = model["Name"] or "Unnamed"

    @classmethod
    def get_vertex_representation(
        cls, product: ifcopenshell.entity_instance
    ) -> Union[ifcopenshell.entity_instance, None]:
        """
        :param product: IfcStructuralPointConnection
        :return: IfcTopologyRepresentation if it's valid.
        """
        vertex_representation, undefined_representation = None, None
        # At least 1 representation is mandatory in IFC for IfcStructuralPointConnection.
        for rep in product.Representation.Representations:
            rep: ifcopenshell.entity_instance
            rep_type: str = rep.RepresentationType
            if rep_type == "Vertex":
                vertex_representation = rep
                break
            # It's possible to have 'Undefined' or some other non-predefined type.
            elif rep_type not in ("Edge", "Path", "Face", "Shell"):
                undefined_representation = rep

        if not vertex_representation and not undefined_representation:
            return

        # All other checks in this case are covered by IFC validation.
        if vertex_representation:
            items = vertex_representation.Items
            if len(items) != 1:
                return None
            return vertex_representation

        if undefined_representation is None:
            return

        items = undefined_representation.Items
        if len(items) != 1 or not all(item.is_a("IfcVertex") for item in items):
            return None

        return undefined_representation

    @classmethod
    def import_boundary_condition_attributes(
        cls,
        boundary_condition: ifcopenshell.entity_instance,
        props: Union[BIMStructuralProperties, BIMObjectStructuralProperties],
    ) -> None:
        props_attrs = props.boundary_condition_attributes
        props_attrs.clear()
        schema = tool.Ifc.schema()
        # Don't use `import_attributes`,
        # because we need to support 2 types of values for the same props.
        ifc_class = boundary_condition.is_a()
        entity = schema.declaration_by_name(ifc_class).as_entity()
        assert entity
        for attribute in entity.all_attributes():
            attribute_name = attribute.name()
            value = getattr(boundary_condition, attribute_name)
            new = props_attrs.add()
            new.name = attribute_name
            new.ifc_class = ifc_class
            new.is_null = value is None
            new.is_optional = attribute.optional()

            # Select attribute values are typically wrapped.
            if isinstance(value, ifcopenshell.entity_instance):
                value = value.wrappedValue

            if attribute_name == "Name":
                new.string_value = "" if new.is_null else value
                new.data_type = "string"
            else:
                enum_items = [s.name() for s in ifcopenshell.util.attribute.get_select_items(attribute)]
                new.enum_items = json.dumps(enum_items)
                if isinstance(value, bool):
                    new.bool_value = False if new.is_null else value
                    new.data_type = "boolean"
                    new.enum_value = "IfcBoolean"
                elif value is None and "IfcBoolean" in enum_items:
                    new.bool_value = False
                    new.data_type = "boolean"
                    new.enum_value = "IfcBoolean"
                else:
                    new.float_value = 0 if new.is_null else value
                    new.data_type = "float"
                    new.enum_value = next((i for i in enum_items if i != "IfcBoolean"), enum_items[0])

    @classmethod
    def export_and_apply_boundary_condition_attributes(
        cls,
        boundary_condition: ifcopenshell.entity_instance,
        props: Union[BIMStructuralProperties, BIMObjectStructuralProperties],
    ) -> None:
        attributes: dict[str, AttributeDict] = {}
        for attribute in props.boundary_condition_attributes:
            if attribute.is_null:
                attributes[attribute.name] = {"value": None, "type": "null"}
            elif attribute.data_type == "string":
                attributes[attribute.name] = {"value": attribute.string_value, "type": "string"}
            elif attribute.enum_value == "IfcBoolean":
                attributes[attribute.name] = {"value": attribute.bool_value, "type": attribute.enum_value}
            else:
                attributes[attribute.name] = {"value": attribute.float_value, "type": attribute.enum_value}

        ifc_file = tool.Ifc.get()
        ifcopenshell.api.structural.edit_structural_boundary_condition(
            ifc_file, condition=boundary_condition, attributes=attributes
        )
