Build a CC from a database
==========================

Map transit records to a complex
--------------------------------

The toy database represents a transit network in four SQLite tables. The
importer maps those records to TopoNetX cells.

* Each row in ``stops`` becomes a rank-0 vertex. The stop ID is its label and
  the stop name is an attribute. This includes the isolated Hilltop stop ``F``.
* Each row in ``segments`` becomes a rank-1 cell containing its two endpoints.
  The complex represents endpoints as a set, so the segment has no direction.
* Each row in ``service_areas`` becomes a rank-2 cell. The ``area_stops`` rows
  for that area provide the set of stops that defines the cell. The importer
  keeps the service area's database ID and name as cell attributes. East and
  West share stops ``B`` and ``C``.

The importer rejects two service areas with identical stop sets as duplicate
cells, even if their database IDs differ.

.. figure:: transit-incidence.svg
   :alt: Transit route A–B–C–D–E with isolated stop F. West contains A, B, and C,
         and East contains B, C, and D. The incidence inset shows a 1 for
         segment B–C in both service areas.
   :width: 100%

   Segment B–C is incident to both service areas because both contain stops
   B and C. Hilltop (F) is imported as an isolated rank-0 vertex.

Run the demo
------------

From the repository root, run the example using the base installation.

.. code-block:: console

   uv run --locked python examples/import_transit.py

The demo creates a temporary SQLite file from the
:download:`transit fixture <../../examples/transit_fixture.sql>`, imports it,
and removes it afterward.

Import an existing file
-----------------------

From Python in the repository root, pass the path to an existing SQLite file
with the same four tables. Replace ``transit.sqlite3`` with your file's path.
The incidence check below assumes the demo's stops and service area IDs.

.. code-block:: python

   from pathlib import Path

   from examples.import_transit import (
       import_transit_source,
       service_areas_for_segment,
   )

   complex_ = import_transit_source(Path("transit.sqlite3"))
   assert service_areas_for_segment(complex_, "B", "C") == {"east", "west"}

The importer opens the file with SQLite's ``mode=ro`` URI option, reads the
four tables in one transaction, and passes the resulting vertex and ranked-cell
records to ``build_complex``.

.. literalinclude:: ../../examples/import_transit.py
   :language: python
   :pyobject: import_transit_source

Verify the incidence
--------------------

Use the row index for segment ``{B, C}`` in the rank-1 to rank-2 incidence
matrix to find all service areas containing both endpoints. The figure
labels the areas East and West. The helper returns their database IDs,
``east`` and ``west``, from the matched cells.

.. literalinclude:: ../../examples/import_transit.py
   :language: python
   :pyobject: service_areas_for_segment

.. code-block:: text

   Segment B–C belongs to service areas east, west.

The returned ``CombinatorialComplex`` can be passed to the ``save`` method on
any TopoDBX backend. See :doc:`toponetx` for a save-and-reopen example.
