"""Save and reopen the combinatorial complex from the TopoNetX tutorial."""

import argparse
from getpass import getuser
from os import environ

from toponetx import CombinatorialComplex

from topodbx import (
    DuckDBBackend,
    MySQLBackend,
    Neo4jBackend,
    PostgreSQLBackend,
    SQLiteBackend,
    TypeDBBackend,
)


def tutorial_complex() -> CombinatorialComplex:
    """Build the six-vertex complex from the TopoNetX tutorial."""
    complex_ = CombinatorialComplex()
    complex_.add_cell([1, 2], rank=1)
    complex_.add_cell([1, 3], rank=1)
    complex_.add_cell([1, 2, 4, 3], rank=2)
    complex_.add_cell([2, 5], rank=1)
    complex_.add_cell([2, 6, 4], rank=2)
    return complex_


def rank_one_incidence(
    complex_: CombinatorialComplex,
) -> set[tuple[tuple[int, ...], tuple[int, ...]]]:
    """Return the labelled rank-1 to rank-2 incidences of this example."""
    row_indices, column_indices, matrix = complex_.incidence_matrix(1, 2, index=True)
    return {
        (tuple(sorted(lower)), tuple(sorted(upper)))
        for lower, row in row_indices.items()
        for upper, column in column_indices.items()
        if matrix[row, column]
    }


def check_round_trip(
    original: CombinatorialComplex,
    restored: CombinatorialComplex,
) -> set[tuple[tuple[int, ...], tuple[int, ...]]]:
    """Check that ranks, cell memberships, and incidence survive reopening."""
    if restored.ranks != original.ranks:
        raise RuntimeError("Ranks changed after reopening")
    for rank in original.ranks:
        if set(restored.skeleton(rank)) != set(original.skeleton(rank)):
            raise RuntimeError(f"Rank-{rank} cell memberships changed after reopening")

    incidences = rank_one_incidence(restored)
    if incidences != rank_one_incidence(original):
        raise RuntimeError("Rank-1 to rank-2 incidence changed after reopening")
    return incidences


def main() -> None:
    backends = {
        "sqlite": SQLiteBackend,
        "duckdb": DuckDBBackend,
        "typedb": TypeDBBackend,
        "postgresql": PostgreSQLBackend,
        "mysql": MySQLBackend,
        "neo4j": Neo4jBackend,
    }
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "database", help="Path to a database file or a database name on a server"
    )
    parser.add_argument("--backend", choices=backends, default="sqlite")
    args = parser.parse_args()
    backend = backends[args.backend]
    options = {}
    if args.backend == "typedb":
        options = {
            "address": environ.get("TOPODBX_TYPEDB_ADDRESS", "127.0.0.1:1729"),
            "username": environ.get("TOPODBX_TYPEDB_USERNAME", "admin"),
            "password": environ.get("TOPODBX_TYPEDB_PASSWORD", "password"),
        }

    elif args.backend == "postgresql":
        options = {"conninfo": environ.get("TOPODBX_POSTGRESQL_DSN", "")}

    elif args.backend == "mysql":
        options = {
            "user": environ.get("TOPODBX_MYSQL_USER", getuser()),
            "unix_socket": environ.get(
                "TOPODBX_MYSQL_SOCKET", "/var/run/mysqld/mysqld.sock"
            ),
            "password": environ.get("TOPODBX_MYSQL_PASSWORD", ""),
        }

    elif args.backend == "neo4j":
        password = environ.get("TOPODBX_NEO4J_PASSWORD")
        if not password:
            parser.error("set TOPODBX_NEO4J_PASSWORD before using Neo4j")
        options = {
            "uri": environ.get("TOPODBX_NEO4J_URI", "bolt://127.0.0.1:7687"),
            "username": environ.get("TOPODBX_NEO4J_USERNAME", "neo4j"),
            "password": password,
            "namespace": "tutorial_neo4j",
        }

    snapshot_name = "tutorial"
    original = tutorial_complex()
    with backend(args.database, **options) as database:
        database.save(snapshot_name, original)

    with backend(args.database, **options) as database:
        restored = database.load(snapshot_name)

    incidences = check_round_trip(original, restored)

    print(f"Reopened {args.database}")
    for rank in restored.ranks:
        print(f"Rank {rank}: {len(restored.skeleton(rank))} cells")
    print("Rank-1 to rank-2 incidence")
    for lower, upper in sorted(incidences):
        print(f"  {lower} is contained in {upper}")


if __name__ == "__main__":
    main()
