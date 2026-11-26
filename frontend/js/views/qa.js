// ============ ⑤ 智能问答 QA ============
import { api } from '../api.js';
import { openEventDetail } from '../event.js';
import { esc, toast, empty } from '../ui.js';

export const skeleton = `
<header class="qa-head">
  <h1 class="view-title">智能问答</h1>
  <button type="button" class="btn sm ghost" id="qa-clear">结束会话</button>
</header>
<div class="qa-scroll" tabindex="0" aria-label="问答记录">
  <div class="qa-list" id="qa-list" role="log" aria-label="当前会话"><div class="note">加载中…</div></div>
</div>
<div class="qa-composer">
  <div class="note" id="qa-err" role="alert" hidden></div>
  <div class="note" id="qa-session-note" hidden></div>
  <form class="qa-form" id="qa-form">
    <textarea id="qa-q" rows="1" aria-label="输入巡检问题" placeholder="询问巡检事件…"></textarea>
    <button type="submit" class="btn primary" id="qa-btn">发送</button>
  </form>
</div>`;

function resultTable(rows, isDetail, reconstructed){
  const columns = Object.keys(rows[0]);
  const header = columns.map(column => `<th scope="col">${esc(column)}</th>`).join('');
  const body = rows.map(row => {
    const eventId = isDetail && Number.isInteger(row.id) ? row.id : null;
    const rowAttr = eventId === null ? '' : ` data-event-id="${eventId}"`;
    const cells = columns.map(column => {
      if (column === 'id' && eventId !== null){
        return `<td><button type="button" class="qa-event-link" aria-label="查看事件 #${eventId}">#${eventId}</button></td>`;
      }
      return `<td>${esc(row[column] ?? '')}</td>`;
    });
    return `<tr${rowAttr}>${cells.join('')}</tr>`;
  }).join('');
  const source = reconstructed ? '，按历史条件恢复' : '';
  return `<details${isDetail ? ' open' : ''}><summary>数据（${rows.length} 条${source}）</summary>
    <div class="mini-tbl"><table><thead><tr>${header}</tr></thead><tbody>${body}</tbody></table></div></details>`;
}

function turnCard(item){
  const modeLabels = { count: '总数统计', aggregate: '分组统计', detail: '事件明细' };
  const mode = modeLabels[item.mode];
  const total = mode && item.mode !== 'count' ? `<span>共 ${esc(item.total ?? '—')} 条</span>` : '';
  let details = '';
  if (mode){
    details = `<details><summary>查询条件</summary><pre>${esc(JSON.stringify(item.filters || {}, null, 2))}</pre></details>`;
    if (item.rows && item.rows.length){
      details += resultTable(item.rows, item.mode === 'detail', item.rows_reconstructed);
    }
  }

  const turn = document.createElement('article');
  turn.className = 'qa-turn';
  turn.innerHTML = `
    <section class="qa-user" aria-label="用户提问">
      <div class="qa-byline"><span>你</span>${item.time ? `<span class="qa-time">${esc(item.time)}</span>` : ''}</div>
      <div class="qa-question">${esc(item.question)}</div>
    </section>
    <section class="qa-assistant" aria-label="模型回答">
      <div class="qa-byline"><span>巡检助手</span>${mode ? `<span class="qa-mode">${mode}</span>` : ''}${total}</div>
      <div class="qa-answer">${esc(item.answer || '（无回答文本）')}</div>
      ${details}
    </section>`;
  return turn;
}

export async function mount(el){
  const scroll = el.querySelector('.qa-scroll');
  const list = el.querySelector('#qa-list');
  const form = el.querySelector('#qa-form');
  const input = el.querySelector('#qa-q');
  const send = el.querySelector('#qa-btn');
  const clear = el.querySelector('#qa-clear');
  const err = el.querySelector('#qa-err');
  const sessionNote = el.querySelector('#qa-session-note');
  let sessionId = null;
  let pendingRequest = null;
  let eventRequest = 0;

  function followLatest(){ scroll.scrollTop = scroll.scrollHeight; }
  function atLatest(){ return scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 48; }

  function sizeInput(){
    input.style.height = 'auto';
    input.style.height = `${Math.min(input.scrollHeight, 120)}px`;
  }

  function setBusy(busy){
    send.disabled = busy;
    clear.disabled = busy;
    if (busy) err.hidden = true;
  }

  try {
    const data = await api.qaHistory();
    sessionId = data.session_id;
    if (data.history.length){
      list.replaceChildren(...[...data.history].reverse().map(item => turnCard(item)));
      followLatest();
    } else {
      list.innerHTML = empty('提问即可开始会话');
    }
  } catch (e) { list.innerHTML = `<div class="err-box">历史加载失败：${esc(e.message)}</div>`; }

  list.addEventListener('click', async event => {
    const row = event.target.closest('tr[data-event-id]');
    if (!row) return;
    const request = ++eventRequest;
    try {
      const record = await api.getEvent(row.dataset.eventId);
      if (request === eventRequest && row.isConnected) openEventDetail(record);
    } catch (e) {
      if (request === eventRequest && row.isConnected) toast(e.message || '加载事件详情失败', 'error');
    }
  });

  async function endSession(){
    setBusy(true);
    try {
      const data = await api.endQaSession();
      sessionId = null;
      sessionNote.hidden = true;
      list.innerHTML = empty('提问即可开始新会话');
      input.value = '';
      sizeInput();
      toast(data.ended ? '会话已结束，记录已保存' : '当前没有进行中的会话');
    } catch (e) { err.textContent = e.message || '结束会话失败'; err.hidden = false; }
    finally { setBusy(false); }
  }
  clear.onclick = endSession;
  input.oninput = sizeInput;
  input.onkeydown = event => {
    if (event.key !== 'Enter' || event.shiftKey || event.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    if (!send.disabled) form.requestSubmit();
  };

  form.onsubmit = async event => {
    event.preventDefault();
    const q = input.value.trim();
    if (!q || send.disabled) return;
    if (/^\/clear$/i.test(q)){ endSession(); return; }

    setBusy(true);
    send.textContent = '发送中…';
    input.value = '';
    sizeInput();
    const request = new AbortController();
    pendingRequest = request;
    const draft = turnCard({ question: q, mode: 'reply', answer: '正在处理…' });
    draft.setAttribute('aria-busy', 'true');
    const output = draft.querySelector('.qa-answer');
    let hasText = false;
    list.querySelector('.empty, .err-box')?.remove();
    list.append(draft);
    followLatest();
    try {
      const data = await api.askStream(q, frame => {
        if (frame.type === 'start' && frame.session_id !== sessionId){
          sessionId = frame.session_id;
          sessionNote.hidden = true;
          list.replaceChildren(draft);
          followLatest();
        } else if (frame.type === 'delta'){
          const follow = atLatest();
          if (!hasText){
            output.textContent = '';
            hasText = true;
          }
          output.append(frame.text);
          if (follow) followLatest();
        }
      }, request.signal);
      const follow = atLatest();
      draft.replaceWith(turnCard(data));
      sessionNote.hidden = !data.session_ended;
      if (data.session_ended) sessionNote.textContent = `本会话已完成 ${data.turn} 轮。下一次提问将开始新会话。`;
      if (follow) followLatest();
    } catch (e) {
      draft.remove();
      if (!request.signal.aborted){
        if (!list.children.length) list.innerHTML = empty('提问即可开始会话');
        if (!input.value) input.value = q;
        sizeInput();
        err.textContent = e.message || '提问失败'; err.hidden = false;
      }
    } finally {
      pendingRequest = null;
      setBusy(false);
      send.textContent = '发送';
    }
  };

  return () => pendingRequest?.abort();
}
