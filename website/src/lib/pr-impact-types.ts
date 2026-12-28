/** The function-level subset returned by CGC's browser indexer in PR mode. */
export interface CodeNode {
  id: number;
  name: string;
  qualifiedName?: string;
  type: string;
  file: string;
  line_number?: number;
  end_line?: number;
  isTest?: boolean;
  sourceHash?: number;
}

export interface CodeGraph {
  nodes: CodeNode[];
  links: {
    source: number;
    target: number;
    type: string;
    line_number?: number;
    confidence?: "resolved" | "inferred";
  }[];
  files: string[];
  truncated?: boolean;
}

export interface ImpactFunction {
  id: string;
  name: string; // qualified name where available
  file: string;
  line: number;
  end?: number;
  status: "added" | "modified" | "deleted" | "unchanged";
  isTest: boolean;
  revision: "base" | "head";
}

export interface ImpactEdge {
  from: ImpactFunction;
  to: ImpactFunction;
  line?: number; // call site
  inferred: boolean;
}

export interface ImpactPath {
  edges: ImpactEdge[]; // caller first, ending at a changed function
  revision: "base" | "head";
}

export interface ImpactReport {
  changed: ImpactFunction[];
  callers: ImpactFunction[]; // unchanged production callers
  tests: ImpactFunction[]; // linked tests only
  paths: ImpactPath[];
  addedEdges: ImpactEdge[];
  removedEdges: ImpactEdge[];
  nearby: ImpactEdge[];
  notes: string[];
}

export interface ReviewFinding {
  id: string;
  kind: "regression" | "test" | "question";
  title: string;
  detail: string;
  path: ImpactPath;
  /** Source line on the last function of the path, in the same revision. */
  line: number;
  snippet?: string;
  before?: string;
}

export interface PRAnalysis extends ImpactReport {
  findings?: ReviewFinding[];
  filesIndexed: number;
  functionsIndexed: number;
  callsIndexed: number;
  partial: boolean;
  baseCommit?: string;
}
