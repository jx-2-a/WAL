const randomDrafts = new Map();
const latestRandomResults = new Map();
const manualRounds = new Map();
const manualCounts = new Map();
const drawPercent = new Intl.NumberFormat('zh-CN', {style: 'percent', maximumSignificantDigits: 4});
const localDrawKeys = new WeakMap();
let nextLocalDrawKey = 0;

let nextOptionKey = 0;
let randomDrawing = false;

function blankRandomOption() {
 // Stable keys keep list selection independent from position and input edits.
 return {id: nextOptionKey++, label: '', weight: '1'};
}

function randomDraft(project) {
 // Start with two equally weighted options and keep each project's draft separate.
 if (!randomDrafts.has(project.id)) {
  randomDrafts.set(project.id, [blankRandomOption(), blankRandomOption()]);
 }
 return randomDrafts.get(project.id);
}

function randomOptionInput(option, position, name) {
 // Keep the same editable inputs in both list modes.
 const input = document.createElement('input');
 const isWeight = name === 'weight';
 input.className = 'list-inline-field';
 input.required = true;
 input.setAttribute('aria-label', '选项 ' + position + ' 的' + (isWeight ? '权重' : '内容'));
 if (isWeight) {
  input.type = 'number';
  input.min = '0';
  input.step = 'any';
 } else {
  input.placeholder = '选项 ' + position;
  input.maxLength = 2000;
 }
 input.value = option[name];
 input.oninput = () => { option[name] = input.value; };
 return input;
}

function addRandomOption() {
 // Append a candidate to the active project draft.
 const project = currentProject();
 if (!project) return;
 const options = randomDraft(project);
 if (options.length >= 100) return;
 options.push(blankRandomOption());
 randomOptionList.setItems(options);
 el('randomOptions').querySelector('tbody tr:last-child .list-inline-field')?.focus();
}

const randomOptionList = new WorkspaceList(el('randomOptions'), {
 label: '候选条目',
 title: '候选条目',
 key: option => option.id,
 minimumRows: 2,
 columns: [
  {label: '内容', render: (option, position) => randomOptionInput(option, position, 'label')},
  {label: '权重', width: '112px', render: (option, position) => randomOptionInput(option, position, 'weight')}
 ],
 actions: [
  {
   label: '新增选项', icon: 'add', run: addRandomOption,
   disabled: () => Boolean(currentProject() && randomDraft(currentProject()).length >= 100)
  },
  {label: '抽取记录', icon: 'history', run: () => openRandomPage(true)}
 ],
 onDelete: options => {
  const project = currentProject();
  if (!project) return [];
  const selected = new Set(options.map(option => option.id));
  randomDrafts.set(project.id, randomDraft(project).filter(option => !selected.has(option.id)));
  return [...selected];
 }
});

function drawLocally(set, count, runId) {
 // Sample without replacement, scaling the remaining weights at each step.
 const raw = set.options.map(option => option.weight);
 const largest = Math.max(...raw);
 const scaled = raw.map(weight => weight / largest);
 const total = scaled.reduce((sum, weight) => sum + weight, 0);
 const remaining = raw.flatMap((weight, index) => weight > 0 ? [index] : []);
 const winners = [];
 const drawProbabilities = [];
 for (let step = 0; step < count; step++) {
  const maximum = Math.max(...remaining.map(index => raw[index]));
  const weights = remaining.map(index => raw[index] / maximum);
  const sum = weights.reduce((amount, weight) => amount + weight, 0);
  const [high, low] = crypto.getRandomValues(new Uint32Array(2));
  const target = ((high >>> 5) * 67108864 + (low >>> 6)) / 9007199254740992 * sum;
  let cumulative = 0;
  let picked = weights.findIndex(weight => {
   cumulative += weight;
   return target < cumulative;
  });
  if (picked < 0) picked = weights.findLastIndex(weight => weight > 0);
  drawProbabilities.push(weights[picked] / sum);
  winners.push(remaining.splice(picked, 1)[0]);
 }
 return {
  runId, time: new Date().toISOString(), trigger: 'human', set,
  winner: winners[0], winners, probabilities: scaled.map(weight => weight / total), drawProbabilities
 };
}

function selectedDrawOptions(record) {
 // Keep rendering draws saved before multi-option support.
 return (record.winners ?? [record.winner]).map((index, order) => ({
  id: index, label: record.set.options[index].label, weight: record.set.options[index].weight,
  probability: record.drawProbabilities?.[order] ?? record.probabilities[index]
 }));
}

const randomResultList = new WorkspaceList(el('randomResultList'), {
 label: '随机结果',
 title: '随机结果',
 note: el('randomStatus'),
 showEmptyHeader: true,
 pageSize: 15,
 key: item => item.id,
 columns: [
  {label: '抽中选项', value: item => item.label},
  {label: '权重', width: '90px', value: item => item.weight},
  {label: '抽中时概率', width: '128px', value: item => drawPercent.format(item.probability)}
 ],
 actions: [
  {id: 'randomDrawSettings', label: '抽取设置', icon: 'settings', run: openDrawSettings},
  {id: 'drawRandom', label: '随机抽取', icon: 'dice', run: () => el('randomDrawForm').requestSubmit(), disabled: () => randomDrawing},
  {id: 'copyRandomResult', label: '复制结果', icon: 'copy', run: copyLatestDraw, disabled: () => !latestRandomResults.has(currentProject()?.id)}
 ]
});

function renderLatestDraw(project) {
 // A redraw replaces the displayed table as a single batch.
 const record = latestRandomResults.get(project.id);
 randomResultList.setItems(record ? selectedDrawOptions(record) : [], true);
 updateDrawSettingsTitle(project);
}

async function copyWorkspaceText(text, status, success = '已复制：' + text, failure = '无法复制，请选中结果文字后手动复制。') {
 // Copy plain text, with a browser fallback for file access.
 try {
  if (!navigator.clipboard) throw new Error('Clipboard unavailable');
  await navigator.clipboard.writeText(text);
 } catch {
  const field = document.createElement('textarea');
  field.className = 'draw-copy-buffer';
  field.value = text;
  field.readOnly = true;
  document.body.append(field);
  const previous = document.activeElement;
  field.select();
  try {
   if (!document.execCommand('copy')) throw new Error('Copy failed');
  } catch {
   status.textContent = failure;
   return;
  } finally {
   field.remove();
   previous?.focus();
  }
 }
 status.textContent = success;
}

const drawTriggers = {human: '人工触发', ai: 'AI 触发'};

function drawWinner(item) {
 // The recorded index points to the winning option in the original candidate list.
 const options = selectedDrawOptions(item.record);
 const names = options.slice(0, 3).map(option => option.label).join('、');
 return options.length > 3 ? names + ' 等 ' + options.length + ' 项' : names;
}

function drawTime(item) {
 // Sort using the original timestamp instead of the formatted date.
 return Date.parse(item.record.time);
}

function drawHistoryDetails({record}) {
 // Include the original option weights and effective probabilities.
 const wrapper = document.createElement('div');
 wrapper.className = 'draw-detail-table-wrap';
 if (record.id) wrapper.dataset.drawId = record.id;
 const table = document.createElement('table');
 table.className = 'draw-detail-table';
 const headings = table.createTHead().insertRow();
 for (const label of ['序号', '选项', '权重', record.winners?.length > 1 ? '首抽概率' : '概率']) {
  const heading = document.createElement('th');
  heading.scope = 'col';
  heading.textContent = label;
  headings.append(heading);
 }
 const body = table.createTBody();
 for (const [index, option] of record.set.options.entries()) {
  const row = body.insertRow();
  for (const value of [index + 1, option.label, option.weight, drawPercent.format(record.probabilities[index])]) {
   row.insertCell().textContent = value;
  }
 }
 const selected = table.createTFoot().insertRow().insertCell();
 selected.colSpan = 4;
 const label = document.createElement('span');
 label.textContent = '选中结果';
 const result = document.createElement('strong');
 result.textContent = selectedDrawOptions(record).map(option => option.label).join('、');
 selected.append(label, result);
 wrapper.append(table);
 return wrapper;
}

async function deleteHistoryItems(items) {
 // Apply changes to each backing store and return only successful deletions.
 const project = currentProject();
 if (!project) return [];
 const removed = [];
 try {
  const remote = items.filter(item => !item.local);
  if (remote.length) {
   const route = 'projects/' + encodeURIComponent(project.id) + '/remove-draws';
   await creativeRequest(route, {ids: remote.map(item => item.record.id)});
   removed.push(...remote);
  }
  const local = items.filter(item => item.local);
  if (local.length) {
   const current = state.projects.find(item => item.id === project.id);
   if (!current) return removed.map(item => item.key);
   const targets = new Set(local.map(item => item.record));
   const randomDraws = (current.randomDraws ?? []).filter(record => !targets.has(record));
   const projects = state.projects.map(item => item === current ? {...item, randomDraws} : item);
   localStorage.setItem(storageKey, JSON.stringify({...state, projects}));
   current.randomDraws = randomDraws;
   removed.push(...local);
  }
  if (currentProject()?.id === project.id) el('randomHistoryStatus').textContent = '已删除 ' + removed.length + ' 条记录。';
 } catch (error) {
  if (currentProject()?.id === project.id) el('randomHistoryStatus').textContent =
   (removed.length ? '已删除 ' + removed.length + ' 条。' : '') + (error.message || '无法删除记录。');
 }
 return removed.map(item => item.key);
}

let randomDetailAnchor;

function openRandomDetail(title, content, anchor) {
 // Keep the existing history view intact while showing the full record.
 randomDetailAnchor = anchor;
 el('randomDetailTitle').textContent = title;
 el('randomDetailContent').replaceChildren(content);
 el('randomHistoryPage').hidden = true;
 el('randomDetailPage').hidden = false;
 el('pageLocation').textContent = '随机工具 / 抽取详情';
 el('backToRandomHistory').focus();
}

el('backToRandomHistory').onclick = () => {
 el('randomDetailPage').hidden = true;
 el('randomHistoryPage').hidden = false;
 el('pageLocation').textContent = '随机工具 / 抽取记录';
 randomDetailAnchor?.focus();
};

const drawHistoryList = new WorkspaceList(el('randomHistoryList'), {
 label: '抽取记录',
 pageSize: 15,
 emptyText: '暂无抽取记录。',
 key: item => item.key,
 columns: [
  {label: '抽取结果', value: drawWinner, details: true},
  {label: '触发来源', width: 'clamp(6rem, 14vw, 9rem)', value: item => drawTriggers[item.record.trigger] ?? '来源未标注'},
  {label: '时间', width: 'clamp(8rem, 19vw, 13rem)', value: item => new Date(item.record.time).toLocaleString()}
 ],
 details: {
  title: item => item.record.trigger === 'human' || item.record.set.title === '手动抽取' ? '抽取详情' : item.record.set.title,
  content: drawHistoryDetails,
  mode: item => item.record.set.options.length > 6 ||
   item.record.set.options.reduce((length, option) => length + option.label.length, 0) > 240 ? 'page' : 'dialog',
  openPage: openRandomDetail
 },
 rowActions: [{label: '复制结果', run: item => copyWorkspaceText(selectedDrawOptions(item.record).map(option => option.label).join('\n'), el('randomHistoryStatus'))}],
 filters: [
  {label: '全部来源'},
  {label: '人工触发', match: item => item.record.trigger === 'human'},
  {label: 'AI 触发', match: item => item.record.trigger === 'ai'},
  {label: '来源未标注', match: item => !drawTriggers[item.record.trigger]}
 ],
 sorts: [
  {label: '最新在前', compare: (first, second) => drawTime(second) - drawTime(first)},
  {label: '最早在前', compare: (first, second) => drawTime(first) - drawTime(second)}
 ],
 onDelete: deleteHistoryItems
});

function openRandomPage(history) {
 // Both pages share the side navigation selection.
 const project = requireProject();
 if (!project) return;
 showPage(false);
 el('workspace').style.display = 'none';
 el('workspaceNav').classList.remove('active');
 el('randomNav').classList.add('active');
 el('randomPage').hidden = history;
 el('randomHistoryPage').hidden = !history;
 el('pageLocation').textContent = history ? '随机工具 / 抽取记录' : '随机工具';
 if (history) {
  return loadRandomHistory(project);
 } else {
  el('randomStatus').textContent = '';
  randomOptionList.setItems(randomDraft(project), true);
  renderLatestDraw(project);
 }
}

function localDrawHistory(project) {
 // Old browser records have no ID, so preserve identity while refreshing this page.
 return (project.randomDraws ?? []).map(record => {
  if (!localDrawKeys.has(record)) localDrawKeys.set(record, 'local-' + nextLocalDrawKey++);
  return {record, local: true, key: localDrawKeys.get(record)};
 });
}

async function loadRandomHistory(project) {
 // Read API records together with older browser-only draws.
 const status = el('randomHistoryStatus');
 drawHistoryList.setItems(localDrawHistory(project), true);
 const scope = drawHistoryList.scope;
 status.textContent = location.protocol === 'file:' ? '' : '正在读取抽取记录…';
 if (location.protocol === 'file:') return;
 try {
  const route = 'projects/' + encodeURIComponent(project.id);
  await syncCreativeProject(project).catch(error => { if (error.status !== 409) throw error; });
  const data = await creativeRequest(route + '/random-draws');
  if (drawHistoryList.scope !== scope || currentProject()?.id !== project.id || el('randomHistoryPage').hidden) return;
  drawHistoryList.setItems([...localDrawHistory(currentProject()), ...data.records.map(record => ({record, local: false, key: record.id}))]);
  status.textContent = '';
 } catch (error) {
  if (drawHistoryList.scope === scope && currentProject()?.id === project.id && !el('randomHistoryPage').hidden) status.textContent = error.message;
 }
}

async function openRandomRecord(id, fallback, anchor) {
 // Load the normal history list first so that returning shows its actual records.
 const projectId = currentProject()?.id;
 const loading = openRandomPage(true);
 const scope = drawHistoryList.scope;
 await loading;
 if (currentProject()?.id !== projectId || drawHistoryList.scope !== scope || el('randomHistoryPage').hidden) return;
 const item = id ? drawHistoryList.items.find(entry => entry.record.id === id) : null;
 const record = item?.record ?? fallback;
 if (record) openRandomDetail(record.set.title, drawHistoryDetails({record}), anchor?.getClientRects().length ? anchor : el('backToRandom'));
}

el('randomNav').onclick = () => openRandomPage(false);
el('backToRandom').onclick = () => openRandomPage(false);
function copyLatestDraw() {
 const record = latestRandomResults.get(currentProject()?.id);
 if (record) copyWorkspaceText(selectedDrawOptions(record).map(option => option.label).join('\n'), el('randomStatus'));
}
function updateDrawSettingsTitle(project) {
 // Keep the configured quantity discoverable without an inline field.
 const count = manualCounts.get(project.id) ?? 1;
 const settings = el('randomDrawSettings');
 settings.title = '抽取设置 · 当前 ' + count + ' 项';
 settings.setAttribute('aria-haspopup', 'dialog');
}

function openDrawSettings() {
 const project = currentProject();
 if (!project) return;
 const form = document.createElement('form');
 form.className = 'draw-settings-form';
 const label = document.createElement('label');
 label.htmlFor = 'randomDrawCount';
 label.textContent = '抽取数量：';
 const input = document.createElement('input');
 input.id = 'randomDrawCount';
 input.type = 'number';
 input.min = '1';
 input.max = '100';
 input.required = true;
 input.value = manualCounts.get(project.id) ?? 1;
 form.append(label, input);
 const dialog = randomOptionList.openDialog('抽取设置', form, el('randomDrawSettings'));
 dialog.classList.add('draw-settings-dialog');
 form.onsubmit = event => {
  event.preventDefault();
  dialog.close();
 };
 dialog.addEventListener('close', () => {
  // Only valid quantities replace the previous setting.
  if (input.validity.valid) {
   manualCounts.set(project.id, input.valueAsNumber);
   if (currentProject()?.id === project.id) {
    updateDrawSettingsTitle(project);
    el('randomStatus').textContent = '';
   }
  } else if (currentProject()?.id === project.id) {
   el('randomStatus').textContent = '抽取数量须为 1–100 的整数，已保留上次设置。';
  }
 }, {once: true});
 input.focus();
 input.select();
}
el('randomDrawForm').onsubmit = async event => {
 event.preventDefault();
 const project = currentProject();
 if (!project || randomDrawing) return;
 const status = el('randomStatus');
 const options = randomDraft(project).map(option => ({label: option.label.trim(), weight: Number(option.weight)}));
 if (options.some(option => !option.label || !Number.isFinite(option.weight) || option.weight < 0) ||
     !options.some(option => option.weight > 0)) {
  status.textContent = '请填写所有选项内容，并至少为一项设置大于 0 的权重。';
  return;
 }
 const count = manualCounts.get(project.id) ?? 1;
 const available = options.filter(option => option.weight > 0).length;
 if (!Number.isInteger(count) || count < 1 || count > available) {
  status.textContent = '抽取数量不能超过 ' + available + ' 个正权重选项。';
  return;
 }
 const set = {title: '抽取结果', category: '随机工具', options};
 const fingerprint = JSON.stringify({options, count});
 const previous = manualRounds.get(project.id);
 const runId = previous?.fingerprint === fingerprint ? previous.runId : crypto.randomUUID();
 manualRounds.set(project.id, {fingerprint, runId});
 randomDrawing = true;
 if (el('drawRandom')) el('drawRandom').disabled = true;
 try {
  let record;
  if (location.protocol === 'file:') {
   record = drawLocally(set, count, runId);
   const randomDraws = [...(project.randomDraws ?? []).filter(item => item.runId !== runId), record];
   const projects = state.projects.map(item => item === project ? {...item, randomDraws} : item);
   localStorage.setItem(storageKey, JSON.stringify({...state, projects}));
   project.randomDraws = randomDraws;
  } else {
   await syncCreativeProject(project).catch(error => { if (error.status !== 409) throw error; });
   if (!state.projects.some(item => item.id === project.id)) return;
   record = await creativeRequest('projects/' + encodeURIComponent(project.id) + '/manual-draws', {...set, count, runId});
  }
  latestRandomResults.set(project.id, record);
  if (currentProject()?.id !== project.id) return;
  status.textContent = '';
  renderLatestDraw(project);
  if (!el('randomHistoryPage').hidden) loadRandomHistory(project);
 } catch (error) {
  if (currentProject()?.id === project.id) status.textContent = error.message;
 } finally {
  randomDrawing = false;
  if (el('drawRandom')) el('drawRandom').disabled = false;
 }
};
