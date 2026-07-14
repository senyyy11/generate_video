const form = document.querySelector('#form');
const result = document.querySelector('#result');
const stageNames = {
  queued: '等待执行', locating_email: '读取 QQ 邮箱', fallback_gmail: 'QQ 读取失败，转向 Gmail',
  matching_title: '匹配新闻名称', web_research: '联网研究', validating: '验证来源',
  completed: '研究完成', ambiguous_match: '需要确认', failed: '运行失败',
};

let currentTaskId = null;
let currentDocument = null;
let currentPlan = null;
let currentMode = 'full';
let loadedResearchTask = null;
let cleanupItems = [];
let cleanupInitialScan = true;

function json(value) { return JSON.stringify(value, null, 2); }
function sleep(ms) { return new Promise(resolve => setTimeout(resolve, ms)); }
function formatBytes(value) {
  if (!value) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB'];
  const index = Math.min(units.length - 1, Math.floor(Math.log(value) / Math.log(1024)));
  return `${(value / (1024 ** index)).toFixed(index ? 1 : 0)} ${units[index]}`;
}

async function api(url, options = {}) {
  const response = await fetch(url, options);
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = Array.isArray(payload.detail)
      ? payload.detail.map(item => item.msg || json(item)).join('；')
      : (typeof payload.detail === 'object' ? json(payload.detail) : payload.detail);
    throw new Error(detail || `请求失败（HTTP ${response.status}）`);
  }
  return payload;
}

function setStep(step) {
  const order = ['research', 'document', 'full', 'concise', 'video'];
  const current = order.indexOf(step);
  document.querySelectorAll('.steps span').forEach((node, index) => {
    node.classList.toggle('active', index === current);
    node.classList.toggle('done', index < current);
  });
}

async function health() {
  try {
    const data = await api('/api/health');
    const notices = [];
    if (!data.qq_mail_configured) notices.push('请配置 QQ 邮箱地址和授权码。');
    if (!data.gmail_configured) notices.push('Gmail 后备邮箱尚未配置。');
    if (!data.openrouter_configured) notices.push('请配置 OPENROUTER_API_KEY。');
    if (!data.video_configured) notices.push('视频模型尚未配置；研究和脚本编辑仍可正常使用。');
    document.querySelector('#setup').textContent = notices.join(' ');
  } catch (error) {
    document.querySelector('#setup').textContent = error.message;
  }
}

async function loadHistory() {
  const container = document.querySelector('#history-list');
  try {
    const tasks = await api('/api/research/recent?limit=20');
    container.replaceChildren(...tasks.map(task => {
      const card = document.createElement('div'); card.className = 'history-item';
      const text = document.createElement('div');
      const title = document.createElement('strong'); title.textContent = task.requested_title;
      const meta = document.createElement('small');
      const workflow = task.video_status === 'completed' ? '视频已完成'
        : task.video_status === 'failed' ? '视频中断'
        : task.workflow_stage === 'concise_plan_ready' ? '精简脚本已保存'
        : task.video_plan_path ? '场景脚本已保存'
        : task.status === 'completed' ? '研究文档已保存' : (stageNames[task.stage] || task.stage);
      meta.textContent = `${task.requested_date} · v${String(task.version).padStart(3, '0')} · ${workflow}`;
      text.append(title, meta);
      const button = document.createElement('button'); button.type = 'button'; button.className = 'secondary';
      button.textContent = '继续此任务';
      button.addEventListener('click', () => resumeSavedTask(task.id, button));
      card.append(text, button); return card;
    }));
    if (!tasks.length) container.textContent = '尚无本地任务。';
  } catch (error) {
    container.textContent = `读取历史任务失败：${error.message}`;
  }
}

async function resumeSavedTask(taskId, button) {
  button.disabled = true;
  try {
    const task = await api(`/api/research/${taskId}`);
    form.date.value = task.requested_date;
    form.title.value = task.requested_title;
    currentTaskId = task.id;
    result.classList.remove('hidden');
    hideAfterResearch();
    setResearchStatus(task);
    if (task.status !== 'completed') {
      setStep('research');
      if (!['failed', 'needs_input'].includes(task.status)) await pollResearch(task.id);
      return;
    }
    await loadResearchDocument(task.id);
    await restoreSavedWorkflow(task);
  } catch (error) {
    alert(error.message);
  } finally {
    button.disabled = false;
  }
}

async function restoreSavedWorkflow(task) {
  let plan = null;
  let mode = task.workflow_stage === 'concise_plan_ready' ? 'concise' : (task.video_script_mode || 'full');
  if (task.video_plan_path) {
    try { plan = await api(`/api/research/${task.id}/video/plan/${mode}`); }
    catch (error) {
      if (mode !== 'full') {
        mode = 'full';
        try { plan = await api(`/api/research/${task.id}/video/plan/full`); } catch (_) { plan = null; }
      }
    }
  }
  if (plan) showPlan(plan, mode);
  if (task.video_status === 'completed') {
    showVideoProgress('视频已生成并保存在当前项目。', 100, 'video');
    document.querySelector('#video-result').replaceChildren(link(`/api/research/${task.id}/video/file`, '查看或保存最终视频'));
  } else if (['failed', 'generating'].includes(task.video_status)) {
    await showVideoRecovery(task);
  }
}

async function showVideoRecovery(task) {
  const recovery = await api(`/api/research/${task.id}/video/recovery`);
  showVideoProgress(task.video_error || '视频任务在服务重启前尚未完成。', task.video_progress || 0, 'video');
  const resultBox = document.querySelector('#video-result');
  const notice = document.createElement('p');
  notice.textContent = recovery.resumable_remote_jobs
    ? `发现 ${recovery.resumable_remote_jobs} 个已提交的远端场景任务，可以继续轮询，不会重复提交这些场景。`
    : '没有找到可恢复的远端任务 ID；继续操作会从已保存脚本重新提交，可能产生新的费用。';
  const button = document.createElement('button'); button.type = 'button';
  button.textContent = recovery.resumable_remote_jobs ? '继续轮询视频任务' : '从已保存脚本重新生成';
  button.className = recovery.resumable_remote_jobs ? 'secondary' : 'danger';
  button.addEventListener('click', async () => {
    if (recovery.requires_new_submission && !confirm('没有可恢复的远端任务 ID，继续会创建新的付费视频任务。确认继续吗？')) return;
    button.disabled = true;
    try {
      await api(`/api/research/${task.id}/video/resume`, {method: 'POST'});
      showVideoProgress('正在恢复视频任务并继续处理……', task.video_progress || 1, 'video');
      await pollWorkflow('video');
    } catch (error) { alert(error.message); button.disabled = false; }
  });
  resultBox.replaceChildren(notice, button);
}

document.querySelector('#refresh-history').addEventListener('click', loadHistory);

function showPage(page) {
  const cleanupPage = page === 'cleanup';
  document.querySelector('#main-page').classList.toggle('hidden', cleanupPage);
  document.querySelector('#cleanup-page').classList.toggle('hidden', !cleanupPage);
  document.querySelector('#show-main-page').classList.toggle('secondary', cleanupPage);
  document.querySelector('#show-cleanup-page').classList.toggle('secondary', !cleanupPage);
  window.scrollTo({top: 0, behavior: 'smooth'});
}

async function loadCleanup(openWhenNeeded = false) {
  const list = document.querySelector('#cleanup-list');
  try {
    const data = await api('/api/cleanup/candidates');
    cleanupItems = data.items || [];
    const count = document.querySelector('#cleanup-count');
    count.textContent = cleanupItems.length;
    count.classList.toggle('hidden', !cleanupItems.length);
    document.querySelector('#cleanup-summary').textContent = cleanupItems.length
      ? `发现 ${cleanupItems.length} 个超过 ${data.retention_days} 天未更新的版本，共 ${formatBytes(data.total_size_bytes)}。默认全部勾选，请取消不希望删除的项目。`
      : `当前没有超过 ${data.retention_days} 天未更新的数据。`;
    document.querySelector('#cleanup-select-all').checked = true;
    document.querySelector('.cleanup-select-all').classList.toggle('hidden', !cleanupItems.length);
    document.querySelector('#delete-selected').classList.toggle('hidden', !cleanupItems.length);
    list.replaceChildren(...cleanupItems.map(item => {
      const card = document.createElement('label'); card.className = 'cleanup-item';
      const checkbox = document.createElement('input'); checkbox.type = 'checkbox';
      checkbox.checked = true; checkbox.value = item.id; checkbox.className = 'cleanup-checkbox';
      checkbox.addEventListener('change', syncCleanupSelectAll);
      const body = document.createElement('div');
      const title = document.createElement('strong'); title.textContent = item.title;
      const meta = document.createElement('small');
      meta.textContent = `${item.requested_date} · v${String(item.version).padStart(3, '0')} · 最后更新 ${new Date(item.last_updated).toLocaleString()} · ${formatBytes(item.size_bytes)}`;
      const categories = document.createElement('span');
      categories.textContent = item.categories.includes('videos') && item.categories.includes('research')
        ? '研究文件 + 视频文件' : item.categories.includes('videos') ? '视频文件' : '研究文件';
      const paths = document.createElement('code'); paths.textContent = item.paths.join('\n');
      body.append(title, meta, categories, paths); card.append(checkbox, body); return card;
    }));
    if (openWhenNeeded && cleanupInitialScan && cleanupItems.length) showPage('cleanup');
    cleanupInitialScan = false;
  } catch (error) {
    list.textContent = `扫描清理项失败：${error.message}`;
  }
}

function syncCleanupSelectAll() {
  const boxes = [...document.querySelectorAll('.cleanup-checkbox')];
  document.querySelector('#cleanup-select-all').checked = boxes.length > 0 && boxes.every(box => box.checked);
}

document.querySelector('#cleanup-select-all').addEventListener('change', event => {
  document.querySelectorAll('.cleanup-checkbox').forEach(box => { box.checked = event.target.checked; });
});
document.querySelector('#show-main-page').addEventListener('click', () => showPage('main'));
document.querySelector('#show-cleanup-page').addEventListener('click', async () => {
  await loadCleanup(false); showPage('cleanup');
});
document.querySelector('#refresh-cleanup').addEventListener('click', () => loadCleanup(false));
document.querySelector('#delete-selected').addEventListener('click', async () => {
  const selected = [...document.querySelectorAll('.cleanup-checkbox:checked')].map(box => box.value);
  if (!selected.length) { alert('请至少勾选一项要删除的内容。'); return; }
  const selectedItems = cleanupItems.filter(item => selected.includes(item.id));
  const size = selectedItems.reduce((sum, item) => sum + item.size_bytes, 0);
  if (!confirm(`将永久删除 ${selected.length} 个版本（约 ${formatBytes(size)}）。未勾选内容会保留。确认删除吗？`)) return;
  const button = document.querySelector('#delete-selected'); button.disabled = true;
  try {
    const result = await api('/api/cleanup/delete', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({candidate_ids: selected}),
    });
    alert(`已删除 ${result.deleted_count} 个版本，释放约 ${formatBytes(result.freed_bytes)}。`);
    await Promise.all([loadCleanup(false), loadHistory()]);
  } catch (error) { alert(error.message); }
  finally { button.disabled = false; }
});

form.addEventListener('submit', async event => {
  event.preventDefault();
  const button = form.querySelector('button');
  button.disabled = true;
  result.classList.remove('hidden');
  hideAfterResearch();
  setStep('research');
  setResearchStatus({stage: 'queued', progress: 0, status: 'queued'});
  try {
    const task = await api('/api/research', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({date: form.date.value, title: form.title.value, force_refresh: document.querySelector('#force').checked}),
    });
    currentTaskId = task.id;
    setResearchStatus(task);
    if (!task.reused && !['completed', 'failed', 'needs_input'].includes(task.status)) await pollResearch(task.id);
    else if (task.status === 'completed') await loadResearchDocument(task.id);
  } catch (error) {
    setResearchStatus({stage: 'failed', progress: 100, status: 'failed', error: error.message});
  } finally {
    button.disabled = false;
  }
});

async function pollResearch(id) {
  while (true) {
    await sleep(1500);
    const task = await api(`/api/research/${id}`);
    setResearchStatus(task);
    if (task.status === 'completed') { await loadResearchDocument(id); return; }
    if (['failed', 'needs_input'].includes(task.status)) return;
  }
}

function setResearchStatus(task) {
  document.querySelector('#stage').textContent = stageNames[task.stage] || task.stage;
  document.querySelector('#progress').textContent = `${task.progress || 0}%`;
  document.querySelector('#bar').style.width = `${task.progress || 0}%`;
  document.querySelector('#message').textContent = task.error || task.summary || (task.reused ? '已复用已有结果。' : '系统正在处理，请保持页面打开。');
  const candidates = document.querySelector('#candidates');
  candidates.replaceChildren(...(task.candidates || []).map(candidate => {
    const item = document.createElement('div');
    item.className = 'candidate';
    item.textContent = `${candidate.title} · 匹配度 ${Math.round(candidate.score * 100)}%`;
    return item;
  }));
  const localPaths = [task.markdown_path, task.json_path].filter(Boolean);
  const saved = document.querySelector('#saved');
  saved.classList.toggle('hidden', !localPaths.length);
  document.querySelector('#saved-path').textContent = localPaths.join('\n');
  document.querySelector('#copy-path').onclick = () => navigator.clipboard.writeText(localPaths.join('\n'));
  const files = document.querySelector('#files');
  files.replaceChildren();
  if (task.markdown_path) files.append(link(`/api/research/${task.id}/file/markdown`, '查看 Markdown 副本'));
  if (task.json_path) files.append(link(`/api/research/${task.id}/file/json`, '查看 JSON 副本'));
}

function link(href, text) {
  const node = document.createElement('a'); node.href = href; node.textContent = text; return node;
}

function hideAfterResearch() {
  ['document-panel', 'scene-panel', 'video-panel'].forEach(id => document.querySelector(`#${id}`).classList.add('hidden'));
  loadedResearchTask = null;
}

async function loadResearchDocument(taskId) {
  if (loadedResearchTask === taskId) return;
  currentTaskId = taskId;
  currentDocument = await api(`/api/research/${taskId}/document`);
  renderResearch(currentDocument);
  document.querySelector('#document-panel').classList.remove('hidden');
  document.querySelector('#document-state').textContent = '已加载本地文档';
  loadedResearchTask = taskId;
  setStep('document');
  document.querySelector('#document-panel').scrollIntoView({behavior: 'smooth', block: 'start'});
}

function renderResearch(documentValue) {
  const editor = document.querySelector('#research-markdown');
  editor.value = documentValue.research_markdown || '';
  editor.addEventListener('input', markDocumentDirty);
  renderResearchWarnings(documentValue.research_parse_warnings || []);
}

function renderResearchWarnings(warnings) {
  const box = document.querySelector('#research-warnings');
  box.classList.toggle('hidden', !warnings.length);
  box.replaceChildren(...warnings.map(message => {
    const item = document.createElement('li'); item.textContent = message; return item;
  }));
}

function markDocumentDirty() { document.querySelector('#document-state').textContent = '有未保存修改'; }

async function saveDocument() {
  const markdown = document.querySelector('#research-markdown').value.trim();
  if (!markdown) throw new Error('研究 Markdown 不能为空。');
  currentDocument = await api(`/api/research/${currentTaskId}/document`, {
    method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({markdown}),
  });
  renderResearchWarnings(currentDocument.research_parse_warnings || []);
  document.querySelector('#document-state').textContent = '已保存到本地';
}

document.querySelector('#save-document').addEventListener('click', async () => {
  try { await saveDocument(); } catch (error) { alert(error.message); }
});

document.querySelector('#confirm-document').addEventListener('click', async () => {
  const button = document.querySelector('#confirm-document'); button.disabled = true;
  try {
    await saveDocument();
    const plan = await api(`/api/research/${currentTaskId}/video/plan`, {method: 'POST'});
    showPlan(plan, 'full');
  } catch (error) { alert(error.message); }
  finally { button.disabled = false; }
});

function showPlan(plan, mode) {
  currentPlan = plan; currentMode = mode;
  const concise = mode === 'concise';
  document.querySelector('#scene-panel').classList.remove('hidden');
  document.querySelector('#scene-mode').textContent = concise ? '精简版本' : '完整版本';
  document.querySelector('#scene-title').textContent = concise ? '检查精简后的视频脚本' : '检查视频场景说明';
  document.querySelector('#make-concise').classList.toggle('hidden', concise);
  document.querySelector('#back-full').classList.toggle('hidden', !concise);
  document.querySelector('#generate-video').textContent = concise ? '用精简脚本生成视频' : '直接生成视频';
  const count = (plan.scenes || []).length;
  const totalSeconds = (plan.scenes || []).reduce((sum, scene) => sum + Number(scene.duration || 8), 0);
  document.querySelector('#scene-hint').textContent = `共 ${count} 个场景，动态时长合计约 ${totalSeconds} 秒。完整版本限制为 7–30 个场景，精简版本限制为 7–20 个场景；修改后请先保存。`;
  renderScenes(plan.scenes || []);
  setStep(concise ? 'concise' : 'full');
  document.querySelector('#scene-panel').scrollIntoView({behavior: 'smooth', block: 'start'});
}

function renderScenes(scenes) {
  const container = document.querySelector('#scene-list');
  container.replaceChildren(...scenes.map(scene => {
    const card = document.createElement('article'); card.className = 'scene-card'; card.dataset.index = scene.index;
    const heading = document.createElement('h3'); heading.textContent = `场景 ${scene.index}`; card.append(heading);
    [['name', '场景名称'], ['duration', '场景时长（秒）'], ['purpose', '叙事作用'], ['narration', '中文旁白'], ['prompt', '视频画面提示词']].forEach(([key, title]) => {
      const label = document.createElement('label'); label.textContent = title;
      const input = ['name', 'duration'].includes(key) ? document.createElement('input') : document.createElement('textarea');
      if (key === 'duration') { input.type = 'number'; input.min = '4'; input.max = '12'; }
      input.dataset.sceneField = key; input.value = scene[key] || '';
      if (key === 'prompt') input.classList.add('prompt-editor');
      label.append(input); card.append(label);
    });
    return card;
  }));
}

function collectScenes() {
  return [...document.querySelectorAll('.scene-card')].map((card, index) => {
    const value = {index: index + 1};
    card.querySelectorAll('[data-scene-field]').forEach(node => { value[node.dataset.sceneField] = node.value.trim(); });
    return value;
  });
}

async function saveScenes() {
  currentPlan = await api(`/api/research/${currentTaskId}/video/plan/${currentMode}`, {
    method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({scenes: collectScenes()}),
  });
}

document.querySelector('#save-scenes').addEventListener('click', async () => {
  try { await saveScenes(); alert('当前脚本已保存到本地。'); } catch (error) { alert(error.message); }
});

document.querySelector('#make-concise').addEventListener('click', async () => {
  const button = document.querySelector('#make-concise'); button.disabled = true;
  try {
    await saveScenes();
    await api(`/api/research/${currentTaskId}/video/concise`, {method: 'POST'});
    showVideoProgress('正在用文本模型精简已确认的完整场景脚本……', 5, 'concise');
    await pollWorkflow('concise');
  } catch (error) { alert(error.message); }
  finally { button.disabled = false; }
});

document.querySelector('#back-full').addEventListener('click', async () => {
  try {
    await saveScenes();
    const plan = await api(`/api/research/${currentTaskId}/video/plan/full`);
    showPlan(plan, 'full');
  } catch (error) { alert(error.message); }
});

document.querySelector('#generate-video').addEventListener('click', async () => {
  const label = currentMode === 'concise' ? '精简脚本' : '完整脚本';
  if (!confirm(`将使用当前${label}提交真实视频生成任务，这会产生费用。确认继续吗？`)) return;
  const button = document.querySelector('#generate-video'); button.disabled = true;
  try {
    await saveScenes();
    await api(`/api/research/${currentTaskId}/video/generate`, {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({mode: currentMode}),
    });
    showVideoProgress('视频任务已提交，正在逐场景生成并合并……', 1, 'video');
    await pollWorkflow('video');
  } catch (error) { alert(error.message); }
  finally { button.disabled = false; }
});

function showVideoProgress(message, progress, kind) {
  document.querySelector('#video-panel').classList.remove('hidden');
  document.querySelector('#video-eyebrow').textContent = kind === 'concise' ? '可选精简阶段' : '付费执行阶段';
  document.querySelector('#video-title').textContent = kind === 'concise' ? '精简脚本生成进度' : '视频生成进度';
  document.querySelector('#video-message').textContent = message;
  document.querySelector('#video-progress').textContent = `${progress}%`;
  document.querySelector('#video-bar').style.width = `${progress}%`;
  document.querySelector('#video-result').replaceChildren();
  setStep(kind === 'concise' ? 'concise' : 'video');
}

async function pollWorkflow(kind) {
  while (true) {
    await sleep(1500);
    const task = await api(`/api/research/${currentTaskId}`);
    const progress = task.video_progress || 0;
    document.querySelector('#video-progress').textContent = `${progress}%`;
    document.querySelector('#video-bar').style.width = `${progress}%`;
    if (task.video_status === 'failed') throw new Error(task.video_error || '视频工作流失败。');
    if (kind === 'concise' && task.workflow_stage === 'concise_plan_ready') {
      document.querySelector('#video-panel').classList.add('hidden');
      showPlan(await api(`/api/research/${currentTaskId}/video/plan/concise`), 'concise');
      return;
    }
    if (kind === 'video' && task.video_status === 'completed') {
      document.querySelector('#video-message').textContent = '视频已生成并自动保存到当前项目。';
      const result = document.querySelector('#video-result');
      result.replaceChildren(link(`/api/research/${currentTaskId}/video/file`, '查看或保存最终视频'));
      return;
    }
  }
}

health();
loadHistory();
loadCleanup(true);
