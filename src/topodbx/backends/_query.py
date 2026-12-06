"""Shared validation and snapshot assembly for backend queries."""

from collections.abc import Iterable

from .._snapshot import Cell, Label, Snapshot, Vertex, decode_label, encode_label


def validate_rank(rank: int) -> None:
    if isinstance(rank, bool) or not isinstance(rank, int) or not 0 <= rank < 2**63:
        raise ValueError("Rank must be a nonnegative signed 64-bit integer")


def validate_via_rank(via_rank: int) -> None:
    validate_rank(via_rank)
    if via_rank == 0:
        raise ValueError("via_rank must be positive")


def _encode_support(members: Iterable[Label]) -> frozenset[str]:
    if isinstance(members, (str, bytes)):
        raise TypeError("Pass the member labels as an iterable of labels")
    return frozenset(encode_label(label) for label in members)


def encode_anchor(members: Iterable[Label], rank: int, to_rank: int) -> frozenset[str]:
    validate_rank(rank)
    validate_rank(to_rank)
    if rank == to_rank:
        raise ValueError("Incidence queries require different ranks")
    labels = _encode_support(members)
    if rank == 0 and len(labels) != 1:
        raise ValueError("A rank-0 cell must have exactly one member")
    if rank > 0 and len(labels) < 2:
        raise ValueError("A positive-rank cell must have at least two members")
    return labels


def encode_selection(cells: Iterable[Iterable[Label]]) -> list[frozenset[str]]:
    supports = list(dict.fromkeys(_encode_support(members) for members in cells))
    if frozenset() in supports:
        raise ValueError("A selected cell must have at least one member")
    return supports


def snapshot_from_selection(
    graph_based: bool,
    attributes: str,
    vertices: tuple[Vertex, ...],
    cells: Iterable[tuple[frozenset[str], int, str]],
    supports: Iterable[frozenset[str]],
) -> Snapshot:
    """Map the retrieved labels to vertex positions in the selected snapshot."""
    vertex_indexes = {vertex.label: index for index, vertex in enumerate(vertices)}
    matched = {
        labels: Cell(rank, tuple(sorted(vertex_indexes[label] for label in labels)), attrs)
        for labels, rank, attrs in cells
    }
    for support in supports:
        found = (
            support <= vertex_indexes.keys() if len(support) == 1 else support in matched
        )
        if not found:
            raise KeyError(frozenset(map(decode_label, support)))
    return Snapshot(graph_based, attributes, vertices, tuple(matched.values()))
