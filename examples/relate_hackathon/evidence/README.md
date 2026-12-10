# Recorded Relate evidence

`relate-proof.zip` contains the complete native Relate directory, the recorded
index/query results, two actual MCP transcripts, reproduction scripts and
production attribution. Extract it into a new directory, as shown in the judge
quick start. A read-only open of the extracted archive was checked: 16,523 nodes,
27,446 relationships and 11 direct `default_database` call sites.

When repacking a native store, preserve **all files and directory entries**,
including its format/coordination files and empty WAL directories. These entries
are needed when opening the store read-only. Close all store connections before
making the archive. OS lock ownership is not carried over by copying the files.

The source paths in the supplied graph refer to the recorded checkout. Counts
and graph queries work after extraction; regenerate the store with `verify.py`
to obtain source paths for your local checkout. Static-call evidence is scoped
to the checks described in the judge guide.
