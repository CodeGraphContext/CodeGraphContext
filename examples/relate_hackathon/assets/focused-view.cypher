MATCH (n)-[rel:CALLS|HEURISTIC_CALLS]->(m:Function)
WHERE m.name = 'default_database'
   OR (n.name = 'index' AND m.name = '_load_credentials')
   OR (n.name = '_load_credentials' AND m.name = 'get_database_manager')
RETURN n, rel, m
UNION ALL
MATCH (n:File)-[rel:CONTAINS]->(m:Function)
WHERE m.name IN ['default_database', 'index', '_load_credentials',
                 'get_database_manager', 'context_create', 'doctor',
                 'resolve_context', 'create_context', '_switch_context_locked']
RETURN n, rel, m
