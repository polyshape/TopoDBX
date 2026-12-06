"""MySQL storage for named combinatorial complexes."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from hashlib import sha256
from json import dumps, loads
from types import TracebackType
from typing import TYPE_CHECKING, Any, Self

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
    from mysql.connector.abstracts import MySQLCursorAbstract

_SCHEMA_MARKER = "TopoDBX MySQL schema v1"
_SCHEMA = {
    "complexes": """
        CREATE TABLE {complexes} (
            complex_id BIGINT NOT NULL AUTO_INCREMENT PRIMARY KEY,
            name VARCHAR(768) NOT NULL UNIQUE,
            graph_based BOOLEAN NOT NULL,
            attributes LONGTEXT NOT NULL
        )
    """,
    "vertices": """
        CREATE TABLE {vertices} (
            complex_id BIGINT NOT NULL,
            vertex_id BIGINT NOT NULL,
            label LONGTEXT NOT NULL,
            attributes LONGTEXT NOT NULL,
            PRIMARY KEY (complex_id, vertex_id),
            FOREIGN KEY (complex_id) REFERENCES {complexes} (complex_id) ON DELETE CASCADE
        )
    """,
    "cells": """
        CREATE TABLE {cells} (
            complex_id BIGINT NOT NULL,
            cell_id BIGINT NOT NULL,
            `rank` BIGINT NOT NULL CHECK (`rank` > 0),
            attributes LONGTEXT NOT NULL,
            PRIMARY KEY (complex_id, cell_id),
            FOREIGN KEY (complex_id) REFERENCES {complexes} (complex_id) ON DELETE CASCADE
        )
    """,
    "memberships": """
        CREATE TABLE {memberships} (
            complex_id BIGINT NOT NULL,
            cell_id BIGINT NOT NULL,
            vertex_id BIGINT NOT NULL,
            PRIMARY KEY (complex_id, cell_id, vertex_id),
            FOREIGN KEY (complex_id, cell_id)
                REFERENCES {cells} (complex_id, cell_id) ON DELETE CASCADE,
            FOREIGN KEY (complex_id, vertex_id)
                REFERENCES {vertices} (complex_id, vertex_id) ON DELETE CASCADE
        )
    """,
}
_TABLE_OPTIONS = (
    " ENGINE=InnoDB ROW_FORMAT=DYNAMIC DEFAULT CHARACTER SET=utf8mb4"
    f" COLLATE=utf8mb4_0900_bin COMMENT='{_SCHEMA_MARKER}'"
)
_FILTERED_VERTICES = """
    FROM {vertices} AS vertex
    JOIN JSON_TABLE(%s, '$[*]' COLUMNS (label LONGTEXT PATH '$')) AS wanted
        ON vertex.label = CAST(wanted.label AS BINARY)
    WHERE vertex.complex_id = %s
    ORDER BY vertex.vertex_id
"""
_CELLS_AT_RANK = """
    SELECT complex_id, cell_id FROM {cells}
    WHERE complex_id = %(complex_id)s AND `rank` = %(rank)s
"""
_CELL_MEMBERS_AT_RANK = """
    SELECT cell.complex_id, cell.cell_id, JSON_ARRAYAGG(membership.vertex_id) AS members
    FROM {cells} AS cell
    JOIN {memberships} AS membership USING (complex_id, cell_id)
    WHERE cell.complex_id = %(complex_id)s AND cell.`rank` = %(rank)s
    GROUP BY cell.complex_id, cell.cell_id
"""
_SELECTED_CELLS = """
    WITH requested AS (
        SELECT support_id, label
        FROM JSON_TABLE(%(supports)s, '$[*]' COLUMNS (
            support_id FOR ORDINALITY,
            NESTED PATH '$[*]' COLUMNS (label LONGTEXT PATH '$')
        )) AS labels
    ),
    support_sizes AS (
        SELECT support_id, COUNT(*) AS size FROM requested
        GROUP BY support_id HAVING COUNT(*) > 1
    ),
    matches AS (
        SELECT wanted.support_id, membership.cell_id
        FROM support_sizes AS sizes
        JOIN requested AS wanted USING (support_id)
        JOIN {vertices} AS vertex
            ON vertex.complex_id = %(complex_id)s
            AND vertex.label = CAST(wanted.label AS BINARY)
        JOIN {memberships} AS membership USING (complex_id, vertex_id)
        GROUP BY wanted.support_id, membership.cell_id, sizes.size
        HAVING COUNT(*) = sizes.size AND COUNT(*) = (
            SELECT COUNT(*) FROM {memberships} AS stored_membership
            WHERE stored_membership.complex_id = %(complex_id)s
                AND stored_membership.cell_id = membership.cell_id
        )
    )
    SELECT matches.support_id, cell.`rank`, cell.attributes
    FROM matches
    JOIN {cells} AS cell
        ON cell.complex_id = %(complex_id)s AND cell.cell_id = matches.cell_id
    ORDER BY cell.cell_id
"""
_COUNT_VERTEX_NEIGHBORS = """
    SELECT CASE WHEN anchor.vertex_id IS NOT NULL THEN (
        SELECT COUNT(DISTINCT neighbor.vertex_id)
        FROM {memberships} AS incident
        JOIN {cells} AS cell USING (complex_id, cell_id)
        JOIN {memberships} AS neighbor USING (complex_id, cell_id)
        WHERE incident.complex_id = anchor.complex_id
            AND incident.vertex_id = anchor.vertex_id
            AND cell.`rank` = %(via_rank)s
            AND neighbor.vertex_id <> anchor.vertex_id
    ) END
    FROM {complexes} AS snapshot
    LEFT JOIN {vertices} AS anchor
        ON anchor.complex_id = snapshot.complex_id AND anchor.label = CAST(%(label)s AS BINARY)
    WHERE snapshot.name = %(name)s
"""


class MySQLBackend:
    """Store snapshots in prefixed InnoDB tables in an existing MySQL database.

    Pass Connector/Python options such as ``user`` and ``unix_socket`` as keywords.
    TopoDBX manages transactions on the connection.
    """

    def __init__(
        self, database: str, *, table_prefix: str = "topodbx", **connect_options: Any
    ) -> None:
        try:
            from mysql import connector
        except ModuleNotFoundError as error:
            if error.name not in {"mysql", "mysql.connector"}:
                raise
            raise ModuleNotFoundError(
                "MySQLBackend requires the MySQL extra. Install 'topodbx[mysql]'.",
                name="mysql.connector",
            ) from error

        # Allow room for MySQL's generated foreign key names within its 64-character limit.
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,44}", table_prefix):
            raise ValueError(
                "MySQL table prefix must start with a lowercase letter and have at most "
                "45 lowercase letters, digits, or underscores"
            )
        names = {table: f"{table_prefix}_{table}" for table in _SCHEMA}
        self._tables = {table: f"`{name}`" for table, name in names.items()}
        connect_options["autocommit"] = True
        self._connection = connector.connect(database=database, **connect_options)
        try:
            self._initialize(database, table_prefix, names)
        except BaseException:
            self._connection.close()
            raise

    def _sql(self, statement: str) -> str:
        return statement.format_map(self._tables)

    def _initialize(
        self, database: str, table_prefix: str, names: dict[str, str]
    ) -> None:
        key = sha256(f"{database.casefold()}\0{table_prefix}".encode()).hexdigest()
        lock_name = f"topodbx:{key[:48]}"
        with self._connection.cursor(buffered=True) as cursor:
            cursor.execute(
                """SET SESSION sql_mode = CONCAT_WS(',', NULLIF(@@SESSION.sql_mode, ''),
                    'STRICT_ALL_TABLES'), SESSION foreign_key_checks = 1"""
            )
            cursor.execute("SELECT GET_LOCK(%s, 30)", (lock_name,))
            if cursor.fetchone() != (1,):
                raise TimeoutError(
                    "Could not acquire the TopoDBX MySQL table initialization lock"
                )
            try:
                cursor.execute(
                    """SELECT TABLE_NAME, TABLE_COMMENT, ENGINE FROM information_schema.TABLES
                    WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME IN (%s, %s, %s, %s)""",
                    tuple(names.values()),
                )
                existing = set()
                for name, marker, engine in cursor.fetchall():
                    if marker != _SCHEMA_MARKER or engine != "InnoDB":
                        raise ValueError(
                            f"MySQL table {name!r} is outside the TopoDBX format"
                        )
                    existing.add(name)

                if 0 < len(existing) < len(names):
                    for table, name in names.items():
                        if name in existing:
                            cursor.execute(
                                f"SELECT 1 FROM {self._tables[table]} LIMIT 1"
                            )
                            if cursor.fetchone() is not None:
                                raise ValueError(
                                    "The MySQL table set is incomplete and contains saved data"
                                )

                # Each DDL statement commits independently. Recognize compatible tables
                # and create missing ones so an interrupted initialization can be retried.
                for table, statement in _SCHEMA.items():
                    if names[table] not in existing:
                        cursor.execute(self._sql(statement) + _TABLE_OPTIONS)
            finally:
                cursor.execute("DO RELEASE_LOCK(%s)", (lock_name,))

    @contextmanager
    def _transaction(self, *, read_only: bool = False) -> Iterator[MySQLCursorAbstract]:
        connection = self._connection
        isolation = "REPEATABLE READ" if read_only else "READ COMMITTED"
        connection.start_transaction(isolation_level=isolation, readonly=read_only)
        try:
            with connection.cursor(buffered=True) as cursor:
                yield cursor
            connection.commit()
        except BaseException:
            connection.rollback()
            raise

    def save(self, name: str, complex_: CombinatorialComplex) -> None:
        """Atomically create or replace the named complex."""
        snapshot = capture(complex_)
        with self._transaction() as cursor:
            # Keep the header row locked while replacing its children.
            cursor.execute(
                self._sql(
                    """INSERT INTO {complexes} (name, graph_based, attributes)
                    VALUES (%s, %s, %s) AS incoming
                    ON DUPLICATE KEY UPDATE
                        graph_based = incoming.graph_based, attributes = incoming.attributes"""
                ),
                (name, snapshot.graph_based, snapshot.attributes),
            )
            cursor.execute(
                self._sql("SELECT complex_id FROM {complexes} WHERE name = %s"), (name,)
            )
            (complex_id,) = cursor.fetchone()
            cursor.execute(
                self._sql("DELETE FROM {cells} WHERE complex_id = %s"), (complex_id,)
            )
            cursor.execute(
                self._sql("DELETE FROM {vertices} WHERE complex_id = %s"), (complex_id,)
            )
            cursor.executemany(
                self._sql(
                    """INSERT INTO {vertices} (complex_id, vertex_id, label, attributes)
                    VALUES (%s, %s, %s, %s)"""
                ),
                [
                    (complex_id, vertex_id, vertex.label, vertex.attributes)
                    for vertex_id, vertex in enumerate(snapshot.vertices)
                ],
            )
            cursor.executemany(
                self._sql(
                    """INSERT INTO {cells} (complex_id, cell_id, `rank`, attributes)
                    VALUES (%s, %s, %s, %s)"""
                ),
                [
                    (complex_id, cell_id, cell.rank, cell.attributes)
                    for cell_id, cell in enumerate(snapshot.cells)
                ],
            )
            cursor.executemany(
                self._sql(
                    """INSERT INTO {memberships} (complex_id, cell_id, vertex_id)
                    VALUES (%s, %s, %s)"""
                ),
                [
                    (complex_id, cell_id, vertex_id)
                    for cell_id, cell in enumerate(snapshot.cells)
                    for vertex_id in cell.vertices
                ],
            )

    def load(self, name: str) -> CombinatorialComplex:
        """Reconstruct the named complex, raising KeyError if it is absent."""
        with self._transaction(read_only=True) as cursor:
            complex_id, graph_based, attributes = self._snapshot_header(cursor, name)
            cursor.execute(
                self._sql(
                    "SELECT label, attributes FROM {vertices} WHERE complex_id = %s ORDER BY vertex_id"
                ),
                (complex_id,),
            )
            vertices = tuple(Vertex(label, value) for label, value in cursor.fetchall())
            cursor.execute(
                self._sql(
                    "SELECT cell_id, vertex_id FROM {memberships} WHERE complex_id = %s ORDER BY cell_id, vertex_id"
                ),
                (complex_id,),
            )
            memberships: dict[int, list[int]] = defaultdict(list)
            for cell_id, vertex_id in cursor.fetchall():
                memberships[cell_id].append(vertex_id)
            cursor.execute(
                self._sql(
                    "SELECT cell_id, `rank`, attributes FROM {cells} WHERE complex_id = %s ORDER BY cell_id"
                ),
                (complex_id,),
            )
            cells = tuple(
                Cell(rank, tuple(memberships[cell_id]), value)
                for cell_id, rank, value in cursor.fetchall()
            )

        return restore(Snapshot(graph_based, attributes, vertices, cells))

    def cells_at_rank(self, name: str, rank: int) -> set[frozenset[Label]]:
        """Return the member sets of stored cells at one rank."""
        validate_rank(rank)
        with self._transaction(read_only=True) as cursor:
            complex_id = self._complex_id(cursor, name)
            if rank == 0:
                cursor.execute(
                    self._sql("SELECT label FROM {vertices} WHERE complex_id = %s"),
                    (complex_id,),
                )
                return {frozenset({decode_label(label)}) for (label,) in cursor.fetchall()}
            return self._cell_supports(
                cursor, _CELLS_AT_RANK, {"complex_id": complex_id, "rank": rank}
            )

    def incident_cells(
        self, name: str, members: Iterable[Label], *, rank: int, to_rank: int
    ) -> set[frozenset[Label]]:
        """Return containing cells at a higher rank or contained cells at a lower rank."""
        labels = encode_anchor(members, rank, to_rank)
        with self._transaction(read_only=True) as cursor:
            complex_id = self._complex_id(cursor, name)
            cursor.execute(
                self._sql("SELECT vertex.vertex_id " + _FILTERED_VERTICES),
                (dumps(list(labels)), complex_id),
            )
            positions = [vertex_id for (vertex_id,) in cursor.fetchall()]
            anchor = (rank, frozenset(map(decode_label, labels)))
            if len(positions) != len(labels):
                raise KeyError(anchor)

            parameters = {"complex_id": complex_id, "rank": rank, "anchor": dumps(positions)}
            if rank > 0:
                cursor.execute(
                    self._sql(
                        f"""SELECT 1 FROM ({_CELL_MEMBERS_AT_RANK}) AS candidate
                        WHERE JSON_LENGTH(members) = %(size)s
                            AND JSON_CONTAINS(members, %(anchor)s)
                        LIMIT 1"""
                    ),
                    {**parameters, "size": len(positions)},
                )
                if cursor.fetchone() is None:
                    raise KeyError(anchor)

            if to_rank == 0:
                return {frozenset({decode_label(label)}) for label in labels}
            contains = (
                "JSON_CONTAINS(members, %(anchor)s)"
                if to_rank > rank
                else "JSON_CONTAINS(%(anchor)s, members)"
            )
            matched = f"""
                SELECT complex_id, cell_id FROM ({_CELL_MEMBERS_AT_RANK}) AS candidate
                WHERE {contains}
            """
            return self._cell_supports(cursor, matched, {**parameters, "rank": to_rank})

    def load_cells(
        self, name: str, cells: Iterable[Iterable[Label]]
    ) -> CombinatorialComplex:
        """Restore selected cells and their required vertices from one snapshot."""
        supports = encode_selection(cells)
        with self._transaction(read_only=True) as cursor:
            complex_id, graph_based, attributes = self._snapshot_header(cursor, name)
            labels = {label for support in supports for label in support}
            cursor.execute(
                self._sql("SELECT vertex.label, vertex.attributes " + _FILTERED_VERTICES),
                (dumps(list(labels)), complex_id),
            )
            vertices = tuple(Vertex(label, value) for label, value in cursor.fetchall())
            cursor.execute(
                self._sql(_SELECTED_CELLS),
                {
                    "complex_id": complex_id,
                    "supports": dumps([list(support) for support in supports]),
                },
            )
            matches = (
                (supports[support_id - 1], rank, cell_attributes)
                for support_id, rank, cell_attributes in cursor.fetchall()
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
        with self._connection.cursor(buffered=True) as cursor:
            cursor.execute(
                self._sql(_COUNT_VERTEX_NEIGHBORS),
                {"name": name, "label": encode_label(vertex), "via_rank": via_rank},
            )
            result = cursor.fetchone()
        if result is None:
            raise KeyError(name)
        (count,) = result
        if count is None:
            raise KeyError(vertex)
        return count

    def _snapshot_header(
        self, cursor: MySQLCursorAbstract, name: str
    ) -> tuple[int, bool, str]:
        cursor.execute(
            self._sql(
                "SELECT complex_id, graph_based, attributes FROM {complexes} WHERE name = %s"
            ),
            (name,),
        )
        header = cursor.fetchone()
        if header is None:
            raise KeyError(name)
        complex_id, graph_based, attributes = header
        return complex_id, bool(graph_based), attributes

    def _complex_id(self, cursor: MySQLCursorAbstract, name: str) -> int:
        cursor.execute(
            self._sql("SELECT complex_id FROM {complexes} WHERE name = %s"), (name,)
        )
        row = cursor.fetchone()
        if row is None:
            raise KeyError(name)
        (complex_id,) = row
        return complex_id

    def _cell_supports(
        self, cursor: MySQLCursorAbstract, cell_query: str, parameters: dict[str, object]
    ) -> set[frozenset[Label]]:
        cursor.execute(
            self._sql(
                f"""SELECT JSON_ARRAYAGG(vertex.label)
                FROM ({cell_query}) AS cell
                JOIN {{memberships}} AS membership USING (complex_id, cell_id)
                JOIN {{vertices}} AS vertex USING (complex_id, vertex_id)
                GROUP BY cell.cell_id"""
            ),
            parameters,
        )
        return {frozenset(map(decode_label, loads(labels))) for (labels,) in cursor.fetchall()}

    def close(self) -> None:
        """Close the MySQL connection."""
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
