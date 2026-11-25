"""
Markdown 工具 - 简单的 Markdown→HTML 转换（不依赖外部库）
"""

import re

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


def parse_analyze_result(md_text: str) -> dict:
    """
    从 VLM 的结构化 markdown 输出里提取可入库的字段。

    只依赖提示词里固定的「- 键：值」行;措辞若变化,最多让单个键提取不到(返回 None),
    不会抛异常。兼容中文/英文冒号。

    返回:
        {'is_real': bool|None,
         'analysis_confidence': '高'|'中'|'低'|None,
         'severity': '低'|'中'|'高'|None,
         'suggestion': str|None}
    """
    result = {'is_real': None, 'analysis_confidence': None,
              'severity': None, 'suggestion': None}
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
    m = re.search(r'置信度\s*\**\s*[：:]\s*(高|中|低)', md_text)
    if m:
        result['analysis_confidence'] = m.group(1)

    # severity ← "- 严重等级：低 / 中 / 高"
    m = re.search(r'严重等级\s*\**\s*[：:]\s*(低|中|高)', md_text)
    if m:
        result['severity'] = m.group(1)

    # suggestion ← "- 处置建议：……"
    m = re.search(r'处置建议\s*\**\s*[：:]\s*(.+)', md_text)
    if m:
        result['suggestion'] = _clean(m.group(1))

    return result
