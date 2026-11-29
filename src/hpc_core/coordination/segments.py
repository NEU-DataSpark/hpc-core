"""Segmented shared datasets: a top manifest, group manifests and immutable segments.

A segmented dataset is a shared dataset whose top manifest is the ordinary file
``_cluster/shared/<dataset>.txt`` (see ``shared``), so election, due check and age work on it
unchanged. Its other files live in ``_cluster/shared/<dataset>.d/``:

- a **segment** is written once. Its name is chosen by the writer, and it is created exclusively:
  the same text under the same name is a no-op, and different text is a ``SegmentConflict``;
- a **group manifest** is replaced whole, as a shared file is: a temporary dotted name, then a
  rename over the target, so a reader never sees a partial file.

The package does not read the payloads. It checks the envelope, the names, the dataset and the size
limit of ``layout.SEGMENT_LIMIT`` (48 KiB, below the executor's 64 KiB standard input), and it
computes the SHA-256 digest and byte size of each text so a caller can list them in a manifest and
check them on read. Reads write nothing and tell a missing file from an unreadable one and from an
unreachable folder (a ``StoreError``).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ..contract.identifiers import ValidationError
from . import events, layout
from .records import (
    REASON_DIGEST,
    SCHEMA_VERSION,
    GroupManifestRecord,
    SegmentRecord,
    SharedRecord,
    Unreadable,
    decode_group_manifest,
    decode_segment,
    encode,
    text_digest,
)
from .store import Exists, FolderStore, NotFound, StoreError, new_token

SEGMENT_SUFFIX = ".txt"


@dataclass(frozen=True)
class FileRef:
    """A group manifest or segment of a segmented dataset, with the digest and size of its text."""

    name: str
    sha256: str
    size: int


class SegmentConflict(Exception):
    """A segment of this name already exists with other text. The existing file is unchanged."""

    def __init__(self, name: str) -> None:
        super().__init__(f"segment {name} already exists with other text")
        self.name = name


@dataclass(frozen=True)
class SegmentedCopy:
    """A readable group manifest or segment: its payload, its file's age and its digest and size."""

    dataset: str
    name: str
    payload: dict[str, Any]
    age_seconds: float
    collector_node_id: str
    sha256: str
    size: int


@dataclass(frozen=True)
class SegmentedMissing:
    """No file of this name exists in the dataset's folder. Not a failure of the folder."""

    dataset: str
    name: str


SegmentedResult = SegmentedCopy | SegmentedMissing | Unreadable


def _check_names(dataset: str, name: str | None, node_id: str) -> None:
    layout.validate_dataset(dataset)
    if name is not None:
        layout.validate_segment_name(name)
    layout.validate_id(node_id, "node id")


def publish_segmented_top(
    store: FolderStore,
    dataset: str,
    *,
    node_id: str,
    payload: dict[str, Any],
) -> None:
    """Replace the top manifest of a segmented dataset with one whole document.

    The envelope is the shared-file envelope. A manifest over the 48 KiB segment limit is refused
    before anything is written, so the previous manifest stays in place. Creates the shared folder
    on first use.
    """
    _check_names(dataset, None, node_id)
    text = encode(SharedRecord(SCHEMA_VERSION, dataset, node_id, payload))
    if len(text.encode("utf-8")) > layout.SEGMENT_LIMIT:
        raise ValidationError(f"manifest is over its {layout.SEGMENT_LIMIT // 1024} KiB limit")
    store.make_dirs(layout.shared_dir())
    store.write_text(layout.shared_path(dataset), text)
    events.emit(
        events.SHARED_PUBLISHED,
        dataset=dataset,
        node_id=node_id,
        size=len(text.encode("utf-8")),
    )


def write_segment(
    store: FolderStore,
    dataset: str,
    name: str,
    *,
    node_id: str,
    payload: dict[str, Any],
) -> FileRef:
    """Create the segment exclusively. Same text under the name is a no-op; other text conflicts.

    A text over the 48 KiB limit is refused before anything is written. Returns the digest and size
    of the text the segment holds, whether this call wrote it or found it.
    """
    _check_names(dataset, name, node_id)
    text = encode(SegmentRecord(SCHEMA_VERSION, dataset, node_id, payload))
    digest, size = text_digest(text)
    path = layout.segment_path(dataset, name)
    store.make_dirs(layout.segmented_dir(dataset))
    try:
        store.create_exclusive(path, text)
    except Exists:
        try:
            existing = store.read_text(path)
        except NotFound:
            raise StoreError("the segment was removed while it was checked", kind="io") from None
        if existing != text:
            raise SegmentConflict(name) from None
    return FileRef(name, digest, size)


def write_group_manifest(
    store: FolderStore,
    dataset: str,
    name: str,
    *,
    node_id: str,
    payload: dict[str, Any],
) -> FileRef:
    """Write the group manifest whole: a dotted temporary name, then a rename over the target.

    A reader sees the previous manifest or the new one, never a partial file. A stopped writer
    leaves only the temporary name, which readers never read. The order of any list in the payload
    is kept as written.
    """
    _check_names(dataset, name, node_id)
    text = encode(GroupManifestRecord(SCHEMA_VERSION, dataset, node_id, payload))
    digest, size = text_digest(text)
    folder = layout.segmented_dir(dataset)
    path = layout.segment_path(dataset, name)
    store.make_dirs(folder)
    temporary = f"{folder}/{layout.temp_name(new_token())}"
    store.write_text(temporary, text)
    try:
        store.move(temporary, path, replace=True)
    except Exception:
        _discard(store, temporary)
        raise
    return FileRef(name, digest, size)


def read_segment(
    store: FolderStore,
    dataset: str,
    name: str,
    *,
    sha256: str | None = None,
    size: int | None = None,
) -> SegmentedResult:
    """Read one segment; see ``_read``. Checks the digest and size when the caller gives them."""
    return _read(store, dataset, name, decode_segment, sha256, size)


def read_group_manifest(
    store: FolderStore,
    dataset: str,
    name: str,
    *,
    sha256: str | None = None,
    size: int | None = None,
) -> SegmentedResult:
    """Read one group manifest; see ``_read``. Checks the digest and size when the caller asks."""
    return _read(store, dataset, name, decode_group_manifest, sha256, size)


def remove_segmented_file(store: FolderStore, dataset: str, name: str) -> None:
    """Remove one group manifest or segment of the dataset. A missing name is not an error.

    Only the named file is removed: the name is validated first, so nothing outside the dataset's
    folder can be reached.
    """
    layout.validate_dataset(dataset)
    layout.validate_segment_name(name)
    store.remove(layout.segment_path(dataset, name))


def _read(
    store: FolderStore,
    dataset: str,
    name: str,
    decode: Callable[[str, str | None], SegmentRecord | GroupManifestRecord | Unreadable],
    sha256: str | None,
    size: int | None,
) -> SegmentedResult:
    """The file's payload with its age, or missing, or unreadable. Writes nothing.

    An unreachable folder raises ``StoreError``. A text whose digest or byte size differs from the
    caller's values is unreadable with the reason ``digest``, and its payload is not returned.
    """
    layout.validate_dataset(dataset)
    layout.validate_segment_name(name)
    folder = layout.segmented_dir(dataset)
    file_name = f"{name}{SEGMENT_SUFFIX}"
    try:
        listing = store.list_dir(folder)
        entry = next((item for item in listing.entries if item.name == file_name), None)
        if entry is None:
            return SegmentedMissing(dataset, name)
        text = store.read_text(layout.segment_path(dataset, name))
    except NotFound:
        return SegmentedMissing(dataset, name)
    digest, byte_count = text_digest(text)
    if (sha256 is not None and digest != sha256) or (size is not None and byte_count != size):
        return Unreadable(REASON_DIGEST)
    record = decode(text, dataset)
    if isinstance(record, Unreadable):
        return record
    return SegmentedCopy(
        dataset=dataset,
        name=name,
        payload=record.payload,
        age_seconds=max(listing.now - entry.modified, 0.0),
        collector_node_id=record.collector_node_id,
        sha256=digest,
        size=byte_count,
    )


def _discard(store: FolderStore, path: str) -> None:
    try:
        store.remove(path)
    except StoreError:
        pass
