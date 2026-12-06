User guide
==========

TopoDBX works with TopoNetX combinatorial complexes (CCs). Start with the
:ref:`SQLite quickstart <save-and-reopen-a-complex>` to save a CC. If you already
have a database, you can :ref:`load a TopoDBX snapshot <load-a-snapshot>` or
:ref:`build a CC from existing data <build-from-existing-data>`.

.. _save-and-reopen-a-complex:

SQLite quickstart
-----------------

With uv and Python 3.11 or later, run this command from the repository root.

.. code-block:: console

   uv sync --locked

The base installation includes TopoNetX. SQLite uses Python's built-in
``sqlite3`` driver and stores the data in a local file.

In this example, ``database_path`` tells ``SQLiteBackend`` which file to open.
The ``snapshot_name`` identifies one saved CC inside that file. A database can
hold several snapshots under different names. Each ``with`` block closes its
connection, so the second block reads the snapshot through a new connection.

.. code-block:: python

   from toponetx import CombinatorialComplex

   from topodbx import SQLiteBackend

   database_path = "quickstart_sqlite"
   snapshot_name = "example"

   original = CombinatorialComplex()
   original.add_cell(["a", "b"], rank=1)

   with SQLiteBackend(database_path) as database:
       database.save(snapshot_name, original)

   with SQLiteBackend(database_path) as database:
       restored = database.load(snapshot_name)

   assert restored.ranks == [0, 1]
   assert set(restored.skeleton(1)) == {frozenset({"a", "b"})}

If you run the example again, ``save`` atomically replaces the snapshot named
``example``. If the save fails, the previous snapshot stays intact.

Read a CC from a database
-------------------------

.. _load-a-snapshot:

Load a TopoDBX snapshot
~~~~~~~~~~~~~~~~~~~~~~~

Use ``load(snapshot_name)`` when TopoDBX has already saved the CC. Open the
same database and storage location used to save it, such as the same
PostgreSQL schema or Neo4j namespace. The snapshot can come from an earlier
session or another process. An unknown snapshot name raises ``KeyError``.

Opening a backend can initialize its storage before you call ``load``. For
example, ``SQLiteBackend`` creates a file at a missing path and rejects an
unrelated application database. Use the existing TopoDBX file when loading a
SQLite snapshot.

.. _build-from-existing-data:

Build a CC from existing data
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

For an application database, query the source with its database driver.
Decide which rows represent vertices and which relationships or groups
represent cells, then pass the mapped records to ``build_complex``. It returns
a TopoNetX CC in memory. You can work with it directly or save it through any
TopoDBX backend if it uses the :ref:`supported snapshot data <snapshot-data>`.

Create one ``VertexRecord`` for every vertex, including isolated vertices.
Give each ``RankedCellRecord`` a positive integer rank and at least two
distinct member labels. Every member label must refer to a declared vertex.

.. code-block:: python

   from topodbx import RankedCellRecord, VertexRecord, build_complex

   complex_ = build_complex(
       [VertexRecord("a"), VertexRecord("b")],
       [RankedCellRecord(rank=1, members=("a", "b"))],
   )

A cell's *support* is its set of member vertices. The builder rejects
duplicate vertex labels and duplicate supports. When one cell is contained in
another, its rank must be no greater than the rank of the containing cell.
The builder accepts hashable vertex labels. The snapshot format supports a
smaller set of label types.

Pass ``attributes`` to a record to set its exact attributes, including an
explicit empty mapping. Omit it to keep TopoNetX's defaults. The
:doc:`transit example <../examples/transit>` opens the source SQLite database
in read-only mode, maps stops, segments, and service areas to ranks 0, 1, and
2, and checks the resulting incidence.

.. _query-stored-ccs:

Query a stored CC
-----------------

All six backends implement the ``QueryableBackend`` interface. Each can list
stored cells by rank and find incident cells using the database's stored
memberships. The queries return a set of member sets as ``frozenset`` objects
with the original vertex labels.

Run the :ref:`SQLite tutorial command <save-toponetx-with-sqlite>` to create
the file ``tutorial_sqlite`` with a snapshot named ``tutorial``. Then open
that file to query its cells.

.. code-block:: python

   from topodbx import SQLiteBackend

   with SQLiteBackend("tutorial_sqlite") as database:
       areas = database.cells_at_rank("tutorial", rank=2)
       containing_six = database.incident_cells("tutorial", (6,), rank=0, to_rank=2)
       vertices = database.incident_cells("tutorial", (2, 4, 6), rank=2, to_rank=0)

   assert areas == {frozenset({1, 2, 3, 4}), frozenset({2, 4, 6})}
   assert containing_six == {frozenset({2, 4, 6})}
   assert vertices == {frozenset({2}), frozenset({4}), frozenset({6})}

To run these queries on another backend, use its connection settings from
:doc:`../examples/toponetx`. Each example saves a snapshot named ``tutorial``.

Pass the member labels of an existing cell and its rank to ``incident_cells``.
A higher target rank finds cells whose member sets contain that cell's members.
A lower target rank finds cells whose members are contained in it. The ranks
must differ and may skip intervening ranks, as the query for vertex 6 shows.

A known snapshot or cell with no matches returns an empty set. An unknown
snapshot or an unknown cell at the given rank raises ``KeyError``. To retrieve
the full TopoNetX complex and its attributes, use ``load``.

.. _load-selected-cells:

Load selected cells
-------------------

On a backend that implements ``QueryableBackend``, pass the member sets
returned by a query to ``load_cells``.
You can also select a cell directly with
``database.load_cells("tutorial", [{2, 4, 6}])``.
The resulting TopoNetX CC contains the selected cells and their required
vertices, with their original ranks and attributes. To include a rank-1 cell
or an isolated vertex, select it explicitly. An empty selection produces an
empty CC with the snapshot's metadata. An unknown snapshot or selected cell
raises ``KeyError``.

Reuse the tutorial database from :ref:`query-stored-ccs`. Select the rank-2
cell incident to vertex 6, then use TopoNetX to check the rank-0 to rank-2
incidence of the result.

.. code-block:: python

   from topodbx import SQLiteBackend

   with SQLiteBackend("tutorial_sqlite") as database:
       matches = database.incident_cells("tutorial", (6,), rank=0, to_rank=2)
       selected = database.load_cells("tutorial", matches)

   assert selected.ranks == [0, 2]
   rows, columns, incidence = selected.incidence_matrix(0, 2, index=True)
   assert incidence.shape == (3, 1)
   assert set(rows) == {frozenset({2}), frozenset({4}), frozenset({6})}
   column = columns[frozenset({2, 4, 6})]
   assert all(incidence[row, column] == 1 for row in rows.values())

With ``index=True``, TopoNetX identifies matrix rows and columns by their
member sets. The single column here represents ``{2, 4, 6}``, and each of
its three entries is ``1`` because the corresponding vertex belongs to it.

.. _duckdb-neighbor-count:

Count vertex neighbors
----------------------

All six backends implement ``QueryableBackend.vertex_neighbor_count`` to
count distinct neighbors through cells at a chosen positive rank. SQLite,
PostgreSQL, and MySQL use ``COUNT(DISTINCT ...)`` over the stored
memberships. Neo4j and TypeDB follow their membership relationships and
count distinct vertices in Cypher and TypeQL, respectively. The
:ref:`SQLite <save-toponetx-with-sqlite>`,
:ref:`PostgreSQL <save-toponetx-with-postgresql>`,
:ref:`MySQL <save-toponetx-with-mysql>`,
:ref:`Neo4j <save-toponetx-with-neo4j>`, and
:ref:`TypeDB <save-toponetx-with-typedb>` examples compare the result with TopoNetX.

On DuckDB, the first call registers a Python user-defined function (UDF).
DuckDB filters the stored snapshot by rank and vertex and passes the
matching cells' member labels to the UDF. The function uses TopoNetX to
compute adjacency in the application's Python process.

Run the :ref:`DuckDB tutorial command <save-toponetx-with-duckdb>` to create
``tutorial_duckdb``. Then compare the SQL result with TopoNetX's adjacency
matrix computed directly on the full snapshot.

.. code-block:: python

   from topodbx import DuckDBBackend

   with DuckDBBackend("tutorial_duckdb") as database:
       sql_count = database.vertex_neighbor_count("tutorial", 6, via_rank=2)
       restored = database.load("tutorial")

   rows, adjacency = restored.adjacency_matrix(0, 2, index=True)
   row = rows[frozenset({6})]
   python_count = adjacency[row : row + 1].count_nonzero()
   assert sql_count == python_count == 2

Vertices 2 and 4 are the two neighbors of vertex 6 through the rank-2 cell
``{2, 4, 6}``. A stored vertex with no neighbors through the requested rank
returns zero. An unknown snapshot or vertex raises ``KeyError``.

To call the UDF from your own SQL, use
``register_neighbor_count_udf(connection)`` from ``topodbx.backends.duckdb``.
Register it once per DuckDB database instance. The function takes an encoded
vertex label, a positive rank, and the encoded member lists of cells at that
rank. The tutorial cell has the following encoded input.

.. code-block:: sql

   SELECT topodbx_vertex_neighbor_count('6', 2, [['2', '4', '6']]);

Choose a backend
----------------

Choose a backend class when you open the database. All six adapters implement
the same ``Backend`` interface with ``save(name, complex_)`` and ``load(name)``.
The shared tests check round trips and rollback after failed writes for
every adapter.

Install the extra for each driver you plan to use. This command installs the
DuckDB driver from a local checkout.

.. code-block:: console

   uv sync --locked --extra duckdb

An extra installs the Python driver. Server backends also need a running
database server.

.. _database-support:

.. list-table:: Database support
   :header-rows: 1
   :widths: 17 35 48

   * - Backend
     - Python driver
     - Database requirement
   * - SQLite
     - Built-in ``sqlite3``
     - Local file or in-memory database
   * - DuckDB
     - ``duckdb`` extra (DuckDB Python client)
     - Local file or in-memory database
   * - TypeDB
     - ``typedb`` extra (TypeDB Python driver)
     - Running TypeDB 3.12+ server. TopoDBX can create the database.
   * - PostgreSQL
     - ``postgresql`` extra (Psycopg 3)
     - Existing database on a running PostgreSQL server
   * - MySQL
     - ``mysql`` extra (Connector/Python)
     - Existing database on a running MySQL 8.4+ server
   * - Neo4j
     - ``neo4j`` extra (Neo4j Python driver)
     - Existing database on a running Neo4j server

For runnable commands for each backend, see :doc:`../examples/toponetx`.
The :download:`README <../../README.rst>` has a section on installing the
databases on Ubuntu.

Connection settings
-------------------

Pass a file path to ``SQLiteBackend`` or ``DuckDBBackend``. Pass a database
name to a server backend. This selects the database on the server. Pass the
snapshot name separately to ``save`` and ``load``.

* **DuckDB.** The adapter stores snapshots in a schema named ``topodbx``.
* **TypeDB.** Use a dedicated database. The adapter initializes a missing or
  empty database. It defaults to the local Community Edition address and
  credentials. You can pass ``address``, ``username``, and ``password``.
  With a TLS-enabled server, pass ``tls=True`` to use the system trust store.
* **PostgreSQL.** The adapter creates a ``topodbx`` schema on first use.
  Pass ``schema`` to choose another schema and ``conninfo`` for connection
  settings such as the host and user. Standard libpq environment variables
  also apply.
* **MySQL.** The adapter creates InnoDB tables with the prefix ``topodbx``.
  Pass ``table_prefix`` to choose another prefix. Pass Connector/Python
  options such as ``user`` and ``unix_socket`` to configure the connection.
* **Neo4j.** Pass ``password`` and override ``uri`` and ``username`` as needed.
  The ``namespace`` option groups snapshots within the database and defaults
  to ``topodbx``. The adapter creates a uniqueness constraint for snapshot
  names within each namespace.

.. _snapshot-data:

Supported snapshot data
-----------------------

* Vertex labels can be strings, integers, or tuples of supported labels. To add
  a tuple as one vertex in TopoNetX, pass its singleton support to
  ``add_cell([label], rank=0)``.
* A snapshot preserves isolated vertices, cell memberships, ranks, and
  ``graph_based``. Backends store ranks as signed 64-bit integers.
* Complex, vertex, and cell attributes use JSON-compatible values. Use string
  keys in dictionaries, lists for sequences, and finite numbers, strings,
  booleans, or ``None`` for scalar values.
* TopoNetX computes incidence from the reconstructed cell memberships. Use
  ``incidence_matrix(lower_rank, upper_rank, index=True)`` to get the cell
  supports associated with the rows and columns. See :doc:`../examples/toponetx`.
