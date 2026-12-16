const revision = Number(document.body.dataset.rev);
const message = document.querySelector('#message');
let busy = false;
async function submitGroup(action, payload) {
  if (busy) return;
  busy = true;
  try {
    const res = await fetch('/group/' + action, {
      method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({...payload, revision})
    });
    if (res.ok) {
      window.onbeforeunload = null;
      location.reload();
      return;
    }
    message.textContent = (await res.json()).message || '保存できませんでした。';
  } catch {
    message.textContent = '通信エラー。再読み込みして保存状態を確認してください。';
  }
  busy = false;
  message.scrollIntoView();
}
const arm = document.querySelector('[data-arm]');
if (arm) arm.onclick = () => submitGroup('arm', {slot:arm.dataset.arm, device_id:document.querySelector('#device').value});
const cancel = document.querySelector('[data-cancel]');
if (cancel) cancel.onclick = () => {
  if (confirm('未送信の測定は受け付けられなくなります。受付を取り消しますか？'))
    submitGroup('cancel', {slot:cancel.dataset.cancel, round_id:cancel.dataset.id});
};
document.querySelectorAll('[data-slot]').forEach(cell => {
  cell.oninput = () => {
    cell.classList.add('edited');
    window.onbeforeunload = e => {e.preventDefault(); e.returnValue = true;};
    const absent = cell.querySelector('[type=checkbox]').checked;
    cell.querySelectorAll('[type=text]').forEach(input => input.disabled = absent);
  };
});
const save = document.querySelector('#save');
if (save) save.onclick = () => {
  const rows = [];
  for (const cell of document.querySelectorAll('.edited')) {
    const {slot, event, pid} = cell.dataset;
    const values = [];
    for (const input of cell.querySelectorAll('[type=text]')) {
      if (!input.reportValidity()) return;
      values.push(input.value ? Number(input.value) : null);
    }
    rows.push([slot,event,pid,cell.querySelector(':checked') ? '欠席' : values]);
  }
  if (!rows.length) {message.textContent = '変更された評価はありません。'; return;}
  if (confirm(rows.length + ' 件の変更を保存します。欠席にした欄の評価値は消去されます。'))
    submitGroup('scores', {rows});
};
