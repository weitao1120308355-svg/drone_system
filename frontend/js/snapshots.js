        let sessions = [];

        async function loadSnapshots() {
            try {
                const response = await fetch('/api/snapshots');
                const data = await response.json();
                sessions = data.sessions || [];
                renderSessions();
            } catch (error) {
                document.getElementById('content').innerHTML =
                    '<div class="error">加载失败: ' + error.message + '</div>';
            }
        }

        function renderSessions() {
            const content = document.getElementById('content');

            if (sessions.length === 0) {
                content.innerHTML = `
                    <div class="empty-state">
                        <h2>暂无事件快照</h2>
                        <p>当有新的事件被触发时，会自动显示在这里</p>
                    </div>
                `;
                return;
            }

            content.innerHTML = sessions.map(session => `
                <div class="session-card">
                    <div class="session-header">
                        <div class="session-title">会话: ${session.id}</div>
                        <div class="session-meta">
                            ${session.has_conclusion ? '<span class="conclusion-badge">有总结报告</span>' : ''}
                            <span class="event-badge">${session.event_count} 个事件</span>
                        </div>
                    </div>
                    <div class="session-actions">
                        <button class="btn btn-primary" onclick="openSession('${session.id}')">查看详情</button>
                    </div>
                    <div class="session-events">
                        ${session.events.map(e => `<span class="event-badge">事件 ${e.id}</span>`).join('')}
                    </div>
                </div>
            `).join('');
        }

        let pollingTimer = null;
        let currentSessionId = null;
        let lastKnownContent = {};  // 记录每个事件上次的内容长度
        let lastKnownConclusion = 0;  // 记录 conclusion 上次的内容长度
        let pollingCount = 0;  // 轮询计数器，用于判断内容是否稳定
        let hasConclusion = false;  // 是否有 conclusion
        let currentPollingInterval = 500;  // 当前轮询间隔（动态调整）

        async function openSession(sessionId) {
            currentSessionId = sessionId;

            const modal = document.getElementById('detailModal');
            const modalBody = document.getElementById('modalBody');

            // 初始化显示
            modalBody.innerHTML = `
                <h2 style="margin-bottom: 20px;">会话详情: ${sessionId}</h2>
                <p class="refresh-info" id="refreshInfo">正在加载...</p>
                <div id="eventsContainer">加载中...</div>
            `;
            modal.classList.add('active');
            document.body.style.overflow = 'hidden';

            // 初始加载
            await fetchAndUpdateContent(sessionId, true);

            // 启动轮询，使用自适应间隔
            currentPollingInterval = 500;  // 开始时快速轮询
            startPolling();
        }

        function startPolling() {
            if (pollingTimer) {
                clearTimeout(pollingTimer);
            }

            pollingTimer = setTimeout(async () => {
                if (currentSessionId) {
                    await fetchAndUpdateContent(currentSessionId, false);
                    startPolling();  // 继续轮询
                }
            }, currentPollingInterval);
        }

        async function fetchAndUpdateContent(sessionId, isInitial) {
            try {
                const response = await fetch('/api/snapshots/' + sessionId);
                const data = await response.json();

                if (!isInitial && data.error) {
                    console.error('Error:', data.error);
                    return;
                }

                const container = document.getElementById('eventsContainer');
                const refreshInfo = document.getElementById('refreshInfo');
                if (!container) return;

                let allContentStable = true;  // 假设所有内容都稳定

                // 如果是首次加载，构建HTML结构
                if (isInitial) {
                    let html = '';
                    data.events.forEach((event, index) => {
                        html += `
                            <div class="event-detail" id="event_${index}">
                                <div class="event-title">
                                    事件 ${index + 1}
                                    <span class="updating" id="updating_${index}" style="display:inline;">分析中...</span>
                                </div>
                                <div class="event-images" id="images_${index}">
                                    ${event.images.map(img => `
                                        <img src="/snapshots/${img}"
                                             alt="事件图片"
                                             onclick="openLightbox('/snapshots/${img}')">
                                    `).join('')}
                                </div>
                                <div class="event-analyze" id="analyze_${index}">
                                    ${event.analyze ? `
                                        ${event.analyze}
                                    ` : '<p style="color:#999;">等待分析结果...</p>'}
                                </div>
                            </div>
                        `;
                        // 记录初始内容长度
                        lastKnownContent[index] = event.analyze ? event.analyze.length : 0;
                    });

                    if (data.conclusion && data.conclusion.trim()) {
                        hasConclusion = true;
                        lastKnownConclusion = data.conclusion.length;
                        html += `
                            <div class="conclusion-section" id="conclusionSection">
                                <h2>
                                    总结报告
                                    <span class="updating" id="conclusionUpdating" style="display:none;">生成中...</span>
                                </h2>
                                <div class="conclusion-content" id="conclusionContent">${data.conclusion}</div>
                            </div>
                        `;
                    } else {
                        // conclusion 还没有，预留位置并显示"等待总结报告"
                        hasConclusion = false;
                        lastKnownConclusion = 0;
                        html += `
                            <div class="conclusion-section" id="conclusionSection">
                                <h2>
                                    总结报告
                                    <span class="updating" id="conclusionUpdating">等待生成...</span>
                                </h2>
                                <div class="conclusion-content" id="conclusionContent">
                                    <p style="color:#999;">正在等待总结报告生成...</p>
                                </div>
                            </div>
                        `;
                    }

                    container.innerHTML = html;
                    pollingCount = 0;
                    currentPollingInterval = 500;  // 重置为快速轮询
                } else {
                    // 更新已存在的内容，检查是否有变化
                    data.events.forEach((event, index) => {
                        const analyzeDiv = document.getElementById(`analyze_${index}`);
                        const updatingSpan = document.getElementById(`updating_${index}`);

                        if (analyzeDiv && event.analyze) {
                            const currentLength = event.analyze.length;
                            const prevLength = lastKnownContent[index] || 0;

                            if (currentLength > prevLength) {
                                // 内容增加了
                                analyzeDiv.innerHTML = event.analyze;
                                lastKnownContent[index] = currentLength;
                                allContentStable = false;
                                currentPollingInterval = 500;  // 内容在变化，保持快速轮询

                                // 如果内容足够长，隐藏"分析中"标记
                                if (updatingSpan && currentLength > 100) {
                                    updatingSpan.style.display = 'none';
                                }
                            } else if (currentLength === prevLength && prevLength > 0) {
                                // 内容没变
                                if (pollingCount < 3) {
                                    allContentStable = false;
                                }
                            }
                        } else if (analyzeDiv && !event.analyze) {
                            allContentStable = false;
                        }
                    });

                    // 处理 conclusion 的更新
                    const conclusionSection = document.getElementById('conclusionSection');
                    const conclusionContent = document.getElementById('conclusionContent');
                    const conclusionUpdating = document.getElementById('conclusionUpdating');

                    if (data.conclusion && data.conclusion.trim()) {
                        // conclusion 有内容了
                        if (!hasConclusion) {
                            // conclusion 首次出现
                            hasConclusion = true;
                        }

                        const currentLength = data.conclusion.length;
                        if (currentLength > lastKnownConclusion) {
                            // conclusion 内容增加了
                            if (conclusionContent) {
                                conclusionContent.innerHTML = data.conclusion;
                            }
                            lastKnownConclusion = currentLength;
                            allContentStable = false;
                            currentPollingInterval = 500;  // 内容在变化，保持快速轮询

                            // 隐藏"生成中"标记
                            if (conclusionUpdating) {
                                conclusionUpdating.style.display = 'none';
                            }
                        } else if (currentLength > 100 && conclusionUpdating) {
                            // 有一定长度了，隐藏标记
                            conclusionUpdating.style.display = 'none';
                        }
                    } else if (data.conclusion === null && hasConclusion) {
                        // conclusion 被删除了（不应该发生）
                    } else if (!data.conclusion || data.conclusion.trim() === '') {
                        // conclusion 还在生成中或者不存在
                        if (conclusionUpdating && conclusionUpdating.textContent === '等待生成...') {
                            // 已经开始等待，显示生成中
                            conclusionUpdating.textContent = '生成中...';
                        }
                        allContentStable = false;
                    }

                    pollingCount++;

                    // 自适应调整轮询间隔
                    if (allContentStable && pollingCount > 5) {
                        // 连续5次内容没变化，减慢轮询
                        currentPollingInterval = 2000;  // 2秒轮询一次
                    }
                }

                // 更新刷新提示
                if (refreshInfo) {
                    if (allContentStable && pollingCount > 5) {
                        refreshInfo.textContent = '内容已稳定';
                        refreshInfo.style.color = '#4caf50';
                    } else {
                        const analyzing = data.events.filter(e => !e.analyze).length;
                        const hasConclusionGenerating = hasConclusion === false && data.conclusion === null;
                        if (analyzing > 0) {
                            refreshInfo.textContent = `正在分析 ${analyzing} 个事件...`;
                            refreshInfo.style.color = '#999';
                        } else if (data.conclusion === null) {
                            refreshInfo.textContent = '正在生成总结报告...';
                            refreshInfo.style.color = '#999';
                        } else {
                            refreshInfo.textContent = '检查更新中...';
                            refreshInfo.style.color = '#999';
                        }
                    }
                }
            } catch (error) {
                console.error('获取内容失败:', error);
            }
        }

        function closeModal() {
            if (pollingTimer) {
                clearTimeout(pollingTimer);
                pollingTimer = null;
            }
            currentSessionId = null;
            lastKnownContent = {};
            document.getElementById('detailModal').classList.remove('active');
            document.body.style.overflow = '';
        }

        function openLightbox(src) {
            event.stopPropagation();
            document.getElementById('lightboxImg').src = src;
            document.getElementById('lightbox').classList.add('active');
        }

        function closeLightbox() {
            document.getElementById('lightbox').classList.remove('active');
        }

        // Close modal on escape key
        document.addEventListener('keydown', function(e) {
            if (e.key === 'Escape') {
                closeModal();
                closeLightbox();
            }
        });

        // Load on page load
        loadSnapshots();
    

// HTML 里的内联 onclick / JS 生成的 onclick 需要全局可见
window.openSession = openSession;
window.closeModal = closeModal;
window.openLightbox = openLightbox;
window.closeLightbox = closeLightbox;