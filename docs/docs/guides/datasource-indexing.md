# Ingesting Database and Cache Schemas

CGC can ingest live schema metadata into the same graph as source code. These connectors are **datasources**, separate from the graph database used to store CGC's index.

## Drivers and supported sources

| Source | Driver | Extracted metadata |
| --- | --- | --- |
| MySQL / Aurora MySQL | `pymysql` or supported MySQL connector | Tables and columns |
| Cassandra | `cassandra-driver` | Keyspace tables and columns |
| Redis | `redis` (included in the core installation) | Sampled key patterns and key types |

Install optional SQL/Cassandra drivers with:

```bash
pip install "codegraphcontext[datasources]"
```

## Ingest a schema

```bash
cgc datasource mysql --host 127.0.0.1 --port 3306 --user app_user --password YOUR_PASSWORD --database main_db
cgc datasource cassandra --host 127.0.0.1 --port 9042 --keyspace app_keyspace
cgc datasource redis --host 127.0.0.1 --port 6379 --db 0 --max-keys 10000
```

Replace the placeholders with the intended connection settings. Optional `--name` and `--env` identify the datasource. Use `--context` to choose a named CGC graph workspace. MySQL and Cassandra accept `--ssl-verify` and `--ssl-ca-certs`; consult the subcommand's `--help` for authentication and TLS options. The Redis command exposes a bounded scan through `--max-keys`.

The ingesters write `Datasource`, `DbTable`, `DbColumn`, and `RedisKeyPattern` nodes. Tables link to columns using **`HAS_COLUMN`**; tables and patterns link to `Datasource` using **`STORED_IN`**. Useful properties include `DbTable.fqn`, `DbColumn.type`, `DbColumn.is_primary_key`, and `RedisKeyPattern.key_type`.

### Check verified TLS on a test server

Use a disposable graph context and a read-only database account. Use a host listed in the server certificate and a PEM file containing the issuing CA. An explicit CA bundle enables verification even without `--ssl-verify`. To use the system trust store, pass only `--ssl-verify`.

```bash
cgc datasource mysql --host mysql.example.test --user reader --password "$MYSQL_PASSWORD" --database sandbox --ssl-verify --ssl-ca-certs ./test-ca.pem --context tls-test
cgc datasource cassandra --host cassandra.example.test --keyspace sandbox --ssl-verify --ssl-ca-certs ./test-ca.pem --context tls-test
```

Check the table count against the test schema. Repeat with an unrelated CA and confirm the command exits with a connection error before writing any schema metadata. Repeat the MySQL check with each driver installed separately. The [MySQL Connector/Python connection options](https://dev.mysql.com/doc/connector-python/en/connector-python-connectargs.html) control certificate and hostname verification separately.

## Code-to-storage coverage

Source indexing has separate extraction passes for supported Java ORM annotations, SQL/query constructs, MyBatis XML mappers, and Spring Data derived queries. These can write:

- `MAPS_TO`: Class → DbTable.
- `READS` / `WRITES`: Function → DbTable.

Coverage depends on the source construct and whether its target can be resolved. Ingesting schemas does not automatically provide general SQL dataflow, Redis command tracing, foreign-key traversal, or a mapping from every function to every column. `find_datasource_nodes` queries the stored graph; it is not a live connection check.

## Inspect the result

```cypher
MATCH (t:DbTable)-[:HAS_COLUMN]->(c:DbColumn)
RETURN t.fqn, c.name, c.type
LIMIT 50
```

```cypher
MATCH (fn:Function)-[:WRITES]->(table:DbTable)
WHERE table.name = 'orders'
RETURN fn.name, fn.path, fn.line_number, table.fqn
LIMIT 20
```

```cypher
MATCH (pattern:RedisKeyPattern)-[:STORED_IN]->(ds:Datasource)
RETURN ds.name, pattern.pattern, pattern.key_type
LIMIT 20
```

Verify the returned nodes and edges against the source schema and code. See the [graph model](../concepts/graph-model.md) for the stored property contract.
