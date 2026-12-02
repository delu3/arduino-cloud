"use strict";
const form = document.querySelector("#filters");
const status = document.querySelector("#status");
let rows = [], offset = 0, active = new URLSearchParams({scope:form.elements.scope.value}), loading = false;
const pageSize = 100;
const formatTime = value => new Date(value).toLocaleString("ja-JP");
const show = value => value == null ? "—" : String(value);

function svgNode(tag, attrs = {}, text) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  if (text !== undefined) node.textContent = text;
  return node;
}
function drawChart() {
  const chart = document.querySelector("#chart"), key = document.querySelector("#series").value;
  chart.replaceChildren();
  const points = [...rows].reverse();
  const present = points.filter(r => r[key] != null);
  if (!present.length) { chart.textContent = "表示できるデータがありません。"; return; }
  const svg = svgNode("svg", {viewBox:"0 0 1000 290", "aria-hidden":"true"});
  const values = present.map(r => Number(r[key]));
  let min = Math.min(...values), max = Math.max(...values);
  if (["comfort", "thermal", "brightness"].includes(key)) { min = 1; max = 5; }
  else if (min === max) { min -= 1; max += 1; }
  const t0 = Date.parse(points[0].received_at), t1 = Date.parse(points.at(-1).received_at);
  const x = row => t1 === t0 ? 530 : 70 + (Date.parse(row.received_at) - t0) / (t1 - t0) * 860;
  const y = value => 230 - (value - min) / (max - min) * 200;
  for (let i = 0; i < 5; i++) {
    const value = min + (max - min) * i / 4;
    svg.append(svgNode("line", {x1:70,x2:930,y1:y(value),y2:y(value)}));
    svg.append(svgNode("text", {x:60,y:y(value)+5,"text-anchor":"end"}, value.toFixed(1)));
  }
  let path = "", connected = false;
  for (const row of points) {
    if (row[key] == null) { connected = false; continue; }
    path += `${connected ? "L" : "M"}${x(row)},${y(row[key])} `;
    connected = true;
  }
  svg.append(svgNode("path", {d:path}));
  for (const row of present) {
    const dot = svgNode("circle", {cx:x(row),cy:y(row[key]),r:3});
    dot.append(svgNode("title", {}, `${formatTime(row.received_at)}: ${row[key]}`));
    svg.append(dot);
  }
  svg.append(svgNode("text", {x:70,y:267}, formatTime(points[0].received_at)));
  svg.append(svgNode("text", {x:930,y:267,"text-anchor":"end"}, formatTime(points.at(-1).received_at)));
  chart.append(svg);
}
function render() {
  const body = document.querySelector("#rows");
  body.replaceChildren();
  for (const row of rows) {
    const tr = document.createElement("tr");
    const reasons = {missing_session:"ID なし", session_unavailable:"セッション照合不可"};
    const decision = reasons[row.association_reason] ?? (active.get("scope") === "unassigned" ? "要確認" : null);
    for (const value of [formatTime(row.received_at),row.device_id,sessionLabels.get(row.session_id) ?? row.session_id,decision,row.temperature,row.humidity,row.light,row.comfort,row.thermal,row.brightness]) {
      const td = document.createElement("td"); td.textContent = show(value); tr.append(td);
    }
    body.append(tr);
  }
  for (const key of ["temperature","humidity","light"]) document.getElementById(key).textContent = show(rows[0]?.[key]);
  drawChart();
}
async function load(newOffset, params) {
  if (loading) return;
  loading = true;
  form.querySelectorAll("button").forEach(b => b.disabled = true);
  status.textContent = "データを取得しています…";
  let hasMore = false;
  try {
    const query = new URLSearchParams(params);
    query.set("offset", newOffset); query.set("limit", pageSize);
    const response = await fetch(`/api/readings?${query}`);
    if (!response.ok) throw new Error(response.status === 401 ? "認証が必要です。ページを再読み込みしてください。" : "取得に失敗しました。日時・接続を確認してください。");
    const data = await response.json();
    rows = data.rows; offset = newOffset; active = new URLSearchParams(params); hasMore = data.has_more;
    render();
    status.textContent = rows.length ? `${offset + 1}～${offset + rows.length} 件目。${hasMore ? "続きがあります。" : "この検索の末尾です。"}` : "該当するデータはありません。";
  } catch (error) {
    rows = []; render();
    status.textContent = error.message;
  } finally {
    loading = false;
    form.querySelectorAll("button").forEach(b => b.disabled = false);
    document.querySelector("#previous").disabled = offset === 0;
    document.querySelector("#next").disabled = !hasMore;
  }
}
form.addEventListener("submit", event => {
  event.preventDefault();
  const params = new URLSearchParams();
  for (const [key, value] of new FormData(form)) {
    if (value) params.set(key, key === "start" || key === "end" ? new Date(value).toISOString() : value);
  }
  if (params.has("start") && params.has("end") && params.get("start") > params.get("end")) {
    status.textContent = "開始日時は終了日時以前にしてください。"; return;
  }
  if (params.get("scope") === "unassigned") params.delete("session_id");
  load(0, params);
});
document.querySelector("#previous").addEventListener("click", () => load(Math.max(0, offset-pageSize), active));
document.querySelector("#next").addEventListener("click", () => load(offset+pageSize, active));
document.querySelector("#series").addEventListener("change", drawChart);
document.querySelector("#export").addEventListener("click", async () => {
  const button = document.querySelector("#export"); button.disabled = true;
  try {
    const response = await fetch(`/export.xlsx?${active}`);
    if (!response.ok) throw new Error(response.status === 413 ? "1万件を超えています。期間を絞り込んでください。" : "Excel 出力に失敗しました。");
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement("a"); link.href = url; link.download = "environment_data.xlsx"; link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    status.textContent = "検索条件に一致するデータを Excel に出力しました。";
  } catch (error) { status.textContent = error.message; }
  finally { button.disabled = false; }
});
