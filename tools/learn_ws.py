"""
学习用：订阅一路任务的逐帧结果（WebSocket）。

用法（PowerShell）：
    & D:\anaconda3\envs\minimind\python.exe tools\learn_ws.py
    & D:\anaconda3\envs\minimind\python.exe tools\learn_ws.py demo2      # 换个 job_id

它会做四件事：
  1. 起流（如果 demo1 已在跑，收到 409 就继续用现有的）
  2. 连上 /v1/streams/{job_id}/frames
  3. 把 stream.state 和 frame 打印出来（不是每帧都打，每 10 帧打一行）
  4. 收满 60 帧或 20 秒后停止任务并打印统计

注意：这不是"完整后端"，只是让你肉眼看到帧消息长什么样。
"""

import asyncio
import json
import sys
import time

import httpx
import websockets

BASE = 'http://127.0.0.1:8000'
WS_BASE = 'ws://127.0.0.1:8000'
API_KEY = 'devkey'
# 输入源：必须是真实可播的地址。没有摄像头时，用 ffmpeg 往 MediaMTX 推一路假视频
RTSP_URL = 'rtsp://127.0.0.1:8554/src'

JOB_ID = sys.argv[1] if len(sys.argv) > 1 else 'demo1'
HEADERS = {'X-API-Key': API_KEY}
MAX_FRAMES = 60
MAX_SECONDS = 20


async def collect(frames, states):
    url = f'{WS_BASE}/v1/streams/{JOB_ID}/frames'
    async with websockets.connect(url, additional_headers=HEADERS, open_timeout=15) as ws:
        deadline = time.time() + MAX_SECONDS
        while len(frames) < MAX_FRAMES and time.time() < deadline:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=30)
            except asyncio.TimeoutError:
                print('  30 秒没有任何消息（源没画面 / 模型没起来）')
                break
            msg = json.loads(raw)
            if msg['type'] == 'stream.state':
                states.append(msg['data'])
                print('状态:', msg['data'])
            else:
                frames.append(msg)
                if len(frames) % 10 == 1:
                    print(f"  帧 {msg['frame_id']:<6} 目标 {len(msg['items'])} 个 "
                          f"实测 {msg['measured_fps']:.1f}fps")


def main():
    with httpx.Client(timeout=15) as c:
        r = c.post(f'{BASE}/v1/streams', headers=HEADERS,
                   json={'rtsp_url': RTSP_URL, 'job_id': JOB_ID})
        if r.status_code == 409:
            print(f'任务 {JOB_ID} 已在跑，直接订阅')
        elif r.status_code == 202:
            print('起流成功:', r.json())
        else:
            print('起流失败:', r.status_code, r.text)
            return

        frames, states = [], []
        asyncio.run(collect(frames, states))

        detail = c.get(f'{BASE}/v1/streams/{JOB_ID}', headers=HEADERS).json()
        print('\n服务端记录:', {k: detail.get(k) for k in
                             ('state', 'measured_fps', 'last_frame_id', 'publish')})

        stop = c.delete(f'{BASE}/v1/streams/{JOB_ID}', headers=HEADERS)
        print('停止:', stop.status_code, stop.json())

    if frames:
        ids = [f['frame_id'] for f in frames]
        print(f"\n结论：收到 {len(frames)} 帧，frame_id {ids[0]} → {ids[-1]}，"
              f"连续={ids == list(range(ids[0], ids[0] + len(ids)))}")
        print('示例帧:', json.dumps(frames[0], ensure_ascii=False)[:300])
    else:
        print('\n没收到帧。先确认输入源：另开窗口跑 ffmpeg 推流，或把 RTSP_URL 改成真实地址')


if __name__ == '__main__':
    main()
