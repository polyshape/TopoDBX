"""Build TopoNetX combinatorial complexes from vertex and cell records."""

from collections.abc import Collection, Hashable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from toponetx import CombinatorialComplex


@dataclass(frozen=True)
class VertexRecord:
    """A rank-0 vertex with a hashable label and optional attributes."""

    label: Hashable
    attributes: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class RankedCellRecord:
    """A positive-rank cell with member vertex labels and optional attributes."""

    rank: int
    members: Collection[Hashable]
    attributes: Mapping[str, Any] | None = None


def build_complex(
    vertices: Iterable[VertexRecord],
    cells: Iterable[RankedCellRecord],
    *,
    graph_based: bool = False,
    attributes: Mapping[str, Any] | None = None,
) -> CombinatorialComplex:
    """Build a complex from explicit vertices and cells of positive rank.

    Cell members must refer to declared vertices. Duplicate vertex labels,
    duplicate cell supports, and invalid rank assignments raise ValueError.
    Omit record attributes to use the TopoNetX defaults. Supply a mapping
    to set the exact attributes for that vertex or cell.
    """
    complex_ = CombinatorialComplex(graph_based=graph_based)
    if attributes is not None:
        complex_.complex.update(attributes)

    labels = set()
    vertex_attributes: dict[frozenset[Hashable], dict[str, Any]] = {}
    for vertex in vertices:
        if vertex.label in labels:
            raise ValueError(f"Duplicate vertex label {vertex.label!r}")
        labels.add(vertex.label)
        support = frozenset({vertex.label})
        complex_.add_cell(support, rank=0)
        if vertex.attributes is not None:
            vertex_attributes[support] = dict(vertex.attributes)

    supports = set()
    for cell in cells:
        if (
            isinstance(cell.rank, bool)
            or not isinstance(cell.rank, int)
            or cell.rank < 1
        ):
            raise ValueError(f"Cell rank must be a positive integer, got {cell.rank!r}")
        if isinstance(cell.members, (str, bytes)):
            raise TypeError("Cell members must be a collection of vertex labels")
        support = frozenset(cell.members)
        if len(support) < 2:
            raise ValueError(
                "A positive-rank cell must have at least two distinct vertices"
            )
        missing = support - labels
        if missing:
            raise ValueError(f"Cell refers to undeclared vertices: {missing!r}")
        if support in supports:
            raise ValueError(f"Duplicate cell support {support!r}")
        supports.add(support)
        _add_cell(complex_, support, cell.rank, cell.attributes)

    # Adding higher-rank cells can reset their member vertices' attributes.
    for support, record_attributes in vertex_attributes.items():
        _set_cell_attributes(complex_, support, record_attributes)
    return complex_


def _add_cell(
    complex_: CombinatorialComplex,
    support: frozenset[Hashable],
    rank: int,
    attributes: Mapping[str, Any] | None,
) -> None:
    complex_.add_cell(support, rank=rank)
    if attributes is not None:
        _set_cell_attributes(complex_, support, attributes)


def _set_cell_attributes(
    complex_: CombinatorialComplex,
    support: frozenset[Hashable],
    attributes: Mapping[str, Any],
) -> None:
    stored_attributes = complex_.cells[support]
    stored_attributes.clear()
    stored_attributes.update(attributes)
