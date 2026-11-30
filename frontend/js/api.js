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

async function _askStream(question, onFrame, signal){
  const res = await fetch('/api/qa/stream', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ question }), signal,
  });
  if (!res.ok){
    const data = await res.json().catch(() => null);
    throw new Error(data?.error || ('HTTP ' + res.status));
  }
  if (!res.body) throw new Error('没有收到回答数据');

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  try {
    while (true){
      const { value, done } = await reader.read();
      if (done) throw new Error('回答在完成前中断');
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split('\n');
      buffer = lines.pop();
      for (const line of lines){
        if (!line.trim()) continue;
        const frame = JSON.parse(line);
        if (frame.type === 'error') throw new Error(frame.message || '提问失败');
        if (frame.type === 'done') return frame.result;
        onFrame(frame);
      }
    }
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

export const api = {
  // 结构化事件，可按巡检连接筛选，最多返回最近 200 条。
  getEvents: (sessionId) => {
    const path = sessionId ? '/api/events?session_id=' + encodeURIComponent(sessionId) : '/api/events';
    return _req(path).then(d => d.events);
  },
  getEventSummary: () => _req('/api/events/summary'),
  getEvent: (id) => _req('/api/events/' + encodeURIComponent(id)).then(d => d.event),
  getInspections: () => _req('/api/inspections'),
  getInspectionEvents: (id) => _req('/api/inspections/' + encodeURIComponent(id) + '/events').then(d => d.events),
  // 会话列表（目录级，全量，含 event_count）
  getSessions: () => _req('/api/snapshots').then(d => d.sessions),
  // 单会话详情（含 VLM 分析 HTML）
  getSession: (id) => _req('/api/snapshots/' + encodeURIComponent(id)),
  // 问答
  askStream: _askStream,
  qaHistory: () => _req('/api/qa/history'),
  endQaSession: () => _req('/api/qa/session', { method: 'DELETE' }),
};

// 图片 URL 规整：库里是 snapshots\会话\itemsID_..-类别\1.jpg（反斜杠、无前导斜杠）
export function imgUrl(image_path){
  if (!image_path) return '';
  return '/' + String(image_path).replace(/\\/g, '/');
}
