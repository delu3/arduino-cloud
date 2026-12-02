"use strict";

const planForm = document.querySelector("#research-config");
const plannedForm = document.querySelector("#planned-session");
const planStatus = document.querySelector("#plan-status");
const overview = document.querySelector("#plan-overview");
const nextCondition = document.querySelector("#plan-next");
const freezeButton = document.querySelector("#freeze-plan");
const planFields = ["participants", "temperatures", "brightness", "repeats"];
const planStates = {pending:"未実施", active:"実施中", complete:"完了", invalid:"無効・再実施"};
let currentPlan, defaults, planRequest = 0, writingPlan = false, plannedExperiments = [];

function percentage(done, total) {
  return total ? (100 * done / total).toFixed(1) : "0";
}

function renderParticipant() {
  const participant = plannedForm.elements.participant.value;
  const rows = (currentPlan?.slots || []).filter(row => row.participant_code === participant);
  const upcoming = currentPlan?.progress.participants[participant]?.next_slot;
  const started = rows.some(row => row.status === "active");
  plannedForm.querySelector("button").disabled = !upcoming || writingPlan;
  nextCondition.textContent = upcoming
    ? `次の条件は ${upcoming.temperature} ℃、明るさ ${upcoming.brightness}、反復 ${upcoming.repeat} です。`
    : started ? "実施中のセッションを終了してから次の条件へ進んでください。" :
      rows.length ? "この被試者の全枠が完了しました。" : "";
  document.querySelector("#plan-matrix").replaceChildren(...rows.map(row =>
    cells([row.ordinal, row.temperature, row.brightness, row.repeat, planStates[row.status]])));
  const grid = document.querySelector("#plan-condition-grid");
  grid.replaceChildren();
  if (!rows.length) return;
  const {brightness, temperatures, repeats} = currentPlan.plan.config;
  const keys = brightness.flatMap(light => Array.from({length: repeats}, (_, index) => [light, index + 1]));
  const header = document.createElement("tr");
  for (const text of ["温度（℃）", ...keys.map(([light, repeat]) => `${light}・${repeat}`)]) {
    const cell = document.createElement("th");
    cell.scope = "col";
    cell.textContent = text;
    header.append(cell);
  }
  grid.append(header);
  for (const temperature of temperatures) {
    const statuses = keys.map(([light, repeat]) => {
      const match = rows.find(row => row.temperature === temperature && row.brightness === light && row.repeat === repeat);
      return match ? planStates[match.status] : "枠なし";
    });
    grid.append(cells([temperature, ...statuses]));
  }
}

function renderPlan() {
  const frozen = Boolean(currentPlan?.plan.frozen_at);
  const config = currentPlan?.plan.config || defaults;
  for (const name of planFields) {
    const input = planForm.elements[name];
    if (config) input.value = Array.isArray(config[name]) ? config[name].join(", ") : config[name];
    input.disabled = frozen || !planForm.elements.experiment.value;
  }
  planForm.querySelector('button[type="submit"], button:not([type])').disabled =
    frozen || !planForm.elements.experiment.value || writingPlan;
  freezeButton.disabled = frozen || !currentPlan || writingPlan;
  const select = plannedForm.elements.participant;
  const prior = select.value;
  select.replaceChildren();
  if (frozen) {
    for (const id of config.participants) select.add(new Option(id, id));
    if (config.participants.includes(prior)) select.value = prior;
  }
  const progress = currentPlan?.progress;
  overview.textContent = frozen
    ? `確定版 ${currentPlan.plan.version} · 完了 ${progress.completed} / ${progress.total} 枠（${percentage(progress.completed, progress.total)}%）`
    : currentPlan ? `下書き版 ${currentPlan.plan.version}` : "";
  document.querySelector("#plan-participants").replaceChildren(...Object.entries(progress?.participants || {}).map(([id, p]) =>
    cells([id, `${p.completed} / ${p.total}（${percentage(p.completed, p.total)}%）`, p.total - p.completed])));
  renderParticipant();
}

async function loadPlan() {
  const experiment = planForm.elements.experiment.value;
  const requestId = ++planRequest;
  currentPlan = null;
  planStatus.textContent = "";
  try {
    if (!experiment) return;
    if (!plannedExperiments.some(item => item.experiment_id === experiment)) return;
    const value = await api(`/api/research-plans/${experiment}`);
    if (requestId === planRequest) currentPlan = value;
  } catch (error) {
    if (requestId === planRequest) planStatus.textContent = error.message;
  } finally {
    if (requestId === planRequest) renderPlan();
  }
}

async function refreshPlans(experiments) {
  try {
    const listing = await api("/api/research-plans");
    defaults = listing.defaults;
    plannedExperiments = listing.plans;
    if (experiments) {
      const select = planForm.elements.experiment;
      const prior = select.value;
      select.replaceChildren(new Option("実験を選択", ""));
      for (const item of experiments) select.add(new Option(item.name, item.id));
      if (experiments.some(item => item.id === prior)) select.value = prior;
    }
    await loadPlan();
  } catch (error) {
    planStatus.textContent = error.message;
  }
}

async function writePlan(action, data, message, refreshSessions = false) {
  if (writingPlan || !planForm.elements.experiment.value) return;
  writingPlan = true;
  planForm.elements.experiment.disabled = true;
  const experiment = planForm.elements.experiment.value;
  try {
    await api(`/api/research-plans/${experiment}${action}`, data);
    await refreshPlans();
    if (refreshSessions || action === "/freeze") {
      await refreshExperiments();
      if (refreshSessions) document.querySelector("#experiment-title").scrollIntoView({behavior:"smooth"});
    }
    planStatus.textContent = message;
  } catch (error) {
    planStatus.textContent = error.message;
  } finally {
    writingPlan = false;
    planForm.elements.experiment.disabled = false;
    renderPlan();
  }
}

function csv(input) {
  return input.value.split(/[,、]/).map(value => value.trim());
}

planForm.addEventListener("submit", event => {
  event.preventDefault();
  const f = planForm.elements;
  const temperatures = csv(f.temperatures);
  if (temperatures.some(value => !value || !Number.isFinite(Number(value)))) {
    planStatus.textContent = "温度は数値で入力してください。";
    return;
  }
  writePlan("", {version:currentPlan?.plan.version || 0, participants:csv(f.participants),
    temperatures:temperatures.map(Number), brightness:csv(f.brightness), repeats:Number(f.repeats.value)},
  "下書きを保存しました。");
});
freezeButton.addEventListener("click", () => {
  if (currentPlan && window.confirm("保存済みの下書きで実施順を確定しますか？ 確定後は編集できません。")) {
    writePlan("/freeze", {version:currentPlan.plan.version}, "計画と実施順を確定しました。");
  }
});
plannedForm.addEventListener("submit", event => {
  event.preventDefault();
  const f = plannedForm.elements;
  const slot = currentPlan?.progress.participants[f.participant.value]?.next_slot;
  if (!slot || !window.confirm(nextCondition.textContent + " この枠を開始しますか？")) return;
  writePlan("/start", {slot_id:slot.id, device_id:f.device.value,
    adaptation_seconds:Number(f.adaptation.value)}, "実験枠を開始しました。", true);
});
planForm.elements.experiment.addEventListener("change", loadPlan);
plannedForm.elements.participant.addEventListener("change", renderParticipant);
document.querySelector("#refresh-plan").addEventListener("click", () => refreshPlans());
document.addEventListener("research-experiments", event => {
  if (!writingPlan) refreshPlans(event.detail);
});
renderPlan();
