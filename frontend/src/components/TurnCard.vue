<script setup lang="ts">
import { computed, ref } from "vue";
import type { AuditReceipt, ClarificationOption, TurnRecord } from "../api";
import DataTable from "./DataTable.vue";
import DiagnosticCard from "./DiagnosticCard.vue";
import ResultChart from "./ResultChart.vue";

const props = defineProps<{
  turn: TurnRecord;
  index: number;
  selectedForAudit: boolean;
  feedbackState?: "thumbs_up" | "thumbs_down" | null;
  running?: boolean;
}>();

const emit = defineEmits<{
  inspectAudit: [turn: TurnRecord];
  inspectStepReceipt: [receipt: AuditReceipt, title: string];
  followUpFrom: [turn: TurnRecord];
  selectClarification: [turn: TurnRecord, option: ClarificationOption];
  feedback: [turn: TurnRecord, verdict: "thumbs_up" | "thumbs_down"];
}>();

const showScopeDetails = ref(false);
const SERIES_PALETTE = ["#2563eb", "#0f766e", "#d97706", "#7c3aed"];

const intentLabel = computed(() => props.turn.intent_route?.intent || "NEW_TASK");

const pathLabel = computed(() => {
  const map: Record<string, string> = {
    evidence_reuse: "历史证据直算",
    recompute: "SQL 实算校验",
    explain_verified: "数据因素分解",
    clarify: "等待澄清",
    refusal: "安全拒答",
  };
  return map[props.turn.execution_path] || props.turn.execution_path;
});

const decisionBadgeClass = computed(() => {
  if (props.turn.decision === "AUTO_DELIVER") return "badge-green";
  if (props.turn.decision === "STOP_WITH_DATA_GAP") return "badge-red";
  return "badge-yellow";
});

const hasDiff = computed(() => {
  const d = props.turn.context_diff || {};
  return Boolean(d.inherited?.length || d.added?.length || d.updated?.length || d.removed?.length);
});

const kpiCards = computed(() => {
  const ans = props.turn.answer;
  if (!ans) return [];
  const yCols = (ans.chart_hint?.y ?? []).map((c) => c.toLowerCase());
  const seen: string[] = [...yCols];
  return Object.entries(ans.key_values || {})
    .filter(([k]) => !(ans.shape !== "scalar" && k === "row_count") && k !== "referenced_turn_id")
    .map(([rawKey, value]) => {
      const m = rawKey.match(/^(\d{4}(?:-\d{2}(?:-\d{2})?|-Q[1-4]))[_\s-]+(.+)$/i);
      const humanize = (s: string) =>
        s
          .replace(/[_-]+/g, " ")
          .replace(/\s+/g, " ")
          .trim()
          .replace(/\b\w/g, (ch) => ch.toUpperCase());
      const period = m ? m[1] : null;
      const label = m ? humanize(m[2]) : humanize(rawKey);
      const key = (m ? m[2] : rawKey).toLowerCase();
      let idx = seen.findIndex((x) => key === x || key.includes(x) || x.includes(key));
      if (idx === -1) {
        idx = seen.length;
        seen.push(key);
      }
      return { rawKey, period, label, value, color: SERIES_PALETTE[idx % SERIES_PALETTE.length] };
    });
});

const showChart = computed(() => {
  const ans = props.turn.answer;
  if (!ans || ans.rows.length < 2 || ans.columns.length < 2) return false;
  return ans.chart_hint?.type === "bar" || ans.chart_hint?.type === "line";
});

function formatVal(val: unknown): string {
  if (typeof val === "number") {
    return Number.isInteger(val) ? val.toLocaleString() : val.toLocaleString(undefined, { maximumFractionDigits: 2 });
  }
  if (Array.isArray(val)) return val.join(", ") || "—";
  return String(val ?? "—");
}
</script>

<template>
  <article class="turn-card" :class="{ active: selectedForAudit }">
    <!-- User Question Bubble -->
    <div class="turn-q-row">
      <div class="turn-q-meta">
        <span class="turn-num">第 {{ index + 1 }} 轮</span>
        <span class="intent-pill">{{ intentLabel }}</span>
        <span class="path-pill">{{ pathLabel }}</span>
        <span v-if="turn.referenced_turn_ids.length" class="ref-pill">
          引用 {{ turn.referenced_turn_ids.join(", ") }}
        </span>
      </div>
      <div class="turn-q-text">{{ turn.raw_question }}</div>
    </div>

    <!-- Collapsible Analysis Scope & Constraint Diff -->
    <div class="scope-bar">
      <button type="button" class="scope-toggle" @click="showScopeDetails = !showScopeDetails">
        {{ showScopeDetails ? "▾ 收起本轮分析口径与条件变更" : "▸ 查看本轮分析口径与条件变更" }}
      </button>
      <div class="turn-actions">
        <button type="button" class="mini-btn" @click="emit('followUpFrom', turn)">基于此轮追问</button>
        <button
          type="button"
          class="mini-btn"
          :class="{ primary: selectedForAudit }"
          @click="emit('inspectAudit', turn)"
        >
          {{ selectedForAudit ? "正在查看回执" : "查看审核回执" }}
        </button>
      </div>
    </div>

    <div v-if="showScopeDetails" class="scope-details">
      <div class="scope-line">
        <span class="scope-k">重写独立问题：</span>
        <span>{{ turn.standalone_question }}</span>
      </div>
      <div v-if="hasDiff" class="diff-chips">
        <span v-for="(c, i) in turn.context_diff.inherited || []" :key="`in-${i}`" class="chip chip-in">继承: {{ c }}</span>
        <span v-for="(c, i) in turn.context_diff.added || []" :key="`add-${i}`" class="chip chip-add">+ 新增: {{ c }}</span>
        <span v-for="(c, i) in turn.context_diff.updated || []" :key="`upd-${i}`" class="chip chip-upd">↻ 修改: {{ c }}</span>
        <span v-for="(c, i) in turn.context_diff.removed || []" :key="`rem-${i}`" class="chip chip-rem">- 移除: {{ c }}</span>
      </div>
    </div>

    <div v-if="turn.stale_warning" class="stale-banner">⚠ {{ turn.stale_warning }}</div>

    <!-- Agent Response -->
    <div class="turn-body">
      <div class="verdict-row">
        <span class="badge" :class="decisionBadgeClass">{{ turn.decision || turn.execution_path }}</span>
        <span class="turn-timing" v-if="turn.trace?.elapsed_ms">
          {{ (Number(turn.trace.elapsed_ms) / 1000).toFixed(2) }}s
        </span>
      </div>

      <div v-if="turn.clarification_question" class="clarify-box">
        <p class="clarify-q"><strong>需要澄清：</strong>{{ turn.clarification_question }}</p>
        <div v-if="turn.clarification_options?.length" class="clarify-options">
          <button
            v-for="opt in turn.clarification_options"
            :key="opt.option_id"
            type="button"
            class="clarify-opt-btn"
            :disabled="running"
            @click="emit('selectClarification', turn, opt)"
          >
            <span class="clarify-opt-label">{{ opt.label }}</span>
            <span class="clarify-opt-arrow" aria-hidden="true">→</span>
          </button>
        </div>
      </div>

      <!-- Inline 4-Step DiagnosticReport when explain_verified executed DiagnosticWorkflow -->
      <DiagnosticCard
        v-else-if="turn.answer?.diagnostic_report"
        :report="turn.answer.diagnostic_report"
        compact
        @inspect-step-receipt="(rcp, title) => emit('inspectStepReceipt', rcp, title)"
      />

      <p v-else-if="turn.answer" class="answer-text">{{ turn.answer.answer }}</p>
      <p v-else-if="turn.decision === 'STOP_WITH_DATA_GAP'" class="answer-text">
        安全拒答：确定性检查发现字段缺失或时间范围越界，请点击右侧查看审核回执证据。
      </p>
      <p v-else class="answer-text">
        需要人工复核：独立采样候选结果存在分歧，请查看右侧 Audit Receipt 中的 AST 差异。
      </p>

      <ul v-if="turn.answer?.limitations?.length && !turn.answer?.diagnostic_report" class="limit-list">
        <li v-for="(lim, i) in turn.answer.limitations" :key="i">{{ lim }}</li>
      </ul>

      <!-- KPI Cards (skip raw diagnostic metadata KV when DiagnosticCard is rendered) -->
      <div v-if="kpiCards.length && !turn.answer?.diagnostic_report" class="kpi-grid">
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
          <div class="kpi-value" :style="{ color: card.color }">{{ formatVal(card.value) }}</div>
        </div>
      </div>

      <!-- Chart -->
      <ResultChart
        v-if="showChart && turn.answer && !turn.answer.diagnostic_report"
        :columns="turn.answer.columns"
        :rows="turn.answer.rows"
        :chart-hint="turn.answer.chart_hint"
      />

      <!-- Table -->
      <DataTable
        v-if="turn.answer?.rows?.length && !turn.answer?.diagnostic_report"
        :columns="turn.answer.columns"
        :rows="turn.answer.rows"
        :caption="`第 ${index + 1} 轮 SQL 结果`"
        max-height="260px"
      />

      <!-- Online Feedback -> BadCaseStore Governance Hook -->
      <div v-if="!turn.clarification_question" class="turn-feedback-bar">
        <span class="fb-hint">结果是否符合预期？</span>
        <div class="fb-btns">
          <button
            type="button"
            class="mini-btn"
            :class="{ 'fb-up-active': feedbackState === 'thumbs_up' }"
            @click="emit('feedback', turn, 'thumbs_up')"
          >
            {{ feedbackState === "thumbs_up" ? "✓ 已确认准确" : "👍 准确" }}
          </button>
          <button
            type="button"
            class="mini-btn danger-btn"
            :class="{ 'fb-down-active': feedbackState === 'thumbs_down' }"
            @click="emit('feedback', turn, 'thumbs_down')"
          >
            {{ feedbackState === "thumbs_down" ? "✓ 已入库治理" : "👎 报错入库" }}
          </button>
        </div>
      </div>
    </div>
  </article>
</template>

<style scoped>
.turn-card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 12px;
  overflow: hidden;
  transition: border-color 0.15s;
}
.turn-card.active {
  border-color: var(--accent);
  box-shadow: 0 0 0 1px rgba(37, 99, 235, 0.15);
}
.turn-q-row {
  background: var(--surface-alt);
  padding: 10px 14px;
  border-bottom: 1px solid var(--border);
}
.turn-q-meta {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 4px;
}
.turn-num {
  font-size: 11px;
  font-weight: 700;
  color: var(--text-muted);
}
.intent-pill {
  font-size: 10.5px;
  font-weight: 700;
  font-family: var(--font-mono);
  background: #dbeafe;
  color: #1d4ed8;
  padding: 1px 6px;
  border-radius: 4px;
}
.path-pill {
  font-size: 10.5px;
  font-weight: 600;
  background: #e2e8f0;
  color: #334155;
  padding: 1px 6px;
  border-radius: 4px;
}
.ref-pill {
  font-size: 10.5px;
  background: #f3e8ff;
  color: #6b21a8;
  padding: 1px 6px;
  border-radius: 4px;
}
.turn-q-text {
  font-size: 14px;
  font-weight: 600;
  color: var(--text);
}
.scope-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 14px;
  border-bottom: 1px solid var(--border-subtle);
  background: #fcfdff;
  flex-wrap: wrap;
}
.scope-toggle {
  background: none;
  border: none;
  color: var(--text-muted);
  font-size: 11.5px;
  font-weight: 600;
  cursor: pointer;
  padding: 2px 0;
}
.scope-toggle:hover {
  color: var(--accent);
}
.turn-actions {
  display: flex;
  gap: 6px;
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
.mini-btn:hover {
  border-color: var(--accent);
  color: var(--accent);
}
.mini-btn.primary {
  background: #eff6ff;
  border-color: var(--accent);
  color: var(--accent);
}
.scope-details {
  padding: 8px 14px;
  background: #f8fafc;
  border-bottom: 1px solid var(--border-subtle);
  font-size: 12px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.scope-k {
  font-weight: 600;
  color: var(--text-muted);
}
.diff-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}
.chip {
  font-size: 11px;
  padding: 2px 7px;
  border-radius: 999px;
  font-weight: 600;
}
.chip-in {
  background: #e2e8f0;
  color: #334155;
}
.chip-add {
  background: #dcfce7;
  color: #166534;
}
.chip-upd {
  background: #fef3c7;
  color: #92400e;
}
.chip-rem {
  background: #fee2e2;
  color: #991b1b;
}
.stale-banner {
  background: #fffbeb;
  color: #92400e;
  font-size: 12px;
  padding: 6px 14px;
  border-bottom: 1px solid #fde68a;
}
.turn-body {
  padding: 12px 14px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.verdict-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.turn-timing {
  font-size: 11.5px;
  color: var(--text-subtle);
}
.answer-text {
  margin: 0;
  font-size: 14px;
  line-height: 1.65;
  white-space: pre-line;
}
.clarify-box {
  margin: 0;
  padding: 10px 12px;
  background: #fffbeb;
  border: 1px solid #fde68a;
  border-radius: 8px;
  font-size: 13.5px;
  color: #92400e;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.clarify-q {
  margin: 0;
}
.clarify-options {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.clarify-opt-btn {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  text-align: left;
  background: #ffffff;
  border: 1px solid #fcd34d;
  border-radius: 8px;
  padding: 7px 10px;
  font-size: 12.5px;
  font-weight: 600;
  color: #78350f;
  cursor: pointer;
  transition: border-color 0.15s, background 0.15s;
}
.clarify-opt-btn:hover:not(:disabled) {
  border-color: var(--accent);
  background: #eff6ff;
  color: #1d4ed8;
}
.clarify-opt-btn:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}
.clarify-opt-btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.clarify-opt-arrow {
  flex-shrink: 0;
  font-weight: 700;
}
.turn-feedback-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  padding-top: 8px;
  border-top: 1px solid var(--border-subtle);
}
.fb-hint {
  font-size: 11.5px;
  color: var(--text-subtle);
}
.fb-btns {
  display: flex;
  gap: 6px;
}
.danger-btn:hover {
  border-color: #dc2626;
  color: #b91c1c;
}
.fb-up-active {
  background: #dcfce7;
  border-color: #86efac;
  color: #166534;
}
.fb-down-active {
  background: #fee2e2;
  border-color: #fca5a5;
  color: #991b1b;
}
.limit-list {
  margin: 0;
  padding-left: 18px;
  font-size: 12px;
  color: var(--text-muted);
}
.kpi-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(175px, 1fr));
  gap: 8px;
}
.kpi-card {
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-top: 3px solid var(--accent);
  border-radius: 8px;
  padding: 9px 11px;
  min-width: 0;
}
.kpi-head {
  display: flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
}
.kpi-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex-shrink: 0;
}
.kpi-period {
  background: #eff6ff;
  color: #1d4ed8;
  font-family: var(--font-mono);
  font-size: 10px;
  font-weight: 700;
  padding: 1px 5px;
  border-radius: 4px;
  flex-shrink: 0;
}
.kpi-label {
  font-size: 11.5px;
  color: var(--text-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.kpi-value {
  font-size: 19px;
  font-weight: 800;
  margin-top: 4px;
  font-variant-numeric: tabular-nums;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
