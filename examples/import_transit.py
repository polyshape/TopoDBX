"""Import a toy transit database as a combinatorial complex."""

import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from toponetx import CombinatorialComplex

from topodbx import RankedCellRecord, VertexRecord, build_complex


def import_transit_source(path: Path) -> CombinatorialComplex:
    """Read transit records from an existing SQLite file and build a complex."""
    uri = f"{path.resolve().as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        connection.execute("BEGIN")
        vertices = [
            VertexRecord(stop_id, {"name": name})
            for stop_id, name in connection.execute(
                "SELECT id, name FROM stops ORDER BY id"
            )
        ]
        cells = [
            RankedCellRecord(rank=1, members=(start, end))
            for start, end in connection.execute(
                """SELECT start_stop_id, end_stop_id FROM segments
                ORDER BY start_stop_id, end_stop_id"""
            )
        ]
        areas: dict[str, tuple[str, list[str]]] = {
            area_id: (name, [])
            for area_id, name in connection.execute(
                "SELECT id, name FROM service_areas ORDER BY id"
            )
        }
        for area_id, stop_id in connection.execute(
            "SELECT area_id, stop_id FROM area_stops ORDER BY area_id, stop_id"
        ):
            areas[area_id][1].append(stop_id)

    cells.extend(
        RankedCellRecord(
            rank=2, members=members, attributes={"area_id": area_id, "name": name}
        )
        for area_id, (name, members) in areas.items()
    )
    return build_complex(vertices, cells)


def service_areas_for_segment(
    complex_: CombinatorialComplex, start: str, end: str
) -> set[str]:
    """Return the service area IDs incident to a segment."""
    rows, columns, incidence = complex_.incidence_matrix(1, 2, index=True)
    segment_row = rows[frozenset({start, end})]
    return {
        complex_.cells[area]["area_id"]
        for area, column in columns.items()
        if incidence[segment_row, column]
    }


def main() -> None:
    fixture = (
        Path(__file__).with_name("transit_fixture.sql").read_text(encoding="utf-8")
    )
    with TemporaryDirectory() as directory:
        path = Path(directory) / "transit.sqlite3"
        with closing(sqlite3.connect(path)) as connection:
            connection.executescript(fixture)
        complex_ = import_transit_source(path)

    areas = service_areas_for_segment(complex_, "B", "C")
    if areas != {"east", "west"}:
        raise RuntimeError(
            f"Expected east and west for segment B–C, got {sorted(areas)!r}"
        )

    print(f"Segment B–C belongs to service areas {', '.join(sorted(areas))}.")


if __name__ == "__main__":
    main()
