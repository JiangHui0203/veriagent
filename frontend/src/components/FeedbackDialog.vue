<script setup lang="ts">
import { onMounted, ref } from "vue";
import { api, type FeedbackIssueType, type FeedbackResponse } from "../api";

export interface FeedbackContext {
  question: string;
  conversation_id?: string | null;
  turn_id?: string | null;
  run_id?: string | null;
  trace_id?: string | null;
  receipt_id?: string | null;
  decision?: string | null;
  sql?: string | null;
  answer_text?: string | null;
}

const props = defineProps<{
  workspaceId: string;
}>();

const emit = defineEmits<{
  submitted: [res: FeedbackResponse];
}>();

const dialogEl = ref<HTMLDialogElement | null>(null);
const commentEl = ref<HTMLTextAreaElement | null>(null);
const context = ref<FeedbackContext | null>(null);
const issueType = ref<FeedbackIssueType>("wrong_metric_or_scope");
const userComment = ref("");
const expectedAnswer = ref("");
const expectedSql = ref("");
const submitting = ref(false);
const errorMsg = ref("");
const createdResult = ref<FeedbackResponse | null>(null);

const ISSUE_OPTIONS: Array<{ value: FeedbackIssueType; label: string; hint: string }> = [
  { value: "wrong_metric_or_scope", label: "指标口径或业务状态范围有误", hint: "例如混淆了支付额与销售额，或漏滤 delivered/paid 状态" },
  { value: "wrong_time_window", label: "时间字段或日期边界有误", hint: "例如用错了时间列或日末截断边界不准确" },
  { value: "wrong_sql_or_join", label: "SQL 多表放大或聚合粒度错误", hint: "例如 1:N 明细表未预聚合导致金额翻倍或计数重复" },
  { value: "missed_or_false_refusal", label: "误拒答（可答却拒）或漏拒答（越界未拒）", hint: "例如数据范围内被误判 RED，或越界年份仍编造结论" },
  { value: "ungrounded_narrative", label: "文字结论与 SQL 实算数字不一致", hint: "例如自然语言总结中出现未在结果表出现的数字" },
];

function open(ctx: FeedbackContext) {
  context.value = ctx;
  issueType.value = "wrong_metric_or_scope";
  userComment.value = "";
  expectedAnswer.value = "";
  expectedSql.value = "";
  errorMsg.value = "";
  createdResult.value = null;
  dialogEl.value?.showModal();
}

function close() {
  dialogEl.value?.close();
}

async function submit() {
  if (!props.workspaceId || !context.value || submitting.value) return;
  if (!userComment.value.trim() && !expectedAnswer.value.trim() && !expectedSql.value.trim()) {
    errorMsg.value = "请至少填写问题说明、预期结果或参考 SQL 之一，便于根因归类与复现。";
    commentEl.value?.focus();
    return;
  }
  submitting.value = true;
  errorMsg.value = "";
  try {
    const res = await api.submitFeedback(props.workspaceId, {
      verdict: "thumbs_down",
      question: context.value.question,
      conversation_id: context.value.conversation_id ?? null,
      turn_id: context.value.turn_id ?? null,
      run_id: context.value.run_id ?? null,
      trace_id: context.value.trace_id ?? null,
      receipt_id: context.value.receipt_id ?? null,
      decision: context.value.decision ?? null,
      sql: context.value.sql ?? null,
      answer_text: context.value.answer_text ?? null,
      issue_type: issueType.value,
      user_comment: userComment.value.trim(),
      expected_answer: expectedAnswer.value.trim(),
      expected_sql: expectedSql.value.trim(),
    });
    createdResult.value = res;
    emit("submitted", res);
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : String(err);
  } finally {
    submitting.value = false;
  }
}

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
  <dialog ref="dialogEl" class="modal-dialog" closedby="any" aria-labelledby="feedback-dialog-title">
    <div class="dialog-header">
      <h1 id="feedback-dialog-title">在线纠错与 Bad Case 入库（Plane 3 治理闭环）</h1>
      <button type="button" class="icon-btn" aria-label="关闭报错弹窗" @click="close">✕</button>
    </div>

    <form v-if="!createdResult" class="dialog-body" @submit.prevent="submit">
      <div v-if="context" class="ctx-box">
        <div class="ctx-q">{{ context.question }}</div>
        <div class="ctx-meta">
          <span v-if="context.decision" class="pill">{{ context.decision }}</span>
          <span v-if="context.receipt_id">回执 <code>{{ context.receipt_id }}</code></span>
          <span v-if="context.turn_id">轮次 <code>{{ context.turn_id }}</code></span>
        </div>
      </div>

      <fieldset class="radio-fieldset">
        <legend>问题类型（将自动路由至对应修复层）</legend>
        <div class="radio-list">
          <label
            v-for="opt in ISSUE_OPTIONS"
            :key="opt.value"
            class="radio-item"
            :class="{ selected: issueType === opt.value }"
          >
            <input v-model="issueType" type="radio" name="issue_type" :value="opt.value" />
            <div>
              <div class="radio-label">{{ opt.label }}</div>
              <div class="radio-hint">{{ opt.hint }}</div>
            </div>
          </label>
        </div>
      </fieldset>

      <div class="field-group">
        <label for="fb-comment">问题说明 <span aria-hidden="true">*</span></label>
        <textarea
          id="fb-comment"
          ref="commentEl"
          v-model="userComment"
          name="user_comment"
          rows="2"
          placeholder="例如：该指标应仅统计 paid 状态，且需要按 invoice_id 先预聚合再求和..."
          autofocus
          :aria-invalid="Boolean(errorMsg) && !userComment.trim() ? 'true' : undefined"
          :aria-describedby="errorMsg ? 'fb-form-error' : undefined"
          @input="errorMsg = ''"
        />
      </div>

      <div class="field-group">
        <label for="fb-expected-answer">预期正确结果（可选）</label>
        <input
          id="fb-expected-answer"
          v-model="expectedAnswer"
          name="expected_answer"
          type="text"
          placeholder="例如：2024 Q4 净实收现金应为 1,516,302.97"
          @input="errorMsg = ''"
        />
      </div>

      <div class="field-group">
        <label for="fb-expected-sql">参考正确 SQL（可选 · 填写后自动触发实时 SQL AST-Diff 归因）</label>
        <textarea
          id="fb-expected-sql"
          v-model="expectedSql"
          name="expected_sql"
          rows="3"
          class="mono-area"
          autocorrect="off"
          autocapitalize="none"
          spellcheck="false"
          placeholder="SELECT ... FROM ... WHERE ..."
          @input="errorMsg = ''"
        />
      </div>

      <div v-if="errorMsg" id="fb-form-error" class="error-banner" role="alert">{{ errorMsg }}</div>

      <div class="dialog-actions">
        <button type="button" class="btn btn-secondary" @click="close">取消</button>
        <button type="submit" class="btn btn-primary" :disabled="submitting">
          {{ submitting ? "正在运行 RCA 并写入 BadCaseStore..." : "提交并入库 BadCaseStore" }}
        </button>
      </div>
    </form>

    <div v-else class="dialog-body" role="status" aria-live="polite">
      <div class="success-card">
        <strong>✓ 已入库 Plane 3 BadCaseStore 并完成 FixRouter 分流</strong>
        <dl class="result-dl">
          <dt>Bad Case ID</dt>
          <dd><code>{{ createdResult.bad_case_id }}</code></dd>
          <dt>根因分类</dt>
          <dd>
            <code>{{ createdResult.bad_case?.failure_category }}</code> /
            <code>{{ createdResult.bad_case?.failure_sub_type }}</code>
          </dd>
          <dt>路由修复目标</dt>
          <dd>
            <span class="badge badge-green">{{ createdResult.bad_case?.fix_target }}</span>
            <span v-if="createdResult.fix_plan?.priority" class="pill">{{ createdResult.fix_plan.priority }}</span>
          </dd>
          <dt>直接原因</dt>
          <dd>{{ createdResult.bad_case?.direct_cause }}</dd>
        </dl>
        <p v-if="createdResult.bad_case?.ast_diff" class="ast-note">
          ✓ 已附加实时 SQL AST-Diff 结构差异证据，可在左侧「治理」面板中查看并跟踪修复状态。
        </p>
      </div>
      <div class="dialog-actions">
        <button type="button" class="btn btn-primary" @click="close">完成</button>
      </div>
    </div>
  </dialog>
</template>

<style scoped>
.modal-dialog {
  border: 1px solid var(--border);
  border-radius: 14px;
  padding: 0;
  width: min(580px, 94vw);
  max-height: 88vh;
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
  max-height: calc(88vh - 58px);
}
.ctx-box {
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 9px 11px;
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.ctx-q {
  font-size: 13px;
  font-weight: 600;
}
.ctx-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 11.5px;
  color: var(--text-muted);
}
.radio-fieldset {
  border: none;
  padding: 0;
  margin: 0;
}
.radio-fieldset legend {
  font-size: 12px;
  font-weight: 700;
  color: var(--text-muted);
  margin-bottom: 6px;
}
.radio-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.radio-item {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 7px 10px;
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface-alt);
  cursor: pointer;
}
.radio-item.selected {
  border-color: var(--accent);
  background: #eff6ff;
}
.radio-item input[type="radio"] {
  margin-top: 3px;
  accent-color: var(--accent);
}
.radio-label {
  font-size: 12.5px;
  font-weight: 600;
}
.radio-hint {
  font-size: 11.5px;
  color: var(--text-muted);
}
.field-group {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.field-group label {
  font-size: 12px;
  font-weight: 600;
  color: var(--text);
}
.field-group input,
.field-group textarea {
  font: inherit;
  font-size: 13px;
  padding: 8px 10px;
  border: 1px solid #cbd5e1;
  border-radius: 8px;
  background: var(--surface);
  color: var(--text);
}
.field-group input:focus-visible,
.field-group textarea:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 1px;
}
.mono-area {
  font-family: var(--font-mono) !important;
  font-size: 12px !important;
}
.error-banner {
  background: #fef2f2;
  border: 1px solid #fecaca;
  color: #b91c1c;
  padding: 8px 10px;
  border-radius: 8px;
  font-size: 12.5px;
}
.success-card {
  background: #f0fdf4;
  border: 1px solid #bbf7d0;
  border-radius: 10px;
  padding: 14px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  color: #14532d;
}
.result-dl {
  display: grid;
  grid-template-columns: 96px minmax(0, 1fr);
  gap: 6px 10px;
  margin: 0;
  font-size: 12.5px;
}
.result-dl dt {
  font-weight: 700;
  color: var(--text-muted);
}
.result-dl dd {
  margin: 0;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}
.ast-note {
  margin: 0;
  font-size: 12px;
  color: #166534;
}
.dialog-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}
</style>
