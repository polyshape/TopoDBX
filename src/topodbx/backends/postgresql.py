"""PostgreSQL storage for named combinatorial complexes."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from types import TracebackType
from typing import TYPE_CHECKING, Self

from toponetx import CombinatorialComplex

from .._snapshot import Cell, Label, Snapshot, Vertex, capture, decode_label, encode_label, restore
from ._query import (
    encode_anchor,
    encode_selection,
    snapshot_from_selection,
    validate_rank,
    validate_via_rank,
)

if TYPE_CHECKING:
    from psycopg import Cursor
    from psycopg.sql import Composed

_SCHEMA_VERSION = 1
_SCHEMA_LOCK_NAMESPACE = 0x54444258  # TDBX
_TABLE_NAMES = {"metadata", "complexes", "vertices", "cells", "memberships"}
_SCHEMA = (
    "CREATE TABLE {schema}.metadata (version INTEGER PRIMARY KEY)",
    """
    CREATE TABLE {schema}.complexes (
        complex_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        name TEXT NOT NULL UNIQUE,
        graph_based BOOLEAN NOT NULL,
        attributes TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE {schema}.vertices (
        complex_id BIGINT NOT NULL REFERENCES {schema}.complexes ON DELETE CASCADE,
        vertex_id BIGINT NOT NULL,
        label TEXT NOT NULL,
        attributes TEXT NOT NULL,
        PRIMARY KEY (complex_id, vertex_id)
    )
    """,
    """
    CREATE TABLE {schema}.cells (
        complex_id BIGINT NOT NULL REFERENCES {schema}.complexes ON DELETE CASCADE,
        cell_id BIGINT NOT NULL,
        rank BIGINT NOT NULL CHECK (rank > 0),
        attributes TEXT NOT NULL,
        PRIMARY KEY (complex_id, cell_id)
    )
    """,
    """
    CREATE TABLE {schema}.memberships (
        complex_id BIGINT NOT NULL,
        cell_id BIGINT NOT NULL,
        vertex_id BIGINT NOT NULL,
        PRIMARY KEY (complex_id, cell_id, vertex_id),
        FOREIGN KEY (complex_id, cell_id)
            REFERENCES {schema}.cells ON DELETE CASCADE,
        FOREIGN KEY (complex_id, vertex_id)
            REFERENCES {schema}.vertices ON DELETE CASCADE
    )
    """,
)
_CELLS_AT_RANK = """
    SELECT complex_id, cell_id FROM {schema}.cells
    WHERE complex_id = %(complex_id)s AND rank = %(rank)s
"""
_CELL_MEMBERS_AT_RANK = """
    SELECT cell.complex_id, cell.cell_id,
           array_agg(member.vertex_id ORDER BY member.vertex_id) AS members
    FROM {schema}.cells AS cell
    JOIN {schema}.memberships AS member USING (complex_id, cell_id)
    WHERE cell.complex_id = %(complex_id)s AND cell.rank = %(rank)s
    GROUP BY cell.complex_id, cell.cell_id
"""
_SELECTED_CELLS = """
    WITH requested AS (
        SELECT support_id, label, jsonb_array_length(member_labels) AS size
        FROM jsonb_array_elements(%(supports)s::jsonb) WITH ORDINALITY
            AS selection(member_labels, support_id)
        CROSS JOIN LATERAL jsonb_array_elements_text(member_labels) AS member(label)
        WHERE jsonb_array_length(member_labels) > 1
    ),
    matches AS (
        SELECT wanted.support_id, member.cell_id
        FROM requested AS wanted
        JOIN {schema}.vertices AS vertex
            ON vertex.complex_id = %(complex_id)s AND vertex.label = wanted.label
        JOIN {schema}.memberships AS member USING (complex_id, vertex_id)
        GROUP BY wanted.support_id, member.cell_id, wanted.size
        HAVING COUNT(*) = wanted.size AND COUNT(*) = (
            SELECT COUNT(*) FROM {schema}.memberships AS stored
            WHERE stored.complex_id = %(complex_id)s AND stored.cell_id = member.cell_id
        )
    )
    SELECT matches.support_id, cell.rank, cell.attributes
    FROM matches
    JOIN {schema}.cells AS cell
        ON cell.complex_id = %(complex_id)s AND cell.cell_id = matches.cell_id
    ORDER BY cell.cell_id
"""
_COUNT_VERTEX_NEIGHBORS = """
    SELECT CASE WHEN anchor.vertex_id IS NOT NULL THEN (
        SELECT COUNT(DISTINCT neighbor.vertex_id)
        FROM {schema}.memberships AS incident
        JOIN {schema}.cells AS cell USING (complex_id, cell_id)
        JOIN {schema}.memberships AS neighbor USING (complex_id, cell_id)
        WHERE incident.complex_id = anchor.complex_id
            AND incident.vertex_id = anchor.vertex_id
            AND cell.rank = %(via_rank)s
            AND neighbor.vertex_id <> anchor.vertex_id
    ) END
    FROM {schema}.complexes AS snapshot
    LEFT JOIN {schema}.vertices AS anchor
        ON anchor.complex_id = snapshot.complex_id AND anchor.label = %(label)s
    WHERE snapshot.name = %(name)s
"""


class PostgreSQLBackend:
    """Store snapshots in a dedicated schema of an existing PostgreSQL database.

    ``conninfo`` supplies optional libpq connection parameters. The ``database``
    argument selects the database and defaults in libpq supply other settings.
    """

    def __init__(
        self, database: str, *, conninfo: str = "", schema: str = "topodbx"
    ) -> None:
        try:
            import psycopg
        except ModuleNotFoundError as error:
            if error.name != "psycopg":
                raise
            raise ModuleNotFoundError(
                "PostgreSQLBackend requires the PostgreSQL extra. Install 'topodbx[postgresql]'.",
                name="psycopg",
            ) from error

        if not schema or "\0" in schema:
            raise ValueError("PostgreSQL schema name must be a nonempty identifier")
        self._schema = schema
        self._connection = psycopg.connect(conninfo, dbname=database, autocommit=True)
        try:
            self._initialize()
        except BaseException:
            self._connection.close()
            raise

    def _sql(self, statement: str) -> Composed:
        from psycopg import sql

        return sql.SQL(statement).format(schema=sql.Identifier(self._schema))

    def _initialize(self) -> None:
        connection = self._connection
        with connection.transaction(), connection.cursor() as cursor:
            # Keep catalog checks current even if libpq sets a different default isolation level.
            cursor.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            (schema_as_identifier,) = cursor.execute(
                "SELECT %s::pg_catalog.name::text", (self._schema,)
            ).fetchone()
            if schema_as_identifier != self._schema:
                raise ValueError(
                    "PostgreSQL schema name exceeds the server's identifier limit"
                )

            # Serialize initialization when connections open the same schema concurrently.
            cursor.execute(
                "SELECT pg_catalog.pg_advisory_xact_lock(%s, pg_catalog.hashtext(%s))",
                (_SCHEMA_LOCK_NAMESPACE, self._schema),
            )
            exists = cursor.execute(
                "SELECT 1 FROM pg_catalog.pg_namespace WHERE nspname = %s",
                (self._schema,),
            ).fetchone()
            if exists:
                tables = {
                    table
                    for (table,) in cursor.execute(
                        """SELECT c.relname FROM pg_catalog.pg_class AS c
                        JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
                        WHERE n.nspname = %s AND c.relkind IN ('r', 'p')""",
                        (self._schema,),
                    )
                }
                if not _TABLE_NAMES.issubset(tables):
                    raise ValueError(
                        f"PostgreSQL schema {self._schema!r} is outside the TopoDBX format"
                    )
                versions = cursor.execute(
                    self._sql("SELECT version FROM {schema}.metadata")
                ).fetchall()
                if versions != [(_SCHEMA_VERSION,)]:
                    raise ValueError(
                        f"Unsupported TopoDBX PostgreSQL schema version: {versions!r}"
                    )
                return

            cursor.execute(self._sql("CREATE SCHEMA {schema}"))
            for statement in _SCHEMA:
                cursor.execute(self._sql(statement))
            cursor.execute(
                self._sql("INSERT INTO {schema}.metadata VALUES (%s)"),
                (_SCHEMA_VERSION,),
            )

    def save(self, name: str, complex_: CombinatorialComplex) -> None:
        """Atomically create or replace the named complex."""
        snapshot = capture(complex_)
        connection = self._connection
        with connection.transaction(), connection.cursor() as cursor:
            # The upsert locks the snapshot row until commit and serializes replacements.
            (complex_id,) = cursor.execute(
                self._sql(
                    """INSERT INTO {schema}.complexes (name, graph_based, attributes)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (name) DO UPDATE SET
                        graph_based = EXCLUDED.graph_based, attributes = EXCLUDED.attributes
                    RETURNING complex_id"""
                ),
                (name, snapshot.graph_based, snapshot.attributes),
            ).fetchone()
            for statement in (
                "DELETE FROM {schema}.cells WHERE complex_id = %s",
                "DELETE FROM {schema}.vertices WHERE complex_id = %s",
            ):
                cursor.execute(self._sql(statement), (complex_id,))
            cursor.executemany(
                self._sql(
                    """INSERT INTO {schema}.vertices (complex_id, vertex_id, label, attributes)
                    VALUES (%s, %s, %s, %s)"""
                ),
                (
                    (complex_id, vertex_id, vertex.label, vertex.attributes)
                    for vertex_id, vertex in enumerate(snapshot.vertices)
                ),
            )
            cursor.executemany(
                self._sql(
                    """INSERT INTO {schema}.cells (complex_id, cell_id, rank, attributes)
                    VALUES (%s, %s, %s, %s)"""
                ),
                (
                    (complex_id, cell_id, cell.rank, cell.attributes)
                    for cell_id, cell in enumerate(snapshot.cells)
                ),
            )
            cursor.executemany(
                self._sql(
                    """INSERT INTO {schema}.memberships (complex_id, cell_id, vertex_id)
                    VALUES (%s, %s, %s)"""
                ),
                (
                    (complex_id, cell_id, vertex_id)
                    for cell_id, cell in enumerate(snapshot.cells)
                    for vertex_id in cell.vertices
                ),
            )

    def load(self, name: str) -> CombinatorialComplex:
        """Reconstruct the named complex, raising KeyError if it is absent."""
        with self._read_cursor() as cursor:
            complex_id, graph_based, attributes = self._snapshot_header(cursor, name)
            vertices = tuple(
                Vertex(label, vertex_attributes)
                for label, vertex_attributes in cursor.execute(
                    self._sql(
                        """SELECT label, attributes FROM {schema}.vertices
                        WHERE complex_id = %s ORDER BY vertex_id"""
                    ),
                    (complex_id,),
                )
            )
            memberships: dict[int, list[int]] = defaultdict(list)
            for cell_id, vertex_id in cursor.execute(
                self._sql(
                    """SELECT cell_id, vertex_id FROM {schema}.memberships
                    WHERE complex_id = %s ORDER BY cell_id, vertex_id"""
                ),
                (complex_id,),
            ):
                memberships[cell_id].append(vertex_id)
            cells = tuple(
                Cell(rank, tuple(memberships[cell_id]), cell_attributes)
                for cell_id, rank, cell_attributes in cursor.execute(
                    self._sql(
                        """SELECT cell_id, rank, attributes FROM {schema}.cells
                        WHERE complex_id = %s ORDER BY cell_id"""
                    ),
                    (complex_id,),
                )
            )

        return restore(Snapshot(graph_based, attributes, vertices, cells))

    def cells_at_rank(self, name: str, rank: int) -> set[frozenset[Label]]:
        """Return the member sets of stored cells at one rank."""
        validate_rank(rank)
        with self._read_cursor() as cursor:
            complex_id = self._complex_id(cursor, name)
            if rank == 0:
                return {
                    frozenset({decode_label(label)})
                    for (label,) in cursor.execute(
                        self._sql("SELECT label FROM {schema}.vertices WHERE complex_id = %s"),
                        (complex_id,),
                    )
                }
            return self._cell_supports(
                cursor, _CELLS_AT_RANK, {"complex_id": complex_id, "rank": rank}
            )

    def incident_cells(
        self, name: str, members: Iterable[Label], *, rank: int, to_rank: int
    ) -> set[frozenset[Label]]:
        """Return containing cells at a higher rank or contained cells at a lower rank."""
        labels = encode_anchor(members, rank, to_rank)
        with self._read_cursor() as cursor:
            complex_id = self._complex_id(cursor, name)
            positions = [
                vertex_id
                for (vertex_id,) in cursor.execute(
                    self._sql(
                        """SELECT vertex_id FROM {schema}.vertices
                        WHERE complex_id = %s AND label = ANY(%s::text[])
                        ORDER BY vertex_id"""
                    ),
                    (complex_id, list(labels)),
                )
            ]
            anchor = (rank, frozenset(map(decode_label, labels)))
            if len(positions) != len(labels):
                raise KeyError(anchor)

            parameters = {"complex_id": complex_id, "rank": rank, "anchor": positions}
            if rank > 0 and cursor.execute(
                self._sql(
                    f"""SELECT 1 FROM ({_CELL_MEMBERS_AT_RANK}) AS candidate
                    WHERE members = %(anchor)s::bigint[] LIMIT 1"""
                ),
                parameters,
            ).fetchone() is None:
                raise KeyError(anchor)

            if to_rank == 0:
                return {frozenset({decode_label(label)}) for label in labels}
            operator = "@>" if to_rank > rank else "<@"
            matched = f"""
                SELECT complex_id, cell_id FROM ({_CELL_MEMBERS_AT_RANK}) AS candidate
                WHERE members {operator} %(anchor)s::bigint[]
            """
            return self._cell_supports(cursor, matched, {**parameters, "rank": to_rank})

    def load_cells(
        self, name: str, cells: Iterable[Iterable[Label]]
    ) -> CombinatorialComplex:
        """Restore selected cells and their required vertices from one snapshot."""
        from psycopg.types.json import Jsonb

        supports = encode_selection(cells)
        with self._read_cursor() as cursor:
            complex_id, graph_based, attributes = self._snapshot_header(cursor, name)
            vertices = tuple(
                Vertex(label, vertex_attributes)
                for label, vertex_attributes in cursor.execute(
                    self._sql(
                        """SELECT label, attributes FROM {schema}.vertices
                        WHERE complex_id = %s AND label = ANY(%s::text[])
                        ORDER BY vertex_id"""
                    ),
                    (complex_id, list({label for support in supports for label in support})),
                )
            )
            matches = (
                (supports[support_id - 1], rank, cell_attributes)
                for support_id, rank, cell_attributes in cursor.execute(
                    self._sql(_SELECTED_CELLS),
                    {
                        "complex_id": complex_id,
                        "supports": Jsonb([list(support) for support in supports]),
                    },
                )
            )
            snapshot = snapshot_from_selection(
                graph_based, attributes, vertices, matches, supports
            )

        return restore(snapshot)

    def vertex_neighbor_count(self, name: str, vertex: Label, *, via_rank: int) -> int:
        """Count distinct neighbors through stored cells at a positive rank.

        An unknown snapshot or vertex raises KeyError.
        """
        validate_via_rank(via_rank)
        with self._connection.cursor() as cursor:
            result = cursor.execute(
                self._sql(_COUNT_VERTEX_NEIGHBORS),
                {"name": name, "label": encode_label(vertex), "via_rank": via_rank},
            ).fetchone()
        if result is None:
            raise KeyError(name)
        (count,) = result
        if count is None:
            raise KeyError(vertex)
        return count

    @contextmanager
    def _read_cursor(self) -> Iterator[Cursor[tuple]]:
        connection = self._connection
        with connection.transaction(), connection.cursor() as cursor:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            yield cursor

    def _snapshot_header(self, cursor: Cursor[tuple], name: str) -> tuple[int, bool, str]:
        header = cursor.execute(
            self._sql(
                """SELECT complex_id, graph_based, attributes FROM {schema}.complexes
                WHERE name = %s"""
            ),
            (name,),
        ).fetchone()
        if header is None:
            raise KeyError(name)
        return header

    def _complex_id(self, cursor: Cursor[tuple], name: str) -> int:
        row = cursor.execute(
            self._sql("SELECT complex_id FROM {schema}.complexes WHERE name = %s"),
            (name,),
        ).fetchone()
        if row is None:
            raise KeyError(name)
        (complex_id,) = row
        return complex_id

    def _cell_supports(
        self, cursor: Cursor[tuple], cell_query: str, parameters: Mapping[str, object]
    ) -> set[frozenset[Label]]:
        rows = cursor.execute(
            self._sql(
                f"""SELECT array_agg(vertex.label)
                FROM ({cell_query}) AS cell
                JOIN {{schema}}.memberships AS member USING (complex_id, cell_id)
                JOIN {{schema}}.vertices AS vertex USING (complex_id, vertex_id)
                GROUP BY cell.cell_id"""
            ),
            parameters,
        )
        return {frozenset(map(decode_label, labels)) for (labels,) in rows}

    def close(self) -> None:
        """Close the PostgreSQL connection."""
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
