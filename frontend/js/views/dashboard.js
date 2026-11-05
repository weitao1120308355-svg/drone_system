// ============ ① 总览 Dashboard ============
import { api, imgUrl } from '../api.js';
import { sevBadge, realBadge, catBadge, fmtShort, esc, empty, hbars, errBox } from '../ui.js';

export const skeleton = `
<div class="view-head">
  <div><div class="view-title">巡检总览</div><div class="view-desc">当前库内巡检 / 事件 / 判定概况</div></div>
  <div class="map-stats" id="d-src"></div>
</div>
<div class="kpi-row" id="d-kpi"></div>
<div class="dash-cols">
  <div class="card"><div class="card-title"><span class="dot"></span>最近事件</div><div id="d-recent"><div class="spin"></div></div></div>
  <div class="card"><div class="card-title"><span class="dot"></span>类别分布 <span class="note" style="margin:0 0 0 4px">近 200 条</span></div><div id="d-cat"><div class="spin"></div></div></div>
</div>`;

export async function mount(el){
  try {
    const [events, sessions] = await Promise.all([api.getEvents(), api.getSessions()]);
    renderKpi(el, events, sessions);
    renderRecent(el, events);
    renderCat(el, events);
  } catch (e) {
    el.innerHTML = errBox(e);
  }
}

function renderKpi(el, events, sessions){
  const total = sessions.reduce((s, x) => s + (x.event_count || 0), 0);
  const judged = events.filter(e => e.is_real !== null && e.is_real !== undefined).length;
  const real = events.filter(e => e.is_real === true).length;
  const falseN = events.filter(e => e.is_real === false).length;
  const geo = events.filter(e => e.lat != null && e.lon != null).length;
  const latest = events[0] ? events[0].timestamp : null;
  const K = (label, value, sub, tone) => `<div class="kpi ${tone||''}"><div class="k-label">${label}</div><div class="k-value">${value}</div><div class="k-sub">${sub||''}</div></div>`;
  el.querySelector('#d-kpi').innerHTML =
    K('巡检次数', sessions.length, '会话总数', 'info') +
    K('事件总数', total, '目录级全量') +
    K('已判定', judged, `近200 · 真实${real} 误检${falseN}`, judged ? 'good' : '') +
    K('误检', falseN, '近 200 条', falseN ? 'warn' : '') +
    K('已定位', geo, '含经纬度', 'info') +
    K('最近事件', latest ? fmtShort(latest) : '—', '时间');
  el.querySelector('#d-src').innerHTML =
    `<span class="pill">数据源 <b class="mono" style="color:var(--text-dim);font-weight:500">vp_data.db</b></span>
     <span class="pill">只读</span>`;
}

function renderRecent(el, events){
  const box = el.querySelector('#d-recent');
  if (!events.length){ box.innerHTML = empty('暂无事件'); return; }
  box.innerHTML = `<div class="recent-list">` + events.slice(0, 8).map(e => `
    <div class="recent-item">
      ${e.image_path ? `<img class="ri-thumb" src="${imgUrl(e.image_path)}" loading="lazy" onerror="this.style.visibility='hidden'">` : '<div class="ri-thumb"></div>'}
      <div class="ri-main">
        <div class="ri-top">${catBadge(e.category)} ${sevBadge(e.severity)} ${realBadge(e.is_real)}</div>
        <div class="ri-time">${fmtShort(e.timestamp)} · 会话 ${esc(e.session_id)}</div>
      </div>
    </div>`).join('') + `</div>`;
}

function renderCat(el, events){
  const box = el.querySelector('#d-cat');
  const cnt = {};
  for (const e of events) cnt[e.category] = (cnt[e.category] || 0) + 1;
  const items = Object.entries(cnt).map(([label, value]) => ({ label, value })).sort((a,b) => b.value - a.value);
  if (!items.length){ box.innerHTML = empty('暂无数据'); return; }
  hbars(box, items);
  box.insertAdjacentHTML('beforeend', `<div class="note">统计范围：最近 200 条事件</div>`);
}
