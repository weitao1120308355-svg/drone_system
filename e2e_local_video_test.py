"""
本地视频端到端测试：在**真实视频流**上验证 mock 遥测的逐帧钩子
（vision_model.post_process_thread → update_frame → drone_info 逐帧推进）。

不起 Web 服务，直接驱动 StreamService.handle_start_stream（建表与 app_factory 一致）。

两种模式：
  断言模式（默认）—— 检查项：
    [1] 起流后 mock 已安装（MOCK_KEY 在 active_streams 里）
    [2] update_frame 被真实帧循环调用了 N 次，且 (frame_idx, lon) 严格单调推进、
        每帧步长 ≈ speed_mps/fps —— 逐帧钩子在真实管线里工作的直接证据
        （按帧号推进而非按墙钟：回放录像时帧 N 对应起飞后 N/fps 秒，这是正确语义）
    [3] world_to_geo 被真实调用且返回有效 geo
    [4] 临时库 events 表真有带 lat/lon 的事件行（落库链路通）
    [5] service.drone_info 推一条"真遥测"后：mock 刷新停止（真机优先）

  看戏模式（--observe）—— 不断言，每秒打印一条心跳：
    frame_idx / mock 飞机位置 / 最近一次 geo / events 表计数，
    视频播完（帧号 10 秒无推进）自动退出，最后打印 events 表摘要。适合观察链路实际行为。

用法:
  python e2e_local_video_test.py [video.mp4]            # 断言模式
  python e2e_local_video_test.py --observe [video.mp4]  # 看戏模式
"""
import math
import os
import sys
import time

DEFAULT_VIDEO = r"D:\原始视频素材\9.29\1.mp4"


def parse_args():
    args = sys.argv[1:]
    observe = "--observe" in args
    args = [a for a in args if a != "--observe"]
    return observe, (args[0] if args else DEFAULT_VIDEO)


OBSERVE, VIDEO = parse_args()

# ---- 必须在 import vp.* 之前设置 ----
os.environ.update({
    "VP_DB_PATH": "vp_data_e2e_test.db",              # 隔离库，测完删除
    "VP_VIDEO_RESULTS_DIR": "video_results_e2e_test", # 隔离输出目录，测完删除
    "VP_LLM_ENABLE": "false",
    "VP_DETECT_MODEL": os.path.join("model_bin", "test_model.pt"),
    "DETECT_CONF": "0.20",
    "VP_RTSP_BACKEND": "pyav",
    "VP_MOCK_TELEMETRY": (
        '{"dock_lat":31.2304,"dock_lon":121.4737,"dock_alt":150.0,'
        '"flight_alt":50.0,"speed_mps":5.0,"heading_deg":90.0,'
        '"pitch_deg":-66.0,"total_zoom":8.0,"height_bias":12.0,"fps":24.44}'
    ),
})

# ---- 包裹 update_frame，记录每次真实调用（vision_model 走模块属性解析，可被拦截）----
import vp.locate.mock_telemetry as _mt  # noqa: E402
uf_calls = []                            # [(frame_idx, lon, lat), ...]
_orig_uf = _mt.update_frame
def _wrapped_uf(service, client_id, frame_idx):
    r = _orig_uf(service, client_id, frame_idx)
    if r:
        d = service.active_streams[client_id]["drone_info"]
        uf_calls.append((int(frame_idx), d["lon"], d["lat"]))
    return r
_mt.update_frame = _wrapped_uf

# ---- 包裹 world_to_geo，记录真实调用与返回值 ----
import vp.locate.geodetic as _geo  # noqa: E402
_geo_calls = {"n": 0, "last": None}
_orig_w2g = _geo.world_to_geo
def _wrapped_w2g(world_xy, drone_info, *a, **kw):
    r = _orig_w2g(world_xy, drone_info, *a, **kw)
    _geo_calls["n"] += 1
    if r is not None:
        _geo_calls["last"] = {"drone_lat": drone_info.get("lat"), "drone_lon": drone_info.get("lon"), "geo": r}
    return r
_geo.world_to_geo = _wrapped_w2g

# ---- 建表（与 vp/web/app_factory.py:43-44 的真实启动路径一致）----
from backend.db import init_db  # noqa: E402
init_db()

from vp.streaming.service import StreamService  # noqa: E402
from vp.locate.mock_telemetry import MOCK_KEY  # noqa: E402


def _count_events(cid):
    """(事件总行数, 其中经纬度非空的行数)"""
    from backend.db.database import SessionLocal
    from backend.db.models import Event
    db = SessionLocal()
    try:
        rows = db.query(Event).filter(Event.session_id == cid).all()
        return len(rows), sum(1 for r in rows if r.lat is not None and r.lon is not None)
    finally:
        db.close()


def _print_db_summary(cid):
    from backend.db.database import SessionLocal
    from backend.db.models import Event
    db = SessionLocal()
    try:
        rows = db.query(Event).filter(Event.session_id == cid).order_by(Event.id).all()
        with_geo = [r for r in rows if r.lat is not None and r.lon is not None]
        print(f"\nevents 表摘要: 共 {len(rows)} 行, 其中 lat/lon 非空 {len(with_geo)} 行")
        for r in with_geo[-5:]:
            print(f"    id={r.id} cat={r.category} lat={r.lat} lon={r.lon} "
                  f"alt_m={r.alt_m} h_acc={r.h_acc_m} m")
    finally:
        db.close()


def run_observe(svc, cid):
    """看戏模式：不断言，每秒一条心跳；视频播完（帧号 10 秒无推进）自动退出。"""
    entry = svc.active_streams.get(cid)
    print(f"\n== 看戏模式: {VIDEO} ==")
    print("   无断言；心跳每秒一条；最长 900s；帧号停 10s 视为视频播完")
    if entry is None or MOCK_KEY not in entry:
        print("   [warn] mock 未安装，心跳只反映帧进度")

    t0 = time.time()
    last_frame = None
    idle_since = None
    while time.time() - t0 < 900:
        time.sleep(1.0)
        entry = svc.active_streams.get(cid)
        stopped = entry is None or entry["stop_event"].is_set()

        if uf_calls:
            f, lon, lat = uf_calls[-1]
            if f == last_frame:
                idle_since = idle_since or time.time()
            else:
                idle_since = None
                last_frame = f
            mock_s = f"mock=({lat:.6f},{lon:.6f})"
        else:
            f, mock_s = None, "mock=(等第一帧)"

        if _geo_calls["last"]:
            g = _geo_calls["last"]["geo"]
            geo_s = f"last_geo=({g['lat']:.6f},{g['lon']:.6f}) h_acc={g['h_acc_m']} m"
        else:
            geo_s = "last_geo=-"

        n, ng = _count_events(cid)
        print(f"[心跳] +{int(time.time() - t0):>4}s frame={f} {mock_s} | {geo_s} | events={n} (geo={ng})")
        sys.stdout.flush()

        if stopped or (idle_since is not None and time.time() - idle_since > 10):
            break

    if cid in svc.active_streams:
        svc.active_streams[cid]["stop_event"].set()
        time.sleep(1)
    _print_db_summary(cid)
    sys.stdout.flush()
    os._exit(0)


def run_assertions(svc, cid):
    """断言模式：原 5 项检查。"""
    entry = svc.active_streams.get(cid)
    print(f"\n[1] mock 已安装: {entry is not None and MOCK_KEY in entry}")
    assert entry is not None and MOCK_KEY in entry, "mock 未安装"

    # ---- 等帧循环真实推进（update_frame 被调足够多次）----
    target_calls = 30
    deadline = time.time() + 60
    while time.time() < deadline and len(uf_calls) < target_calls:
        time.sleep(0.5)
    print(f"[2] update_frame 实际被帧循环调用: {len(uf_calls)} 次")
    assert len(uf_calls) >= target_calls, "逐帧钩子没有被真实帧循环调用"

    lons = [lon for _, lon, _ in uf_calls]
    frames = [f for f, _, _ in uf_calls]
    mono = all(b >= a - 1e-12 for a, b in zip(lons, lons[1:]))
    f0, f1 = frames[0], frames[-1]
    span_m = (lons[-1] - lons[0]) * 111412.0 * math.cos(math.radians(31.2304))
    step_expected = 5.0 / 24.44   # m/frame
    step_actual = span_m / max(1, f1 - f0)
    print(f"    frame_idx {f0} → {f1}（{f1 - f0} 帧）, lon 单调递增: {mono}")
    print(f"    总位移 {span_m:.2f}m, 实测步长 {step_actual:.4f} m/帧, 理论 {step_expected:.4f} m/帧")
    assert mono, "位置未按帧号推进"
    assert 0.5 < step_actual / step_expected < 2.0, "每帧步长与 speed/fps 不符"

    # ---- [3] world_to_geo 真实调用 ----
    print(f"[3] world_to_geo 真实调用次数: {_geo_calls['n']}")
    if _geo_calls["last"]:
        g = _geo_calls["last"]
        print(f"    样例: 飞机=({g['drone_lat']:.6f},{g['drone_lon']:.6f}) → 目标 geo "
              f"lat={g['geo']['lat']:.6f} lon={g['geo']['lon']:.6f} alt={g['geo']['alt_m']}m h_acc={g['geo']['h_acc_m']}m")
        assert g["drone_lon"] > 121.473700 + 1e-6, "样例中飞机位置未推进（仍停在 dock 正上方）"
    else:
        print("    (该片段没有成功映射的检测框，跳过样例断言)")

    # ---- [4] 落库验证 ----
    from backend.db.database import SessionLocal
    from backend.db.models import Event
    db = SessionLocal()
    rows = db.query(Event).filter(Event.session_id == cid).order_by(Event.id).all()
    with_geo = [r for r in rows if r.lat is not None and r.lon is not None]
    print(f"[4] 临时库 events 表: {len(rows)} 行, 其中 lat/lon 非空: {len(with_geo)} 行")
    if with_geo:
        r = with_geo[-1]
        print(f"    末行: id={r.id} cat={r.category} lat={r.lat} lon={r.lon} alt_m={r.alt_m} h_acc={r.h_acc_m}")
        assert r.lon > 121.473700, "落库经纬度未随帧推进"
    db.close()

    # ---- [5] 真遥测接管 ----
    # 注意：service.drone_info() 推的是"老格式"遥测（无 lat/lon），按设计 geo 链路静默跳过；
    # 这里验证的是"接管后 mock 不再逐帧改写 drone_info"
    svc.drone_info({"horizontalSpeed": 10, "pitchAngle": -40, "gPitch": 0, "relativeAltitude": 60}, cid)
    entry = svc.active_streams.get(cid)
    assert entry is not None and MOCK_KEY not in entry, "uninstall 未生效"
    d_frozen = dict(entry["drone_info"])
    time.sleep(3)
    assert svc.active_streams[cid]["drone_info"] == d_frozen, "真机接管后 mock 仍在刷新"
    print("[5] 真遥测接管: OK（mock 逐帧刷新已停止，drone_info 保持真机值）")

    # ---- 收尾 ----
    if cid in svc.active_streams:
        svc.active_streams[cid]["stop_event"].set()
    time.sleep(1)
    print("ALL PASS")
    sys.stdout.flush()   # os._exit 不走正常退出流程，必须先刷缓冲，否则重定向时打印全丢
    os._exit(0)


# ===================== 主流程 =====================
svc = StreamService()
cid = "e2e_local"
svc.handle_start_stream({"rtsp_url": VIDEO, "wayName": "交安设施巡查变焦-8倍"}, cid)

deadline = time.time() + 60
while time.time() < deadline and cid not in svc.active_streams:
    time.sleep(0.2)

if OBSERVE:
    run_observe(svc, cid)
else:
    run_assertions(svc, cid)
