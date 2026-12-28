<script setup lang="ts">
import { computed } from "vue";
import type { AuditReceipt, DiagnosticReport } from "../api";

const props = defineProps<{
  report: DiagnosticReport;
  compact?: boolean;
}>();

const emit = defineEmits<{
  inspectStepReceipt: [receipt: AuditReceipt, title: string];
  reportFeedback: [verdict: "thumbs_up" | "thumbs_down"];
}>();

const decisionClass = computed(() => {
  if (props.report.decision === "AUTO_DELIVER") return "badge-green";
  if (props.report.decision === "STOP_WITH_DATA_GAP") return "badge-red";
  return "badge-yellow";
});

const l4StatusLabel = computed(() => {
  const chk = props.report.l4_grounding_check || {};
  if (chk.fallback_applied) return "L4 拦截幻觉 · 已回退确定性证据";
  if (chk.status === "PASS") return "L4 数字落地校验通过 (0% 幻觉)";
  if (props.report.decision === "STOP_WITH_DATA_GAP") return "Step 0 覆盖守卫熔断";
  return chk.status ? `L4: ${chk.status}` : "确定性实算";
});

const l4BadgeClass = computed(() => {
  const chk = props.report.l4_grounding_check || {};
  if (chk.fallback_applied) return "badge-yellow";
  if (chk.status === "PASS") return "badge-green";
  if (props.report.decision === "STOP_WITH_DATA_GAP") return "badge-red";
  return "badge-neutral";
});

const maxFactorAbs = computed(() => {
  const factors = props.report.factor_decomposition?.factors ?? [];
  return Math.max(1e-9, ...factors.map((f) => Math.abs(f.contribution_value)));
});

function formatNum(val: number | null | undefined): string {
  if (val === null || val === undefined || Number.isNaN(val)) return "—";
  return val.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function formatSigned(val: number | null | undefined): string {
  if (val === null || val === undefined || Number.isNaN(val)) return "—";
  const sign = val > 0 ? "+" : "";
  return `${sign}${val.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function findReceiptById(receiptId: string | null): AuditReceipt | null {
  if (!receiptId) return null;
  return props.report.step_receipts.find((r) => r.receipt_id === receiptId) ?? null;
}

function inspectDimensionReceipt(receiptId: string | null, dimName: string) {
  const rcp = findReceiptById(receiptId);
  if (rcp) emit("inspectStepReceipt", rcp, `归因维度下钻 · ${dimName}`);
}

function inspectBaselineReceipt() {
  const rcp = props.report.step_receipts[0];
  if (rcp) emit("inspectStepReceipt", rcp, `Step 1 基线核实 · ${props.report.metric_id}`);
}
</script>

<template>
  <section class="diag-card" :aria-label="`四步可验证归因报告：${report.metric_display_name}`">
    <header class="diag-head">
      <div class="diag-head-left">
        <span class="diag-kicker">4-STEP VERIFIABLE ATTRIBUTION</span>
        <span class="badge" :class="decisionClass">{{ report.decision }}</span>
        <span class="badge" :class="l4BadgeClass">{{ l4StatusLabel }}</span>
      </div>
      <div class="diag-head-right">
        <span class="diag-meta">
          {{ report.step_receipts.length }} 份步骤回执 · {{ (report.elapsed_ms / 1000).toFixed(2) }}s
        </span>
        <button
          v-if="report.step_receipts.length"
          type="button"
          class="mini-btn"
          @click="inspectBaselineReceipt"
        >
          查看基线 SQL 回执
        </button>
      </div>
    </header>

    <!-- Step 0 RED Coverage Guard -->
    <div v-if="report.decision === 'STOP_WITH_DATA_GAP'" class="gap-panel">
      <strong>数据覆盖守卫已安全熔断（STOP_WITH_DATA_GAP）</strong>
      <p>{{ report.summary_markdown }}</p>
      <div v-if="report.gap" class="gap-meta">
        字段 <code>{{ report.gap.field }}</code> 实际覆盖：
        <code>{{ Array.isArray(report.gap.observed_coverage) ? report.gap.observed_coverage.join(" ~ ") : "—" }}</code>
      </div>
    </div>

    <template v-else>
      <!-- Step 1: Baseline Verification -->
      <div class="step-block">
        <div class="step-title">
          <span class="step-pill">Step 1</span>
          <strong>现象核实 · {{ report.metric_display_name }}</strong>
          <code>{{ report.metric_id }}</code>
          <span v-if="report.base_period && report.comp_period" class="period-tag">
            {{ report.base_period.label }} → {{ report.comp_period.label }}
          </span>
        </div>

        <div class="baseline-grid">
          <div class="stat-box">
            <div class="stat-label">基期 ({{ report.base_period?.label || "Base" }})</div>
            <div class="stat-val">{{ formatNum(report.baseline_value) }}</div>
          </div>
          <div class="stat-box">
            <div class="stat-label">对比期 ({{ report.comp_period?.label || "Comp" }})</div>
            <div class="stat-val">{{ formatNum(report.comparison_value) }}</div>
          </div>
          <div class="stat-box" :class="report.direction === 'increase' ? 'stat-up' : report.direction === 'decrease' ? 'stat-down' : ''">
            <div class="stat-label">净变化 (Δ)</div>
            <div class="stat-val">
              {{ formatSigned(report.absolute_delta) }}
              <span v-if="report.pct_change !== null" class="stat-pct">
                ({{ formatSigned(report.pct_change) }}%)
              </span>
            </div>
          </div>
        </div>
      </div>

      <!-- Step 2: Zero-Residual Factor Decomposition -->
      <div v-if="report.factor_decomposition && report.factor_decomposition.factors.length" class="step-block">
        <div class="step-title">
          <span class="step-pill">Step 2</span>
          <strong>确定性因子分解</strong>
          <span class="pill">{{ report.factor_decomposition.method }}</span>
          <span class="pill ok-pill">残差 {{ report.factor_decomposition.residual }}</span>
        </div>

        <div class="factor-list">
          <div
            v-for="f in report.factor_decomposition.factors"
            :key="f.factor"
            class="factor-row"
            :class="{ dominant: f.factor === report.factor_decomposition.dominant_factor }"
          >
            <div class="factor-top">
              <span>
                <strong>{{ f.label }}</strong>
                <span v-if="f.factor === report.factor_decomposition.dominant_factor" class="dom-tag">主因因子</span>
              </span>
              <span class="factor-nums">
                {{ formatNum(f.base_value) }} → {{ formatNum(f.comp_value) }} · 贡献
                <strong :class="f.contribution_value >= 0 ? 'pos-text' : 'neg-text'">
                  {{ formatSigned(f.contribution_value) }}
                </strong>
                <template v-if="f.contribution_share !== null">
                  ({{ formatSigned(f.contribution_share) }}%)
                </template>
              </span>
            </div>
            <div class="bar-track" aria-hidden="true">
              <div
                class="bar-fill"
                :class="f.contribution_value >= 0 ? 'bar-pos' : 'bar-neg'"
                :style="{ width: `${Math.min(100, Math.max(4, (Math.abs(f.contribution_value) / maxFactorAbs) * 100))}%` }"
              />
            </div>
          </div>
        </div>
      </div>

      <!-- Step 3: Guarded Multi-Dimension Drill-Down (Native <details> Accordion) -->
      <div v-if="report.dimension_breakdowns.length" class="step-block">
        <div class="step-title">
          <span class="step-pill">Step 3</span>
          <strong>受控多维下钻（零扇出 + 加总对账）</strong>
        </div>

        <div class="dim-accordion">
          <details
            v-for="(bd, idx) in report.dimension_breakdowns"
            :key="bd.dimension"
            class="dim-item"
            :open="idx === 0"
          >
            <summary class="dim-summary">
              <span class="dim-chevron" aria-hidden="true">▸</span>
              <code>{{ bd.dimension }}</code>
              <span class="pill" :class="bd.reconciled ? 'ok-pill' : 'warn-pill'">
                {{ bd.reconciled ? "✓ 对账一致 (Δ=0)" : `⚠ 差额 ${formatNum(bd.reconciliation_gap)}` }}
              </span>
              <span v-if="bd.primary_driver" class="dim-lead">
                主因 <strong>{{ bd.primary_driver.value }}</strong>
                ({{ formatSigned(bd.primary_driver.delta) }}
                <template v-if="bd.primary_driver.share_of_total_delta !== null">
                  / {{ formatSigned(bd.primary_driver.share_of_total_delta) }}%
                </template>)
              </span>
            </summary>

            <div class="dim-body">
              <div class="dim-columns">
                <div v-if="bd.top_positive_drivers.length" class="slice-col">
                  <div class="slice-col-head pos-text">正向拉动 Top 切片</div>
                  <div v-for="s in bd.top_positive_drivers.slice(0, 4)" :key="`p-${s.value}`" class="slice-row">
                    <span class="slice-name">{{ s.value }}</span>
                    <span class="slice-detail">
                      {{ formatNum(s.base_value) }} → {{ formatNum(s.comp_value) }}
                      <strong class="pos-text">{{ formatSigned(s.delta) }}</strong>
                    </span>
                  </div>
                </div>
                <div v-if="bd.top_negative_drags.length" class="slice-col">
                  <div class="slice-col-head neg-text">反向拖累 / 对冲切片</div>
                  <div v-for="s in bd.top_negative_drags.slice(0, 4)" :key="`n-${s.value}`" class="slice-row">
                    <span class="slice-name">{{ s.value }}</span>
                    <span class="slice-detail">
                      {{ formatNum(s.base_value) }} → {{ formatNum(s.comp_value) }}
                      <strong class="neg-text">{{ formatSigned(s.delta) }}</strong>
                    </span>
                  </div>
                </div>
              </div>

              <div class="dim-footer">
                <span class="dim-rcp-meta">
                  共 {{ bd.all_slices_count }} 个切片 · L1–L3 校验: {{ bd.verification_status }} ·
                  回执 <code>{{ bd.receipt_id || "—" }}</code>
                </span>
                <button
                  v-if="bd.receipt_id"
                  type="button"
                  class="mini-btn"
                  @click="inspectDimensionReceipt(bd.receipt_id, bd.dimension)"
                >
                  查看此维回执
                </button>
              </div>
            </div>
          </details>
        </div>
      </div>

      <!-- Step 4: Narrative + Disclaimer + Feedback Hook -->
      <div class="step-block">
        <div class="step-title">
          <span class="step-pill">Step 4</span>
          <strong>证据锁定归因结论</strong>
          <span class="pill">{{ report.narrative_source }}</span>
        </div>
        <div class="summary-prose">{{ report.summary_markdown }}</div>
      </div>
    </template>

    <footer v-if="!compact" class="diag-footer">
      <span class="diag-hint">发现归因口径或结论异常？一键反馈将自动入库至 BadCaseStore 治理队列。</span>
      <div class="diag-fb-actions">
        <button type="button" class="mini-btn" @click="emit('reportFeedback', 'thumbs_up')">👍 准确</button>
        <button type="button" class="mini-btn danger-btn" @click="emit('reportFeedback', 'thumbs_down')">👎 报错入库</button>
      </div>
    </footer>
  </section>
</template>

<style scoped>
.diag-card {
  background: var(--surface);
  border: 1px solid #bfdbfe;
  border-radius: 12px;
  overflow: hidden;
  display: flex;
  flex-direction: column;
}
.diag-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  padding: 10px 14px;
  background: #eff6ff;
  border-bottom: 1px solid #dbeafe;
}
.diag-head-left,
.diag-head-right {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
}
.diag-kicker {
  font-size: 10.5px;
  font-weight: 800;
  letter-spacing: 0.06em;
  color: #1d4ed8;
}
.diag-meta {
  font-size: 11.5px;
  color: var(--text-muted);
}
.gap-panel {
  padding: 14px;
  background: #fef2f2;
  color: #991b1b;
  font-size: 13px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.gap-panel p {
  margin: 0;
}
.gap-meta {
  font-size: 12px;
}
.step-block {
  padding: 12px 14px;
  border-bottom: 1px solid var(--border-subtle);
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.step-title {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 13px;
}
.step-pill {
  background: #1e293b;
  color: #ffffff;
  font-size: 10.5px;
  font-weight: 700;
  padding: 1px 6px;
  border-radius: 4px;
}
.period-tag {
  font-family: var(--font-mono);
  font-size: 11.5px;
  background: #f1f5f9;
  color: #0f172a;
  padding: 2px 7px;
  border-radius: 6px;
}
.baseline-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: 8px;
}
.stat-box {
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 8px 10px;
}
.stat-up {
  border-color: #bbf7d0;
  background: #f0fdf4;
}
.stat-down {
  border-color: #fecaca;
  background: #fef2f2;
}
.stat-label {
  font-size: 11px;
  color: var(--text-muted);
  margin-bottom: 3px;
}
.stat-val {
  font-size: 15px;
  font-weight: 700;
  font-variant-numeric: tabular-nums;
}
.stat-pct {
  font-size: 12px;
  font-weight: 600;
}
.ok-pill {
  background: #dcfce7;
  color: #166534;
}
.warn-pill {
  background: #fef3c7;
  color: #92400e;
}
.dom-tag {
  margin-left: 5px;
  font-size: 10.5px;
  font-weight: 700;
  background: #dbeafe;
  color: #1d4ed8;
  padding: 1px 5px;
  border-radius: 4px;
}
.factor-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.factor-row {
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface-alt);
}
.factor-row.dominant {
  border-color: #93c5fd;
  background: #f8fbff;
}
.factor-top {
  display: flex;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 12.5px;
  margin-bottom: 5px;
}
.factor-nums {
  font-variant-numeric: tabular-nums;
  color: var(--text-muted);
}
.pos-text {
  color: #15803d;
}
.neg-text {
  color: #b91c1c;
}
.bar-track {
  height: 6px;
  background: #e2e8f0;
  border-radius: 999px;
  overflow: hidden;
}
.bar-fill {
  height: 100%;
  border-radius: 999px;
}
.bar-pos {
  background: #16a34a;
}
.bar-neg {
  background: #dc2626;
}
.dim-accordion {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.dim-item {
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface-alt);
}
.dim-summary {
  list-style: none;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  padding: 8px 10px;
  cursor: pointer;
  font-size: 12.5px;
}
.dim-summary::-webkit-details-marker {
  display: none;
}
.dim-chevron {
  display: inline-block;
  font-size: 11px;
  color: var(--text-muted);
}
@media (prefers-reduced-motion: no-preference) {
  .dim-chevron {
    transition: transform 0.2s;
  }
}
.dim-item[open] > .dim-summary .dim-chevron {
  transform: rotate(90deg);
}
.dim-lead {
  margin-left: auto;
  font-size: 12px;
  color: var(--text-muted);
}
.dim-body {
  padding: 8px 12px 10px;
  border-top: 1px solid var(--border);
  background: var(--surface);
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.dim-columns {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 10px;
}
.slice-col {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.slice-col-head {
  font-size: 11.5px;
  font-weight: 700;
}
.slice-row {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
  padding: 3px 6px;
  border-radius: 5px;
  background: var(--surface-alt);
}
.slice-name {
  font-weight: 600;
}
.slice-detail {
  font-variant-numeric: tabular-nums;
  color: var(--text-muted);
}
.dim-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 6px;
  padding-top: 6px;
  border-top: 1px solid var(--border-subtle);
}
.dim-rcp-meta {
  font-size: 11.5px;
  color: var(--text-muted);
}
.summary-prose {
  font-size: 13px;
  line-height: 1.6;
  white-space: pre-line;
  color: var(--text);
}
.diag-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  padding: 8px 14px;
  background: var(--surface-alt);
}
.diag-hint {
  font-size: 11.5px;
  color: var(--text-muted);
}
.diag-fb-actions {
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
.mini-btn:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}
.danger-btn:hover {
  border-color: #dc2626;
  color: #b91c1c;
}
</style>
