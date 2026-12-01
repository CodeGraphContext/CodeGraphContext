# Call traversal budgets

Transitive caller/callee queries and call-chain discovery expand one-hop edges in breadth-first order instead of enumerating database paths. Repository filtering applies to every hop. Results retain their existing row fields.

The relationship tool responses for `find_all_callers` and `find_all_callees` include `truncated`, `depth_completed` (the last fully expanded level), and `edge_budget`. A cut level can return a deterministic prefix; it is not counted as completed. A false truncation flag means the requested depth was fully searched.

Call-chain responses additionally expose `search_truncated`: true means the bounded search or enumeration stopped and an empty result does not prove disconnection. Output pagination continues to use `truncated` independently. The search first computes forward and reverse distances and enumerates only the subgraph that can connect the endpoints within the requested depth.

`CGC_CALL_TRAVERSAL_BUDGET` configures the per-direction expansion and chain-enumeration step ceiling (default 10000, positive integer; malformed values use the default). This also bounds queued paths; it does not remove the server query timeout. A larger budget permits more work and memory.

Public transitive queries retain the existing maximum of 500 output edges; their actual `edge_budget` is the smaller of 500 and the configured budget. Call-chain search uses the configured budget, independently of its result-page limit.
