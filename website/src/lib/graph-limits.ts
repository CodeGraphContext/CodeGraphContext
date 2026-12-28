/** Tracks actual dropped graph entries, not just an exactly full budget. */
export interface GraphTruncation {
  nodes: boolean;
  callEdges: boolean;
}

export class GraphLimitTracker {
  private droppedNodes = false;
  private droppedCallEdges = false;

  allowNode(count: number, limit: number): boolean {
    if (count < limit) return true;
    this.droppedNodes = true;
    return false;
  }

  allowCallEdge(count: number, limit: number): boolean {
    if (count < limit) return true;
    this.droppedCallEdges = true;
    return false;
  }

  get truncation(): GraphTruncation {
    return { nodes: this.droppedNodes, callEdges: this.droppedCallEdges };
  }
}

export function describeGraphTruncation(truncation?: GraphTruncation): string | null {
  const limits = [];
  if (truncation?.nodes === true) limits.push("node");
  if (truncation?.callEdges === true) limits.push("call relationship");
  if (limits.length === 0) return null;
  return `The browser ${limits.join(" and ")} limit was reached. Install CodeGraphContext locally with pip install codegraphcontext to index beyond browser limits.`;
}
