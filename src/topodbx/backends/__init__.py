"""Storage backend interface and implementations."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Protocol

from toponetx import CombinatorialComplex

from .._snapshot import Label
from .duckdb import DuckDBBackend
from .mysql import MySQLBackend
from .neo4j import Neo4jBackend
from .postgresql import PostgreSQLBackend
from .sqlite import SQLiteBackend
from .typedb import TypeDBBackend

__all__ = [
    "Backend",
    "DuckDBBackend",
    "MySQLBackend",
    "Neo4jBackend",
    "PostgreSQLBackend",
    "QueryableBackend",
    "SQLiteBackend",
    "TypeDBBackend",
]


class Backend(Protocol):
    """Store and retrieve named snapshots of combinatorial complexes."""

    def save(self, name: str, complex_: CombinatorialComplex) -> None:
        """Atomically create or replace the named complex."""
        ...

    def load(self, name: str) -> CombinatorialComplex:
        """Reconstruct the named complex, raising KeyError if it is absent."""
        ...


class QueryableBackend(Backend, Protocol):
    """Query and selectively load cells from a named snapshot."""

    def cells_at_rank(self, name: str, rank: int) -> set[frozenset[Label]]:
        """Return the member sets of stored cells at one rank.

        A known snapshot with no cells at that rank returns an empty set.
        An unknown snapshot raises KeyError.
        """
        ...

    def incident_cells(
        self, name: str, members: Iterable[Label], *, rank: int, to_rank: int
    ) -> set[frozenset[Label]]:
        """Return containing cells at a higher rank or contained cells at a lower rank.

        The member labels must identify a stored cell at ``rank``.
        An unknown snapshot or cell raises KeyError. The ranks must differ.
        """
        ...

    def load_cells(
        self, name: str, cells: Iterable[Iterable[Label]]
    ) -> CombinatorialComplex:
        """Restore selected cells, their member vertices, and snapshot metadata.

        Identify each cell by its exact set of member labels. A singleton
        selects a vertex, and an empty selection returns an empty complex.
        An unknown snapshot or selected cell raises KeyError.
        """
        ...

    def vertex_neighbor_count(self, name: str, vertex: Label, *, via_rank: int) -> int:
        """Count distinct other vertices sharing a cell of the requested rank.

        The rank must be positive. A known vertex with no neighbors returns
        zero. An unknown snapshot or vertex raises KeyError.
        """
        ...
