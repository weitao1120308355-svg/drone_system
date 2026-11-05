    // ==================== 视频流播放（Socket.IO 图片帧） ====================
    document.addEventListener('DOMContentLoaded', function() {
        const videoFrame = document.getElementById('videoFrame');
        const rtspUrlInput = document.getElementById('rtspUrl');
        const startBtn = document.getElementById('startBtn');
        const stopBtn = document.getElementById('stopBtn');
        const fpsDisplay = document.getElementById('fpsDisplay');

        const currentJobId = "RES2";
        const FRAME_EVENT = 'new_frame';   // 后端 AsyncFrameEncoder 发送帧的事件名

        const socket = io();  // 与页面同源；前端独立部署时改为 io('http://后端地址')

        let latestFrame = null;        // 只保留最新一帧，旧帧直接丢弃
        let renderScheduled = false;
        let lastBlobUrl = null;
        let frameCount = 0;
        let lastFpsTime = performance.now();

        // 把后端发来的数据转成 <img> 可用的 src
        // 后端格式：{ client_id, frame(JPEG 二进制), fps, Speed, avgSpeed, cur_time, items_info }
        function toImageSrc(payload) {
            let data = payload;
            if (data && typeof data === 'object'
                && !(data instanceof ArrayBuffer) && !ArrayBuffer.isView(data)) {
                data = data.frame || data.image || data.data || data.jpeg;
            }
            // 二进制：浏览器端 Socket.IO 收到的 bytes 是 ArrayBuffer
            if (data instanceof ArrayBuffer || ArrayBuffer.isView(data)) {
                const blob = new Blob([data], { type: 'image/jpeg' });
                return { src: URL.createObjectURL(blob), isBlob: true };
            }
            // base64 字符串（兼容）
            if (typeof data === 'string') {
                const src = data.startsWith('data:') ? data : 'data:image/jpeg;base64,' + data;
                return { src: src, isBlob: false };
            }
            return null;
        }

        function render() {
            renderScheduled = false;
            if (!latestFrame) return;
            const result = toImageSrc(latestFrame);
            latestFrame = null;
            if (!result) return;

            videoFrame.src = result.src;
            // 释放上一帧的 Blob URL，避免内存泄漏
            if (lastBlobUrl) URL.revokeObjectURL(lastBlobUrl);
            lastBlobUrl = result.isBlob ? result.src : null;
        }

        // 接收图片帧
        socket.on(FRAME_EVENT, function(data) {
            latestFrame = data;

            // FPS 显示：优先用后端算好的，没有则前端自己统计
            if (data && typeof data.fps === 'number') {
                fpsDisplay.textContent = 'FPS: ' + data.fps.toFixed(1);
            } else {
                frameCount++;
                const now = performance.now();
                if (now - lastFpsTime >= 1000) {
                    fpsDisplay.textContent = 'FPS: ' + (frameCount * 1000 / (now - lastFpsTime)).toFixed(1);
                    frameCount = 0;
                    lastFpsTime = now;
                }
            }

            if (!renderScheduled) {
                renderScheduled = true;
                requestAnimationFrame(render);
            }
        });

        // 清空画面
        function clearVideo() {
            latestFrame = null;
            if (lastBlobUrl) {
                URL.revokeObjectURL(lastBlobUrl);
                lastBlobUrl = null;
            }
            videoFrame.removeAttribute('src');
            frameCount = 0;
            lastFpsTime = performance.now();
        }

        // 流启动成功
        socket.on('stream_prepared', function(data) {
            // 刷新快照列表
            loadSnapshots();
            fpsDisplay.textContent = '等待画面...';
        });

        // 处理错误
        socket.on('stream_error', function(data) {
            console.error('流错误:', data.error);
            alert('错误: ' + data.error);
            clearVideo();
            fpsDisplay.textContent = '已停止';
            startBtn.disabled = false;
            stopBtn.disabled = true;
        });

        // 连接状态
        socket.on('connection_status', function(data) {
            console.log('连接状态:', data.status);
            loadSnapshots();
        });

        // 开始播放
        startBtn.addEventListener('click', function() {
            if (rtspUrlInput.value.trim() === '') {
                alert('请输入RTSP地址');
                return;
            }

            // 清空之前的画面
            clearVideo();

            // 发送启动流请求
            socket.emit('start_stream', { jobId: currentJobId, rtsp_url: rtspUrlInput.value });
            fpsDisplay.textContent = '启动中...';
            startBtn.disabled = true;
            stopBtn.disabled = false;
        });

        // 停止播放
        stopBtn.addEventListener('click', function() {
            socket.emit('stop_stream', { jobId: currentJobId });
            clearVideo();
            fpsDisplay.textContent = '已停止';
            startBtn.disabled = false;
            stopBtn.disabled = true;
        });

        // 默认示例 RTSP 地址
        rtspUrlInput.value = 'D:/原始视频素材/9.29/resize/1.mp4';
    });

    // ==================== 事件快照相关代码（保持不变） ====================
    let sessions = [];

    // 快照列表轮询
    let snapshotListPollingTimer = null;
    const SNAPSHOT_LIST_POLL_INTERVAL = 2000;  // 每2秒检查一次

    let expandedSessionId = null;
    let sessionsData = {};

    function startSnapshotListPolling() {
        if (snapshotListPollingTimer) return;
        snapshotListPollingTimer = setInterval(() => {
            loadSnapshots();
        }, SNAPSHOT_LIST_POLL_INTERVAL);
    }

    async function loadSnapshots() {
        try {
            const response = await fetch('/api/snapshots');
            const data = await response.json();
            sessions = data.sessions || [];
            renderSessions();
        } catch (error) {
            document.getElementById('snapshotContent').innerHTML =
                '<div class="error">加载失败: ' + error.message + '</div>';
        }
    }

    function renderSessions() {
        const content = document.getElementById('snapshotContent');

        if (sessions.length === 0) {
            content.innerHTML = `
                <div class="empty-state">
                    <h3>暂无事件快照</h3>
                    <p>当有新的事件被触发时，会自动显示在这里</p>
                </div>
            `;
            return;
        }

        content.innerHTML = sessions.map(session => `
            <div class="session-card" id="session_card_${session.id}">
                <div class="session-header" onclick="toggleSession('${session.id}')" style="cursor:pointer;">
                    <div class="session-title">
                        <span class="expand-icon" id="expand_icon_${session.id}">${expandedSessionId === session.id ? '▼' : '▶'}</span>
                        会话: ${session.id}
                    </div>
                    <div class="session-meta">
                        ${session.has_conclusion ? '<span class="conclusion-badge">有总结</span>' : ''}
                        <span class="event-badge">${session.event_count} 个事件</span>
                    </div>
                </div>
                <div class="session-detail" id="session_detail_${session.id}" style="display:${expandedSessionId === session.id ? 'block' : 'none'};">
                    <div class="session-loading" id="session_loading_${session.id}" style="display:none;">
                        <p style="color:#999;font-size:13px;">加载中...</p>
                    </div>
                    <div class="session-events" id="session_events_${session.id}"></div>
                </div>
            </div>
        `).join('');

        // 如果有展开的会话，重新渲染其内容
        if (expandedSessionId && sessionsData[expandedSessionId]) {
            renderSessionContent(expandedSessionId, sessionsData[expandedSessionId]);
        }
    }

    function renderSessionContent(sessionId, data) {
        const container = document.getElementById('session_events_' + sessionId);
        if (!container) return;

        let html = '';
        data.events.forEach((event, index) => {
            html += `
                <div class="event-detail" id="event_${sessionId}_${index}">
                    <div class="event-title">
                        事件 ${index + 1}
                        <span class="updating" id="updating_${sessionId}_${index}" style="display:inline;">分析中...</span>
                    </div>
                    <div class="event-images" id="images_${sessionId}_${index}">
                        ${event.images.map(img => `
                            <img src="/snapshots/${img}"
                                 alt="事件图片"
                                 onclick="openLightbox('/snapshots/${img}')">
                        `).join('')}
                    </div>
                    <div class="event-analyze" id="analyze_${sessionId}_${index}">
                        ${event.analyze ? event.analyze : '<p style="color:#999;">等待分析结果...</p>'}
                    </div>
                </div>
            `;
        });

        if (data.conclusion && data.conclusion.trim()) {
            html += `
                <div class="conclusion-section" id="conclusionSection_${sessionId}">
                    <h2>
                        总结报告
                        <span class="updating" id="conclusionUpdating_${sessionId}" style="display:none;">生成中...</span>
                    </h2>
                    <div class="conclusion-content" id="conclusionContent_${sessionId}">${data.conclusion}</div>
                </div>
            `;
        } else {
            html += `
                <div class="conclusion-section" id="conclusionSection_${sessionId}">
                    <h2>
                        总结报告
                        <span class="updating" id="conclusionUpdating_${sessionId}">等待生成...</span>
                    </h2>
                    <div class="conclusion-content" id="conclusionContent_${sessionId}">
                        <p style="color:#999;">正在等待总结报告生成...</p>
                    </div>
                </div>
            `;
        }

        container.innerHTML = html;
    }

    // 展开/收起会话
    async function toggleSession(sessionId) {
        const detailDiv = document.getElementById('session_detail_' + sessionId);
        const iconSpan = document.getElementById('expand_icon_' + sessionId);

        if (detailDiv.style.display === 'none') {
            // 展开
            detailDiv.style.display = 'block';
            iconSpan.textContent = '▼';
            expandedSessionId = sessionId;

            // 如果还没有加载过数据，则加载
            if (!sessionsData[sessionId]) {
                await loadSessionDetail(sessionId);
            }
        } else {
            // 收起
            detailDiv.style.display = 'none';
            iconSpan.textContent = '▶';
            if (expandedSessionId === sessionId) {
                expandedSessionId = null;
            }
        }
    }

    let sessionPollingTimer = null;
    let sessionPollingCount = {};
    let sessionHasConclusion = {};

    async function loadSessionDetail(sessionId) {
        try {
            const response = await fetch('/api/snapshots/' + sessionId);
            const data = await response.json();

            if (data.error) {
                console.error('Error:', data.error);
                return;
            }

            sessionsData[sessionId] = data;

            const loadingDiv = document.getElementById('session_loading_' + sessionId);
            if (loadingDiv) loadingDiv.style.display = 'none';

            renderSessionContent(sessionId, data);

            sessionPollingCount[sessionId] = 0;

            // 开始轮询这个会话的更新
            startSessionPolling(sessionId);
        } catch (error) {
            console.error('获取会话详情失败:', error);
        }
    }

    function startSessionPolling(sessionId) {
        const poll = () => {
            if (expandedSessionId !== sessionId) return;

            updateSessionContent(sessionId);
            sessionPollingTimer = setTimeout(poll, 500);
        };
        poll();
    }

    async function updateSessionContent(sessionId) {
        try {
            const response = await fetch('/api/snapshots/' + sessionId);
            const data = await response.json();

            if (data.error) return;

            sessionsData[sessionId] = data;
            let allContentStable = true;

            data.events.forEach((event, index) => {
                const analyzeDiv = document.getElementById(`analyze_${sessionId}_${index}`);
                const updatingSpan = document.getElementById(`updating_${sessionId}_${index}`);

                if (analyzeDiv && event.analyze) {
                    const currentLength = event.analyze.length;
                    const prevLength = (window.lastKnownContent[sessionId] || {})[index] || 0;

                    if (currentLength > prevLength) {
                        analyzeDiv.innerHTML = event.analyze;
                        if (!window.lastKnownContent[sessionId]) window.lastKnownContent[sessionId] = {};
                        window.lastKnownContent[sessionId][index] = currentLength;
                        allContentStable = false;

                        if (updatingSpan && currentLength > 100) {
                            updatingSpan.style.display = 'none';
                        }
                    } else if (currentLength === prevLength && prevLength > 0) {
                        if ((sessionPollingCount[sessionId] || 0) < 3) {
                            allContentStable = false;
                        }
                    }
                } else if (analyzeDiv && !event.analyze) {
                    allContentStable = false;
                }
            });

            // 处理 conclusion 更新
            const conclusionContent = document.getElementById(`conclusionContent_${sessionId}`);
            const conclusionUpdating = document.getElementById(`conclusionUpdating_${sessionId}`);

            if (data.conclusion && data.conclusion.trim()) {
                if (!sessionHasConclusion[sessionId]) {
                    sessionHasConclusion[sessionId] = true;
                }

                const currentLength = data.conclusion.length;
                const lastLen = (window.lastKnownConclusion || {})[sessionId] || 0;

                if (currentLength > lastLen) {
                    if (conclusionContent) {
                        conclusionContent.innerHTML = data.conclusion;
                    }
                    if (!window.lastKnownConclusion) window.lastKnownConclusion = {};
                    window.lastKnownConclusion[sessionId] = currentLength;
                    allContentStable = false;

                    if (conclusionUpdating) {
                        conclusionUpdating.style.display = 'none';
                    }
                } else if (currentLength > 100 && conclusionUpdating) {
                    conclusionUpdating.style.display = 'none';
                }
            } else if (!data.conclusion || data.conclusion.trim() === '') {
                if (conclusionUpdating && conclusionUpdating.textContent === '等待生成...') {
                    conclusionUpdating.textContent = '生成中...';
                }
                allContentStable = false;
            }

            sessionPollingCount[sessionId] = (sessionPollingCount[sessionId] || 0) + 1;

            // 如果内容稳定次数够了，停止快速轮询（保持低频率）
            if (allContentStable && sessionPollingCount[sessionId] > 5) {
                clearTimeout(sessionPollingTimer);
                sessionPollingTimer = setTimeout(() => {
                    if (expandedSessionId === sessionId) {
                        updateSessionContent(sessionId);
                    }
                }, 2000);
            }
        } catch (error) {
            console.error('更新会话内容失败:', error);
        }
    }

    function closeModal() {
        // 模态框已移除，无需操作
    }

    function openLightbox(src) {
        event.stopPropagation();
        document.getElementById('lightboxImg').src = src;
        document.getElementById('lightbox').classList.add('active');
    }

    function closeLightbox() {
        document.getElementById('lightbox').classList.remove('active');
    }

    document.addEventListener('keydown', function(e) {
        if (e.key === 'Escape') {
            closeLightbox();
        }
    });

    // 加载快照列表
    loadSnapshots();

    // 开始快照列表轮询
    startSnapshotListPolling();
    

// HTML 里的内联 onclick / JS 生成的 onclick 需要全局可见
window.toggleSession = toggleSession;
window.openLightbox = openLightbox;
window.closeLightbox = closeLightbox;