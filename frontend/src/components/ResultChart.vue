<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import * as echarts from "echarts";
import type { ChartHint } from "../api";

const props = defineProps<{
  columns: string[];
  rows: Array<Array<unknown>>;
  chartHint: ChartHint;
}>();

const chartEl = ref<HTMLDivElement | null>(null);
const chartMode = ref<"line" | "bar">(props.chartHint.type === "line" ? "line" : "bar");
const adaptiveScale = ref(true);
const selectedCategories = ref<Set<string>>(new Set());
let instance: echarts.ECharts | null = null;
let observer: ResizeObserver | null = null;

const xIdx = computed(() => {
  const xCol = props.chartHint.x ?? props.columns[0];
  return Math.max(0, props.columns.indexOf(xCol));
});

const allCategories = computed(() => {
  const seen = new Set<string>();
  const list: string[] = [];
  for (const r of props.rows) {
    const label = String(r[xIdx.value] ?? "");
    if (!seen.has(label)) {
      seen.add(label);
      list.push(label);
    }
  }
  return list;
});

function resetSelection() {
  selectedCategories.value = new Set(allCategories.value);
}

watch(
  () => props.rows,
  () => resetSelection(),
  { immediate: true, deep: true }
);

watch(
  () => props.chartHint.type,
  (next) => {
    if (next === "line" || next === "bar") chartMode.value = next;
  }
);

function toggleCategory(cat: string) {
  const next = new Set(selectedCategories.value);
  if (next.has(cat)) {
    if (next.size > 1) next.delete(cat);
  } else {
    next.add(cat);
  }
  selectedCategories.value = next;
}

const filteredRows = computed(() => {
  if (!selectedCategories.value.size) return props.rows;
  return props.rows.filter((r) => selectedCategories.value.has(String(r[xIdx.value] ?? "")));
});

function renderChart() {
  if (!chartEl.value || !filteredRows.value.length || props.columns.length < 2) return;
  if (!instance) {
    instance = echarts.init(chartEl.value);
  }
  const yCols = (props.chartHint.y && props.chartHint.y.length ? props.chartHint.y : [props.columns[1]]).filter(
    (c) => props.columns.includes(c)
  );
  const categories = filteredRows.value.map((r) => String(r[xIdx.value] ?? ""));
  const palette = ["#2563eb", "#0f766e", "#d97706", "#7c3aed"];

  const seriesData = yCols.map((col) => {
    const cIdx = props.columns.indexOf(col);
    const nums = filteredRows.value.map((r) => {
      const v = Number(r[cIdx]);
      return Number.isFinite(v) ? v : 0;
    });
    const maxVal = Math.max(0, ...nums.map((v) => Math.abs(v)));
    return { col, nums, maxVal };
  });

  // Enable dual Y-axes automatically when 2 series differ in scale by > 5x
  let useDualAxis = false;
  if (seriesData.length === 2) {
    const [a, b] = seriesData;
    if (a.maxVal > 0 && b.maxVal > 0) {
      const ratio = Math.max(a.maxVal, b.maxVal) / Math.min(a.maxVal, b.maxVal);
      useDualAxis = ratio >= 5;
    }
  }

  const makeYAxis = (col?: string, color?: string, showSplit = true) => ({
    type: "value",
    name: col,
    nameTextStyle: color ? { color, fontSize: 11 } : undefined,
    scale: adaptiveScale.value,
    min: adaptiveScale.value
      ? (extent: { min: number; max: number }) => {
          const span = extent.max - extent.min;
          if (span <= 0) return Math.max(0, Math.floor(extent.min * 0.9));
          const padded = extent.min - span * 0.25;
          return extent.min >= 0 ? Math.max(0, Number(padded.toPrecision(3))) : Number(padded.toPrecision(3));
        }
      : 0,
    axisLabel: { color: "#475569" },
    splitLine: showSplit ? { lineStyle: { color: "#e2e8f0", type: "dashed" } } : { show: false },
  });

  const yAxis = useDualAxis
    ? [
        makeYAxis(seriesData[0].col, palette[0], true),
        makeYAxis(seriesData[1].col, palette[1], false),
      ]
    : makeYAxis(undefined, undefined, true);

  const series = seriesData.map((item, idx) => ({
    name: item.col,
    type: chartMode.value,
    yAxisIndex: useDualAxis ? idx : 0,
    smooth: chartMode.value === "line",
    barMaxWidth: 38,
    itemStyle: {
      color: palette[idx % palette.length],
      borderRadius: chartMode.value === "bar" ? [4, 4, 0, 0] : 0,
    },
    areaStyle: chartMode.value === "line" && !useDualAxis ? { opacity: 0.1 } : undefined,
    data: item.nums,
  }));

  instance.setOption(
    {
      tooltip: { trigger: "axis" },
      legend: yCols.length > 1 ? { top: 4, textStyle: { fontSize: 12 } } : undefined,
      grid: { left: 16, right: 16, top: yCols.length > 1 ? 44 : 20, bottom: 20, containLabel: true },
      xAxis: {
        type: "category",
        data: categories,
        axisLabel: { color: "#475569", rotate: categories.length > 8 ? 25 : 0 },
        axisLine: { lineStyle: { color: "#cbd5e1" } },
      },
      yAxis,
      series,
    },
    true
  );
}

onMounted(() => {
  renderChart();
  if (chartEl.value && typeof ResizeObserver !== "undefined") {
    observer = new ResizeObserver(() => instance?.resize());
    observer.observe(chartEl.value);
  }
});

watch([filteredRows, chartMode, adaptiveScale], renderChart, { deep: true });

onBeforeUnmount(() => {
  observer?.disconnect();
  instance?.dispose();
  instance = null;
});
</script>

<template>
  <section class="chart-card">
    <div class="chart-header">
      <div class="chart-title-wrap">
        <span class="section-label">Visualization</span>
        <span v-if="allCategories.length > 1" class="filter-hint">
          点击下方标签可自由筛选对比（已选 {{ selectedCategories.size }}/{{ allCategories.length }}）
        </span>
      </div>
      <div class="chart-controls">
        <div class="segmented" title="切换纵轴起点：自适应刻度可放大差异，从 0 开始严格按比例">
          <button type="button" :class="{ active: adaptiveScale }" @click="adaptiveScale = true">自适应刻度</button>
          <button type="button" :class="{ active: !adaptiveScale }" @click="adaptiveScale = false">从 0 开始</button>
        </div>
        <div class="segmented">
          <button type="button" :class="{ active: chartMode === 'bar' }" @click="chartMode = 'bar'">Bar</button>
          <button type="button" :class="{ active: chartMode === 'line' }" @click="chartMode = 'line'">Line</button>
        </div>
      </div>
    </div>

    <div v-if="allCategories.length > 1 && allCategories.length <= 24" class="filter-bar">
      <button
        v-for="cat in allCategories"
        :key="cat"
        type="button"
        class="filter-chip"
        :class="{ active: selectedCategories.has(cat) }"
        @click="toggleCategory(cat)"
      >
        {{ cat }}
      </button>
      <button
        v-if="selectedCategories.size < allCategories.length"
        type="button"
        class="filter-reset"
        @click="resetSelection"
      >
        全选
      </button>
    </div>

    <div ref="chartEl" class="chart-canvas" />
  </section>
</template>

<style scoped>
.chart-card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 12px 14px;
}
.chart-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 8px;
}
.chart-title-wrap {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.chart-controls {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-shrink: 0;
}
.filter-hint {
  font-size: 11.5px;
  color: var(--text-subtle);
}
.filter-bar {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 10px;
  padding-bottom: 8px;
  border-bottom: 1px solid var(--border-subtle);
}
.filter-chip {
  background: var(--surface-alt);
  border: 1px solid var(--border);
  color: var(--text-muted);
  border-radius: 999px;
  padding: 3px 10px;
  font-size: 11.5px;
  font-family: var(--font-mono);
  cursor: pointer;
  transition: background 0.14s, border-color 0.14s, color 0.14s;
}
.filter-chip.active {
  background: #eff6ff;
  border-color: var(--accent);
  color: var(--accent);
  font-weight: 600;
}
.filter-reset {
  background: none;
  border: none;
  color: var(--accent);
  font-size: 11.5px;
  font-weight: 600;
  cursor: pointer;
  padding: 2px 6px;
}
.filter-reset:hover {
  text-decoration: underline;
}
.chart-canvas {
  width: 100%;
  height: 270px;
}
</style>
