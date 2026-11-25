// ============ ③ 事件 Events：筛选 + 列表（详情抽屉走共享 event.js） ============
import { api, imgUrl } from '../api.js';
import { esc, sevBadge, realBadge, catBadge, fmtTime, closeDrawer, empty, errBox } from '../ui.js';
import { openEventDetail } from '../event.js';

let ALL = [];
// 默认时间范围：一个月前 → 今天
function defRange(){
  const p = (n) => String(n).padStart(2, '0');
  const dstr = (d) => `${d.getFullYear()}-${p(d.getMonth()+1)}-${p(d.getDate())}`;
  const to = new Date(); const from = new Date(); from.setDate(from.getDate() - 30);
  return { from: dstr(from), to: dstr(to) };
}
const state = { cat: 'all', sev: 'all', real: 'all', kw: '', from: '', to: '' };

export const skeleton = `
<div class="view-head">
  <div><div class="view-title">事件管理</div><div class="view-desc">按类别 / 严重度 / 判定 / 时间 / 关键词筛选，点行看详情</div></div>
</div>
<div class="toolbar">
  <label class="fld">类别<select class="input" id="ev-cat"><option value="all">全部</option></select></label>
  <label class="fld">严重度<select class="input" id="ev-sev">
    <option value="all">全部</option><option value="高">高</option><option value="中">中</option><option value="低">低</option><option value="none">无</option>
  </select></label>
  <label class="fld">判定<select class="input" id="ev-real">
    <option value="all">全部</option><option value="real">真实</option><option value="false">误检</option><option value="unjudged">未判定</option>
  </select></label>
  <label class="fld">开始日期<input class="input" type="date" id="ev-from"></label>
  <label class="fld">结束日期<input class="input" type="date" id="ev-to"></label>
  <div class="fld search">关键词<input class="input" id="ev-kw" placeholder="会话 / 建议 / 属性…"></div>
  <div class="btn-group"><button class="btn sm" id="ev-reset">重置</button></div>
</div>
<div class="ev-meta"><span id="ev-count">—</span></div>
<div class="card" style="padding:0;overflow:hidden"><div class="tbl-wrap" id="ev-tbl"><div class="spin"></div></div></div>`;

export async function mount(el){
  try { ALL = await api.getEvents(); } catch (e) { el.querySelector('#ev-tbl').innerHTML = errBox(e); return; }

  // 初始日期：一个月前 → 今天
  const def = defRange();
  el.querySelector('#ev-from').value = def.from;
  el.querySelector('#ev-to').value = def.to;
  state.from = def.from; state.to = def.to;

  const cats = [...new Set(ALL.map(e => e.category))];
  el.querySelector('#ev-cat').insertAdjacentHTML('beforeend', cats.map(c => `<option value="${esc(c)}">${esc(c)}</option>`).join(''));
  el.querySelector('#ev-cat').onchange = e => { state.cat = e.target.value; refresh(el); };
  el.querySelector('#ev-sev').onchange = e => { state.sev = e.target.value; refresh(el); };
  el.querySelector('#ev-real').onchange = e => { state.real = e.target.value; refresh(el); };
  el.querySelector('#ev-from').onchange = e => { state.from = e.target.value; refresh(el); };
  el.querySelector('#ev-to').onchange = e => { state.to = e.target.value; refresh(el); };
  el.querySelector('#ev-kw').oninput = e => { state.kw = e.target.value.trim(); refresh(el); };
  el.querySelector('#ev-reset').onclick = () => {
    const def = defRange();   // 重置回默认（一个月前 → 今天）
    Object.assign(state, { cat:'all', sev:'all', real:'all', kw:'', from:def.from, to:def.to });
    ['ev-cat','ev-sev','ev-real'].forEach(id => el.querySelector('#'+id).value = 'all');
    el.querySelector('#ev-from').value = def.from; el.querySelector('#ev-to').value = def.to; el.querySelector('#ev-kw').value = '';
    refresh(el);
  };
  refresh(el);
  return () => closeDrawer();
}

function match(e){
  if (state.cat !== 'all' && e.category !== state.cat) return false;
  if (state.sev === 'none'){ if (e.severity) return false; }
  else if (state.sev !== 'all' && e.severity !== state.sev) return false;
  if (state.real === 'real' && e.is_real !== true) return false;
  if (state.real === 'false' && e.is_real !== false) return false;
  if (state.real === 'unjudged' && (e.is_real === true || e.is_real === false)) return false;
  if (state.from && new Date(e.timestamp) < new Date(state.from + 'T00:00:00')) return false;
  if (state.to && new Date(e.timestamp) > new Date(state.to + 'T23:59:59')) return false;
  if (state.kw){
    const hay = [e.session_id, e.suggestion, e.analyze_result, JSON.stringify(e.attributes||{}), e.category].join(' ').toLowerCase();
    if (!hay.includes(state.kw.toLowerCase())) return false;
  }
  return true;
}

function refresh(el){
  const list = ALL.filter(match);
  el.querySelector('#ev-count').textContent = `匹配 ${list.length} / ${ALL.length} 条`;
  const box = el.querySelector('#ev-tbl');
  if (!list.length){ box.innerHTML = empty('没有匹配的事件'); return; }
  box.innerHTML = `<table class="tbl"><thead><tr>
    <th style="width:70px">图</th><th>时间</th><th>类别</th><th>严重度</th><th>置信</th><th>判定</th><th>定位</th><th>建议 / 摘要</th>
  </tr></thead><tbody>` + list.map(e => {
    const sug = (e.suggestion || '').slice(0, 40);
    return `<tr data-id="${e.id}">
      <td>${e.image_path ? `<img class="thumb" src="${imgUrl(e.image_path)}" loading="lazy" onerror="this.style.visibility='hidden'">` : '<span class="muted">—</span>'}</td>
      <td class="mono" style="white-space:nowrap">${fmtTime(e.timestamp)}</td>
      <td>${catBadge(e.category)}</td>
      <td>${e.severity ? sevBadge(e.severity) : '<span class="muted">—</span>'}</td>
      <td>${e.analysis_confidence ? `<span class="tag">${esc(e.analysis_confidence)}</span>` : '<span class="muted">—</span>'}</td>
      <td>${realBadge(e.is_real)}</td>
      <td>${e.lat!=null ? `<span class="tag">${(+e.lat).toFixed(4)}, ${(+e.lon).toFixed(4)}</span>` : '<span class="muted">—</span>'}</td>
      <td class="cell-ellipsis" title="${esc(e.suggestion||'')}">${sug ? esc(sug) : '<span class="muted">未分析</span>'}</td>
    </tr>`;
  }).join('') + `</tbody></table>`;
  box.querySelectorAll('tr[data-id]').forEach(tr => tr.onclick = () => openEventDetail(ALL.find(x => x.id == tr.dataset.id)));
}
