import { useEffect, useState } from "react";
import type { PRGraphData } from "../lib/pr-mock-data";
import type { PRAnalysis } from "../lib/pr-impact-types";

export function usePRAnalysis(data: PRGraphData) {
  const [analysis, setAnalysis] = useState<PRAnalysis>();
  const [status, setStatus] = useState("Preparing the code graph…");
  const [issue, setIssue] = useState("");
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    if (data.metadata.source !== "github") return;
    const controller = new AbortController();
    const { signal } = controller;
    setStatus("Preparing the code graph…");
    setAnalysis(undefined);
    setIssue("");
    const timeout = setTimeout(() => {
      controller.abort();
      setIssue("Indexing timed out. You can retry or inspect the file changes.");
    }, 85000);
    import("../lib/pr-analysis").then(({indexPullRequest}) =>
      indexPullRequest(data, signal, msg => { if (!signal.aborted) setStatus(msg); })
    ).then(result => {
      if (!signal.aborted) setAnalysis(result);
    }).catch(err => {
      if (!signal.aborted) setIssue(err instanceof Error ? err.message : "Indexing failed in this browser.");
    }).finally(() => clearTimeout(timeout));
    return () => { clearTimeout(timeout); controller.abort(); };
  }, [data, attempt]);
  return { analysis, issue, status, retry: () => setAttempt(n => n + 1) };
}
