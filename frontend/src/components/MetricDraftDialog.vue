<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { api, type MetricDraftItem, type MetricDraftResponse } from "../api";

const props = defineProps<{
  workspaceId: string;
  readonly: boolean;
}>();

const emit = defineEmits<{
  saved: [savedIds: string[]];
}>();

const dialogEl = ref<HTMLDialogElement | null>(null);
const loading = ref(false);
const saving = ref(false);
const errorMsg = ref("");
const statusMsg = ref("");
const draftResponse = ref<MetricDraftResponse | null>(null);
const selectedIds = ref<Set<string>>(new Set());

const verifiedSelectedCount = computed(() => selectedIds.value.size);

async function open() {
  errorMsg.value = "";
  statusMsg.value = "";
  draftResponse.value = null;
  selectedIds.value = new Set();
  dialogEl.value?.showModal();
  await fetchDrafts();
}

function close() {
  dialogEl.value?.close();
}

async function fetchDrafts() {
  if (!props.workspaceId) return;
  loading.value = true;
  errorMsg.value = "";
  try {
    const res = await api.draftMetrics(props.workspaceId, { max_metrics: 8, auto_save: false });
    draftResponse.value = res;
    selectedIds.value = new Set(res.drafts.filter((d) => d.verified).map((d) => d.metric_id));
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : String(err);
  } finally {
    loading.value = false;
  }
}

function toggleMetric(metricId: string) {
  const next = new Set(selectedIds.value);
  if (next.has(metricId)) next.delete(metricId);
  else next.add(metricId);
  selectedIds.value = next;
}

async function saveSelected() {
  if (!draftResponse.value || props.readonly || saving.value) return;
  const chosen: MetricDraftItem[] = draftResponse.value.drafts.filter((d) => selectedIds.value.has(d.metric_id));
  if (!chosen.length) {
    errorMsg.value = "请至少勾选一个要保存的指标契约。";
    return;
  }
  saving.value = true;
  errorMsg.value = "";
  statusMsg.value = "";
  try {
    const saved: string[] = [];
    for (const item of chosen) {
      await api.upsertMetric(props.workspaceId, {
        metric_id: item.metric_id,
        display_name: item.display_name,
        definition: item.definition,
        grain: item.grain,
        time_field: item.time_field,
        default_scope: item.default_scope,
        required_tables: item.required_tables,
        critical_rules: item.critical_rules,
        aliases: item.aliases,
        formula_hint: item.formula_hint,
        is_count: item.is_count,
      });
      saved.push(item.metric_id);
    }
    statusMsg.value = `已成功保存 ${saved.length} 项经 DuckDB + L1/L2 验证的指标契约。`;
    emit("saved", saved);
    close();
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : String(err);
  } finally {
    saving.value = false;
  }
}

// Progressive light-dismiss fallback for browsers without native dialog closedby support
onMounted(() => {
  const dialog = dialogEl.value;
  if (!dialog || "closedBy" in HTMLDialogElement.prototype) return;
  const outside = (e: PointerEvent) => {
    const r = dialog.getBoundingClientRect();
    return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
  };
  let pressedOutside = false;
  dialog.addEventListener("pointerdown", (e) => {
    pressedOutside = outside(e);
  });
  dialog.addEventListener("pointerup", (e) => {
    if (pressedOutside && outside(e)) dialog.close();
  });
});

defineExpose({ open, close });
</script>

<template>
  <dialog ref="dialogEl" class="modal-dialog" closedby="any" aria-labelledby="metric-draft-title">
    <div class="dialog-header">
      <h1 id="metric-draft-title">冷启动业务指标契约自动草案（DuckDB + L1/L2 实跑核验）</h1>
      <button type="button" class="icon-btn" aria-label="关闭指标草案弹窗" @click="close">✕</button>
    </div>

    <form class="dialog-body" @submit.prevent="saveSelected">
      <p class="intro-note">
        系统自动分析当前工作区的雪花 Schema、时间列与状态枚举，生成候选 <code>MetricContract</code> 并执行只读 DuckDB 探针与 L1/L2 零扇出验证。
      </p>

      <div v-if="loading" class="loading-box" role="status" aria-live="polite">
        正在分析 Schema 并执行 DuckDB + L1/L2 草案实跑校验...
      </div>

      <div v-else-if="draftResponse">
        <div class="summary-bar" role="status" aria-live="polite">
          <span>
            共生成 <strong>{{ draftResponse.total_drafted }}</strong> 项候选指标，
            <strong class="ok-text">{{ draftResponse.verified_count }}</strong> 项通过 DuckDB + L1/L2 验证
          </span>
          <span v-if="readonly" class="badge badge-yellow">只读示例库（仅预览）</span>
        </div>

        <fieldset class="draft-fieldset">
          <legend class="draft-legend">勾选要写入工作区指标库的契约</legend>
          <div class="draft-list">
            <label
              v-for="item in draftResponse.drafts"
              :key="item.metric_id"
              class="draft-row"
              :class="{ checked: selectedIds.has(item.metric_id) }"
            >
              <input
                type="checkbox"
                name="draft_metric"
                :value="item.metric_id"
                :checked="selectedIds.has(item.metric_id)"
                :disabled="readonly"
                @change="toggleMetric(item.metric_id)"
              />
              <div class="draft-content">
                <div class="draft-top">
                  <strong>{{ item.display_name }}</strong>
                  <code>{{ item.metric_id }}</code>
                  <span class="badge" :class="item.verified ? 'badge-green' : 'badge-yellow'">
                    {{ item.verified ? "✓ 已验证" : "⚠ 待复核" }}
                  </span>
                  <span v-if="item.sample_value !== undefined && item.sample_value !== null" class="sample-val">
                    实算样例: {{ Number(item.sample_value).toLocaleString(undefined, { maximumFractionDigits: 2 }) }}
                  </span>
                </div>
                <p class="draft-def">{{ item.definition }}</p>
                <div class="draft-meta">
                  <span v-if="item.formula_hint">公式: <code>{{ item.formula_hint }}</code></span>
                  <span v-if="item.default_scope">默认范围: <code>{{ item.default_scope }}</code></span>
                  <span v-if="item.required_tables.length">依赖表: <code>{{ item.required_tables.join(", ") }}</code></span>
                </div>
              </div>
            </label>
          </div>
        </fieldset>
      </div>

      <div v-if="errorMsg" class="error-banner" role="alert">{{ errorMsg }}</div>
      <div v-if="statusMsg" class="status-banner" role="status" aria-live="polite">{{ statusMsg }}</div>

      <div class="dialog-actions">
        <button type="button" class="btn btn-secondary" @click="close">关闭</button>
        <button
          v-if="!readonly"
          type="submit"
          class="btn btn-primary"
          :disabled="loading || saving"
        >
          {{ saving ? "正在保存契约..." : `保存已勾选指标 (${verifiedSelectedCount})` }}
        </button>
      </div>
    </form>
  </dialog>
</template>

<style scoped>
.modal-dialog {
  border: 1px solid var(--border);
  border-radius: 14px;
  padding: 0;
  width: min(680px, 94vw);
  max-height: 86vh;
  background: var(--surface);
  color: var(--text);
  box-shadow: 0 24px 48px rgba(15, 23, 42, 0.2);
}
.modal-dialog:modal {
  overscroll-behavior: contain;
}
.modal-dialog::backdrop {
  background: rgba(15, 23, 42, 0.45);
  overflow: hidden;
  overscroll-behavior: contain;
}
.dialog-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 14px 18px;
  border-bottom: 1px solid var(--border);
}
.dialog-header h1 {
  margin: 0;
  font-size: 15px;
  font-weight: 700;
}
.dialog-body {
  padding: 16px 18px;
  display: flex;
  flex-direction: column;
  gap: 12px;
  overflow-y: auto;
  max-height: calc(86vh - 60px);
}
.intro-note {
  margin: 0;
  font-size: 12.5px;
  color: var(--text-muted);
  line-height: 1.5;
}
.loading-box {
  padding: 20px;
  text-align: center;
  font-size: 13px;
  color: var(--text-muted);
  background: var(--surface-alt);
  border-radius: 10px;
}
.summary-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  padding: 8px 12px;
  background: #f0fdf4;
  border: 1px solid #bbf7d0;
  border-radius: 8px;
  font-size: 12.5px;
  margin-bottom: 10px;
}
.ok-text {
  color: #15803d;
}
.draft-fieldset {
  border: none;
  padding: 0;
  margin: 0;
}
.draft-legend {
  font-size: 12px;
  font-weight: 700;
  color: var(--text-muted);
  margin-bottom: 8px;
}
.draft-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.draft-row {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--surface-alt);
  cursor: pointer;
}
.draft-row.checked {
  border-color: #93c5fd;
  background: #f8fbff;
}
.draft-row input[type="checkbox"] {
  margin-top: 3px;
  accent-color: var(--accent);
}
.draft-content {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.draft-top {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  font-size: 13px;
}
.sample-val {
  margin-left: auto;
  font-size: 11.5px;
  font-family: var(--font-mono);
  color: #15803d;
  font-weight: 600;
}
.draft-def {
  margin: 0;
  font-size: 12px;
  color: var(--text-muted);
}
.draft-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  font-size: 11.5px;
  color: var(--text-muted);
}
.error-banner {
  background: #fef2f2;
  border: 1px solid #fecaca;
  color: #b91c1c;
  padding: 8px 10px;
  border-radius: 8px;
  font-size: 12.5px;
}
.status-banner {
  background: #f0fdf4;
  border: 1px solid #bbf7d0;
  color: #166534;
  padding: 8px 10px;
  border-radius: 8px;
  font-size: 12.5px;
}
.dialog-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  padding-top: 4px;
}
</style>
