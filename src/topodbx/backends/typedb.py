"""TypeDB storage for named combinatorial complexes."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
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
    from typedb.driver import Transaction

_SCHEMA = """
define
attribute topodbx-name, value string;
attribute topodbx-graph-based, value boolean;
attribute topodbx-attributes, value string;
attribute topodbx-position, value integer;
attribute topodbx-label, value string;
attribute topodbx-rank, value integer;

entity topodbx-snapshot-v1,
    owns topodbx-name @key,
    owns topodbx-graph-based @card(1),
    owns topodbx-attributes @card(1);
entity topodbx-vertex,
    owns topodbx-name @card(1),
    owns topodbx-position @card(1),
    owns topodbx-label @card(1),
    owns topodbx-attributes @card(1),
    plays topodbx-membership:vertex;
entity topodbx-cell,
    owns topodbx-name @card(1),
    owns topodbx-position @card(1),
    owns topodbx-rank @card(1),
    owns topodbx-attributes @card(1),
    plays topodbx-membership:cell;
relation topodbx-membership,
    relates cell @card(1),
    relates vertex @card(1);
"""
_MATCH_VERTEX_LABEL = """
    given $name: string, $label: string;
    match $vertex isa topodbx-vertex, has topodbx-name == $name, has topodbx-label == $label;
"""
_MATCH_CELL_RANK = """
    match $cell isa topodbx-cell, has topodbx-name == $name, has topodbx-rank == $rank;
"""
_FETCH_CELL_MEMBERS = """
    $membership isa topodbx-membership, links (cell: $cell, vertex: $vertex);
    $vertex isa topodbx-vertex, has topodbx-name == $name, has topodbx-label $member_label;
    $cell has topodbx-position $position;
    fetch { "position": $position, "label": $member_label };
"""
_MATCH_CELL_SUPPORTS = """
    with fun member_count($cell: topodbx-cell) -> integer:
    match
        $cell has topodbx-name $snapshot_name;
        $membership isa topodbx-membership, links (cell: $cell, vertex: $vertex);
        $vertex isa topodbx-vertex, has topodbx-name $snapshot_name;
    return count($vertex);

    given $name: string, $label: string, $selection: integer, $size: integer;
    match
        $vertex isa topodbx-vertex, has topodbx-name == $name, has topodbx-label == $label;
        $cell isa topodbx-cell, has topodbx-name == $name;
        $membership isa topodbx-membership, links (cell: $cell, vertex: $vertex);
    reduce $matched = count($vertex) groupby $cell, $selection, $size;
    match
        $matched == $size;
        let $total = member_count($cell);
        $total == $size;
        $cell has topodbx-position $position, has topodbx-rank $rank;
"""
_COUNT_VERTEX_NEIGHBORS = """
    with fun neighbor_count($anchor: topodbx-vertex, $rank: integer) -> integer:
    match
        $anchor has topodbx-name $snapshot_name, has topodbx-label $anchor_label;
        $cell isa topodbx-cell, has topodbx-name $snapshot_name, has topodbx-rank == $rank;
        $incident isa topodbx-membership, links (cell: $cell, vertex: $anchor);
        $membership isa topodbx-membership, links (cell: $cell, vertex: $neighbor);
        $neighbor isa topodbx-vertex, has topodbx-name $snapshot_name, has topodbx-label $neighbor_label;
        $neighbor_label != $anchor_label;
    select $neighbor;
    distinct;
    return count($neighbor);

    given $name: string, $label: string, $rank: integer;
    match $vertex isa topodbx-vertex, has topodbx-name == $name, has topodbx-label == $label;
    let $count = neighbor_count($vertex, $rank);
    fetch { "count": $count };
"""


class TypeDBBackend:
    """Store snapshots in a dedicated TypeDB 3 database on a running server."""

    def __init__(
        self,
        database: str,
        *,
        address: str = "127.0.0.1:1729",
        username: str = "admin",
        password: str = "password",
        tls: bool = False,
    ) -> None:
        try:
            from typedb.driver import (
                Credentials,
                DriverOptions,
                DriverTlsConfig,
                TypeDB,
            )
        except ModuleNotFoundError as error:
            if error.name not in {"typedb", "typedb.driver"}:
                raise
            raise ModuleNotFoundError(
                "TypeDBBackend requires the TypeDB extra. Install 'topodbx[typedb]'.",
                name="typedb",
            ) from error

        tls_config = (
            DriverTlsConfig.enabled_with_native_root_ca()
            if tls
            else DriverTlsConfig.disabled()
        )
        self._database = database
        self._driver = TypeDB.driver(
            address, Credentials(username, password), DriverOptions(tls_config)
        )
        try:
            self._initialize()
        except BaseException:
            self._driver.close()
            raise

    def _initialize(self) -> None:
        from typedb.driver import TransactionType

        databases = self._driver.databases
        if not databases.contains(self._database):
            databases.create(self._database)

        schema = databases.get(self._database).type_schema().strip()
        if re.search(
            r"^\s*entity\s+topodbx-snapshot-v1(?=[\s,;])", schema, re.MULTILINE
        ):
            return
        if schema != "define":
            raise ValueError(
                "The TypeDB database already has a schema outside the TopoDBX format"
            )

        with self._driver.transaction(
            self._database, TransactionType.SCHEMA
        ) as transaction:
            transaction.query(_SCHEMA).resolve()
            transaction.commit()

    def save(self, name: str, complex_: CombinatorialComplex) -> None:
        """Atomically create or replace the named complex."""
        from typedb.driver import TransactionType, TypeDB

        snapshot = capture(complex_)
        concept = TypeDB.Concept
        name_value = concept.new_string(name)
        name_rows = [{"name": name_value}]

        with self._driver.transaction(
            self._database, TransactionType.WRITE
        ) as transaction:
            _write(
                transaction,
                """given $name: string;
                match $c isa topodbx-cell, has topodbx-name == $name;
                $m isa topodbx-membership, links (cell: $c);
                delete $m;""",
                name_rows,
            )
            _write(
                transaction,
                """given $name: string;
                match { $record isa topodbx-snapshot-v1; }
                    or { $record isa topodbx-vertex; }
                    or { $record isa topodbx-cell; };
                $record has topodbx-name == $name;
                delete $record;""",
                name_rows,
            )
            _write(
                transaction,
                """given $name: string, $graph_based: boolean, $attributes: string;
                insert $s isa topodbx-snapshot-v1, has topodbx-name == $name,
                    has topodbx-graph-based == $graph_based, has topodbx-attributes == $attributes;""",
                [
                    {
                        "name": name_value,
                        "graph_based": concept.new_boolean(snapshot.graph_based),
                        "attributes": concept.new_string(snapshot.attributes),
                    }
                ],
            )
            _write(
                transaction,
                """given $name: string, $position: integer, $label: string, $attributes: string;
                insert $v isa topodbx-vertex, has topodbx-name == $name,
                    has topodbx-position == $position, has topodbx-label == $label,
                    has topodbx-attributes == $attributes;""",
                [
                    {
                        "name": name_value,
                        "position": concept.new_integer(position),
                        "label": concept.new_string(vertex.label),
                        "attributes": concept.new_string(vertex.attributes),
                    }
                    for position, vertex in enumerate(snapshot.vertices)
                ],
            )
            _write(
                transaction,
                """given $name: string, $position: integer, $rank: integer, $attributes: string;
                insert $c isa topodbx-cell, has topodbx-name == $name,
                    has topodbx-position == $position, has topodbx-rank == $rank,
                    has topodbx-attributes == $attributes;""",
                [
                    {
                        "name": name_value,
                        "position": concept.new_integer(position),
                        "rank": concept.new_integer(cell.rank),
                        "attributes": concept.new_string(cell.attributes),
                    }
                    for position, cell in enumerate(snapshot.cells)
                ],
            )
            _write(
                transaction,
                """given $name: string, $cell_position: integer, $vertex_position: integer;
                match $c isa topodbx-cell, has topodbx-name == $name,
                    has topodbx-position == $cell_position;
                $v isa topodbx-vertex, has topodbx-name == $name,
                    has topodbx-position == $vertex_position;
                insert $m isa topodbx-membership, links (cell: $c, vertex: $v);""",
                [
                    {
                        "name": name_value,
                        "cell_position": concept.new_integer(position),
                        "vertex_position": concept.new_integer(vertex_position),
                    }
                    for position, cell in enumerate(snapshot.cells)
                    for vertex_position in cell.vertices
                ],
            )
            transaction.commit()

    def load(self, name: str) -> CombinatorialComplex:
        """Reconstruct the named complex, raising KeyError if it is absent."""
        name_rows = [_name_parameter(name)]
        with self._read_transaction() as transaction:
            header = self._snapshot_header(transaction, name)
            vertices = _fetch(
                transaction,
                """given $name: string;
                match $v isa topodbx-vertex, has topodbx-name == $name,
                    has topodbx-position $position, has topodbx-label $label,
                    has topodbx-attributes $attributes;
                sort $position;
                fetch { "label": $label, "attributes": $attributes };""",
                name_rows,
            )
            cells = _fetch(
                transaction,
                """given $name: string;
                match $c isa topodbx-cell, has topodbx-name == $name,
                    has topodbx-position $position, has topodbx-rank $rank,
                    has topodbx-attributes $attributes;
                sort $position;
                fetch { "position": $position, "rank": $rank, "attributes": $attributes };""",
                name_rows,
            )
            memberships: dict[int, list[int]] = defaultdict(list)
            for row in _fetch(
                transaction,
                """given $name: string;
                match $c isa topodbx-cell, has topodbx-name == $name,
                    has topodbx-position $cell_position;
                $v isa topodbx-vertex, has topodbx-name == $name,
                    has topodbx-position $vertex_position;
                $m isa topodbx-membership, links (cell: $c, vertex: $v);
                fetch { "cell": $cell_position, "vertex": $vertex_position };""",
                name_rows,
            ):
                memberships[row["cell"]].append(row["vertex"])

        return restore(
            Snapshot(
                header["graph_based"],
                header["attributes"],
                tuple(Vertex(row["label"], row["attributes"]) for row in vertices),
                tuple(
                    Cell(
                        row["rank"],
                        tuple(memberships[row["position"]]),
                        row["attributes"],
                    )
                    for row in cells
                ),
            )
        )

    def cells_at_rank(self, name: str, rank: int) -> set[frozenset[Label]]:
        """Return the member sets of stored cells at one rank."""
        from typedb.driver import TypeDB

        validate_rank(rank)
        name_parameter = _name_parameter(name)
        with self._read_transaction() as transaction:
            self._require_snapshot(transaction, name)
            if rank == 0:
                vertices = _fetch(
                    transaction,
                    """given $name: string;
                    match $v isa topodbx-vertex, has topodbx-name == $name, has topodbx-label $label;
                    fetch { "label": $label };""",
                    [name_parameter],
                )
                return {frozenset({decode_label(row["label"])}) for row in vertices}
            return _cell_supports(
                transaction,
                "given $name: string, $rank: integer;" + _MATCH_CELL_RANK,
                {**name_parameter, "rank": TypeDB.Concept.new_integer(rank)},
            )

    def incident_cells(
        self, name: str, members: Iterable[Label], *, rank: int, to_rank: int
    ) -> set[frozenset[Label]]:
        """Return containing cells at a higher rank or contained cells at a lower rank."""
        from typedb.driver import TypeDB

        labels = encode_anchor(members, rank, to_rank)
        name_parameter = _name_parameter(name)
        concept = TypeDB.Concept
        parameters = {**name_parameter, "rank": concept.new_integer(to_rank)}
        with self._read_transaction() as transaction:
            self._require_snapshot(transaction, name)
            if rank == 0:
                label = concept.new_string(next(iter(labels)))
                if not _fetch(
                    transaction,
                    _MATCH_VERTEX_LABEL + 'fetch { "label": $label };',
                    [{**name_parameter, "label": label}],
                ):
                    raise KeyError((rank, frozenset(map(decode_label, labels))))
                return _cell_supports(
                    transaction,
                    "given $name: string, $rank: integer, $label: string;"
                    + _MATCH_CELL_RANK
                    + """
                    $anchor isa topodbx-vertex, has topodbx-name == $name, has topodbx-label == $label;
                    $incidence isa topodbx-membership, links (cell: $cell, vertex: $anchor);
                    """,
                    {**parameters, "label": label},
                )

            matches = _fetch(
                transaction,
                _MATCH_CELL_SUPPORTS + 'fetch { "position": $position, "rank": $rank };',
                _support_rows(name_parameter, (labels,)),
            )
            anchor = next((row for row in matches if row["rank"] == rank), None)
            if anchor is None:
                raise KeyError((rank, frozenset(map(decode_label, labels))))
            if to_rank == 0:
                return {frozenset({decode_label(label)}) for label in labels}

            smaller, larger = ("anchor", "cell") if to_rank > rank else ("cell", "anchor")
            return _cell_supports(
                transaction,
                "given $name: string, $rank: integer, $anchor_position: integer;"
                + _MATCH_CELL_RANK
                + f"""
                $anchor isa topodbx-cell, has topodbx-name == $name,
                    has topodbx-position == $anchor_position;
                not {{
                    $edge isa topodbx-membership, links (cell: ${smaller}, vertex: $member);
                    $member isa topodbx-vertex, has topodbx-name == $name;
                    not {{ $present isa topodbx-membership, links (cell: ${larger}, vertex: $member); }};
                }};
                """,
                {**parameters, "anchor_position": concept.new_integer(anchor["position"])},
            )

    def load_cells(
        self, name: str, cells: Iterable[Iterable[Label]]
    ) -> CombinatorialComplex:
        """Restore selected cells and their required vertices from one snapshot."""
        from typedb.driver import TypeDB

        supports = encode_selection(cells)
        name_parameter = _name_parameter(name)
        with self._read_transaction() as transaction:
            header = self._snapshot_header(transaction, name)
            vertices = tuple(
                Vertex(row["label"], row["attributes"])
                for row in _fetch(
                    transaction,
                    _MATCH_VERTEX_LABEL
                    + """
                    $vertex has topodbx-position $position, has topodbx-attributes $attributes;
                    sort $position;
                    fetch { "label": $label, "attributes": $attributes };
                    """,
                    [
                        {**name_parameter, "label": TypeDB.Concept.new_string(label)}
                        for label in {label for support in supports for label in support}
                    ],
                )
            )
            matches = (
                (supports[row["selection"]], row["rank"], row["attributes"])
                for row in _fetch(
                    transaction,
                    _MATCH_CELL_SUPPORTS
                    + """
                    $cell has topodbx-attributes $attributes;
                    sort $position;
                    fetch { "selection": $selection, "rank": $rank, "attributes": $attributes };
                    """,
                    _support_rows(name_parameter, supports),
                )
            )
            snapshot = snapshot_from_selection(
                header["graph_based"], header["attributes"], vertices, matches, supports
            )

        return restore(snapshot)

    def vertex_neighbor_count(self, name: str, vertex: Label, *, via_rank: int) -> int:
        """Count distinct neighbors through stored cells at a positive rank.

        An unknown snapshot or vertex raises KeyError.
        """
        from typedb.driver import TypeDB

        validate_via_rank(via_rank)
        parameters = {
            **_name_parameter(name),
            "label": TypeDB.Concept.new_string(encode_label(vertex)),
            "rank": TypeDB.Concept.new_integer(via_rank),
        }
        with self._read_transaction() as transaction:
            self._require_snapshot(transaction, name)
            counts = _fetch(transaction, _COUNT_VERTEX_NEIGHBORS, [parameters])
            if not counts:
                raise KeyError(vertex)
            return counts[0]["count"]

    def _read_transaction(self) -> Transaction:
        from typedb.driver import TransactionType

        return self._driver.transaction(self._database, TransactionType.READ)

    def _snapshot_header(self, transaction: Transaction, name: str) -> dict[str, Any]:
        headers = _fetch(
            transaction,
            """given $name: string;
            match $s isa topodbx-snapshot-v1, has topodbx-name == $name,
                has topodbx-graph-based $graph_based, has topodbx-attributes $attributes;
            fetch { "graph_based": $graph_based, "attributes": $attributes };""",
            [_name_parameter(name)],
        )
        if not headers:
            raise KeyError(name)
        return headers[0]

    def _require_snapshot(self, transaction: Transaction, name: str) -> None:
        if not _fetch(
            transaction,
            """given $name: string;
            match $s isa topodbx-snapshot-v1, has topodbx-name == $name;
            fetch { "name": $name };""",
            [_name_parameter(name)],
        ):
            raise KeyError(name)

    def close(self) -> None:
        """Close the TypeDB driver connection."""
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


def _write(transaction: Transaction, query: str, rows: list[dict[str, Any]]) -> None:
    if rows:
        result = transaction.query(query, given_rows=rows).resolve()
        for _ in result.as_concept_rows():
            pass


def _fetch(
    transaction: Transaction, query: str, rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    if not rows:
        return []
    return list(
        transaction.query(query, given_rows=rows).resolve().as_concept_documents()
    )


def _name_parameter(name: str) -> dict[str, Any]:
    from typedb.driver import TypeDB

    return {"name": TypeDB.Concept.new_string(name)}


def _support_rows(
    name_parameter: dict[str, Any], supports: Iterable[frozenset[str]]
) -> list[dict[str, Any]]:
    from typedb.driver import TypeDB

    concept = TypeDB.Concept
    rows = []
    for selection, support in enumerate(supports):
        if len(support) > 1:
            parameters = {
                **name_parameter,
                "selection": concept.new_integer(selection),
                "size": concept.new_integer(len(support)),
            }
            rows.extend(
                {**parameters, "label": concept.new_string(label)} for label in support
            )
    return rows


def _cell_supports(
    transaction: Transaction, query: str, parameters: dict[str, Any]
) -> set[frozenset[Label]]:
    members: dict[int, set[Label]] = defaultdict(set)
    for row in _fetch(transaction, query + _FETCH_CELL_MEMBERS, [parameters]):
        members[row["position"]].add(decode_label(row["label"]))
    return {frozenset(labels) for labels in members.values()}
