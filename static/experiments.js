"use strict";

const experimentForm = document.querySelector("#new-experiment");
const sessionForm = document.querySelector("#new-session");
const experimentStatus = document.querySelector("#experiment-status");
const sessionLabels = new Map();
let managing = false;
let timers = [];
const serverNow = () => Date.now() + clockOffset;
let clockOffset = 0;

function refreshTimers() {
  for (const {readyAt, statusCell, command} of timers) {
    const remaining = Math.max(0, Math.ceil((readyAt - serverNow()) / 1000));
    statusCell.textContent = remaining ? `環境適応中（残り ${remaining} 秒）` : "受付中";
    command.hidden = remaining > 0;
  }
}
setInterval(refreshTimers, 1000);

function cells(values) {
  const row = document.createElement("tr");
  for (const value of values) {
    const cell = document.createElement("td");
    cell.textContent = show(value);
    row.append(cell);
  }
  return row;
}

async function api(url, body) {
  const options = body === undefined ? {} : {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)
  };
  const response = await fetch(url, options);
  const data = await response.json();
  if (!response.ok) {
    throw new Error(response.status === 401 ? "認証が必要です。ページを再読み込みしてください。" :
      data.message || "操作に失敗しました。");
  }
  return data;
}

async function refreshExperiments() {
  const {experiments, sessions, server_time} = await api("/api/experiments");
  clockOffset = Date.parse(server_time) - Date.now();
  timers = [];
  const conditions = document.querySelector("#existing-conditions");
  const names = new Set(sessions.map(item => item.condition_name).filter(Boolean));
  conditions.replaceChildren(...[...names].map(name => new Option(name, name)));
  const table = document.querySelector("#sessions");
  const experimentSelect = sessionForm.elements.experiment_id;
  const sessionSelect = form.elements.session_id;
  const oldExperiment = experimentSelect.value;
  const oldSession = sessionSelect.value;
  table.replaceChildren();
  experimentSelect.replaceChildren();
  sessionSelect.replaceChildren(new Option("すべて", ""));
  sessionLabels.clear();
  const sessionsByExperiment = new Map();
  for (const session of sessions) {
    if (!sessionsByExperiment.has(session.experiment_id)) sessionsByExperiment.set(session.experiment_id, []);
    sessionsByExperiment.get(session.experiment_id).push(session);
  }
  for (const experiment of experiments) {
    experimentSelect.add(new Option(experiment.name, experiment.id));
    const entries = sessionsByExperiment.get(experiment.id) || [];
    const total = entries.reduce((sum, item) => sum + item.completed, 0);
    const progress = `${total} / ${experiment.target} 件`;
    if (!entries.length) table.append(cells([experiment.name, progress, "セッションなし", null, null, null, null, null, null]));
    for (const item of entries) {
      const label = `${experiment.name} / ${item.participant_code ?? "—"} / ${item.condition_name ?? "—"} / ${formatTime(item.started_at)}`;
      sessionLabels.set(item.id, label);
      sessionSelect.add(new Option(label, item.id));
      const row = cells([experiment.name, progress, item.device_id, item.participant_code, item.condition_name,
        formatTime(item.started_at), item.canceled ? "取消済み" :
          (item.ended_at ? `終了 ${formatTime(item.ended_at)}` : "受付中"), item.completed]);
      const action = document.createElement("td");
      if (!item.ended_at) {
        for (const cancel of [false, true]) {
          const button = document.createElement("button");
          button.type = "button";
          button.textContent = cancel ? "取消" : "終了";
          button.addEventListener("click", () => {
            const question = cancel ? "このセッションを取り消し、記録を正式集計から除外しますか？" :
              "最後の記録が到着しましたか？ 終了後に届いた測定は要確認になります。";
            if (window.confirm(question)) {
              manage(async () => {
                await api(`/api/sessions/${item.id}/end`, {cancel});
                await load(0, active);
                return cancel ? "セッションを取り消しました。" : "セッションを終了しました。";
              });
            }
          });
          action.append(button);
        }
        const command = document.createElement("code");
        command.textContent = `SESSION ${item.id}`;
        command.hidden = true;
        action.append(command);
        timers.push({readyAt:Date.parse(item.started_at) + 1000 * item.adaptation_seconds,
          statusCell:row.children[6], command});
      }
      row.append(action);
      table.append(row);
    }
  }
  if (experiments.some(item => item.id === oldExperiment)) experimentSelect.value = oldExperiment;
  if (sessionLabels.has(oldSession)) sessionSelect.value = oldSession;
  if (!experiments.length) table.append(cells(["実験が登録されていません。"]));
  refreshTimers();
  render();
  document.dispatchEvent(new CustomEvent("research-experiments", {detail: experiments}));
}

async function manage(action) {
  if (managing) return;
  managing = true;
  const controls = [...document.querySelectorAll("#new-experiment button, #new-session button, #sessions button")];
  controls.forEach(button => button.disabled = true);
  try {
    const message = await action();
    experimentStatus.textContent = message;
    await refreshExperiments();
  } catch (error) {
    experimentStatus.textContent = error.message;
  } finally {
    managing = false;
    controls.forEach(button => button.disabled = false);
  }
}

experimentForm.addEventListener("submit", event => {
  event.preventDefault();
  manage(async () => {
    await api("/api/experiments", Object.fromEntries(new FormData(experimentForm)));
    experimentForm.reset();
    return "実験を作成しました。";
  });
});
sessionForm.addEventListener("submit", event => {
  event.preventDefault();
  manage(async () => {
    await api("/api/sessions", Object.fromEntries(new FormData(sessionForm)));
    return "セッションを開始しました。";
  });
});
document.querySelector("#refresh-experiments").addEventListener("click", () => {
  manage(async () => "進捗を更新しました。");
  load(offset, active);
});
form.elements.scope.addEventListener("change", () => {
  form.elements.session_id.disabled = form.elements.scope.value === "unassigned";
});

const analysisButton = document.querySelector("#analysis");
const analysisStatus = document.querySelector("#analysis-status");
const labels = {temperature:"温度", humidity:"湿度", light:"GL5549（ADC 生値）",
  comfort:"全体的快適度", thermal:"温冷感", brightness:"明るさ感",
  insufficient_pairs:"有効組数が3未満", constant_values:"値が一定", descriptive_only:"算出済み"};
analysisButton.addEventListener("click", async () => {
  analysisButton.disabled = true;
  const correlations = document.querySelector("#correlations"), groups = document.querySelector("#groups");
  correlations.replaceChildren();
  groups.replaceChildren();
  analysisStatus.textContent = "分析しています…";
  const decimal = value => value == null ? null : value.toFixed(3);
  try {
    const query = active.toString();
    const data = await api(`/api/analysis?${query}`);
    if (query !== active.toString()) {
      analysisStatus.textContent = "検索条件が変わりました。もう一度分析してください。";
      return;
    }
    for (const item of data.correlations) correlations.append(cells([
      labels[item.environment], labels[item.rating], item.n, decimal(item.rho), labels[item.status]
    ]));
    for (const item of data.grouped) groups.append(cells([
      labels[item.environment], labels[item.rating], item.score, item.n, decimal(item.mean), decimal(item.median)
    ]));
    analysisStatus.textContent = `分析対象：${data.analyzed_rows} 件。`;
  } catch (error) {
    analysisStatus.textContent = error.message;
  } finally {
    analysisButton.disabled = false;
  }
});
document.querySelector("#filters").addEventListener("submit", () => {
  document.querySelector("#correlations").replaceChildren();
  document.querySelector("#groups").replaceChildren();
  analysisStatus.textContent = "";
});
manage(async () => "");
load(0, active);
