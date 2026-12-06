"""Neo4j storage for named combinatorial complexes."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from functools import partial
from types import TracebackType
from typing import TYPE_CHECKING, Self, TypeVar
from uuid import uuid4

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
    from neo4j import ManagedTransaction, Record

_ReadResult = TypeVar("_ReadResult")
_SCHEMA_VERSION = 1
_MATCH_SNAPSHOT = (
    "MATCH (snapshot:TopoDBXSnapshot {namespace: $namespace, name: $name})"
)
_MATCH_VERTICES = _MATCH_SNAPSHOT + """
    MATCH (snapshot)-[:TOPODBX_HAS_VERTEX]->(vertex:TopoDBXVertex)
"""
_CELL_SUPPORTS_AT_RANK = _MATCH_SNAPSHOT + """
    MATCH (snapshot)-[:TOPODBX_HAS_CELL]->(cell:TopoDBXCell {rank: $rank})
    MATCH (cell)-[:TOPODBX_MEMBER]->(vertex:TopoDBXVertex)<-[:TOPODBX_HAS_VERTEX]-(snapshot)
    WITH cell, collect(vertex.label) AS labels
"""
_SELECTED_CELLS = _MATCH_SNAPSHOT + """
    UNWIND $supports AS support
    MATCH (snapshot)-[:TOPODBX_HAS_VERTEX]->(first:TopoDBXVertex)
    WHERE first.label = support[0]
    MATCH (first)<-[:TOPODBX_MEMBER]-(cell:TopoDBXCell)<-[:TOPODBX_HAS_CELL]-(snapshot)
    MATCH (cell)-[:TOPODBX_MEMBER]->(vertex:TopoDBXVertex)<-[:TOPODBX_HAS_VERTEX]-(snapshot)
    WITH cell, support, collect(vertex.label) AS labels
    WHERE size(labels) = size(support) AND all(label IN support WHERE label IN labels)
    RETURN labels, cell.rank AS rank, cell.attributes AS attributes
    ORDER BY cell.position
"""
_COUNT_VERTEX_NEIGHBORS = _MATCH_SNAPSHOT + """
    MATCH (snapshot)-[:TOPODBX_HAS_VERTEX]->(anchor:TopoDBXVertex {label: $label})
    OPTIONAL MATCH
        (anchor)<-[:TOPODBX_MEMBER]-(cell:TopoDBXCell {rank: $via_rank})
            -[:TOPODBX_MEMBER]->(neighbor:TopoDBXVertex),
        (snapshot)-[:TOPODBX_HAS_CELL]->(cell),
        (snapshot)-[:TOPODBX_HAS_VERTEX]->(neighbor)
    WHERE neighbor <> anchor
    WITH anchor, count(DISTINCT neighbor) AS count
    RETURN count
"""


class Neo4jBackend:
    """Store snapshots as subgraphs in a namespace of an existing Neo4j database.

    Pass the Bolt URI and Neo4j credentials to select the server and account.
    The namespace groups snapshots independently of other graphs in the database.
    """

    def __init__(
        self,
        database: str,
        *,
        password: str,
        uri: str = "bolt://127.0.0.1:7687",
        username: str = "neo4j",
        namespace: str = "topodbx",
    ) -> None:
        try:
            from neo4j import GraphDatabase
        except ModuleNotFoundError as error:
            if error.name != "neo4j":
                raise
            raise ModuleNotFoundError(
                "Neo4jBackend requires the Neo4j extra. Install 'topodbx[neo4j]'.",
                name="neo4j",
            ) from error

        self._database = database
        self._namespace = namespace
        self._driver = GraphDatabase.driver(uri, auth=(username, password))
        try:
            self._initialize()
        except BaseException:
            self._driver.close()
            raise

    def _initialize(self) -> None:
        with self._driver.session(database=self._database) as session:
            session.run(
                """CREATE CONSTRAINT topodbx_snapshot_name IF NOT EXISTS
                FOR (snapshot:TopoDBXSnapshot)
                REQUIRE (snapshot.namespace, snapshot.name) IS UNIQUE"""
            ).consume()
            constraint = session.run(
                """SHOW CONSTRAINTS YIELD type, entityType, labelsOrTypes, properties
                WHERE entityType = 'NODE' AND labelsOrTypes = ['TopoDBXSnapshot']
                  AND properties = ['namespace', 'name']
                  AND type IN ['UNIQUENESS', 'NODE_PROPERTY_UNIQUENESS', 'NODE_KEY']
                RETURN count(*) AS matches"""
            ).single(strict=True)
            if not constraint["matches"]:
                raise ValueError(
                    "The Neo4j constraint for TopoDBX snapshot names is unavailable"
                )

    def save(self, name: str, complex_: CombinatorialComplex) -> None:
        """Atomically create or replace the named complex."""
        snapshot = capture(complex_)
        with self._driver.session(database=self._database) as session:
            session.execute_write(self._write_snapshot, name, snapshot, uuid4().hex)

    def _write_snapshot(
        self,
        transaction: ManagedTransaction,
        name: str,
        snapshot: Snapshot,
        generation: str,
    ) -> None:
        key = {"namespace": self._namespace, "name": name}
        # Changing the header takes a write lock that serializes replacements.
        header = transaction.run(
            """MERGE (snapshot:TopoDBXSnapshot {namespace: $namespace, name: $name})
            ON CREATE SET snapshot.version = $version
            SET snapshot.generation = $generation, snapshot.graph_based = $graph_based,
                snapshot.attributes = $attributes
            RETURN snapshot.version AS version""",
            **key,
            version=_SCHEMA_VERSION,
            generation=generation,
            graph_based=snapshot.graph_based,
            attributes=snapshot.attributes,
        ).single(strict=True)
        _check_version(header["version"])
        transaction.run(
            _MATCH_SNAPSHOT
            + """
            MATCH (snapshot)-[:TOPODBX_HAS_VERTEX|TOPODBX_HAS_CELL]->(record)
            WHERE record:TopoDBXVertex OR record:TopoDBXCell
            DETACH DELETE record""",
            **key,
        ).consume()
        transaction.run(
            _MATCH_SNAPSHOT
            + """
            UNWIND $vertices AS row
            CREATE (snapshot)-[:TOPODBX_HAS_VERTEX]->(:TopoDBXVertex {
                position: row.position, label: row.label, attributes: row.attributes
            })""",
            **key,
            vertices=[
                {
                    "position": position,
                    "label": vertex.label,
                    "attributes": vertex.attributes,
                }
                for position, vertex in enumerate(snapshot.vertices)
            ],
        ).consume()
        transaction.run(
            _MATCH_SNAPSHOT
            + """
            UNWIND $cells AS row
            CREATE (snapshot)-[:TOPODBX_HAS_CELL]->(cell:TopoDBXCell {
                position: row.position, rank: row.rank, attributes: row.attributes
            })
            WITH snapshot, cell, row
            UNWIND row.vertices AS position
            MATCH (snapshot)-[:TOPODBX_HAS_VERTEX]->(vertex:TopoDBXVertex {position: position})
            CREATE (cell)-[:TOPODBX_MEMBER]->(vertex)""",
            **key,
            cells=[
                {
                    "position": position,
                    "rank": cell.rank,
                    "attributes": cell.attributes,
                    "vertices": list(cell.vertices),
                }
                for position, cell in enumerate(snapshot.cells)
            ],
        ).consume()

    def load(self, name: str) -> CombinatorialComplex:
        """Reconstruct the named complex, raising KeyError if it is absent."""
        return restore(self._read(name, self._read_snapshot))

    def cells_at_rank(self, name: str, rank: int) -> set[frozenset[Label]]:
        """Return the member sets of stored cells at one rank."""
        validate_rank(rank)
        return self._read(name, partial(self._read_cells_at_rank, rank=rank))

    def incident_cells(
        self, name: str, members: Iterable[Label], *, rank: int, to_rank: int
    ) -> set[frozenset[Label]]:
        """Return containing cells at a higher rank or contained cells at a lower rank."""
        labels = list(encode_anchor(members, rank, to_rank))
        return self._read(
            name,
            partial(self._read_incident_cells, labels=labels, rank=rank, to_rank=to_rank),
        )

    def load_cells(
        self, name: str, cells: Iterable[Iterable[Label]]
    ) -> CombinatorialComplex:
        """Restore selected cells and their required vertices from one snapshot."""
        supports = encode_selection(cells)
        return restore(self._read(name, partial(self._read_selection, supports=supports)))

    def vertex_neighbor_count(self, name: str, vertex: Label, *, via_rank: int) -> int:
        """Count distinct neighbors through stored cells at a positive rank.

        An unknown snapshot or vertex raises KeyError.
        """
        validate_via_rank(via_rank)
        return self._read(
            name,
            partial(self._read_vertex_neighbor_count, label=encode_label(vertex), via_rank=via_rank),
        )

    def _read(
        self,
        name: str,
        reader: Callable[[ManagedTransaction, dict[str, str], Record], _ReadResult],
    ) -> _ReadResult:
        # A fresh graph can legitimately have no vertex or membership tokens yet.
        with self._driver.session(
            database=self._database,
            notifications_disabled_classifications=["UNRECOGNIZED"],
        ) as session:
            for _ in range(3):
                result = session.execute_read(self._read_consistently, name, reader)
                if result is not None:
                    return result
        raise RuntimeError(
            f"Neo4j snapshot {name!r} kept changing during the read. Retry the operation."
        )

    def _read_consistently(
        self,
        transaction: ManagedTransaction,
        name: str,
        reader: Callable[[ManagedTransaction, dict[str, str], Record], _ReadResult],
    ) -> _ReadResult | None:
        key = {"namespace": self._namespace, "name": name}
        header = transaction.run(
            _MATCH_SNAPSHOT
            + """
            RETURN snapshot.version AS version, snapshot.generation AS generation,
                   snapshot.graph_based AS graph_based, snapshot.attributes AS attributes""",
            **key,
        ).single()
        if header is None:
            raise KeyError(name)
        _check_version(header["version"])

        missing: KeyError | None = None
        result: _ReadResult | None
        try:
            result = reader(transaction, key, header)
        except KeyError as error:
            # A replacement may make an anchor or selected cell appear absent.
            missing = error
            result = None

        # Neo4j uses read-committed isolation, so a replacement can commit between queries.
        latest = transaction.run(
            _MATCH_SNAPSHOT + " RETURN snapshot.generation AS generation", **key
        ).single()
        if latest is None or latest["generation"] != header["generation"]:
            return None
        if missing is not None:
            raise missing
        return result

    def _read_snapshot(
        self, transaction: ManagedTransaction, key: dict[str, str], header: Record
    ) -> Snapshot:
        vertices = tuple(
            Vertex(row["label"], row["attributes"])
            for row in transaction.run(
                _MATCH_VERTICES
                + """
                RETURN vertex.label AS label, vertex.attributes AS attributes
                ORDER BY vertex.position""",
                **key,
            )
        )
        cells = tuple(
            Cell(row["rank"], tuple(row["vertices"]), row["attributes"])
            for row in transaction.run(
                _MATCH_SNAPSHOT
                + """
                MATCH (snapshot)-[:TOPODBX_HAS_CELL]->(cell:TopoDBXCell)
                OPTIONAL MATCH (cell)-[:TOPODBX_MEMBER]->(vertex:TopoDBXVertex)
                WITH cell, collect(vertex.position) AS vertices
                RETURN cell.rank AS rank, cell.attributes AS attributes, vertices
                ORDER BY cell.position""",
                **key,
            )
        )
        return Snapshot(header["graph_based"], header["attributes"], vertices, cells)

    def _read_cells_at_rank(
        self,
        transaction: ManagedTransaction,
        key: dict[str, str],
        _header: Record,
        *,
        rank: int,
    ) -> set[frozenset[Label]]:
        query = (
            _MATCH_VERTICES + " RETURN [vertex.label] AS labels"
            if rank == 0
            else _CELL_SUPPORTS_AT_RANK + " RETURN labels"
        )
        return {
            frozenset(map(decode_label, row["labels"]))
            for row in transaction.run(query, **key, rank=rank)
        }

    def _read_incident_cells(
        self,
        transaction: ManagedTransaction,
        key: dict[str, str],
        _header: Record,
        *,
        labels: list[str],
        rank: int,
        to_rank: int,
    ) -> set[frozenset[Label]]:
        if rank == 0:
            anchor = transaction.run(
                _MATCH_VERTICES + " WHERE vertex.label = $label RETURN 1 LIMIT 1",
                **key,
                label=labels[0],
            ).single()
        else:
            anchor = transaction.run(
                _CELL_SUPPORTS_AT_RANK
                + """
                WHERE size(labels) = size($anchor)
                    AND all(label IN $anchor WHERE label IN labels)
                RETURN 1 LIMIT 1""",
                **key,
                rank=rank,
                anchor=labels,
            ).single()
        if anchor is None:
            raise KeyError((rank, frozenset(map(decode_label, labels))))

        if to_rank == 0:
            return {frozenset({decode_label(label)}) for label in labels}
        match = (
            "WHERE all(label IN $anchor WHERE label IN labels)"
            if to_rank > rank
            else "WHERE all(label IN labels WHERE label IN $anchor)"
        )
        return {
            frozenset(map(decode_label, row["labels"]))
            for row in transaction.run(
                _CELL_SUPPORTS_AT_RANK + match + " RETURN labels",
                **key,
                rank=to_rank,
                anchor=labels,
            )
        }

    def _read_selection(
        self,
        transaction: ManagedTransaction,
        key: dict[str, str],
        header: Record,
        *,
        supports: list[frozenset[str]],
    ) -> Snapshot:
        vertices = tuple(
            Vertex(row["label"], row["attributes"])
            for row in transaction.run(
                _MATCH_VERTICES
                + """
                WHERE vertex.label IN $labels
                RETURN vertex.label AS label, vertex.attributes AS attributes
                ORDER BY vertex.position""",
                **key,
                labels=list({label for support in supports for label in support}),
            )
        )
        cells = (
            (frozenset(row["labels"]), row["rank"], row["attributes"])
            for row in transaction.run(
                _SELECTED_CELLS,
                **key,
                supports=[list(support) for support in supports if len(support) > 1],
            )
        )
        return snapshot_from_selection(
            header["graph_based"], header["attributes"], vertices, cells, supports
        )

    def _read_vertex_neighbor_count(
        self,
        transaction: ManagedTransaction,
        key: dict[str, str],
        _header: Record,
        *,
        label: str,
        via_rank: int,
    ) -> int:
        record = transaction.run(
            _COUNT_VERTEX_NEIGHBORS, **key, label=label, via_rank=via_rank
        ).single()
        if record is None:
            raise KeyError(decode_label(label))
        return record["count"]

    def close(self) -> None:
        """Close the Neo4j driver."""
        self._driver.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()


def _check_version(version: int | None) -> None:
    if version != _SCHEMA_VERSION:
        raise ValueError(f"Unsupported TopoDBX Neo4j snapshot version: {version!r}")
