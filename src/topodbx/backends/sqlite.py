"""SQLite storage for named combinatorial complexes."""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from collections.abc import Iterable
from os import PathLike
from types import TracebackType
from typing import Self

from toponetx import CombinatorialComplex

from .._snapshot import (
    Cell,
    Label,
    Snapshot,
    Vertex,
    capture,
    decode_label,
    encode_label,
    restore,
)
from ._query import (
    encode_anchor,
    encode_selection,
    snapshot_from_selection,
    validate_rank,
    validate_via_rank,
)

_APPLICATION_ID = 0x54444258  # TDBX
_SCHEMA_VERSION = 1
_SCHEMA = (
    """
    CREATE TABLE complexes (
        name TEXT NOT NULL PRIMARY KEY,
        graph_based INTEGER NOT NULL CHECK (graph_based IN (0, 1)),
        attributes TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE vertices (
        complex_name TEXT NOT NULL REFERENCES complexes(name) ON DELETE CASCADE,
        vertex_id INTEGER NOT NULL,
        label TEXT NOT NULL,
        attributes TEXT NOT NULL,
        PRIMARY KEY (complex_name, vertex_id),
        UNIQUE (complex_name, label)
    )
    """,
    """
    CREATE TABLE cells (
        complex_name TEXT NOT NULL REFERENCES complexes(name) ON DELETE CASCADE,
        cell_id INTEGER NOT NULL,
        rank INTEGER NOT NULL CHECK (rank > 0),
        attributes TEXT NOT NULL,
        PRIMARY KEY (complex_name, cell_id)
    )
    """,
    """
    CREATE TABLE memberships (
        complex_name TEXT NOT NULL,
        cell_id INTEGER NOT NULL,
        vertex_id INTEGER NOT NULL,
        PRIMARY KEY (complex_name, cell_id, vertex_id),
        FOREIGN KEY (complex_name, cell_id)
            REFERENCES cells(complex_name, cell_id) ON DELETE CASCADE,
        FOREIGN KEY (complex_name, vertex_id)
            REFERENCES vertices(complex_name, vertex_id) ON DELETE CASCADE
    )
    """,
)
_CELLS_AT_RANK = """
    SELECT complex_name, cell_id FROM cells
    WHERE complex_name = :name AND rank = :rank
"""
_CELLS_MATCHING_ANCHOR = """
    SELECT cell.complex_name, cell.cell_id
    FROM cells AS cell
    JOIN memberships AS member USING (complex_name, cell_id)
    JOIN vertices AS vertex USING (complex_name, vertex_id)
    LEFT JOIN temp.topodbx_query_labels AS anchor
        ON anchor.label = vertex.label AND anchor.support_id = 0
    WHERE cell.complex_name = :name AND cell.rank = :rank
    GROUP BY cell.complex_name, cell.cell_id
    HAVING {match}
"""
_SELECTED_CELLS = """
    WITH support_sizes AS (
        SELECT support_id, COUNT(*) AS size
        FROM temp.topodbx_query_labels
        GROUP BY support_id
        HAVING COUNT(*) > 1
    ),
    matches AS (
        SELECT wanted.support_id, member.cell_id
        FROM support_sizes AS requested
        JOIN temp.topodbx_query_labels AS wanted USING (support_id)
        JOIN vertices AS vertex
            ON vertex.complex_name = :name AND vertex.label = wanted.label
        JOIN memberships AS member USING (complex_name, vertex_id)
        GROUP BY wanted.support_id, member.cell_id, requested.size
        HAVING COUNT(*) = requested.size AND COUNT(*) = (
            SELECT COUNT(*) FROM memberships AS stored
            WHERE stored.complex_name = :name AND stored.cell_id = member.cell_id
        )
    )
    SELECT matches.support_id, cell.rank, cell.attributes
    FROM matches
    JOIN cells AS cell ON cell.complex_name = :name AND cell.cell_id = matches.cell_id
    ORDER BY cell.cell_id
"""
_COUNT_VERTEX_NEIGHBORS = """
    SELECT CASE WHEN anchor.vertex_id IS NOT NULL THEN (
        SELECT COUNT(DISTINCT neighbor.vertex_id)
        FROM memberships AS incident
        JOIN cells AS cell USING (complex_name, cell_id)
        JOIN memberships AS neighbor USING (complex_name, cell_id)
        WHERE incident.complex_name = anchor.complex_name
            AND incident.vertex_id = anchor.vertex_id
            AND cell.rank = :via_rank
            AND neighbor.vertex_id <> anchor.vertex_id
    ) END
    FROM complexes AS snapshot
    LEFT JOIN vertices AS anchor
        ON anchor.complex_name = snapshot.name AND anchor.label = :label
    WHERE snapshot.name = :name
"""


class SQLiteBackend:
    """Store combinatorial complexes in a SQLite file or in ``:memory:``."""

    def __init__(self, path: str | PathLike[str]) -> None:
        self._connection = sqlite3.connect(path, isolation_level=None)
        try:
            self._connection.execute("PRAGMA foreign_keys = ON")
            self._initialize()
        except BaseException:
            self._connection.close()
            raise

    def _initialize(self) -> None:
        connection = self._connection
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            (application_id,) = connection.execute("PRAGMA application_id").fetchone()
            (version,) = connection.execute("PRAGMA user_version").fetchone()
            if application_id == _APPLICATION_ID:
                if version != _SCHEMA_VERSION:
                    raise ValueError(
                        f"Unsupported TopoDBX SQLite schema version {version}"
                    )
                return

            has_schema = connection.execute(
                "SELECT 1 FROM sqlite_schema LIMIT 1"
            ).fetchone()
            if application_id or version or has_schema:
                raise ValueError("The SQLite database is not a TopoDBX database")

            for statement in _SCHEMA:
                connection.execute(statement)
            connection.execute(f"PRAGMA application_id = {_APPLICATION_ID}")
            connection.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")

    def save(self, name: str, complex_: CombinatorialComplex) -> None:
        """Atomically create or replace the named complex."""
        snapshot = capture(complex_)
        connection = self._connection
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("DELETE FROM complexes WHERE name = ?", (name,))
            connection.execute(
                "INSERT INTO complexes (name, graph_based, attributes) VALUES (?, ?, ?)",
                (name, snapshot.graph_based, snapshot.attributes),
            )
            connection.executemany(
                """INSERT INTO vertices (complex_name, vertex_id, label, attributes)
                VALUES (?, ?, ?, ?)""",
                (
                    (name, vertex_id, vertex.label, vertex.attributes)
                    for vertex_id, vertex in enumerate(snapshot.vertices)
                ),
            )
            connection.executemany(
                """INSERT INTO cells (complex_name, cell_id, rank, attributes)
                VALUES (?, ?, ?, ?)""",
                (
                    (name, cell_id, cell.rank, cell.attributes)
                    for cell_id, cell in enumerate(snapshot.cells)
                ),
            )
            connection.executemany(
                """INSERT INTO memberships (complex_name, cell_id, vertex_id)
                VALUES (?, ?, ?)""",
                (
                    (name, cell_id, vertex_id)
                    for cell_id, cell in enumerate(snapshot.cells)
                    for vertex_id in cell.vertices
                ),
            )

    def load(self, name: str) -> CombinatorialComplex:
        """Reconstruct the named complex, raising KeyError if it is absent."""
        connection = self._connection
        with connection:
            connection.execute("BEGIN")
            graph_based, attributes = self._snapshot_header(name)

            vertices = tuple(
                Vertex(label, attributes)
                for label, attributes in connection.execute(
                    """SELECT label, attributes FROM vertices
                    WHERE complex_name = ? ORDER BY vertex_id""",
                    (name,),
                )
            )
            memberships: dict[int, list[int]] = defaultdict(list)
            for cell_id, vertex_id in connection.execute(
                """SELECT cell_id, vertex_id FROM memberships
                WHERE complex_name = ? ORDER BY cell_id, vertex_id""",
                (name,),
            ):
                memberships[cell_id].append(vertex_id)
            cells = tuple(
                Cell(rank, tuple(memberships[cell_id]), attributes)
                for cell_id, rank, attributes in connection.execute(
                    """SELECT cell_id, rank, attributes FROM cells
                    WHERE complex_name = ? ORDER BY cell_id""",
                    (name,),
                )
            )

        return restore(Snapshot(graph_based, attributes, vertices, cells))

    def load_cells(
        self, name: str, cells: Iterable[Iterable[Label]]
    ) -> CombinatorialComplex:
        """Restore selected cells and their required vertices from one snapshot."""
        supports = encode_selection(cells)

        connection = self._connection
        with connection:
            connection.execute("BEGIN")
            graph_based, attributes = self._snapshot_header(name)
            self._stage_supports(supports)
            vertices = tuple(
                Vertex(label, vertex_attributes)
                for label, vertex_attributes in connection.execute(
                    """SELECT vertex.label, vertex.attributes
                    FROM vertices AS vertex
                    JOIN (SELECT DISTINCT label FROM temp.topodbx_query_labels) USING (label)
                    WHERE vertex.complex_name = ? ORDER BY vertex.vertex_id""",
                    (name,),
                )
            )
            # An exact match guarantees these labels are the stored membership.
            matches = (
                (supports[support_id], rank, cell_attributes)
                for support_id, rank, cell_attributes in connection.execute(
                    _SELECTED_CELLS, {"name": name}
                )
            )
            snapshot = snapshot_from_selection(
                graph_based, attributes, vertices, matches, supports
            )
            connection.execute("DROP TABLE temp.topodbx_query_labels")

        return restore(snapshot)

    def cells_at_rank(self, name: str, rank: int) -> set[frozenset[Label]]:
        """Return the member sets of stored cells at one rank."""
        validate_rank(rank)
        connection = self._connection
        with connection:
            connection.execute("BEGIN")
            self._require_snapshot(name)
            if rank == 0:
                return {
                    frozenset({decode_label(label)})
                    for (label,) in connection.execute(
                        "SELECT label FROM vertices WHERE complex_name = ?", (name,)
                    )
                }
            return self._cell_supports(_CELLS_AT_RANK, {"name": name, "rank": rank})

    def incident_cells(
        self, name: str, members: Iterable[Label], *, rank: int, to_rank: int
    ) -> set[frozenset[Label]]:
        """Return stored cells at another rank that contain or belong to this cell."""
        labels = encode_anchor(members, rank, to_rank)

        connection = self._connection
        with connection:
            connection.execute("BEGIN")
            self._require_snapshot(name)
            self._stage_supports((labels,))
            if rank == 0:
                reference = connection.execute(
                    "SELECT 1 FROM vertices WHERE complex_name = ? AND label = ?",
                    (name, next(iter(labels))),
                ).fetchone()
            else:
                reference = connection.execute(
                    _CELLS_MATCHING_ANCHOR.format(
                        match="COUNT(*) = :size AND COUNT(anchor.label) = :size"
                    )
                    + " LIMIT 1",
                    {"name": name, "rank": rank, "size": len(labels)},
                ).fetchone()
            if reference is None:
                raise KeyError((rank, frozenset(map(decode_label, labels))))

            if to_rank == 0:
                supports = {frozenset({decode_label(label)}) for label in labels}
            else:
                match = (
                    "COUNT(anchor.label) = :size"
                    if to_rank > rank
                    else "COUNT(anchor.label) = COUNT(*)"
                )
                supports = self._cell_supports(
                    _CELLS_MATCHING_ANCHOR.format(match=match),
                    {"name": name, "rank": to_rank, "size": len(labels)},
                )
            connection.execute("DROP TABLE temp.topodbx_query_labels")
            return supports

    def vertex_neighbor_count(self, name: str, vertex: Label, *, via_rank: int) -> int:
        """Count distinct neighbors through stored cells at a positive rank.

        An unknown snapshot or vertex raises KeyError.
        """
        validate_via_rank(via_rank)
        result = self._connection.execute(
            _COUNT_VERTEX_NEIGHBORS,
            {"name": name, "label": encode_label(vertex), "via_rank": via_rank},
        ).fetchone()
        if result is None:
            raise KeyError(name)
        (count,) = result
        if count is None:
            raise KeyError(vertex)
        return count

    def _snapshot_header(self, name: str) -> tuple[bool, str]:
        header = self._connection.execute(
            "SELECT graph_based, attributes FROM complexes WHERE name = ?", (name,)
        ).fetchone()
        if header is None:
            raise KeyError(name)
        graph_based, attributes = header
        return bool(graph_based), attributes

    def _stage_supports(self, supports: Iterable[frozenset[str]]) -> None:
        # Stage each label separately so large selections fit SQLite's parameter limit.
        self._connection.execute(
            """CREATE TEMP TABLE topodbx_query_labels (
                support_id INTEGER NOT NULL,
                label TEXT NOT NULL,
                PRIMARY KEY (label, support_id)
            )"""
        )
        self._connection.executemany(
            "INSERT INTO temp.topodbx_query_labels (support_id, label) VALUES (?, ?)",
            (
                (support_id, label)
                for support_id, members in enumerate(supports)
                for label in members
            ),
        )

    def _require_snapshot(self, name: str) -> None:
        if self._connection.execute(
            "SELECT 1 FROM complexes WHERE name = ?", (name,)
        ).fetchone() is None:
            raise KeyError(name)

    def _cell_supports(
        self, cell_query: str, parameters: dict[str, str | int]
    ) -> set[frozenset[Label]]:
        """Read member labels for the cells selected by an internal SQL query."""
        members: dict[int, set[Label]] = defaultdict(set)
        for cell_id, label in self._connection.execute(
            f"""SELECT cell.cell_id, vertex.label
            FROM ({cell_query}) AS cell
            JOIN memberships AS member USING (complex_name, cell_id)
            JOIN vertices AS vertex USING (complex_name, vertex_id)""",
            parameters,
        ):
            members[cell_id].add(decode_label(label))
        return {frozenset(labels) for labels in members.values()}

    def close(self) -> None:
        """Close the SQLite connection."""
        self._connection.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()
