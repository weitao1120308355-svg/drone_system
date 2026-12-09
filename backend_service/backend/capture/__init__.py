"""画面采集：从 MediaMTX 上把算法推的那路流再拉一份。

后端不参与推理，拉流只为两件事：
- grabber   FrameGrabber：解成 numpy 裸帧进环形缓冲，事件触发时按 frame_id 取图
- recorder  VideoRecorder：ffmpeg -c:v copy 转封装录像，不解码

两者都是独立 ffmpeg 子进程，输入地址是后端自己拼的 publish RTSP，
和算法推流路径规则一致，不需要算法告知。浏览器播的 HLS 不经过这里。
"""

from backend.capture.grabber import FrameGrabber
from backend.capture.recorder import VideoRecorder, cleanup_video_results

__all__ = ['FrameGrabber', 'VideoRecorder', 'cleanup_video_results']
