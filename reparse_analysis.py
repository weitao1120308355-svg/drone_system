# -*- coding: utf-8 -*-
"""一次性脚本：重新解析已存在的 analyze_results.md，把 判定/置信度/严重等级/处置建议 回填进数据库。

用途：修复"显示已分析，但危险程度和是否真实没显示"的存量事件
     （旧解析器认不出 LLM 加粗输出的键，如 "- **判定**: 真实"）。
只读 md 文件 + UPDATE 数据库行，不重新调 LLM、不删改任何文件。

用法（项目根目录）：python reparse_analysis.py
"""
import os

from vp.llm.markdown import extract_info, parse_analyze_result
from vp.db.repo import update_event_analysis


def main():
    snaps = 'snapshots'
    if not os.path.isdir(snaps):
        print('没有 snapshots 目录，退出')
        return

    fixed = skipped = 0
    for sid in sorted(os.listdir(snaps)):
        sp = os.path.join(snaps, sid)
        if not os.path.isdir(sp):
            continue
        for folder in sorted(os.listdir(sp)):
            if not folder.startswith('itemsID_'):
                continue
            md_path = os.path.join(sp, folder, 'analyze_results.md')
            if not os.path.isfile(md_path) or os.path.getsize(md_path) == 0:
                skipped += 1
                continue

            item_id, class_name = extract_info(folder)
            if class_name is None:
                skipped += 1
                continue

            with open(md_path, 'r', encoding='utf-8') as f:
                text = f.read()

            parsed = parse_analyze_result(text)
            fields = dict(parsed)
            fields['analyze_result'] = text or None

            if update_event_analysis(session_id=sid, trigger_id=item_id,
                                     category=class_name, **fields):
                fixed += 1
            else:
                skipped += 1  # 库里没有对应行（事件入库失败过）

    print(f'完成：回填 {fixed} 条事件，跳过 {skipped} 条（无 md 或库里无对应行）')


if __name__ == '__main__':
    main()
