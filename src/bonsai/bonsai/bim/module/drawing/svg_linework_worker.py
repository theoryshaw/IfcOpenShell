# Bonsai - OpenBIM Blender Add-on
# Copyright (C) 2026
# SPDX-License-Identifier: GPL-3.0-or-later
# This file was generated with the assistance of an AI coding tool.

"""Run by LineworkWorker in a hidden Blender. Everything it writes goes into the worker's own folder.

Creating a drawing edits the IFC, such as when moved objects are updated. Those edits are always rolled
back, so that this copy of the model only ever has the user's own edits, with the same ids.
"""

import bpy

if __name__ == "__main__":
    # Before anything else: this Blender shares the user's preferences, and must never save them.
    bpy.context.preferences.use_preferences_save = False

import contextlib
import multiprocessing
import os
import pickle
import shutil
import sys
import traceback
from collections.abc import Generator, Iterable
from pathlib import Path
from typing import Any

import ifcopenshell
import ifcopenshell.geom
import ifcopenshell.util.element
import ifcopenshell.util.selector
import numpy as np
from mathutils import Matrix

MAX_AFFECTED = 500
MAX_VISITED = 50000


class Mismatch(Exception):
    """This copy of the model isn't the same as the user's."""


class Reload(Exception):
    """Loading the model again is safer, or faster, than updating it."""


def replay(file: ifcopenshell.file, job: dict[str, Any]) -> None:
    from bonsai.bim.module.drawing.svg_linework import get_fingerprint

    Transaction = sys.modules["ifcopenshell.file"].Transaction
    try:
        for action, operations in job["journal"]:
            transaction = Transaction(file)
            transaction.operations = operations
            getattr(transaction, action)()
    except Exception as error:
        traceback.print_exc()
        raise Mismatch from error
    if (fingerprint := get_fingerprint(file)) != job["fingerprint"]:
        print("Fingerprint", fingerprint, "expected", job["fingerprint"])
        raise Mismatch


def get_operation_ids(journal: Iterable[tuple[str, list[dict[str, Any]]]]) -> set[int]:
    ids = set()
    for _, operations in journal:
        for operation in operations:
            if "id" in operation:
                ids.add(operation["id"])
            if "value" in operation:
                ids.add(operation["value"]["id"])
            ids.update(operation.get("inverses", ()))
    return ids


def get_affected(file: ifcopenshell.file, ids: Iterable[int], with_materials: bool = False) -> set[int]:
    """Get the products whose Blender object may depend on any of these entities.

    :param with_materials: Also those that have a material whose style changed. Not those that got other
        materials, as what says so is often shared with many elements that it makes no difference to.
    """
    affected: set[int] = set()
    visited: set[int] = set()
    queue = []
    for entity_id in ids:
        with contextlib.suppress(RuntimeError):  # It doesn't exist, before or after the edit.
            entity = file.by_id(entity_id)
            if entity.is_a("IfcRelAssociatesMaterial"):
                continue
            if entity.is_a().startswith("IfcMaterial") and not entity.is_a("IfcMaterialDefinitionRepresentation"):
                continue
            queue.append(entity)
    while queue:
        entity = queue.pop()
        if entity.id() in visited:
            continue
        visited.add(entity.id())
        if entity.is_a("IfcProduct") or entity.is_a("IfcTypeProduct"):
            affected.add(entity.id())
            # An opening is part of the shape of what it voids.
            if entity.is_a("IfcFeatureElement"):
                queue.extend(
                    i for i in file.get_inverse(entity) if i.is_a("IfcRelDecomposes") or i.is_a("IfcRelConnects")
                )
        elif entity.is_a("IfcRelVoidsElement"):
            queue.extend((entity.RelatingBuildingElement, entity.RelatedOpeningElement))
        elif entity.is_a("IfcRelProjectsElement"):
            queue.extend((entity.RelatingElement, entity.RelatedFeatureElement))
        elif entity.is_a("IfcRelDefinesByType"):
            queue.extend(entity.RelatedObjects)
        elif entity.is_a("IfcRelAssociatesMaterial"):
            if not with_materials:
                continue
            queue.extend(entity.RelatedObjects)
            for element_type in entity.RelatedObjects:
                if element_type.is_a("IfcTypeObject"):
                    queue.extend(ifcopenshell.util.element.get_types(element_type))
        elif entity.is_a("IfcMaterialDefinitionRepresentation"):
            queue.append(entity.RepresentedMaterial)
        elif entity.is_a("IfcStyledItem"):
            queue.extend((*file.get_inverse(entity), *filter(None, [entity.Item])))
        elif entity.is_a("IfcRelDefinesByProperties"):
            # Of all objects, only a drawing's camera has settings that come from properties.
            queue.extend(o for o in entity.RelatedObjects if o.is_a("IfcAnnotation"))
        elif entity.is_a("IfcRoot") and not entity.is_a("IfcPropertyDefinition"):
            if entity.is_a("IfcContext") or entity.is_a("IfcProject"):
                raise Reload(entity.is_a())
        elif entity.is_a() in ("IfcOwnerHistory", "IfcPresentationLayerAssignment"):
            pass
        elif (
            entity.is_a("IfcRepresentationContext")
            or entity.is_a("IfcPresentationStyle")
            or entity.is_a("IfcUnitAssignment")
            or entity.is_a("IfcNamedUnit")
            or entity.is_a("IfcCoordinateOperation")
        ):
            raise Reload(entity.is_a())
        else:
            queue.extend(file.get_inverse(entity))
        if len(affected) > MAX_AFFECTED or len(visited) > MAX_VISITED:
            raise Reload("too much has changed")
    return affected


def get_material_ids(
    file: ifcopenshell.file, elements: Iterable[ifcopenshell.entity_instance]
) -> dict[int, tuple[int, ...]]:
    """Get which individual materials each element has. Sets may be incomplete."""
    ids_by_material: dict[int, tuple[int, ...]] = {0: ()}
    result = {}
    for element in elements:
        material = ifcopenshell.util.element.get_material(element, should_skip_usage=True)
        material_id = material.id() if material else 0
        if material_id not in ids_by_material:
            # At most a set, its layers, and their materials.
            materials = (e for e in file.traverse(material, max_levels=2) if e.is_a("IfcMaterial"))
            ids_by_material[material_id] = tuple(m.id() for m in materials)
        result[element.id()] = ids_by_material[material_id]
    return result


def remove_objects(ids: Iterable[int]) -> None:
    from bonsai.bim.ifc import IfcStore

    for element_id in ids:
        obj = IfcStore.id_map.pop(element_id, None)
        if not isinstance(obj, bpy.types.Object):
            continue
        for guid in [g for g, o in IfcStore.guid_map.items() if o == obj]:
            del IfcStore.guid_map[guid]
        data = obj.data
        bpy.data.objects.remove(obj)
        if data is not None and not data.users:
            bpy.data.batch_remove([data])
    IfcStore.edited_objs.clear()


def create_objects(file: ifcopenshell.file, ids: Iterable[int]) -> None:
    import bonsai.tool as tool
    from bonsai.bim import import_ifc

    elements = set()
    for element_id in ids:
        try:
            element = file.by_id(element_id)
        except RuntimeError:
            continue
        # Activating a drawing imports what's missing of its annotations, and types aren't drawn.
        if element.is_a("IfcAnnotation") or element.is_a("IfcTypeProduct"):
            continue
        if element.is_a("IfcFeatureElement") and not element.is_a("IfcSurfaceFeature"):
            continue
        if not any(
            element.is_a(c) for c in ("IfcElement", "IfcProxy", "IfcSpatialElement", "IfcSpatialStructureElement")
        ):
            raise Reload(element.is_a())  # Grids and such have an import process of their own.
        elements.add(element)
    if not elements:
        return
    importer = import_ifc.IfcImporter(import_ifc.IfcImportSettings.factory(bpy.context))
    importer.file = file
    importer.calculate_unit_scale()
    importer.process_context_filter()
    importer.material_creator.load_existing_materials()
    limit = importer.ifc_import_settings.void_limit
    gross = {e for e in elements if len(getattr(e, "HasOpenings", ())) > limit}
    importer.create_generic_elements(elements - gross)
    importer.create_generic_elements(gross, is_gross=True)
    for obj in list(importer.added_data.values()):
        if isinstance(obj, bpy.types.Object):
            tool.Collector.assign(obj)


class Model:
    def __init__(self, folder: Path):
        from bonsai.bim.module.drawing.svg_linework_cache import LineworkCache

        self.cache = LineworkCache()
        self.materials: dict[int, tuple[int, ...]] = {}
        self.folder = folder
        self.file: Any = None
        self.missing: set[int] = set()  # Elements whose object was removed, to be created again.

    def load(self, job: dict[str, Any]) -> None:
        base = str(self.folder / "model.ifc")
        ifc_open = ifcopenshell.open
        error = None

        def open_and_replay(path, *args, **kwargs):
            nonlocal error
            file = ifc_open(path, *args, **kwargs)
            if Path(path) == Path(base):
                try:
                    replay(file, job)
                except Mismatch as mismatch:
                    error = mismatch
                    raise
            return file

        ifcopenshell.open = open_and_replay
        try:
            bpy.data.batch_remove(bpy.data.objects)
            bpy.ops.bim.load_project(filepath=base, skip_recent=True, skip_autosave_recovery=True)
        except RuntimeError:
            if error is None:
                raise
        finally:
            ifcopenshell.open = ifc_open
        if error:
            raise error

        import bonsai.tool as tool

        self.file = tool.Ifc.get()
        bpy.ops.bim.load_drawings()

    def update(self, job: dict[str, Any]) -> None:
        """Repeat the user's latest edits, and renew every object they may have affected."""
        from bonsai.bim.handler import refresh_ui_data

        ids = get_operation_ids(job["journal"])
        affected = get_affected(self.file, ids)
        self.invalidate_shapes(ids)
        remove_objects(affected)
        replay(self.file, job)
        affected |= get_affected(self.file, ids)
        self.invalidate_shapes(ids)
        remove_objects(affected)
        create_objects(self.file, affected | self.missing)
        self.missing = set()
        refresh_ui_data()

    def invalidate_shapes(self, ids: Iterable[int]) -> None:
        try:
            self.cache.shapes.invalidate(get_affected(self.file, ids, with_materials=True))
        except Reload:
            self.cache.shapes.clear()

    @contextlib.contextmanager
    def temporary_edits(self) -> Generator[None]:
        """Roll back every edit made to the IFC."""
        from bonsai.bim.ifc import IfcStore

        IfcStore.history = []
        # Any operator then considers itself part of a larger one, which looks after the transaction.
        IfcStore.current_transaction = "linework"
        self.file.begin_transaction()
        transaction = self.file.transaction
        try:
            yield
        finally:
            IfcStore.current_transaction = ""
            self.file.transaction = None
            ids = get_operation_ids([("commit", transaction.operations)])
            affected = get_affected(self.file, ids)
            self.invalidate_shapes(ids)
            transaction.rollback()
            affected |= get_affected(self.file, ids)
            self.invalidate_shapes(ids)
            # Right away, as the user's next edits may use the same ids for something else.
            remove_objects(affected)
            self.missing |= affected

    def draw(self, job: dict[str, Any], done: Any) -> None:
        import bonsai.tool as tool
        from bonsai.bim.handler import refresh_ui_data

        # Stylesheets and such are relative to the original.
        tool.Ifc.set_path(job["path"])
        if job["reference"]:
            element_id, matrix = job["reference"]
            obj = tool.Ifc.get_object(self.file.by_id(element_id))
            if obj and not np.allclose(obj.matrix_world, matrix, atol=1e-3):
                raise Mismatch
        with self.temporary_edits(), self.shortcuts():
            bpy.ops.bim.activate_drawing(drawing=job["drawing"])
            refresh_ui_data()
            for element_id, matrix in job["moved"].items():
                if obj := tool.Ifc.get_object(self.file.by_id(element_id)):
                    obj.matrix_world = Matrix(matrix)
            bpy.context.view_layer.update()
            bpy.ops.bim.create_drawing(should_generate_underlay=False, should_generate_annotation=False)
            done()
            self.cache.prepare(self.file, job["drawing"])

    @contextlib.contextmanager
    def shortcuts(self) -> Generator[None]:
        """Skip what isn't needed for linework, and don't do anything twice."""
        import bonsai.core.drawing
        import bonsai.tool as tool
        from bonsai.bim.module.drawing.operator import CreateDrawing
        from bonsai.bim.module.drawing.svg_linework_cache import Serialiser

        cache = self.cache
        filter_elements = ifcopenshell.util.selector.filter_elements
        filtered: dict[str, set[ifcopenshell.entity_instance]] = {}
        get_shape_ids_in_view = CreateDrawing.get_shape_ids_in_view
        setup_serialiser = CreateDrawing.setup_serialiser
        operation_count = 0

        def filter_once(ifc_file, query, elements=None, edit_in_place=False):
            if ifc_file is not self.file or elements is not None or not query:
                return filter_elements(ifc_file, query, elements, edit_in_place)
            if query not in filtered:
                filtered[query] = filter_elements(ifc_file, query)
            return filtered[query].copy()

        def get_shapes(operator, ifc, geom_settings, context, offset, elements, excluded_openings):
            nonlocal operation_count
            # Moved objects have just been updated in the IFC.
            operations = self.file.transaction.operations
            ids = get_operation_ids([("commit", operations[operation_count:])])
            operation_count = len(operations)
            self.invalidate_shapes(ids)
            # Shapes come with the styles of their material.
            materials = get_material_ids(self.file, elements)
            cache.shapes.invalidate(i for i, m in materials.items() if self.materials.get(i, m) != m)
            self.materials.update(materials)
            key = (tuple(context), tuple(map(float, offset)), frozenset(o.id() for o in excluded_openings))
            with tool.Sequence.status_hidden_openings_uncut(ifc, elements, excluded_openings):
                return cache.shapes.get(
                    key,
                    elements,
                    lambda missing: ifcopenshell.geom.iterator(
                        geom_settings, ifc, multiprocessing.cpu_count(), include=missing
                    ),
                )

        def get_signature(operator):
            pset = ifcopenshell.util.element.get_pset(operator.camera_element, "EPset_Drawing") or {}
            matrix = tuple(round(v, 6) for row in operator.camera.matrix_world for v in row)
            return (operator.camera_element.id(), matrix, operator.scale, operator.get_camera_dimensions(), str(pset))

        def get_ids_in_view(operator, elements):
            signature = get_signature(operator)
            shapes = [cache.shapes.by_element[id(e)] for e in elements]
            if unchecked := [s for s in shapes if s.view != signature]:
                ids = get_shape_ids_in_view(operator, [s.element for s in unchecked])
                for shape in unchecked:
                    shape.view, shape.is_in_view = signature, shape.id in ids
            return {s.id for s in shapes if s.is_in_view}

        def setup(operator, target_view):
            def create():
                setup_serialiser(operator, target_view)
                operator.serialiser.setFile(self.file)
                return operator.serialiser, operator.svg_buffer

            serialiser = Serialiser(cache, self.file, get_signature(operator), operator.camera_element.id(), create)
            operator.serialiser = operator.svg_buffer = serialiser

        replacements = (
            (ifcopenshell.util.selector, "filter_elements", filter_once),
            (bonsai.core.drawing, "sync_references", lambda *args, **kwargs: None),  # Only affects annotations.
            (CreateDrawing, "get_shapes", get_shapes),
            (CreateDrawing, "get_shape_ids_in_view", get_ids_in_view),
            (CreateDrawing, "setup_serialiser", setup),
        )
        originals = [(owner, name, owner.__dict__[name]) for owner, name, _ in replacements]
        try:
            for owner, name, replacement in replacements:
                setattr(owner, name, replacement)
            yield
        finally:
            for owner, name, original in originals:
                setattr(owner, name, original)


def write(path: Path, text: str) -> None:
    """Write a file that's complete as soon as it exists."""
    temporary = path.with_suffix(".tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)


def main(folder: Path) -> None:
    from bonsai.bim.module.drawing import operator

    model = Model(folder)
    operator.CreateDrawing.get_svg_path = lambda self, cache_type=None: str(folder / f"{cache_type or 'drawing'}.svg")
    linework = folder / "linework.svg"
    # Ends when the user's Blender closes the other end, or is gone.
    for line in sys.stdin:
        number = line.strip()
        path = folder / f"{number}.done"

        def done():
            linework.replace(folder / f"{number}.svg")
            write(path, "ok")

        try:
            job = pickle.loads((folder / f"{number}.pickle").read_bytes())
            if model.file is None:
                model.load(job)
            else:
                model.update(job)
            linework.unlink(missing_ok=True)
            model.draw(job, done)
            sys.stdout.flush()
        except Exception as error:
            traceback.print_exc()
            sys.stdout.flush()
            sys.stderr.flush()
            if path.exists():
                break  # The drawing is fine, but the model can't be used any longer.
            write(path, "mismatch" if isinstance(error, Mismatch) else "failed")
            break
    else:
        shutil.rmtree(folder, ignore_errors=True)  # Nobody is left to do so.


if __name__ == "__main__":
    folder = Path(sys.argv[sys.argv.index("--") + 1])
    try:
        main(folder)
    finally:
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(0)
