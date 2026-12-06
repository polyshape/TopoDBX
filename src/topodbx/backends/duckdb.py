"""DuckDB storage for named combinatorial complexes."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager, suppress
from os import PathLike
from types import TracebackType
from typing import TYPE_CHECKING, Self
from uuid import uuid4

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
from ..records import RankedCellRecord, VertexRecord, build_complex
from ._query import (
    encode_anchor,
    encode_selection,
    snapshot_from_selection,
    validate_rank,
    validate_via_rank,
)

if TYPE_CHECKING:
    from duckdb import DuckDBPyConnection

_SCHEMA_VERSION = 1
_NEIGHBOR_COUNT_UDF = "topodbx_vertex_neighbor_count"
# Snapshot positions are zero-based. DuckDB's list indexes start at one.
_CELLS_AT_RANK = """
    SELECT CASE WHEN $rank = 0 THEN
        list_transform(vertices, lambda vertex: [vertex.label])
    ELSE
        list_transform(
            list_filter(cells, lambda cell: cell.rank = $rank),
            lambda cell: list_transform(
                cell.vertices, lambda position: vertices[position + 1].label
            )
        )
    END
    FROM snapshots WHERE name = $name
"""
_INCIDENT_CELLS = """
    WITH stored AS (
        SELECT vertices, cells, list_transform(vertices, lambda vertex: vertex.label) AS labels
        FROM snapshots WHERE name = $name
    ),
    anchor AS (
        SELECT vertices, cells, list_transform(
            $members::VARCHAR[], lambda label: list_position(labels, label) - 1
        ) AS positions
        FROM stored
    ),
    checked AS (
        -- list_has_all ignores NULLs, so first verify every member was found.
        SELECT *, list_count(positions) = len(positions) AND (
            $rank = 0 OR len(list_filter(cells, lambda cell: cell.rank = $rank
                AND len(cell.vertices) = len(positions)
                AND list_has_all(cell.vertices, positions))) > 0
        ) AS anchor_exists
        FROM anchor
    )
    SELECT anchor_exists, CASE
        WHEN NOT anchor_exists THEN []::VARCHAR[][]
        WHEN $to_rank = 0 THEN
            list_transform(positions, lambda position: [vertices[position + 1].label])
        ELSE list_transform(
            list_filter(cells, lambda cell: cell.rank = $to_rank AND
                CASE WHEN $to_rank > $rank THEN list_has_all(cell.vertices, positions)
                     ELSE list_has_all(positions, cell.vertices)
                END),
            lambda cell: list_transform(
                cell.vertices, lambda position: vertices[position + 1].label
            )
        )
    END
    FROM checked
"""
_SELECTED_SNAPSHOT = """
    WITH stored AS (
        SELECT graph_based, attributes, vertices, cells,
               list_transform(vertices, lambda vertex: vertex.label) AS labels
        FROM snapshots WHERE name = $name
    ),
    requested AS (
        SELECT *, list_transform($supports::VARCHAR[][], lambda support:
            list_sort(list_transform(support, lambda label: list_position(labels, label) - 1))
        ) AS position_lists
        FROM stored
    ),
    known AS (
        SELECT *, list_filter(position_lists, lambda positions:
            list_count(positions) = len(positions)
        ) AS selected_supports
        FROM requested
    )
    SELECT graph_based, attributes,
           list_filter(vertices, lambda vertex: list_contains($labels::VARCHAR[], vertex.label)),
           -- The snapshot codec stores each cell's positions in ascending order.
           list_transform(
               list_filter(cells, lambda cell: list_contains(selected_supports, cell.vertices)),
               lambda cell: struct_pack(
                   rank := cell.rank,
                   attributes := cell.attributes,
                   labels := list_transform(cell.vertices, lambda position: labels[position + 1])
               )
           )
    FROM known
"""
_COUNT_VERTEX_NEIGHBORS = """
    WITH selected_snapshot AS (
        SELECT vertices, cells,
               list_position(
                   list_transform(vertices, lambda vertex: vertex.label), $label
               ) AS vertex_index
        FROM snapshots
        WHERE name = $name
    )
    SELECT {function}(
        vertices[vertex_index].label,
        $via_rank,
        list_transform(
            list_filter(cells, lambda cell: cell.rank = $via_rank
                AND list_contains(cell.vertices, vertex_index - 1)),
            lambda cell: list_transform(
                cell.vertices, lambda member_index: vertices[member_index + 1].label
            )
        )
    )
    FROM selected_snapshot
"""


def register_neighbor_count_udf(
    connection: DuckDBPyConnection, *, name: str = _NEIGHBOR_COUNT_UDF
) -> None:
    """Register the neighbor count SQL function, optionally under a custom name.

    The SQL function accepts an encoded vertex label, a positive rank, and
    the encoded member lists of cells at that rank.
    """
    from duckdb import list_type
    from duckdb.sqltypes import BIGINT, VARCHAR

    connection.create_function(
        name,
        _vertex_neighbor_count,
        [VARCHAR, BIGINT, list_type(list_type(VARCHAR))],
        BIGINT,
    )


def _vertex_neighbor_count(label: str, via_rank: int, supports: list[list[str]]) -> int:
    validate_via_rank(via_rank)
    vertex = decode_label(label)
    if not supports:
        return 0

    cells = [
        RankedCellRecord(via_rank, tuple(map(decode_label, support)))
        for support in supports
    ]
    members = {member for cell in cells for member in cell.members} | {vertex}
    complex_ = build_complex((VertexRecord(member) for member in members), cells)
    indices, adjacency = complex_.adjacency_matrix(0, via_rank, index=True)
    row = indices[frozenset({vertex})]
    return int(adjacency[row : row + 1].count_nonzero())


class DuckDBBackend:
    """Store combinatorial complexes in a DuckDB file or in ``:memory:``."""

    def __init__(self, path: str | PathLike[str]) -> None:
        try:
            import duckdb
        except ModuleNotFoundError as error:
            if error.name != "duckdb":
                raise
            raise ModuleNotFoundError(
                "DuckDBBackend requires the DuckDB extra. Install 'topodbx[duckdb]'.",
                name="duckdb",
            ) from error

        self._connection = duckdb.connect(str(path))
        self._neighbor_count_function: str | None = None
        try:
            self._initialize()
        except BaseException:
            self._connection.close()
            raise

    @contextmanager
    def _transaction(self) -> Iterator[DuckDBPyConnection]:
        from duckdb import TransactionException

        connection = self._connection
        connection.begin()
        try:
            yield connection
            connection.commit()
        except BaseException:
            # A failed commit may have already ended the transaction.
            with suppress(TransactionException):
                connection.rollback()
            raise

    def _initialize(self) -> None:
        with self._transaction() as connection:
            (schema_exists,) = connection.execute(
                """SELECT EXISTS (
                    SELECT 1 FROM information_schema.schemata
                    WHERE catalog_name = current_database() AND schema_name = 'topodbx'
                )"""
            ).fetchall()[0]
            if not schema_exists:
                connection.execute("CREATE SCHEMA topodbx")

            # Set the schema on this connection so a file named topodbx.duckdb
            # does not make two-part table names ambiguous.
            connection.execute("SET schema = 'topodbx'")
            if schema_exists:
                tables = connection.execute(
                    """SELECT table_name FROM information_schema.tables
                    WHERE table_catalog = current_database() AND table_schema = 'topodbx'
                    AND table_type = 'BASE TABLE'"""
                ).fetchall()
                if ("metadata",) not in tables or ("snapshots",) not in tables:
                    raise ValueError(
                        "The DuckDB database already has a schema named topodbx"
                    )
                versions = connection.execute("SELECT version FROM metadata").fetchall()
                if versions != [(_SCHEMA_VERSION,)]:
                    raise ValueError(
                        f"Unsupported TopoDBX DuckDB schema version: {versions!r}"
                    )
                return

            connection.execute("CREATE TABLE metadata (version INTEGER NOT NULL)")
            connection.execute("INSERT INTO metadata VALUES (?)", (_SCHEMA_VERSION,))
            connection.execute(
                """CREATE TABLE snapshots (
                    name VARCHAR PRIMARY KEY,
                    graph_based BOOLEAN NOT NULL,
                    attributes VARCHAR NOT NULL,
                    vertices STRUCT(label VARCHAR, attributes VARCHAR)[] NOT NULL,
                    cells STRUCT(rank BIGINT, vertices BIGINT[], attributes VARCHAR)[] NOT NULL
                )"""
            )

    def save(self, name: str, complex_: CombinatorialComplex) -> None:
        """Atomically create or replace the named complex."""
        snapshot = capture(complex_)
        vertices = [
            {"label": vertex.label, "attributes": vertex.attributes}
            for vertex in snapshot.vertices
        ]
        cells = [
            {
                "rank": cell.rank,
                "vertices": list(cell.vertices),
                "attributes": cell.attributes,
            }
            for cell in snapshot.cells
        ]
        with self._transaction() as connection:
            connection.execute("DELETE FROM snapshots WHERE name = ?", (name,))
            connection.execute(
                """INSERT INTO snapshots (name, graph_based, attributes, vertices, cells)
                VALUES (?, ?, ?, ?, ?)""",
                (name, snapshot.graph_based, snapshot.attributes, vertices, cells),
            )

    def load(self, name: str) -> CombinatorialComplex:
        """Reconstruct the named complex, raising KeyError if it is absent."""
        graph_based, attributes, vertices, cells = self._read_snapshot_row(
            """SELECT graph_based, attributes, vertices, cells FROM snapshots
            WHERE name = $name""",
            name,
        )
        return restore(
            Snapshot(
                graph_based,
                attributes,
                tuple(Vertex(**vertex) for vertex in vertices),
                tuple(
                    Cell(cell["rank"], tuple(cell["vertices"]), cell["attributes"])
                    for cell in cells
                ),
            )
        )

    def cells_at_rank(self, name: str, rank: int) -> set[frozenset[Label]]:
        """Return the member sets of stored cells at one rank."""
        validate_rank(rank)
        (supports,) = self._read_snapshot_row(_CELLS_AT_RANK, name, rank=rank)
        return {frozenset(map(decode_label, support)) for support in supports}

    def incident_cells(
        self, name: str, members: Iterable[Label], *, rank: int, to_rank: int
    ) -> set[frozenset[Label]]:
        """Return containing cells at a higher rank or contained cells at a lower rank."""
        labels = encode_anchor(members, rank, to_rank)
        found, supports = self._read_snapshot_row(
            _INCIDENT_CELLS, name, members=list(labels), rank=rank, to_rank=to_rank
        )
        if not found:
            raise KeyError((rank, frozenset(map(decode_label, labels))))
        return {frozenset(map(decode_label, support)) for support in supports}

    def load_cells(
        self, name: str, cells: Iterable[Iterable[Label]]
    ) -> CombinatorialComplex:
        """Restore selected cells and their required vertices from one snapshot."""
        supports = encode_selection(cells)
        graph_based, attributes, vertices, selected = self._read_snapshot_row(
            _SELECTED_SNAPSHOT,
            name,
            labels=list({label for support in supports for label in support}),
            supports=[list(support) for support in supports if len(support) > 1],
        )
        snapshot = snapshot_from_selection(
            graph_based,
            attributes,
            tuple(Vertex(**vertex) for vertex in vertices),
            (
                (frozenset(cell["labels"]), cell["rank"], cell["attributes"])
                for cell in selected
            ),
            supports,
        )
        return restore(snapshot)

    def vertex_neighbor_count(self, name: str, vertex: Label, *, via_rank: int) -> int:
        """Count distinct neighbors through stored cells at a positive rank.

        Calling this method enables the Python UDF on this connection. An
        unknown snapshot or vertex raises KeyError.
        """
        validate_via_rank(via_rank)
        label = encode_label(vertex)
        if self._neighbor_count_function is None:
            # Connections to the same database instance share a function catalog.
            function = f"{_NEIGHBOR_COUNT_UDF}_{uuid4().hex}"
            register_neighbor_count_udf(self._connection, name=function)
            self._neighbor_count_function = function

        (count,) = self._read_snapshot_row(
            _COUNT_VERTEX_NEIGHBORS.format(function=self._neighbor_count_function),
            name,
            label=label,
            via_rank=via_rank,
        )
        if count is None:
            raise KeyError(vertex)
        return count

    def _read_snapshot_row(self, query: str, name: str, **parameters: object) -> tuple:
        rows = self._connection.execute(query, {"name": name, **parameters}).fetchall()
        if not rows:
            raise KeyError(name)
        (row,) = rows
        return row

    def close(self) -> None:
        """Close the DuckDB connection."""
        try:
            if self._neighbor_count_function is not None:
                self._connection.remove_function(self._neighbor_count_function)
        finally:
            self._neighbor_count_function = None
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
