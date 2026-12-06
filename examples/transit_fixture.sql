PRAGMA foreign_keys = ON;
BEGIN;

CREATE TABLE stops (
    id TEXT NOT NULL PRIMARY KEY,
    name TEXT NOT NULL
);

CREATE TABLE segments (
    start_stop_id TEXT NOT NULL REFERENCES stops(id),
    end_stop_id TEXT NOT NULL REFERENCES stops(id),
    PRIMARY KEY (start_stop_id, end_stop_id),
    CHECK (start_stop_id <> end_stop_id)
);

CREATE TABLE service_areas (
    id TEXT NOT NULL PRIMARY KEY,
    name TEXT NOT NULL
);

CREATE TABLE area_stops (
    area_id TEXT NOT NULL REFERENCES service_areas(id),
    stop_id TEXT NOT NULL REFERENCES stops(id),
    PRIMARY KEY (area_id, stop_id)
);

INSERT INTO stops (id, name) VALUES
    ('A', 'Market'), ('B', 'Museum'), ('C', 'Central'),
    ('D', 'Park'), ('E', 'Library'), ('F', 'Hilltop');

INSERT INTO segments (start_stop_id, end_stop_id) VALUES
    ('A', 'B'), ('B', 'C'), ('C', 'D'), ('D', 'E');

INSERT INTO service_areas (id, name) VALUES
    ('east', 'East'), ('west', 'West');

INSERT INTO area_stops (area_id, stop_id) VALUES
    ('east', 'B'), ('east', 'C'), ('east', 'D'),
    ('west', 'A'), ('west', 'B'), ('west', 'C');

COMMIT;
