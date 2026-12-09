"""
Markdown 工具 - Markdown→HTML 渲染与 VLM 输出解析（不依赖外部库）

2026-12-09 起这是**唯一实现**：算法侧 `vp/llm/markdown.py` 已删除，
算法服务的 `/v1/analyze` 只返回 VLM 原始文本，解析全在这里做。

做两件事：
1. 渲染：`simple_markdown` 把分析结果转成页面 HTML；
2. 解析：`parse_analyze_result` / `extract_analysis_summary` / `extract_info` /
   `event_folder_order` 从分析文本里取值，用于回填数据库和列表展示。

调用方：`backend/analysis/worker.py`（回填）、`backend/api/routes.py`（页面渲染）、
`reparse_analysis.py`（存量修复）。
"""

import re
from typing import Optional

# 表格处理
def process_table_block(lines):
    if len(lines) < 2:
        return '\n'.join(lines)

    header_cells = [cell.strip() for cell in lines[0].split('|') if cell.strip()]
    aligns = ['left'] * len(header_cells)

    if len(lines) > 1:
        align_line = lines[1].strip()
        align_cells = [cell.strip() for cell in align_line.split('|') if cell.strip()]
        for i, cell in enumerate(align_cells):
            if i < len(aligns):
                if cell.startswith(':') and cell.endswith(':'):
                    aligns[i] = 'center'
                elif cell.endswith(':'):
                    aligns[i] = 'right'
                else:
                    aligns[i] = 'left'

    html_parts = ['<table style="border-collapse:collapse;width:100%;margin:10px 0;">']
    html_parts.append('<thead><tr>')
    for i, cell in enumerate(header_cells):
        align = aligns[i] if i < len(aligns) else 'left'
        html_parts.append(
            f'<th style="border:1px solid #ddd;padding:8px;text-align:{align};background:#f5f5f5;">{cell}</th>'
        )
    html_parts.append('</tr></thead>')
    html_parts.append('<tbody>')

    for row in lines[2:]:
        if row.strip():
            cells = [cell.strip() for cell in row.split('|') if cell.strip()]
            html_parts.append('<tr>')
            for i, cell in enumerate(cells):
                align = aligns[i] if i < len(aligns) else 'left'
                html_parts.append(
                    f'<td style="border:1px solid #ddd;padding:8px;text-align:{align};">{cell}</td>'
                )
            html_parts.append('</tr>')
    html_parts.append('</tbody></table>')
    return ''.join(html_parts)


def simple_markdown(text: str) -> str:
    """简单的 Markdown 转 HTML（不依赖外部库）"""
    html = text
    html = html.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')

    # 标题
    html = re.sub(r'^### (.+)$', r'<h3>\1</h3>', html, flags=re.MULTILINE)
    html = re.sub(r'^## (.+)$', r'<h2>\1</h2>', html, flags=re.MULTILINE)
    html = re.sub(r'^# (.+)$', r'<h1>\1</h1>', html, flags=re.MULTILINE)

    # 粗体和斜体
    html = re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>', html)
    html = re.sub(r'\*(.+?)\*', r'<em>\1</em>', html)

    # 列表
    html = re.sub(r'^- (.+)$', r'<li>\1</li>', html, flags=re.MULTILINE)
    html = re.sub(r'^(\d+)\. (.+)$', r'<li>\2</li>', html, flags=re.MULTILINE)


    all_lines = html.split('\n')
    result_lines = []
    in_table = False
    table_lines = []

    for line in all_lines:
        is_table_row = line.strip().startswith('|') and line.strip().endswith('|')
        if is_table_row:
            in_table = True
            table_lines.append(line)
        else:
            if in_table:
                result_lines.append(process_table_block(table_lines))
                table_lines = []
                in_table = False
            result_lines.append(line)

    if table_lines:
        result_lines.append(process_table_block(table_lines))

    html = '\n'.join(result_lines)
    html = html.replace('\n\n', '</p><p>')
    if '<h' not in html and '<li' not in html and '<table' not in html:
        html = '<p>' + html + '</p>'

    return html


def extract_info(s: str):
    """
    从 snapshot 文件夹名称中提取 ID 和类别
    例如: "itemsID_123-行人" → ("123", "行人")
    """
    pattern = r"itemsID_(\d+).*-(.*)$"
    match = re.search(pattern, s)
    if match:
        return match.group(1), match.group(2)
    return None, None


def event_folder_order(name: str) -> tuple[str, str]:
    """提取微秒级触发时间。同一时刻以完整目录名作为排序依据。"""
    match = re.match(r'^itemsID_\d+-(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})(?:-(\d{6}))?', name)
    if not match:
        return '', name
    return f'{match[1]}-{match[2] or "000000"}', name


def parse_analyze_result(md_text: str) -> dict:
    """从 VLM 输出提取入库字段：判定、置信度、严重等级。"""
    result = {'is_real': None, 'analysis_confidence': None, 'severity': None}
    if not md_text or not isinstance(md_text, str):
        return result

    # LLM 偶尔把键加粗（"- **判定**: 真实"），键后允许 * 号；值也顺手剥掉 *
    _clean = lambda s: s.strip().strip('*').strip()

    # is_real ← "- 判定：真实 / 误检"
    m = re.search(r'判定\s*\**\s*[：:]\s*(.+)', md_text)
    if m:
        val = _clean(m.group(1))
        if '误检' in val:
            result['is_real'] = False        # 含「误检」→ 保守判误检
        elif '真实' in val:
            result['is_real'] = True

    # analysis_confidence ← "- 置信度：高 / 中 / 低"
    m = re.search(r'置信度[ \t]*\**[ \t]*[：:][ \t]*\**[ \t]*(高|中|低)', md_text)
    if m:
        result['analysis_confidence'] = m.group(1)

    # 优先读取最终的严重等级，兼容旧裂缝、渣土和垃圾模板的风险等级。
    legacy_levels = {'轻微': '低', '需关注': '中', '高危': '高', '极高危': '高', '极高': '高', '紧急': '高'}
    for label in ('严重等级', '风险等级'):
        match = re.search(
            rf'{label}[ \t]*\**[ \t]*[：:][ \t]*\**[ \t]*'
            r'(极高危|极高|高危|需关注|轻微|紧急|低|中|高)\**'
            r'(?=[ \t]*(?:\r?$|[，,。；;：:、（(]))',
            md_text, flags=re.MULTILINE,
        )
        if match:
            level = match.group(1)
            result['severity'] = legacy_levels.get(level, level)
            break

    return result


def extract_analysis_summary(md_text: Optional[str]) -> Optional[str]:
    """读取新输出的摘要，旧事件从原文提取已有的事实描述。"""
    if not md_text:
        return None

    for label in ('摘要', '核心风险点', '影响程度', '主要风险', '依据'):
        values = re.findall(
            rf'^[ \t]*(?:[-*][ \t]+)?\**{label}\**[ \t]*[：:][ \t]*(.+)$',
            md_text, flags=re.MULTILINE,
        )
        # 旧车辆模板有两处依据，后一处描述的是车辆状态和风险。
        if values:
            summary = values[-1].strip().strip('*').strip()
            if summary:
                return summary
    return None
