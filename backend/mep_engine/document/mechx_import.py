"""`.mechx` / `.mechx.json` file import, export, and round-trip helpers.

Wraps `ProjectDocument` decoding/encoding with file IO and torn-write `.bak`
fallback semantics matching `lib/data/project_document.dart` & `project_io.dart`.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Mapping

from .schema import (
    ProjectDocument,
    ProjectDocumentException,
    gridLineFromJson,
    gridLineToJson,
    grid_line_from_json,
    grid_line_to_json,
    netEdgeFromJson,
    netEdgeToJson,
    netNodeFromJson,
    netNodeToJson,
    net_edge_from_json,
    net_edge_to_json,
    net_node_from_json,
    net_node_to_json,
)


def parse_mechx_dict(data: Mapping[str, Any]) -> ProjectDocument:
    """Parse an already-decoded JSON dict into a [ProjectDocument]."""
    return ProjectDocument.from_json(data)


parseMechxDict = parse_mechx_dict


def serialize_mechx_dict(doc: ProjectDocument) -> dict[str, Any]:
    """Serialize a [ProjectDocument] into a `.mechx` JSON-compatible dict."""
    return doc.to_json()


serializeMechxDict = serialize_mechx_dict


def decode_mechx(source: str | bytes) -> ProjectDocument:
    """Decode a `.mechx` JSON string or UTF-8 bytes into a [ProjectDocument]."""
    return ProjectDocument.decode(source)


decodeMechx = decode_mechx


def encode_mechx(doc: ProjectDocument) -> str:
    """Encode a [ProjectDocument] into an indented `.mechx` JSON string."""
    return doc.encode()


encodeMechx = encode_mechx


def load_mechx_file(
    path: str | os.PathLike[str],
    *,
    allow_backup_fallback: bool = True,
    allowBackupFallback: bool | None = None,
) -> ProjectDocument:
    """Load a `.mechx` / `.mechx.json` file from disk.

    Mirrors Round 48 (`persist-io-2`): ONLY a missing target or a torn/invalid-JSON
    write (`torn_write == True`) falls back to `<path>.bak` when
    [allow_backup_fallback] is True. A readable JSON file rejected for a newer
    schema version or missing `project` structure NEVER falls back to `.bak`.
    """
    use_bak = (
        allowBackupFallback
        if allowBackupFallback is not None
        else allow_backup_fallback
    )
    target = Path(path)
    bak = Path(f"{target}.bak")

    if not target.exists():
        if use_bak and bak.exists():
            return ProjectDocument.decode(bak.read_text(encoding="utf-8"))
        raise ProjectDocumentException(
            f"Project file does not exist: {target}",
            torn_write=True,
        )

    try:
        return ProjectDocument.decode(target.read_text(encoding="utf-8"))
    except ProjectDocumentException as exc:
        if exc.torn_write and use_bak and bak.exists():
            return ProjectDocument.decode(bak.read_text(encoding="utf-8"))
        raise


loadMechxFile = load_mechx_file
import_mechx = load_mechx_file
importMechx = load_mechx_file


def save_mechx_file(
    doc: ProjectDocument,
    path: str | os.PathLike[str],
    *,
    write_backup: bool = False,
    writeBackup: bool | None = None,
) -> None:
    """Atomically write [doc] to [path] as UTF-8 `.mechx` JSON."""
    do_bak = writeBackup if writeBackup is not None else write_backup
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    encoded = doc.encode()
    tmp = Path(f"{target}.tmp")
    tmp.write_text(encoded, encoding="utf-8")
    if do_bak and target.exists():
        bak = Path(f"{target}.bak")
        bak.write_bytes(target.read_bytes())
    tmp.replace(target)


saveMechxFile = save_mechx_file
export_mechx = save_mechx_file
exportMechx = save_mechx_file
