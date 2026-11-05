// ============ 事件：共享徽章 + 详情抽屉（总览 / 实时 / 事件 三处复用） ============
import { imgUrl, api } from './api.js';
import { esc, sevBadge, realBadge, catBadge, fmtTime, md, openDrawer } from './ui.js';

// 列表徽章：类别 + 严重度(有才显示) + 状态。
// 有分析结果(analyzed)但未结构化判定 → 显示"已分析"；无结果 → "未分析"。不再出现孤立 "—"
export function eventBadges(e, analyzed = false){
  let h = catBadge(e.category || '未知');
  if (e.severity) h += ' ' + sevBadge(e.severity);
  if (e.is_real === true) h += ' ' + realBadge(true);
  else if (e.is_real === false) h += ' ' + realBadge(false);
  else h += ' ' + (analyzed ? '<span class="pill">已分析</span>' : '<span class="pill">未分析</span>');
  return h;
}

// 完整事件详情抽屉（数据来自 /api/events：类别/尺寸/位置/速度/建议/LLM分析）
export function openEventDetail(e){
  if (!e) return;
  const a = e.attributes || {};
  const pulled = new Set(['box_w', 'box_h', 'velocity']);
  const kv = [
    ['时间', fmtTime(e.timestamp)],
    ['会话', e.session_id || '—'],
    ['检测置信', e.det_confidence != null ? (+e.det_confidence).toFixed(3) : '—'],
    ['触发 ID', e.trigger_id || '—'],
  ];
  if (e.lat != null && e.lon != null)
    kv.push(['位置', `${(+e.lat).toFixed(5)}, ${(+e.lon).toFixed(5)}` + (e.alt_m != null ? ` · ${e.alt_m}m` : '') + (e.h_acc_m != null ? ` (±${e.h_acc_m}m)` : '')]);
  if (a.box_w != null && a.box_h != null) kv.push(['尺寸(框)', `${Math.round(+a.box_w)} × ${Math.round(+a.box_h)} px`]);
  if (a.velocity != null) kv.push(['速度', String(a.velocity)]);

  const rest = Object.entries(a).filter(([k]) => !pulled.has(k));
  const restChips = rest.length ? rest.map(([k, v]) =>
    `<span class="tag"><span class="k">${esc(k)}</span><span class="v">${esc(typeof v === 'object' ? JSON.stringify(v) : v)}</span></span>`).join('') : '';

  const body = `
    ${e.image_path ? `<img class="hero-img" src="${imgUrl(e.image_path)}" onerror="this.style.display='none'">` : ''}
    <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:14px">${eventBadges(e)}</div>
    <div class="kv" style="margin-top:14px">${kv.map(([k, v]) =>
      `<div><div class="k">${esc(k)}</div><div class="v" style="font-size:${k === '会话' || k === '位置' ? '12px' : '13px'}">${v}</div></div>`).join('')}</div>
    ${restChips ? `<div class="card-title" style="margin-top:16px"><span class="dot"></span>其他属性</div><div class="attr-chips">${restChips}</div>` : ''}
    ${e.suggestion ? `<div class="card-title" style="margin-top:16px"><span class="dot"></span>处置建议</div><div class="md"><p>${esc(e.suggestion)}</p></div>` : ''}
    <div class="card-title" style="margin-top:16px"><span class="dot"></span>VLM 分析</div>
    ${e.analyze_result
      ? `<div class="md">${md(e.analyze_result)}</div>`
      : `<div id="vlm-slot" class="note">加载中…</div>`}
  `;
  openDrawer({ title: `<span class="mono" style="font-size:13px">#${e.id}</span> 事件详情`, body });
  if (!e.analyze_result) fillVlmSlot(e);
}

// 库里没有分析结果 → 取 analyze_results.md（文件是分析结果的真正来源）补进抽屉
function parseSessionFolder(image_path){
  const m = String(image_path || '').replace(/\\/g, '/').match(/^snapshots\/([^/]+)\/(.+?)\/\d+\.jpg$/);
  return m ? { session: m[1], folder: m[2] } : null;
}
async function fillVlmSlot(e){
  const t = parseSessionFolder(e.image_path);
  if (!t || !document.getElementById('vlm-slot')) return;
  fillVlmSlotBy(t.session, t.folder, '该事件尚未 VLM 分析（仅检测阶段记录）');
}
async function fillVlmSlotBy(session, folder, fallbackMsg){
  const html = await fetchAnalysis(session, folder);
  const slot = document.getElementById('vlm-slot');
  if (!slot) return;
  slot.outerHTML = html ? `<div class="md">${html}</div>` : `<div class="note">${esc(fallbackMsg || '未加载到分析内容')}</div>`;
}
async function fetchAnalysis(session, folder){
  try {
    const d = await api.getSession(session);
    const ev = (d.events || []).find(x => x.folder === folder);
    return (ev && ev.analyze) || null;
  } catch { return null; }
}

// 用 /api/events 按 folder 匹配完整事件（实时 feed 的事件是目录形状，用它补全结构化字段）
export function findEventByFolder(events, folder){
  if (!events || !folder) return null;
  return events.find(x => (x.image_path || '').includes(folder)) || null;
}

// 兜底详情：目录形状（会话/目录/图/是否已分析），用于结构化数据还没落库的刚触发事件
export function openBasicEventDetail({ session, folder, has_analyze }){
  const cat = folder ? folder.split('-').pop() : '未知';
  const body = `
    <img class="hero-img" src="/snapshots/${esc(session)}/${esc(folder)}/1.jpg" onerror="this.style.display='none'">
    <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:14px">${catBadge(cat)}</div>
    <div class="kv" style="margin-top:14px">
      <div><div class="k">会话</div><div class="v" style="font-size:12px">${esc(session)}</div></div>
      <div><div class="k">VLM</div><div class="v">${has_analyze ? '已分析' : '未分析'}</div></div>
    </div>
    ${has_analyze
      ? `<div class="card-title" style="margin-top:16px"><span class="dot"></span>VLM 分析</div><div id="vlm-slot" class="note">加载中…</div>`
      : `<div class="note" style="margin-top:16px">该事件尚未 VLM 分析（可能刚触发，等待 VLM 判定）</div>`}
  `;
  openDrawer({ title: `事件 ${esc(folder || '')}`, body });
  if (has_analyze) fillVlmSlotBy(session, folder, '未加载到分析内容');
}
