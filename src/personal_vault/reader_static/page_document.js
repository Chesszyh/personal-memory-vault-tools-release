import {Doc, applyUpdate} from './vendor/page_yjs.js';
import {renderMarkdown} from './markdown.js';

export function renderPageDocument(item) {
  const result = document.createDocumentFragment();
  const encoded = item.document?.yjs_state_update;
  const currentText = item.projection?.materialized_search_text || item.projection?.preview;
  if (!encoded || (!item.historical && item.document?.through_sequence !== item.current_sequence)) {
    result.append(renderMarkdown(item.historical ? '此版本没有可读取的正文。' : currentText || '暂无正文。'));
    return result;
  }
  const doc = new Doc();
  try {
    applyUpdate(doc, Uint8Array.from(atob(encoded), c => c.charCodeAt(0)));
    const blocks = doc.getMap('blocksById').toJSON();
    const order = doc.getArray('topLevelBlockIds').toArray();
    for (const id of order) {
      const block = blocks[id];
      if (!block) continue;
      if (block.kind === 'markdown') result.append(renderMarkdown(block.markdown || ''));
      else {
        const details = document.createElement('details'), summary = document.createElement('summary'), raw = document.createElement('pre');
        summary.textContent = block.kind || '文档内容'; raw.textContent = JSON.stringify(block, null, 2);
        details.append(summary, raw); result.append(details);
      }
    }
    if (!order.length) result.append(renderMarkdown('暂无正文。'));
  } catch {
    const message = document.createElement('p'); message.textContent = '此版本的编辑结构无法读取。'; result.append(message);
    if (!item.historical && currentText) result.append(renderMarkdown(currentText));
  } finally { doc.destroy(); }
  return result;
}
