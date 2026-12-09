"""实测：后端从 MediaMTX 拉流时，解码帧怎样与算法服务的 frame_id 对齐。

测试视频 temp/align_src.mp4：第 n 帧左侧有一根高度 = n % 360 的白条（条码）。
读者拉流后解码条码高度，再与 WS 收到的 frame_id 取模比较。
"""
import asyncio
import json
import re
import subprocess
import threading
import time

import httpx
import numpy as np
import websockets

BASE = 'http://127.0.0.1:8011'
WS = 'ws://127.0.0.1:8011'
H = {'X-API-Key': 'testkey'}
FF = r'D:\ffmpeg\ffmpeg-n6.1.3-win64-gpl-6.1\bin\ffmpeg.exe'
JOB = 'align2'
URL = 'rtsp://127.0.0.1:8554/live/' + JOB


def read_stream(seconds, copyts=False, tag=''):
    """拉流 seconds 秒，返回 [(到达时间, pts_us, 条码高度)]。"""
    cmd = [FF, '-loglevel', 'info', '-rtsp_transport', 'tcp']
    if copyts:
        cmd += ['-copyts']
    cmd += ['-i', URL, '-vf', 'showinfo,crop=2:360:5:0', '-f', 'rawvideo', '-pix_fmt', 'gray', '-']
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out = []
    pts = []
    stop = time.time() + seconds

    def drain():
        for line in p.stderr:
            m = re.search(rb'n:\s*(\d+)\s+pts:\s*(-?\d+)\s+pts_time:\s*([-\d.]+)', line)
            if m:
                pts.append((int(m.group(2)), float(m.group(3))))

    threading.Thread(target=drain, daemon=True).start()
    while time.time() < stop:
        buf = p.stdout.read(2 * 360)
        if len(buf) < 2 * 360:
            break
        col = np.frombuffer(buf, dtype=np.uint8).reshape(360, 2)[:, 0]
        white = int(np.argmax(col < 128)) if col[0] >= 128 else 0
        out.append((time.time(), None, white))
    p.kill()
    time.sleep(0.3)
    n = min(len(out), len(pts))
    return [(out[i][0], pts[i][0], out[i][2], pts[i][1]) for i in range(n)], tag


async def main():
    c = httpx.Client(timeout=10)
    r = c.post(f'{BASE}/v1/streams', headers=H, json={
        'rtsp_url': 'temp/align_src.mp4', 'job_id': JOB, 'stream_key': JOB})
    print('起流', r.status_code, r.text)
    frames = []       # (到达时间, frame_id)
    stop = asyncio.Event()

    async def ws_loop():
        async with websockets.connect(f'{WS}/v1/streams/{JOB}/frames',
                                      additional_headers=H, max_queue=None, open_timeout=15) as ws:
            while not stop.is_set():
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=1)
                except asyncio.TimeoutError:
                    continue
                msg = json.loads(raw)
                if msg['type'] == 'frame':
                    frames.append((time.time(), msg['frame_id']))
                elif msg['type'] == 'stream.state':
                    print('状态', msg['data'])

    task = asyncio.create_task(ws_loop())
    # 等到 running 后再等一会儿，保证流已在 MediaMTX 上
    while not frames or frames[-1][1] < 5:
        await asyncio.sleep(0.5)
    print('已到 running，首帧 frame_id=', frames[0][1])

    t0 = time.time()
    r1 = await asyncio.to_thread(read_stream, 3, False, 'reader1')
    r2 = await asyncio.to_thread(read_stream, 3, False, 'reader2')
    r3 = await asyncio.to_thread(read_stream, 3, True, 'reader3-copyts')
    stop.set()
    await task
    c.delete(f'{BASE}/v1/streams/{JOB}', headers=H)

    for rows, tag in (r1, r2, r3):
        print(f'\n===== {tag}: {len(rows)} 帧 =====')
        for arr, pt, bar, ptime in rows[:6]:
            print(f'  到达 {arr - t0:6.2f}s  pts_us={pt}  pts_time={ptime:.6f}  条码={bar}')
        print('  ...')
        # 对齐检验：按到达时间最近匹配 WS 帧，比较 条码 与 frame_id % 360
        ok = bad = 0
        offs = []
        for arr, pt, bar, ptime in rows:
            cand = min(frames, key=lambda f: abs(f[0] - arr))
            gap = abs(cand[0] - arr)
            # 条码只能判断 mod 180
            diff = (cand[1] - bar) % 360
            if gap < 0.5:
                offs.append((cand[1] - bar))
            ok += (diff == 0)
            bad += (diff != 0)
        print(f'  最近到达时间匹配: mod180 相符 {ok}，不符 {bad}')
        if offs:
            from collections import Counter
            print('  (frame_id - 条码) 的取值分布:', Counter(offs).most_common(5))
        if rows and len(rows) > 10:
            a, b = rows[0][2], rows[-1][2]
            k = len(rows) - 1
            print(f'  条码首尾: {a} -> {b}, 共 {k + 1} 帧; pts 首尾 {rows[0][1]} -> {rows[-1][1]}')
            d = (b - a) % 360
            print(f'  条码增量(mod180)={d}, 帧数差={k}')
            dp = rows[-1][1] - rows[0][1]
            print(f'  pts 增量={dp} us, 换算帧数={dp * 30 / 1e6:.3f}')
    print('\nWS 帧数', len(frames), 'frame_id 范围', frames[0][1], '->', frames[-1][1])

asyncio.run(main())
