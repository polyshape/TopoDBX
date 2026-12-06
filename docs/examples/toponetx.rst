Save a CC in a database
=======================

The complex
-----------

This example uses the `TopoNetX combinatorial complexes tutorial`_ complex.
It has six vertices, three rank-1 cells, and two overlapping rank-2 cells.

Choose a backend using the :ref:`Database support <database-support>` table.
Each backend section has a standalone Python snippet that saves and reopens
the CC, plus a repository command that also runs the
:ref:`shared round-trip check <check-the-reconstructed-incidence>`.
Run the commands from the TopoDBX repository root. The
:download:`README <../../README.rst>` covers database installation on Ubuntu.

.. figure:: toponetx-incidence.svg
   :alt: Six numbered vertices, three edges, and two labelled rank-2 enclosures.
         The inset shows that edges {1, 2} and {1, 3} belong to {1, 2, 3, 4}.
   :width: 100%

   The enclosures show the vertex sets of the rank-2 cells. Vertex 6 belongs
   to the rank-2 cell ``{2, 4, 6}`` even though no rank-1 cell contains it.
   This is a direct incidence from rank 0 to rank 2. The inset shows the
   rank-1 to rank-2 incidence checked by the example.

Choose a database and a snapshot name
-------------------------------------

First, choose where to store the complex. The examples use the naming pattern
``tutorial_<backend>``. For SQLite or DuckDB, set ``database_path`` to
``tutorial_sqlite`` or ``tutorial_duckdb``. These filenames are relative to
Python's working directory. For a server backend, set ``database_name`` to
``tutorial_typedb``, ``tutorial_postgresql``, or ``tutorial_mysql``. The
connection settings select the server that holds the database. For Neo4j
Community Edition, use the existing ``neo4j`` database and group the example's
graphs under the namespace ``tutorial_neo4j``.

The ``snapshot_name``, ``tutorial``, identifies the saved CC inside the chosen
database. Pass the same name to ``save`` and ``load``. Rerunning the example
replaces the snapshot under that name.

.. _save-toponetx-with-sqlite:

SQLite
------

Install the base package. SQLite uses Python's built-in ``sqlite3`` driver.

.. code-block:: console

   uv sync --locked

Pass a file path to ``SQLiteBackend``. The first connection saves the complex
to ``tutorial_sqlite`` and the second loads it by name.

.. code-block:: python

   from toponetx import CombinatorialComplex

   from topodbx import SQLiteBackend

   database_path = "tutorial_sqlite"
   snapshot_name = "tutorial"

   original = CombinatorialComplex()
   original.add_cells_from([(1, 2), (1, 3), (2, 5)], ranks=1)
   original.add_cells_from([(1, 2, 3, 4), (2, 4, 6)], ranks=2)

   with SQLiteBackend(database_path) as database:
       database.save(snapshot_name, original)

   with SQLiteBackend(database_path) as database:
       restored = database.load(snapshot_name)
       sql_count = database.vertex_neighbor_count(snapshot_name, 6, via_rank=2)

   rows, adjacency = restored.adjacency_matrix(0, 2, index=True)
   row = rows[frozenset({6})]
   python_count = adjacency[row : row + 1].count_nonzero()
   assert sql_count == python_count == 2

SQLite counts distinct neighbors from the stored memberships. The TopoNetX
adjacency matrix confirms the count. Vertex 6 shares the rank-2 cell
``{2, 4, 6}`` with vertices 2 and 4.

.. code-block:: console

   uv run --locked python examples/toponetx_roundtrip.py --backend sqlite tutorial_sqlite

See :ref:`query-stored-ccs` to list cells by rank and check which rank-2 cell
contains vertex 6 in this snapshot. The guide also shows how to
:ref:`load that cell and check its vertex incidences in TopoNetX <load-selected-cells>`.

.. _save-toponetx-with-duckdb:

DuckDB
------

Install the DuckDB driver with the ``duckdb`` extra.

.. code-block:: console

   uv sync --locked --extra duckdb

Pass the path to ``tutorial_duckdb`` to open the file with DuckDB.

.. code-block:: python

   from toponetx import CombinatorialComplex

   from topodbx import DuckDBBackend

   database_path = "tutorial_duckdb"
   snapshot_name = "tutorial"

   original = CombinatorialComplex()
   original.add_cells_from([(1, 2), (1, 3), (2, 5)], ranks=1)
   original.add_cells_from([(1, 2, 3, 4), (2, 4, 6)], ranks=2)

   with DuckDBBackend(database_path) as database:
       database.save(snapshot_name, original)

   with DuckDBBackend(database_path) as database:
       restored = database.load(snapshot_name)
       rank_two_cells = database.cells_at_rank(snapshot_name, rank=2)
       containing_six = database.incident_cells(snapshot_name, (6,), rank=0, to_rank=2)
       selected = database.load_cells(snapshot_name, containing_six)

   assert rank_two_cells == {frozenset({1, 2, 3, 4}), frozenset({2, 4, 6})}
   assert containing_six == {frozenset({2, 4, 6})}
   assert selected.ranks == [0, 2]
   assert set(selected.cells) == containing_six | {frozenset({v}) for v in (2, 4, 6)}

DuckDB filters the stored lists before TopoNetX reconstructs the selection.
The selected CC contains ``{2, 4, 6}`` and its three vertices. See
:ref:`load-selected-cells` for the TopoNetX incidence check.

.. code-block:: console

   uv run --locked --extra duckdb python examples/toponetx_roundtrip.py --backend duckdb tutorial_duckdb

See :ref:`duckdb-neighbor-count` to count vertex 6's neighbors through rank-2
cells in this snapshot and compare the result with TopoNetX in Python.

.. _save-toponetx-with-typedb:

TypeDB
------

Install the TypeDB driver with the ``typedb`` extra.

.. code-block:: console

   uv sync --locked --extra typedb

Use a running TypeDB 3.12 or later server. If you installed TypeDB on Ubuntu
with the per-user installer, start it in a separate terminal with this command.

.. code-block:: console

   "$HOME/.typedb/typedb" server --server.listen-address 127.0.0.1:1729 \
     --server.advertise-address 127.0.0.1:1729 --server.http.enabled false

Once the server is listening, pass a database name to ``TypeDBBackend``.
TopoDBX creates ``tutorial_typedb`` on the server if the database is missing.
The snippet uses the local Community Edition credentials. To use different
credentials or a different server, pass ``address``, ``username``, and
``password`` to the constructor. The repository command reads
``TOPODBX_TYPEDB_ADDRESS``, ``TOPODBX_TYPEDB_USERNAME``, and
``TOPODBX_TYPEDB_PASSWORD``.

.. code-block:: python

   from toponetx import CombinatorialComplex

   from topodbx import TypeDBBackend

   server_address = "127.0.0.1:1729"
   database_name = "tutorial_typedb"
   snapshot_name = "tutorial"

   original = CombinatorialComplex()
   original.add_cells_from([(1, 2), (1, 3), (2, 5)], ranks=1)
   original.add_cells_from([(1, 2, 3, 4), (2, 4, 6)], ranks=2)

   with TypeDBBackend(database_name, address=server_address) as database:
       database.save(snapshot_name, original)

   with TypeDBBackend(database_name, address=server_address) as database:
       restored = database.load(snapshot_name)
       rank_two_cells = database.cells_at_rank(snapshot_name, rank=2)
       containing_six = database.incident_cells(snapshot_name, (6,), rank=0, to_rank=2)
       selected = database.load_cells(snapshot_name, containing_six)
       typeql_count = database.vertex_neighbor_count(snapshot_name, 6, via_rank=2)

   assert rank_two_cells == {frozenset({1, 2, 3, 4}), frozenset({2, 4, 6})}
   assert containing_six == {frozenset({2, 4, 6})}
   assert selected.ranks == [0, 2]
   assert set(selected.cells) == containing_six | {frozenset({v}) for v in (2, 4, 6)}

   rows, adjacency = restored.adjacency_matrix(0, 2, index=True)
   row = rows[frozenset({6})]
   python_count = adjacency[row : row + 1].count_nonzero()
   assert typeql_count == python_count == 2

TypeDB follows the stored membership relations to find the rank-2 cell
incident to vertex 6. The selective load reads that cell and its three
vertices in one read transaction. See :ref:`load-selected-cells` for the
TopoNetX incidence check. TypeQL counts distinct neighbors through those
membership relations. The TopoNetX adjacency matrix confirms that vertices
2 and 4 are the two neighbors of vertex 6 through rank-2 cells.

.. code-block:: console

   uv run --locked --extra typedb python examples/toponetx_roundtrip.py --backend typedb tutorial_typedb

.. _save-toponetx-with-postgresql:

PostgreSQL
----------

Install the PostgreSQL driver with the ``postgresql`` extra.

.. code-block:: console

   uv sync --locked --extra postgresql

Use a running PostgreSQL server and an existing database. On Ubuntu with
local peer authentication, create the login if it is missing, then create
the example database if needed.

.. code-block:: console

   sudo -u postgres createuser "$USER"
   sudo -u postgres createdb --owner="$USER" tutorial_postgresql

Pass the database name to ``PostgreSQLBackend``. On first use, the adapter
creates its ``topodbx`` schema within that database. Both the snippet and
the repository command honor standard libpq variables such as ``PGHOST``
and ``PGUSER``. For a custom connection string, pass ``conninfo`` to the
constructor or set ``TOPODBX_POSTGRESQL_DSN`` for the repository command.

.. code-block:: python

   from toponetx import CombinatorialComplex

   from topodbx import PostgreSQLBackend

   database_name = "tutorial_postgresql"
   snapshot_name = "tutorial"

   original = CombinatorialComplex()
   original.add_cells_from([(1, 2), (1, 3), (2, 5)], ranks=1)
   original.add_cells_from([(1, 2, 3, 4), (2, 4, 6)], ranks=2)

   with PostgreSQLBackend(database_name) as database:
       database.save(snapshot_name, original)

   with PostgreSQLBackend(database_name) as database:
       restored = database.load(snapshot_name)
       rank_two_cells = database.cells_at_rank(snapshot_name, rank=2)
       containing_six = database.incident_cells(snapshot_name, (6,), rank=0, to_rank=2)
       selected = database.load_cells(snapshot_name, containing_six)
       sql_count = database.vertex_neighbor_count(snapshot_name, 6, via_rank=2)

   assert rank_two_cells == {frozenset({1, 2, 3, 4}), frozenset({2, 4, 6})}
   assert containing_six == {frozenset({2, 4, 6})}
   assert selected.ranks == [0, 2]
   assert set(selected.cells) == containing_six | {frozenset({v}) for v in (2, 4, 6)}

   rows, adjacency = restored.adjacency_matrix(0, 2, index=True)
   row = rows[frozenset({6})]
   python_count = adjacency[row : row + 1].count_nonzero()
   assert sql_count == python_count == 2

PostgreSQL uses the stored memberships to find the rank-2 cell incident to
vertex 6. The selective load reads that cell and its three vertices within
one repeatable-read transaction. See :ref:`load-selected-cells` for the
TopoNetX incidence check. PostgreSQL counts distinct neighbors in SQL. The
TopoNetX adjacency matrix confirms that vertices 2 and 4 are the two
neighbors of vertex 6 through rank-2 cells.

.. code-block:: console

   uv run --locked --extra postgresql python examples/toponetx_roundtrip.py --backend postgresql tutorial_postgresql

.. _save-toponetx-with-mysql:

MySQL
-----

Install Connector/Python with the ``mysql`` extra.

.. code-block:: console

   uv sync --locked --extra mysql

Use a running MySQL server and an existing database named ``tutorial_mysql``.
The MySQL section of the README shows how to create the database and a local
Unix socket login on Ubuntu. The example uses that socket and your Linux
username. To change the connection, pass ``user``, ``unix_socket``, or
``password`` in the snippet's ``connection_options``. The repository command
reads ``TOPODBX_MYSQL_USER``, ``TOPODBX_MYSQL_SOCKET``, and
``TOPODBX_MYSQL_PASSWORD``. The adapter creates its ``topodbx`` tables inside
the database.

.. code-block:: python

   from getpass import getuser

   from toponetx import CombinatorialComplex

   from topodbx import MySQLBackend

   database_name = "tutorial_mysql"
   snapshot_name = "tutorial"
   connection_options = {
       "user": getuser(),
       "unix_socket": "/var/run/mysqld/mysqld.sock",
   }

   original = CombinatorialComplex()
   original.add_cells_from([(1, 2), (1, 3), (2, 5)], ranks=1)
   original.add_cells_from([(1, 2, 3, 4), (2, 4, 6)], ranks=2)

   with MySQLBackend(database_name, **connection_options) as database:
       database.save(snapshot_name, original)

   with MySQLBackend(database_name, **connection_options) as database:
       restored = database.load(snapshot_name)
       rank_two_cells = database.cells_at_rank(snapshot_name, rank=2)
       containing_six = database.incident_cells(snapshot_name, (6,), rank=0, to_rank=2)
       selected = database.load_cells(snapshot_name, containing_six)
       sql_count = database.vertex_neighbor_count(snapshot_name, 6, via_rank=2)

   assert rank_two_cells == {frozenset({1, 2, 3, 4}), frozenset({2, 4, 6})}
   assert containing_six == {frozenset({2, 4, 6})}
   assert selected.ranks == [0, 2]
   assert set(selected.cells) == containing_six | {frozenset({v}) for v in (2, 4, 6)}

   rows, adjacency = restored.adjacency_matrix(0, 2, index=True)
   row = rows[frozenset({6})]
   python_count = adjacency[row : row + 1].count_nonzero()
   assert sql_count == python_count == 2

MySQL finds the rank-2 cell incident to vertex 6 using the stored memberships.
The selective load reads that cell and its three vertices within one
repeatable-read transaction. See :ref:`load-selected-cells` for the TopoNetX
incidence check. The SQL count and the TopoNetX adjacency matrix agree that
vertices 2 and 4 are the two neighbors of vertex 6 through rank-2 cells.

.. code-block:: console

   uv run --locked --extra mysql python examples/toponetx_roundtrip.py --backend mysql tutorial_mysql

.. _save-toponetx-with-neo4j:

Neo4j
-----

Install the Neo4j Python driver with the ``neo4j`` extra.

.. code-block:: console

   uv sync --locked --extra neo4j

Use a running Neo4j server with a login and an existing database. The README's
Neo4j Community Edition section shows how to set up a local login. Load the
password from the private file before running the snippet or command.

.. code-block:: console

   export TOPODBX_NEO4J_PASSWORD="$(cat "$HOME/.config/topodbx/neo4j-password")"

Use ``namespace`` to group snapshots in the database. Community Edition
provides one standard database, which defaults to ``neo4j``. Both the snippet
and the repository command also read ``TOPODBX_NEO4J_URI`` and
``TOPODBX_NEO4J_USERNAME`` if you set them.

.. code-block:: python

   from os import environ

   from toponetx import CombinatorialComplex

   from topodbx import Neo4jBackend

   database_name = "neo4j"
   snapshot_name = "tutorial"
   connection_options = {
       "uri": environ.get("TOPODBX_NEO4J_URI", "bolt://127.0.0.1:7687"),
       "username": environ.get("TOPODBX_NEO4J_USERNAME", "neo4j"),
       "password": environ["TOPODBX_NEO4J_PASSWORD"],
       "namespace": "tutorial_neo4j",
   }

   original = CombinatorialComplex()
   original.add_cells_from([(1, 2), (1, 3), (2, 5)], ranks=1)
   original.add_cells_from([(1, 2, 3, 4), (2, 4, 6)], ranks=2)

   with Neo4jBackend(database_name, **connection_options) as database:
       database.save(snapshot_name, original)

   with Neo4jBackend(database_name, **connection_options) as database:
       restored = database.load(snapshot_name)
       rank_two_cells = database.cells_at_rank(snapshot_name, rank=2)
       containing_six = database.incident_cells(snapshot_name, (6,), rank=0, to_rank=2)
       selected = database.load_cells(snapshot_name, containing_six)
       cypher_count = database.vertex_neighbor_count(snapshot_name, 6, via_rank=2)

   assert rank_two_cells == {frozenset({1, 2, 3, 4}), frozenset({2, 4, 6})}
   assert containing_six == {frozenset({2, 4, 6})}
   assert selected.ranks == [0, 2]

   rows, adjacency = restored.adjacency_matrix(0, 2, index=True)
   row = rows[frozenset({6})]
   python_count = adjacency[row : row + 1].count_nonzero()
   assert cypher_count == python_count == 2

The query finds both rank-2 cells and selects the one incident to vertex 6.
``load_cells`` reconstructs it with vertices 2, 4, and 6. See
:ref:`load-selected-cells` for the TopoNetX incidence check on the resulting CC.
Cypher follows the membership relationships and counts each neighbor once.
The TopoNetX adjacency matrix confirms that vertices 2 and 4 are the two
neighbors of vertex 6 through rank-2 cells.

.. code-block:: console

   uv run --locked --extra neo4j python examples/toponetx_roundtrip.py --backend neo4j neo4j

.. _check-the-reconstructed-incidence:

Check the round trip
--------------------

Run the code below in the same Python session as any backend snippet.
The check compares the ranks and the actual sets of member vertices at each
rank, including vertex 6 and the rank-2 cell ``{2, 4, 6}``. It then uses the
row and column indices from TopoNetX to translate nonzero rank-1 to rank-2
incidence entries into pairs of cell supports and compares those pairs.

.. literalinclude:: ../../examples/toponetx_roundtrip.py
   :language: python
   :pyobject: rank_one_incidence

.. literalinclude:: ../../examples/toponetx_roundtrip.py
   :language: python
   :pyobject: check_round_trip

.. code-block:: python

   incidences = check_round_trip(original, restored)

   for rank in restored.ranks:
       print(f"Rank {rank}: {len(restored.skeleton(rank))} cells")
   print("Rank-1 to rank-2 incidence")
   for lower, upper in sorted(incidences):
       print(f"  {lower} is contained in {upper}")

All six backends show the same cell counts and incidences. The repository
command also prints the database it reopened.

.. code-block:: text

   Rank 0: 6 cells
   Rank 1: 3 cells
   Rank 2: 2 cells
   Rank-1 to rank-2 incidence
     (1, 2) is contained in (1, 2, 3, 4)
     (1, 3) is contained in (1, 2, 3, 4)

The rank-1 cell ``{2, 5}`` has no rank-2 incidence. The rank-2 cell ``{2, 4, 6}``
contains no rank-1 cells in this complex.

.. _TopoNetX combinatorial complexes tutorial: https://pyt-team.github.io/toponetx/notebooks/03_combinatorial_complexes.html
