import "./style.css";
import {
  createIcons,
  ArrowUpRight,
  Download,
  MapPin,
  CalendarDays,
  ChevronDown,
  Wind,
  Thermometer,
  Gauge,
  Layers,
  ChartLine,
  Table2,
} from "lucide";
import { init, use, graphic, type ECharts } from "echarts/core";
import { LineChart } from "echarts/charts";
import { GridComponent, TooltipComponent } from "echarts/components";
import { CanvasRenderer } from "echarts/renderers";
import { observations, units, type Dataset, type Field } from "./data";

createIcons({
  icons: {
    ArrowUpRight,
    Download,
    MapPin,
    CalendarDays,
    ChevronDown,
    Wind,
    Thermometer,
    Gauge,
    Layers,
    ChartLine,
    Table2,
  },
});
use([LineChart, GridComponent, TooltipComponent, CanvasRenderer]);
const element = <T extends HTMLElement = HTMLElement>(selector: string) =>
  document.querySelector<T>(selector)!;
const docs = new URL("/docs", location.origin);
docs.port = "8000";
element<HTMLAnchorElement>("#docs").href = docs.href;
const calendar = element<HTMLFormElement>("#calendar");
const start = element<HTMLInputElement>("[name=start]");
const through = element<HTMLInputElement>("[name=through]");
const interval = element<HTMLSelectElement>("#interval");
const download = element<HTMLButtonElement>("#download");
const plot = element("#plot");
const rows = element("#rows");
const status = element("#status");
const retry = element("#status button");
const colors = ["#00868b", "#e87532"];
const pageSize = 10;
const formatDate = new Intl.DateTimeFormat("en-GB", {
  timeZone: "UTC",
  day: "numeric",
  month: "short",
  year: "numeric",
});
const number = (value: number | null | undefined) =>
  value == null ? "–" : value.toFixed(2);
let range = { start: "2026-01-01", through: "2026-01-31" };
let field: Field = "wind_speed";
let view = "chart";
let page = 0;
let dataset: Dataset | undefined;
let request: AbortController | undefined;
let chart: ECharts | undefined;

function switchButtons(selector: string, select: (value: string) => void) {
  const buttons = document.querySelectorAll<HTMLButtonElement>(
    selector + " button",
  );
  buttons.forEach(
    (button) =>
      (button.onclick = () => {
        if (button.ariaPressed === "true") return;
        buttons.forEach(
          (other) => (other.ariaPressed = String(other === button)),
        );
        select(button.value);
      }),
  );
}
switchButtons("#metrics", (value) => {
  field = value as Field;
  load();
});
switchButtons("#views", (value) => {
  view = value;
  renderView();
});
interval.onchange = () => load();
retry.onclick = () => load();
calendar.onbeforetoggle = (event) => {
  if ((event as ToggleEvent).newState !== "open") return;
  start.value = range.start;
  through.value = range.through;
  through.min = start.value;
};
start.oninput = () => (through.min = start.value);
calendar.onsubmit = (event) => {
  event.preventDefault();
  range = { start: start.value, through: through.value };
  calendar.hidePopover();
  load();
};

function showMessage(message: string, canRetry: boolean) {
  status.hidden = false;
  element("#status span").textContent = message;
  retry.hidden = !canRetry;
}

// On a fresh database the default month can arrive while the page is open.
const refreshMs = 15000;
let refresh: number | undefined;
async function load(attempts = 0) {
  window.clearTimeout(refresh);
  request?.abort();
  request = new AbortController();
  const { signal } = request;
  dataset = undefined;
  page = 0;
  download.disabled = true;
  plot.hidden = rows.hidden = true;
  element("#legend").replaceChildren();
  element("#summary").replaceChildren();
  element("#dates span").textContent = [range.start, range.through]
    .map((date) => formatDate.format(new Date(date)))
    .join(" – ");
  const metric = element("#metrics [aria-pressed=true]")
    .textContent.trim()
    .toLowerCase();
  element("h2").textContent =
    interval.selectedOptions[0].text + " " + metric + " (" + units[field] + ")";
  showMessage("Loading observations…", false);
  try {
    const result = await observations(range, field, interval.value, signal);
    if (signal.aborted) return;
    showSummary(result);
    if (attempts && result.series.some((s) => !s.count)) {
      refresh = window.setTimeout(() => load(attempts - 1), refreshMs);
    }
    if (!result.series.some((s) => s.count)) {
      showMessage(
        attempts
          ? "No readings yet. Checking every 15 seconds while the first sync may be running."
          : "No readings for these dates. Try another range or retry after syncing.",
        true,
      );
      return;
    }
    dataset = result;
    status.hidden = true;
    download.disabled = false;
    renderView();
  } catch (error) {
    if (!signal.aborted)
      showMessage(
        error instanceof Error ? error.message : "Unable to load observations.",
        true,
      );
  }
}

function showSummary({ series }: Dataset) {
  series.forEach((s, index) => {
    const label = document.createElement("span");
    label.style.setProperty("--station", colors[index]);
    label.textContent = s.name;
    element("#legend").append(label);
    const card = document.createElement("section");
    card.className = "panel";
    const title = document.createElement("h3");
    title.append(label.cloneNode(true), " · " + s.id);
    card.append(title);
    const details = document.createElement("div");
    for (const [name, value] of [
      ["Mean", number(s.mean) + " " + units[field]],
      ["Coverage", s.coverage == null ? "–" : number(s.coverage) + "%"],
      [
        "Samples",
        s.count.toLocaleString("en") + " / " + s.expected.toLocaleString("en"),
      ],
    ]) {
      const stat = document.createElement("div");
      const caption = document.createElement("small");
      caption.textContent = name;
      stat.append(caption, value);
      details.append(stat);
    }
    card.append(details);
    element("#summary").append(card);
  });
}

function renderView() {
  if (!dataset) return;
  plot.hidden = view !== "chart";
  rows.hidden = !plot.hidden;
  if (rows.hidden) drawChart(dataset);
  else drawTable(dataset);
}

function drawChart({ dates, series }: Dataset) {
  chart ??= init(plot);
  chart.resize();
  const tick = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Europe/Madrid",
    ...(interval.value === "monthly"
      ? { month: "short", year: "2-digit" }
      : dates[0].slice(0, 10) === dates.at(-1)?.slice(0, 10)
        ? { hour: "2-digit", minute: "2-digit" }
        : { month: "short", day: "numeric" }),
  });
  chart.setOption(
    {
      animation: false,
      color: colors,
      textStyle: { fontFamily: "Inter, sans-serif" },
      grid: { top: 16, left: 4, right: 22, bottom: 3, containLabel: true },
      tooltip: {
        trigger: "axis",
        confine: true,
        renderMode: "richText",
        valueFormatter: (value: unknown) =>
          typeof value === "number" ? number(value) + " " + units[field] : "–",
      },
      xAxis: {
        type: "category",
        data: dates,
        boundaryGap: false,
        axisTick: { show: false },
        axisLine: { lineStyle: { color: "#dce4e8" } },
        axisLabel: {
          color: "#617385",
          margin: 15,
          hideOverlap: true,
          interval: Math.max(
            0,
            Math.ceil(dates.length / (plot.clientWidth / 92)) - 1,
          ),
          formatter: (date: string) => tick.format(Date.parse(date)),
        },
      },
      yAxis: {
        type: "value",
        scale: field !== "wind_speed",
        axisLabel: { color: "#617385", margin: 14 },
        splitLine: { lineStyle: { color: "#dbe5e9", type: "dashed" } },
      },
      series: series.map((s, index) => ({
        name: s.name,
        type: "line",
        symbol: "circle",
        showSymbol: dates.length <= 5000,
        showAllSymbol: true,
        symbolSize: (_: unknown, { dataIndex: i }: { dataIndex: number }) =>
          dates.length <= 45 ||
          (s.values.get(dates[i - 1]) == null &&
            s.values.get(dates[i + 1]) == null)
            ? 5
            : 0,
        lineStyle: { width: 2.5 },
        areaStyle: {
          opacity: 0.11,
          color: new graphic.LinearGradient(0, 0, 0, 1, [
            { offset: 0, color: colors[index] },
            { offset: 1, color: "transparent" },
          ]),
        },
        data: dates.map((date) => s.values.get(date) ?? null),
      })),
    },
    true,
  );
}
new ResizeObserver(() => {
  if (!plot.hidden) chart?.resize();
}).observe(plot);

function drawTable({ dates, series }: Dataset) {
  const head = element<HTMLTableSectionElement>("thead");
  const body = element<HTMLTableSectionElement>("tbody");
  head.replaceChildren();
  body.replaceChildren();
  const header = head.insertRow();
  for (const name of ["Madrid time", ...series.map((s) => s.name)]) {
    const cell = document.createElement("th");
    cell.textContent = name;
    header.append(cell);
  }
  for (const date of dates.slice(page * pageSize, (page + 1) * pageSize)) {
    const row = body.insertRow();
    row.insertCell().textContent = date
      .replace("T", " ")
      .replace(/:00([+-])/, " $1");
    for (const s of series)
      row.insertCell().textContent = number(s.values.get(date));
  }
  const pages = Math.ceil(dates.length / pageSize);
  element(".pagination span").textContent = page + 1 + " / " + pages;
  element<HTMLButtonElement>(".pagination button:first-child").disabled =
    page === 0;
  element<HTMLButtonElement>(".pagination button:last-child").disabled =
    page === pages - 1;
}
element(".pagination button:first-child").onclick = () => {
  page--;
  renderView();
};
element(".pagination button:last-child").onclick = () => {
  page++;
  renderView();
};

download.onclick = () => {
  if (!dataset) return;
  const { dates, series } = dataset;
  const lines = [
    [
      "datetime",
      ...series.map((s) => s.id + "_" + field + " (" + units[field] + ")"),
    ].join(","),
  ];
  for (const date of dates)
    lines.push([date, ...series.map((s) => s.values.get(date))].join(","));
  const link = document.createElement("a");
  link.href = URL.createObjectURL(
    new Blob([lines.join("\r\n")], { type: "text/csv;charset=utf-8" }),
  );
  link.download =
    [field, interval.value, range.start, range.through].join("_") + ".csv";
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
};
load(20);
