// ============ ⑤ 智能问答 QA ============
import { api } from '../api.js';
import { esc, toast, empty, fmtTime } from '../ui.js';

export const skeleton = `
<div class="view-head"><div><div class="view-title">智能问答</div><div class="view-desc">用自然语言查询历史数据（LLM 翻译条件 → 固定 SQL → LLM 写回答）</div></div><button class="btn sm" id="qa-clear">清空</button></div>
<div class="card qa-input">
  <div class="hint">例如：“10月25日以后各类别事件有多少？” “car 类别有多少误检？” 输入 <code>/clear</code> 清空会话记录</div>
  <div class="qa-row">
    <input class="input" id="qa-q" placeholder="输入问题…（/clear 清空会话记录）" onkeydown="if(event.key==='Enter')document.getElementById('qa-btn').click()">
    <button class="btn primary" id="qa-btn">提问</button>
  </div>
  <div class="note" id="qa-err" style="display:none"></div>
</div>
<div class="qa-list" id="qa-list"><div class="note">加载中…</div></div>`;

function card(item, withRows){
  const mode = item.mode === 'aggregate' ? '分组统计' : '事件明细';
  let html = `
    <div class="qc-head"><span class="qc-q">${esc(item.question)}</span><span class="qc-time">${esc(item.time || '')}</span></div>
    <div class="qc-meta"><span>${mode}</span><span>·</span><span>共 ${item.total ?? '—'} 条</span></div>
    <div class="qc-a">${esc(item.answer || '（无回答文本）')}</div>`;
  if (withRows){
    html += `<details><summary>查询条件</summary><pre>${esc(JSON.stringify(item.filters||{}, null, 2))}</pre></details>`;
    if (item.rows && item.rows.length){
      const cols = Object.keys(item.rows[0]);
      html += `<details><summary>数据（${item.rows.length} 条）</summary><div class="mini-tbl"><table><thead><tr>${cols.map(c=>`<th>${esc(c)}</th>`).join('')}</tr></thead><tbody>` +
        item.rows.map(r=>`<tr>${cols.map(c=>`<td>${r[c]==null?'':esc(r[c])}</td>`).join('')}</tr>`).join('') + `</tbody></table></div></details>`;
    }
  }
  const div = document.createElement('div'); div.className = 'qa-card'; div.innerHTML = html; return div;
}

export async function mount(el){
  const list = el.querySelector('#qa-list');
  const err = el.querySelector('#qa-err');
  try {
    const items = await api.qaHistory(50);
    list.innerHTML = '';
    if (!items.length) list.innerHTML = empty('还没有问答记录，问一个问题试试');
    else items.forEach(it => list.appendChild(card(it, false)));
  } catch (e) { list.innerHTML = `<div class="err-box">历史加载失败：${esc(e.message)}</div>`; }

  const btn = el.querySelector('#qa-btn');
  const input = el.querySelector('#qa-q');

  // 清空会话记录（后端 qa_history 表 + 本地列表）；标题旁「清空」按钮与 /clear 命令共用
  async function doClear(confirmFirst){
    if (confirmFirst && !confirm('确定清空全部问答记录？')) return;
    btn.disabled = true; btn.textContent = '清空中…'; err.style.display = 'none';
    try {
      const d = await api.clearQaHistory();
      list.innerHTML = empty(`已清空 ${d.cleared} 条问答记录`);
      toast('会话记录已清空');
    } catch (e) { err.textContent = e.message || '清空失败'; err.style.display = 'block'; }
    finally { btn.disabled = false; btn.textContent = '提问'; input.value = ''; }
  }
  el.querySelector('#qa-clear').onclick = () => doClear(true);

  btn.onclick = async () => {
    const q = input.value.trim();
    if (!q) return;
    if (/^\/clear$/i.test(q)){ doClear(false); return; }

    btn.disabled = true; btn.textContent = '查询中…'; err.style.display = 'none';
    try {
      const data = await api.ask(q);
      data.time = fmtTime(new Date());   // 统一格式：2026年11月06日09:47:38
      list.insertAdjacentElement('afterbegin', card(data, true));
      input.value = '';
    } catch (e) {
      err.textContent = e.message || '提问失败'; err.style.display = 'block';
    } finally { btn.disabled = false; btn.textContent = '提问'; }
  };
}
