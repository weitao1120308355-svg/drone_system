// ============ ⑥ 地图 Map：原生 canvas 散点（不依赖外网瓦片，内网可用） ============
import { api } from '../api.js';
import { esc, empty, errBox } from '../ui.js';

const CATCOLOR = { car:'#4c9fff', truck:'#2dd4bf', person:'#f5a623', 'Road cracks':'#f0574d', 'Road signs':'#a78bfa', muck:'#647688' };
const fallback = ['#4c9fff','#2dd4bf','#f5a623','#f0574d','#a78bfa','#647688','#34d399'];

export const skeleton = `
<div class="view-head">
  <div><div class="view-title">事件定位</div><div class="view-desc">事件经纬度落点（WGS84）· 仅含已定位事件</div></div>
  <div class="map-stats" id="mp-stats"></div>
</div>
<div class="map-wrap">
  <canvas class="map-canvas" id="mp-c"></canvas>
  <div class="map-legend" id="mp-legend"></div>
  <div class="map-tip" id="mp-tip" style="display:none"></div>
</div>`;

export async function mount(el){
  let events;
  try { events = await api.getEvents(); } catch(e){ el.innerHTML = errBox(e); return; }
  const pts = events.filter(e => e.lat != null && e.lon != null && e.lat !== 0);
  const cv = el.querySelector('#mp-c');
  const tip = el.querySelector('#mp-tip');
  el.querySelector('#mp-stats').innerHTML =
    `<span class="pill">有定位 <b style="color:var(--text);font-weight:600">${pts.length}</b> / ${events.length}</span>` +
    (pts.length ? '' : '<span class="pill">遥测含 lat/lon 时自动落点</span>');

  // 类别图例
  const cats = [...new Set(pts.map(p => p.category))];
  el.querySelector('#mp-legend').innerHTML = cats.map((c,i) =>
    `<div class="lg"><span class="sw" style="background:${CATCOLOR[c]||fallback[i%fallback.length]}"></span>${esc(c)} (${pts.filter(p=>p.category===c).length})</div>`).join('');

  if (!pts.length){
    const { ctx } = setup(cv);
    ctx.clearRect(0,0,cv.clientWidth,cv.clientHeight);
    ctx.fillStyle = '#647688'; ctx.font = '14px system-ui'; ctx.textAlign='center';
    ctx.fillText('暂无带经纬度的事件', cv.clientWidth/2, cv.clientHeight/2);
    return;
  }

  const W = cv.clientWidth, H = cv.clientHeight;
  const lats = pts.map(p=>+p.lat), lons = pts.map(p=>+p.lon);
  const minLa=Math.min(...lats), maxLa=Math.max(...lats), minLo=Math.min(...lons), maxLo=Math.max(...lons);
  const pad = 46;
  const spanLa = (maxLa-minLa) || 1e-5, spanLo = (maxLo-minLo) || 1e-5;
  // 保持纵横比
  const k = Math.min((W-2*pad)/spanLo, (H-2*pad)/spanLa);
  const ox = W/2 - (minLo+spanLo/2)*k, oy = H/2 + (minLa+spanLa/2)*k;
  const X = lon => ox + lon*k, Y = lat => oy - lat*k;

  function draw(hover){
    const { ctx } = setup(cv);
    ctx.clearRect(0,0,W,H);
    // 网格
    ctx.strokeStyle='rgba(255,255,255,.05)'; ctx.fillStyle='#647688'; ctx.font='10px monospace'; ctx.textAlign='left';
    const steps = 5;
    for(let i=0;i<=steps;i++){
      const la=minLa+spanLa*i/steps, lo=minLo+spanLo*i/steps;
      ctx.beginPath();ctx.moveTo(X(lo),0);ctx.lineTo(X(lo),H);ctx.stroke();
      ctx.beginPath();ctx.moveTo(0,Y(la));ctx.lineTo(W,Y(la));ctx.stroke();
      ctx.fillText(la.toFixed(4), 4, Y(la)-3);
      ctx.fillText(lo.toFixed(4), X(lo)+3, H-4);
    }
    // 点
    pts.forEach(p => {
      const x=X(+p.lon), y=Y(+p.lat);
      const col = CATCOLOR[p.category] || fallback[(p.category.length)%fallback.length];
      ctx.beginPath(); ctx.arc(x,y, hover && hover===p ? 7:4.5, 0, 7);
      ctx.fillStyle=col; ctx.fill();
      if (hover && hover===p){ ctx.strokeStyle='#fff'; ctx.lineWidth=1.5; ctx.stroke(); ctx.lineWidth=1; }
    });
  }

  function setup(c){ const dpr=window.devicePixelRatio||1; c.width=W*dpr; c.height=H*dpr; const ctx=c.getContext('2d'); ctx.scale(dpr,dpr); return {ctx}; }
  draw();

  let lastHover=null;
  cv.onmousemove = (ev) => {
    const r = cv.getBoundingClientRect(); const mx=ev.clientX-r.left, my=ev.clientY-r.top;
    let best=null, bd=100;
    pts.forEach(p => { const dx=X(+p.lon)-mx, dy=Y(+p.lat)-my, d=dx*dx+dy*dy; if(d<bd){bd=d;best=p;} });
    if (best){
      const sx=ev.clientX-r.left, sy=ev.clientY-r.top;
      tip.style.display='block';
      tip.style.left=Math.min(sx+14, W-250)+'px'; tip.style.top=(sy+14)+'px';
      tip.innerHTML=`<div class="mt-c">${esc(best.category)} #${best.id}</div>
        <div class="mt-m">${(+best.lat).toFixed(5)}, ${(+best.lon).toFixed(5)}</div>
        <div class="mt-m">${best.timestamp ? new Date(best.timestamp).toLocaleString('zh-CN',{hour12:false}) : ''} ${best.severity?('· 严重度'+esc(best.severity)):''}</div>`;
      draw(best);
    } else { tip.style.display='none'; if(lastHover) draw(lastHover=null); }
  };
  cv.onmouseleave = () => { tip.style.display='none'; lastHover=null; draw(null); };
}
