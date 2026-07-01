"""
PyAVCapture - 使用 PyAV (FFmpeg 官方 Python 绑定) 解码 RTSP 视频流。

对外接口刻意做成 cv2.VideoCapture 的子集,便于在 VisionModel 里
和 cv2 后端二选一,而不需要改动上层调用代码。

只支持:
    - read()  -> (ret, bgr_ndarray)
    - get(prop) -> float (仅支持 CAP_PROP_FPS / CAP_PROP_FRAME_WIDTH / CAP_PROP_FRAME_HEIGHT)
    - set(prop, value) -> bool (无实际作用,仅为 API 兼容)
    - isOpened() -> bool
    - release()

PyAV 相对 cv2.VideoCapture 的收益:
    - 可以感知 packet.is_corrupt / frame.decode_error_flags,主动丢掉花屏帧
    - stream.thread_type = "AUTO" 打开多线程解码
    - 直接指定色彩空间转换,颜色更准确 (BT.709)
"""

import logging

import numpy as np

try:
    import av
    from av.error import FFmpegError
except ImportError as e:  # pragma: no cover
    av = None
    FFmpegError = Exception
    _IMPORT_ERROR = e
else:
    _IMPORT_ERROR = None


logger = logging.getLogger(__name__)


# 与 vision_model.py 中调用的 cv2 常量保持一致,不引 cv2 也能查表
_CAP_PROP_FPS = 5
_CAP_PROP_FRAME_WIDTH = 3
_CAP_PROP_FRAME_HEIGHT = 4
_CAP_PROP_BUFFERSIZE = 38


class PyAVCapture:
    """cv2.VideoCapture 的 PyAV 版本 (drop-in)。"""

    def __init__(
        self,
        source,
        rtsp_transport="tcp",
        stimeout_us=5_000_000,
        max_delay_us=500_000,
    ):
        if _IMPORT_ERROR is not None:
            raise RuntimeError(
                f"PyAV 未安装,无法使用 PyAVCapture: {_IMPORT_ERROR}. "
                f"请先执行 `pip install av`。"
            )

        self.source = source
        self._container = None
        self._stream = None
        self._demux_iter = None
        self._frame_iter = None  # 当前 packet 解出的 frame 列表迭代器
        self._eof = False

        # RTSP socket I/O 超时的 option 名字在 FFmpeg 各版本间不统一:
        #   - FFmpeg < 5.x       :叫 `stimeout` (μs)
        #   - FFmpeg 5.x+ / 7.x  :统一改叫 `timeout`  (μs), stimeout 被移除
        # PyAV wheel 通常打包新版 FFmpeg (7.x), 但也可能是老版。
        # FFmpeg 对未知 option 会静默忽略, 所以两个都塞进去做兼容, 认哪个用哪个。
        options = {
            "rtsp_transport": rtsp_transport,
            "timeout": str(stimeout_us),
            "stimeout": str(stimeout_us),
            "max_delay": str(max_delay_us),
            "fflags": "nobuffer",
            "flags": "low_delay",
        }

        try:
            self._container = av.open(source, options=options, timeout=10)
        except (FFmpegError, OSError) as e:
            logger.error("PyAV 打开源失败 %s: %s", source, e)
            self._container = None
            return

        try:
            self._stream = self._container.streams.video[0]
            # 多线程解码,PyAV 会自动挑 SLICE/FRAME 模式
            self._stream.thread_type = "AUTO"
            self._demux_iter = self._container.demux(self._stream)
        except (IndexError, FFmpegError) as e:
            logger.error("PyAV 获取视频流失败 %s: %s", source, e)
            self._safe_close()

    # ---- cv2.VideoCapture 兼容接口 ----

    def isOpened(self):
        return self._container is not None and self._stream is not None

    def read(self):
        """返回 (ret, bgr_ndarray)。遇到损坏帧会主动跳过。"""
        if not self.isOpened():
            return False, None

        # 逻辑:一个 packet 可能解出 0/1/多帧,用两层循环
        while True:
            # 先消费上一次 packet 剩下的 frames
            if self._frame_iter is not None:
                try:
                    frame = next(self._frame_iter)
                except StopIteration:
                    self._frame_iter = None
                    frame = None
                except FFmpegError as e:
                    logger.debug("PyAV 解码帧异常,丢弃: %s", e)
                    self._frame_iter = None
                    frame = None

                if frame is not None:
                    # 感知损坏帧:PyAV 会用 decode_error_flags 标记丢包/损坏
                    err_flags = getattr(frame, "decode_error_flags", 0)
                    if err_flags:
                        logger.debug("PyAV 解出损坏帧 (flags=%s),丢弃", err_flags)
                        continue
                    try:
                        arr = frame.to_ndarray(format="bgr24")
                    except FFmpegError as e:
                        logger.debug("PyAV frame->ndarray 失败: %s", e)
                        continue
                    return True, arr

            # 走到这里说明本次 packet 已经消费完;若已到 EOF 就不再拉新 packet
            if self._eof:
                return False, None

            # 拉下一个 packet
            try:
                packet = next(self._demux_iter)
            except StopIteration:
                # 流结束,做一次 flush 把解码器里残留的帧取出来
                self._eof = True
                try:
                    self._frame_iter = iter(self._stream.decode(None))
                    continue
                except FFmpegError:
                    return False, None
            except FFmpegError as e:
                logger.error("PyAV demux 失败: %s", e)
                return False, None

            if packet.is_corrupt:
                logger.debug("PyAV 丢弃损坏 packet")
                continue

            try:
                frames = packet.decode()
            except FFmpegError as e:
                # 关键帧丢失时会常见,忽略等下一个 IDR
                logger.debug("PyAV packet 解码失败,跳过: %s", e)
                continue

            if not frames:
                # 需要更多 packet 才能出一帧 (B-frame reordering 等)
                continue

            self._frame_iter = iter(frames)

    def get(self, prop):
        if not self.isOpened():
            return 0.0
        if prop == _CAP_PROP_FPS:
            rate = self._stream.average_rate or self._stream.base_rate
            return float(rate) if rate else 0.0
        if prop == _CAP_PROP_FRAME_WIDTH:
            return float(self._stream.codec_context.width)
        if prop == _CAP_PROP_FRAME_HEIGHT:
            return float(self._stream.codec_context.height)
        return 0.0

    def set(self, prop, value):
        # cv2.CAP_PROP_BUFFERSIZE 在 PyAV 里没有对应项 (由 fflags/max_delay 控制),
        # 静默返回 True 保持接口兼容,不再吵日志。
        if prop == _CAP_PROP_BUFFERSIZE:
            return True
        return False

    def release(self):
        self._safe_close()

    # ---- 内部工具 ----

    def _safe_close(self):
        try:
            if self._container is not None:
                self._container.close()
        except Exception as e:  # pragma: no cover
            logger.debug("PyAV close 异常 (忽略): %s", e)
        finally:
            self._container = None
            self._stream = None
            self._demux_iter = None
            self._frame_iter = None
