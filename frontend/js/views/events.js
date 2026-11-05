// ============ ③ 事件 Events：筛选 + 列表 + 详情抽屉 ============
import { api, imgUrl } from '../api.js';
import { esc, sevBadge, realBadge, catBadge, fmtTime, md, openDrawer, closeDrawer, empty, errBox } from '../ui.js';

let ALL = [];
const state = { cat: 'all', sev: 'all', real: 'all', kw: '', from: '', to: '' };

export const skeleton = `
<div class="view-head">
  <div><div class="view-title">事件管理</div><div class="view-desc">按类别 / 严重度 / 判定 / 时间 / 关键词筛选</div></div>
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
<div class="ev-meta"><span id="ev-count">—</span><span class="note" style="margin:0">点击行查看详情</span></div>
<div class="card" style="padding:0;overflow:hidden"><div class="tbl-wrap" id="ev-tbl"><div class="spin"></div></div></div>`;

export async function mount(el){
  try { ALL = await api.getEvents(); } catch (e) { el.querySelector('#ev-tbl').innerHTML = errBox(e); return; }
  const cats = [...new Set(ALL.map(e => e.category))];
  const catSel = el.querySelector('#ev-cat');
  catSel.insertAdjacentHTML('beforeend', cats.map(c => `<option value="${esc(c)}">${esc(c)}</option>`).join(''));
  el.querySelector('#ev-cat').onchange = e => { state.cat = e.target.value; refresh(el); };
  el.querySelector('#ev-sev').onchange = e => { state.sev = e.target.value; refresh(el); };
  el.querySelector('#ev-real').onchange = e => { state.real = e.target.value; refresh(el); };
  el.querySelector('#ev-from').onchange = e => { state.from = e.target.value; refresh(el); };
  el.querySelector('#ev-to').onchange = e => { state.to = e.target.value; refresh(el); };
  el.querySelector('#ev-kw').oninput = e => { state.kw = e.target.value.trim(); refresh(el); };
  el.querySelector('#ev-reset').onclick = () => {
    Object.assign(state, { cat:'all', sev:'all', real:'all', kw:'', from:'', to:'' });
    ['ev-cat','ev-sev','ev-real'].forEach(id => el.querySelector('#'+id).value = 'all');
    el.querySelector('#ev-from').value = ''; el.querySelector('#ev-to').value = ''; el.querySelector('#ev-kw').value = '';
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
      <td>${sevBadge(e.severity)}</td>
      <td>${e.analysis_confidence ? `<span class="tag">${esc(e.analysis_confidence)}</span>` : '<span class="muted">—</span>'}</td>
      <td>${realBadge(e.is_real)}</td>
      <td>${e.lat!=null ? `<span class="tag">${(+e.lat).toFixed(4)}, ${(+e.lon).toFixed(4)}</span>` : '<span class="muted">—</span>'}</td>
      <td class="cell-ellipsis" title="${esc(e.suggestion||'')}">${sug ? esc(sug) : '<span class="muted">未分析</span>'}</td>
    </tr>`;
  }).join('') + `</tbody></table>`;
  box.querySelectorAll('tr[data-id]').forEach(tr => tr.onclick = () => openDetail(ALL.find(x => x.id == tr.dataset.id)));
}

function openDetail(e){
  if (!e) return;
  const attrs = Object.entries(e.attributes || {}).map(([k, v]) =>
    `<span class="tag"><span class="k">${esc(k)}</span><span class="v">${esc(typeof v === 'object' ? JSON.stringify(v) : v)}</span></span>`).join('');
  const body = `
    ${e.image_path ? `<img class="hero-img" src="${imgUrl(e.image_path)}" onerror="this.style.display='none'">` : ''}
    <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:14px">
      ${catBadge(e.category)} ${sevBadge(e.severity)} ${realBadge(e.is_real)}
      ${e.analysis_confidence ? `<span class="pill">置信度 ${esc(e.analysis_confidence)}</span>` : ''}
    </div>
    <div class="kv" style="margin-top:14px">
      <div><div class="k">时间</div><div class="v">${fmtTime(e.timestamp)}</div></div>
      <div><div class="k">会话</div><div class="v" style="font-size:12px">${esc(e.session_id)}</div></div>
      <div><div class="k">检测置信</div><div class="v">${e.det_confidence != null ? (+e.det_confidence).toFixed(3) : '—'}</div></div>
      <div><div class="k">触发 ID</div><div class="v" style="font-size:12px">${esc(e.trigger_id || '—')}</div></div>
      ${e.lat != null ? `<div><div class="k">经纬度</div><div class="v">${(+e.lat).toFixed(5)}, ${(+e.lon).toFixed(5)}</div></div>` : ''}
      ${e.alt_m != null ? `<div><div class="k">海拔 / 精度</div><div class="v">${e.alt_m}m ${e.h_acc_m!=null?('±'+e.h_acc_m+'m'):''}</div></div>` : ''}
    </div>
    ${attrs ? `<div class="card-title" style="margin-top:16px"><span class="dot"></span>类别属性</div><div class="attr-chips">${attrs}</div>` : ''}
    ${e.suggestion ? `<div class="card-title" style="margin-top:16px"><span class="dot"></span>处置建议</div><div class="md"><p>${esc(e.suggestion)}</p></div>` : ''}
    ${e.analyze_result ? `<div class="card-title" style="margin-top:16px"><span class="dot"></span>VLM 分析</div><div class="md">${md(e.analyze_result)}</div>` : '<div class="note" style="margin-top:16px">该事件尚未 VLM 分析（仅检测阶段记录）</div>'}
  `;
  const dw = openDrawer({
    title: `<span class="mono" style="font-size:13px">#${e.id}</span> 事件详情`,
    body,
  });
}
