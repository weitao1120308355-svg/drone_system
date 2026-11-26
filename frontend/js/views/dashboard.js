// ============ ① 总览 Dashboard ============
import { api, imgUrl } from '../api.js';
import { fmtShort, esc, empty, hbars, errBox } from '../ui.js';
import { eventListTags, eventSummary, openEventDetail } from '../event.js';

export const skeleton = `
<div class="view-head">
  <div><div class="view-title">巡检总览</div><div class="view-desc">当前库内巡检 / 事件 / 判定概况 · 点事件看详情</div></div>
  <div class="map-stats" id="d-src"></div>
</div>
<div class="kpi-row" id="d-kpi"></div>
<div class="dash-cols">
  <div class="card">
    <div class="card-title"><span class="dot"></span>最近事件 <span class="note" style="margin:0 0 0 auto" id="d-recent-count"></span></div>
    <div class="filterbar" id="d-filter">
      <div class="btn-group">
        <button class="btn sm active" data-days="7">近7天</button>
        <button class="btn sm" data-days="30">近30天</button>
        <button class="btn sm" data-days="0">全部</button>
      </div>
      <span class="filter-sep">|</span>
      <input class="input" type="date" id="d-from" title="开始日期">
      <span class="filter-sep">~</span>
      <input class="input" type="date" id="d-to" title="结束日期">
    </div>
    <div id="d-recent" class="recent-scroll"><div class="spin"></div></div>
  </div>
  <div class="card">
    <div class="card-title"><span class="dot"></span>类别分布 <span class="note" style="margin:0 0 0 auto">近 200 条</span></div>
    <div id="d-cat"><div class="spin"></div></div>
  </div>
</div>`;

const dstr = (d) => { const p = n => String(n).padStart(2, '0'); return `${d.getFullYear()}-${p(d.getMonth()+1)}-${p(d.getDate())}`; };
function rangeFromDays(days){
  if (!days) return { from: '', to: '' };
  const to = new Date(); const from = new Date(); from.setDate(from.getDate() - days);
  return { from: dstr(from), to: dstr(to) };
}
function inRange(e, range){
  if (!range.from && !range.to) return true;
  const t = new Date(e.timestamp);
  if (range.from && t < new Date(range.from + 'T00:00:00')) return false;
  if (range.to && t > new Date(range.to + 'T23:59:59')) return false;
  return true;
}

export async function mount(el){
  try {
    const [events, summary] = await Promise.all([api.getEvents(), api.getEventSummary()]);
    renderKpi(el, events, summary);
    renderCat(el, events);
    bindRecent(el, events, rangeFromDays(7));
  } catch (e) { el.innerHTML = errBox(e); }
}

function renderKpi(el, events, summary){
  const judged = events.filter(e => e.is_real !== null && e.is_real !== undefined).length;
  const real = events.filter(e => e.is_real === true).length;
  const falseN = events.filter(e => e.is_real === false).length;
  const geo = events.filter(e => e.lat != null && e.lon != null).length;
  const latest = events[0] ? events[0].timestamp : null;
  const K = (label, value, sub, tone) => `<div class="kpi ${tone||''}"><div class="k-label">${label}</div><div class="k-value">${value}</div><div class="k-sub">${sub||''}</div></div>`;
  el.querySelector('#d-kpi').innerHTML =
    K('巡检会话', summary.session_count, '有入库事件的会话', 'info') +
    K('事件总数', summary.event_count, '数据库全量') +
    K('已判定', judged, `近200 · 真实${real} 误检${falseN}`, judged ? 'good' : '') +
    K('误检', falseN, '近 200 条', falseN ? 'warn' : '') +
    K('已定位', geo, '含经纬度', 'info') +
    K('最近事件', latest ? fmtShort(latest) : '—', '时间');
  el.querySelector('#d-src').innerHTML =
    `<span class="pill">数据源 <b class="mono" style="color:var(--text-dim);font-weight:500">vp_data.db</b></span><span class="pill">只读</span>`;
}

function renderCat(el, events){
  const box = el.querySelector('#d-cat');
  const cnt = {}; for (const e of events) cnt[e.category] = (cnt[e.category] || 0) + 1;
  const items = Object.entries(cnt).map(([label, value]) => ({ label, value })).sort((a,b) => b.value - a.value);
  if (!items.length){ box.innerHTML = empty('暂无数据'); return; }
  hbars(box, items);
  box.insertAdjacentHTML('beforeend', `<div class="note">统计范围：最近 200 条事件</div>`);
}

function bindRecent(el, allEvents, range){
  const fromEl = el.querySelector('#d-from'), toEl = el.querySelector('#d-to');
  fromEl.value = range.from; toEl.value = range.to;
  const apply = () => { renderRecentList(el, allEvents, { from: fromEl.value, to: toEl.value }); };
  fromEl.onchange = apply; toEl.onchange = apply;
  el.querySelectorAll('#d-filter .btn').forEach(b => b.onclick = () => {
    el.querySelectorAll('#d-filter .btn').forEach(x => x.classList.remove('active'));
    b.classList.add('active');
    const r = rangeFromDays(parseInt(b.dataset.days, 10));
    fromEl.value = r.from; toEl.value = r.to;
    apply();
  });
  renderRecentList(el, allEvents, { from: fromEl.value, to: toEl.value });
}

function renderRecentList(el, allEvents, range){
  const box = el.querySelector('#d-recent');
  const list = allEvents.filter(e => inRange(e, range));
  el.querySelector('#d-recent-count').textContent = `${list.length} 条`;
  if (!list.length){ box.innerHTML = empty('该时间范围内没有事件'); return; }
  const CAP = 60;
  const show = list.slice(0, CAP);
  box.innerHTML = `<div class="recent-list">` + show.map(e => {
    const { category, severity, confidence, judgment } = eventListTags(e);
    const summary = eventSummary(e);
    const summaryText = esc(summary.text);
    return `
    <div class="recent-item" data-id="${e.id}">
      ${e.image_path ? `<img class="ri-thumb" src="${imgUrl(e.image_path)}" loading="lazy" onerror="this.style.visibility='hidden'">` : '<div class="ri-thumb"></div>'}
      <div class="ri-main">
        <div class="ri-top">${category} ${severity} ${confidence} ${judgment}</div>
        <div class="ri-summary${summary.missing ? ' muted' : ''}" title="${summaryText}">${summaryText}</div>
        <div class="ri-time">${fmtShort(e.timestamp)} · 会话 ${esc(e.session_id)}</div>
      </div>
      <span class="ri-arrow">›</span>
    </div>`;
  }).join('') + `</div>` + (list.length > CAP ? `<div class="note">仅显示前 ${CAP} 条</div>` : '');
  box.querySelectorAll('.recent-item').forEach(it => it.onclick = () => openEventDetail(allEvents.find(x => x.id == it.dataset.id)));
}
