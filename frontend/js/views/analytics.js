// ============ ④ 统计 Analytics：原生 canvas 四图（无图表库依赖） ============
import { api } from '../api.js';
import { empty, errBox, esc } from '../ui.js';

// roundRect 兜底（旧浏览器）
if (typeof CanvasRenderingContext2D !== 'undefined' && !CanvasRenderingContext2D.prototype.roundRect){
  CanvasRenderingContext2D.prototype.roundRect = function(x,y,w,h){ this.rect(x,y,w,h); return this; };
}

const C = { axis:'#3a4a5c', grid:'rgba(255,255,255,.05)', text:'#9fb0c0',
  cat:'#2dd4bf', good:'#34d399', warn:'#f5a623', bad:'#f0574d', info:'#4c9fff', dim:'#647688' };
const FONT = '11px system-ui, "Microsoft YaHei", sans-serif';

export const skeleton = `
<div class="view-head"><div><div class="view-title">统计分析</div><div class="view-desc">基于最近 200 条事件前端聚合</div></div></div>
<div class="charts-grid">
  <div class="card chart-box"><div class="card-title"><span class="dot"></span>事件按类别</div><canvas id="c-cat"></canvas></div>
  <div class="card chart-box"><div class="card-title"><span class="dot"></span>严重度分布</div><canvas id="c-sev"></canvas></div>
  <div class="card chart-box"><div class="card-title"><span class="dot"></span>判定分布（真实 / 误检 / 未判定）</div><div style="position:relative"><canvas id="c-jud"></canvas><div class="donut-center" id="c-jud-c"></div></div></div>
  <div class="card chart-box"><div class="card-title"><span class="dot"></span>按日期趋势</div><canvas id="c-trend"></canvas></div>
</div>
<div class="note" id="an-note"></div>`;

function ctx2d(canvas){
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth || 600, h = canvas.clientHeight || 230;
  canvas.width = w * dpr; canvas.height = h * dpr;
  const ctx = canvas.getContext('2d'); ctx.scale(dpr, dpr);
  return { ctx, w, h };
}

// 竖条图
function barV(canvas, labels, values, color, { maxY = 0 } = {}){
  const { ctx, w, h } = ctx2d(canvas);
  const pad = { l: 34, r: 12, t: 14, b: 30 };
  const iw = w - pad.l - pad.r, ih = h - pad.t - pad.b;
  const max = maxY || Math.max(1, ...values);
  ctx.font = FONT; ctx.textAlign = 'right'; ctx.textBaseline = 'middle';
  for (let g = 0; g <= 4; g++){
    const y = pad.t + ih - (g/4)*ih;
    ctx.strokeStyle = C.grid; ctx.beginPath(); ctx.moveTo(pad.l, y); ctx.lineTo(w-pad.r, y); ctx.stroke();
    ctx.fillStyle = C.text; ctx.fillText(String(Math.round(max*g/4)), pad.l-6, y);
  }
  const n = values.length, bw = Math.min(46, (iw/n)*0.6);
  values.forEach((v, i) => {
    const x = pad.l + (iw/n)*(i+0.5);
    const bh = (v/max)*ih;
    ctx.fillStyle = color;
    ctx.beginPath();
    const r = 4; ctx.roundRect(x-bw/2, pad.t+ih-bh, bw, Math.max(2,bh), [r,r,0,0]); ctx.fill();
    ctx.fillStyle = C.text; ctx.textAlign='center'; ctx.fillText(String(v), x, pad.t+ih-bh-8);
    ctx.textAlign='center'; ctx.fillStyle=C.text;
    ctx.save(); ctx.translate(x, h-pad.b+8); ctx.fillText(labels[i], 0, 4); ctx.restore();
  });
  ctx.textAlign='left';
}

// 环形图
function donut(canvas, segs, center){
  const { ctx, w, h } = ctx2d(canvas);
  const cx = w/2, cy = h/2, R = Math.min(w,h)/2 - 18, r = R*0.62;
  const total = segs.reduce((s,x)=>s+x.value,0) || 1;
  let a = -Math.PI/2;
  segs.forEach(s => {
    const ang = (s.value/total)*Math.PI*2;
    ctx.beginPath(); ctx.moveTo(cx,cy);
    ctx.arc(cx,cy,R,a,a+ang); ctx.closePath();
    ctx.fillStyle = s.color; ctx.fill(); a += ang;
  });
  ctx.globalCompositeOperation='destination-out';
  ctx.beginPath(); ctx.arc(cx,cy,r,0,Math.PI*2); ctx.fill();
  ctx.globalCompositeOperation='source-over';
  if (center) document.getElementById(center).innerHTML =
    `<div class="dc-v">${total}</div><div class="dc-l">事件总数</div>`;
}

function line(canvas, labels, values){
  const { ctx, w, h } = ctx2d(canvas);
  const pad={l:30,r:12,t:14,b:26}, iw=w-pad.l-pad.r, ih=h-pad.t-pad.b;
  const max=Math.max(1,...values), n=values.length;
  ctx.font=FONT; ctx.textAlign='right'; ctx.textBaseline='middle';
  for(let g=0;g<=4;g++){const y=pad.t+ih-(g/4)*ih;ctx.strokeStyle=C.grid;ctx.beginPath();ctx.moveTo(pad.l,y);ctx.lineTo(w-pad.r,y);ctx.stroke();ctx.fillStyle=C.text;ctx.fillText(String(Math.round(max*g/4)),pad.l-5,y);}
  const pts=values.map((v,i)=>[pad.l+(n===1?iw/2:iw/(n-1)*i), pad.t+ih-(v/max)*ih]);
  ctx.beginPath();ctx.moveTo(pad.l,pad.t+ih);pts.forEach(p=>ctx.lineTo(p[0],p[1]));ctx.lineTo(w-pad.r,pad.t+ih);ctx.closePath();
  ctx.fillStyle='rgba(45,212,191,.12)';ctx.fill();
  ctx.beginPath();pts.forEach((p,i)=>i?ctx.lineTo(p[0],p[1]):ctx.moveTo(p[0],p[1]));
  ctx.strokeStyle=C.cat;ctx.lineWidth=2;ctx.stroke();ctx.lineWidth=1;
  pts.forEach(p=>{ctx.beginPath();ctx.arc(p[0],p[1],3,0,7);ctx.fillStyle=C.cat;ctx.fill();});
  ctx.fillStyle=C.text;ctx.textAlign='center';
  const step=Math.ceil(n/8);
  labels.forEach((l,i)=>{if(i%step===0||i===n-1)ctx.fillText(l,pts[i][0],h-pad.b+10);});
}

export async function mount(el){
  let events;
  try { events = await api.getEvents(); } catch(e){ el.innerHTML = errBox(e); return; }
  if (!events.length){ el.querySelector('.charts-grid').innerHTML = empty('暂无事件数据'); return; }

  const cnt = {}; events.forEach(e => cnt[e.category]=(cnt[e.category]||0)+1);
  const catItems = Object.entries(cnt).sort((a,b)=>b[1]-a[1]);
  barV(el.querySelector('#c-cat'), catItems.map(x=>x[0]), catItems.map(x=>x[1]), C.cat);

  const sev = {高:0,中:0,低:0,无:0};
  events.forEach(e => sev[e.severity || '无']++);
  barV(el.querySelector('#c-sev'), ['高','中','低','无'], [sev.高,sev.中,sev.低,sev.无], C.warn);

  const real=events.filter(e=>e.is_real===true).length, falseN=events.filter(e=>e.is_real===false).length;
  const unj = events.length - real - falseN;
  donut(el.querySelector('#c-jud'), [
    {label:'真实',value:real,color:C.good},{label:'误检',value:falseN,color:C.bad},{label:'未判定',value:unj,color:C.dim}
  ], 'c-jud-c');

  const byDay = {};
  events.forEach(e => { const d=new Date(e.timestamp); const k=`${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`; byDay[k]=(byDay[k]||0)+1; });
  const days=Object.entries(byDay).sort((a,b)=>a[0]<b[0]?-1:1);
  line(el.querySelector('#c-trend'), days.map(x=>x[0]), days.map(x=>x[1]));

  el.querySelector('#an-note').textContent = `统计范围：最近 ${events.length} 条事件（/api/events 上限 200）· 真实 ${real} / 误检 ${falseN} / 未判定 ${unj}`;
}
