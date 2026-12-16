<script setup lang="ts">
const props = withDefaults(
  defineProps<{
    columns: string[];
    rows: Array<Array<unknown>>;
    caption?: string;
    maxHeight?: string;
  }>(),
  { caption: "Query result table", maxHeight: "340px" }
);

function formatCell(val: unknown): string {
  if (val === null || val === undefined) return "NULL";
  if (typeof val === "number") {
    return Number.isInteger(val) ? val.toLocaleString() : val.toLocaleString(undefined, { maximumFractionDigits: 4 });
  }
  return String(val);
}
</script>

<template>
  <div
    tabindex="0"
    role="region"
    :aria-label="props.caption"
    class="table-wrapper"
    :style="{ maxBlockSize: props.maxHeight }"
  >
    <table class="data-table">
      <caption class="sr-only">{{ props.caption }}</caption>
      <thead>
        <tr>
          <th v-for="col in props.columns" :key="col" scope="col">{{ col }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="(row, rIdx) in props.rows" :key="rIdx">
          <template v-for="(cell, cIdx) in row" :key="cIdx">
            <th v-if="cIdx === 0" scope="row" :data-label="props.columns[cIdx]">
              <span :class="{ 'null-val': cell === null || cell === undefined }">{{ formatCell(cell) }}</span>
            </th>
            <td v-else :data-label="props.columns[cIdx]" :class="{ 'num-cell': typeof cell === 'number' }">
              <span :class="{ 'null-val': cell === null || cell === undefined }">{{ formatCell(cell) }}</span>
            </td>
          </template>
        </tr>
      </tbody>
    </table>
  </div>
</template>

<style scoped>
.table-wrapper {
  overflow: auto;
  max-inline-size: 100%;
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--surface);
  container-type: inline-size;
}
.data-table {
  width: 100%;
  table-layout: auto;
  border-collapse: separate;
  border-spacing: 0;
  font-size: 13px;
}
.data-table thead {
  position: sticky;
  inset-block-start: 0;
  z-index: 2;
}
.data-table thead th {
  background: var(--surface-alt);
  color: var(--text-muted);
  font-weight: 600;
  text-align: center;
  padding: 9px 14px;
  border-bottom: 1px solid var(--border);
  white-space: nowrap;
}
.data-table tbody th {
  position: sticky;
  inset-inline-start: 0;
  z-index: 1;
  background: var(--surface);
  font-weight: 500;
  text-align: center;
  padding: 8px 14px;
  border-bottom: 1px solid var(--border-subtle);
  white-space: nowrap;
}
.data-table tbody td {
  padding: 8px 14px;
  text-align: center;
  border-bottom: 1px solid var(--border-subtle);
  white-space: nowrap;
}
.data-table tbody tr:hover th,
.data-table tbody tr:hover td {
  background: #f8fafc;
}
.num-cell {
  font-variant-numeric: tabular-nums;
  text-align: center;
}
.null-val {
  color: var(--text-subtle);
  font-style: italic;
}
@container (width < 420px) {
  .data-table,
  .data-table thead,
  .data-table tbody,
  .data-table tr,
  .data-table th,
  .data-table td {
    display: block;
  }
  .data-table thead {
    display: none;
  }
  .data-table tr {
    border-bottom: 2px solid var(--border);
    padding: 6px 0;
  }
  .data-table tbody th {
    position: sticky;
    inset-block-start: 0;
    background: var(--surface-alt);
  }
  .data-table td::before {
    content: attr(data-label) ": ";
    font-weight: 600;
    color: var(--text-muted);
  }
}
</style>
