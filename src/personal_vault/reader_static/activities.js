import {renderMarkdown} from './markdown.js';

function text(tag, value, className) {
  const node = document.createElement(tag);
  if (value != null) node.textContent = value;
  if (className) node.className = className;
  return node;
}
const status = document.getElementById('activity-status');
const list = document.getElementById('activity-list');
const input = document.getElementById('activity-query');
const clear = document.getElementById('activity-clear');
const themeButton = document.getElementById('activity-theme');
let controller;

function setTheme(theme) {
  document.documentElement.dataset.theme = theme;
  themeButton.setAttribute('aria-label', theme === 'dark' ? '切换到浅色主题' : '切换到深色主题');
  try { localStorage.setItem('archive-reader-theme', theme); } catch {}
}
let savedTheme;
try { savedTheme = localStorage.getItem('archive-reader-theme'); } catch {}
setTheme(['light', 'dark'].includes(savedTheme) ? savedTheme : matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
themeButton.addEventListener('click', () => setTheme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark'));

function showEmpty(title, description) {
  const empty = text('div', null, 'activity-empty');
  empty.append(text('h2', title), text('p', description));
  list.append(empty);
}

async function loadActivities(params) {
  controller?.abort();
  const request = controller = new AbortController();
  list.replaceChildren();
  list.setAttribute('aria-busy', 'true');
  status.textContent = '正在读取日报…';
  input.value = params.get('q') || '';
  clear.hidden = !params.has('q') && !params.has('document');
  try {
    const response = await fetch('/api/activities?' + params, {signal: request.signal});
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error.message);
    status.textContent = payload.items.length ? `显示 ${payload.items.length} 份日报${payload.items.length === 50 ? '（最多 50 份）' : ''}` : '';
    if (!payload.items.length) {
      const filtered = params.has('q') || params.has('document');
      showEmpty(filtered ? '没有找到匹配的日报' : '暂无活动日报', filtered ? '试试其他关键词，或清除筛选查看全部日报。' : '导入 CUH 活动日报后，可在这里阅读每日记录并查看来源。');
    }
    for (const item of payload.items) {
      const article = text('article', null, 'activity-card');
      const meta = text('div', null, 'activity-meta');
      const day = text('time', item.local_date); day.dateTime = item.local_date;
      meta.append(day, text('span', item.time_zone), text('span', item.source_kind === 'model_summary' ? '模型总结' : '活动材料', 'activity-kind'));
      const heading = text('h2'); const link = text('a', item.report.title); link.href = item.reader_url; heading.append(link);
      const body = text('div', null, 'activity-body markdown-body'); body.append(renderMarkdown(item.report.body));
      article.append(meta, heading, body);
      const sources = text('section', null, 'activity-evidence');
      sources.append(text('h3', `来源证据 · ${item.evidence.length} 项`), text('p', item.offline_complete ? '证据已随包保存' : '含外部或不完整证据引用', 'activity-meta'));
      for (const [index, ref] of item.evidence.entries()) {
        const details = document.createElement('details');
        const kind = ({unknown_summary:'摘要（形成方式未记录）',model_summary:'模型总结',activity_observation:'活动观察',user_edit:'用户编辑'})[ref.kind] || ref.kind;
        details.append(text('summary', `${kind} · ${ref.source_id}`));
        let loaded = false;
        details.addEventListener('toggle', async () => {
          if (!details.open || loaded) return;
          loaded = true;
          const content = text('pre', '正在读取来源…'); details.append(content);
          try {
            const url = new URLSearchParams({document:item.id, version:item.version_id, reference:index});
            const result = await fetch('/api/activity-evidence?' + url);
            const evidence = await result.json();
            if (!result.ok) throw new Error(evidence.error.message);
            content.textContent = evidence.content || evidence.note || `外部引用，未离线验证：${evidence.external_ref}`;
          } catch (error) {
            content.textContent = error.message;
            loaded = false;
            details.addEventListener('toggle', () => content.remove(), {once:true});
          }
        });
        sources.append(details);
      }
      article.append(sources); list.append(article);
    }
  } catch (error) {
    if (error.name === 'AbortError') return;
    status.textContent = '日报读取失败';
    showEmpty('暂时无法读取日报', error.message);
  } finally {
    if (request === controller) list.setAttribute('aria-busy', 'false');
  }
}
function navigate(params) {
  history.replaceState(null, '', '/activities' + (params.size ? '?' + params : ''));
  loadActivities(params);
}
document.getElementById('activity-search').addEventListener('submit', event => {
  event.preventDefault();
  const query = input.value.trim();
  navigate(new URLSearchParams(query ? {q:query} : {}));
});
clear.addEventListener('click', () => navigate(new URLSearchParams()));
loadActivities(new URLSearchParams(location.search));
