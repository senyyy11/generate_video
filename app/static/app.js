const form = document.querySelector('#form');
const result = document.querySelector('#result');
const button = form.querySelector('button');
const stageNames = {queued:'等待执行', locating_email:'读取 QQ 邮箱', fallback_gmail:'QQ 读取失败，转向 Gmail', matching_title:'匹配新闻题目', web_research:'联网研究', validating:'验证来源', completed:'研究完成', ambiguous_match:'需要确认', failed:'运行失败'};

async function health() {
  const data = await fetch('/api/health').then(r => r.json());
  const setup = document.querySelector('#setup');
  const notices = [];
  if (!data.qq_mail_configured) notices.push('请在 secrets/.env 中配置 QQ 邮箱地址和授权码。');
  if (!data.gmail_configured) notices.push('Gmail 后备邮箱尚未配置；QQ 邮箱失败时将无法回退。');
  if (!data.openrouter_configured) notices.push('请在 secrets/.env 中配置 OPENROUTER_API_KEY。');
  setup.innerHTML = notices.join('<br>');
}

form.addEventListener('submit', async event => {
  event.preventDefault(); button.disabled = true; result.classList.remove('hidden');
  setView({stage:'queued',progress:0,status:'queued'});
  try {
    const response = await fetch('/api/research', {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({date:form.date.value,title:form.title.value,force_refresh:document.querySelector('#force').checked})});
    const task = await response.json();
    if (!response.ok) throw new Error(task.detail || '无法创建任务');
    setView(task);
    if (!task.reused && !['completed','failed','needs_input'].includes(task.status)) poll(task.id);
    else button.disabled = false;
  } catch (error) { setView({stage:'failed',progress:100,status:'failed',error:error.message}); button.disabled=false; }
});

async function poll(id) {
  try {
    const task = await fetch(`/api/research/${id}`).then(r => r.json()); setView(task);
    if (['completed','failed','needs_input'].includes(task.status)) button.disabled=false;
    else setTimeout(() => poll(id), 1500);
  } catch { setTimeout(() => poll(id), 2500); }
}

function setView(task) {
  document.querySelector('#stage').textContent = stageNames[task.stage] || task.stage;
  document.querySelector('#progress').textContent = `${task.progress || 0}%`;
  document.querySelector('#bar').style.width = `${task.progress || 0}%`;
  document.querySelector('#message').textContent = task.error || task.summary || (task.reused ? '已复用已有结果。' : '系统正在处理，请保持页面打开。');
  document.querySelector('#candidates').innerHTML = (task.candidates || []).map(c => `<div class="candidate"><strong>${escapeHtml(c.title)}</strong><br>匹配度 ${Math.round(c.score*100)}%</div>`).join('');
  const saved = document.querySelector('#saved');
  const savedPath = document.querySelector('#saved-path');
  const localPaths = [task.markdown_path, task.json_path].filter(Boolean);
  if (localPaths.length) {
    saved.classList.remove('hidden');
    savedPath.textContent = localPaths.join('\n');
    document.querySelector('#copy-path').onclick = async () => {
      await navigator.clipboard.writeText(localPaths.join('\n'));
      document.querySelector('#copy-path').textContent = '已复制';
    };
  } else {
    saved.classList.add('hidden');
    savedPath.textContent = '';
  }
  const files=[]; if(task.markdown_path) files.push(`<a href="/api/research/${task.id}/file/markdown">查看/另存 Markdown 副本</a>`); if(task.json_path) files.push(`<a href="/api/research/${task.id}/file/json">查看/另存 JSON 副本</a>`); document.querySelector('#files').innerHTML=files.join('');
}
function escapeHtml(value){const div=document.createElement('div');div.textContent=value;return div.innerHTML;}
health();
