export interface WorkspaceSummary {
  workspace_id: string;
  name: string;
  database_path: string;
  mode: "open" | "contracted";
  description: string;
  builtin: boolean;
  created_at: string;
  table_count?: number;
  tables?: string[];
  relationship_count?: number;
}

export interface ColumnProfile {
  name: string;
  type: string;
  null_count: number;
  null_rate: number;
  distinct_count: number;
  is_unique: boolean;
  min?: string | number | null;
  max?: string | number | null;
  enum_values?: Array<string | number>;
  sample_values?: Array<string | number>;
}

export interface TableProfile {
  table: string;
  row_count: number;
  columns: ColumnProfile[];
  primary_key_candidates: string[];
  description?: string;
}

export interface RelationshipProfile {
  left_table: string;
  left_column: string;
  right_table: string;
  right_column: string;
  relationship: string;
  overlap_keys: number;
  overlap_rate: number;
  fanout_risk: boolean;
}

export interface WorkspaceProfile {
  database_path: string;
  tables: TableProfile[];
  temporal_coverage: Record<string, [string | null, string | null]>;
  primary_key_candidates: Record<string, string[]>;
  relationships: RelationshipProfile[];
  detail_tables: string[];
}

export interface MetricContract {
  metric_id: string;
  display_name: string;
  definition: string;
  grain: string;
  time_field: string | null;
  default_scope: string;
  required_tables: string[];
  critical_rules: string[];
  aliases: string[];
  formula_hint: string;
  is_count: boolean;
}

export interface TablePreview {
  table: string;
  columns: string[];
  rows: Array<Array<unknown>>;
  total_rows: number;
  returned_rows: number;
}

export interface ChartHint {
  type: "kpi" | "line" | "bar" | "table";
  x?: string;
  y?: string[];
  metrics?: string[];
}

export interface ClarificationOption {
  option_id: string;
  kind: "metric_ambiguity" | "relative_time_ambiguity" | "status_scope_ambiguity";
  label: string;
  constraint: string;
  metric_ids: string[];
  resolved_question: string;
}

export interface PeriodSpec {
  label: string;
  start: string;
  end: string;
}

export interface FactorContribution {
  factor: string;
  label: string;
  base_value: number;
  comp_value: number;
  delta: number;
  pct_change: number | null;
  contribution_value: number;
  contribution_share: number | null;
}

export interface FactorDecomposition {
  method: string;
  baseline_total: number;
  comparison_total: number;
  total_delta: number;
  residual: number;
  dominant_factor: string;
  factors: FactorContribution[];
}

export interface DimensionSlice {
  value: string;
  base_value: number;
  comp_value: number;
  delta: number;
  pct_change: number | null;
  share_of_total_delta: number | null;
  base_volume?: number | null;
  comp_volume?: number | null;
}

export interface DimensionBreakdown {
  dimension: string;
  table: string;
  column: string;
  metric_kind: string;
  total_base: number;
  total_comp: number;
  total_delta: number;
  reconciled: boolean;
  reconciliation_gap: number;
  primary_driver: DimensionSlice | null;
  top_positive_drivers: DimensionSlice[];
  top_negative_drags: DimensionSlice[];
  all_slices_count: number;
  receipt_id: string | null;
  verification_status: string;
}

export interface DiagnosticReport {
  workspace_id: string;
  run_id: string;
  trace_id: string;
  question: string;
  decision: "AUTO_DELIVER" | "NEEDS_HUMAN_REVIEW" | "STOP_WITH_DATA_GAP";
  metric_id: string;
  metric_display_name: string;
  metric_kind: string;
  base_period: PeriodSpec | null;
  comp_period: PeriodSpec | null;
  baseline_value: number | null;
  comparison_value: number | null;
  absolute_delta: number | null;
  pct_change: number | null;
  direction: string;
  factor_decomposition: FactorDecomposition | null;
  dimension_breakdowns: DimensionBreakdown[];
  primary_factor: string | null;
  primary_dimension_driver: Record<string, unknown> | null;
  summary_markdown: string;
  narrative_source: string;
  l4_grounding_check: {
    level?: string;
    check_id?: string;
    status?: string;
    message?: string;
    fallback_applied?: boolean;
    evidence?: Record<string, unknown>;
  };
  step_receipts: Array<AuditReceipt & { diagnostic_step?: string }>;
  gap: Record<string, unknown> | null;
  limitations: string[];
  elapsed_ms: number;
}

export interface MetricDraftItem extends MetricContract {
  verified: boolean;
  sample_value?: number | null;
  verification_sql?: string;
  verification_checks?: Array<Record<string, unknown>>;
  detected_traps?: string[];
}

export interface MetricDraftResponse {
  workspace_id: string;
  drafts: MetricDraftItem[];
  detected_traps?: Array<Record<string, unknown>>;
  verified_count: number;
  total_drafted: number;
  saved_metric_ids?: string[];
}

export type FeedbackIssueType =
  | "wrong_metric_or_scope"
  | "wrong_time_window"
  | "wrong_sql_or_join"
  | "missed_or_false_refusal"
  | "ungrounded_narrative"
  | "other";

export type BadCaseResolutionStatus = "OPEN" | "TRIAGED" | "FIXED" | "VERIFIED" | "WONT_FIX";

export interface FeedbackPayload {
  verdict: "thumbs_up" | "thumbs_down";
  question: string;
  conversation_id?: string | null;
  turn_id?: string | null;
  run_id?: string | null;
  trace_id?: string | null;
  receipt_id?: string | null;
  decision?: string | null;
  sql?: string | null;
  answer_text?: string | null;
  issue_type?: FeedbackIssueType;
  user_comment?: string;
  expected_answer?: string;
  expected_sql?: string;
}

export interface BadCaseItem {
  bad_case_id: string;
  task_id: string;
  run_id: string;
  trace_id: string;
  eval_id: string;
  receipt_id: string | null;
  origin_stage: string;
  detected_stage: string;
  failure_category: string;
  failure_sub_type: string;
  direct_cause: string;
  upstream_trigger: string | null;
  ast_diff: Record<string, unknown> | null;
  evidence_refs: Array<Record<string, unknown>>;
  fix_target: string;
  verification_plan: Record<string, unknown>;
  resolution_status: BadCaseResolutionStatus;
  linked_experiment_id: string | null;
  created_at: string;
}

export interface FeedbackStats {
  total: number;
  thumbs_up: number;
  thumbs_down: number;
  satisfaction_rate: number | null;
}

export interface BadCaseSummary {
  total_bad_cases: number;
  by_category: Record<string, number>;
  by_sub_type: Record<string, number>;
  by_fix_target: Record<string, number>;
  eval_gold_suspect_tasks: string[];
  clusters: Array<Record<string, unknown>>;
}

export interface FeedbackResponse {
  feedback_id: string;
  workspace_id: string;
  verdict: "thumbs_up" | "thumbs_down";
  bad_case_id: string | null;
  bad_case: BadCaseItem | null;
  fix_plan: {
    fix_target: string;
    priority: string;
    rationale: string;
    action_items: string[];
  } | null;
  feedback_stats: FeedbackStats;
  store_summary: BadCaseSummary;
}

export interface BadCasesResponse {
  workspace_id: string;
  feedback_stats: FeedbackStats;
  summary: BadCaseSummary;
  items: BadCaseItem[];
}

export interface VerifiedAnswer {
  shape: "scalar" | "table" | "series";
  answer: string;
  key_values: Record<string, unknown>;
  columns: string[];
  rows: Array<Array<unknown>>;
  row_count: number;
  truncated: boolean;
  chart_hint: ChartHint;
  limitations: string[];
  diagnostic_report?: DiagnosticReport;
}

export interface AuditReceipt {
  receipt_id?: string;
  run_id?: string;
  trace_id?: string;
  task_id?: string;
  candidates_summary?: Array<Record<string, unknown>>;
  parsed: boolean | null;
  scope: {
    tables?: string[];
    time_columns?: string[];
    conditions?: Array<{
      scope: string;
      kind: string;
      predicate: string;
      intervals: Array<{
        field: string;
        lower: string | null;
        lower_inclusive: boolean;
        upper: string | null;
        upper_inclusive: boolean;
      }>;
    }>;
    join_grain?: Array<{
      scope: string;
      assessment: string;
      detail_inputs: string[];
      joins: Array<{
        type: string;
        right: string;
        on: string;
        grouped_on_join_key: string[];
      }>;
    }>;
    error?: string;
  };
  cardinality: {
    main_rows: number | null;
    execution_error: string | null;
    probes: Array<{ stage: string; rows?: number; error?: string }>;
  };
  confidence: {
    decision: "AUTO_DELIVER" | "NEEDS_HUMAN_REVIEW" | "STOP_WITH_DATA_GAP";
    votes: number;
    total: number;
    repairs: number;
    branches: Array<{
      sample: number;
      sql: string | null;
      error?: string | null;
      gap?: Record<string, unknown> | null;
      distinct_terms?: string[];
      result?: { columns: string[]; rows: Array<Array<unknown>> } | null;
    }>;
    gap_evidence?: Record<string, unknown> | null;
    error?: string | null;
  };
  reproduce: {
    sql: string | null;
    metric_ids: string[];
    database: string;
    coverage: Record<string, [string | null, string | null]>;
  };
  result?: { columns: string[]; rows: Array<Array<unknown>>; returned_rows: number; truncated: boolean } | null;
}

export interface AnalysisResponse {
  workspace_id: string;
  question: string;
  route: {
    decision: "AUTO_DELIVER" | "NEEDS_HUMAN_REVIEW" | "STOP_WITH_DATA_GAP";
    votes: number;
    total: number;
    threshold: number;
    winner: number | null;
    top2: number[];
  };
  delivery: {
    source: string;
    decision: "AUTO_DELIVER" | "NEEDS_HUMAN_REVIEW" | "STOP_WITH_DATA_GAP";
  };
  answer: VerifiedAnswer | null;
  receipt: AuditReceipt;
  receipt_markdown: string;
  candidates: Array<Record<string, unknown>>;
  elapsed_ms?: number;
  created_at?: string;
  baseline_comparison?: {
    decision: string;
    answer: VerifiedAnswer | null;
    sql: string | null;
    receipt: AuditReceipt;
  };
}

export interface HistoryItem {
  created_at: string;
  question: string;
  n_samples: number;
  decision: string;
  votes: number;
  total: number;
  elapsed_ms: number;
  answer_text: string;
  result: AnalysisResponse;
}

export interface ConversationSummary {
  conversation_id: string;
  workspace_id: string;
  title: string;
  created_at: string;
  updated_at: string;
  turn_count: number;
  last_question: string;
  last_decision: string | null;
  active_topic: string;
}

export interface TurnRecord {
  turn_id: string;
  parent_turn_id: string | null;
  conversation_id: string;
  workspace_id: string;
  created_at: string;
  raw_question: string;
  standalone_question: string;
  referenced_turn_ids: string[];
  intent_route: {
    intent: string;
    requires_execution: boolean;
    standalone_question: string;
    ambiguities?: string[];
    clarification_question?: string;
  };
  context_before: Record<string, unknown>;
  context_after: Record<string, unknown>;
  context_diff: {
    inherited?: string[];
    added?: string[];
    updated?: string[];
    removed?: string[];
  };
  execution_path: string;
  run_id: string | null;
  decision: string | null;
  answer: VerifiedAnswer | null;
  result: { columns: string[]; rows: Array<Array<unknown>>; returned_rows: number; truncated: boolean } | null;
  receipt: AuditReceipt | null;
  receipt_markdown: string;
  clarification_question: string | null;
  clarification_options?: ClarificationOption[];
  ambiguities: string[];
  stale_warning: string | null;
  trace: Record<string, unknown>;
  trace_id?: string | null;
  receipt_id?: string | null;
  candidates?: Array<Record<string, unknown>>;
  route?: {
    decision: "AUTO_DELIVER" | "NEEDS_HUMAN_REVIEW" | "STOP_WITH_DATA_GAP";
    votes: number;
    total: number;
    threshold: number;
    winner: number | null;
    top2: number[];
  } | null;
}

export interface ConversationState {
  conversation_id: string;
  workspace_id: string;
  title: string;
  created_at: string;
  updated_at: string;
  active_context: Record<string, unknown>;
  turns: TurnRecord[];
  summary: string;
  data_fingerprint: string;
  metric_fingerprint: string;
}

async function fetchJson<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, init);
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const body = await res.json();
      if (body?.detail) detail = String(body.detail);
    } catch {
      // ignore
    }
    throw new Error(detail);
  }
  return (await res.json()) as T;
}

export const api = {
  health: () =>
    fetchJson<{ status: string; llm_configured: boolean; model: string | null; supported_extensions: string[] }>(
      "/api/health"
    ),

  listWorkspaces: () => fetchJson<{ workspaces: WorkspaceSummary[] }>("/api/workspaces"),

  uploadWorkspace: (formData: FormData) =>
    fetchJson<{ workspace: WorkspaceSummary; profile: WorkspaceProfile }>("/api/workspaces/upload", {
      method: "POST",
      body: formData,
    }),

  deleteWorkspace: (workspaceId: string) =>
    fetchJson<{ deleted: string }>(`/api/workspaces/${encodeURIComponent(workspaceId)}`, { method: "DELETE" }),

  getProfile: (workspaceId: string, refresh = false) =>
    fetchJson<{ workspace: WorkspaceSummary; profile: WorkspaceProfile }>(
      `/api/workspaces/${encodeURIComponent(workspaceId)}/profile?refresh=${refresh}`
    ),

  previewTable: (workspaceId: string, tableName: string, limit = 25) =>
    fetchJson<TablePreview>(
      `/api/workspaces/${encodeURIComponent(workspaceId)}/tables/${encodeURIComponent(tableName)}/preview?limit=${limit}`
    ),

  listMetrics: (workspaceId: string) =>
    fetchJson<{ workspace_id: string; readonly: boolean; metrics: MetricContract[] }>(
      `/api/workspaces/${encodeURIComponent(workspaceId)}/metrics`
    ),

  upsertMetric: (workspaceId: string, metric: Partial<MetricContract> & { metric_id: string }) =>
    fetchJson<{ metric: MetricContract }>(`/api/workspaces/${encodeURIComponent(workspaceId)}/metrics`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(metric),
    }),

  deleteMetric: (workspaceId: string, metricId: string) =>
    fetchJson<{ deleted: string }>(
      `/api/workspaces/${encodeURIComponent(workspaceId)}/metrics/${encodeURIComponent(metricId)}`,
      { method: "DELETE" }
    ),

  draftMetrics: (workspaceId: string, payload: { max_metrics?: number; auto_save?: boolean } = {}) =>
    fetchJson<MetricDraftResponse>(`/api/workspaces/${encodeURIComponent(workspaceId)}/metrics/draft`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ max_metrics: payload.max_metrics ?? 8, auto_save: payload.auto_save ?? false }),
    }),

  diagnose: (
    workspaceId: string,
    payload: {
      question: string;
      metric_id?: string | null;
      base_start?: string | null;
      base_end?: string | null;
      comp_start?: string | null;
      comp_end?: string | null;
      dimensions?: string[] | null;
      max_dimensions?: number;
      polish_narrative?: boolean;
    }
  ) =>
    fetchJson<DiagnosticReport>(`/api/workspaces/${encodeURIComponent(workspaceId)}/diagnose`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),

  submitFeedback: (workspaceId: string, payload: FeedbackPayload) =>
    fetchJson<FeedbackResponse>(`/api/workspaces/${encodeURIComponent(workspaceId)}/feedback`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),

  listBadCases: (workspaceId: string, status?: string) => {
    const qs = status ? `?status=${encodeURIComponent(status)}` : "";
    return fetchJson<BadCasesResponse>(`/api/workspaces/${encodeURIComponent(workspaceId)}/bad-cases${qs}`);
  },

  updateBadCaseStatus: (workspaceId: string, badCaseId: string, resolution_status: BadCaseResolutionStatus) =>
    fetchJson<{ bad_case: BadCaseItem; summary: BadCaseSummary }>(
      `/api/workspaces/${encodeURIComponent(workspaceId)}/bad-cases/${encodeURIComponent(badCaseId)}`,
      {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ resolution_status }),
      }
    ),

  getHistory: (workspaceId: string) =>
    fetchJson<{ workspace_id: string; history: HistoryItem[] }>(
      `/api/workspaces/${encodeURIComponent(workspaceId)}/history`
    ),

  async analyzeStream(
    workspaceId: string,
    payload: { question: string; n_samples: number; compare_baseline: boolean },
    onProgress: (ev: Record<string, unknown>) => void
  ): Promise<AnalysisResponse> {
    const res = await fetch(`/api/workspaces/${encodeURIComponent(workspaceId)}/analyze/stream`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!res.ok || !res.body) {
      throw new Error(`Analysis request failed (${res.status})`);
    }
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let finalResult: AnalysisResponse | null = null;
    let streamError: string | null = null;

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const blocks = buffer.split("\n\n");
      buffer = blocks.pop() ?? "";
      for (const block of blocks) {
        let evName = "message";
        let dataLine = "";
        for (const line of block.split("\n")) {
          if (line.startsWith("event:")) evName = line.slice(6).trim();
          else if (line.startsWith("data:")) dataLine += line.slice(5).trim();
        }
        if (!dataLine) continue;
        const parsed = JSON.parse(dataLine);
        if (evName === "progress") onProgress(parsed);
        else if (evName === "result") finalResult = parsed as AnalysisResponse;
        else if (evName === "error") streamError = parsed.message || "Unknown analysis error";
      }
    }
    if (streamError) throw new Error(streamError);
    if (!finalResult) throw new Error("Stream ended without final result");
    return finalResult;
  },

  listConversations: (workspaceId: string) =>
    fetchJson<{ workspace_id: string; conversations: ConversationSummary[] }>(
      `/api/workspaces/${encodeURIComponent(workspaceId)}/conversations`
    ),

  createConversation: (workspaceId: string, title = "新对话") =>
    fetchJson<{ conversation: ConversationState }>(
      `/api/workspaces/${encodeURIComponent(workspaceId)}/conversations`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ title }),
      }
    ),

  getConversation: (workspaceId: string, conversationId: string) =>
    fetchJson<{ conversation: ConversationState }>(
      `/api/workspaces/${encodeURIComponent(workspaceId)}/conversations/${encodeURIComponent(conversationId)}`
    ),

  deleteConversation: (workspaceId: string, conversationId: string) =>
    fetchJson<{ deleted: string }>(
      `/api/workspaces/${encodeURIComponent(workspaceId)}/conversations/${encodeURIComponent(conversationId)}`,
      { method: "DELETE" }
    ),

  async streamConversationTurn(
    workspaceId: string,
    conversationId: string,
    payload: {
      question: string;
      n_samples: number;
      referenced_turn_id?: string | null;
      client_turn_id?: string;
      selected_option_id?: string | null;
      check_ambiguity?: boolean;
    },
    onProgress: (ev: Record<string, unknown>) => void
  ): Promise<{ turn: TurnRecord; conversation: ConversationState }> {
    const res = await fetch(
      `/api/workspaces/${encodeURIComponent(workspaceId)}/conversations/${encodeURIComponent(conversationId)}/turns/stream`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      }
    );
    if (!res.ok || !res.body) {
      throw new Error(`Conversation turn failed (${res.status})`);
    }
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let finalResult: { turn: TurnRecord; conversation: ConversationState } | null = null;
    let streamError: string | null = null;

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const blocks = buffer.split("\n\n");
      buffer = blocks.pop() ?? "";
      for (const block of blocks) {
        let evName = "message";
        let dataLine = "";
        for (const line of block.split("\n")) {
          if (line.startsWith("event:")) evName = line.slice(6).trim();
          else if (line.startsWith("data:")) dataLine += line.slice(5).trim();
        }
        if (!dataLine) continue;
        const parsed = JSON.parse(dataLine);
        if (evName === "progress") onProgress(parsed);
        else if (evName === "result") finalResult = parsed;
        else if (evName === "error") streamError = parsed.message || "Unknown conversation error";
      }
    }
    if (streamError) throw new Error(streamError);
    if (!finalResult) throw new Error("Stream ended without turn result");
    return finalResult;
  },
};
