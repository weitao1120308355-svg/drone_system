// ============ 通用组件与工具（无依赖） ============
export const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;' }[c]));

// 统一时间格式：2026年11月06日09:47:38
export function fmtTime(iso){
  if (!iso) return '—';
  const d = (iso instanceof Date) ? iso : new Date(iso);
  if (isNaN(d)) return String(iso);
  const p = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}年${p(d.getMonth()+1)}月${p(d.getDate())}日${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}
export function fmtShort(iso){ return fmtTime(iso); }   // 全量统一格式后与 fmtTime 相同，保留别名兼容旧调用

// 事件文件夹名里的时间：itemsID_1083-2026-11-06_09-47-38-405260-car → 2026-11-06_09-47-38
// （末尾 405260 是微秒，仅用于保证同一秒内两个事件文件夹名不撞，不参与显示）
export function folderStamp(folder){
  const m = String(folder || '').match(/itemsID_\d+-(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})/);
  return m ? m[1] : '';
}
export function fmtFolderTime(stamp){
  const m = String(stamp || '').match(/^(\d{4})-(\d{2})-(\d{2})_(\d{2})-(\d{2})-(\d{2})/);
  if (!m) return '—';
  return `${m[1]}年${m[2]}月${m[3]}日${m[4]}:${m[5]}:${m[6]}`;
}

export function sevBadge(sev){
  const map = { '高': ['sev-high','高'], '中': ['sev-mid','中'], '低': ['sev-low','低'] };
  const m = map[sev];
  return m ? `<span class="badge ${m[0]}">${m[1]}危</span>` : `<span class="badge sev-none">—</span>`;
}
export function realBadge(v){
  if (v === true)  return `<span class="badge real">真实</span>`;
  if (v === false) return `<span class="badge false">误检</span>`;
  return `<span class="badge unjudged">未判定</span>`;
}
export function catBadge(c){ return `<span class="badge cat">${esc(c)}</span>`; }

export function toast(msg, type = 'info'){
  const root = document.getElementById('toast-root');
  const t = document.createElement('div');
  t.className = 'toast ' + type; t.textContent = msg;
  root.appendChild(t);
  setTimeout(() => { t.style.opacity = '0'; t.style.transition = 'opacity .3s'; setTimeout(() => t.remove(), 300); }, 2600);
}
export function spinner(){ return `<div class="spin"></div>`; }
export function empty(msg, ic = '◇'){ return `<div class="empty"><span class="ic">${ic}</span>${esc(msg)}</div>`; }
export function errBox(e){ return `<div class="err-box">加载失败：${esc((e && e.message) || e)}</div>`; }

// 极简 Markdown → HTML（标题 / 列表 / 粗体 / 行内代码 / 管道表格 / 段落），先转义防注入
export function md(src){
  if (!src) return '';
  const lines = String(src).replace(/\r\n/g, '\n').split('\n');
  let html = '', i = 0;
  const inline = (s) => esc(s)
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  while (i < lines.length){
    const line = lines[i];
    if (/^\s*$/.test(line)) { i++; continue; }
    if (/^\s*\|/.test(line) && lines[i+1] && /^\s*\|[\s:|-]+\|\s*$/.test(lines[i+1])){
      const head = line.trim().replace(/^\||\|$/g,'').split('|').map(x=>x.trim());
      i += 2;
      let rows = [];
      while (i < lines.length && /^\s*\|/.test(lines[i])){ rows.push(lines[i].trim().replace(/^\||\|$/g,'').split('|').map(x=>x.trim())); i++; }
      html += '<table><thead><tr>' + head.map(h=>`<th>${inline(h)}</th>`).join('') + '</tr></thead><tbody>';
      html += rows.map(r=>'<tr>'+head.map((_,c)=>`<td>${inline(r[c] ?? '')}</td>`).join('')+'</tr>').join('');
      html += '</tbody></table>';
      continue;
    }
    const h = line.match(/^\s*(#{1,4})\s+(.*)$/);
    if (h){ const lv = Math.min(h[1].length+2, 5); html += `<h${lv}>${inline(h[2])}</h${lv}>`; i++; continue; }
    if (/^\s*[-*]\s+/.test(line)){
      let items = [];
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])){ items.push(inline(lines[i].replace(/^\s*[-*]\s+/,''))); i++; }
      html += '<ul>' + items.map(x=>`<li>${x}</li>`).join('') + '</ul>'; continue;
    }
    html += `<p>${inline(line)}</p>`; i++;
  }
  return html;
}

// 抽屉
let drawerMask = null;
export function openDrawer({ title, body, footer }){
  const root = document.getElementById('drawer-root');
  root.innerHTML = `<div class="drawer-mask" id="dw-mask"></div>
    <aside class="drawer" id="dw">
      <div class="drawer-head"><div class="drawer-title">${title||''}</div><button class="drawer-x" id="dw-x">×</button></div>
      <div class="drawer-body">${body||''}</div>
      ${footer ? `<div class="drawer-foot">${footer}</div>` : ''}
    </aside>`;
  drawerMask = document.getElementById('dw-mask');
  requestAnimationFrame(() => { drawerMask.classList.add('show'); document.getElementById('dw').classList.add('show'); });
  drawerMask.onclick = closeDrawer;
  document.getElementById('dw-x').onclick = closeDrawer;
  document.addEventListener('keydown', _dwKey);
  return document.getElementById('dw');
}
function _dwKey(e){ if (e.key === 'Escape') closeDrawer(); }
export function closeDrawer(){
  const m = document.getElementById('dw-mask'), d = document.getElementById('dw');
  if (m) m.classList.remove('show'); if (d) d.classList.remove('show');
  document.removeEventListener('keydown', _dwKey);
  setTimeout(() => { const r = document.getElementById('drawer-root'); if (r) r.innerHTML = ''; }, 220);
}

// 通用横向条形（dashboard / analytics 复用）
export function hbars(container, items, { unit = '' } = {}){
  const max = Math.max(1, ...items.map(x => x.value));
  container.innerHTML = items.map(x => `
    <div class="hbar">
      <div class="hb-label" title="${esc(x.label)}">${esc(x.label)}</div>
      <div class="hb-track"><div class="hb-fill" style="width:${(x.value/max*100).toFixed(1)}%"></div></div>
      <div class="hb-val">${x.value}${unit}</div>
    </div>`).join('');
}
