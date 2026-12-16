<script setup lang="ts">
import { computed, ref } from "vue";
import type { AnalysisResponse } from "../api";

const props = defineProps<{
  analysis: AnalysisResponse | null;
}>();

const activeTab = ref<"checks" | "sql" | "markdown">("checks");

const receipt = computed(() => props.analysis?.receipt ?? null);
const decision = computed(() => props.analysis?.delivery.decision ?? null);

const decisionMeta = computed(() => {
  if (decision.value === "AUTO_DELIVER") {
    return { label: "AUTO DELIVER", cls: "badge-green", desc: "Deterministic checks passed and execution votes agreed." };
  }
  if (decision.value === "NEEDS_HUMAN_REVIEW") {
    return { label: "NEEDS REVIEW", cls: "badge-yellow", desc: "Candidates diverged or lacked quorum; inspect AST diff below." };
  }
  if (decision.value === "STOP_WITH_DATA_GAP") {
    return { label: "SAFE REFUSAL", cls: "badge-red", desc: "Refused with deterministic missing-field or time-coverage evidence." };
  }
  return null;
});

const joinFanoutWarning = computed(() => {
  const grains = receipt.value?.scope.join_grain ?? [];
  return grains.some((g) => g.assessment.includes("未证明"));
});
</script>

<template>
  <aside class="receipt-pane">
    <div class="pane-header">
      <div class="pane-title-wrap">
        <span class="pane-title">Audit Receipt</span>
        <button type="button" class="help-tip tip-right" aria-label="什么是审核回执">
          ?
          <span class="tip-bubble">
            审核回执（Audit Receipt）：展示每次回答背后的确定性证据，包括只读 SQL 检查、防多表 Join 放大检测、DuckDB 中间行数探针，以及多次独立采样的投票一致性。
          </span>
        </button>
      </div>
      <span v-if="decisionMeta" :class="['badge', decisionMeta.cls]">{{ decisionMeta.label }}</span>
    </div>

    <div v-if="!analysis || !receipt" class="empty-receipt">
      <p>Run a question to inspect deterministic SQL verification, join fan-out checks, DuckDB intermediate row probes, and execution voting.</p>
    </div>

    <template v-else>
      <div class="tab-bar">
        <button type="button" :class="{ active: activeTab === 'checks' }" @click="activeTab = 'checks'">Checks &amp; Probes</button>
        <button type="button" :class="{ active: activeTab === 'sql' }" @click="activeTab = 'sql'">SQL &amp; Trace</button>
        <button type="button" :class="{ active: activeTab === 'markdown' }" @click="activeTab = 'markdown'">Markdown</button>
      </div>

      <div v-if="activeTab === 'checks'" class="receipt-body">
        <div class="check-list">
          <div class="check-item" :class="receipt.parsed ? 'ok' : 'warn'">
            <span class="check-icon">{{ receipt.parsed ? "✓" : "!" }}</span>
            <div>
              <div class="check-title">SQL Read-Only &amp; AST Check</div>
              <div class="check-sub">
                Tables: {{ (receipt.scope.tables ?? []).join(", ") || "—" }}
              </div>
            </div>
          </div>

          <div class="check-item" :class="joinFanoutWarning ? 'warn' : 'ok'">
            <span class="check-icon">{{ joinFanoutWarning ? "!" : "✓" }}</span>
            <div>
              <div class="check-title">Join Fan-Out Protection</div>
              <div v-if="receipt.scope.join_grain?.length" class="check-sub">
                <div v-for="(g, idx) in receipt.scope.join_grain" :key="idx">
                  {{ g.scope }}: {{ g.assessment }}
                </div>
              </div>
              <div v-else class="check-sub">No multi-table detail fan-out detected.</div>
            </div>
          </div>

          <div class="check-item" :class="decision === 'AUTO_DELIVER' ? 'ok' : decision === 'STOP_WITH_DATA_GAP' ? 'err' : 'warn'">
            <span class="check-icon">{{ decision === "AUTO_DELIVER" ? "✓" : decision === "STOP_WITH_DATA_GAP" ? "⊘" : "?" }}</span>
            <div>
              <div class="check-title">Execution Voting ({{ receipt.confidence.votes }}/{{ receipt.confidence.total }})</div>
              <div class="check-sub">
                Repairs: {{ receipt.confidence.repairs }} · Main rows: {{ receipt.cardinality.main_rows ?? "—" }}
              </div>
            </div>
          </div>
        </div>

        <section v-if="receipt.cardinality.probes.length" class="sub-block">
          <div class="section-label">DuckDB Intermediate Row Probes</div>
          <ul class="probe-list">
            <li v-for="(p, idx) in receipt.cardinality.probes" :key="idx">
              <span class="probe-stage">{{ p.stage }}</span>
              <span class="probe-val">{{ p.rows !== undefined ? p.rows.toLocaleString() + " rows" : p.error }}</span>
            </li>
          </ul>
        </section>

        <section v-if="receipt.scope.conditions?.length" class="sub-block">
          <div class="section-label">Active Filter Predicates</div>
          <ul class="cond-list">
            <li v-for="(c, idx) in receipt.scope.conditions" :key="idx">
              <span class="pill">{{ c.kind }}</span>
              <code>{{ c.predicate }}</code>
            </li>
          </ul>
        </section>

        <section v-if="receipt.confidence.gap_evidence" class="sub-block">
          <div class="section-label">Deterministic Refusal Evidence</div>
          <pre class="code-box">{{ JSON.stringify(receipt.confidence.gap_evidence, null, 2) }}</pre>
        </section>

        <section v-if="receipt.confidence.branches?.length" class="sub-block">
          <div class="section-label">Divergent Candidate Branches (AST Diff)</div>
          <div v-for="b in receipt.confidence.branches" :key="b.sample" class="branch-card">
            <div class="branch-head">Candidate #{{ b.sample }}</div>
            <div v-if="b.distinct_terms?.length" class="branch-diff">
              <span v-for="(t, i) in b.distinct_terms" :key="i" class="diff-chip">{{ t }}</span>
            </div>
            <pre v-if="b.sql" class="code-box small">{{ b.sql }}</pre>
            <div v-if="b.error" class="err-text">{{ b.error }}</div>
          </div>
        </section>
      </div>

      <div v-else-if="activeTab === 'sql'" class="receipt-body">
        <div class="section-label">Executed SQL</div>
        <pre class="code-box">{{ receipt.reproduce.sql || "-- No SQL executed (refused before execution)" }}</pre>

        <div class="section-label" style="margin-top: 14px">Candidate Samples ({{ analysis.candidates.length }})</div>
        <div v-for="(cand, idx) in analysis.candidates" :key="idx" class="branch-card">
          <div class="branch-head">
            Sample #{{ cand.sample }} · <span class="pill">{{ cand.status }}</span> · repairs: {{ cand.repairs }}
          </div>
          <pre v-if="cand.sql" class="code-box small">{{ cand.sql }}</pre>
          <div v-if="cand.error" class="err-text">{{ cand.error }}</div>
        </div>
      </div>

      <div v-else class="receipt-body">
        <pre class="code-box">{{ analysis.receipt_markdown }}</pre>
      </div>
    </template>
  </aside>
</template>

<style scoped>
.receipt-pane {
  display: flex;
  flex-direction: column;
  height: 100%;
  border-left: 1px solid var(--border);
  background: var(--surface);
  overflow: hidden;
}
.pane-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 14px 16px;
  border-bottom: 1px solid var(--border);
}
.pane-title {
  font-weight: 700;
  font-size: 14px;
}
.pane-title-wrap {
  display: flex;
  align-items: center;
  gap: 6px;
}
.empty-receipt {
  padding: 24px 16px;
  color: var(--text-muted);
  font-size: 13px;
  line-height: 1.6;
}
.tab-bar {
  display: flex;
  border-bottom: 1px solid var(--border);
  padding: 0 12px;
  gap: 4px;
}
.tab-bar button {
  background: none;
  border: none;
  padding: 10px 10px;
  font-size: 12px;
  font-weight: 600;
  color: var(--text-muted);
  cursor: pointer;
  border-bottom: 2px solid transparent;
}
.tab-bar button.active {
  color: var(--accent);
  border-bottom-color: var(--accent);
}
.receipt-body {
  flex: 1;
  overflow-y: auto;
  padding: 14px 16px;
}
.check-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.check-item {
  display: flex;
  gap: 10px;
  padding: 10px 12px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--surface-alt);
  font-size: 12.5px;
}
.check-item.ok .check-icon {
  color: #15803d;
}
.check-item.warn .check-icon {
  color: #b45309;
}
.check-item.err .check-icon {
  color: #b91c1c;
}
.check-icon {
  font-weight: 800;
  font-size: 14px;
  line-height: 1.2;
}
.check-title {
  font-weight: 600;
  margin-bottom: 2px;
}
.check-sub {
  color: var(--text-muted);
  font-size: 12px;
}
.sub-block {
  margin-top: 14px;
}
.probe-list,
.cond-list {
  list-style: none;
  padding: 0;
  margin: 6px 0 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.probe-list li {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 10px;
  background: var(--surface-alt);
  border-radius: 6px;
  font-size: 12px;
}
.probe-val {
  font-family: var(--font-mono);
  font-weight: 600;
  color: var(--accent);
}
.cond-list li {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  font-size: 12px;
}
.cond-list code {
  font-family: var(--font-mono);
  word-break: break-all;
}
.branch-card {
  margin-top: 8px;
  padding: 10px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface-alt);
}
.branch-head {
  font-size: 12px;
  font-weight: 600;
  margin-bottom: 6px;
}
.branch-diff {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  margin-bottom: 6px;
}
.diff-chip {
  font-family: var(--font-mono);
  font-size: 11px;
  background: #fef3c7;
  color: #92400e;
  padding: 2px 6px;
  border-radius: 4px;
}
.code-box {
  background: #0f172a;
  color: #e2e8f0;
  padding: 10px 12px;
  border-radius: 8px;
  font-family: var(--font-mono);
  font-size: 12px;
  overflow-x: auto;
  white-space: pre-wrap;
  word-break: break-word;
  margin: 6px 0 0;
}
.code-box.small {
  font-size: 11.5px;
  padding: 8px 10px;
}
.err-text {
  color: #b91c1c;
  font-size: 12px;
  margin-top: 6px;
}
</style>
