import sqlite3
import unittest
from contextlib import closing
from getpass import getuser
from itertools import combinations
from os import environ
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from toponetx import CombinatorialComplex

from examples.toponetx_roundtrip import tutorial_complex
from topodbx import (
    DuckDBBackend,
    MySQLBackend,
    Neo4jBackend,
    PostgreSQLBackend,
    SQLiteBackend,
    TypeDBBackend,
)
from topodbx.backends.duckdb import register_neighbor_count_udf

try:
    import duckdb
except ModuleNotFoundError as error:
    if error.name != "duckdb":
        raise
    duckdb = None


def incidence_entries(complex_, lower_rank, upper_rank):
    """Index nonzero incidence entries by the corresponding cell supports."""
    rows, columns, matrix = complex_.incidence_matrix(
        lower_rank, upper_rank, index=True
    )
    return {
        (lower, upper): matrix[row, column]
        for lower, row in rows.items()
        for upper, column in columns.items()
        if matrix[row, column]
    }


class RoundTripContract:
    def round_trip(self, original):
        with self.open_backend() as database:
            database.save("test", original)
        with self.open_backend() as database:
            return database.load("test")

    def test_tutorial_complex_survives_reopen(self):
        original = tutorial_complex()
        restored = self.round_trip(original)

        self.assertEqual(restored.ranks, [0, 1, 2])
        self.assertEqual(
            {next(iter(cell)) for cell in restored.skeleton(0)}, set(range(1, 7))
        )
        self.assertEqual(
            set(restored.skeleton(1)),
            {frozenset({1, 2}), frozenset({1, 3}), frozenset({2, 5})},
        )
        self.assertEqual(
            set(restored.skeleton(2)),
            {frozenset({1, 2, 3, 4}), frozenset({2, 4, 6})},
        )
        for lower_rank, upper_rank in combinations(restored.ranks, 2):
            with self.subTest(lower_rank=lower_rank, upper_rank=upper_rank):
                self.assertEqual(
                    incidence_entries(restored, lower_rank, upper_rank),
                    incidence_entries(original, lower_rank, upper_rank),
                )
        self.assertEqual(
            incidence_entries(restored, 1, 2),
            {
                (frozenset({1, 2}), frozenset({1, 2, 3, 4})): 1,
                (frozenset({1, 3}), frozenset({1, 2, 3, 4})): 1,
            },
        )

    def test_typed_labels_sparse_ranks_and_attributes(self):
        original = CombinatorialComplex(
            graph_based=True, metadata={"flags": [True, None]}
        )
        isolated = ("isolated", (1, "1"))
        isolated_support = frozenset({isolated})
        larger_support = frozenset({1, "1", "α"})
        smaller_support = frozenset({1, "1"})
        original.add_cell(isolated_support, rank=0, note="alone")
        original.cells[isolated_support].pop("weight")
        original.add_cell(smaller_support, rank=3, weight=2.5)
        original.add_cell(larger_support, rank=3, color="blue")
        original.cells[frozenset({1})].clear()
        original.cells[frozenset({"1"})]["name"] = "text label"

        restored = self.round_trip(original)

        self.assertTrue(restored.graph_based)
        self.assertEqual(restored.complex, original.complex)
        self.assertEqual(restored.ranks, [0, 3])
        self.assertEqual(set(restored.skeleton(0)), set(original.skeleton(0)))
        self.assertEqual(set(restored.skeleton(3)), {smaller_support, larger_support})
        for support in original.cells:
            self.assertEqual(restored.cells[support], original.cells[support])

    def test_empty_snapshot_and_missing_name(self):
        restored = self.round_trip(CombinatorialComplex())
        self.assertEqual(restored.ranks, [])
        with self.open_backend() as database, self.assertRaises(KeyError):
            database.load("missing")

    def test_named_snapshots_can_be_replaced_independently(self):
        with self.open_backend() as database:
            database.save("first", tutorial_complex())
            database.save("second", tutorial_complex())
            database.save("first", CombinatorialComplex())

        with self.open_backend() as database:
            self.assertEqual(database.load("first").ranks, [])
            self.assertEqual(database.load("second").shape, (6, 3, 2))

    def test_failed_write_rolls_back_replacement(self):
        original = tutorial_complex()
        replacement = CombinatorialComplex()
        # Rank conversion fails after replacement has changed the saved snapshot
        # inside each backend's write transaction.
        replacement.add_cell([7, 8], rank=2**63)

        with self.open_backend() as database:
            database.save("test", original)
            with self.assertRaises(self.rank_write_error):
                database.save("test", replacement)
            self.assertEqual(set(database.load("test").cells), set(original.cells))

        with self.open_backend() as database:
            restored = database.load("test")
        self.assertEqual(set(restored.cells), set(original.cells))
        self.assertEqual(restored.shape, (6, 3, 2))

    def test_attributes_that_would_change_type_are_rejected(self):
        original = CombinatorialComplex(metadata={"tuple": (1, 2)})
        with self.open_backend() as database:
            with self.assertRaisesRegex(TypeError, "JSON-compatible"):
                database.save("test", original)
            with self.assertRaises(KeyError):
                database.load("test")


class FileRoundTripContract(RoundTripContract):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.path = Path(directory) / self.filename

    def open_backend(self):
        return self.backend(self.path)


class CellQueryContract:
    def test_cells_and_incidence_match_toponetx_after_reopen(self):
        original = tutorial_complex()
        with self.open_backend() as database:
            database.save("tutorial", original)

        with self.open_backend() as database:
            for rank in original.ranks:
                with self.subTest(rank=rank):
                    self.assertEqual(
                        database.cells_at_rank("tutorial", rank),
                        set(original.skeleton(rank)),
                    )

            for lower, upper in combinations(original.ranks, 2):
                incidences = incidence_entries(original, lower, upper)
                for rank, to_rank, index in ((lower, upper, 0), (upper, lower, 1)):
                    for anchor in original.skeleton(rank):
                        with self.subTest(rank=rank, to_rank=to_rank, anchor=anchor):
                            self.assertEqual(
                                database.incident_cells(
                                    "tutorial", anchor, rank=rank, to_rank=to_rank
                                ),
                                {
                                    pair[1 - index]
                                    for pair in incidences
                                    if pair[index] == anchor
                                },
                            )

    def test_vertex_six_has_rank_two_incidence_without_a_rank_one_cell(self):
        with self.open_backend() as database:
            database.save("tutorial", tutorial_complex())

            self.assertEqual(
                database.incident_cells("tutorial", (6,), rank=0, to_rank=2),
                {frozenset({2, 4, 6})},
            )
            self.assertEqual(
                database.incident_cells("tutorial", (6,), rank=0, to_rank=1), set()
            )
            self.assertEqual(
                database.incident_cells("tutorial", (2, 4, 6), rank=2, to_rank=0),
                {frozenset({2}), frozenset({4}), frozenset({6})},
            )

    def test_queries_preserve_typed_labels_and_stay_within_the_snapshot(self):
        label = ("stop 'α'", (1, "1"))
        complex_ = CombinatorialComplex()
        complex_.add_cell([label, 1], rank=1)
        complex_.add_cell([label, 1, "1"], rank=3)
        other = CombinatorialComplex()
        other.add_cell([label, 1, "other"], rank=3)
        name = "transit 'α'"
        with self.open_backend() as database:
            database.save(name, complex_)
            database.save("other", other)

        with self.open_backend() as database:
            self.assertEqual(
                database.cells_at_rank(name, 0),
                {frozenset({label}), frozenset({1}), frozenset({"1"})},
            )
            self.assertEqual(
                database.incident_cells(name, iter([label]), rank=0, to_rank=3),
                {frozenset({label, 1, "1"})},
            )
            self.assertEqual(
                database.incident_cells(name, ("1",), rank=0, to_rank=1), set()
            )

    def test_queries_distinguish_missing_cells_from_empty_results(self):
        with self.open_backend() as database:
            database.save("tutorial", tutorial_complex())
            database.save("empty", CombinatorialComplex())

            self.assertEqual(database.cells_at_rank("empty", 0), set())
            self.assertEqual(database.cells_at_rank("tutorial", 3), set())
            with self.assertRaises(KeyError):
                database.cells_at_rank("missing", 0)
            with self.assertRaises(KeyError):
                database.incident_cells("missing", (6,), rank=0, to_rank=2)
            with self.assertRaises(KeyError):
                database.incident_cells("tutorial", (7,), rank=0, to_rank=2)
            with self.assertRaises(KeyError):
                database.incident_cells("tutorial", (1, 2), rank=2, to_rank=1)
            with self.assertRaises(KeyError):
                database.incident_cells("tutorial", (2, 4, 7), rank=2, to_rank=1)

            self.assertEqual(
                database.incident_cells("tutorial", (2, 5), rank=1, to_rank=2),
                set(),
            )

    def test_queries_reject_invalid_ranks_and_member_sets(self):
        with self.open_backend() as database:
            database.save("tutorial", tutorial_complex())

            for invalid_rank in (-1, True, 2**63):
                with self.subTest(rank=invalid_rank), self.assertRaises(ValueError):
                    database.cells_at_rank("tutorial", invalid_rank)
            with self.assertRaises(ValueError):
                database.incident_cells("tutorial", (1, 2), rank=1, to_rank=1)
            with self.assertRaises(ValueError):
                database.incident_cells("tutorial", (1, 2), rank=1, to_rank=-1)
            with self.assertRaises(ValueError):
                database.incident_cells("tutorial", (1, 2), rank=0, to_rank=2)
            with self.assertRaises(ValueError):
                database.incident_cells("tutorial", (6,), rank=1, to_rank=2)
            with self.assertRaises(TypeError):
                database.incident_cells("tutorial", "6", rank=0, to_rank=2)

    def test_selective_load_keeps_only_the_rank_two_cell_and_its_vertices(self):
        area = frozenset({2, 4, 6})
        vertices = {frozenset({2}), frozenset({4}), frozenset({6})}
        with self.open_backend() as database:
            database.save("tutorial", tutorial_complex())

        with self.open_backend() as database:
            matches = database.incident_cells("tutorial", (6,), rank=0, to_rank=2)
            selected = database.load_cells("tutorial", matches)

        self.assertEqual(selected.ranks, [0, 2])
        self.assertEqual(set(selected.cells), vertices | {area})
        self.assertEqual(
            incidence_entries(selected, 0, 2), {(vertex, area): 1 for vertex in vertices}
        )

    def test_selective_load_preserves_metadata_with_overlapping_selections(self):
        label = ("stop", (1, "1"))
        isolated = frozenset({("isolated", 2)})
        edge = frozenset({label, 1})
        area = frozenset({label, 1, "1"})
        original = CombinatorialComplex(graph_based=True, name="Transit")
        original.add_cell(isolated, rank=0, note="keep")
        original.add_cell(edge, rank=1, weight=2.5)
        original.add_cell([label, "1"], rank=1)
        original.add_cell(area, rank=3, category="area")
        original.cells[frozenset({1})].clear()
        other = CombinatorialComplex(name="Other")
        other.add_cell(area, rank=2, category="other")
        with self.open_backend() as database:
            database.save("transit", original)
            database.save("other", other)
            selected = database.load_cells("transit", iter((area, edge, isolated, area)))

        self.assertTrue(selected.graph_based)
        self.assertEqual(selected.complex, original.complex)
        self.assertEqual(selected.ranks, [0, 1, 3])
        self.assertEqual(
            set(selected.cells),
            {area, edge, isolated, *(frozenset({vertex}) for vertex in area)},
        )
        for support in selected.cells:
            self.assertEqual(selected.cells[support], original.cells[support])

    def test_selective_load_distinguishes_empty_and_missing_selections(self):
        original = tutorial_complex()
        original.complex["name"] = "Tutorial"
        with self.open_backend() as database:
            database.save("tutorial", original)
            empty = database.load_cells("tutorial", ())
            self.assertEqual(empty.ranks, [])
            self.assertEqual(empty.complex, original.complex)

            with self.assertRaises(KeyError):
                database.load_cells("missing", ())
            with self.assertRaises(KeyError):
                database.load_cells("tutorial", [(1, 2), (2, 4)])
            with self.assertRaises(KeyError):
                database.load_cells("tutorial", [(1, 2), (2, 4, 7)])
            with self.assertRaises(KeyError):
                database.load_cells("tutorial", [(7,)])
            with self.assertRaises(ValueError):
                database.load_cells("tutorial", [()])
            with self.assertRaises(TypeError):
                database.load_cells("tutorial", ["12"])
            self.assertEqual(
                set(database.load_cells("tutorial", [(6,)]).cells), {frozenset({6})}
            )


class NeighborCountContract:
    """Check that the database count agrees with TopoNetX and the public API."""

    def test_vertex_neighbor_count_matches_toponetx(self):
        original = tutorial_complex()
        with self.open_backend() as database:
            database.save("tutorial", original)

        rows, adjacency = original.adjacency_matrix(0, 2, index=True)
        row = rows[frozenset({6})]
        expected = adjacency[row : row + 1].count_nonzero()
        neighbors = {label for label, column in rows.items() if adjacency[row, column]}
        self.assertEqual(neighbors, {frozenset({2}), frozenset({4})})
        self.assertEqual(expected, 2)

        with self.open_backend() as first:
            self.assertEqual(first.vertex_neighbor_count("tutorial", 6, via_rank=2), expected)
            with self.open_backend() as second:
                self.assertEqual(
                    second.vertex_neighbor_count("tutorial", 6, via_rank=2), expected
                )
            self.assertEqual(first.vertex_neighbor_count("tutorial", 6, via_rank=2), expected)

    def test_neighbor_count_preserves_typed_labels_and_counts_each_neighbor_once(self):
        anchor = ("stop", 1)
        original = CombinatorialComplex()
        original.add_cell([anchor, 1, "1"], rank=2)
        original.add_cell([anchor, 1, "end"], rank=2)
        original.add_cell([anchor, "park"], rank=1)
        original.add_cell(["isolated"], rank=0)
        other = CombinatorialComplex()
        other.add_cell([anchor, "east", "west", "north", "south"], rank=2)

        with self.open_backend() as database:
            database.save("transit", original)
            database.save("other", other)
            self.assertEqual(database.vertex_neighbor_count("transit", anchor, via_rank=2), 3)
            self.assertEqual(database.vertex_neighbor_count("other", anchor, via_rank=2), 4)
            self.assertEqual(database.vertex_neighbor_count("transit", "1", via_rank=2), 2)
            self.assertEqual(database.vertex_neighbor_count("transit", anchor, via_rank=1), 1)
            self.assertEqual(database.vertex_neighbor_count("transit", "park", via_rank=2), 0)
            self.assertEqual(database.vertex_neighbor_count("transit", "isolated", via_rank=2), 0)
            self.assertEqual(database.vertex_neighbor_count("transit", anchor, via_rank=3), 0)
            for rank in (0, -1, True, 2.0, 2**63):
                with self.subTest(rank=rank), self.assertRaises(ValueError):
                    database.vertex_neighbor_count("transit", anchor, via_rank=rank)
            with self.assertRaises(KeyError) as missing_snapshot:
                database.vertex_neighbor_count("missing", anchor, via_rank=2)
            self.assertEqual(missing_snapshot.exception.args, ("missing",))
            with self.assertRaises(KeyError) as missing_vertex:
                database.vertex_neighbor_count("transit", "unknown", via_rank=2)
            self.assertEqual(missing_vertex.exception.args, ("unknown",))


class SQLiteRoundTripTests(
    NeighborCountContract, CellQueryContract, FileRoundTripContract, unittest.TestCase
):
    backend = SQLiteBackend
    filename = "topodbx.sqlite3"
    rank_write_error = OverflowError

    def test_unrelated_sqlite_file_is_preserved(self):
        with closing(sqlite3.connect(self.path)) as connection, connection:
            connection.execute("CREATE TABLE original (value TEXT)")
            connection.execute("INSERT INTO original VALUES ('keep')")
        with self.assertRaisesRegex(ValueError, "not a TopoDBX database"):
            SQLiteBackend(self.path)
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(
                connection.execute("SELECT value FROM original").fetchall(), [("keep",)]
            )
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone(), (0,))


@unittest.skipIf(duckdb is None, "DuckDB extra is not installed")
class DuckDBRoundTripTests(
    NeighborCountContract, CellQueryContract, FileRoundTripContract, unittest.TestCase
):
    backend = DuckDBBackend
    filename = "topodbx.duckdb"
    rank_write_error = duckdb.ConversionException if duckdb is not None else None

    def test_neighbor_count_udf_can_be_registered_for_sql(self):
        query = "SELECT topodbx_vertex_neighbor_count('6', 2, [['2', '4', '6']])"
        with duckdb.connect() as connection:
            with self.assertRaises(duckdb.CatalogException):
                connection.execute(query)
            register_neighbor_count_udf(connection)
            self.assertEqual(connection.execute(query).fetchall(), [(2,)])

    def test_other_duckdb_tables_are_preserved(self):
        with duckdb.connect(str(self.path)) as connection:
            connection.execute("CREATE TABLE original (value VARCHAR)")
            connection.execute("INSERT INTO original VALUES ('keep')")
        self.round_trip(tutorial_complex())
        with duckdb.connect(str(self.path)) as connection:
            self.assertEqual(
                connection.execute("SELECT value FROM original").fetchall(), [("keep",)]
            )

    def test_reserved_schema_is_preserved(self):
        with duckdb.connect(str(self.path)) as connection:
            connection.execute("CREATE SCHEMA topodbx")
            connection.execute("SET schema = 'topodbx'")
            connection.execute("CREATE TABLE original (value VARCHAR)")
            connection.execute("INSERT INTO original VALUES ('keep')")
        with self.assertRaisesRegex(ValueError, "already has a schema named topodbx"):
            DuckDBBackend(self.path)
        with duckdb.connect(str(self.path)) as connection:
            connection.execute("SET schema = 'topodbx'")
            self.assertEqual(
                connection.execute("SELECT value FROM original").fetchall(), [("keep",)]
            )


class RepeatableReadSelectionContract:
    """Keep reading the same snapshot if another connection replaces it."""

    def test_selective_load_reads_one_snapshot_during_replacement(self):
        area = frozenset({2, 4, 6})
        original = tutorial_complex()
        original.complex["name"] = "Before"
        original.cells[area]["status"] = "original"
        replacement = CombinatorialComplex(name="After")
        replacement.add_cell([4, 6], rank=1)

        with self.open_backend() as database, self.open_backend() as writer:
            database.save("test", original)
            read_header = database._snapshot_header

            def replace_after_header(cursor, name):
                header = read_header(cursor, name)
                writer.save(name, replacement)
                return header

            with patch.object(database, "_snapshot_header", side_effect=replace_after_header):
                selected = database.load_cells("test", [area])

            self.assertEqual(selected.complex["name"], "Before")
            self.assertEqual(selected.cells[area]["status"], "original")
            self.assertEqual(selected.ranks, [0, 2])
            with self.assertRaises(KeyError):
                database.load_cells("test", [area])


@unittest.skipUnless(
    environ.get("TOPODBX_TEST_TYPEDB_ADDRESS"),
    "Set TOPODBX_TEST_TYPEDB_ADDRESS to test TypeDB",
)
class TypeDBRoundTripTests(
    NeighborCountContract,
    CellQueryContract,
    RepeatableReadSelectionContract,
    RoundTripContract,
    unittest.TestCase,
):
    rank_write_error = OverflowError

    @classmethod
    def setUpClass(cls):
        from typedb.common.exception import TypeDBDriverException
        from typedb.driver import Credentials, DriverOptions, DriverTlsConfig, TypeDB

        cls.address = environ["TOPODBX_TEST_TYPEDB_ADDRESS"]
        cls.username = environ.get("TOPODBX_TYPEDB_USERNAME", "admin")
        cls.password = environ.get("TOPODBX_TYPEDB_PASSWORD", "password")
        try:
            cls.driver = cls.enterClassContext(
                TypeDB.driver(
                    cls.address,
                    Credentials(cls.username, cls.password),
                    DriverOptions(DriverTlsConfig.disabled()),
                )
            )
        except TypeDBDriverException as error:
            raise RuntimeError(
                f"TypeDB integration tests could not connect to {cls.address}. "
                "Start the server and check the test address and credentials. "
                "See Running tests in README.rst."
            ) from error

    def setUp(self):
        self.name = f"topodbx-test-{uuid4().hex}"
        self.driver.databases.create(self.name)
        self.addCleanup(self.driver.databases.get(self.name).delete)

    def open_backend(self):
        return TypeDBBackend(
            self.name,
            address=self.address,
            username=self.username,
            password=self.password,
        )

    def test_unrelated_typedb_database_is_preserved(self):
        from typedb.driver import TransactionType

        with self.driver.transaction(self.name, TransactionType.SCHEMA) as transaction:
            transaction.query("define entity original;").resolve()
            transaction.commit()
        original_schema = self.driver.databases.get(self.name).type_schema()
        with self.assertRaisesRegex(ValueError, "outside the TopoDBX format"):
            self.open_backend()
        self.assertEqual(
            self.driver.databases.get(self.name).type_schema(), original_schema
        )

    def test_snapshot_name_with_quotes_and_unicode(self):
        name = 'quote " and slash \\ with a newline\nα'
        with self.open_backend() as database:
            database.save(name, tutorial_complex())
        with self.open_backend() as database:
            self.assertEqual(database.load(name).shape, (6, 3, 2))


@unittest.skipUnless(
    environ.get("TOPODBX_TEST_POSTGRESQL_DSN"),
    "Set TOPODBX_TEST_POSTGRESQL_DSN to test PostgreSQL",
)
class PostgreSQLRoundTripTests(
    NeighborCountContract,
    CellQueryContract,
    RepeatableReadSelectionContract,
    RoundTripContract,
    unittest.TestCase,
):
    @classmethod
    def setUpClass(cls):
        import psycopg

        cls.conninfo = environ["TOPODBX_TEST_POSTGRESQL_DSN"]
        cls.rank_write_error = psycopg.errors.NumericValueOutOfRange
        try:
            cls.connection = cls.enterClassContext(
                psycopg.connect(cls.conninfo, autocommit=True)
            )
        except psycopg.OperationalError as error:
            raise RuntimeError(
                "PostgreSQL integration tests could not connect. "
                "Check the server and TOPODBX_TEST_POSTGRESQL_DSN. "
                "See Running tests in README.rst."
            ) from error
        cls.database = cls.connection.info.dbname
        (can_create,) = cls.connection.execute(
            "SELECT pg_catalog.has_database_privilege(current_database(), 'CREATE')"
        ).fetchone()
        if not can_create:
            raise RuntimeError(
                "The PostgreSQL test account needs CREATE on the test database"
            )

    def setUp(self):
        self.schema = f"topodbx_test_{uuid4().hex}"
        self.addCleanup(self.drop_schema)

    def drop_schema(self):
        from psycopg import sql

        self.connection.execute(
            sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
                sql.Identifier(self.schema)
            )
        )

    def open_backend(self):
        return PostgreSQLBackend(
            self.database, conninfo=self.conninfo, schema=self.schema
        )

    def test_existing_unrelated_schema_is_preserved(self):
        from psycopg import sql

        schema = sql.Identifier(self.schema)
        self.connection.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
        self.connection.execute(
            sql.SQL("CREATE TABLE {}.original (value TEXT)").format(schema)
        )
        self.connection.execute(
            sql.SQL("INSERT INTO {}.original VALUES (%s)").format(schema), ("keep",)
        )
        with self.assertRaisesRegex(ValueError, "outside the TopoDBX format"):
            self.open_backend()
        self.assertEqual(
            self.connection.execute(
                sql.SQL("SELECT value FROM {}.original").format(schema)
            ).fetchall(),
            [("keep",)],
        )


@unittest.skipUnless(
    environ.get("TOPODBX_TEST_MYSQL_DATABASE"),
    "Set TOPODBX_TEST_MYSQL_DATABASE to test MySQL",
)
class MySQLRoundTripTests(
    NeighborCountContract,
    CellQueryContract,
    RepeatableReadSelectionContract,
    RoundTripContract,
    unittest.TestCase,
):
    @classmethod
    def setUpClass(cls):
        from mysql import connector

        cls.database = environ["TOPODBX_TEST_MYSQL_DATABASE"]
        cls.options = {
            "user": environ.get("TOPODBX_MYSQL_USER", getuser()),
            "unix_socket": environ.get(
                "TOPODBX_MYSQL_SOCKET", "/var/run/mysqld/mysqld.sock"
            ),
            "password": environ.get("TOPODBX_MYSQL_PASSWORD", ""),
        }
        cls.rank_write_error = connector.DataError
        try:
            cls.connection = cls.enterClassContext(
                connector.connect(database=cls.database, autocommit=True, **cls.options)
            )
        except connector.Error as error:
            raise RuntimeError(
                "MySQL integration tests could not connect. Check the local socket, "
                "login, and TOPODBX_TEST_MYSQL_DATABASE. See Running tests in README.rst."
            ) from error

    def setUp(self):
        self.prefix = f"topodbx_test_{uuid4().hex}"
        self.addCleanup(self.drop_tables)

    def drop_tables(self):
        tables = ", ".join(
            f"`{self.prefix}_{suffix}`"
            for suffix in ("memberships", "cells", "vertices", "complexes")
        )
        with self.connection.cursor() as cursor:
            cursor.execute(f"DROP TABLE IF EXISTS {tables}")

    def open_backend(self):
        return MySQLBackend(self.database, table_prefix=self.prefix, **self.options)

    def test_queries_preserve_long_case_sensitive_labels(self):
        suffix = 'quote " slash \\ λ ' * 4000
        upper = "Stop " + suffix
        lower = "stop " + suffix
        area = frozenset({upper, 1})
        other_area = frozenset({lower, 2, 3})
        original = CombinatorialComplex()
        original.add_cell(area, rank=2)
        original.add_cell(other_area, rank=2)

        with self.open_backend() as database:
            database.save("transit", original)
            self.assertEqual(database.cells_at_rank("transit", 2), {area, other_area})
            self.assertEqual(
                database.incident_cells("transit", (upper,), rank=0, to_rank=2), {area}
            )
            self.assertEqual(database.vertex_neighbor_count("transit", upper, via_rank=2), 1)
            self.assertEqual(database.vertex_neighbor_count("transit", lower, via_rank=2), 2)
            selected = database.load_cells("transit", [area])
        self.assertEqual(set(selected.cells), {area, frozenset({upper}), frozenset({1})})

    def test_existing_unrelated_table_is_preserved(self):
        table = f"`{self.prefix}_vertices`"
        with self.connection.cursor() as cursor:
            cursor.execute(f"CREATE TABLE {table} (value VARCHAR(20)) ENGINE=InnoDB")
            cursor.execute(f"INSERT INTO {table} VALUES (%s)", ("keep",))
            with self.assertRaisesRegex(ValueError, "outside the TopoDBX format"):
                self.open_backend()
            cursor.execute(f"SELECT value FROM {table}")
            self.assertEqual(cursor.fetchall(), [("keep",)])

    def test_resumes_initialization_of_empty_tables(self):
        with self.open_backend():
            pass
        with self.connection.cursor() as cursor:
            cursor.execute(f"DROP TABLE `{self.prefix}_memberships`")
        self.assertEqual(self.round_trip(tutorial_complex()).shape, (6, 3, 2))

    def test_refuses_to_recreate_missing_tables_when_data_exists(self):
        with self.open_backend() as database:
            database.save("test", tutorial_complex())
        with self.connection.cursor() as cursor:
            cursor.execute(f"DROP TABLE `{self.prefix}_memberships`")
            with self.assertRaisesRegex(
                ValueError, "incomplete and contains saved data"
            ):
                self.open_backend()
            cursor.execute(f"SELECT name FROM `{self.prefix}_complexes`")
            self.assertEqual(cursor.fetchall(), [("test",)])

    def test_snapshot_names_keep_case_and_spaces(self):
        name = 'quote " and slash \\ with a newline\nα'
        with self.open_backend() as database:
            database.save(name, tutorial_complex())
            database.save(name.capitalize(), CombinatorialComplex())
            database.save(name + " ", CombinatorialComplex())
        with self.open_backend() as database:
            self.assertEqual(database.load(name).shape, (6, 3, 2))
            self.assertEqual(database.load(name.capitalize()).shape, ())
            self.assertEqual(database.load(name + " ").shape, ())


@unittest.skipUnless(
    environ.get("TOPODBX_TEST_NEO4J_DATABASE"),
    "Set TOPODBX_TEST_NEO4J_DATABASE to test Neo4j",
)
class Neo4jRoundTripTests(
    NeighborCountContract, CellQueryContract, RoundTripContract, unittest.TestCase
):
    rank_write_error = OverflowError

    @classmethod
    def setUpClass(cls):
        from neo4j import GraphDatabase
        from neo4j.exceptions import DriverError, Neo4jError

        cls.database = environ["TOPODBX_TEST_NEO4J_DATABASE"]
        cls.uri = environ.get("TOPODBX_NEO4J_URI", "bolt://127.0.0.1:7687")
        cls.username = environ.get("TOPODBX_NEO4J_USERNAME", "neo4j")
        cls.password = environ.get("TOPODBX_NEO4J_PASSWORD")
        if not cls.password:
            raise RuntimeError(
                "Set TOPODBX_NEO4J_PASSWORD to run the Neo4j integration tests"
            )
        try:
            cls.driver = cls.enterClassContext(
                GraphDatabase.driver(cls.uri, auth=(cls.username, cls.password))
            )
            cls.driver.execute_query("RETURN 1", database_=cls.database)
        except (DriverError, Neo4jError) as error:
            raise RuntimeError(
                "Neo4j integration tests could not connect. Check the Bolt URI, database, "
                "and credentials. See Running tests in README.rst."
            ) from error

    def setUp(self):
        self.namespace = f"topodbx_test_{uuid4().hex}"
        self.addCleanup(self.delete_namespace, self.namespace)

    def delete_namespace(self, namespace):
        self.driver.execute_query(
            """MATCH (snapshot:TopoDBXSnapshot {namespace: $namespace})
            OPTIONAL MATCH (snapshot)-[:TOPODBX_HAS_CELL|TOPODBX_HAS_VERTEX]->(record)
            DETACH DELETE record, snapshot""",
            namespace=namespace,
            database_=self.database,
        )

    def open_backend(self):
        return self.open_namespace(self.namespace)

    def open_namespace(self, namespace):
        return Neo4jBackend(
            self.database,
            uri=self.uri,
            username=self.username,
            password=self.password,
            namespace=namespace,
        )

    def test_namespaces_can_store_the_same_name_independently(self):
        other = f"topodbx_test_{uuid4().hex}"
        self.addCleanup(self.delete_namespace, other)
        with self.open_backend() as first, self.open_namespace(other) as second:
            first.save("test", tutorial_complex())
            second.save("test", CombinatorialComplex())
            self.assertEqual(first.load("test").shape, (6, 3, 2))
            self.assertEqual(second.load("test").shape, ())
            area = frozenset({2, 4, 6})
            self.assertEqual(
                first.incident_cells("test", (6,), rank=0, to_rank=2), {area}
            )
            self.assertEqual(second.cells_at_rank("test", 2), set())
            with self.assertRaises(KeyError):
                second.load_cells("test", [area])
            self.assertEqual(first.vertex_neighbor_count("test", 6, via_rank=2), 2)
            with self.assertRaises(KeyError):
                second.vertex_neighbor_count("test", 6, via_rank=2)

    def test_selective_load_retries_if_snapshot_is_replaced_during_read(self):
        area = frozenset({2, 4, 6})
        original = tutorial_complex()
        original.complex["name"] = "Before"
        replacement = tutorial_complex()
        replacement.complex["name"] = "After"
        replacement.cells[area]["status"] = "updated"
        with self.open_backend() as database, self.open_backend() as writer:
            database.save("test", original)
            read_selection = database._read_selection
            replaced = False

            def replace_after_header(transaction, key, header, *, supports):
                nonlocal replaced
                if not replaced:
                    writer.save("test", replacement)
                    replaced = True
                return read_selection(transaction, key, header, supports=supports)

            with patch.object(
                database, "_read_selection", side_effect=replace_after_header
            ) as reader:
                selected = database.load_cells("test", [area])

        self.assertEqual(reader.call_count, 2)
        self.assertEqual(selected.complex["name"], "After")
        self.assertEqual(selected.cells[area]["status"], "updated")

    def test_unsupported_snapshot_version_is_preserved(self):
        with self.open_backend() as database:
            self.driver.execute_query(
                """CREATE (:TopoDBXSnapshot {namespace: $namespace, name: 'test', version: 99})""",
                namespace=self.namespace,
                database_=self.database,
            )
            with self.assertRaisesRegex(
                ValueError, "Unsupported TopoDBX Neo4j snapshot version"
            ):
                database.save("test", tutorial_complex())
            with self.assertRaisesRegex(
                ValueError, "Unsupported TopoDBX Neo4j snapshot version"
            ):
                database.load("test")
            with self.assertRaisesRegex(
                ValueError, "Unsupported TopoDBX Neo4j snapshot version"
            ):
                database.cells_at_rank("test", 0)
            with self.assertRaisesRegex(
                ValueError, "Unsupported TopoDBX Neo4j snapshot version"
            ):
                database.load_cells("test", ())
            with self.assertRaisesRegex(
                ValueError, "Unsupported TopoDBX Neo4j snapshot version"
            ):
                database.vertex_neighbor_count("test", 6, via_rank=2)
        records, _, _ = self.driver.execute_query(
            """MATCH (snapshot:TopoDBXSnapshot {namespace: $namespace, name: 'test'})
            RETURN properties(snapshot) AS saved""",
            namespace=self.namespace,
            database_=self.database,
        )
        self.assertEqual(
            records[0]["saved"],
            {"namespace": self.namespace, "name": "test", "version": 99},
        )
