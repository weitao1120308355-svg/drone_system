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
