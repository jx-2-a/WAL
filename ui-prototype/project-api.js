let reviewedProject = null;
let workingAgentProject = null;
let remoteAgentProject = null;
let agentServerRun = null;
let apiBusy = false;
let pendingAgentRefresh = false;

async function creativeRequest(path, body) {
 // Obtain the token for the current local server process.
 const session = await fetch('/api/session', {cache: 'no-store'});
 if (!session.ok) throw new Error('创作 API 未连接。');
 const {token} = await session.json();
 const request = {headers: {'X-WAL-Session': token}};
 if (body) {
  request.method = 'POST';
  request.headers['Content-Type'] = 'application/json';
  request.body = JSON.stringify(body);
 }
 const response = await fetch('/api/v1/' + path, request);
 const data = await response.json();
 if (!response.ok) {
  const error = new Error(data.error);
  error.status = response.status;
  throw error;
 }
 return data;
}

function creativeResources(projectId, data = novelData[projectId]) {
 // Export only stable IDs and the fields supported by the page and API.
 return Object.fromEntries(Object.entries(creationSchemas).map(([kind, schema]) => [
  kind,
  (data?.[kind] ?? []).map(item => {
   const fields = schema.fields.filter(([key]) => typeof item[key] === 'string');
   const entry = {id: item.id, ...Object.fromEntries(fields.map(([key]) => [key, item[key]]))};
   if (kind === 'prose' && typeof entry.content === 'string') {
    entry.content = normalizeChapterBreaks(entry.content);
    if (typeof item.lastSectionMarker === 'string') entry.lastSectionMarker = item.lastSectionMarker;
    if (typeof item.chapterSummary === 'string') entry.chapterSummary = item.chapterSummary;
    if (typeof item.continuity === 'string') entry.continuity = item.continuity;
   }
  if (kind === 'synopsis' && item.details && typeof item.details === 'object' && !Array.isArray(item.details)) {
    entry.details = Object.fromEntries(Object.entries(item.details).sort(([first], [second]) => first.localeCompare(second)));
   }
   return entry;
  })
 ]));
}

async function withCreativeProject(action) {
 // Keep asynchronous results bound to the project that initiated the action.
 const project = currentProject();
 if (!project || apiBusy) {
  if (!project) el('apiFeedback').textContent = '请先打开一个项目。';
  return;
 }
 if (location.protocol === 'file:') {
  el('apiFeedback').textContent = '请通过本地工作台地址使用创作 API。';
  return;
 }
 apiBusy = true;
 workingAgentProject = project.id;
 updateAgentStatus();
 try {
  return await action(project, 'projects/' + encodeURIComponent(project.id));
 } catch (error) {
  if (currentProject()?.id === project.id) el('apiFeedback').textContent = error.message || '创作 API 请求失败。';
 } finally {
  apiBusy = false;
  workingAgentProject = null;
  updateAgentStatus();
  if (pendingAgentRefresh) {
   pendingAgentRefresh = false;
   queueAgentRefresh();
  }
 }
}

const syncedProjectBodies = new Map();
const projectSyncRequests = new Map();
let syncTimer;
let synchronizingProjects = false;
let resyncRequested = false;

function projectWritingRules(project) {
 // Send saved work design through the existing project rules channel.
 const rules = project.agentRules ?? '';
 const design = project.workDesign;
 if (!design) return rules;
 const sections = Math.ceil(design.chapterWords / design.sectionWords);
 return [rules, `作品设计：语言风格 ${design.style || '沿用既有叙事'}。每章约 ${design.chapterWords} 字，单次约 ${design.sectionWords} 字，计划分 ${sections} 节。`].join('\n');
}

const liveReviewRevisions = new Map();

async function syncLiveChapterReview(project, review) {
 // Merge server-approved rows only when the browser still has the checked version.
 if (!review || liveReviewRevisions.get(project.id) === review.revision) return true;
 const raw = localStorage.getItem(novelKey);
 const stored = JSON.parse(raw) ?? {};
 let data = stored[project.id];
 if (!Array.isArray(data?.prose)) return false;
 const rows = new Map(data.prose.map(row => [row.id, row]));
 const replacements = new Map();
 for (const [id, change] of Object.entries(review.chapters ?? {})) {
  const row = rows.get(id);
  if (!row) return false;
  if (row.content === change.after.content) continue;
  const bytes = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(row.content ?? ''));
  const digest = [...new Uint8Array(bytes)].map(byte => byte.toString(16).padStart(2, '0')).join('');
  if (row.content !== change.before.content && !change.acceptedContent?.includes(digest)) return false;
  replacements.set(id, {...row, content: change.after.content, chapterSummary: undefined, continuity: undefined,
   completion: row.completion === 'self_reviewed' ? 'draft' : row.completion});
 }
 if (replacements.size) {
  data = {...data, prose: data.prose.map(row => replacements.get(row.id) ?? row)};
 }
 const changes = review.changes ?? [];
 const same = (left, right) => {
  const sorted = row => row && Object.entries(row).sort(([a], [b]) => a.localeCompare(b));
  return JSON.stringify(sorted(left)) === JSON.stringify(sorted(right));
 };
 for (const [index, {kind, before, after}] of changes.entries()) {
  const current = creativeResources(project.id, data)[kind].find(row => row.id === after.id) ?? null;
  if (same(current, after)) continue;
  if (changes.slice(index + 1).some(entry => entry.kind === kind && entry.after.id === after.id
   && same(current, entry.after))) continue;
  if (!same(current, before)) return false;
  const items = data[kind] ?? [];
  data = {...data, [kind]: before ? items.map(row => {
   if (row.id !== after.id) return row;
   const next = {...row, ...after};
   for (const key of Object.keys(before)) if (!(key in after)) delete next[key];
   return next;
  }) : [...items, after]};
 }
 if (localStorage.getItem(novelKey) !== raw) return false;
 if (data !== stored[project.id]) {
  const next = {...stored, [project.id]: data};
  localStorage.setItem(novelKey, JSON.stringify(next));
  novelData = next;
  if (currentProject()?.id === project.id && document.activeElement?.className !== 'chapter-content') render();
 }
 liveReviewRevisions.set(project.id, review.revision);
 return true;
}

function projectSyncBody(project) {
 // The project's human-authored source is synchronized to the local API only.
 return {
  name: project.name,
  liveReviewRevision: liveReviewRevisions.get(project.id),
  projectStatus: project.finished ? 'finished' : project.locked ? 'locked' : 'active',
  nightlyPublish: Array.isArray(project.tasks) ? hasEnabledFanqieTask(project.tasks) : project.serverNightlyPublish === true,
  projectTasks: project.tasks,
  storySource: project.storySource?.text ?? '',
  agentRules: projectWritingRules(project),
  referenceData: {
   characterRecords: structuredClone(novelData[project.id]?.characterRecords ?? {}),
   draft: project.draft ?? '',
   randomDraws: structuredClone(project.randomDraws ?? [])
  },
  resources: creativeResources(project.id)
 };
}

function restoreWorkDesign(project, rules) {
 // 将工作台写入规则末尾的作品设计还原到表单，不覆盖本地风格。
 if (project.workDesign?.style?.trim()) return;
 const match = /(?:^|\n)作品设计：语言风格 ([\s\S]*?)。每章约 (\d+) 字，单次约 (\d+) 字，计划分 (\d+) 节。$/.exec(rules);
 if (!match) return;
 const [, style, chapter, section, count] = match;
 if (+chapter < 1500 || +chapter > 12000 || +section < 1500 || +section > 2000 ||
     Math.ceil(+chapter / +section) !== +count || style.length > 3000) return;
 const prior = project.agentRules ?? '';
 const base = rules.slice(0, match.index);
 const design = {
  style: style === '沿用既有叙事' ? '' : style,
  chapterWords: project.workDesign?.chapterWords ?? +chapter,
  sectionWords: project.workDesign?.sectionWords ?? +section
 };
 const updated = {...project, agentRules: prior === rules ? base : prior, workDesign: design};
 const projects = state.projects.map(item => item === project ? updated : item);
 if (state.projects.includes(project)) localStorage.setItem(storageKey, JSON.stringify({...state, projects}));
 Object.assign(project, updated);
 if (currentProject()?.id === project.id && !el('projectRulesPage').hidden) {
  const form = el('projectRulesForm').elements;
  if (form.rules.value === prior) form.rules.value = updated.agentRules;
  if (!form.style.value) form.style.value = design.style;
  updateChapterSectionEstimate();
 }
}

function syncCreativeProject(project) {
 // Serialize snapshots of the same project so an older request cannot arrive last.
 if (readerOnly) return Promise.resolve();
 const previous = projectSyncRequests.get(project.id) ?? Promise.resolve();
 const syncing = previous.catch(() => {}).then(async () => {
  let current = state.projects.find(item => item.id === project.id);
  if (!current) return;
  if (!syncedProjectBodies.has(current.id) && !current.workDesign?.style?.trim()) {
   try {
    const snapshot = await creativeRequest('projects/' + encodeURIComponent(current.id));
    current = state.projects.find(item => item.id === project.id);
    if (!current) return;
    restoreWorkDesign(current, snapshot.agentRules ?? '');
   } catch (error) {
    if (error.status !== 404) throw error;
   }
  }
  const body = projectSyncBody(current);
  const fingerprint = JSON.stringify(body);
  if (syncedProjectBodies.get(project.id) === fingerprint) return;
  await creativeRequest('projects/' + encodeURIComponent(project.id) + '/publish', body);
  syncedProjectBodies.set(project.id, fingerprint);
 });
 projectSyncRequests.set(project.id, syncing);
 const clear = () => {
  if (projectSyncRequests.get(project.id) === syncing) projectSyncRequests.delete(project.id);
 };
 syncing.then(clear, clear);
 return syncing;
}

async function syncCreativeWorkspace() {
 // Local writes and pending removals are retried when the workspace is active.
 if (synchronizingProjects) {
  resyncRequested = true;
  return;
 }
 synchronizingProjects = true;
 const status = el('apiSyncStatus');
 let failures = 0;
 let conflicts = 0;
 try {
  if (readerOnly) {
   try {
    await refreshReaderProjects();
    status.hidden = true;
   } catch (error) {
    status.hidden = false;
    status.textContent = '读取项目失败：' + error.message;
   }
   return;
  }
  const removed = [...(state.removedApiProjects ?? [])];
  for (const id of removed) {
   try {
    await projectSyncRequests.get(id)?.catch(() => {});
    await creativeRequest('projects/' + encodeURIComponent(id) + '/remove', {});
    const remaining = (state.removedApiProjects ?? []).filter(item => item !== id);
    localStorage.setItem(storageKey, JSON.stringify({...state, removedApiProjects: remaining}));
    state.removedApiProjects = remaining;
    syncedProjectBodies.delete(id);
   } catch {
    failures++;
   }
  }
  try {
   await importMissingServerProjects();
  } catch {
   failures++;
  }
  for (const project of state.projects) {
   try {
    await syncCreativeProject(project);
   } catch (error) {
    if (error.status === 409) conflicts++;
    else failures++;
   }
  }
  status.hidden = !failures && !conflicts;
  status.textContent = failures ? '部分项目暂未同步，本地资料已保留。'
   : conflicts ? '项目资料有待审冲突，请在创作助手查看。' : '';
 } finally {
  synchronizingProjects = false;
  if (resyncRequested) {
   resyncRequested = false;
   window.scheduleCreativeSync();
  }
 }
}

async function refreshReaderProjects() {
 // The phone reader replaces its private cache with server archives and never uploads it.
 const {projects} = await creativeRequest('projects');
 const snapshots = await Promise.all(projects.map(async ({id}) =>
  [id, await creativeRequest('projects/' + encodeURIComponent(id))]));
 const data = Object.fromEntries(snapshots.map(([id, snapshot]) => [id, snapshot.base]));
 const items = snapshots.map(([id, snapshot]) => ({id, name: snapshot.name,
  storySource: {text: snapshot.storySource ?? ''}, draft: snapshot.referenceData?.draft ?? '', locked: true}));
 const selected = items.find(item => item.id === state.current) ?? items[0];
 const first = !state.projects.length || selected?.id !== state.current || !readerListOpened;
 novelData = data;
 Object.assign(state, {projects: items, current: selected?.id ?? null});
 localStorage.setItem(novelKey, JSON.stringify(data));
 localStorage.setItem(storageKey, JSON.stringify(state));
 render();
 if (first && selected) {
  readerListOpened = true;
  openCreativePage('prose');
 } else if (novelTab === 'prose' && (!el('creationPage').hidden || !el('creativeCardEditPage').hidden)) {
  renderNovel();
 }
}

let readerListOpened = false;
if (readerOnly) window.addEventListener('visibilitychange', () => {
 if (document.visibilityState === 'visible') window.scheduleCreativeSync();
});

async function importMissingServerProjects() {
 // Hydrate new browsers from archived server data before the normal upload loop.
 const {projects} = await creativeRequest('projects');
 const missing = projects.filter(({id}) => !state.projects.some(project => project.id === id)
  && !(state.removedApiProjects ?? []).includes(id));
 const snapshots = await Promise.all(missing.map(async ({id}) =>
  [id, await creativeRequest('projects/' + encodeURIComponent(id))]));
 const imported = [];
 const data = {...novelData};
 for (const [id, snapshot] of snapshots) {
  if (state.projects.some(project => project.id === id) || (state.removedApiProjects ?? []).includes(id)) continue;
  const reference = snapshot.referenceData ?? {};
  const project = {
   id, name: snapshot.name, storySource: {text: snapshot.storySource},
   draft: reference.draft ?? '', agentRules: snapshot.agentRules ?? '',
   randomDraws: reference.randomDraws ?? [], locked: snapshot.projectStatus === 'locked',
   finished: snapshot.projectStatus === 'finished', serverNightlyPublish: snapshot.nightlyPublish === true,
   tasks: snapshot.projectTasks ?? undefined,
  };
  restoreWorkDesign(project, snapshot.agentRules ?? '');
  data[id] = {...snapshot.base, characterRecords: reference.characterRecords ?? {}};
  imported.push(project);
 }
 if (!imported.length) return;
 const projectsWithImports = [...state.projects, ...imported];
 const current = state.current || imported[0].id;
 localStorage.setItem(novelKey, JSON.stringify(data));
 localStorage.setItem(storageKey, JSON.stringify({...state, projects: projectsWithImports, current}));
 const openFirst = !state.current;
 novelData = data;
 Object.assign(state, {projects: projectsWithImports, current});
 for (const project of imported) syncedProjectBodies.set(project.id, JSON.stringify(projectSyncBody(project)));
 if (openFirst) switchProject(current);
 else render();
}

window.scheduleCreativeSync = () => {
 if (location.protocol === 'file:') return;
 clearTimeout(syncTimer);
 syncTimer = setTimeout(syncCreativeWorkspace, 400);
};
window.addEventListener('online', window.scheduleCreativeSync);
window.addEventListener('focus', window.scheduleCreativeSync);
window.scheduleCreativeSync();

async function readCreativeProject(project, route) {
 // A first visit can request the project before background sync finishes.
 try {
  await syncCreativeProject(project);
 } catch (error) {
  if (error.status !== 409) throw error;
 }
 const snapshot = await creativeRequest(route);
 await syncLiveChapterReview(project, snapshot.liveReview);
 return snapshot;
}

el('discardApiChanges').onclick = () => withCreativeProject(async (project, route) => {
 if (reviewedProject?.id !== project.id) throw new Error('请先查看当前项目的修改。');
 if (!confirm('放弃这批待审修改，保留当前本地资料？')) return;
 const body = projectSyncBody(project);
 const discarded = await creativeRequest(route + '/publish', {...body, revision: reviewedProject.revision, discardPending: true});
 settleProjectTaskReview(project, discarded.agentSteps, false);
 if (currentProject()?.id === project.id) {
  renderAgentSteps(discarded.agentSteps);
  finishAgentPreview(project.id);
 }
 syncedProjectBodies.set(project.id, JSON.stringify(body));
 setAgentReview(null);
 el('apiFeedback').textContent = '已放弃草案。';
 window.scheduleCreativeSync();
 queueAgentRefresh();
});

function finishAgentPreview(projectId) {
 // A resolved draft should give way to the saved entry or its regular list.
 if (currentProject()?.id !== projectId || creativePreviewRecord?.projectId !== projectId ||
     creativePreviewRecord.label !== '待审预览') return;
 const {kind, item} = creativePreviewRecord;
 const saved = novelProject()?.[kind]?.some(entry => entry.id === item.id);
 openCreativePage(kind, {itemId: saved ? item.id : null});
}

function creativeDisplayValue(kind, key, value, resources = novelProject()) {
 // Show referenced story line names in review and activity details.
 if (!value) return '（空）';
 if ((kind === 'network' && ['from', 'to'].includes(key)) || key === 'storyLine') {
  return resources?.story?.find(line => line.id === value)?.name ?? value;
 }
 if (key === 'completion') {
  if (kind === 'story') return value === 'complete' ? '已完结' : '推进中';
  return value === 'complete' ? '已完成' : value === 'self_reviewed' ? '自审完成' : '草稿';
 }
 return value;
}

function updateAgentStatus() {
 // Model work takes priority over pending review in the current project.
 const id = currentProject()?.id;
 const status = el('creativeAgentStatus');
 const pending = Boolean(id && reviewedProject?.id === id);
 const working = Boolean(id && (id === workingAgentProject || id === remoteAgentProject));
 status.dataset.state = working ? 'working' : pending ? 'review' : 'idle';
 status.textContent = working ? '工作中' : pending ? '等待审核' : '空闲';
 el('applyApiChanges').hidden = !pending;
 el('discardApiChanges').hidden = !pending;
 const pause = el('pauseAgentRound');
 const activeRun = working && agentServerRun?.projectId === id;
 pause.hidden = !activeRun;
 pause.disabled = Boolean(activeRun && agentServerRun.pauseRequested);
 pause.textContent = pause.disabled ? '正在暂停' : '暂停本轮';
 const remoteOnly = working && !agentHosting && id === remoteAgentProject;
 hostingToggle.disabled = remoteOnly;
 hostingToggle.textContent = agentHosting ? '停止托管' : remoteOnly ? '服务器运行中' : '自动托管';
 hostingToggle.setAttribute('aria-pressed', String(Boolean(agentHosting)));
}

function setAgentReview(review) {
 reviewedProject = review;
 updateAgentStatus();
}

function showAgentReview(project, snapshot) {
 // Track existing draft cards and add cards for drafts from external API clients.
 if (currentProject()?.id !== project.id) return;
 const steps = snapshot.agentSteps ?? [];
 const reviewChanged = reviewedProject?.id !== project.id || reviewedProject.revision !== snapshot.revision;
 setAgentReview(snapshot.pending ? {id: project.id, revision: snapshot.revision} : null);
 if (!snapshot.pending) {
  renderAgentSteps(steps);
  return;
 }
 const tracked = new Set(steps.filter(step => step.status === 'pending')
  .map(step => JSON.stringify([step.kind, step.target])));
 const supplemental = Object.entries(snapshot.pending).flatMap(([kind, items]) => {
  const before = new Map(snapshot.base[kind].map(item => [item.id, item]));
  const after = new Set(items.map(item => item.id));
  const changed = items.flatMap(item => {
   const previous = before.get(item.id);
   if (tracked.has(JSON.stringify([kind, item.id])) || JSON.stringify(previous) === JSON.stringify(item)) return [];
   return [{action: 'draft', kind, title: item.name || '未命名', target: item.id, fields: item,
    operation: previous ? 'update' : 'create', status: 'pending'}];
  });
  const removed = [...before.values()].filter(item =>
   !after.has(item.id) && !tracked.has(JSON.stringify([kind, item.id])));
  return [...changed, ...removed.map(item => ({
   action: 'draft', kind, title: item.name || '未命名', target: item.id, fields: item,
   operation: 'delete', status: 'pending'
  }))];
 });
 renderAgentSteps([...steps, ...supplemental]);
 if (reviewChanged && !agentSidebar.hidden) {
  const latest = [...agentStepList.querySelectorAll('[data-status="pending"]')].at(-1);
  latest?.scrollIntoView({block: 'nearest'});
 }
 el('apiFeedback').textContent = '';
 nextAgentStep.hidden = true;
}

async function applyAgentReview(project, route, hosting = null, automaticReview = false) {
 // Share the same revision and local-edit checks for manual and managed application.
 if (reviewedProject?.id !== project.id) throw new Error('请先查看当前项目的修改。');
 const snapshot = await creativeRequest(route);
 if (currentProject()?.id !== project.id || snapshot.revision !== reviewedProject.revision || !snapshot.pending) {
  throw new Error('项目或 API 修改已变化，请重新查看。');
 }
 const saved = JSON.parse(localStorage.getItem(novelKey)) ?? {};
 const current = JSON.stringify(creativeResources(project.id, saved[project.id] ?? {}));
 const baseline = JSON.stringify(creativeResources(project.id, snapshot.base));
 const pending = creativeResources(project.id, snapshot.pending);
 if (automaticReview && pending.prose.some(item =>
  ['测试', '占位', '待补充'].includes(item.content?.trim()) &&
  snapshot.base.prose.some(before => before.id === item.id && before.content?.trim() !== item.content.trim()))) {
  el('apiFeedback').textContent = '正文含占位修改，已保留待审。';
  return false;
 }
 if (current !== baseline && current !== JSON.stringify(pending)) {
  throw new Error('浏览器资料在待审修改提交后有变化，已保留本地编辑。');
 }
 if ((project.storySource?.text ?? '') !== snapshot.storySource) {
  throw new Error('项目来源在待审修改提交后有变化，已保留本地编辑。');
 }
 const rename = snapshot.pendingProjectName;
 if (rename && (project.name !== rename.base || snapshot.name !== rename.base)) {
  throw new Error('项目名称在待审期间已经修改，请重新核对。');
 }
 if (hosting && agentHosting !== hosting) return false;
 const removed = Object.entries(snapshot.base).flatMap(([kind, items]) => {
  const retained = new Set(pending[kind].map(item => item.id));
  return items.filter(item => !retained.has(item.id)).map(item => ({kind, item}));
 });
 if (removed.length) {
  if (JSON.stringify(saved[project.id]?.characterRecords ?? {}) !==
   JSON.stringify(snapshot.referenceData?.characterRecords ?? {})) {
   throw new Error('人物关联记录在草案提交后有变化，删除未应用。');
  }
  if (automaticReview) {
   const eligible = new Set((snapshot.agentSteps ?? []).filter(step =>
    step.kind === 'prose' && step.operation === 'delete' && step.status === 'pending' && step.autoReviewEligible)
    .map(step => step.target));
   if (removed.some(({kind, item}) => kind !== 'prose' || !eligible.has(item.id))) {
    el('apiFeedback').textContent = '这批草案包含需要手动确认的删除。';
    return false;
   }
  } else {
   const names = removed.slice(0, 5).map(({kind, item}) =>
    (creationSchemas[kind]?.title ?? '资料') + '「' + (item.name || '未命名') + '」').join('、');
   if (!confirm('应用此批修改会删除 ' + removed.length + ' 条资料：' + names +
    (removed.length > 5 ? '等。' : '。') + '确认应用？')) return false;
  }
 }
 const next = {...saved, [project.id]: {...saved[project.id], ...pending}};
 localStorage.setItem(novelKey, JSON.stringify(next));
 novelData = next;
 render();
 setAgentReview(null);
 try {
  const body = {...projectSyncBody(project), name: rename?.name ?? project.name, resources: pending};
  const applied = await creativeRequest(route + '/publish', {...body, revision: snapshot.revision});
  if (rename) {
   const projects = state.projects.map(item => item.id === project.id ? {...item, name: applied.name} : item);
   localStorage.setItem(storageKey, JSON.stringify({...state, projects}));
   project.name = applied.name;
   render();
  }
  settleProjectTaskReview(project, applied.agentSteps, true);
  if (currentProject()?.id === project.id) {
   renderAgentSteps(applied.agentSteps);
   finishAgentPreview(project.id);
  }
  syncedProjectBodies.set(project.id, JSON.stringify(body));
  window.scheduleCreativeSync();
  el('apiFeedback').textContent = '已应用并保存到「' + project.name + '」。';
  queueAgentRefresh();
  return true;
 } catch {
  el('apiFeedback').textContent = '修改已保存到浏览器，API 未确认应用结果。';
  return false;
 }
}
el('applyApiChanges').onclick = async () => {
 const project = currentProject();
 const waiting = project && projectTaskRows(project).find(row => row.task.awaitingRun
  && row.unit === '章' && !isFanqieChapterTask(row.task, row.unit));
 if (!await withCreativeProject(applyAgentReview) || !waiting || currentProject()?.id !== project.id) return;
 const next = projectTaskRows(project).find(row => row.task.id === waiting.task.id);
 if (next && !next.task.awaitingRun && next.progress > waiting.progress) await runProjectTaskRounds(next);
};

async function showCreativeApiStatus() {
 // Direct file access keeps the standalone editing experience.
 if (location.protocol === 'file:') return;
 try {
  const response = await fetch('/api/session', {cache: 'no-store'});
  if (response.ok && (await response.json()).apiVersion === 1) {
   agentToggle.dataset.connection = 'ready';
   updateAgentToggleLabel();
  }
 } catch {
  // The status already shows the disconnected state.
 }
}

const agentSidebar = el('creativeAgentSidebar');
const agentToggle = el('toggleCreativeAgent');
showCreativeApiStatus();
const nextAgentStep = el('nextCreativeAgentStep');
const viewAgentCheckpoint = el('viewAgentCheckpoint');
const agentChat = el('creativeAgentChat');
const agentActivity = el('creativeAgentActivity');
const hostingToggle = el('toggleAgentHosting');
const historyBatch = el('agentHistoryBatch');
const pauseOnClose = el('agentPauseOnClose');
const maxAgentRequests = el('agentMaxRequests');
let agentRequestLimit = 16;
const autoAcceptDrafts = el('agentAutoAccept');
let agentHosting = null;
let agentActivitySteps = [];
let olderActivityCount = 0;
let agentActivityEntryCount = 0;
const expandedToolGroups = new Set();
try {
 historyBatch.value = localStorage.getItem('wal.agent-history-batch') ?? '20';
 pauseOnClose.checked = localStorage.getItem('wal.agent-pause-on-close') !== 'false';

} catch {
 historyBatch.value = '20';
 pauseOnClose.checked = true;
}
if (!historyBatch.value) historyBatch.value = '20';
maxAgentRequests.value = String(agentRequestLimit);
async function saveSharedAgentSetting(changes) {
 try {
  const saved = await creativeRequest('workbench-settings', changes);
  agentRequestLimit = saved.maxRequests;
  autoAcceptDrafts.checked = saved.autoAccept;
 } catch (error) {
  el('apiFeedback').textContent = error.message;
  await loadSharedWorkbenchSettings().catch(() => {});
 }
 maxAgentRequests.value = String(agentRequestLimit);
}
autoAcceptDrafts.onchange = () => saveSharedAgentSetting({autoAccept: autoAcceptDrafts.checked});
maxAgentRequests.onchange = () => {
 if (maxAgentRequests.reportValidity()) saveSharedAgentSetting({maxRequests: maxAgentRequests.valueAsNumber});
};

function stopAgentHosting() {
 // Invalidating the current run also prevents its pending draft from being applied.
 agentHosting = null;
 updateAgentStatus();
}

hostingToggle.onclick = async () => {
 // Run one checked draft at a time, leaving existing drafts for manual review.
 if (agentHosting) {
  stopAgentHosting();
  return;
 }
 if (apiBusy || !currentProject() || remoteAgentProject === currentProject().id) return;
 const hosting = {projectId: currentProject().id};
 agentHosting = hosting;
 hostingToggle.textContent = '停止托管';
 hostingToggle.setAttribute('aria-pressed', 'true');
 try {
  while (agentHosting === hosting) {
   const applied = await refreshAgentDraft({nextStep: true, hosting});
   if (!applied) break;
   await new Promise(resolve => setTimeout(resolve, 300));
  }
 } finally {
  if (agentHosting === hosting) stopAgentHosting();
 }
};
const agentStepList = el('creativeAgentSteps');
let selectedAgentStep = null;
const stepStatus = {pending: '待审核', applied: '已应用', discarded: '已放弃', superseded: '已更新'};

function agentStepTitle(step) {
 // Use actions and actual records rather than model reasoning.
 const category = creationSchemas[step.kind]?.title ?? ({
  storySource: '项目来源', characterRecords: '人物记录', draft: '灵感草稿',
  overview: '项目概览', projectName: '项目名称', randomDraws: '随机工具', randomOptions: '随机候选'
 })[step.kind];
 if (step.action === 'read') {
  if (step.kind === 'prose' && step.field === 'content') return '读取章节正文';
  return '读取' + (category ?? '资料');
 }
 if (step.action === 'draw') return '随机抽取 · ' + step.title;
 if (step.action === 'draft') return ({update: '修改', delete: '删除'}[step.operation] ?? '创建') + (category ?? '草案') + ' · ' + step.title;
 return step.title;
}

function selectAgentStep(step) {
 // Send a comment against a recorded action ID, scoped by the server.
 selectedAgentStep = step;
 el('agentCommentTarget').hidden = !step;
 el('agentCommentTargetText').textContent = step ? '评论：' + agentStepTitle(step) : '';
 if (step) agentChat.elements.message.focus();
}

el('clearAgentComment').onclick = () => selectAgentStep(null);

function openAgentStep(step, anchor) {
 if (step.transient && step.action === 'draft') {
  const text = document.createElement('pre');
  text.className = 'result';
  text.textContent = step.fields?.content || step.detail || '';
  characterList.openDialog('本轮暂存 · ' + (step.fields?.name || step.title), text, anchor);
  return;
 }
 // Reuse the same business routes as the workbench navigation.
 if (matchMedia('(max-width: 1099px)').matches) setAgentSidebar(false);
 if (step.kind === 'storySource' || step.kind === 'draft') {
  el('openStorySource').click();
  if (step.kind === 'draft' && !el('legacyProjectDraft').hidden) el('legacyProjectDraft').open = true;
  return;
 }
 if (step.kind === 'overview') {
  showPage(false);
  return;
 }
 if (step.kind === 'randomDraws') {
  openRandomRecord(step.target, step.draw, anchor);
  return;
 }
 if (step.kind === 'randomOptions') {
  openRandomPage(false);
  return;
 }
 const kind = step.kind === 'characterRecords' ? 'characters' : step.kind;
 if (Object.hasOwn(creativeNavigation, kind)) {
  const items = novelProject()?.[kind] ?? [];
  const nameMatches = step.action === 'read' && !step.target ? items.filter(item => item.name && item.name === step.detail) : [];
  const target = step.target ?? step.fields?.id;
  const item = items.find(entry => entry.id === target) ?? (nameMatches.length === 1 ? nameMatches[0] : null);
  const archivedSynopsis = kind === 'synopsis' && item && item.id !== items[0]?.id;
  if ((step.fields && (step.status === 'pending' || !item)) || archivedSynopsis) {
   openCreativePage(kind, {preview: {
    item: archivedSynopsis ? item : step.fields,
    label: step.status === 'pending' ? (step.operation === 'delete' ? '待审删除' : '待审预览') : '历史预览'
   }});
  } else {
   openCreativePage(kind, {itemId: item?.id ?? null});
  }
  return;
 }
 // Replies and retired resources have no live business page.
 const content = document.createElement('pre');
 content.className = 'result agent-step-dialog';
 const schema = creationSchemas[step.kind];
 const fields = step.fields && schema ? schema.fields.flatMap(([key, label]) =>
  step.fields[key] ? [label + '：' + creativeDisplayValue(step.kind, key, step.fields[key])] : []) : [];
 content.textContent = fields.length ? fields.join('\n\n') : step.detail || step.title;
 characterList.openDialog(agentStepTitle(step), content, anchor);
}

function containsInlineToolMarkup(value) {
 // Hide raw tool markup from records saved by earlier service versions.
 return typeof value === 'string' && /<\s*\/?\s*[|｜\s]*DSML[|｜\s]*(?:calls|invoke|parameter|tool_calls|function_calls)\b/i.test(value);
}

function groupAgentTools(activity) {
 // Use task IDs when available and terminal cards to separate older records.
 const entries = [];
 const runs = new Map();
 let legacyGroup = null;
 for (const entry of activity) {
  if (entry.message) {
   entries.push(entry);
   legacyGroup = null;
   continue;
  }
  const {step} = entry;
  if (step.action === 'read' || step.action === 'draw') {
   let group = step.runId ? runs.get(step.runId) : legacyGroup;
   if (!group) {
    group = {key: step.runId || step.id || 'live', calls: []};
    entries.push(group);
    if (step.runId) runs.set(step.runId, group);
    else legacyGroup = group;
   }
   group.calls.push(step);
  } else {
   entries.push({step});
   if (step.action === 'draft' || step.action === 'reply') legacyGroup = null;
  }
 }
 return entries;
}

function orderAgentActivity(steps, messages) {
 // Insert each question before its tool records and its answer after them.
 const ranges = new Map();
 const stepPositions = new Map();
 steps.forEach((step, index) => {
  if (step.id) stepPositions.set(step.id, index);
  if (!step.runId) return;
  const previous = ranges.get(step.runId);
  ranges.set(step.runId, {first: previous?.first ?? index, last: index});
 });
 const buckets = new Map();
 for (const message of messages) {
  if (message.role === 'assistant' && containsInlineToolMarkup(message.content)) continue;
  const range = ranges.get(message.runId);
  const anchor = stepPositions.get(message.afterStepId);
  const boundary = range ? (message.role === 'user' ? range.first : range.last + 1)
   : anchor === undefined ? steps.length : anchor + 1;
  if (!buckets.has(boundary)) buckets.set(boundary, []);
  buckets.get(boundary).push({message});
 }
 const rows = steps.flatMap((step, index) => [...(buckets.get(index) ?? []), {step}]);
 return [...rows, ...(buckets.get(steps.length) ?? [])];
}

function renderAgentSteps(steps = [], openAtBottom = false) {
 // Render recent entries first and keep the full ordered snapshot for upward paging.
 const stickToBottom = openAtBottom || !agentActivitySteps.length ||
  agentActivity.scrollHeight - agentActivity.clientHeight - agentActivity.scrollTop < 24;
 const conversation = projectConversations.get(currentProject()?.id)?.history ?? [];
 agentActivitySteps = steps.filter(step => step.action !== 'reply' || !containsInlineToolMarkup(step.detail));
 const shownSteps = agentActivitySteps.filter(step => step.action !== 'reply' || !conversation.some(message =>
  message.role === 'assistant' && message.runId === step.runId && message.content.slice(0, 4000) === step.detail));
 const entries = groupAgentTools(orderAgentActivity(shownSteps, conversation));
 agentActivityEntryCount = entries.length;
 const visible = entries.slice(-(Number(historyBatch.value) + olderActivityCount));
 agentStepList.replaceChildren(...visible.map(entry => {
  if (entry.step) return createAgentStepRow(entry.step);
  if (entry.message) return createAgentMessageRow(entry.message);
  const row = document.createElement('li');
  const details = document.createElement('details');
  details.className = 'agent-tool-group';
  details.open = expandedToolGroups.has(entry.key);
  details.ontoggle = () => {
   if (!details.isConnected) return;
   if (details.open) expandedToolGroups.add(entry.key);
   else expandedToolGroups.delete(entry.key);
  };
  const summary = document.createElement('summary');
  summary.textContent = '工具调用 · ' + entry.calls.length + ' 次';
  const list = document.createElement('ul');
  list.className = 'agent-steps agent-tool-calls';
  list.append(...entry.calls.map(createAgentStepRow));
  details.append(summary, list);
  row.append(details);
  return row;
 }));
 agentStepList.hidden = !entries.length;
 if (stickToBottom) agentActivity.scrollTop = agentActivity.scrollHeight;
}

function createAgentStepRow(step) {
  // Keep existing actions available on each expanded, committed record.
  const row = document.createElement('li');
  row.className = 'agent-step';
  if (step.action === 'progress') {
   const body = document.createElement('p');
   body.className = 'muted agent-progress';
   body.textContent = step.detail;
   row.append(body);
   return row;
  }
  if (step.status) row.dataset.status = step.status;
  const view = document.createElement('button');
  view.type = 'button';
  view.className = 'agent-step-view';
  view.textContent = agentStepTitle(step);
  view.onclick = () => openAgentStep(step, view);
  const comment = document.createElement('button');
  comment.type = 'button';
  comment.className = 'agent-step-comment';
  comment.textContent = '评论';
  comment.setAttribute('aria-label', '评论' + agentStepTitle(step));
  comment.onclick = () => selectAgentStep(step);
  const summary = document.createElement('span');
  summary.className = 'muted agent-step-summary';
  const fields = step.fields ?? {};
  const outline = step.kind === 'prose'
   ? [fields.volume, fields.chapter && '第 ' + fields.chapter + ' 章', fields.beat || fields.facts || fields.content]
   : [fields[creationSchemas[step.kind]?.summary]];
  summary.textContent = [stepStatus[step.status], ...(step.detail ? [step.detail] : outline)]
   .filter(Boolean).join(' · ');
  row.append(view);
  if (step.id && !step.transient) row.append(comment);
  row.append(summary);
  return row;
}

function loadOlderAgentSteps() {
 // Preserve the visible position when older cards are inserted above it.
 if (agentActivity.scrollTop > 16 || agentStepList.children.length >= agentActivityEntryCount) return;
 const height = agentActivity.scrollHeight;
 const top = agentActivity.scrollTop;
 olderActivityCount += Number(historyBatch.value);
 renderAgentSteps(agentActivitySteps);
 agentActivity.scrollTop = top + agentActivity.scrollHeight - height;
}

let previousAgentScrollTop = 0;
agentActivity.addEventListener('scroll', () => {
 const top = agentActivity.scrollTop;
 if (top < previousAgentScrollTop) loadOlderAgentSteps();
 previousAgentScrollTop = agentActivity.scrollTop;
}, {passive: true});
agentActivity.addEventListener('wheel', event => {
 if (event.deltaY < 0 && agentActivity.scrollTop === 0) {
  loadOlderAgentSteps();
  previousAgentScrollTop = agentActivity.scrollTop;
 }
}, {passive: true});
historyBatch.onchange = () => {
 try { localStorage.setItem('wal.agent-history-batch', historyBatch.value); } catch {}
 olderActivityCount = 0;
 renderAgentSteps(agentActivitySteps);
 agentActivity.scrollTop = agentActivity.scrollHeight;
};
pauseOnClose.onchange = () => {
 try { localStorage.setItem('wal.agent-pause-on-close', String(pauseOnClose.checked)); } catch {}
};

const projectConversations = new Map();

function projectConversation(id) {
 // Restore this project's recent chat after a refresh in the same tab.
 if (!projectConversations.has(id)) {
  let saved;
  try {
   saved = JSON.parse(sessionStorage.getItem('wal:agent-chat:' + id));
  } catch {
   // Keep the chat usable when browser storage is unavailable.
  }
  projectConversations.set(id, {
   history: Array.isArray(saved?.history) ? saved.history.slice(-20) : [],
   draft: typeof saved?.draft === 'string' ? saved.draft : ''
  });
 }
 return projectConversations.get(id);
}

function saveProjectConversation(id) {
 // Save before awaiting a model reply so an in-flight message survives reload.
 try {
  sessionStorage.setItem('wal:agent-chat:' + id, JSON.stringify(projectConversation(id)));
 } catch {
  // The in-memory copy remains available for this page.
 }
}

function createAgentMessageRow(message) {
 // Render the conversation in the same list as its tool records.
  const entry = document.createElement('li');
  entry.className = 'agent-message';
  entry.dataset.role = message.role;
  const author = document.createElement('strong');
  author.textContent = message.role === 'user' ? '你' : 'Agent';
  const body = document.createElement('p');
  body.textContent = message.content;
  entry.append(author, body);
  if (message.attachment) {
   const attachment = document.createElement('button');
   attachment.type = 'button';
   attachment.className = 'agent-message-attachment';
   attachment.textContent = '附件 · ' + agentStepTitle(message.attachment);
   attachment.title = agentStepTitle(message.attachment);
   attachment.onclick = () => openAgentStep(message.attachment, attachment);
   entry.append(attachment);
  }
  return entry;
}

let agentProjectId;
let agentRefreshTimer;

function queueAgentRefresh() {
 // Let the source editor settle before sending any revised source.
 clearTimeout(agentRefreshTimer);
 agentRefreshTimer = setTimeout(refreshAgentDraft, 700);
}

function updateAgentToggleLabel() {
 // Keep the same control name descriptive in both sidebar states.
 const action = agentSidebar.hidden ? '展开' : '收起';
 const connection = agentToggle.dataset.connection === 'ready' ? '已连接' : '未连接';
 agentToggle.title = action + '创作助手 · 本地服务' + connection;
 agentToggle.setAttribute('aria-label', agentToggle.title);
}

function setAgentSidebar(open) {
 // Keep the review available from all workspace pages.
 agentSidebar.hidden = !open;
 if (!open && pauseOnClose.checked) stopAgentHosting();
 agentToggle.setAttribute('aria-expanded', String(open));
 agentSidebar.closest('.shell').classList.toggle('agent-open', open);
 updateAgentToggleLabel();
 agentToggle.focus({preventScroll: true});
 if (open) {
  olderActivityCount = 0;
  renderAgentSteps(agentActivitySteps, true);
  previousAgentScrollTop = agentActivity.scrollTop;
  queueAgentRefresh();
 }
}

agentToggle.onclick = () => setAgentSidebar(agentSidebar.hidden);
agentSidebar.addEventListener('keydown', event => {
 if (event.key === 'Escape' && !event.isComposing) setAgentSidebar(false);
});

window.updateCreativeAgentProject = project => {
 // Clear the previous project's review when the selected project changes.
 const id = project?.id ?? null;
 agentChat.hidden = !project;
 if (id === agentProjectId) return;
 stopAgentHosting();
 olderActivityCount = 0;
 expandedToolGroups.clear();
 agentChat.elements.message.value = id ? projectConversation(id).draft : '';
 renderAgentSteps();
 selectAgentStep(null);
 agentProjectId = id;
 remoteAgentProject = null;
 agentServerRun = null;
 setAgentReview(null);
 nextAgentStep.hidden = true;
 viewAgentCheckpoint.hidden = true;
 el('apiFeedback').textContent = project ? '' : '请先打开一个项目。';
 queueAgentRefresh();
};

el('storySource').addEventListener('blur', queueAgentRefresh);
nextAgentStep.onclick = () => refreshAgentDraft({nextStep: true});

function applyFinishedAgentTurn(project, route, before, updated, result, hosting = null) {
 // Only a new draft from this finished request is eligible for automatic review.
 if (hosting ? agentHosting !== hosting : !autoAcceptDrafts.checked) return false;
 if (before.pending && result.completed && result.incrementalApplied && result.incrementalSynced &&
     result.revision === updated.revision && result.steps?.some(step =>
      step.kind === 'prose' && step.action === 'draft' && step.status === 'applied')) {
  el('apiFeedback').textContent = '正文修订已自动审核，其他草案仍待审。';
  return false;
 }
 if (before.pending || !result.completed || !result.steps?.some(step => step.action === 'draft') ||
  !result.revision || result.revision !== updated.revision) {
  el('apiFeedback').textContent = '本次草案未自动应用，已保留待审。';
  return false;
 }
 return applyAgentReview(project, route, hosting, true);
}

function showAgentCheckpointButton(snapshot) {
 // Checkpoints are visible after a run stops, even if the project has moved on.
 viewAgentCheckpoint.hidden = Boolean(snapshot.agentRunning || !snapshot.agentCheckpoint);
}

viewAgentCheckpoint.onclick = () => withCreativeProject(async (project, route) => {
 const snapshot = await readCreativeProject(project, route);
 const saved = snapshot.agentCheckpoint;
 if (!saved || currentProject()?.id !== project.id) return;
 const content = document.createElement('div');
 content.className = 'stack';
 for (const step of saved.steps.filter(item => item.kind === 'prose' && item.fields?.content)) {
  const heading = document.createElement('h3');
  heading.textContent = step.fields.name || '暂存章节';
  const text = document.createElement('pre');
  text.className = 'result';
  text.textContent = step.fields.content;
  content.append(heading, text);
 }
 if (saved.canRestore && !snapshot.agentRunning) {
  const actions = document.createElement('div');
  actions.className = 'toolbar';
  const restore = document.createElement('button');
  restore.type = 'button';
  restore.className = 'primary';
  restore.textContent = '恢复为待审';
  restore.onclick = async () => {
   restore.disabled = true;
   try {
    const result = await creativeRequest(route + '/restore-checkpoint', {runId: saved.runId});
    if (currentProject()?.id === project.id) {
     dialog.close();
     viewAgentCheckpoint.hidden = true;
     showAgentReview(project, result);
    }
   } catch (error) {
    el('apiFeedback').textContent = error.message;
    restore.disabled = false;
    dialog.close();
   }
  };
  actions.append(restore);
  content.append(actions);
 }
 const dialog = characterList.openDialog('未完成草稿', content, viewAgentCheckpoint);
});

function showLiveAgentProgress(snapshot, progress, refreshSteps = true) {
 const project = currentProject();
 if (project && progress?.runId) {
  agentServerRun = {projectId: project.id, runId: progress.runId, pauseRequested: progress.pauseRequested};
  updateAgentStatus();
 }
 // Temporary steps have no comment target until the service commits them.
 if (refreshSteps) {
  const committed = snapshot.agentSteps ?? [];
  const ids = new Set(committed.map(step => step.id));
  const running = (progress?.steps ?? []).filter(step => !ids.has(step.id))
   .map(step => ({...step, transient: true}));
  renderAgentSteps([...committed, ...running]);
 }
 el('apiFeedback').textContent = progress?.phase ?? '正在等待创作进展…';
}

el('pauseAgentRound').onclick = async () => {
 // Send a separate request while the creative request is still in progress.
 const run = agentServerRun;
 if (!run || run.projectId !== currentProject()?.id || run.pauseRequested) return;
 run.pauseRequested = true;
 stopAgentHosting();
 try {
  await creativeRequest('projects/' + encodeURIComponent(run.projectId) + '/agent-pause', {runId: run.runId});
  if (currentProject()?.id === run.projectId) el('apiFeedback').textContent = '已请求暂停，正在等待当前模型请求返回。';
 } catch (error) {
  if (currentProject()?.id === run.projectId) {
   run.pauseRequested = false;
   updateAgentStatus();
   el('apiFeedback').textContent = error.message;
   queueAgentRefresh();
  }
 }
};

async function requestAgentTurn(project, route, snapshot, request) {
 await loadSharedWorkbenchSettings();
 // Poll independently while the main request is waiting for the model.
 let stopped = false;
 let timer;
 let lastLiveStep;
 const poll = async () => {
  if (stopped || currentProject()?.id !== project.id) return;
  try {
   const {progress} = await creativeRequest(route + '/agent-progress');
   if (progress?.liveReview && !await syncLiveChapterReview(project, progress.liveReview)) {
    el('apiFeedback').textContent = '服务器已归档资料，请核对浏览器中的本地编辑。';
   }
   if (!stopped && currentProject()?.id === project.id && progress) {
    const newest = (progress.steps.at(-1)?.id ?? '') + ':' + (progress.draftVersion ?? 0);
    showLiveAgentProgress(snapshot, progress, newest !== lastLiveStep);
    lastLiveStep = newest;
   }
  } catch {
   // The main request remains responsible for reporting failures.
  }
  if (!stopped) timer = setTimeout(poll, 700);
 };
 el('apiFeedback').textContent = '正在准备本轮资料…';
 timer = setTimeout(poll, 350);
 try {
  const result = await creativeRequest(route + '/agent', {
   ...request, profile: modelProfile, maxRequests: agentRequestLimit,
   autoApplySubmissions: Boolean(request.autoApplySubmissions || autoAcceptDrafts.checked || agentHosting),
   autoApplyParagraphs: Boolean(autoAcceptDrafts.checked || agentHosting)
  });
  if (result.incrementalApplied) {
   const latest = await creativeRequest(route);
   result.incrementalSynced = await syncLiveChapterReview(project, latest.liveReview);
  }
  return result;
 } finally {
  stopped = true;
  clearTimeout(timer);
  if (currentProject()?.id === project.id) {
   agentServerRun = null;
   el('apiFeedback').textContent = '';
   updateAgentStatus();
  }
 }
}
agentChat.elements.message.onkeydown = event => {
 // Preserve multiline input and let IME finish composing before sending.
 if (event.key !== 'Enter' || event.shiftKey || event.isComposing || event.keyCode === 229) return;
 event.preventDefault();
 agentChat.requestSubmit();
};
agentChat.elements.message.oninput = () => {
 const id = currentProject()?.id;
 if (!id) return;
 projectConversation(id).draft = agentChat.elements.message.value;
 saveProjectConversation(id);
};

agentChat.onsubmit = event => {
 // Run one conversation turn against the current published revision.
 event.preventDefault();
 if (apiBusy) {
  el('apiFeedback').textContent = 'Agent 正在处理，请稍后发送。';
  return;
 }
 const task = agentChat.elements.message.value.trim();
 if (!task) {
  agentChat.elements.message.focus();
  return;
 }
 return withCreativeProject(async (project, route) => {
  const conversation = projectConversation(project.id);
  const recentConversation = conversation.history.slice(-4).map(({role, content}) => ({role, content: content.slice(0, 600)}));
  const input = agentChat.elements.message;
  const submit = agentChat.querySelector('[type="submit"]');
  const attachment = selectedAgentStep?.id ? selectedAgentStep : null;
  const stepId = attachment?.id;
  const runId = crypto.randomUUID().replaceAll('-', '');
  const userMessage = {role: 'user', content: task, attachment, runId,
   afterStepId: agentActivitySteps.at(-1)?.id};
  const submittedDraft = input.value;
  conversation.history = [...conversation.history, userMessage].slice(-20);
  conversation.draft = '';
  saveProjectConversation(project.id);
  input.value = '';
  if (attachment) selectAgentStep(null);
  renderAgentSteps(agentActivitySteps, true);
  submit.disabled = true;
  el('apiFeedback').textContent = '';
  let answered = false;
  try {
   const snapshot = await readCreativeProject(project, route);
   if (currentProject()?.id !== project.id) {
    if (conversation.history.at(-1) === userMessage) conversation.history.pop();
    if (!conversation.draft) conversation.draft = submittedDraft;
    return;
   }
   userMessage.afterStepId = snapshot.agentSteps?.at(-1)?.id;
   const result = await requestAgentTurn(project, route, snapshot, {
    task, recentConversation, stepId, clientTurnId: runId, projectRules: projectWritingRules(project), profile: modelProfile, revision: snapshot.revision
   });
   if (result.fanqieSession) showFanqieLoginResult(result.fanqieSession);
   let answer = result.fanqieSession?.message ?? result.answer;
   if (result.syncFanqieBook || result.bookRecordUpdate) {
    try {
     if (currentProject()?.id !== project.id) throw new Error('请切回发起同步的项目后重试。');
     const latest = await creativeRequest(route);
     const draft = projectBookDrafts.get(project.id);
     const base = latest.bookRecord ?? null;
     if (draft?.dirty) throw new Error('书籍资料有未保存的编辑，请先保存再重试。');
     if (result.bookRecordUpdate && JSON.stringify(base) !== JSON.stringify(snapshot.bookRecord ?? null)) {
      throw new Error('书籍资料在本轮期间已更新，请核对后重试。');
     }
     const current = base ?? {};
     answer = await prepareProjectBook(project, route, {...current, ...result.bookRecordUpdate},
      base, result.syncFanqieBook, current);
    } catch (error) {
     answer = (result.syncFanqieBook ? '番茄书籍同步未完成。' : '书籍资料保存未完成。') + error.message;
    }
   }
   if (result.prepareFanqieChapter) {
    try {
     if (currentProject()?.id !== project.id) throw new Error('请切回发起操作的项目后重试。');
     const prepared = await creativeRequest(route + '/prepare-fanqie-chapter', {
      revision: result.revision, chapter: result.prepareFanqieChapter.chapter
     });
     const {volume, chapter, title, status} = prepared.chapter;
     answer = '番茄已收录「' + volume + '」第 ' + chapter + ' 章《' + title + '》，当前状态为「' + status + '」。';
    } catch (error) {
     answer = '番茄章节提交未确认。' + error.message;
    }
   }
   conversation.history.push({role: 'assistant', content: answer, runId, afterStepId: userMessage.afterStepId});
   answered = true;
   conversation.history = conversation.history.slice(-20);
   if (currentProject()?.id !== project.id) return;
   renderAgentSteps(agentActivitySteps);
   const updated = await creativeRequest(route);
   if (currentProject()?.id !== project.id) return;
   showAgentCheckpointButton(updated);
   if (updated.pending) {
    showAgentReview(project, updated);
    await applyFinishedAgentTurn(project, route, snapshot, updated, result);
   }
   else {
    renderAgentSteps(updated.agentSteps);
    el('apiFeedback').textContent = '';
   }
  } catch (error) {
   if (!answered) {
    conversation.history = [...conversation.history, {role: 'assistant', runId, afterStepId: userMessage.afterStepId,
     content: '本轮未能取得助手回复。'
      + (error.message || '请检查工作台服务连接。')}].slice(-20);
   }
   if (currentProject()?.id === project.id) renderAgentSteps(agentActivitySteps);
  } finally {
   saveProjectConversation(project.id);
   submit.disabled = false;
  }
 });
};

window.updateCreativeAgentProject(currentProject());

async function refreshAgentDraft({nextStep = false, hosting = null} = {}) {
 // Show existing work. A model request starts only when the author asks for the next step.
 const current = currentProject();
 if (!current || (agentSidebar.hidden && nextStep && !hosting)) return;
 if (hosting && (agentHosting !== hosting || current.id !== hosting.projectId)) return;
 if (!hosting && agentHosting) return;
 if (location.protocol === 'file:') {
  el('apiFeedback').textContent = '请通过本地工作台使用创作助手。';
  return;
 }
 if (nextStep && document.activeElement === el('storySource')) return;
 if (apiBusy) {
  pendingAgentRefresh = true;
  return;
 }
 return withCreativeProject(async (project, route) => {
  nextAgentStep.hidden = true;
  try {
   const snapshot = nextStep ? await readCreativeProject(project, route)
    : await creativeRequest(route).catch(error => {
     if (error.status === 404) return readCreativeProject(project, route);
     throw error;
    });
   if (currentProject()?.id !== project.id) return;
   const liveSynced = await syncLiveChapterReview(project, snapshot.liveReview);
   if (currentProject()?.id !== project.id) return;
   showAgentCheckpointButton(snapshot);
   remoteAgentProject = snapshot.agentRunning ? project.id : null;
   if (!snapshot.agentRunning) agentServerRun = null;
   updateAgentStatus();
   if (snapshot.agentRunning) {
    showLiveAgentProgress(snapshot, snapshot.agentProgress);
    agentRefreshTimer = setTimeout(refreshAgentDraft, 2500);
    return;
   }
   if (!liveSynced) {
    el('apiFeedback').textContent = '服务器已应用局部修改，但浏览器有本地编辑，未覆盖。';
    return false;
   }
   if (snapshot.pending) {
    showAgentReview(project, snapshot);
    if (hosting) el('apiFeedback').textContent = '已有待审草案，托管已停止。';
    return;
   }
   renderAgentSteps(snapshot.agentSteps);
   setAgentReview(null);
   const source = project.storySource?.text ?? '';
   if (!source.trim()) {
    el('apiFeedback').textContent = '等待项目来源。';
    return;
   }
   if (source !== snapshot.storySource || document.activeElement === el('storySource')) return;
   if (hosting && agentHosting !== hosting) return;
   if (!nextStep) {
    nextAgentStep.hidden = false;
    el('apiFeedback').textContent = '';
    return;
   }
   el('apiFeedback').textContent = '';
   const result = await requestAgentTurn(project, route, snapshot, {
    automatic: true,
    nextStep: true,
    projectRules: projectWritingRules(project),
    profile: modelProfile,
    revision: snapshot.revision
   });
   if (currentProject()?.id !== project.id) return;
   if (result.running) {
    el('apiFeedback').textContent = '正在根据项目来源生成草案…';
    agentRefreshTimer = setTimeout(refreshAgentDraft, 2500);
    return;
   }
   const updated = await creativeRequest(route);
   if (currentProject()?.id !== project.id) return;
   showAgentCheckpointButton(updated);
   if (result.completed === false) {
    if (updated.pending) showAgentReview(project, updated);
    else {
     renderAgentSteps(updated.agentSteps);
     nextAgentStep.hidden = false;
    }
    if (hosting) el('apiFeedback').textContent = '托管已暂停：本轮没有完成可自动应用的草案。';
    return false;
   }
   if (updated.pending) {
    showAgentReview(project, updated);
    return applyFinishedAgentTurn(project, route, snapshot, updated, result, hosting);
   }
   else {
    renderAgentSteps(updated.agentSteps);
    nextAgentStep.hidden = false;
    if (hosting && result.incrementalApplied && result.incrementalSynced) return true;
    el('apiFeedback').textContent = containsInlineToolMarkup(result.answer)
     ? '模型把工具指令写进了回复，本轮未生成草案。请重试。'
     : result.answer || '当前没有待审修改。';
   }
  } catch (error) {
   if (currentProject()?.id === project.id) {
    nextAgentStep.hidden = reviewedProject?.id === project.id;
   }
   throw error;
  }
 });
}

const agentRulesForm = el('agentRulesForm');
const writingSkillSettings = el('writingSkillSettings');
const writingSkillStatus = el('writingSkillStatus');

function renderWritingSkillDetails(skill) {
 // List server-side files and fetch the selected preview on demand.
 const browser = document.createElement('div');
 browser.dataset.skillId = skill.id;
 const directory = document.createElement('p');
 directory.className = 'muted skill-directory';
 const layout = document.createElement('div');
 layout.className = 'skill-file-layout';
 const files = document.createElement('nav');
 files.id = 'writingSkillFiles';
 files.className = 'skill-file-list';
 files.setAttribute('aria-label', '技能文件');
 files.hidden = true;
 const preview = document.createElement('div');
 preview.className = 'skill-file-preview';
 const header = document.createElement('div');
 header.className = 'skill-file-header';
 const filename = document.createElement('strong');
 filename.className = 'skill-current-file';
 const toggleFiles = document.createElement('button');
 toggleFiles.type = 'button';
 toggleFiles.className = 'list-icon-button';
 toggleFiles.title = '展开文件列表';
 toggleFiles.setAttribute('aria-label', toggleFiles.title);
 toggleFiles.innerHTML = '<svg class="rules-mode-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M3 6h7l2 2h9v11H3zM7 12h10m-10 3h7"/></svg>';
 toggleFiles.setAttribute('aria-controls', files.id);
 toggleFiles.setAttribute('aria-expanded', 'false');
 toggleFiles.hidden = true;
 const content = document.createElement('article');
 content.className = 'rules-markdown-preview';
 content.textContent = '正在读取技能文件…';
 const feedback = document.createElement('p');
 feedback.className = 'muted';
 feedback.setAttribute('role', 'status');
 feedback.hidden = true;
 header.append(directory, filename, toggleFiles);
 preview.append(feedback, content);
 layout.append(files, preview);
 browser.append(header, layout);
 const route = 'writing-skills/' + encodeURIComponent(skill.id);
 let selected = 'SKILL.md';
 let fileRequest = 0;
 let serverDirectory = '';

 toggleFiles.onclick = () => {
  // Keep the toggle in the preview header so it remains reachable when the list is hidden.
  files.hidden = !files.hidden;
  toggleFiles.title = files.hidden ? '展开文件列表' : '收起文件列表';
  toggleFiles.setAttribute('aria-label', toggleFiles.title);
  toggleFiles.setAttribute('aria-expanded', String(!files.hidden));
  toggleFiles.dataset.active = String(!files.hidden);
 };

 function showPath(path) {
  // Use the server path separator rather than the client operating system.
  filename.textContent = path.split('/').at(-1);
  const separator = serverDirectory.includes('\\') ? '\\' : '/';
  directory.textContent = serverDirectory;
  directory.title = serverDirectory;
  filename.title = serverDirectory ? serverDirectory + separator + path.split('/').join(separator) : path;
 }

 async function showFile(result, request = fileRequest) {
  // Markdown and plain text stay inert; image previews use the server's PNG response.
  const path = result.path ?? selected;
  const rendered = document.createDocumentFragment();
  if (result.image) {
   const image = document.createElement('img');
   image.src = 'data:image/png;base64,' + result.image;
   image.alt = path;
   await image.decode();
   rendered.append(image);
  } else if (/\.md$/i.test(path)) {
   const markdown = result.content.replace(/^---\r?\n[\s\S]*?\r?\n---(?:\r?\n|$)/, '');
   renderWorkspaceMarkdown(markdown, rendered);
  } else {
   const source = document.createElement('pre');
   source.textContent = result.content;
   rendered.append(source);
  }
  if (request !== fileRequest) return;
  selected = path;
  showPath(path);
  for (const item of files.querySelectorAll('button')) item.setAttribute('aria-current', String(item.title === path));
  content.replaceChildren(rendered);
 }

 creativeRequest(route).then(async result => {
  serverDirectory = result.directory ?? '';
  const folders = new Map();
  const paths = [...(result.files ?? [])];
  paths.sort((left, right) => {
   const priority = path => path === 'SKILL.md' ? 0 : path.includes('/') ? 2 : 1;
   return priority(left) - priority(right) || left.localeCompare(right, undefined, {numeric: true});
  });
  for (const path of paths) {
   const parts = path.split('/');
   const filename = parts.pop();
   let parent = files;
   let directoryPath = '';
   for (const part of parts) {
    directoryPath += part + '/';
    if (!folders.has(directoryPath)) {
     const folder = document.createElement('details');
     const label = document.createElement('summary');
     const children = document.createElement('div');
     label.textContent = part;
     label.title = directoryPath;
     children.className = 'skill-folder-files';
     folder.append(label, children);
     parent.append(folder);
     folders.set(directoryPath, children);
    }
    parent = folders.get(directoryPath);
   }
   const button = document.createElement('button');
   button.type = 'button';
   button.textContent = filename;
   button.title = path;
   button.setAttribute('aria-current', path === selected ? 'true' : 'false');
   button.onclick = async () => {
    const request = ++fileRequest;
    feedback.hidden = true;
    content.setAttribute('aria-busy', String(path !== selected));
    if (path === selected) return;
    try {
     const file = await creativeRequest(route + '?file=' + encodeURIComponent(path));
     if (request === fileRequest) await showFile(file, request);
    } catch (error) {
     if (request === fileRequest) {
      feedback.textContent = error.message || '无法读取技能文件。';
      feedback.hidden = false;
     }
    } finally {
     if (request === fileRequest) content.setAttribute('aria-busy', 'false');
    }
   };
   parent.append(button);
  }
  toggleFiles.hidden = !files.childElementCount;
  await showFile(result);
 }).catch(error => {
  content.textContent = error.message || '无法读取技能文件。';
 });
 return browser;
}

const writingSkillList = new WorkspaceList(el('writingSkillList'), {
 key: skill => skill.id,
 columns: [
  {label: '技能名称', value: skill => skill.title, details: true},
  {label: '状态', value: () => '已关闭'}
 ],
 details: {
  title: skill => skill.title, content: renderWritingSkillDetails, mode: () => 'page',
  openPage(title, content, anchor) {
   // Give long skill documents the full settings content area and restore list focus on return.
   const page = el('writingSkillDetail');
   const heading = el('writingSkillDetailTitle');
   const scrollArea = page.closest('.main-scroll');
   const previousScroll = scrollArea.scrollTop;
   heading.textContent = title;
   heading.title = title;
   el('writingSkillDocument').replaceChildren(content);
   el('writingSkillFileHeader').replaceChildren(...content.firstElementChild.children);
   content.firstElementChild.remove();
   writingSkillSettings.hidden = true;
   page.hidden = false;
   page.scrollIntoView({block: 'start'});
   heading.focus({preventScroll: true});
   el('backToWritingSkills').onclick = () => {
    page.hidden = true;
    writingSkillSettings.hidden = false;
    scrollArea.scrollTop = previousScroll;
    if (anchor?.isConnected) anchor.focus({preventScroll: true});
    else window.loadWritingSkills();
   };
  }
 },
 emptyText: '暂无已安装的写作技能。'
});

window.loadWritingSkills = async () => {
 // Refresh the installed skills when their settings page opens.
 if (writingSkillSettings.dataset.busy || writingSkillSettings.hidden) return;
 writingSkillSettings.dataset.busy = 'true';
 writingSkillSettings.disabled = true;
 writingSkillStatus.textContent = '';
 try {
  const {skills} = await creativeRequest('writing-skills');
  writingSkillList.setItems(skills);
  writingSkillSettings.disabled = false;
 } catch (error) {
  writingSkillStatus.textContent = error.message || '无法读取写作技能。';
 } finally {
  delete writingSkillSettings.dataset.busy;
 }
};
const agentRulesInput = agentRulesForm.elements.rules;
const agentRulesStatus = el('agentRulesStatus');
const agentRulesSave = agentRulesForm.querySelector('button[type="submit"]');
let agentRulesSnapshot = null;
let agentRulesBusy = false;

const agentRulesPreview = el('agentRulesPreview');

function renderWorkspaceMarkdown(markdown, target) {
 // Render the document as DOM nodes so raw HTML stays plain text.
 const body = document.createDocumentFragment();
 let list = null;
 let paragraph = null;
 let codeBlock = null;
 const lines = markdown.split(/\r?\n/);
 for (let index = 0; index < lines.length; index++) {
  const line = lines[index];
  if (/^\s*\x60{3}/.test(line)) {
   if (codeBlock) {
    codeBlock = null;
   } else {
    const pre = document.createElement('pre');
    codeBlock = document.createElement('code');
    pre.append(codeBlock);
    body.append(pre);
   }
   list = paragraph = null;
   continue;
  }
  if (codeBlock) {
   codeBlock.append(line + '\n');
   continue;
  }
  const headings = markdownTableCells(line);
  const separator = markdownTableCells(lines[index + 1] ?? '');
  if (headings.length && headings.length === separator.length && separator.every(cell => /^:?-{3,}:?$/.test(cell))) {
   const table = document.createElement('table');
   const wrapper = document.createElement('div');
   wrapper.className = 'markdown-table-scroll';
   wrapper.append(table);
   body.append(wrapper);
   const header = table.createTHead().insertRow();
   for (const value of headings) {
    const cell = document.createElement('th');
    cell.scope = 'col';
    appendMarkdownInline(cell, value);
    header.append(cell);
   }
   const rows = table.createTBody();
   index++;
   while (index + 1 < lines.length) {
    const cells = markdownTableCells(lines[index + 1]);
    if (!cells.length) break;
    const row = rows.insertRow();
    headings.forEach((_, column) => appendMarkdownInline(row.insertCell(), cells[column] ?? ''));
    index++;
   }
   list = paragraph = null;
   continue;
  }
  if (/^\s*(?:-{3,}|\*{3,}|_{3,})\s*$/.test(line)) {
   body.append(document.createElement('hr'));
   list = paragraph = null;
   continue;
  }
  const heading = /^(#{1,6})\s+(.+)$/.exec(line);
  const item = /^\s*([-*+]|\d+\.)\s+(.+)$/.exec(line);
  const listTag = item && (/\d/.test(item[1][0]) ? 'ol' : 'ul');
  if (!item) list = null;
  if (!line.trim() || heading || item) paragraph = null;
  if (!line.trim()) continue;
  let node;
  if (heading) {
   node = document.createElement('h' + heading[1].length);
   body.append(node);
  } else if (item) {
   if (list?.localName !== listTag) {
    list = document.createElement(listTag);
    if (listTag === 'ol') list.start = Number.parseInt(item[1], 10);
    body.append(list);
   }
   node = document.createElement('li');
   list.append(node);
  } else {
   if (!paragraph) {
    paragraph = document.createElement('p');
    body.append(paragraph);
   } else {
    paragraph.append(' ');
   }
   node = paragraph;
  }
  appendMarkdownInline(node, heading?.[2] ?? item?.[2] ?? line);
 }
 target.replaceChildren(body);
}

function markdownTableCells(line) {
 // Split a pipe row while retaining escaped literal pipes.
 const row = line.trim();
 if (!/(?<!\\)\|/.test(row)) return [];
 return row.replace(/^\||(?<!\\)\|$/g, '').split(/(?<!\\)\|/).map(cell => cell.trim().replace(/\\\|/g, '|'));
}

function appendMarkdownInline(node, content) {
 // Use the same inline formatting in paragraphs and table cells.
  for (const [index, part] of content.split(/(\x60[^\x60]+\x60|\*\*[^*]+\*\*)/).entries()) {
   if (index % 2 === 0) {
    node.append(part);
   } else {
    const isCode = part.charCodeAt(0) === 96;
    const inline = document.createElement(isCode ? 'code' : 'strong');
    inline.textContent = isCode ? part.slice(1, -1) : part.slice(2, -2);
    node.append(inline);
   }
  }
}

function renderAgentRulesPreview() {
 // Preview the current draft without saving it.
 renderWorkspaceMarkdown(agentRulesInput.value, agentRulesPreview);
}

function selectAgentRulesMode(preview) {
 // Keep the current draft in the editor when switching views.
 if (preview) renderAgentRulesPreview();
 agentRulesInput.hidden = preview;
 agentRulesPreview.hidden = !preview;
 const toggle = el('toggleAgentRulesMode');
 toggle.title = preview ? '编辑 AGENT.md' : '预览 AGENT.md';
 toggle.setAttribute('aria-label', toggle.title);
 el('agentRulesEditIcon').hidden = !preview;
 el('agentRulesPreviewIcon').hidden = preview;
}

el('toggleAgentRulesMode').onclick = () => selectAgentRulesMode(agentRulesPreview.hidden);

window.loadAgentRules = async () => {
 // Preserve in-progress edits when the author visits another settings tab.
 if (agentRulesBusy || (agentRulesSnapshot && agentRulesInput.value !== agentRulesSnapshot.content)) return;
 agentRulesBusy = true;
 agentRulesInput.readOnly = true;
 agentRulesSave.disabled = true;
 agentRulesStatus.textContent = '';
 try {
  if (location.protocol === 'file:') throw new Error('请通过本地工作台编辑 AGENT.md。');
  agentRulesSnapshot = await creativeRequest('agent-rules');
  agentRulesInput.value = agentRulesSnapshot.content;
  if (!agentRulesPreview.hidden) renderAgentRulesPreview();
 } catch (error) {
  agentRulesStatus.textContent = error.message || '无法读取 AGENT.md。';
 } finally {
  agentRulesInput.readOnly = !agentRulesSnapshot;
  agentRulesSave.disabled = !agentRulesSnapshot;
  agentRulesBusy = false;
 }
};

agentRulesInput.oninput = () => {
 agentRulesStatus.textContent = '';
};

agentRulesForm.onsubmit = async event => {
 // Save against the version shown in this form.
 event.preventDefault();
 if (!agentRulesSnapshot || agentRulesBusy) return;
 agentRulesBusy = true;
 agentRulesSave.disabled = true;
 const content = agentRulesInput.value;
 try {
  agentRulesSnapshot = await creativeRequest('agent-rules', {content, revision: agentRulesSnapshot.revision});
  if (agentRulesInput.value === content) agentRulesInput.value = agentRulesSnapshot.content;
  if (!agentRulesPreview.hidden) renderAgentRulesPreview();
  agentRulesStatus.textContent = '已保存到 AGENT.md。';
 } catch (error) {
  agentRulesStatus.textContent = error.message || '无法保存 AGENT.md。';
 } finally {
  agentRulesBusy = false;
  agentRulesSave.disabled = false;
 }
};

const servicePanel = el('serviceStatusPanel');
const serviceStatusText = el('serviceStatusText');
const restartService = el('restartWorkspaceService');
const stopService = el('stopWorkspaceService');
let serviceRequestBusy = false;
let serviceRestartingUntil = 0;
let servicePreviousPid = null;

async function refreshWorkspaceService() {
 // Poll only while the status page is visible, preserving the rest of the workspace.
 if (serviceRequestBusy || !servicePanel.getClientRects().length) return;
 serviceRequestBusy = true;
 try {
  const state = await creativeRequest('service-status');
  if (serviceRestartingUntil && state.pid === servicePreviousPid) return;
  servicePreviousPid = state.pid;
  serviceRestartingUntil = 0;
  serviceStatusText.textContent = state.activeRuns ? '正在运行 · 创作助手工作中' : '正在运行';
  const metrics = [
   ['监听端口', state.port], ['进程 ID', state.pid],
   ['运行时长', Math.floor(state.uptime / 60) + ' 分 ' + Math.floor(state.uptime % 60) + ' 秒'],
   ['平均 CPU', state.cpuAverage.toFixed(1) + '%（单核为 100%）'],
   ['内存占用', state.workingSet == null ? '不可用' : (state.workingSet / 1048576).toFixed(1) + ' MiB'],
   ['创作任务', state.activeRuns]
  ];
  el('serviceMetrics').replaceChildren(...metrics.flatMap(([label, value]) => {
   const term = document.createElement('dt');
   const detail = document.createElement('dd');
   term.textContent = label;
   detail.textContent = value;
   return [term, detail];
  }));
  restartService.disabled = stopService.disabled = Boolean(state.activeRuns);
 } catch (error) {
  el('serviceMetrics').replaceChildren();
  restartService.disabled = stopService.disabled = true;
  serviceStatusText.textContent = Date.now() < serviceRestartingUntil ? '正在重启…'
   : error.status === 404 ? '当前服务版本尚不支持状态管理。'
   : '本机服务未连接。可用启动脚本重新启动。';
 } finally {
  serviceRequestBusy = false;
 }
}

async function controlWorkspaceService(action) {
 // Explicitly confirm the action that disconnects the workspace.
 if (serviceRequestBusy) return;
 if (action === 'stop' && !window.confirm('关闭本机服务？可以用启动脚本重新打开。')) return;
 serviceRequestBusy = true;
 restartService.disabled = stopService.disabled = true;
 try {
  await creativeRequest('service-' + action, {});
  serviceRestartingUntil = action === 'restart' ? Date.now() + 20000 : 0;
  serviceStatusText.textContent = action === 'restart' ? '正在重启…' : '正在关闭…';
  el('serviceMetrics').replaceChildren();
 } catch (error) {
  serviceStatusText.textContent = error.message || '无法控制本机服务。';
  restartService.disabled = stopService.disabled = false;
 } finally {
  serviceRequestBusy = false;
 }
}

restartService.onclick = () => controlWorkspaceService('restart');
stopService.onclick = () => controlWorkspaceService('stop');
window.loadWorkspaceService = refreshWorkspaceService;
setInterval(refreshWorkspaceService, 3000);

const draftScheduleStatus = el('draftScheduleStatus');

function renderDraftSchedules(items, projectId) {
 // Keep asynchronously loaded results attached to their own project.
 if (currentProject()?.id !== projectId) return;
 const labels = {waiting: '等待运行', running: '运行中', paused: '已暂停',
  stopping: '本轮结束后停止', stopped: '已停止', completed: '已完成'};
 const cadence = {once: '一次', daily: '每日', weekly: '每周'};
 const list = el('draftScheduleList');
 el('legacyDraftSchedules').hidden = items.length === 0;
 list.replaceChildren();
 const finished = items.filter(item => item.state === 'completed').length;
 const attention = items.filter(item => item.state === 'paused').length;
 const active = items.filter(item => ['waiting', 'running', 'stopping'].includes(item.state)).length;
 el('draftScheduleOverview').textContent = `待执行或运行中 ${active} · 已完成 ${finished} · 需处理 ${attention}`;
 for (const item of items) {
  const row = document.createElement('li');
  const timing = item.state === 'waiting' ? ' · ' + new Date(item.due).toLocaleString() : '';
  row.textContent = item.prompt + ' · ' + cadence[item.cadence] + ' · ' +
   labels[item.state] + ' · ' + item.runs + '/' + item.limit + timing;
  if (item.result) {
   const details = document.createElement('details');
   const summary = document.createElement('summary');
   summary.textContent = item.result;
   details.append(summary);
   for (const run of item.history.slice().reverse()) {
    const line = document.createElement('p');
    line.textContent = new Date(run.time).toLocaleString() + ' ' + run.result;
    details.append(line);
   }
   row.append(details);
  }
  const actions = item.state === 'paused' ? (currentProject().locked || currentProject().finished ? ['stop'] : ['resume', 'stop']) :
   ['waiting', 'running'].includes(item.state) ? ['stop'] : [];
  for (const action of actions) {
   const button = document.createElement('button');
   button.type = 'button';
   button.textContent = action === 'resume' ? '继续' : '停止';
   button.addEventListener('click', async () => {
    button.disabled = true;
    try {
     const result = await creativeRequest('draft-schedules', {project: projectId, id: item.id, action});
     renderDraftSchedules(result.items, projectId);
    } catch (error) {
     draftScheduleStatus.textContent = error.message;
    } finally {
     button.disabled = false;
    }
   });
   row.append(' ', button);
  }
  list.append(row);
 }
}

function renderDraftProjectStatus(project) {
 // Preserve the existing deletion lock and show separately whether the work is finished.
 el('draftProjectStatus').textContent = project.finished ? '项目已完结' : project.locked ? '项目已锁定' : '项目进行中';
 el('toggleDraftProjectLock').textContent = project.locked ? '解除锁定' : '锁定项目';
 el('toggleDraftProjectFinished').textContent = project.finished ? '重新开启' : '标记完结';
 window.renderProjectTasks?.();
}

async function changeDraftProjectStatus(key) {
 // Save project state locally, then propagate it to the schedule service.
 const project = currentProject();
 if (!project) return;
 const next = {...project, [key]: !project[key]};
 try {
  const projects = state.projects.map(item => item.id === project.id ? next : item);
  localStorage.setItem(storageKey, JSON.stringify({...state, projects}));
  Object.assign(project, next);
  renderDraftProjectStatus(project);
  await syncCreativeProject(project);
  await window.loadDraftSchedules();
 } catch (error) {
  draftScheduleStatus.textContent = '状态同步未完成：' + error.message;
 }
}
el('toggleDraftProjectLock').onclick = () => changeDraftProjectStatus('locked');
el('toggleDraftProjectFinished').onclick = () => changeDraftProjectStatus('finished');

const serverPublicationProgress = new Map();
window.loadDraftSchedules = async () => {
 const project = currentProject();
 el('legacyDraftSchedules').hidden = true;
 el('draftScheduleList').replaceChildren();
 el('draftScheduleOverview').textContent = '';
 draftScheduleStatus.textContent = '';
 if (!project) return;
 renderDraftProjectStatus(project);
 try {
  const snapshot = await creativeRequest('projects/' + encodeURIComponent(project.id));
  const plan = snapshot.nightlyPlan;
  if (plan?.publicationBook) {
   const prefix = 'fanqie:' + plan.publicationBook + ':';
   const confirmed = new Set((snapshot.agentSteps ?? []).filter(step => step.target?.startsWith(prefix))
    .map(step => Number(step.target.slice(prefix.length)))
    .filter(number => number >= (plan.publishStart ?? plan.start) && number <= plan.publishEnd));
   serverPublicationProgress.set(project.id, confirmed);
  } else {
   serverPublicationProgress.delete(project.id);
  }
  if (currentProject()?.id === project.id && project.tasks === undefined && Array.isArray(snapshot.projectTasks)) {
   project.tasks = snapshot.projectTasks;
   localStorage.setItem(storageKey, JSON.stringify(state));
   window.renderProjectTasks();
  }
  if (currentProject()?.id === project.id) window.renderProjectTasks();
 } catch {
  // An unsynced local project may have no server record yet.
 }
 try {
  const result = await creativeRequest('draft-schedules?project=' + encodeURIComponent(project.id));
  renderDraftSchedules(result.items, project.id);
 } catch (error) {
  draftScheduleStatus.textContent = error.message;
 }
};

const projectTaskForm = el('projectTaskForm');
const activeProjectTasks = new Set();
let taskListProject;
let editingProjectTaskId = '';

function openProjectTaskForm(task = null) {
 // Use one form for adding tasks and adjusting an individual schedule.
 projectTaskForm.reset();
 editingProjectTaskId = task?.id ?? '';
 const {title, goal, unit, interval, enabled} = projectTaskForm.elements;
 if (task) {
  title.value = task.title;
  goal.value = task.goal || 1;
  unit.value = task.unit || (task.kind === 'chapters' ? '章' : '项');
  interval.value = task.intervalHours ?? '';
  enabled.checked = task.enabled !== false;
 }
 projectTaskForm.querySelector('[type=submit]').textContent = task ? '保存' : '添加';
 projectTaskForm.hidden = false;
 title.focus();
}

function taskChapterIds(project) {
 // Count only archived chapters that have passed review.
 return (novelData[project.id]?.prose ?? []).filter(chapter => chapter.content?.trim()
  && ['complete', 'self_reviewed'].includes(chapter.completion)).map(chapter => chapter.id);
}

function isFanqieChapterTask(task, unit) {
 // Recognize the existing publication task separately from writing tasks.
 return unit === '章' && /番茄/.test(task.title) && /提交|发布/.test(task.title);
}

function hasEnabledFanqieTask(tasks = []) {
 // Use the existing task switch as the publication preference.
 return tasks.some(task => task.enabled !== false
  && isFanqieChapterTask(task, task.unit || (task.kind === 'chapters' ? '章' : '项')));
}

function saveProjectTasks(project, tasks) {
 // Apply asynchronous changes to the latest object for the owning project.
 const savedProject = state.projects.find(item => item.id === project.id);
 if (!savedProject) return false;
 try {
  const projects = state.projects.map(item => item.id === savedProject.id ? {...item, tasks} : item);
  localStorage.setItem(storageKey, JSON.stringify({...state, projects}));
  savedProject.tasks = tasks;
  window.scheduleCreativeSync();
  if (currentProject()?.id === savedProject.id) window.renderProjectTasks();
  return true;
 } catch {
  el('projectTaskFeedback').textContent = '任务未保存，请检查浏览器存储。';
  return false;
 }
}

function updateProjectTask(project, id, changes) {
 // Preserve other tasks edited while this run was in flight.
 const latest = state.projects.find(item => item.id === project.id);
 if (!latest?.tasks?.some(task => task.id === id)) return;
 saveProjectTasks(latest, latest.tasks.map(task => task.id === id ? {...task, ...changes} : task));
}

function settleProjectTaskReview(project, steps, applied) {
 // Link an author's review decision to the run that submitted the task output.
 for (const task of project.tasks ?? []) {
  if (!task.awaitingRun || !steps?.some(step => step.runId === task.awaitingRun && step.action === 'draft')) continue;
  const unit = task.unit || (task.kind === 'chapters' ? '章' : '项');
  updateProjectTask(project, task.id, {awaitingRun: '', stateLabel: applied ? '已提交' : '成果已放弃',
   progress: applied && unit !== '章' ? task.goal || 1 : task.progress});
 }
}

async function runProjectTask({task, progress, goal, unit, done}, workbenchTriggeredAt = null) {
 const hosted = workbenchTriggeredAt !== null;
 const publishChapter = isFanqieChapterTask(task, unit);
 const writeChapter = unit === '章' && !publishChapter;
 // Give the assistant the outcome and keep system checks around its submission.
 const project = currentProject();
 if (!project || project.locked || project.finished || task.enabled === false || done || apiBusy) return false;
 return withCreativeProject(async (active, route) => {
  const startedAt = new Date().toISOString();
  const id = crypto.randomUUID().replaceAll('-', '');
  let stateLabel = '未完成';
  let resultText = '';
  let count = progress;
  let started = false;
  try {
   const before = await readCreativeProject(active, route);
   if (before.pending) {
    if (currentProject()?.id === active.id) {
     showAgentReview(active, before);
     setAgentSidebar(true);
     el('projectTaskFeedback').textContent = '请先处理已有待审草案。';
    }
    return false;
   }
   activeProjectTasks.add(task.id);
   updateProjectTask(active, task.id, {startedAt, finishedAt: '', stateLabel: '进行中',
    ...(hosted ? {lastWorkbenchTrigger: workbenchTriggeredAt} : {})});
   started = true;
   if (publishChapter) {
    const receipt = await creativeRequest(route + '/prepare-fanqie-chapter', {revision: before.revision});
    const {volume, chapter, title, status} = receipt.chapter;
    const receipts = [...(task.fanqieReceipts ?? [])];
    if (!receipts.some(item => item.volume === volume && item.chapter === chapter)) {
     receipts.push({volume, chapter, title, status});
     updateProjectTask(active, task.id, {fanqieReceipts: receipts});
    }
    resultText = `番茄已确认${volume}第 ${chapter} 章《${title}》，状态为${status}。`;
    stateLabel = '已提交';
    queueAgentRefresh();
    return true;
   }
   const instruction = [
    `执行项目任务：${task.title}。`,
    writeChapter ? `本轮只处理第 ${progress + 1} 个任务成果，共 ${goal} 章。`
     : `目标 ${goal} ${unit}，当前已完成 ${progress}，尚需 ${goal - progress}。`,
    writeChapter ? '本轮仅写下一章。'
     : '自行核对项目资料、选择步骤并执行。需要修改资料时用创作工具提交草案。只在确已完成目标时调用 finish_turn，状态填 completed，并简述成果；无法完成时填 blocked。'
   ].join('\n');
   const result = await requestAgentTurn(active, route, before, {
    task: instruction, clientTurnId: id, revision: before.revision, singleChapter: writeChapter,
    autoApplySubmissions: hosted,
    projectRules: projectWritingRules(active), profile: modelProfile
   });
   resultText = result.answer || '';
   const updated = await creativeRequest(route);
   if (updated.pending) {
    stateLabel = '待审阅';
    if (currentProject()?.id === active.id) {
     showAgentReview(active, updated);
     setAgentSidebar(true);
     const canAutoApply = hosted && result.completed && result.revision === updated.revision
      && result.steps?.some(step => step.action === 'draft')
      && !result.steps.some(step => step.operation === 'delete')
      && !active.locked && !active.finished
      && active.tasks?.some(item => item.id === task.id && item.enabled !== false);
     const applied = hosted
      ? canAutoApply && await applyAgentReview(active, route, null, true)
      : await applyFinishedAgentTurn(active, route, before, updated, result);
     if (applied) {
      stateLabel = '已提交';
      if (unit !== '章' && result.completed) count = goal;
     }
    }
   } else if (result.completed && result.steps?.some(step => step.taskCompleted === true)) {
    stateLabel = '已提交';
    if (unit !== '章') count = goal;
   }
   return stateLabel === '已提交';
  } catch (error) {
   resultText = error.message;
   stateLabel = '需处理';
   if (!started) el('projectTaskFeedback').textContent = resultText;
   return false;
  } finally {
   if (started) {
    activeProjectTasks.delete(task.id);
    updateProjectTask(active, task.id, {startedAt, finishedAt: new Date().toISOString(),
     stateLabel, resultText, progress: count, awaitingRun: stateLabel === '待审阅' ? id : ''});
   }
  }
 });
}

async function runProjectTaskRounds(row) {
 // Start the next round only after this project's count has advanced.
 const project = currentProject();
 while (row && currentProject()?.id === project?.id && await runProjectTask(row)) {
  const next = projectTaskRows(project).find(item => item.task.id === row.task.id);
  if (!next || next.done || next.progress <= row.progress) break;
  row = next;
 }
}

const projectTaskList = new WorkspaceList(el('projectTaskList'), {
 label: '项目任务',
 afterToolbar: projectTaskForm,
 key: item => item.task.id,
 pageSize: 15,
 showEmptyHeader: true,
 emptyText: '暂无任务',
 search: {label: '搜索任务', match: (item, query) => item.task.title.toLocaleLowerCase().includes(query)},
 filters: [{label: '全部任务'}, {label: '待完成', match: item => item.enabled && !item.done},
  {label: '已完成', match: item => item.done}, {label: '已停用', match: item => !item.enabled}],
 sorts: [{label: '创建顺序'}, {label: '待完成优先', compare: (a, b) => Number(a.done) - Number(b.done)}],
 columns: [
  {label: '任务', value: item => item.task.title},
  {label: '数量', value: item => `${item.goal} ${item.unit}`},
  {label: '启用', render: ({task, enabled}) => {
   const checkbox = document.createElement('input');
   checkbox.type = 'checkbox';
   checkbox.checked = enabled;
   checkbox.disabled = Boolean(currentProject()?.locked || currentProject()?.finished || activeProjectTasks.has(task.id));
   checkbox.setAttribute('aria-label', `启用任务：${task.title}`);
   checkbox.onchange = () => updateProjectTask(currentProject(), task.id, {enabled: checkbox.checked});
   return checkbox;
  }},
  {label: '完成情况', value: item => `${item.progress} / ${item.goal} · ${item.status}`}
 ],
 actions: [{label: '添加任务', icon: 'add', disabled: () => Boolean(currentProject()?.locked || currentProject()?.finished), run: () => {
  if (!projectTaskForm.hidden && !editingProjectTaskId) projectTaskForm.hidden = true;
  else openProjectTaskForm();
 }}],
 rowActions: [{label: '交给助手', run: runProjectTaskRounds}, {label: '编辑任务', run: ({task}) => {
  const project = currentProject();
  if (project && !project.locked && !project.finished && !activeProjectTasks.has(task.id)) openProjectTaskForm(task);
 }}],
 details: {
  title: item => item.task.title,
  content: ({task}) => {
   const text = document.createElement('p');
   text.textContent = [
    task.intervalHours ? '每 ' + task.intervalHours + ' 小时可触发' : '手动执行',
    task.lastWorkbenchTrigger && '上次工作台触发 ' + new Date(task.lastWorkbenchTrigger).toLocaleString(),
    task.startedAt && '开始 ' + new Date(task.startedAt).toLocaleString(),
    task.finishedAt && '结束 ' + new Date(task.finishedAt).toLocaleString(),
    task.resultText
   ].filter(Boolean).join(' · ') || '尚未执行。';
   return text;
  }
 },
 onDelete: items => {
  const project = currentProject();
  if (!project || project.locked || project.finished) return [];
  const ids = new Set(items.map(item => item.task.id).filter(id => !activeProjectTasks.has(id)));
  return saveProjectTasks(project, (project.tasks ?? []).filter(task => !ids.has(task.id))) ? [...ids] : [];
 }
});

function projectTaskRows(project) {
 const chapters = taskChapterIds(project);
 return (project.tasks ?? []).map(task => {
  const unit = task.unit || (task.kind === 'chapters' ? '章' : '项');
  const goal = task.goal || 1;
  const progress = Math.min(goal, isFanqieChapterTask(task, unit) ? new Set([
   ...(task.fanqieReceipts ?? []).map(receipt => Number(receipt.chapter)),
   ...(serverPublicationProgress.get(project.id) ?? [])
  ]).size
   : unit === '章' ? chapters.filter(id => !(task.baseline ?? []).includes(id)).length
    : task.progress ?? (task.done ? goal : 0));
  const done = progress >= goal;
  const enabled = task.enabled !== false;
  const status = activeProjectTasks.has(task.id) ? '进行中' : !enabled ? '已停用' :
   done ? '已完成' : task.stateLabel === '进行中' ? '执行中断' : task.stateLabel || '待执行';
  return {task, unit, goal, progress, done, enabled, status};
 });
}

window.renderProjectTasks = () => {
 const project = currentProject();
 if (!project) return;
 const tasks = projectTaskRows(project);
 const open = tasks.filter(item => item.enabled && !item.done).length;
 const done = tasks.filter(item => item.done).length;
 el('projectTaskOverview').textContent = tasks.length ? `待完成 ${open} · 已完成 ${done}` : '';
 const changed = taskListProject !== project.id;
 if (changed || project.locked || project.finished) projectTaskForm.hidden = true;
 taskListProject = project.id;
 projectTaskList.setItems(tasks, changed);
};

projectTaskForm.onsubmit = event => {
 event.preventDefault();
 const project = currentProject();
 if (!project || project.locked || project.finished) return;
 const {title, goal, unit, interval, enabled} = projectTaskForm.elements;
 if (!title.value.trim() || !unit.value.trim()) return;
 const existing = (project.tasks ?? []).find(task => task.id === editingProjectTaskId);
 const task = {...(existing ?? {id: crypto.randomUUID(), progress: 0, baseline: taskChapterIds(project)}),
  title: title.value.trim(), goal: goal.valueAsNumber, unit: unit.value.trim(),
  enabled: enabled.checked, intervalHours: interval.value ? interval.valueAsNumber : null};
 const tasks = existing ? project.tasks.map(item => item.id === existing.id ? task : item)
  : [...(project.tasks ?? []), task];
 el('projectTaskFeedback').textContent = '';
 if (saveProjectTasks(project, tasks)) {
  editingProjectTaskId = '';
  projectTaskForm.reset();
  projectTaskForm.hidden = true;
 }
};

const taskTriggerToleranceMs = 60_000;

function taskIsDue({task, enabled, done}, workbenchTriggeredAt) {
 // Use the workbench trigger for both ends of the interval, with one minute of tolerance.
 if (!enabled || done || !(task.intervalHours > 0)) return false;
 const last = task.lastWorkbenchTrigger;
 return !last || workbenchTriggeredAt >= last + task.intervalHours * 3600000 - taskTriggerToleranceMs;
}

async function runProjectTaskHosting(workbenchTriggeredAt) {
 // Scan all projects in this profile. A blocked project must not block the others.
 if (apiBusy) return;
 const previousId = currentProject()?.id;
 const projects = state.projects.map(project => project.id);
 let selectedByHost = previousId;
 try {
  for (const projectId of projects) {
   if (currentProject()?.id !== selectedByHost || apiBusy) return;
   const project = state.projects.find(item => item.id === projectId);
   if (!project || project.locked || project.finished) continue;
   const due = projectTaskRows(project).filter(row => taskIsDue(row, workbenchTriggeredAt));
   if (!due.length) continue;
   if (projectId !== selectedByHost) switchProject(projectId);
   selectedByHost = projectId;
   let blocked = false;
   for (const row of due) {
    while (currentProject()?.id === projectId && !project.locked && !project.finished) {
     const next = projectTaskRows(project).find(item => item.task.id === row.task.id);
     if (!next || !next.enabled || next.done || !(next.task.intervalHours > 0)) break;
     if (!await runProjectTask(next, workbenchTriggeredAt)) {
      blocked = true;
      break;
     }
     const updated = projectTaskRows(project).find(item => item.task.id === next.task.id);
     if (updated && !updated.done && updated.progress <= next.progress) break;
    }
    if (blocked || currentProject()?.id !== projectId) break;
   }
  }
 } finally {
  if (previousId && selectedByHost !== previousId && currentProject()?.id === selectedByHost) {
   switchProject(previousId);
  }
 }
}

const taskTrigger = new URL(location.href);
if (taskTrigger.searchParams.get('runProjectTasks') === '1') {
 const workbenchTriggeredAt = Date.now();
 taskTrigger.searchParams.delete('runProjectTasks');
 history.replaceState(history.state, '', taskTrigger);
 window.addEventListener('load', () => {
  if (!navigator.locks) return;
  void navigator.locks.request('wal-project-task-hosting', {ifAvailable: true}, lock => {
   if (lock) return runProjectTaskHosting(workbenchTriggeredAt);
  });
 }, {once: true});
}

const chapterFeedbackForm = el('chapterFeedbackForm');
const chapterFeedbackToggle = el('toggleChapterFeedback');
const chapterFeedbackDrafts = new Map();
let chapterFeedbackTarget = null;

window.setChapterFeedbackTarget = chapter => {
 // Keep unsent feedback attached to its original chapter while navigating.
 const project = currentProject();
 const key = chapter && project ? project.id + '/' + chapter.id : '';
 if (key === (chapterFeedbackTarget?.key ?? '')) return;
 chapterFeedbackTarget = key ? {key, projectId: project.id, chapterId: chapter.id} : null;
 chapterFeedbackForm.hidden = true;
 chapterFeedbackToggle.setAttribute('aria-expanded', 'false');
 chapterFeedbackForm.elements.feedback.value = chapterFeedbackDrafts.get(key) ?? '';
 el('chapterFeedbackStatus').textContent = '';
};

chapterFeedbackToggle.onclick = () => {
 chapterFeedbackForm.hidden = !chapterFeedbackForm.hidden;
 chapterFeedbackToggle.setAttribute('aria-expanded', String(!chapterFeedbackForm.hidden));
 if (!chapterFeedbackForm.hidden) chapterFeedbackForm.elements.feedback.focus();
};
chapterFeedbackForm.elements.feedback.oninput = event => {
 if (chapterFeedbackTarget) chapterFeedbackDrafts.set(chapterFeedbackTarget.key, event.target.value);
};
chapterFeedbackForm.onsubmit = async event => {
 event.preventDefault();
 const target = chapterFeedbackTarget;
 const input = chapterFeedbackForm.elements.feedback;
 const text = input.value.trim();
 if (!target || !text) return;
 const submit = chapterFeedbackForm.querySelector('[type=submit]');
 submit.disabled = true;
 el('chapterFeedbackStatus').textContent = '正在保存…';
 try {
  const saved = await creativeRequest('projects/' + encodeURIComponent(target.projectId) + '/save-notes',
   {chapterId: target.chapterId, text});
  if (chapterFeedbackDrafts.get(target.key)?.trim() === text) chapterFeedbackDrafts.delete(target.key);
  if (chapterFeedbackTarget === target) {
   if (input.value.trim() === text) input.value = '';
   el('chapterFeedbackStatus').textContent = saved.duplicate ? '已收集过这条建议。' : '已收集，供下次续写使用。';
  }
 } catch (error) {
  if (chapterFeedbackTarget === target) el('chapterFeedbackStatus').textContent = error.message;
 } finally {
  submit.disabled = false;
 }
};

const projectNotesForm = el('projectNotesForm');
const projectNoteDrafts = new Map();

function displayProjectNotes(project, notes) {
 // Track the server version independently of the author's local rules.
 if (currentProject()?.id !== project.id) return;
 const text = notes.map(note => note.text.replace(/\s*\r?\n\s*/g, ' ')).join('\n');
 projectNoteDrafts.set(project.id, {ids: notes.map(note => note.id), text, dirty: false});
 projectNotesForm.elements.notes.value = text;
 projectNotesForm.elements.notes.disabled = false;
 projectNotesForm.querySelector('[type=submit]').disabled = true;
 el('projectNotesStatus').textContent = '';
}

window.loadProjectNotes = async () => {
 const project = currentProject();
 if (!project) return;
 const draft = projectNoteDrafts.get(project.id);
 const input = projectNotesForm.elements.notes;
 input.value = draft?.text ?? '';
 input.disabled = !draft;
 projectNotesForm.querySelector('[type=submit]').disabled = !draft?.dirty;
 el('projectNotesStatus').textContent = draft?.dirty ? '有未保存的编辑。' : '正在读取…';
 if (draft?.dirty) return;
 try {
  const snapshot = await readCreativeProject(project, 'projects/' + encodeURIComponent(project.id));
  if (!projectNoteDrafts.get(project.id)?.dirty) displayProjectNotes(project, snapshot.projectNotes ?? []);
 } catch (error) {
  if (currentProject()?.id === project.id) el('projectNotesStatus').textContent = error.message;
 }
};

projectNotesForm.elements.notes.oninput = event => {
 const project = currentProject();
 const draft = projectNoteDrafts.get(project?.id);
 if (!draft) return;
 draft.text = event.target.value;
 draft.dirty = true;
 projectNotesForm.querySelector('[type=submit]').disabled = false;
 el('projectNotesStatus').textContent = '';
};

projectNotesForm.onsubmit = async event => {
 event.preventDefault();
 const project = currentProject();
 const draft = projectNoteDrafts.get(project?.id);
 if (!draft?.dirty) return;
 const button = projectNotesForm.querySelector('[type=submit]');
 const input = projectNotesForm.elements.notes;
 button.disabled = true;
 input.readOnly = true;
 try {
  const route = 'projects/' + encodeURIComponent(project.id);
  const result = await creativeRequest(route + '/save-notes', {baseIds: draft.ids, text: draft.text});
  projectNoteDrafts.delete(project.id);
  if (currentProject()?.id === project.id) {
   displayProjectNotes(project, result.projectNotes);
   el('projectNotesStatus').textContent = '已保存。';
  }
 } catch (error) {
  if (currentProject()?.id === project.id) {
   el('projectNotesStatus').textContent = error.message;
   button.disabled = false;
  }
 } finally {
  input.readOnly = false;
 }
};

const fanqieLoginForm = el('fanqieLoginForm');
const fanqieLoginStatus = el('fanqieLoginStatus');
const checkFanqieSession = el('checkFanqieSession');
const useSavedFanqieLogin = el('useSavedFanqieLogin');

function showFanqieLoginResult(result) {
 fanqieLoginStatus.textContent = result.message;
 useSavedFanqieLogin.hidden = !result.saved || result.state === 'signed_in';
}

async function requestFanqieLogin(body) {
 // Send the credentials once through the local workbench API.
 const submit = fanqieLoginForm.querySelector('[type=submit]');
 submit.disabled = checkFanqieSession.disabled = useSavedFanqieLogin.disabled = true;
 fanqieLoginStatus.textContent = body.action === 'status' ? '正在检查会话…' : '正在登录…';
 try {
  const result = await creativeRequest('fanqie-login', body);
  showFanqieLoginResult(result);
 } catch (error) {
  fanqieLoginStatus.textContent = error.message;
 } finally {
  submit.disabled = checkFanqieSession.disabled = useSavedFanqieLogin.disabled = false;
 }
}

window.checkFanqieSession = () => {
 if (!checkFanqieSession.disabled) return requestFanqieLogin({action: 'status'});
};
checkFanqieSession.onclick = window.checkFanqieSession;
useSavedFanqieLogin.onclick = () => requestFanqieLogin({action: 'use-saved'});
fanqieLoginForm.onsubmit = event => {
 event.preventDefault();
 const {account, password, consent} = fanqieLoginForm.elements;
 const body = {action: 'login', account: account.value, password: password.value, consent: consent.checked};
 password.value = '';
 return requestFanqieLogin(body);
};

const openFanqieVerification = el('openFanqieVerification');
const fanqieVerificationDialog = el('fanqieVerificationDialog');
const fanqieVerificationFrame = el('fanqieVerificationFrame');
const fanqieVerificationStatus = el('fanqieVerificationStatus');
const finishFanqieVerification = el('finishFanqieVerification');
let fanqieVerification = null;

function applyFanqieFrame(session, result) {
 // Use the actual viewport for both the displayed image and pointer input.
 session.frameTag = result.frameTag;
 session.width = result.width ?? session.width ?? 1200;
 session.height = result.height ?? session.height ?? 900;
 if (!result.frame) return;
 fanqieVerificationFrame.width = session.width;
 fanqieVerificationFrame.height = session.height;
 fanqieVerificationFrame.style.setProperty('--fanqie-frame-ratio', session.width / session.height);
 fanqieVerificationFrame.src = 'data:' + (result.mime === 'image/png' ? 'image/png' : 'image/jpeg') +
  ';base64,' + result.frame;
}

function completeFanqieVerification(session) {
 // The server profile is the authority for login success.
 if (fanqieVerification !== session) return;
 clearTimeout(session.timer);
 fanqieVerification = null;
 fanqieVerificationDialog.close();
 fanqieLoginStatus.textContent = '已登录番茄作家后台，会话已保留。';
 useSavedFanqieLogin.hidden = true;
}

async function reconcileClosedFanqieVerification(session) {
 // The remote window may close after the login state has already been persisted.
 if (fanqieVerification !== session) return;
 const result = await creativeRequest('fanqie-login', {action: 'status'});
 if (fanqieVerification !== session) return;
 if (result.state === 'signed_in') completeFanqieVerification(session);
 else fanqieVerificationStatus.textContent = '验证窗口已关闭。' + result.message;
}

async function pollFanqieFrame(session) {
 // Poll sequentially and discard responses from a closed window.
 if (fanqieVerification !== session || session.finishing) return;
 try {
  const result = await creativeRequest('fanqie-login', {action: 'verify-frame', handle: session.handle, frameTag: session.frameTag});
  if (fanqieVerification === session) applyFanqieFrame(session, result);
 } catch (error) {
  if (error.status === 410) {
   if (!session.finishing) {
    try {
     await reconcileClosedFanqieVerification(session);
    } catch (statusError) {
     if (fanqieVerification === session) fanqieVerificationStatus.textContent = statusError.message;
    }
   }
   return;
  }
  if (fanqieVerification === session) fanqieVerificationStatus.textContent = error.message;
 }
 if (fanqieVerification === session) session.timer = setTimeout(() => pollFanqieFrame(session), 550);
}

function showFanqieWindow(result, title, message, verification = false) {
 // Reuse the same remote browser controls for verification and publishing forms.
 const session = {handle: result.handle, queue: Promise.resolve(), timer: null, dragging: false};
 fanqieVerification = session;
 applyFanqieFrame(session, result);
 el('fanqieVerificationTitle').textContent = title;
 finishFanqieVerification.hidden = !verification;
 fanqieVerificationStatus.textContent = message;
 fanqieLoginStatus.textContent = '';
 fanqieVerificationDialog.showModal();
 fanqieVerificationFrame.focus();
 void pollFanqieFrame(session);
}

async function openFanqieWindow(book = null) {
 openFanqieVerification.disabled = true;
 fanqieLoginStatus.textContent = '正在打开远程验证窗口…';
 try {
  const result = await creativeRequest('fanqie-login',
   book ? {action: 'verify-open-book', book} : {action: 'verify-open'});
  if (book && result.state === 'existing') return result;
  showFanqieWindow(result, book ? '番茄创建作品' : '番茄人工验证', book
   ? '已填入书籍资料。请在番茄页面核对，并补全平台选项。'
   : '请在画面里完成登录，再点「完成验证」。', !book);
  return true;
 } catch (error) {
  if (book) throw error;
  fanqieLoginStatus.textContent = error.message;
  return false;
 } finally {
  openFanqieVerification.disabled = false;
 }
}
openFanqieVerification.onclick = () => openFanqieWindow();

function sendFanqieInput(input) {
 // Serialize input so a drag or key sequence reaches the page in order.
 const session = fanqieVerification;
 if (!session || session.finishing) return;
 session.queue = session.queue.then(async () => {
  if (fanqieVerification !== session) return;
  try {
   await creativeRequest('fanqie-login', {action: 'verify-input', handle: session.handle, ...input});
  } catch (error) {
   if (fanqieVerification === session) fanqieVerificationStatus.textContent = error.message;
  }
 });
}

function fanqiePointerInput(event, type) {
 // Translate image coordinates back to the Chromium viewport.
 const {width, height} = fanqieVerification;
 const bounds = fanqieVerificationFrame.getBoundingClientRect();
 sendFanqieInput({event: type,
  x: Math.max(0, Math.min(width - 1, Math.floor((event.clientX - bounds.left) * width / bounds.width))),
  y: Math.max(0, Math.min(height - 1, Math.floor((event.clientY - bounds.top) * height / bounds.height)))});
}

fanqieVerificationFrame.onpointerdown = event => {
 if (!fanqieVerification || event.button !== 0) return;
 event.preventDefault();
 fanqieVerificationFrame.focus();
 fanqieVerificationFrame.setPointerCapture(event.pointerId);
 fanqieVerification.dragging = true;
 fanqieVerification.lastMove = 0;
 fanqiePointerInput(event, 'down');
};
fanqieVerificationFrame.onpointermove = event => {
 const session = fanqieVerification;
 const now = Date.now();
 if (!session?.dragging || now - session.lastMove < 100) return;
 session.lastMove = now;
 fanqiePointerInput(event, 'move');
};
fanqieVerificationFrame.onpointerup = fanqieVerificationFrame.onpointercancel = event => {
 if (!fanqieVerification?.dragging) return;
 fanqieVerification.dragging = false;
 fanqiePointerInput(event, 'up');
};
fanqieVerificationFrame.onkeydown = event => {
 // Keep Escape as the dialog close shortcut. Send ordinary typing remotely.
 if (event.isComposing || event.altKey || event.metaKey) return;
 if (event.ctrlKey && event.key.toLowerCase() === 'a') {
  event.preventDefault();
  sendFanqieInput({event: 'key', key: 'Control+a'});
 } else if (!event.ctrlKey && event.key.length === 1) {
  event.preventDefault();
  sendFanqieInput({event: 'text', text: event.key});
 } else if (!event.ctrlKey && ['Backspace', 'Delete', 'Enter', 'Tab', 'Home', 'End',
  'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight'].includes(event.key)) {
  event.preventDefault();
  sendFanqieInput({event: 'key', key: event.key});
 }
};
fanqieVerificationFrame.onpaste = event => {
 const text = event.clipboardData?.getData('text/plain');
 if (!text || text.length > 1000) return;
 event.preventDefault();
 sendFanqieInput({event: 'text', text});
};

finishFanqieVerification.onclick = async () => {
 const session = fanqieVerification;
 if (!session || session.finishing) return;
 session.finishing = true;
 finishFanqieVerification.disabled = true;
 clearTimeout(session.timer);
 try {
  await session.queue;
  await creativeRequest('fanqie-login', {action: 'verify-finish', handle: session.handle});
  completeFanqieVerification(session);
 } catch (error) {
  if (fanqieVerification === session) {
   session.finishing = false;
   if (error.status === 410) {
    try {
     await reconcileClosedFanqieVerification(session);
    } catch (statusError) {
     if (fanqieVerification === session) fanqieVerificationStatus.textContent = statusError.message;
    }
   } else {
    fanqieVerificationStatus.textContent = error.message;
    void pollFanqieFrame(session);
   }
  }
 } finally {
  finishFanqieVerification.disabled = false;
 }
};
el('closeFanqieVerification').onclick = () => fanqieVerificationDialog.close();
fanqieVerificationDialog.onclose = () => {
 const session = fanqieVerification;
 fanqieVerification = null;
 fanqieVerificationFrame.removeAttribute('src');
 if (!session) return;
 clearTimeout(session.timer);
 void creativeRequest('fanqie-login', {action: 'verify-close', handle: session.handle})
  .catch(error => {
   if (!fanqieVerification && error.status !== 410) fanqieLoginStatus.textContent = error.message;
  });
};

const projectBookForm = el('projectBookForm');
const projectBookStatus = el('projectBookStatus');
const projectBookFields = ['title', 'lead', 'secondLead', 'introduction', 'mode', 'audience', 'category', 'tags'];
const projectBookDrafts = new Map();

function bookFormValues() {
 // Read the displayed form without including model or account settings.
 return Object.fromEntries(projectBookFields.map(key => [key, projectBookForm.elements[key].value.trim()]));
}

function displayProjectBook(draft) {
 // Restore edits when the author switches between projects.
 for (const key of projectBookFields) projectBookForm.elements[key].value = draft?.book?.[key] ?? (key === 'mode' ? '半连载模式' : '');
}

window.loadProjectBook = async () => {
 const project = currentProject();
 if (!project) return;
 const existing = projectBookDrafts.get(project.id);
 displayProjectBook(existing);
 projectBookStatus.textContent = '';
 if (existing?.dirty) return;
 try {
  const snapshot = await readCreativeProject(project, 'projects/' + encodeURIComponent(project.id));
  if (currentProject()?.id !== project.id || projectBookDrafts.get(project.id)?.dirty) return;
  const base = snapshot.bookRecord ?? null;
  const draft = {base, book: base ?? {}, dirty: false};
  projectBookDrafts.set(project.id, draft);
  displayProjectBook(draft);
 } catch (error) {
  if (currentProject()?.id === project.id) projectBookStatus.textContent = error.message;
 }
};

projectBookForm.oninput = () => {
 const project = currentProject();
 if (!project) return;
 const base = projectBookDrafts.get(project.id)?.base ?? null;
 projectBookDrafts.set(project.id, {base, book: bookFormValues(), dirty: true});
};

async function bookAction(button, action) {
 // Bind asynchronous operations to the project that opened the form.
 const project = currentProject();
 if (!project) return;
 button.disabled = true;
 projectBookStatus.textContent = '';
 try {
  await action(project, 'projects/' + encodeURIComponent(project.id));
 } catch (error) {
  if (currentProject()?.id === project.id) projectBookStatus.textContent = error.message;
 } finally {
  button.disabled = false;
 }
}

projectBookForm.onsubmit = event => {
 event.preventDefault();
 return bookAction(event.submitter, async (project, route) => {
  const bookRecord = bookFormValues();
  const draft = projectBookDrafts.get(project.id);
  const result = await creativeRequest(route + '/book-record', {bookRecord, base: draft?.base ?? null});
  const latest = projectBookDrafts.get(project.id);
  const stillEditing = latest && JSON.stringify(latest.book) !== JSON.stringify(bookRecord);
  projectBookDrafts.set(project.id, {base: result.bookRecord,
   book: stillEditing ? latest.book : result.bookRecord, dirty: Boolean(stillEditing)});
  if (currentProject()?.id === project.id) projectBookStatus.textContent = '已保存到当前项目。';
 });
};

async function prepareProjectBook(project, route, current, base, sync = true, original = current) {
 // Save the book record before opening the platform form and preserve concurrent edits.
 if (currentProject()?.id === project.id) projectBookStatus.textContent = '正在补齐资料并检查番茄作品…';
 const result = await creativeRequest(route + '/prepare-book', {current, base, profile: modelProfile});
 const latest = projectBookDrafts.get(project.id);
 const stillEditing = latest?.dirty && JSON.stringify(latest.book) !== JSON.stringify(original);
 const draft = {base: result.bookRecord, book: stillEditing ? latest.book : result.bookRecord,
  dirty: Boolean(stillEditing)};
 projectBookDrafts.set(project.id, draft);
 if (currentProject()?.id !== project.id) return '书籍资料已保存到原项目。切回该项目后可继续同步番茄。';
 if (stillEditing) {
  projectBookStatus.textContent = '保留了你刚输入的内容，请核对后重试。';
  return projectBookStatus.textContent;
 }
 displayProjectBook(draft);
 projectBookStatus.textContent = '书籍资料已保存。';
 if (!sync) return '已保存书籍资料，书名为《' + result.bookRecord.title + '》。';
 const opened = await openFanqieWindow(result.bookRecord);
 return opened?.state === 'existing' ? opened.message : '已保存书籍资料并填写番茄创建作品表单。请核对后点击番茄页面的「立即创建」。';
}

el('prepareFanqieBook').onclick = event => bookAction(event.currentTarget, async (project, route) => {
 const current = bookFormValues();
 const base = projectBookDrafts.get(project.id)?.base ?? null;
 await syncCreativeProject(project);
 const message = await prepareProjectBook(project, route, current, base);
 if (currentProject()?.id === project.id) projectBookStatus.textContent = message;
});
