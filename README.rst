TopoDBX
=======

TopoDBX saves and loads named TopoNetX combinatorial complexes (CCs) in
SQLite, DuckDB, TypeDB, PostgreSQL, MySQL, and Neo4j. You can query a stored
CC by rank or incidence, load selected cells, and count vertex neighbors.
You can also build a CC from existing database data by mapping it to vertex
and ranked-cell records.

Installation
------------

TopoDBX requires Python 3.11 or later. To install it from PyPI, run
``python -m pip install topodbx`` or add it to a uv project with
``uv add topodbx``.

The base package includes SQLite support. To install the driver for another
backend, select its extra. For DuckDB, run
``python -m pip install "topodbx[duckdb]"`` or
``uv add "topodbx[duckdb]"``.

Quickstart
----------

Clone the `TopoDBX repository`_ and run these commands from its root with uv.
Both demos use Python's built-in SQLite driver and run without a database server.

.. code-block:: console

   uv sync --locked
   uv run --locked python examples/toponetx_roundtrip.py --backend sqlite tutorial_sqlite

The round-trip demo saves the snapshot ``tutorial`` in the file
``tutorial_sqlite``, then reopens it and verifies its cell memberships and
incidence. The output shows six vertices, three rank-1 cells, and two rank-2
cells.

To try the other direction, run the transit import demo.

.. code-block:: console

   uv run --locked python examples/import_transit.py

The demo creates a temporary SQLite database and opens it read-only to build
a CC. It reports that segment B–C belongs to the service areas ``east`` and
``west``.

Run the round trip with another backend
---------------------------------------

The ``--extra`` flag installs the selected backend's Python driver. TypeDB,
PostgreSQL, MySQL, and Neo4j also need a running server. Follow the setup
linked from the backend you plan to use.

DuckDB
~~~~~~

The DuckDB example saves the snapshot in the local file ``tutorial_duckdb``.

.. code-block:: console

   uv run --locked --extra duckdb python examples/toponetx_roundtrip.py --backend duckdb tutorial_duckdb

TypeDB
~~~~~~

Start a local TypeDB 3.12 or later server using the `TypeDB setup`_ below.
TopoDBX creates ``tutorial_typedb`` if the database is missing.

.. code-block:: console

   uv run --locked --extra typedb python examples/toponetx_roundtrip.py --backend typedb tutorial_typedb

The example uses ``127.0.0.1:1729`` and the local Community Edition defaults
(``admin`` / ``password``). Set ``TOPODBX_TYPEDB_ADDRESS``,
``TOPODBX_TYPEDB_USERNAME``, and ``TOPODBX_TYPEDB_PASSWORD`` as needed.

PostgreSQL
~~~~~~~~~~

Use the existing database ``tutorial_postgresql``. The `PostgreSQL setup`_
below shows how to create it for your local login.

.. code-block:: console

   uv run --locked --extra postgresql python examples/toponetx_roundtrip.py --backend postgresql tutorial_postgresql

The example uses libpq connection defaults. Set ``TOPODBX_POSTGRESQL_DSN``
for custom connection settings. The command's database name selects the
database within that connection.

MySQL
~~~~~

Use the ``tutorial_mysql`` database from the `MySQL setup`_ below.
The example connects over the local Unix socket using your Linux username.

.. code-block:: console

   uv run --locked --extra mysql python examples/toponetx_roundtrip.py --backend mysql tutorial_mysql

Set ``TOPODBX_MYSQL_USER`` or ``TOPODBX_MYSQL_SOCKET`` to change those
defaults. For an account that uses password authentication, set
``TOPODBX_MYSQL_PASSWORD`` in your environment.

Neo4j
~~~~~

Use the existing ``neo4j`` database and the password from the
`Neo4j setup`_ below. The example stores its graph in a
namespace named ``tutorial_neo4j`` inside that database.

.. code-block:: console

   TOPODBX_NEO4J_PASSWORD="$(cat "$HOME/.config/topodbx/neo4j-password")" \
     uv run --locked --extra neo4j python examples/toponetx_roundtrip.py --backend neo4j neo4j

The example connects to ``bolt://127.0.0.1:7687`` as ``neo4j``. Set
``TOPODBX_NEO4J_URI`` or ``TOPODBX_NEO4J_USERNAME`` to change those defaults.

Running tests
-------------

Run these commands from the repository root.

Base suite
~~~~~~~~~~

.. code-block:: console

   uv run --locked python -m unittest discover -s tests -v

With the base installation, this runs the record-building, transit import,
and SQLite tests. The DuckDB tests are skipped if its driver is missing.
Each server test suite is skipped until you supply its ``TOPODBX_TEST_*``
connection setting. Use the all-backends command below to run every suite.

SQLite
~~~~~~

.. code-block:: console

   uv run --locked python -m unittest discover -s tests -v -k SQLiteRoundTripTests

DuckDB
~~~~~~

.. code-block:: console

   uv run --locked --extra duckdb python -m unittest discover -s tests -v -k DuckDBRoundTripTests

TypeDB
~~~~~~

With the server running as shown in the `TypeDB setup`_, run the tests in a
separate terminal. Use its gRPC address and set ``TOPODBX_TYPEDB_USERNAME``
and ``TOPODBX_TYPEDB_PASSWORD`` if it uses custom credentials. The account
needs permission to create and delete the test databases.

.. code-block:: console

   TOPODBX_TEST_TYPEDB_ADDRESS=127.0.0.1:1729 \
     uv run --locked --extra typedb python -m unittest discover -s tests -v -k TypeDBRoundTripTests

PostgreSQL
~~~~~~~~~~

Use a running PostgreSQL server and a database where the test account can
create schemas. The tests create and clean up their own schemas inside it.
Set ``TOPODBX_TEST_POSTGRESQL_DSN`` to a libpq connection string for that
database. The Ubuntu setup below creates a database for a local socket
connection.

.. code-block:: console

   TOPODBX_TEST_POSTGRESQL_DSN='host=/var/run/postgresql dbname=tutorial_postgresql' \
     uv run --locked --extra postgresql python -m unittest discover -s tests -v -k PostgreSQLRoundTripTests

MySQL
~~~~~

Use a running MySQL server and the local account and database from the Ubuntu
setup below. The tests create and clean up uniquely named tables in the
selected database. They use the same Unix socket and login settings as the
worked example.

.. code-block:: console

   TOPODBX_TEST_MYSQL_DATABASE=tutorial_mysql \
     uv run --locked --extra mysql python -m unittest discover -s tests -v -k MySQLRoundTripTests

Neo4j
~~~~~

Use a running Neo4j server, an existing database, and the login from the
Neo4j Community Edition setup below. The tests use separate namespaces and
clean up their graphs. The account needs permission to write data and set
up the TopoDBX snapshot name constraint.

.. code-block:: console

   TOPODBX_TEST_NEO4J_DATABASE=neo4j \
   TOPODBX_NEO4J_PASSWORD="$(cat "$HOME/.config/topodbx/neo4j-password")" \
     uv run --locked --extra neo4j python -m unittest discover -s tests -v -k Neo4jRoundTripTests

All backends
~~~~~~~~~~~~

With TypeDB, PostgreSQL, MySQL, and Neo4j running, use the same connection
settings to run the full suite.

.. code-block:: console

   TOPODBX_TEST_TYPEDB_ADDRESS=127.0.0.1:1729 \
   TOPODBX_TEST_POSTGRESQL_DSN='host=/var/run/postgresql dbname=tutorial_postgresql' \
   TOPODBX_TEST_MYSQL_DATABASE=tutorial_mysql \
   TOPODBX_TEST_NEO4J_DATABASE=neo4j \
   TOPODBX_NEO4J_PASSWORD="$(cat "$HOME/.config/topodbx/neo4j-password")" \
     uv run --locked --extra duckdb --extra typedb --extra postgresql --extra mysql --extra neo4j \
       python -m unittest discover -s tests -v

Building the user guide
-----------------------

Read the `published user guide and examples`_ or build them from a checkout.

.. code-block:: console

   uv run --locked --group docs sphinx-build -W -b html docs docs/_build/html

Open ``docs/_build/html/index.html`` in your browser. The
`user guide source`_ and `example sources`_ are also available in the repository.

Database installation on Ubuntu 26.04 LTS
-----------------------------------------

TopoDBX supports all six engines covered below. You can set up each server
independently.
Refresh the package index before using the APT commands.

.. code-block:: console

   sudo apt update

SQLite
~~~~~~

Python provides ``sqlite3`` for the TopoDBX example. To inspect its database
from a terminal, install the `SQLite command-line shell`_.

.. code-block:: console

   sudo apt install sqlite3
   sqlite3 --version

DuckDB
~~~~~~

The ``duckdb`` extra provides the Python driver. To inspect a database from a
terminal, install the `DuckDB CLI`_ as a standalone uv tool.

.. code-block:: console

   uv tool install duckdb-cli
   duckdb --version

If the shell cannot find ``duckdb``, run ``uv tool update-shell`` and open a new
terminal.

.. _TypeDB setup:

TypeDB Community Edition
~~~~~~~~~~~~~~~~~~~~~~~~

Run the `TypeDB Linux installer`_ as your user.

.. code-block:: console

   sudo apt install curl
   typedb_installer=$(mktemp)
   curl -fsSL https://typedb.com/install.sh -o "$typedb_installer" && sh "$typedb_installer"

Start the server on the local gRPC address and keep this terminal open while
you run the example or tests in another terminal.

.. code-block:: console

   "$HOME/.typedb/typedb" server --server.listen-address 127.0.0.1:1729 \
     --server.advertise-address 127.0.0.1:1729 --server.http.enabled false

.. _PostgreSQL setup:

PostgreSQL
~~~~~~~~~~

Install the server from the `Ubuntu PostgreSQL packages`_ and query its version
through the local socket.

.. code-block:: console

   sudo apt install postgresql
   sudo -u postgres psql -c 'SELECT version();'

With Ubuntu's default local peer authentication, PostgreSQL uses your Linux
username as the database login. In a regular Ubuntu terminal, run the matching
command below if the role or database is missing. The shell expands
``"$USER"`` to your Linux username.

.. code-block:: console

   sudo -u postgres createuser --login "$USER"
   sudo -u postgres createdb --owner="$USER" tutorial_postgresql

Verify the connection over the local Unix socket. The query should show your
Linux username and ``tutorial_postgresql``.

.. code-block:: console

   psql -h /var/run/postgresql -d tutorial_postgresql \
     -c 'SELECT current_user, current_database();'

.. _MySQL setup:

MySQL
~~~~~

Install the server from the `Ubuntu MySQL packages`_ and query its version
through the local socket.

.. code-block:: console

   sudo apt install mysql-server
   sudo mysql -e 'SELECT VERSION();'

Create a database for TopoDBX and a local MySQL account. In your regular
Ubuntu terminal, replace ``username`` with your Linux login in both commands.
The ``auth_socket`` plugin verifies that login over the local Unix socket.

.. code-block:: console

   sudo mysql <<'SQL'
   CREATE USER 'username'@'localhost' IDENTIFIED WITH auth_socket;
   CREATE DATABASE IF NOT EXISTS tutorial_mysql CHARACTER SET utf8mb4;
   GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, DROP, REFERENCES
   ON `tutorial\_mysql`.* TO 'username'@'localhost';
   SQL

The escaped underscore in the grant matches the exact database name. Verify
that the account can open the tutorial database over the socket.

.. code-block:: console

   mysql --protocol=SOCKET --socket=/var/run/mysqld/mysqld.sock \
     --user=username tutorial_mysql --execute 'SELECT CURRENT_USER(), DATABASE();'

The result should show ``username@localhost`` and ``tutorial_mysql``.

.. _Neo4j setup:

Neo4j Community Edition
~~~~~~~~~~~~~~~~~~~~~~~

Add the `Neo4j APT repository`_ and install the ``neo4j`` package. The vendor
package pulls in the Java runtime. Enable Ubuntu's ``universe`` repository if
APT cannot find its dependencies.

.. code-block:: console

   sudo apt install curl gpg
   sudo install -d -m 0755 /etc/apt/keyrings
   curl -fsSL https://debian.neo4j.com/neotechnology.gpg.key \
     | sudo gpg --dearmor --yes -o /etc/apt/keyrings/neotechnology.gpg
   sudo chmod a+r /etc/apt/keyrings/neotechnology.gpg
   echo 'deb [signed-by=/etc/apt/keyrings/neotechnology.gpg] https://debian.neo4j.com stable latest' \
     | sudo tee /etc/apt/sources.list.d/neo4j.list > /dev/null
   sudo apt update
   sudo apt install neo4j
   sudo systemctl enable --now neo4j
   systemctl is-active neo4j

On a fresh installation, change the password for the built-in ``neo4j``
account. Run Cypher Shell from your regular terminal and enter ``neo4j`` as
the initial password when prompted, then choose a new password.

.. code-block:: console

   cypher-shell --address bolt://127.0.0.1:7687 --username neo4j --change-password

To make the login available to the tests from a separate session, you can
save the new password in a private local file. Run this in Bash and enter
the password at the hidden prompt.

.. code-block:: console

   (
     umask 077
     install -d -m 700 "$HOME/.config/topodbx" || exit
     read -r -s -p 'Neo4j password: ' topodbx_neo4j_password || exit
     printf '\n'
     printf '%s\n' "$topodbx_neo4j_password" > "$HOME/.config/topodbx/neo4j-password"
     chmod 600 "$HOME/.config/topodbx/neo4j-password"
   )

Verify the Bolt login against the Community Edition database ``neo4j``.
The query should return ``1``.

.. code-block:: console

   NEO4J_PASSWORD="$(cat "$HOME/.config/topodbx/neo4j-password")" \
     cypher-shell --address bolt://127.0.0.1:7687 --username neo4j \
       --database neo4j 'RETURN 1 AS ready;'

License
-------

TopoDBX is distributed under the `MIT License`_.

.. _TopoDBX repository: https://github.com/polyshape/TopoDBX
.. _published user guide and examples: https://polyshape.github.io/TopoDBX/
.. _user guide source: https://github.com/polyshape/TopoDBX/blob/main/docs/guide/index.rst
.. _example sources: https://github.com/polyshape/TopoDBX/tree/main/docs/examples
.. _MIT License: https://github.com/polyshape/TopoDBX/blob/main/LICENSE
.. _SQLite command-line shell: https://sqlite.org/cli.html
.. _DuckDB CLI: https://duckdb.org/docs/installation
.. _TypeDB Linux installer: https://typedb.com/docs/home/install/ce/
.. _Ubuntu PostgreSQL packages: https://ubuntu.com/server/docs/how-to/databases/install-postgresql/
.. _Ubuntu MySQL packages: https://ubuntu.com/server/docs/how-to/databases/install-mysql/
.. _Neo4j APT repository: https://neo4j.com/docs/operations-manual/current/installation/linux/debian/
