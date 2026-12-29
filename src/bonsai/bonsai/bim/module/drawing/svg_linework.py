# Bonsai - OpenBIM Blender Add-on
# Copyright (C) 2026
# SPDX-License-Identifier: GPL-3.0-or-later
# This file was generated with the assistance of an AI coding tool.

"""Regenerate a drawing's linework in a hidden Blender, without interrupting this one.

Handing over the model by writing it out would freeze Blender for seconds. Instead, the hidden
Blender opens a copy of the file as it was last opened or saved, and repeats the edits made since.
It then stays open, so that the next time it only needs the edits made since the last time.
"""

import contextlib
import os
import pickle
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

import bpy
import ifcopenshell
import numpy as np

import bonsai.tool as tool
from bonsai.bim.ifc import IfcStore
from bonsai.bim.module.drawing.svg_annotations import Unavailable

SAVE_FIRST = "Save the project to update linework"


def get_fingerprint(file: ifcopenshell.file) -> tuple[int, ...]:
    """Cheap to compare, and most edits that create or remove something change it."""
    classes = ("IfcRoot", "IfcObjectPlacement", "IfcRepresentation")
    return tuple(len(file.by_type(c)) for c in classes)


class Journal:
    """Every edit made to the active IFC since it was last the same as a file on disk."""

    file: Optional[ifcopenshell.file] = None
    path = ""
    stat: Optional[tuple[int, int]] = None
    entries: list[tuple[str, list[Any]]] = []  # ("commit" or "rollback", operations)
    seen: list[Any] = []  # The IFC's undo history when last looked at.
    saved_during: Optional[tuple[Any, int]] = None  # A transaction, and how many of its operations were saved.
    is_complete = False
    unsent: list[tuple[str, list[Any]]] = []  # Entries that a hidden Blender that stays open hasn't had yet.
    is_unsent_complete = False

    @classmethod
    def get_stat(cls, path: str) -> Optional[tuple[int, int]]:
        try:
            stat = os.stat(path)
        except OSError:
            return None
        return (stat.st_mtime_ns, stat.st_size)

    @classmethod
    def restart(cls, path: str) -> None:
        """The active IFC and the file at this path are the same right now."""
        if cls.file is not None and cls.file is IfcStore.file:
            cls.collect()
            # Without a transaction, there's no telling what was edited just before saving.
            cls.is_unsent_complete &= cls.file.transaction is not None
        else:
            cls.unsent, cls.is_unsent_complete = [], False
        cls.file = tool.Ifc.get()
        cls.path = str(path)
        cls.stat = cls.get_stat(cls.path)
        cls.entries = []
        cls.seen = list(cls.file.history) if cls.file else []
        # Saving is itself an undoable operator.
        transaction = cls.file.transaction if cls.file else None
        cls.saved_during = (transaction, len(transaction.operations)) if transaction else None
        cls.is_complete = bool(cls.file and cls.stat)

    @classmethod
    def sync(cls) -> list[Any]:
        """Add what happened since the last call. Returns the transactions that were done or undone."""
        file = IfcStore.file
        if file is None:
            cls.file, cls.entries, cls.seen, cls.is_complete = None, [], [], False
            return []
        if file is not cls.file:
            history = list(file.history)
            cls.restart(tool.Ifc.get_path())
            cls.seen = []
            if len(history) >= file.history_size:
                cls.is_complete = False  # Older edits have already been forgotten.
        if file.transaction is not None:
            return []
        return cls.collect()

    @classmethod
    def collect(cls) -> list[Any]:
        file = cls.file
        history = list(file.history)
        current = {id(t) for t in history}
        future = {id(t) for t in file.future}
        changed = []
        entries = []
        for transaction in reversed(cls.seen):
            if id(transaction) in current:
                break
            if id(transaction) not in future:
                # Neither done nor undone, so the history overflowed or was cleared.
                cls.is_complete = cls.is_unsent_complete = False
                break
            changed.append(transaction)
            entries.append(("rollback", transaction.operations))
        seen = {id(t) for t in cls.seen}
        added = [t for t in history if id(t) not in seen]
        if cls.seen and len(added) >= file.history_size:
            cls.is_complete = cls.is_unsent_complete = False
        cls.unsent.extend(entries)
        for transaction in added:
            operations = transaction.operations
            cls.unsent.append(("commit", operations))
            if cls.saved_during and cls.saved_during[0] is transaction:
                operations = operations[cls.saved_during[1] :]
                cls.saved_during = None
            changed.append(transaction)
            entries.append(("commit", operations))
        cls.seen = history
        cls.entries.extend(entries)
        return changed

    @classmethod
    @contextlib.contextmanager
    def record(cls):
        """Keep edits that are made outside of an operator that supports undo."""
        file = tool.Ifc.get()
        cls.sync()
        objects = (o for o in IfcStore.id_map.values() if isinstance(o, bpy.types.Object))
        if file.transaction is not None or any(
            tool.Blender.is_valid_data_block(o) and tool.Geometry.is_scaled(o) for o in objects
        ):
            # Applying a scale runs an undoable operator, which doesn't allow for a transaction around it.
            cls.is_complete = cls.is_unsent_complete = False
            yield
            return
        file.begin_transaction()
        try:
            yield
        finally:
            transaction, file.transaction = file.transaction, None
            if transaction and transaction.operations:
                cls.entries.append(("commit", transaction.operations))
                cls.unsent.append(("commit", transaction.operations))

    @classmethod
    def touches_model(cls, transactions: list[Any]) -> bool:
        """Whether edits may have changed linework, as opposed to annotations or nothing at all."""
        for transaction in transactions:
            classes = set()
            for operation in transaction.operations:
                if "value" in operation:
                    classes.add(operation["value"]["type"])
                elif "id" in operation:
                    try:
                        classes.add(cls.file.by_id(operation["id"]).is_a())
                    except RuntimeError:
                        classes.add("")  # It was removed later on.
            # Saving a project updates its documents, and only annotations have text.
            ignored = ("IfcDocument", "IfcTextLiteral")
            if "IfcAnnotation" not in classes and any(not c.startswith(ignored) for c in classes):
                return True
        return False


class LineworkWorker:
    """The hidden Blender. It stays open with the model loaded, and does one drawing at a time."""

    IDLE_TIME = 300  # Seconds after which it's not worth the memory anymore.

    def __init__(self):
        self.file = tool.Ifc.get()
        self.process: Optional[subprocess.Popen] = None
        self.folder: Optional[Path] = None
        self.number = 0  # Of the last drawing asked for.
        self.is_busy = False
        self.is_warm = False  # Whether the model was already loaded when that drawing was asked for.
        self.drawing_id = 0
        self.last_used = time.monotonic()

    @property
    def is_running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    @property
    def is_finished(self) -> bool:
        return not self.is_running or self.get_path("done").is_file()

    @property
    def is_idle(self) -> bool:
        return not self.is_busy and time.monotonic() - self.last_used > self.IDLE_TIME

    def get_path(self, extension: str) -> Path:
        assert self.folder
        return self.folder / f"{self.number}.{extension}"

    def start(self, drawing_id: int) -> None:
        """Ask for a drawing's linework, as the model is right now."""
        assert not self.is_busy
        Journal.sync()
        if Journal.file is not self.file:
            raise Unavailable(SAVE_FIRST)
        if list(tool.Project.get_project_props().get_loaded_links_for_drawings()):
            raise Unavailable("Linked models: Create Drawing to update linework")
        self.drawing_id = drawing_id
        self.is_warm = self.is_running and Journal.is_unsent_complete
        if not self.is_warm:
            self.close()
            self.open()
        self.number += 1
        job = {"drawing": drawing_id, "path": tool.Ifc.get_path(), "fingerprint": get_fingerprint(self.file)}
        job["journal"] = Journal.unsent if self.is_warm else Journal.entries
        job["moved"], job["reference"] = self.get_matrices()
        self.get_path("pickle").write_bytes(pickle.dumps(job))
        Journal.unsent, Journal.is_unsent_complete = [], True
        self.is_busy = True
        try:
            self.process.stdin.write(f"{self.number}\n".encode())
            self.process.stdin.flush()
        except OSError:
            pass  # It has just stopped, which is_finished will notice.

    def get_matrices(self) -> tuple[dict[int, list], Optional[tuple[int, list]]]:
        """Objects that moved but aren't updated in the IFC yet, and one that didn't move."""
        moved, reference = {}, None
        for element_id, obj in IfcStore.id_map.items():
            if not isinstance(obj, bpy.types.Object) or not tool.Blender.is_valid_data_block(obj):
                continue
            matrix = [list(row) for row in obj.matrix_world]
            if tool.Ifc.is_moved(obj):
                if not self.is_outdated(obj):
                    moved[element_id] = matrix
            elif reference is None and obj.type == "MESH" and obj.matrix_world.translation.length > 0.1:
                reference = (element_id, matrix)
        return moved, reference

    @staticmethod
    def is_outdated(obj: bpy.types.Object) -> bool:
        """Undo resets the world matrix of objects that aren't evaluated, such as those disabled in the viewport."""
        if obj.parent or obj.constraints:
            return obj.hide_viewport
        return not np.allclose(obj.matrix_world, obj.matrix_basis, atol=1e-4)

    def open(self) -> None:
        if not Journal.is_complete or not Journal.path.lower().endswith(".ifc"):
            raise Unavailable(SAVE_FIRST)
        if Journal.get_stat(Journal.path) != Journal.stat:
            raise Unavailable("The IFC file was changed by something else. " + SAVE_FIRST)
        self.folder = Path(tempfile.mkdtemp(prefix="bonsai_linework_"))
        try:
            shutil.copyfile(Journal.path, self.folder / "model.ifc")
            with open(self.folder / "log.txt", "w") as log:
                self.process = subprocess.Popen(
                    [
                        bpy.app.binary_path,
                        "--background",
                        "--python",
                        str(Path(__file__).with_name("svg_linework_worker.py")),
                        "--",
                        str(self.folder),
                    ],
                    # Its own temporary files, as Bonsai's crash marker is shared by every Blender otherwise.
                    env={**os.environ, **dict.fromkeys(("TEMP", "TMP", "TMPDIR"), str(self.folder))},
                    # It stops by itself when this closes, even if that's because this Blender crashed.
                    stdin=subprocess.PIPE,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0),
                )
        except Exception:
            self.close()
            raise

    def finish(self) -> Optional[str]:
        """Get the linework layer's SVG, or None if it has to start over with a freshly loaded model."""
        self.is_busy = False
        self.last_used = time.monotonic()
        done = self.get_path("done")
        status = done.read_text(encoding="utf-8") if done.is_file() else "failed"
        if status == "ok":
            linework = self.get_path("svg").read_text(encoding="utf-8")
            for extension in ("svg", "pickle"):
                self.get_path(extension).unlink(missing_ok=True)
            return linework
        log = (self.folder / "log.txt").read_text(encoding="utf-8", errors="replace")
        self.close()
        if self.is_warm:
            self.start(self.drawing_id)
            return None
        if status == "mismatch":
            raise Unavailable(SAVE_FIRST)
        print("\n".join(log.splitlines()[-30:]))
        raise Unavailable("Updating linework failed, see the system console")

    def close(self) -> None:
        self.is_busy = False
        if self.process:
            if self.is_running:
                self.process.kill()
                self.process.wait()
            try:
                self.process.stdin.close()
            except OSError:
                pass
            self.process = None
        if self.folder:
            shutil.rmtree(self.folder, ignore_errors=True)
            self.folder = None
