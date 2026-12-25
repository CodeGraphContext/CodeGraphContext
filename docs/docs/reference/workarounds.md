# Workarounds and their reasons

Some of the code looks as if it could be simpler. This page lists such places, what they are for, and what happens without them. Each has a comment with the details; read it before you change the code, and run the integration tests with the backend that is named here.

## Database engines

| Engine | What CGC does | Without it | Code |
| --- | --- | --- | --- |
| KuzuDB 0.11 | Never runs `CHECKPOINT` after it deleted a repository. | One of the next queries that write crashes the process with a segmentation fault. | `lost_links` in `tools/indexing/index_state.py` |
| KuzuDB 0.11 | Keeps the number of links of a repository in its `index_state` and compares it later. | When the last links of a table are deleted, links of other repositories can vanish at the next checkpoint, and nobody notices. | `lost_links` in `tools/indexing/index_state.py` |
| KuzuDB | Writes the rows of a batch in groups with the same keys, and an empty string for a missing value. | It refuses the batch, or takes minutes to find a type for a list that some rows do not have. | `_alike` in `persistence/file_batches.py`, `writer.py` |
| KuzuDB, LadybugDB | Counts the rows that a session could not write, and raises an error for them. | The engines' adapter only warns, and a file that is written in part counts as indexed. | `lost_rows` in `core/database_embedded_kuzu.py` |
| LadybugDB | Looks after each batch of links which of them are there, and writes the others again, one by one. | It drops links of a batch now and then without an error ([#1710](https://github.com/CodeGraphContext/CodeGraphContext/issues/1710)). | `core/ladybug_batches.py` |
| LadybugDB | Runs `CHECKPOINT` right after it created the tables of a new database. | After an interruption it cannot read its log, and all that was written before the first checkpoint is lost. | `core/database_embedded_kuzu.py` |
| FalkorDB | Removes NUL characters from the parameters of a query. | It reads the query only up to the first one. | `_without_nul` in `core/database_falkordb.py` |
| FalkorDB | Has no index on `occurrence_index`, and drops the one of earlier versions. | In a graph loaded from disk, it does not find a node by an indexed property that is 0. | `tools/indexing/schema.py` |
| FalkorDB Lite | A process whose index was stopped by one of another process waits for that one before it ends. | The server ends with the process that started it, and the other index loses its database. | `before_shutdown` in `core/database_falkordb.py` |

## Indexing

| What CGC does | Without it | Code |
| --- | --- | --- |
| The state of an index is emptied before anything of the graph changes, and again after the update of a single file. | An index that was interrupted, or that ran beside an update, looks complete, and `cgc index` skips it. | `forget_index_state` in `persistence/writer.py` |
| Of two indexes of one repository, the newer one stops the older one and waits until it writes no more. Indexes of other repositories go on. | The rows of both mix. | `Ownership` in `tools/indexing/index_state.py` |
| No state is recorded if the time of a file changed while the index ran. | The graph has the old content of the file, and the state the hash of the new one. | `IndexState.was_edited` |
| Of a file that declares a module, as in Ruby, the nodes are written alone. | A module can be declared in several files. It is one node with the path of the file written last, by which its members are found. | `_batches` in `tools/indexing/pipeline.py` |
| The hash of the installed code is read when the process starts. | A process that runs on after an upgrade keeps results of the old parsers as those of the new ones. | `CODE` in `tools/indexing/parse_cache.py` |
| A change of `go.mod`, `tsconfig.json` and the like waits until the files saved with it are updated. | After a checkout, links are made to nodes that are about to be replaced. | `_handle_project_config_change` in `core/watcher.py` |
| When a watcher takes over from an index, it also updates files that are not in the graph, whatever their time. | `mv` and `cp -p` keep the old time of a file, and it would be missed. | `catch_up` in `core/watcher.py` |

## Parsing and resolution

| What CGC does | Without it | Code |
| --- | --- | --- |
| Macros before the name of a C++ class or function are read as spaces. | The grammar takes `ENGINE_API` in `class ENGINE_API Engine {` for the name of the class. | `without_macros` in `languages/cpp.py` |
| `new(x)` with a value and type parameters of a Go method are replaced by text of the same length, if the file has errors otherwise. | The grammar does not know this syntax of Go 1.26 and 1.27, and an error can take the rest of the file with it. | `parse_go` in `languages/go.py` |
| Two nodes of a JavaScript tree are compared by their place, not by identity. | Only the last trees are kept, and one that is parsed again has other nodes. | `_is_same` in `resolution/js_constants.py` |
| Following a declaration ends at a certain depth. | Declarations that lead back to themselves never end. They do not compile, but a file that is being edited may have them. | `_MAX_DEPTH` in `resolution/` |
| Facts about the inside of functions are kept packed. | A watcher holds the parsed data of all files, and needs several times the memory. | `languages/packed.py` |
