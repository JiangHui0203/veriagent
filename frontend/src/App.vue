<script setup lang="ts">
import { computed, onMounted, ref, watch } from "vue";
import {
  api,
  type AnalysisResponse,
  type AuditReceipt,
  type BadCaseItem,
  type BadCaseResolutionStatus,
  type BadCasesResponse,
  type ClarificationOption,
  type ConversationState,
  type ConversationSummary,
  type DiagnosticReport,
  type FeedbackResponse,
  type HistoryItem,
  type MetricContract,
  type TablePreview,
  type TableProfile,
  type TurnRecord,
  type WorkspaceProfile,
  type WorkspaceSummary,
} from "./api";
import AuditReceiptPanel from "./components/AuditReceiptPanel.vue";
import DataTable from "./components/DataTable.vue";
import DiagnosticCard from "./components/DiagnosticCard.vue";
import FeedbackDialog, { type FeedbackContext } from "./components/FeedbackDialog.vue";
import MetricDraftDialog from "./components/MetricDraftDialog.vue";
import ResultChart from "./components/ResultChart.vue";
import TurnCard from "./components/TurnCard.vue";
import UploadDialog from "./components/UploadDialog.vue";

const health = ref<{ llm_configured: boolean; model: string | null }>({ llm_configured: false, model: null });
const workspaces = ref<WorkspaceSummary[]>([]);
const activeWorkspaceId = ref<string>("");
const profile = ref<WorkspaceProfile | null>(null);
const metrics = ref<MetricContract[]>([]);
const metricsReadonly = ref(false);
const history = ref<HistoryItem[]>([]);
const conversations = ref<ConversationSummary[]>([]);
const activeConversation = ref<ConversationState | null>(null);
const selectedTurnId = ref<string>("");
const referencedTurnId = ref<string | null>(null);

const sidebarTab = ref<"chats" | "schema" | "metrics" | "governance" | "history">("chats");
const uploadDialog = ref<InstanceType<typeof UploadDialog> | null>(null);
const metricDraftDialog = ref<InstanceType<typeof MetricDraftDialog> | null>(null);
const feedbackDialog = ref<InstanceType<typeof FeedbackDialog> | null>(null);

// Unified center-pane view: Analysis | Table Inspector | Metric Detail | Governance BadCase Console
const centerView = ref<"analysis" | "table" | "metric" | "governance">("analysis");
const selectedTableName = ref<string>("");
const expandedTables = ref<Set<string>>(new Set());
const tablePreview = ref<TablePreview | null>(null);
const tablePreviewLoading = ref(false);
const selectedMetric = ref<MetricContract | null>(null);

// Stage B & C state: 4-step DiagnosticReport + BadCaseStore governance queue + live status toast
const currentDiagnostic = ref<DiagnosticReport | null>(null);
const diagnosing = ref(false);
const badCasesData = ref<BadCasesResponse | null>(null);
const selectedBadCase = ref<BadCaseItem | null>(null);
const turnFeedbackMap = ref<Record<string, "thumbs_up" | "thumbs_down">>({});
const statusToast = ref("");
const pendingFeedbackTurnId = ref<string | null>(null);

// Resizable & collapsible 3-pane layout state
const showLeftPane = ref(true);
const showRightPane = ref(true);
const leftWidth = ref(300);
const rightWidth = ref(360);

const shellGridStyle = computed(() => {
  const cols: string[] = [];
  if (showLeftPane.value) {
    cols.push(`${leftWidth.value}px`, "5px");
  }
  cols.push("minmax(0, 1fr)");
  if (showRightPane.value) {
    cols.push("5px", `${rightWidth.value}px`);
  }
  return { gridTemplateColumns: cols.join(" ") };
});

function startResize(side: "left" | "right", event: PointerEvent) {
  event.preventDefault();
  const startX = event.clientX;
  const initialWidth = side === "left" ? leftWidth.value : rightWidth.value;

  const onMove = (e: PointerEvent) => {
    const delta = e.clientX - startX;
    if (side === "left") {
      leftWidth.value = Math.min(480, Math.max(220, initialWidth + delta));
    } else {
      rightWidth.value = Math.min(560, Math.max(260, initialWidth - delta));
    }
  };
  const onUp = () => {
    window.removeEventListener("pointermove", onMove);
    window.removeEventListener("pointerup", onUp);
  };
  window.addEventListener("pointermove", onMove);
  window.addEventListener("pointerup", onUp);
}

// Analysis state
const question = ref("");
const nSamples = ref<1 | 3 | 5>(3);
const compareBaseline = ref(false);
const running = ref(false);
const progressLog = ref<string[]>([]);
const errorBanner = ref("");
const currentAnalysis = ref<AnalysisResponse | null>(null);

// Quick metric form
const newMetricId = ref("");
const newMetricName = ref("");
const newMetricDef = ref("");

const activeWorkspace = computed(() => workspaces.value.find((w) => w.workspace_id === activeWorkspaceId.value) ?? null);

const selectedTableProfile = computed<TableProfile | null>(() => {
  if (!selectedTableName.value || !profile.value) return null;
  return profile.value.tables.find((t) => t.table === selectedTableName.value) ?? null;
});

const selectedTableRelations = computed(() => {
  if (!selectedTableName.value || !profile.value) return [];
  return profile.value.relationships.filter(
    (r) => r.left_table === selectedTableName.value || r.right_table === selectedTableName.value
  );
});

const starterQuestions = computed(() => {
  if (activeWorkspaceId.value === "olist") {
    return [
      "为什么2017年Q4的支付总额相比2017年Q3大幅增长？",
      "统计 2018-01-01 到 2018-06-30 期间各月的已送达订单量与支付金额趋势",
      "统计 2022-01-01 到 2022-12-31 的订单量（测试时间越界拒答）",
    ];
  }
  const tables = profile.value?.tables ?? [];
  if (!tables.length) return [];
  const first = tables[0].table;
  return [
    `统计 ${first} 表的总行数和关键数值指标汇总`,
    `按主要维度分组统计 ${first} 的 Top 10 排名`,
    `统计 2010-01-01 到 2010-12-31 的数据（测试时间越界拒答）`,
  ];
});

const openBadCasesCount = computed(
  () => (badCasesData.value?.items ?? []).filter((b) => b.resolution_status === "OPEN" || b.resolution_status === "TRIAGED").length
);

const SERIES_PALETTE = ["#2563eb", "#0f766e", "#d97706", "#7c3aed"];

interface ParsedKpi {
  rawKey: string;
  period: string | null;
  label: string;
  metricKey: string;
  color: string;
  value: unknown;
}

function parseKpiKey(rawKey: string): { period: string | null; label: string; metricKey: string } {
  const match = rawKey.match(/^(\d{4}(?:-\d{2}(?:-\d{2})?|-Q[1-4]))[_\s-]+(.+)$/i);
  const humanize = (s: string) =>
    s
      .replace(/[_-]+/g, " ")
      .replace(/\s+/g, " ")
      .trim()
      .replace(/\b\w/g, (ch) => ch.toUpperCase());
  if (match) {
    return { period: match[1], label: humanize(match[2]), metricKey: match[2].toLowerCase() };
  }
  return { period: null, label: humanize(rawKey), metricKey: rawKey.toLowerCase() };
}

const kpiCards = computed<ParsedKpi[]>(() => {
  const ans = currentAnalysis.value?.answer;
  if (!ans) return [];
  const yCols = (ans.chart_hint.y ?? []).map((c) => c.toLowerCase());
  const seenMetrics: string[] = [...yCols];
  return Object.entries(ans.key_values)
    .filter(([k]) => !(ans.shape !== "scalar" && k === "row_count"))
    .map(([rawKey, value]) => {
      const { period, label, metricKey } = parseKpiKey(rawKey);
      let idx = seenMetrics.findIndex((m) => metricKey === m || metricKey.includes(m) || m.includes(metricKey));
      if (idx === -1) {
        idx = seenMetrics.length;
        seenMetrics.push(metricKey);
      }
      const color = SERIES_PALETTE[idx % SERIES_PALETTE.length];
      return { rawKey, period, label, metricKey, color, value };
    });
});

const showChart = computed(() => {
  const ans = currentAnalysis.value?.answer;
  if (!ans || ans.rows.length < 2 || ans.columns.length < 2) return false;
  return ans.chart_hint.type === "bar" || ans.chart_hint.type === "line";
});

async function loadWorkspaces(selectId?: string) {
  const res = await api.listWorkspaces();
  workspaces.value = res.workspaces;
  if (selectId && workspaces.value.some((w) => w.workspace_id === selectId)) {
    activeWorkspaceId.value = selectId;
  } else if (!activeWorkspaceId.value && workspaces.value.length) {
    activeWorkspaceId.value = workspaces.value[0].workspace_id;
  }
}

async function loadBadCases(id: string) {
  if (!id) return;
  try {
    badCasesData.value = await api.listBadCases(id);
  } catch {
    badCasesData.value = null;
  }
}

async function loadWorkspaceDetails(id: string) {
  if (!id) return;
  try {
    const [p, m, h, c, bc] = await Promise.all([
      api.getProfile(id),
      api.listMetrics(id),
      api.getHistory(id),
      api.listConversations(id),
      api.listBadCases(id).catch(() => null),
    ]);
    profile.value = p.profile;
    metrics.value = m.metrics;
    metricsReadonly.value = m.readonly;
    history.value = h.history;
    conversations.value = c.conversations;
    badCasesData.value = bc;
    if (c.conversations.length) {
      const full = await api.getConversation(id, c.conversations[0].conversation_id);
      activeConversation.value = full.conversation;
      const last = full.conversation.turns[full.conversation.turns.length - 1];
      if (last) bindTurnToAudit(last);
    } else {
      activeConversation.value = null;
      selectedTurnId.value = "";
    }
  } catch (err) {
    errorBanner.value = err instanceof Error ? err.message : String(err);
  }
}

function turnToAnalysisResponse(turn: TurnRecord): AnalysisResponse | null {
  if (!turn.receipt) return null;
  const conf = turn.receipt.confidence;
  const decision = (turn.decision as AnalysisResponse["delivery"]["decision"]) || "NEEDS_HUMAN_REVIEW";
  const candidates =
    (turn.candidates && turn.candidates.length > 0 ? turn.candidates : turn.receipt.candidates_summary) ?? [];
  const route = turn.route ?? {
    decision,
    votes: conf.votes ?? 0,
    total: conf.total ?? candidates.length,
    threshold: 1,
    winner: null,
    top2: [],
  };
  return {
    workspace_id: turn.workspace_id,
    question: turn.standalone_question || turn.raw_question,
    route,
    delivery: { source: turn.execution_path, decision },
    answer: turn.answer,
    receipt: turn.receipt,
    receipt_markdown: turn.receipt_markdown || "",
    candidates,
    elapsed_ms: typeof turn.trace?.elapsed_ms === "number" ? turn.trace.elapsed_ms : undefined,
    created_at: turn.created_at,
  };
}

function bindTurnToAudit(turn: TurnRecord) {
  selectedTurnId.value = turn.turn_id;
  const adapted = turnToAnalysisResponse(turn);
  if (adapted) currentAnalysis.value = adapted;
}

async function startNewConversation() {
  if (!activeWorkspaceId.value) return;
  const res = await api.createConversation(activeWorkspaceId.value, "新对话");
  activeConversation.value = res.conversation;
  selectedTurnId.value = "";
  referencedTurnId.value = null;
  currentAnalysis.value = null;
  centerView.value = "analysis";
  const c = await api.listConversations(activeWorkspaceId.value);
  conversations.value = c.conversations;
}

async function openConversation(conversationId: string) {
  if (!activeWorkspaceId.value) return;
  const res = await api.getConversation(activeWorkspaceId.value, conversationId);
  activeConversation.value = res.conversation;
  referencedTurnId.value = null;
  centerView.value = "analysis";
  const last = res.conversation.turns[res.conversation.turns.length - 1];
  if (last) bindTurnToAudit(last);
  else {
    selectedTurnId.value = "";
    currentAnalysis.value = null;
  }
}

async function removeConversation(conversationId: string) {
  if (!activeWorkspaceId.value) return;
  await api.deleteConversation(activeWorkspaceId.value, conversationId);
  if (activeConversation.value?.conversation_id === conversationId) {
    activeConversation.value = null;
    currentAnalysis.value = null;
    selectedTurnId.value = "";
  }
  const c = await api.listConversations(activeWorkspaceId.value);
  conversations.value = c.conversations;
}

watch(activeWorkspaceId, (id) => {
  currentAnalysis.value = null;
  currentDiagnostic.value = null;
  centerView.value = "analysis";
  selectedTableName.value = "";
  selectedMetric.value = null;
  selectedBadCase.value = null;
  expandedTables.value = new Set();
  errorBanner.value = "";
  statusToast.value = "";
  progressLog.value = [];
  if (id) loadWorkspaceDetails(id);
});

function toggleTableExpand(tableName: string) {
  const next = new Set(expandedTables.value);
  if (next.has(tableName)) next.delete(tableName);
  else next.add(tableName);
  expandedTables.value = next;
}

async function openTableDetail(tableName: string) {
  if (!activeWorkspaceId.value) return;
  selectedTableName.value = tableName;
  centerView.value = "table";
  tablePreviewLoading.value = true;
  tablePreview.value = null;
  try {
    tablePreview.value = await api.previewTable(activeWorkspaceId.value, tableName, 30);
  } catch (err) {
    errorBanner.value = err instanceof Error ? err.message : String(err);
  } finally {
    tablePreviewLoading.value = false;
  }
}

function openMetricDetail(metric: MetricContract) {
  selectedMetric.value = metric;
  centerView.value = "metric";
}

function askAboutMetric(metric: MetricContract) {
  question.value = `统计 ${metric.display_name}（${metric.metric_id}）的总体数值与趋势`;
  centerView.value = "analysis";
}

function askAboutTable(tableName: string) {
  question.value = `分析 ${tableName} 表的核心指标与分布情况`;
  centerView.value = "analysis";
}

function selectHistoryItem(item: HistoryItem) {
  currentAnalysis.value = item.result;
  question.value = item.question;
  centerView.value = "analysis";
}

async function addMetric() {
  if (!activeWorkspaceId.value || !newMetricId.value.trim()) return;
  await api.upsertMetric(activeWorkspaceId.value, {
    metric_id: newMetricId.value.trim(),
    display_name: newMetricName.value.trim() || newMetricId.value.trim(),
    definition: newMetricDef.value.trim(),
  });
  newMetricId.value = "";
  newMetricName.value = "";
  newMetricDef.value = "";
  const m = await api.listMetrics(activeWorkspaceId.value);
  metrics.value = m.metrics;
}

async function removeMetric(metricId: string) {
  if (!activeWorkspaceId.value) return;
  await api.deleteMetric(activeWorkspaceId.value, metricId);
  if (selectedMetric.value?.metric_id === metricId) {
    selectedMetric.value = null;
    centerView.value = "analysis";
  }
  const m = await api.listMetrics(activeWorkspaceId.value);
  metrics.value = m.metrics;
}

async function onDraftMetricsSaved(savedIds: string[]) {
  if (!activeWorkspaceId.value) return;
  const m = await api.listMetrics(activeWorkspaceId.value);
  metrics.value = m.metrics;
  statusToast.value = `已保存 ${savedIds.length} 项冷启动指标契约：${savedIds.join(", ")}`;
}

function inspectStepReceipt(rcp: AuditReceipt, title: string) {
  if (!activeWorkspaceId.value) return;
  const dec = rcp.confidence?.decision || "AUTO_DELIVER";
  currentAnalysis.value = {
    workspace_id: activeWorkspaceId.value,
    question: title,
    route: {
      decision: dec,
      votes: rcp.confidence?.votes ?? 1,
      total: rcp.confidence?.total ?? 1,
      threshold: 1,
      winner: 1,
      top2: [1],
    },
    delivery: { source: "diagnostic_workflow", decision: dec },
    answer: null,
    receipt: rcp,
    receipt_markdown: "",
    candidates: [],
  };
  showRightPane.value = true;
}

async function runDiagnostic() {
  const q = question.value.trim();
  if (!q || !activeWorkspaceId.value || diagnosing.value || running.value) return;
  centerView.value = "analysis";
  diagnosing.value = true;
  errorBanner.value = "";
  statusToast.value = "";
  try {
    const rep = await api.diagnose(activeWorkspaceId.value, { question: q });
    currentDiagnostic.value = rep;
    if (rep.step_receipts.length) {
      inspectStepReceipt(rep.step_receipts[0], `Step 1 基线核实 · ${rep.metric_id}`);
    }
    statusToast.value = `四步归因完成：${rep.decision}（签发 ${rep.step_receipts.length} 份步骤回执，${(rep.elapsed_ms / 1000).toFixed(2)}s）`;
  } catch (err) {
    errorBanner.value = err instanceof Error ? err.message : String(err);
  } finally {
    diagnosing.value = false;
  }
}

async function selectClarificationOption(turn: TurnRecord, opt: ClarificationOption) {
  if (!activeWorkspaceId.value || !activeConversation.value || running.value) return;
  centerView.value = "analysis";
  running.value = true;
  errorBanner.value = "";
  progressLog.value = [`已选择澄清口径：${opt.label}`];
  try {
    const out = await api.streamConversationTurn(
      activeWorkspaceId.value,
      activeConversation.value.conversation_id,
      {
        question: opt.resolved_question || opt.label,
        n_samples: nSamples.value,
        referenced_turn_id: turn.turn_id,
        selected_option_id: opt.option_id,
        client_turn_id: `ui_clar_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`,
      },
      (ev) => {
        if (ev.type === "intent_routed") progressLog.value.push(`Intent: ${ev.intent} · Path: ${ev.execution_path}`);
        else if (ev.type === "sample_start") progressLog.value.push(`Running sample ${ev.sample}/${ev.total}...`);
        else if (ev.type === "sample_done") progressLog.value.push(`Sample #${ev.sample}: ${ev.status}`);
        else if (ev.type === "turn_completed") progressLog.value.push(`Turn completed: ${ev.decision}`);
      }
    );
    activeConversation.value = out.conversation;
    bindTurnToAudit(out.turn);
    const c = await api.listConversations(activeWorkspaceId.value);
    conversations.value = c.conversations;
  } catch (err) {
    errorBanner.value = err instanceof Error ? err.message : String(err);
  } finally {
    running.value = false;
  }
}

async function handleTurnFeedback(turn: TurnRecord, verdict: "thumbs_up" | "thumbs_down") {
  if (!activeWorkspaceId.value) return;
  const ctx: FeedbackContext = {
    question: turn.standalone_question || turn.raw_question,
    conversation_id: turn.conversation_id,
    turn_id: turn.turn_id,
    run_id: turn.run_id,
    trace_id: turn.trace_id ?? null,
    receipt_id: turn.receipt_id ?? turn.receipt?.receipt_id ?? null,
    decision: turn.decision,
    sql: turn.receipt?.reproduce?.sql ?? null,
    answer_text: turn.answer?.answer ?? "",
  };
  if (verdict === "thumbs_up") {
    try {
      await api.submitFeedback(activeWorkspaceId.value, { verdict: "thumbs_up", ...ctx });
      turnFeedbackMap.value = { ...turnFeedbackMap.value, [turn.turn_id]: "thumbs_up" };
      statusToast.value = `已记录正面反馈（轮次 ${turn.turn_id}）。`;
      await loadBadCases(activeWorkspaceId.value);
    } catch (err) {
      errorBanner.value = err instanceof Error ? err.message : String(err);
    }
    return;
  }
  pendingFeedbackTurnId.value = turn.turn_id;
  feedbackDialog.value?.open(ctx);
}

async function handleDiagnosticFeedback(verdict: "thumbs_up" | "thumbs_down") {
  if (!activeWorkspaceId.value || !currentDiagnostic.value) return;
  const rep = currentDiagnostic.value;
  const ctx: FeedbackContext = {
    question: rep.question,
    run_id: rep.run_id,
    trace_id: rep.trace_id,
    receipt_id: rep.step_receipts[0]?.receipt_id ?? null,
    decision: rep.decision,
    sql: rep.step_receipts[0]?.reproduce?.sql ?? null,
    answer_text: rep.summary_markdown,
  };
  if (verdict === "thumbs_up") {
    try {
      await api.submitFeedback(activeWorkspaceId.value, { verdict: "thumbs_up", ...ctx });
      statusToast.value = "已记录归因报告正面反馈。";
      await loadBadCases(activeWorkspaceId.value);
    } catch (err) {
      errorBanner.value = err instanceof Error ? err.message : String(err);
    }
    return;
  }
  pendingFeedbackTurnId.value = null;
  feedbackDialog.value?.open(ctx);
}

async function onFeedbackSubmitted(res: FeedbackResponse) {
  if (pendingFeedbackTurnId.value) {
    turnFeedbackMap.value = { ...turnFeedbackMap.value, [pendingFeedbackTurnId.value]: "thumbs_down" };
    pendingFeedbackTurnId.value = null;
  }
  statusToast.value = `已入库 BadCase ${res.bad_case_id} → 分流目标：${res.bad_case?.fix_target}`;
  if (activeWorkspaceId.value) {
    await loadBadCases(activeWorkspaceId.value);
  }
}

async function changeBadCaseStatus(item: BadCaseItem, nextStatus: BadCaseResolutionStatus) {
  if (!activeWorkspaceId.value) return;
  try {
    const res = await api.updateBadCaseStatus(activeWorkspaceId.value, item.bad_case_id, nextStatus);
    if (selectedBadCase.value?.bad_case_id === item.bad_case_id) {
      selectedBadCase.value = res.bad_case;
    }
    statusToast.value = `BadCase ${item.bad_case_id} 状态已更新为 ${nextStatus}`;
    await loadBadCases(activeWorkspaceId.value);
  } catch (err) {
    errorBanner.value = err instanceof Error ? err.message : String(err);
  }
}

function openGovernanceConsole(item?: BadCaseItem) {
  selectedBadCase.value = item ?? badCasesData.value?.items[0] ?? null;
  centerView.value = "governance";
}

function onPromptKeydown(e: KeyboardEvent) {
  if (e.isComposing) return;
  if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
    e.preventDefault();
    runAnalysis();
  }
}

async function runAnalysis() {
  const q = question.value.trim();
  if (!q || !activeWorkspaceId.value || running.value) return;
  centerView.value = "analysis";
  running.value = true;
  errorBanner.value = "";
  progressLog.value = ["Connecting to VeriAgent Multi-Turn Harness..."];
  try {
    // Use multi-turn conversation engine unless explicit Compare n=1 baseline mode is toggled.
    if (compareBaseline.value && nSamples.value > 1) {
      const res = await api.analyzeStream(
        activeWorkspaceId.value,
        { question: q, n_samples: nSamples.value, compare_baseline: true },
        (ev) => {
          if (ev.type === "sample_start") progressLog.value.push(`Running independent sample ${ev.sample}/${ev.total}...`);
          else if (ev.type === "sample_done")
            progressLog.value.push(`Sample #${ev.sample}: ${ev.status} (repairs: ${ev.repairs})`);
          else if (ev.type === "baseline_start") progressLog.value.push("Running single-shot baseline (n=1) comparison...");
          else if (ev.type === "completed")
            progressLog.value.push(`Completed: ${ev.decision} (${ev.votes}/${ev.total} votes)`);
        }
      );
      currentAnalysis.value = res;
      const h = await api.getHistory(activeWorkspaceId.value);
      history.value = h.history;
      return;
    }

    if (!activeConversation.value) {
      const created = await api.createConversation(activeWorkspaceId.value, q.slice(0, 32));
      activeConversation.value = created.conversation;
    }
    const convId = activeConversation.value.conversation_id;
    const out = await api.streamConversationTurn(
      activeWorkspaceId.value,
      convId,
      {
        question: q,
        n_samples: nSamples.value,
        referenced_turn_id: referencedTurnId.value,
        client_turn_id: `ui_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`,
      },
      (ev) => {
        if (ev.type === "context_loaded") progressLog.value.push(`Loaded conversation context (${ev.turn_count} prior turns)`);
        else if (ev.type === "intent_routed")
          progressLog.value.push(`Intent: ${ev.intent} · Path: ${ev.execution_path}`);
        else if (ev.type === "question_rewritten")
          progressLog.value.push(`Rewritten: ${ev.standalone_question}`);
        else if (ev.type === "evidence_reuse")
          progressLog.value.push(`Reusing verified evidence from ${ev.referenced_turn_id} (0 SQL calls)`);
        else if (ev.type === "sample_start") progressLog.value.push(`Running independent sample ${ev.sample}/${ev.total}...`);
        else if (ev.type === "sample_done")
          progressLog.value.push(`Sample #${ev.sample}: ${ev.status} (repairs: ${ev.repairs})`);
        else if (ev.type === "turn_completed")
          progressLog.value.push(`Turn completed: ${ev.decision}`);
      }
    );
    activeConversation.value = out.conversation;
    bindTurnToAudit(out.turn);
    question.value = "";
    referencedTurnId.value = null;
    const c = await api.listConversations(activeWorkspaceId.value);
    conversations.value = c.conversations;
  } catch (err) {
    errorBanner.value = err instanceof Error ? err.message : String(err);
  } finally {
    running.value = false;
  }
}

function onWorkspaceCreated(ws: WorkspaceSummary) {
  loadWorkspaces(ws.workspace_id);
}

function formatKpi(val: unknown): string {
  if (typeof val === "number") {
    return Number.isInteger(val) ? val.toLocaleString() : val.toLocaleString(undefined, { maximumFractionDigits: 2 });
  }
  return String(val ?? "—");
}

onMounted(async () => {
  try {
    health.value = await api.health();
    await loadWorkspaces();
  } catch {
    errorBanner.value = "Cannot reach VeriAgent API on /api. Start backend with: python -m veriagent.api";
  }
});
</script>

<template>
  <div class="studio-shell" :style="shellGridStyle">
    <!-- Left Sidebar -->
    <aside v-if="showLeftPane" class="sidebar">
      <div class="brand">
        <div class="brand-mark">VA</div>
        <div class="brand-text">
          <div class="brand-name">VeriAgent Studio</div>
          <div class="brand-sub">可验证数据分析工作台</div>
        </div>
      </div>

      <div class="ws-section">
        <div class="ws-head">
          <span class="section-label">数据空间</span>
          <button type="button" class="btn btn-primary btn-xs" @click="uploadDialog?.open()">+ Upload</button>
        </div>
        <div class="ws-list">
          <button
            v-for="ws in workspaces"
            :key="ws.workspace_id"
            type="button"
            class="ws-item"
            :class="{ active: ws.workspace_id === activeWorkspaceId }"
            @click="activeWorkspaceId = ws.workspace_id"
          >
            <div class="ws-item-title">{{ ws.name }}</div>
            <div class="ws-item-meta">
              {{ ws.table_count ?? 0 }} 张表 · {{ ws.mode === "contracted" ? "标准契约" : "自由探索" }}
            </div>
          </button>
        </div>
      </div>

      <div class="side-tabs">
        <button type="button" :class="{ active: sidebarTab === 'chats' }" @click="sidebarTab = 'chats'">
          对话
        </button>
        <button type="button" :class="{ active: sidebarTab === 'schema' }" @click="sidebarTab = 'schema'">
          Schema
        </button>
        <button type="button" :class="{ active: sidebarTab === 'metrics' }" @click="sidebarTab = 'metrics'">
          指标
        </button>
        <button type="button" :class="{ active: sidebarTab === 'governance' }" @click="sidebarTab = 'governance'">
          治理<template v-if="openBadCasesCount"> ({{ openBadCasesCount }})</template>
        </button>
        <button type="button" :class="{ active: sidebarTab === 'history' }" @click="sidebarTab = 'history'">
          历史
        </button>
      </div>

      <div class="side-body">
        <!-- Conversations List -->
        <div v-if="sidebarTab === 'chats'" class="conv-list">
          <button type="button" class="btn btn-primary btn-xs new-conv-btn" @click="startNewConversation">
            + 新建多轮对话
          </button>
          <p v-if="!conversations.length" class="muted-note">暂无会话，直接提问即可自动开启新对话。</p>
          <div
            v-for="conv in conversations"
            :key="conv.conversation_id"
            class="conv-item"
            :class="{ selected: activeConversation?.conversation_id === conv.conversation_id }"
            @click="openConversation(conv.conversation_id)"
          >
            <div class="conv-item-head">
              <strong class="conv-title">{{ conv.title }}</strong>
              <button
                type="button"
                class="icon-btn"
                aria-label="删除会话"
                @click.stop="removeConversation(conv.conversation_id)"
              >
                ✕
              </button>
            </div>
            <div class="conv-meta">
              {{ conv.turn_count }} 轮
              <span v-if="conv.last_decision" class="pill">{{ conv.last_decision }}</span>
            </div>
          </div>
        </div>

        <!-- Schema Explorer (Collapsible + Click to open center Table Inspector) -->
        <div v-else-if="sidebarTab === 'schema' && profile" class="schema-list">
          <div
            v-for="tbl in profile.tables"
            :key="tbl.table"
            class="table-card"
            :class="{ selected: centerView === 'table' && selectedTableName === tbl.table }"
          >
            <div class="table-card-head">
              <button
                type="button"
                class="collapse-btn"
                :aria-expanded="expandedTables.has(tbl.table)"
                :aria-label="`展开或折叠 ${tbl.table} 字段`"
                @click.stop="toggleTableExpand(tbl.table)"
              >
                {{ expandedTables.has(tbl.table) ? "▾" : "▸" }}
              </button>
              <button type="button" class="table-select-btn" @click="openTableDetail(tbl.table)">
                <span class="table-name" :title="tbl.table">{{ tbl.table }}</span>
                <span class="row-badge">{{ tbl.row_count.toLocaleString() }} 行</span>
              </button>
            </div>
            <ul v-if="expandedTables.has(tbl.table)" class="col-list">
              <li v-for="col in tbl.columns" :key="col.name">
                <span class="col-name" :title="col.name">
                  {{ col.name }}
                  <span v-if="tbl.primary_key_candidates.includes(col.name)" class="pk-tag">PK</span>
                </span>
                <span class="col-type" :title="col.type">{{ col.type }}</span>
              </li>
            </ul>
          </div>

          <div v-if="profile.relationships.length" class="rel-block">
            <div class="section-label">自动推断的表间关系</div>
            <div v-for="(r, idx) in profile.relationships" :key="idx" class="rel-item">
              <code>{{ r.left_table }}.{{ r.left_column }}</code>
              <span>→</span>
              <code>{{ r.right_table }}.{{ r.right_column }}</code>
              <span class="pill" :class="{ 'warn-pill': r.fanout_risk }">{{ r.relationship }}</span>
            </div>
          </div>
        </div>

        <!-- Metrics Explorer (Clickable -> Center Metric Detail + Cold-Start Drafter) -->
        <div v-else-if="sidebarTab === 'metrics'" class="metrics-pane">
          <button
            v-if="activeWorkspaceId"
            type="button"
            class="btn btn-primary btn-xs new-conv-btn"
            style="margin-bottom: 8px"
            @click="metricDraftDialog?.open()"
          >
            ✨ 自动生成冷启动指标草案
          </button>
          <div
            v-for="m in metrics"
            :key="m.metric_id"
            class="metric-card clickable"
            :class="{ selected: centerView === 'metric' && selectedMetric?.metric_id === m.metric_id }"
            @click="openMetricDetail(m)"
          >
            <div class="metric-head">
              <strong class="metric-title">{{ m.display_name }}</strong>
              <button
                v-if="!metricsReadonly"
                type="button"
                class="icon-btn"
                aria-label="删除指标"
                @click.stop="removeMetric(m.metric_id)"
              >
                ✕
              </button>
            </div>
            <div class="metric-id"><code>{{ m.metric_id }}</code></div>
            <p class="metric-def clamp-2">{{ m.definition }}</p>
          </div>

          <form v-if="!metricsReadonly && activeWorkspaceId" class="metric-form" @submit.prevent="addMetric">
            <div class="section-label">新增业务指标契约</div>
            <input v-model="newMetricId" type="text" name="metric_id" placeholder="metric_id（如 gross_margin）" required />
            <input v-model="newMetricName" type="text" name="display_name" placeholder="指标中文/显示名" />
            <input v-model="newMetricDef" type="text" name="definition" placeholder="计算口径或 SQL 规则说明" />
            <button type="submit" class="btn btn-secondary btn-xs">保存指标</button>
          </form>
        </div>

        <!-- Governance BadCaseStore Queue -->
        <div v-else-if="sidebarTab === 'governance'" class="gov-pane">
          <div class="gov-mini-stats">
            <span>👍 {{ badCasesData?.feedback_stats.thumbs_up ?? 0 }}</span>
            <span>👎 {{ badCasesData?.feedback_stats.thumbs_down ?? 0 }}</span>
            <span>BadCase {{ badCasesData?.items.length ?? 0 }}</span>
          </div>
          <button
            type="button"
            class="btn btn-secondary btn-xs new-conv-btn"
            style="margin-bottom: 8px"
            @click="openGovernanceConsole()"
          >
            打开完整治理面板
          </button>
          <p v-if="!badCasesData?.items.length" class="muted-note">
            暂无在线报错记录。在任意分析结果点击「👎 报错入库」即可自动运行 RCA 并入库。
          </p>
          <button
            v-for="bc in badCasesData?.items ?? []"
            :key="bc.bad_case_id"
            type="button"
            class="history-item"
            :class="{ selected: centerView === 'governance' && selectedBadCase?.bad_case_id === bc.bad_case_id }"
            @click="openGovernanceConsole(bc)"
          >
            <div class="history-q">{{ bc.direct_cause }}</div>
            <div class="history-meta">
              <span class="pill">{{ bc.failure_sub_type }}</span>
              <span
                class="badge"
                :class="bc.resolution_status === 'VERIFIED' || bc.resolution_status === 'FIXED' ? 'badge-green' : 'badge-yellow'"
              >
                {{ bc.resolution_status }}
              </span>
            </div>
          </button>
        </div>

        <!-- History (Clickable -> Center Analysis View) -->
        <div v-else-if="sidebarTab === 'history'" class="history-list">
          <p v-if="!history.length" class="muted-note">当前数据空间还没有分析记录。</p>
          <button
            v-for="(item, idx) in history"
            :key="idx"
            type="button"
            class="history-item"
            :class="{ selected: centerView === 'analysis' && currentAnalysis?.created_at === item.created_at }"
            @click="selectHistoryItem(item)"
          >
            <div class="history-q">{{ item.question }}</div>
            <div class="history-meta">
              <span
                class="badge"
                :class="
                  item.decision === 'AUTO_DELIVER'
                    ? 'badge-green'
                    : item.decision === 'STOP_WITH_DATA_GAP'
                      ? 'badge-red'
                      : 'badge-yellow'
                "
              >
                {{ item.decision }} ({{ item.votes }}/{{ item.total }})
              </span>
            </div>
          </button>
        </div>
      </div>
    </aside>

    <div
      v-if="showLeftPane"
      class="pane-resizer"
      role="separator"
      aria-orientation="vertical"
      aria-label="调整左侧栏宽度"
      @pointerdown="startResize('left', $event)"
    />

    <!-- Center Main Analysis Stage -->
    <main class="main-stage">
      <header class="topbar">
        <div class="topbar-left">
          <button
            type="button"
            class="pane-toggle-btn"
            :class="{ active: showLeftPane }"
            title="显示或隐藏左侧数据栏"
            @click="showLeftPane = !showLeftPane"
          >
            ◧
          </button>
          <span class="active-ws-name">{{ activeWorkspace?.name || "请选择数据空间" }}</span>
          <span v-if="activeWorkspace" class="badge badge-neutral">
            {{ activeWorkspace.mode === "contracted" ? "标准契约" : "自由探索" }}
          </span>
        </div>
        <div class="topbar-right">
          <div class="control-inline">
            <span class="section-label">VOTES</span>
            <button type="button" class="help-tip" aria-label="什么是 Votes 投票次数">
              ?
              <span class="tip-bubble">
                独立采样投票次数：让 Agent 独立生成并执行多次 SQL，结果一致才绿灯自动交付；选 n=3 或 n=5 可大幅减少大模型偶发算错或口径漂移。
              </span>
            </button>
            <div class="segmented">
              <button
                v-for="n in [1, 3, 5] as const"
                :key="n"
                type="button"
                :class="{ active: nSamples === n }"
                @click="nSamples = n"
              >
                n={{ n }}
              </button>
            </div>
          </div>

          <div class="checkbox-inline">
            <label class="checkbox-label" :class="{ muted: nSamples === 1 }">
              <input v-model="compareBaseline" type="checkbox" :disabled="nSamples === 1" />
              <span>{{ nSamples > 1 ? `对比 n=${nSamples} vs 裸跑(n=1)` : "选 n≥3 可对比裸跑" }}</span>
            </label>
            <button type="button" class="help-tip tip-right" aria-label="什么是对比模式">
              ?
              <span class="tip-bubble">
                对比模式：在运行当前 n={{ nSamples }} 投票审核的同时，额外跑一次不带投票的裸模型（n=1）并排展示，直观对比审核机制拦下了哪些错误。
              </span>
            </button>
          </div>

          <span class="badge" :class="health.llm_configured ? 'badge-green' : 'badge-yellow'">
            {{ health.llm_configured ? health.model || "LLM Ready" : "LLM Not Configured" }}
          </span>

          <button
            type="button"
            class="pane-toggle-btn"
            :class="{ active: showRightPane }"
            title="显示或隐藏右侧审核回执栏"
            @click="showRightPane = !showRightPane"
          >
            ◨
          </button>
        </div>
      </header>

      <div class="stage-content">
        <div v-if="errorBanner" class="error-box" role="alert">{{ errorBanner }}</div>
        <div v-if="statusToast" class="toast-box" role="status" aria-live="polite">
          <span>{{ statusToast }}</span>
          <button type="button" class="icon-btn" aria-label="关闭提示" @click="statusToast = ''">✕</button>
        </div>

        <!-- VIEW 1: Table Detail & Data Preview -->
        <template v-if="centerView === 'table' && selectedTableProfile">
          <section class="detail-panel">
            <div class="detail-head">
              <div>
                <div class="detail-kicker">DATA TABLE INSPECTOR</div>
                <h2 class="detail-title">{{ selectedTableProfile.table }}</h2>
                <p class="detail-sub">
                  {{ selectedTableProfile.row_count.toLocaleString() }} 行 ·
                  {{ selectedTableProfile.columns.length }} 个字段
                  <template v-if="selectedTableProfile.description"> · {{ selectedTableProfile.description }}</template>
                </p>
              </div>
              <div class="detail-actions">
                <button type="button" class="btn btn-primary btn-xs" @click="askAboutTable(selectedTableProfile.table)">
                  针对此表提问
                </button>
                <button type="button" class="btn btn-secondary btn-xs" @click="centerView = 'analysis'">
                  ← 返回分析
                </button>
              </div>
            </div>

            <div v-if="selectedTableRelations.length" class="detail-section">
              <div class="section-label">表间关联关系</div>
              <div class="rel-chips">
                <div v-for="(r, idx) in selectedTableRelations" :key="idx" class="rel-item">
                  <code>{{ r.left_table }}.{{ r.left_column }}</code>
                  <span>→</span>
                  <code>{{ r.right_table }}.{{ r.right_column }}</code>
                  <span class="pill" :class="{ 'warn-pill': r.fanout_risk }">{{ r.relationship }}</span>
                </div>
              </div>
            </div>

            <div class="detail-section">
              <div class="section-label" style="margin-bottom: 8px">字段画像（类型、空值率、取值范围/样例）</div>
              <DataTable
                :columns="['字段名', '类型', '唯一值数', '空值率', '范围 / 常见取值']"
                :rows="
                  selectedTableProfile.columns.map((c) => [
                    c.name + (selectedTableProfile!.primary_key_candidates.includes(c.name) ? ' [PK]' : ''),
                    c.type,
                    c.distinct_count,
                    (c.null_rate * 100).toFixed(1) + '%',
                    c.min !== undefined && c.max !== undefined
                      ? `${c.min} ~ ${c.max}`
                      : (c.enum_values || c.sample_values || []).slice(0, 4).join(', ') || '—',
                  ])
                "
                :caption="`${selectedTableProfile.table} 字段画像`"
                max-height="260px"
              />
            </div>

            <div class="detail-section">
              <div class="section-label" style="margin-bottom: 8px">
                真实数据预览（前 {{ tablePreview?.returned_rows ?? 0 }} 行，只读查询）
              </div>
              <p v-if="tablePreviewLoading" class="muted-note">正在加载数据预览...</p>
              <DataTable
                v-else-if="tablePreview"
                :columns="tablePreview.columns"
                :rows="tablePreview.rows"
                :caption="`${tablePreview.table} 数据预览`"
                max-height="360px"
              />
            </div>
          </section>
        </template>

        <!-- VIEW 2: Metric Contract Detail -->
        <template v-else-if="centerView === 'metric' && selectedMetric">
          <section class="detail-panel">
            <div class="detail-head">
              <div>
                <div class="detail-kicker">METRIC CONTRACT</div>
                <h2 class="detail-title">{{ selectedMetric.display_name }}</h2>
                <p class="detail-sub">
                  指标 ID：<code>{{ selectedMetric.metric_id }}</code>
                  <template v-if="selectedMetric.grain"> · 粒度：{{ selectedMetric.grain }}</template>
                  <template v-if="selectedMetric.default_scope"> · 默认范围：{{ selectedMetric.default_scope }}</template>
                </p>
              </div>
              <div class="detail-actions">
                <button type="button" class="btn btn-primary btn-xs" @click="askAboutMetric(selectedMetric)">
                  用这个指标提问
                </button>
                <button type="button" class="btn btn-secondary btn-xs" @click="centerView = 'analysis'">
                  ← 返回分析
                </button>
              </div>
            </div>

            <div class="detail-section">
              <div class="section-label">业务口径定义</div>
              <p class="detail-body-text">{{ selectedMetric.definition || "暂无详细定义" }}</p>
            </div>

            <div class="meta-grid">
              <div class="meta-box">
                <div class="section-label">依赖物理表</div>
                <div class="meta-val">
                  {{ selectedMetric.required_tables.length ? selectedMetric.required_tables.join(", ") : "自动识别" }}
                </div>
              </div>
              <div class="meta-box">
                <div class="section-label">时间基准字段</div>
                <div class="meta-val"><code>{{ selectedMetric.time_field || "自动识别" }}</code></div>
              </div>
            </div>

            <div v-if="selectedMetric.critical_rules.length" class="detail-section">
              <div class="section-label">强制审核规则</div>
              <ul class="rule-list">
                <li v-for="(rule, idx) in selectedMetric.critical_rules" :key="idx">{{ rule }}</li>
              </ul>
            </div>

            <div v-if="selectedMetric.aliases.length" class="detail-section">
              <div class="section-label">同义词 / 别名</div>
              <div class="chip-row">
                <span v-for="(a, idx) in selectedMetric.aliases" :key="idx" class="pill">{{ a }}</span>
              </div>
            </div>
          </section>
        </template>

        <!-- VIEW 2B: Plane 3 BadCaseStore Governance Console -->
        <template v-else-if="centerView === 'governance'">
          <section class="detail-panel">
            <div class="detail-head">
              <div>
                <div class="detail-kicker">PLANE 3 · ONLINE FEEDBACK &amp; BAD CASE GOVERNANCE</div>
                <h2 class="detail-title">在线纠错与根因治理队列（BadCaseStore）</h2>
                <p class="detail-sub">
                  累计反馈 {{ badCasesData?.feedback_stats.total ?? 0 }} 次
                  （👍 {{ badCasesData?.feedback_stats.thumbs_up ?? 0 }} · 👎 {{ badCasesData?.feedback_stats.thumbs_down ?? 0 }}）
                  · Bad Case 总计 {{ badCasesData?.summary.total_bad_cases ?? 0 }} 条
                </p>
              </div>
              <div class="detail-actions">
                <button type="button" class="btn btn-secondary btn-xs" @click="centerView = 'analysis'">
                  ← 返回分析
                </button>
              </div>
            </div>

            <div v-if="badCasesData && Object.keys(badCasesData.summary.by_fix_target || {}).length" class="detail-section">
              <div class="section-label">FixRouter 修复目标分流统计</div>
              <div class="chip-row">
                <span v-for="(cnt, target) in badCasesData.summary.by_fix_target" :key="target" class="pill">
                  {{ target }}: {{ cnt }}
                </span>
              </div>
            </div>

            <div v-if="!badCasesData?.items.length" class="muted-note">
              当前工作区暂无 Bad Case 记录。在分析或归因卡片点击「👎 报错入库」即可形成完整治理闭环。
            </div>

            <div v-else class="bc-list">
              <article
                v-for="bc in badCasesData.items"
                :key="bc.bad_case_id"
                class="bc-card"
                :class="{ active: selectedBadCase?.bad_case_id === bc.bad_case_id }"
              >
                <div class="bc-card-head">
                  <div class="bc-tags">
                    <code>{{ bc.bad_case_id }}</code>
                    <span class="pill">{{ bc.failure_category }} / {{ bc.failure_sub_type }}</span>
                    <span class="badge badge-neutral">→ {{ bc.fix_target }}</span>
                    <span
                      class="badge"
                      :class="bc.resolution_status === 'VERIFIED' || bc.resolution_status === 'FIXED' ? 'badge-green' : 'badge-yellow'"
                    >
                      {{ bc.resolution_status }}
                    </span>
                  </div>
                  <div class="bc-actions">
                    <button
                      v-for="st in (['TRIAGED', 'FIXED', 'VERIFIED', 'WONT_FIX'] as const)"
                      :key="st"
                      type="button"
                      class="mini-btn"
                      :disabled="bc.resolution_status === st"
                      @click="changeBadCaseStatus(bc, st)"
                    >
                      {{ st }}
                    </button>
                  </div>
                </div>
                <p class="bc-cause">{{ bc.direct_cause }}</p>
                <div class="bc-meta">
                  <span v-if="bc.receipt_id">回执: <code>{{ bc.receipt_id }}</code></span>
                  <span>Trace: <code>{{ bc.trace_id }}</code></span>
                  <span v-if="bc.ast_diff" class="badge badge-green">含实时 SQL AST-Diff 证据</span>
                </div>
              </article>
            </div>
          </section>
        </template>

        <!-- VIEW 3: Natural Language Analysis (Default) -->
        <template v-else>
          <!-- Active Conversation Bar -->
          <div v-if="activeConversation && activeConversation.turns.length" class="conv-banner">
            <div class="conv-banner-left">
              <span class="section-label">当前会话</span>
              <strong>{{ activeConversation.title }}</strong>
              <span class="pill">{{ activeConversation.turns.length }} 轮</span>
            </div>
            <button type="button" class="btn btn-secondary btn-xs" @click="startNewConversation">
              + 开启新任务
            </button>
          </div>

          <!-- Multi-Turn Conversation Feed -->
          <div v-if="activeConversation && activeConversation.turns.length && !compareBaseline" class="turn-feed">
            <TurnCard
              v-for="(turn, idx) in activeConversation.turns"
              :key="turn.turn_id"
              :turn="turn"
              :index="idx"
              :selected-for-audit="selectedTurnId === turn.turn_id"
              :feedback-state="turnFeedbackMap[turn.turn_id] ?? null"
              :running="running"
              @inspect-audit="bindTurnToAudit"
              @inspect-step-receipt="inspectStepReceipt"
              @follow-up-from="(t) => (referencedTurnId = t.turn_id)"
              @select-clarification="selectClarificationOption"
              @feedback="handleTurnFeedback"
            />
          </div>

          <!-- Standalone 4-Step Diagnostic Attribution Report (when invoked via 🔍 四步归因) -->
          <DiagnosticCard
            v-if="currentDiagnostic"
            :report="currentDiagnostic"
            @inspect-step-receipt="inspectStepReceipt"
            @report-feedback="handleDiagnosticFeedback"
          />

          <!-- Prompt Bar -->
          <form class="prompt-box" @submit.prevent="runAnalysis">
            <div v-if="referencedTurnId" class="ref-banner">
              <span>正基于历史轮次 <code>{{ referencedTurnId }}</code> 继续追问</span>
              <button type="button" class="icon-btn" @click="referencedTurnId = null">✕</button>
            </div>
            <textarea
              v-model="question"
              name="question"
              rows="2"
              :placeholder="
                activeConversation?.turns.length
                  ? '继续追问（如：哪个最高？/ 排除SP州重算 / 为什么2017年Q4比Q3高 / 这个数字怎么算的）...'
                  : '用自然语言提出数据分析或双周期归因问题（Ctrl/Cmd + Enter 提交）...'
              "
              @keydown="onPromptKeydown"
            />
            <div class="prompt-footer">
              <div class="starters">
                <button
                  v-for="(s, idx) in starterQuestions"
                  :key="idx"
                  type="button"
                  class="starter-chip"
                  @click="question = s"
                >
                  {{ s }}
                </button>
              </div>
              <div class="prompt-submit-group">
                <button
                  type="button"
                  class="btn btn-secondary"
                  title="零 LLM 算术，直接运行 LMDI-I / Kitagawa-Mix 四步可验证归因"
                  :disabled="diagnosing || running || !question.trim() || !activeWorkspaceId"
                  @click="runDiagnostic"
                >
                  {{ diagnosing ? "归因中..." : "🔍 四步归因" }}
                </button>
                <button type="submit" class="btn btn-primary" :disabled="running || diagnosing || !question.trim() || !activeWorkspaceId">
                  {{ running ? "Verifying..." : activeConversation?.turns.length ? "继续追问" : "Analyze & Audit" }}
                </button>
              </div>
            </div>
          </form>

          <!-- Beginner Quick Guide (shown before first analysis) -->
          <section v-if="!currentAnalysis && !activeConversation?.turns.length && !running" class="guide-card">
            <div class="guide-title">👋 第一次使用？3 步快速上手 VeriAgent Studio</div>
            <div class="guide-grid">
              <div class="guide-step">
                <div class="guide-num">1</div>
                <div>
                  <strong>数据从哪来 / 怎么换自己的表？</strong>
                  <p>
                    当前默认加载的是 Olist 电商公开示例库（全部为只读分析，不会改动原数据）。点左上角
                    <b>+ Upload</b> 即可拖入你自己的 CSV / Excel 表格创建新数据空间。
                  </p>
                </div>
              </div>
              <div class="guide-step">
                <div class="guide-num">2</div>
                <div>
                  <strong>左侧栏怎么看？</strong>
                  <p>
                    在左侧点击任意 <b>表名</b> 可查看真实数据与字段；点 <b>Metrics</b> 可看业务口径并一键提问；点
                    <b>History</b> 可随时回看历史结果。
                  </p>
                </div>
              </div>
              <div class="guide-step">
                <div class="guide-num">3</div>
                <div>
                  <strong>和普通 AI 问答有什么区别？</strong>
                  <p>
                    你可以直接点上方快捷问题体验：右侧 <b>Audit Receipt</b> 会展示只读 SQL 检查、防多表放大检测与多次投票结果，数据越界或缺失字段时会主动拒答。
                  </p>
                </div>
              </div>
            </div>
          </section>

          <!-- Live SSE Progress -->
          <section v-if="running || progressLog.length" class="progress-card">
            <div class="section-label">Execution Progress (SSE)</div>
            <ul class="progress-list">
              <li v-for="(line, idx) in progressLog" :key="idx">{{ line }}</li>
            </ul>
          </section>

          <!-- Legacy Single-Turn / Baseline Comparison Result -->
          <template v-if="currentAnalysis && (!activeConversation?.turns.length || compareBaseline)">
            <section class="verdict-card">
              <div class="verdict-top">
                <span
                  class="badge"
                  :class="
                    currentAnalysis.delivery.decision === 'AUTO_DELIVER'
                      ? 'badge-green'
                      : currentAnalysis.delivery.decision === 'STOP_WITH_DATA_GAP'
                        ? 'badge-red'
                        : 'badge-yellow'
                  "
                >
                  {{ currentAnalysis.delivery.decision }}
                </span>
                <span class="verdict-meta">
                  Votes: {{ currentAnalysis.route.votes }}/{{ currentAnalysis.route.total }}
                  <template v-if="currentAnalysis.elapsed_ms">
                    · {{ (currentAnalysis.elapsed_ms / 1000).toFixed(2) }}s
                  </template>
                </span>
              </div>
              <p v-if="currentAnalysis.answer" class="verdict-answer">{{ currentAnalysis.answer.answer }}</p>
              <p v-else-if="currentAnalysis.delivery.decision === 'STOP_WITH_DATA_GAP'" class="verdict-answer">
                安全拒答：确定性检查发现请求字段不存在或时间范围超出数据覆盖，具体证据见右侧 Audit Receipt。
              </p>
              <p v-else-if="currentAnalysis.route.votes === 0 && currentAnalysis.receipt.confidence.error" class="verdict-answer">
                全部候选运行失败：<code>{{ currentAnalysis.receipt.confidence.error }}</code>
              </p>
              <p v-else class="verdict-answer">
                需要人工复核：多次独立采样结果存在分歧，请在右侧 Audit Receipt 查看两个候选 SQL 的 AST 差异。
              </p>
            </section>

            <!-- KPI Cards (Cleanly parsed period badge + series-matched color) -->
            <section v-if="kpiCards.length" class="kpi-grid">
              <div
                v-for="card in kpiCards"
                :key="card.rawKey"
                class="kpi-card"
                :style="{ borderTopColor: card.color }"
                :title="card.rawKey"
              >
                <div class="kpi-head">
                  <span class="kpi-dot" :style="{ backgroundColor: card.color }" />
                  <span v-if="card.period" class="kpi-period">{{ card.period }}</span>
                  <span class="kpi-label">{{ card.label }}</span>
                </div>
                <div class="kpi-value" :style="{ color: card.color }">{{ formatKpi(card.value) }}</div>
              </div>
            </section>

            <!-- ECharts Chart -->
            <ResultChart
              v-if="showChart && currentAnalysis.answer"
              :columns="currentAnalysis.answer.columns"
              :rows="currentAnalysis.answer.rows"
              :chart-hint="currentAnalysis.answer.chart_hint"
            />

            <!-- Result Data Table -->
            <section v-if="currentAnalysis.answer?.rows.length" class="table-section">
              <div class="section-label" style="margin-bottom: 8px">
                Verified SQL Output ({{ currentAnalysis.answer.row_count }} rows)
              </div>
              <DataTable
                :columns="currentAnalysis.answer.columns"
                :rows="currentAnalysis.answer.rows"
                :caption="`SQL result for: ${currentAnalysis.question}`"
              />
            </section>

            <!-- Optional Baseline Comparison -->
            <section v-if="currentAnalysis.baseline_comparison" class="compare-card">
              <div class="section-label">Comparison: Single-Shot Baseline (n=1) vs VeriAgent Harness (n={{ nSamples }})</div>
              <div class="compare-grid">
                <div class="compare-col">
                  <div class="compare-head">Baseline (n=1) · {{ currentAnalysis.baseline_comparison.decision }}</div>
                  <p>{{ currentAnalysis.baseline_comparison.answer?.answer || "No verified answer delivered." }}</p>
                  <pre v-if="currentAnalysis.baseline_comparison.sql" class="mini-sql">{{ currentAnalysis.baseline_comparison.sql }}</pre>
                </div>
                <div class="compare-col">
                  <div class="compare-head">VeriAgent Harness (n={{ nSamples }}) · {{ currentAnalysis.delivery.decision }}</div>
                  <p>{{ currentAnalysis.answer?.answer || "Escalated / Refused safely." }}</p>
                  <pre v-if="currentAnalysis.receipt.reproduce.sql" class="mini-sql">{{ currentAnalysis.receipt.reproduce.sql }}</pre>
                </div>
              </div>
            </section>
          </template>
        </template>
      </div>
    </main>

    <div
      v-if="showRightPane"
      class="pane-resizer"
      role="separator"
      aria-orientation="vertical"
      aria-label="调整右侧审核栏宽度"
      @pointerdown="startResize('right', $event)"
    />

    <!-- Right Audit Receipt Inspector -->
    <AuditReceiptPanel v-if="showRightPane" :analysis="currentAnalysis" />

    <!-- Upload Modal -->
    <UploadDialog ref="uploadDialog" @created="onWorkspaceCreated" />
    <!-- Cold-Start MetricContract Drafter Modal -->
    <MetricDraftDialog
      ref="metricDraftDialog"
      :workspace-id="activeWorkspaceId"
      :readonly="metricsReadonly"
      @saved="onDraftMetricsSaved"
    />
    <!-- Online User Feedback -> BadCaseStore Modal -->
    <FeedbackDialog
      ref="feedbackDialog"
      :workspace-id="activeWorkspaceId"
      @submitted="onFeedbackSubmitted"
    />
  </div>
</template>

<style scoped>
.studio-shell {
  display: grid;
  height: 100vh;
  overflow: hidden;
}
.pane-resizer {
  background: transparent;
  cursor: col-resize;
  transition: background 0.15s;
  position: relative;
}
.pane-resizer:hover,
.pane-resizer:active {
  background: #bfdbfe;
}
.pane-toggle-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  border-radius: 7px;
  border: 1px solid var(--border);
  background: var(--surface-alt);
  color: var(--text-muted);
  cursor: pointer;
  font-size: 14px;
}
.pane-toggle-btn.active {
  color: var(--accent);
  border-color: #bfdbfe;
  background: #eff6ff;
}
.checkbox-label.muted {
  opacity: 0.55;
  cursor: not-allowed;
}
.sidebar {
  display: flex;
  flex-direction: column;
  background: var(--surface);
  border-right: 1px solid var(--border);
  overflow: hidden;
  min-width: 0;
}
.brand {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 14px 16px;
  border-bottom: 1px solid var(--border);
}
.brand-mark {
  width: 34px;
  height: 34px;
  border-radius: 9px;
  background: var(--accent);
  color: #fff;
  display: grid;
  place-items: center;
  font-weight: 800;
  font-size: 13px;
  flex-shrink: 0;
}
.brand-text {
  min-width: 0;
}
.brand-name {
  font-weight: 700;
  font-size: 14.5px;
}
.brand-sub {
  font-size: 11.5px;
  color: var(--text-muted);
}
.ws-section {
  padding: 12px 14px;
  border-bottom: 1px solid var(--border);
}
.ws-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 8px;
}
.btn-xs {
  padding: 5px 10px;
  font-size: 12px;
  white-space: nowrap;
  flex-shrink: 0;
}
.ws-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
  max-height: 150px;
  overflow-y: auto;
}
.ws-item {
  text-align: left;
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 8px 10px;
  cursor: pointer;
  width: 100%;
}
.ws-item.active {
  border-color: var(--accent);
  background: #eff6ff;
}
.ws-item-title {
  font-weight: 600;
  font-size: 13px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ws-item-meta {
  font-size: 11.5px;
  color: var(--text-muted);
}
.side-tabs {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  border-bottom: 1px solid var(--border);
  padding: 0 4px;
}
.conv-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.new-conv-btn {
  width: 100%;
}
.conv-item {
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 8px 10px;
  background: var(--surface-alt);
  cursor: pointer;
}
.conv-item.selected {
  border-color: var(--accent);
  background: #eff6ff;
}
.conv-item-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}
.conv-title {
  font-size: 12.5px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.conv-meta {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 11px;
  color: var(--text-muted);
  margin-top: 4px;
}
.conv-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 8px 14px;
  font-size: 13px;
}
.conv-banner-left {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.turn-feed {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.ref-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  background: #f3e8ff;
  color: #6b21a8;
  font-size: 12px;
  padding: 4px 10px;
  border-radius: 6px;
  margin-bottom: 8px;
}
.side-tabs button {
  background: none;
  border: none;
  padding: 9px 2px;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--text-muted);
  cursor: pointer;
  border-bottom: 2px solid transparent;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.side-tabs button.active {
  color: var(--accent);
  border-bottom-color: var(--accent);
}
.side-body {
  flex: 1;
  overflow-y: auto;
  padding: 10px 12px;
}
.table-card {
  border: 1px solid var(--border);
  border-radius: 8px;
  margin-bottom: 8px;
  background: var(--surface-alt);
  transition: border-color 0.15s, background 0.15s;
}
.table-card:hover {
  border-color: #cbd5e1;
}
.table-card.selected {
  border-color: var(--accent);
  background: #eff6ff;
}
.table-card-head {
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 6px 8px;
}
.collapse-btn {
  background: none;
  border: none;
  color: var(--text-muted);
  cursor: pointer;
  width: 22px;
  height: 22px;
  border-radius: 4px;
  display: grid;
  place-items: center;
  font-size: 12px;
  flex-shrink: 0;
}
.collapse-btn:hover {
  background: rgba(15, 23, 42, 0.06);
  color: var(--text);
}
.table-select-btn {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  background: none;
  border: none;
  padding: 2px 4px;
  cursor: pointer;
  text-align: left;
  color: inherit;
}
.table-name {
  font-weight: 600;
  font-size: 12.5px;
  font-family: var(--font-mono);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.row-badge {
  font-size: 11px;
  color: var(--text-muted);
  white-space: nowrap;
  flex-shrink: 0;
}
.col-list {
  list-style: none;
  padding: 0 10px 8px 30px;
  margin: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
  border-top: 1px solid var(--border-subtle);
  padding-top: 6px;
}
.col-list li {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  font-size: 11.5px;
  min-width: 0;
}
.col-name {
  font-family: var(--font-mono);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  min-width: 0;
}
.col-type {
  color: var(--text-subtle);
  font-size: 10.5px;
  white-space: nowrap;
  flex-shrink: 0;
}
.pk-tag {
  background: #dbeafe;
  color: #1d4ed8;
  font-size: 9.5px;
  font-weight: 700;
  padding: 0 4px;
  border-radius: 3px;
  margin-left: 4px;
}
.rel-block {
  margin-top: 12px;
}
.rel-item {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px;
  font-size: 11px;
  padding: 6px 8px;
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: 6px;
  margin-top: 6px;
}
.warn-pill {
  background: #fef3c7;
  color: #92400e;
}
.metric-card {
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 9px 10px;
  margin-bottom: 8px;
  background: var(--surface-alt);
  transition: border-color 0.15s, background 0.15s;
}
.metric-card.clickable {
  cursor: pointer;
}
.metric-card.clickable:hover {
  border-color: #cbd5e1;
}
.metric-card.selected {
  border-color: var(--accent);
  background: #eff6ff;
}
.metric-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
}
.metric-title {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.metric-id {
  font-size: 11px;
  color: var(--accent);
  margin-top: 2px;
}
.metric-def {
  margin: 4px 0 0;
  font-size: 11.5px;
  color: var(--text-muted);
  line-height: 1.45;
}
.clamp-2 {
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.metric-form {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-top: 12px;
  padding-top: 12px;
  border-top: 1px solid var(--border);
}
.metric-form input {
  padding: 6px 8px;
  border: 1px solid var(--border);
  border-radius: 6px;
  font-size: 12px;
}
.history-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.history-item {
  text-align: left;
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 8px 10px;
  cursor: pointer;
  width: 100%;
}
.history-item.selected {
  border-color: var(--accent);
  background: #eff6ff;
}
.history-q {
  font-size: 12.5px;
  font-weight: 500;
  margin-bottom: 6px;
}
.muted-note {
  color: var(--text-muted);
  font-size: 12.5px;
}

/* Main Stage */
.main-stage {
  display: flex;
  flex-direction: column;
  overflow: hidden;
  min-width: 0;
}
.topbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 20px;
  background: var(--surface);
  border-bottom: 1px solid var(--border);
  gap: 12px;
  flex-wrap: wrap;
}
.topbar-left,
.topbar-right {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.active-ws-name {
  font-weight: 700;
  font-size: 15px;
}
.control-inline,
.checkbox-inline {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
  color: var(--text-muted);
}
.checkbox-label {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  cursor: pointer;
}
.stage-content {
  flex: 1;
  overflow-y: auto;
  padding: 18px 22px 28px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.error-box {
  background: #fef2f2;
  border: 1px solid #fecaca;
  color: #b91c1c;
  padding: 10px 14px;
  border-radius: 10px;
  font-size: 13px;
}

/* Detail panels (Table & Metric) */
.detail-panel {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 18px 20px;
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.detail-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  border-bottom: 1px solid var(--border);
  padding-bottom: 14px;
}
.detail-kicker {
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0.06em;
  color: var(--accent);
}
.detail-title {
  margin: 4px 0 4px;
  font-size: 19px;
  font-weight: 800;
}
.detail-sub {
  margin: 0;
  font-size: 13px;
  color: var(--text-muted);
}
.detail-actions {
  display: flex;
  gap: 8px;
  flex-shrink: 0;
}
.detail-section {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.detail-body-text {
  margin: 4px 0 0;
  font-size: 14px;
  line-height: 1.65;
}
.rel-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.meta-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}
.meta-box {
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 10px 12px;
}
.meta-val {
  margin-top: 4px;
  font-size: 13px;
  font-weight: 600;
}
.rule-list {
  margin: 6px 0 0;
  padding-left: 18px;
  font-size: 13px;
  line-height: 1.6;
}
.chip-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 6px;
}

/* Beginner Guide */
.guide-card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 16px 18px;
}
.guide-title {
  font-weight: 700;
  font-size: 14px;
  margin-bottom: 12px;
}
.guide-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
  gap: 12px;
}
.guide-step {
  display: flex;
  gap: 10px;
  align-items: flex-start;
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 12px;
  font-size: 12.5px;
  line-height: 1.55;
}
.guide-step p {
  margin: 4px 0 0;
  color: var(--text-muted);
}
.guide-num {
  width: 22px;
  height: 22px;
  border-radius: 50%;
  background: #dbeafe;
  color: #1d4ed8;
  font-weight: 800;
  font-size: 12px;
  display: grid;
  place-items: center;
  flex-shrink: 0;
}

/* Prompt & Analysis */
.prompt-box {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 12px 14px;
  box-shadow: 0 1px 3px rgba(15, 23, 42, 0.04);
}
.prompt-box textarea {
  width: 100%;
  border: none;
  outline: none;
  resize: vertical;
  font-family: inherit;
  font-size: 14px;
  color: var(--text);
  background: transparent;
}
.prompt-footer {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  gap: 10px;
  margin-top: 8px;
  padding-top: 8px;
  border-top: 1px solid var(--border-subtle);
}
.starters {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.starter-chip {
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: 999px;
  padding: 4px 10px;
  font-size: 11.5px;
  color: var(--text-muted);
  cursor: pointer;
}
.starter-chip:hover {
  border-color: var(--accent);
  color: var(--accent);
}
.progress-card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 10px 14px;
}
.progress-list {
  margin: 6px 0 0;
  padding-left: 18px;
  font-family: var(--font-mono);
  font-size: 12px;
  color: var(--text-muted);
}
.verdict-card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 12px;
  padding: 14px 16px;
}
.verdict-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
}
.verdict-meta {
  font-size: 12px;
  color: var(--text-muted);
}
.verdict-answer {
  margin: 0;
  font-size: 14.5px;
  line-height: 1.6;
}
.kpi-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(195px, 1fr));
  gap: 10px;
}
.kpi-card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-top: 3px solid var(--accent);
  border-radius: 10px;
  padding: 11px 13px;
  min-width: 0;
}
.kpi-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex-shrink: 0;
}
.kpi-head {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}
.kpi-period {
  background: #eff6ff;
  color: #1d4ed8;
  font-family: var(--font-mono);
  font-size: 10.5px;
  font-weight: 700;
  padding: 1px 6px;
  border-radius: 4px;
  flex-shrink: 0;
}
.kpi-label {
  font-size: 12px;
  color: var(--text-muted);
  font-weight: 500;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.kpi-value {
  font-size: 21px;
  font-weight: 800;
  margin-top: 6px;
  font-variant-numeric: tabular-nums;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.compare-card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 14px 16px;
}
.compare-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
  margin-top: 10px;
}
.compare-col {
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 10px 12px;
  font-size: 12.5px;
}
.compare-head {
  font-weight: 700;
  margin-bottom: 6px;
}
.mini-sql {
  background: #0f172a;
  color: #e2e8f0;
  padding: 8px;
  border-radius: 6px;
  font-family: var(--font-mono);
  font-size: 11px;
  overflow-x: auto;
  white-space: pre-wrap;
}
.toast-box {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 12px;
  border-radius: 8px;
  background: #f0fdf4;
  border: 1px solid #bbf7d0;
  color: #166534;
  font-size: 12.5px;
  font-weight: 500;
}
.prompt-submit-group {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}
.gov-mini-stats {
  display: flex;
  justify-content: space-between;
  padding: 6px 10px;
  border-radius: 8px;
  background: var(--surface-alt);
  border: 1px solid var(--border);
  font-size: 11.5px;
  font-weight: 600;
  color: var(--text-muted);
  margin-bottom: 8px;
}
.bc-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.bc-card {
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 12px 14px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.bc-card.active {
  border-color: var(--accent);
  background: #f8fbff;
}
.bc-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
}
.bc-tags,
.bc-actions,
.bc-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}
.bc-cause {
  margin: 0;
  font-size: 13px;
  line-height: 1.5;
}
.bc-meta {
  font-size: 11.5px;
  color: var(--text-muted);
}
.mini-btn {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 3px 8px;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--text-muted);
  cursor: pointer;
}
.mini-btn:hover:not(:disabled) {
  border-color: var(--accent);
  color: var(--accent);
}
.mini-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

@media (max-width: 1100px) {
  .studio-shell {
    grid-template-columns: 260px minmax(0, 1fr);
    grid-template-rows: 1fr 340px;
  }
}
</style>
