"""Convert TopoNetX complexes to and from portable records."""

import json
from dataclasses import dataclass
from typing import Any, TypeAlias

from toponetx import CombinatorialComplex

from .records import _add_cell, _set_cell_attributes

Label: TypeAlias = "str | int | tuple[Label, ...]"


@dataclass(frozen=True)
class Vertex:
    label: str
    attributes: str


@dataclass(frozen=True)
class Cell:
    rank: int
    vertices: tuple[int, ...]
    attributes: str


@dataclass(frozen=True)
class Snapshot:
    graph_based: bool
    attributes: str
    vertices: tuple[Vertex, ...]
    cells: tuple[Cell, ...]


def _label_to_json(label: Label) -> Any:
    if type(label) in (str, int):
        return label
    if type(label) is tuple:
        return [_label_to_json(item) for item in label]
    raise TypeError(
        "Vertex labels must be strings, integers, or tuples of supported labels"
    )


def _label_from_json(value: Any) -> Label:
    if type(value) in (str, int):
        return value
    if type(value) is list:
        return tuple(_label_from_json(item) for item in value)
    raise ValueError("Invalid stored vertex label")


def encode_label(label: Label) -> str:
    """Encode a vertex label using the snapshot format."""
    return json.dumps(_label_to_json(label))


def decode_label(label: str) -> Label:
    """Recover a vertex label from the snapshot format."""
    return _label_from_json(json.loads(label))


def _encode_attributes(attributes: dict) -> str:
    encoded = json.dumps(attributes, allow_nan=False)
    if json.loads(encoded) != attributes:
        raise TypeError("Attributes must use string keys and JSON-compatible values")
    return encoded


def capture(complex_: CombinatorialComplex) -> Snapshot:
    """Capture the supported labels, ranks, memberships, and attributes."""
    vertices = []
    vertex_ids = {}
    for support in complex_.skeleton(0):
        (label,) = support
        vertex_ids[label] = len(vertices)
        vertices.append(
            Vertex(
                encode_label(label),
                _encode_attributes(complex_.cells[support]),
            )
        )

    cells = tuple(
        Cell(
            rank,
            tuple(sorted(vertex_ids[label] for label in support)),
            _encode_attributes(complex_.cells[support]),
        )
        for rank in complex_.ranks
        if rank > 0
        for support in complex_.skeleton(rank)
    )
    return Snapshot(
        complex_.graph_based,
        _encode_attributes(complex_.complex),
        tuple(vertices),
        cells,
    )


def restore(snapshot: Snapshot) -> CombinatorialComplex:
    """Reconstruct and validate a snapshot through TopoNetX."""
    complex_ = CombinatorialComplex(graph_based=snapshot.graph_based)
    complex_.complex.update(json.loads(snapshot.attributes))
    labels = [decode_label(vertex.label) for vertex in snapshot.vertices]
    for label in labels:
        # Add the singleton support so TopoNetX treats a tuple label as one vertex.
        complex_.add_cell(frozenset({label}), rank=0)

    for cell in snapshot.cells:
        support = frozenset(labels[vertex_id] for vertex_id in cell.vertices)
        _add_cell(complex_, support, cell.rank, json.loads(cell.attributes))

    # Adding higher-rank cells can reset their member vertices' attributes.
    for label, vertex in zip(labels, snapshot.vertices, strict=True):
        attributes = json.loads(vertex.attributes)
        _set_cell_attributes(complex_, frozenset({label}), attributes)
    return complex_
