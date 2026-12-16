<script setup lang="ts">
import { ref } from "vue";
import { api, type WorkspaceSummary } from "../api";

const emit = defineEmits<{
  created: [ws: WorkspaceSummary];
}>();

const dialogEl = ref<HTMLDialogElement | null>(null);
const files = ref<File[]>([]);
const workspaceId = ref("");
const name = ref("");
const description = ref("");
const overwrite = ref(false);
const showAdvanced = ref(false);
const dragging = ref(false);
const uploading = ref(false);
const errorMsg = ref("");

function open() {
  files.value = [];
  workspaceId.value = "";
  name.value = "";
  description.value = "";
  overwrite.value = false;
  showAdvanced.value = false;
  errorMsg.value = "";
  dialogEl.value?.showModal();
}

function close() {
  dialogEl.value?.close();
}

function applyPickedFiles(picked: File[]) {
  files.value = picked;
  if (!workspaceId.value && files.value.length) {
    const stem = files.value[0].name.replace(/\.[^.]+$/, "");
    workspaceId.value = stem.toLowerCase().replace(/[^a-z0-9]+/g, "_") || "dataset";
    name.value = stem;
  }
}

function onFileSelect(e: Event) {
  const input = e.target as HTMLInputElement;
  if (input.files?.length) applyPickedFiles(Array.from(input.files));
}

function onDrop(e: DragEvent) {
  dragging.value = false;
  if (e.dataTransfer?.files?.length) applyPickedFiles(Array.from(e.dataTransfer.files));
}

async function submit() {
  if (!files.value.length) {
    errorMsg.value = "请先选择至少一个 CSV、TSV、Excel (.xlsx)、Parquet、JSON 或 DuckDB 文件。";
    return;
  }
  uploading.value = true;
  errorMsg.value = "";
  try {
    const fd = new FormData();
    for (const f of files.value) fd.append("files", f);
    fd.append("workspace_id", workspaceId.value.trim());
    fd.append("name", name.value.trim());
    fd.append("description", description.value.trim());
    fd.append("overwrite", String(overwrite.value));
    const res = await api.uploadWorkspace(fd);
    emit("created", res.workspace);
    close();
  } catch (err) {
    errorMsg.value = err instanceof Error ? err.message : String(err);
  } finally {
    uploading.value = false;
  }
}

defineExpose({ open, close });
</script>

<template>
  <dialog ref="dialogEl" class="modal-dialog" closedby="any" aria-labelledby="upload-dialog-title">
    <div class="dialog-header">
      <h1 id="upload-dialog-title">上传数据创建工作空间</h1>
      <button type="button" class="icon-btn" aria-label="Close dialog" @click="close">✕</button>
    </div>

    <form class="dialog-body" @submit.prevent="submit">
      <div
        class="dropzone"
        :class="{ active: dragging }"
        @dragover.prevent="dragging = true"
        @dragleave="dragging = false"
        @drop.prevent="onDrop"
      >
        <p class="drop-title">拖入 CSV / Excel (.xlsx) / Parquet / JSON / DuckDB 文件</p>
        <p class="drop-sub">支持一次上传多张表，系统会自动建库、识别日期范围与潜在主外键关系。</p>
        <label class="btn btn-secondary">
          选择文件
          <input
            type="file"
            multiple
            accept=".csv,.tsv,.xlsx,.parquet,.json,.jsonl,.duckdb"
            class="sr-only"
            @change="onFileSelect"
          />
        </label>
        <ul v-if="files.length" class="file-list">
          <li v-for="f in files" :key="f.name">✓ {{ f.name }} ({{ (f.size / 1024).toFixed(1) }} KB)</li>
        </ul>
      </div>

      <div v-if="files.length && !showAdvanced" class="auto-summary">
        将自动创建空间 <strong>{{ name || workspaceId }}</strong>（ID: <code>{{ workspaceId }}</code>）
      </div>

      <button type="button" class="toggle-advanced" @click="showAdvanced = !showAdvanced">
        {{ showAdvanced ? "▾ 收起自定义设置" : "▸ 自定义空间名称与选项（可选）" }}
      </button>

      <div v-if="showAdvanced" class="advanced-box">
        <div class="field-grid">
          <label class="field">
            <span>Workspace ID</span>
            <input v-model="workspaceId" type="text" placeholder="e.g. online_retail" />
          </label>
          <label class="field">
            <span>显示名称</span>
            <input v-model="name" type="text" placeholder="e.g. Online Retail II" />
          </label>
        </div>

        <label class="field">
          <span>数据说明（可选）</span>
          <input v-model="description" type="text" placeholder="简单备注这份数据的业务背景..." />
        </label>

        <label class="checkbox-row">
          <input v-model="overwrite" type="checkbox" />
          <span>若存在同名 Workspace ID，覆盖原数据</span>
        </label>
      </div>

      <div v-if="errorMsg" class="error-banner">{{ errorMsg }}</div>

      <div class="dialog-actions">
        <button type="button" class="btn btn-secondary" @click="close">取消</button>
        <button type="submit" class="btn btn-primary" :disabled="uploading || !files.length">
          {{ uploading ? "正在导入并自动画像..." : "开始导入" }}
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
  width: min(520px, 92vw);
  background: var(--surface);
  color: var(--text);
  box-shadow: 0 24px 48px rgba(15, 23, 42, 0.18);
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
  padding: 16px 20px;
  border-bottom: 1px solid var(--border);
}
.dialog-header h1 {
  margin: 0;
  font-size: 16px;
  font-weight: 700;
}
.dialog-body {
  padding: 18px 20px;
  display: flex;
  flex-direction: column;
  gap: 12px;
}
.dropzone {
  border: 2px dashed var(--border);
  border-radius: 10px;
  padding: 22px 16px;
  text-align: center;
  background: var(--surface-alt);
  transition: border-color 0.15s, background 0.15s;
}
.dropzone.active {
  border-color: var(--accent);
  background: #eff6ff;
}
.drop-title {
  margin: 0 0 4px;
  font-weight: 600;
  font-size: 13.5px;
}
.drop-sub {
  margin: 0 0 12px;
  color: var(--text-muted);
  font-size: 12px;
}
.file-list {
  list-style: none;
  padding: 0;
  margin: 12px 0 0;
  font-size: 12px;
  color: #15803d;
  font-weight: 500;
}
.auto-summary {
  font-size: 12px;
  color: var(--text-muted);
  background: var(--surface-alt);
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 7px 10px;
}
.toggle-advanced {
  align-self: flex-start;
  background: none;
  border: none;
  color: var(--accent);
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
  padding: 2px 0;
}
.toggle-advanced:hover {
  text-decoration: underline;
}
.advanced-box {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--surface-alt);
}
.field-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
}
.field {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  font-weight: 600;
}
.field input {
  padding: 7px 10px;
  border: 1px solid var(--border);
  border-radius: 8px;
  font-size: 13px;
  background: var(--surface);
}
.checkbox-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 12px;
  color: var(--text-muted);
}
.dialog-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 4px;
}
.error-banner {
  background: #fef2f2;
  color: #b91c1c;
  border: 1px solid #fecaca;
  border-radius: 8px;
  padding: 8px 12px;
  font-size: 12.5px;
}
</style>
