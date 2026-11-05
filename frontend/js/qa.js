        const historyBox = document.getElementById('history');

        function esc(s) {
            return String(s).replace(/[&<>"]/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[ch]));
        }

        function renderTable(rows) {
            if (!rows || !rows.length) return '<div class="empty">无数据</div>';
            const cols = Object.keys(rows[0]);
            let html = '<table><tr>' + cols.map(c => `<th>${esc(c)}</th>`).join('') + '</tr>';
            for (const r of rows) {
                html += '<tr>' + cols.map(c => `<td>${r[c] === null || r[c] === undefined ? '' : esc(r[c])}</td>`).join('') + '</tr>';
            }
            return html + '</table>';
        }

        function renderCard(item, withRows) {
            const modeText = item.mode === 'aggregate' ? '分组统计' : '事件明细';
            const card = document.createElement('div');
            card.className = 'card';
            let html = `
                <div class="card-head">
                    <span class="card-q">${esc(item.question)}</span>
                    <span class="card-time">${esc(item.time || '')}</span>
                </div>
                <div class="meta">${modeText}，共 ${item.total} 条</div>
                <div class="answer">${esc(item.answer || '')}</div>
                <details><summary>查询条件</summary><pre>${esc(JSON.stringify(item.filters, null, 2))}</pre></details>`;
            if (withRows) {
                html += `<details><summary>数据（展示 ${item.rows.length} 条）</summary>${renderTable(item.rows)}</details>`;
            }
            card.innerHTML = html;
            return card;
        }

        async function loadHistory() {
            try {
                const resp = await fetch('/api/qa/history?limit=50');
                const data = await resp.json();
                historyBox.innerHTML = '';
                const items = data.history || [];
                if (!items.length) {
                    historyBox.innerHTML = '<div class="empty">还没有问答记录</div>';
                    return;
                }
                for (const item of items) historyBox.appendChild(renderCard(item, false));
            } catch (e) {
                console.error('loadHistory failed', e);
            }
        }

        async function ask() {
            const q = document.getElementById('question').value.trim();
            if (!q) return;
            const btn = document.getElementById('askBtn');
            const errBox = document.getElementById('error');
            btn.disabled = true;
            btn.textContent = '查询中…';
            errBox.style.display = 'none';
            try {
                const resp = await fetch('/api/qa', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({question: q})
                });
                const data = await resp.json();
                if (!resp.ok) throw new Error(data.error || ('HTTP ' + resp.status));
                data.time = new Date().toLocaleString('zh-CN', {hour12: false});
                historyBox.insertAdjacentElement('afterbegin', renderCard(data, true));
                document.getElementById('question').value = '';
            } catch (e) {
                errBox.textContent = e.message;
                errBox.style.display = 'block';
            } finally {
                btn.disabled = false;
                btn.textContent = '提问';
            }
        }

        loadHistory();
    

// HTML 里的内联 onclick / onkeydown 需要全局可见
window.ask = ask;