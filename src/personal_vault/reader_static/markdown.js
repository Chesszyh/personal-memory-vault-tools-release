import { marked } from "./vendor/marked.js";
import katex from "./vendor/katex.js";
import {componentStart, componentToken, renderComponent, decodeEntities, mediaNode, linkNode} from "./rich_components.js";

marked.use({extensions: [
  {name:"mathBlock", level:"block", start:src=>src.search(/\$\$|\\\[/), tokenizer(src) {
    const m=/^(?:\$\$([\s\S]+?)\$\$|\\\[([\s\S]+?)\\\])(?:\n|$)/.exec(src);
    if(m) return {type:"mathBlock",raw:m[0],text:m[1]||m[2]};
  }},
  {name:"mathInline", level:"inline", start:src=>src.search(/\$|\\\(/), tokenizer(src) {
    const m=/^(?:\$(?!\s)([^$\n]+?)\$|\\\(([\s\S]+?)\\\))/.exec(src);
    if(m) return {type:"mathInline",raw:m[0],text:m[1]||m[2]};
  }}
]});

function node(tag, text) {
  const result = document.createElement(tag);
  if (text != null) result.textContent = text;
  return result;
}

function tokensToDom(tokens, context = {}) {
  const fragment = document.createDocumentFragment();
  for (let i = 0; i < (tokens || []).length; i++) {
    const token = tokens[i];
    let item;
    switch (token.type) {
      case "space": continue;
      case "richBlock":
      case "richInline": fragment.append(renderComponent(token, renderMarkdown, context)); continue;
      case "mathBlock":
      case "mathInline": {
        const math = node(token.type === "mathBlock" ? "div" : "span");
        math.className = "math-formula";
        try { katex.render(token.text, math, {output:"mathml", displayMode:token.type === "mathBlock", trust:false}); }
        catch { math.textContent = token.raw; }
        fragment.append(math); continue;
      }
      case "heading": item = node(`h${Math.min(token.depth + 1, 6)}`); break;
      case "paragraph": item = node("p"); break;
      case "strong": item = node("strong"); break;
      case "em": item = node("em"); break;
      case "del": item = node("del"); break;
      case "blockquote": item = node("blockquote"); break;
      case "br": fragment.append(node("br")); continue;
      case "hr": fragment.append(node("hr")); continue;
      case "codespan": fragment.append(node("code", token.text)); continue;
      case "code": {
        const block = node("div"); block.className = "code-block";
        const header = node("div"); header.className = "code-toolbar";
        header.append(node("span", token.lang || "代码"));
        const copy = node("button", "复制代码"); copy.type = "button";
        copy.addEventListener("click", async () => {
          try { await navigator.clipboard.writeText(token.text); copy.textContent = "已复制"; }
          catch { copy.textContent = "复制失败"; }
        });
        header.append(copy);
        const pre = node("pre"); pre.append(node("code", token.text));
        block.append(header, pre); fragment.append(block); continue;
      }
      case "list": {
        item = node(token.ordered ? "ol" : "ul");
        if (token.ordered && token.start) item.start = token.start;
        for (const entry of token.items) {
          const li = node("li");
          if (entry.task) {
            const checkbox = node("input"); checkbox.type = "checkbox";
            checkbox.checked = entry.checked; checkbox.disabled = true; li.append(checkbox);
          }
          li.append(tokensToDom(entry.tokens, context)); item.append(li);
        }
        fragment.append(item); continue;
      }
      case "table": {
        const wrapper = node("div"); wrapper.className = "table-scroll";
        const table = node("table"); const head = node("thead"); const body = node("tbody");
        const addRow = (cells, tag) => {
          const row = node("tr");
          for (const cell of cells) {
            const td = node(tag); td.append(tokensToDom(cell.tokens, context)); row.append(td);
          }
          return row;
        };
        head.append(addRow(token.header, "th"));
        for (const row of token.rows) body.append(addRow(row, "td"));
        table.append(head, body); wrapper.append(table); fragment.append(wrapper); continue;
      }
      case "link": {
        item = linkNode(token.href, '', context);
        const label = item.tagName === 'A' ? item : item.querySelector('a');
        label.replaceChildren(tokensToDom(token.tokens, context));
        fragment.append(item); continue;
      }
      case "image": fragment.append(mediaNode(token.href, token.text, context)); continue;
      case "html": fragment.append(document.createTextNode(token.raw || token.text || '')); continue;
      case "text":
        fragment.append(token.tokens ? tokensToDom(token.tokens, context) : document.createTextNode(decodeEntities(token.text || "")));
        continue;
      default:
        // Exported HTML is conversation text, never executable page markup.
        fragment.append(document.createTextNode(token.raw || token.text || "")); continue;
    }
    item.append(tokensToDom(token.tokens, context));
    fragment.append(item);
  }
  return fragment;
}

marked.use({extensions: [
  {name:'richBlock', level:'block', start:source=>componentStart(source,true), tokenizer(source) { return componentToken(source,true); }},
  {name:'richInline', level:'inline', start:source=>componentStart(source), tokenizer(source) { return componentToken(source); }},
]});

export function cleanCitationMarkers(text) {
  return String(text || "").replace(/\uE200(?:cite|filecite)\uE202[^\uE201]*\uE201/g, "");
}

export function renderMarkdown(text, context = {}, asInline = false) {
  text = cleanCitationMarkers(text);
  const options = {...marked.defaults, gfm:true, breaks:true};
  const tokens = asInline ? marked.Lexer.lexInline(text || '', options) : marked.lexer(text || '', options);
  return tokensToDom(tokens, context);
}
