import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from examples.import_transit import import_transit_source, service_areas_for_segment
from topodbx import RankedCellRecord, VertexRecord, build_complex


class BuildComplexTests(unittest.TestCase):
    def test_build_from_record_iterators(self):
        isolated = ("isolated", 1)
        complex_ = build_complex(
            iter(
                [
                    VertexRecord(isolated, {}),
                    VertexRecord("a", {"name": "Market", "weight": 3}),
                    VertexRecord("b", {}),
                    VertexRecord("c"),
                ]
            ),
            iter(
                [
                    RankedCellRecord(3, ("a", "b", "c"), {"name": "Area"}),
                    RankedCellRecord(1, ("b", "a")),
                ]
            ),
            graph_based=True,
            attributes={"name": "Sample"},
        )

        self.assertEqual(complex_.ranks, [0, 1, 3])
        self.assertTrue(complex_.graph_based)
        self.assertEqual(complex_.complex, {"name": "Sample"})
        self.assertEqual(complex_.cells[frozenset({isolated})], {})
        self.assertEqual(
            complex_.cells[frozenset({"a"})], {"name": "Market", "weight": 3}
        )
        self.assertEqual(complex_.cells[frozenset({"b"})], {})
        self.assertEqual(complex_.cells[frozenset({"c"})]["weight"], 1)
        self.assertEqual(complex_.cells[frozenset({"a", "b"})]["weight"], 1)
        self.assertEqual(complex_.cells[frozenset({"a", "b", "c"})], {"name": "Area"})
        rows, columns, incidence = complex_.incidence_matrix(1, 3, index=True)
        self.assertEqual(
            incidence[rows[frozenset({"a", "b"})], columns[frozenset({"a", "b", "c"})]],
            1,
        )

    def test_rejects_inconsistent_records(self):
        vertices = [VertexRecord(label) for label in ("a", "b", "c")]
        with self.assertRaisesRegex(ValueError, "Duplicate vertex label"):
            build_complex([*vertices, VertexRecord("a")], [])

        cases = (
            ([RankedCellRecord(0, ("a", "b"))], "positive integer"),
            ([RankedCellRecord(1, ("a",))], "at least two distinct vertices"),
            ([RankedCellRecord(1, ("a", "missing"))], "undeclared vertices"),
            (
                [RankedCellRecord(1, ("a", "b")), RankedCellRecord(2, ("b", "a"))],
                "Duplicate cell support",
            ),
            (
                [RankedCellRecord(2, ("a", "b")), RankedCellRecord(1, ("a", "b", "c"))],
                "violation",
            ),
        )
        for cells, message in cases:
            with (
                self.subTest(message=message),
                self.assertRaisesRegex(ValueError, message),
            ):
                build_complex(vertices, cells)


class TransitImportTests(unittest.TestCase):
    def test_read_only_import_preserves_source_and_known_incidence(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        path = directory / "transit #1.sqlite3"
        fixture = (
            Path(__file__).resolve().parents[1] / "examples" / "transit_fixture.sql"
        )
        with closing(sqlite3.connect(path)) as connection:
            connection.executescript(fixture.read_text(encoding="utf-8"))
        original = path.read_bytes()

        complex_ = import_transit_source(path)

        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(complex_.shape, (6, 4, 2))
        stops = {
            "A": "Market",
            "B": "Museum",
            "C": "Central",
            "D": "Park",
            "E": "Library",
            "F": "Hilltop",
        }
        for stop, name in stops.items():
            with self.subTest(stop=stop):
                self.assertEqual(complex_.cells[frozenset({stop})], {"name": name})
        self.assertTrue(
            all(
                "F" not in support
                for rank in (1, 2)
                for support in complex_.skeleton(rank)
            )
        )
        self.assertEqual(
            service_areas_for_segment(complex_, "B", "C"), {"east", "west"}
        )
        self.assertEqual(service_areas_for_segment(complex_, "D", "E"), set())

    def test_import_does_not_create_a_missing_database(self):
        directory = Path(self.enterContext(TemporaryDirectory()))
        path = directory / "missing.sqlite3"
        with self.assertRaises(sqlite3.OperationalError):
            import_transit_source(path)
        self.assertFalse(path.exists())
