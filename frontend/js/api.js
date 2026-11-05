// ============ REST 封装：所有后端 GET/POST 都从这里走 ============
async function _req(path, opts = {}){
  const res = await fetch(path, opts);
  let data = null;
  try { data = await res.json(); } catch { data = null; }
  if (!res.ok){
    throw new Error((data && data.error) || ('HTTP ' + res.status));
  }
  return data;
}

export const api = {
  // 结构化事件（最近 200 条，字段全：类别/严重度/判定/定位/建议/分析）
  getEvents: () => _req('/api/events').then(d => d.events),
  // 会话列表（目录级，全量，含 event_count）
  getSessions: () => _req('/api/snapshots').then(d => d.sessions),
  // 单会话详情（含 VLM 分析 HTML）
  getSession: (id) => _req('/api/snapshots/' + encodeURIComponent(id)),
  // 问答
  ask: (question) => _req('/api/qa', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ question })
  }),
  qaHistory: (limit = 50) => _req('/api/qa/history?limit=' + limit).then(d => d.history),
  // 清空问答会话记录（前端 /clear 命令）
  clearQaHistory: () => _req('/api/qa/history', { method: 'DELETE' }),
};

// 图片 URL 规整：库里是 snapshots\会话\itemsID_..-类别\1.jpg（反斜杠、无前导斜杠）
export function imgUrl(image_path){
  if (!image_path) return '';
  return '/' + String(image_path).replace(/\\/g, '/');
}
