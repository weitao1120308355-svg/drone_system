"""
LLM 分析器 - 直接复制自 vp_main9_ollamaAgent.py 原始实现
"""

import base64
import gc
import os
import queue
import re
import threading
import time
from io import BytesIO

from vp.llm.markdown import extract_info, parse_analyze_result
from vp.logging_config import setup_logger
logger = setup_logger()


def _env_bool(name, default=True):
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() not in {"0", "false", "no", "off", "disable", "disabled"}


class LLM_Analyzer:
    def __init__(self, enable=None):
        self.enable = _env_bool("VP_LLM_ENABLE", True) if enable is None else bool(enable)
        self.llm = None
        if self.enable:
            try:
                from langchain.messages import HumanMessage
            except ModuleNotFoundError:
                from langchain_core.messages import HumanMessage
            from langchain_ollama import ChatOllama
            from PIL import Image

            self.HumanMessage = HumanMessage
            self.Image = Image
            self.llm = ChatOllama(
                model=os.getenv("VP_OLLAMA_MODEL", "qwen3.5:9b"),
                temperature=0.1,
                num_ctx=16384,
                reasoning=False
            )
        else:
            self.HumanMessage = None
            self.Image = None
            logger.info("LLM 分析模块已禁用: VP_LLM_ENABLE=false")

        self.base_dir = "snapshots"
        self.base_prompt_dir = "prompt_template"

        self.img_mode = "single"  # 分析图片模式：连续子图(single) 或者 合并大图(merge)
        self.client_queue = queue.Queue()
        self.processed_client = set()

        self.active_streams_num = 0   #当前实时推理流数量

        self.hold_on = False    # 控制是否暂时挂起推理

        self.total_infer_time = 0  #总体推理时间
        self.events_num = 0
        self.cur_infer_speed = 0  #推理均速 events_num/total_infer_time(min)

        # 启动子线程
        self.thread = None
        if self.enable:
            self.thread = threading.Thread(target=self.worker, daemon=True)
            self.thread.start()

    def infer(self, u_prompt: str, img_path=None, write_to_file=None):
        """
        支持单张或多张图片
        支持流式写入文件(如果指定了 write_to_file)
        """
        if not self.enable:
            logger.info("LLM 分析模块已禁用，跳过推理")
            if write_to_file:
                with open(write_to_file, 'w', encoding='utf-8') as f:
                    f.write("")
            return ""

        total_start = time.time()

        # 1. 准备 prompt + 图片（base64）
        prepare_start = time.time()
        if img_path is None:
            content = [{"type": "text", "text": u_prompt}]
        else:
            content = [{"type": "text", "text": u_prompt}]
            paths = img_path if isinstance(img_path, list) else [img_path]
            for p in paths:
                pil_image = self.Image.open(p)
                b64 = self.convert_to_base64(pil_image)
                content.append({
                    "type": "image_url",
                    "image_url": f"data:image/jpeg;base64,{b64}"
                })
        prepare_time = time.time() - prepare_start

        human_message = [self.HumanMessage(content=content)]  # 必须列表

        # 打开文件用于流式写入（如果指定了）
        file_handle = None
        if write_to_file:
            # 先清空文件（如果存在）
            file_handle = open(write_to_file, 'w', encoding='utf-8')

        # 2.调用 llm
        infer_start = time.time()

        # 实时输出
        stream = self.llm.stream(human_message)
        full = next(stream)

        # 如果需要写入文件，先写入第一个 chunk
        if file_handle:
            file_handle.write(full.content if hasattr(full, 'content') else str(full))

        for chunk in stream:

            while self.active_streams_num > 1:  # 中断推理
                time.sleep(2)

            print(chunk.content, end='')

            # 如果需要写入文件，同时写入
            if file_handle:
                file_handle.write(chunk.content)
                file_handle.flush()  # 实时刷新，确保写入磁盘

            full += chunk

        result = full

        # 关闭文件
        if file_handle:
            file_handle.close()

        infer_time = time.time() - infer_start
        total_time = time.time() - total_start

        self.total_infer_time += total_time
        self.events_num += 1
        
        # 打印耗时
        logger.debug("=== 事件耗时统计 ===")
        logger.debug("图片准备时间: %.2f 秒", prepare_time)
        logger.debug("模型推理时间: %.2f 秒", infer_time)
        logger.debug("总耗时: %.2f 秒", total_time)
        logger.debug("=" * 50)

        # 主动清理内存，防止连续调用时显存/内存堆积
        gc.collect()

        return result.content if hasattr(result, 'content') else str(result)

    @staticmethod
    def _folder_stamp(name):
        """从事件文件夹名提取时间部分，如 itemsID_1083-2026-11-05_17-55-04-541177-car → 2026-11-05_17-55-04
        该串零填充定长 → 字典序 == 时间序，可直接用于排序。"""
        m = re.search(r'itemsID_\d+-(\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2})', str(name))
        return m.group(1) if m else ''

    def get_client_analyze(self, client_id):
        """
        获取 client 的所有 event 分析（最新事件优先）
        """
        event_list = self.get_evenlist(client_id)
        # 按事件时间倒序：先分析最新的事件（原来 os.scandir 顺序是任意的）
        event_list = sorted(event_list, key=lambda en: self._folder_stamp(en.name), reverse=True)

        history_list = []

        for e_idx, event_dir in enumerate(event_list):

            logger.debug(f"......正在处理第:{e_idx + 1}个事件......")

            cur_res = self.get_one_event_analyze(event_dir=event_dir, client_id=client_id)
            history_list.append(cur_res)

        #事件推理完成之后计算推理事件和分均速度
        logger.info(f"事件总数:{self.events_num}")
        logger.info(f"推理总时长:{self.total_infer_time} s")
        logger.info(f"分均推理速度:{self.events_num/self.total_infer_time*60}/min")
        



        # # 生成当前客户的总结性描述（流式写入文件）
        # conclusion_dir = os.path.join(self.base_dir, client_id)
        # conclusion_path = os.path.join(conclusion_dir, 'conclusion.md')
        # # 先清空文件
        # with open(conclusion_path, 'w', encoding='utf-8') as f:
        #     pass
        # # 流式写入
        # conclusion = self.get_conclusion(cur_histoy=history_list, write_to_file=conclusion_path)

    def get_event_assets(self, event_dir):
        """
        从事件目录中提取 JPG 图片路径列表与 TXT 文件内容

        参数:
            event_dir (str): 事件目录的绝对/相对路径

        返回:
            tuple: (image_path_list, txt_content)
                - image_path_list (list): 所有 JPG 图片的绝对路径列表(无元素则为空列表)
                - txt_content (str): TXT 文件的全文本内容(无 TXT 则返回 None)

        异常:
            FileNotFoundError: 若 event_dir 不存在
            ValueError: 若目录下符合 "itemsID_*.txt" 格式的 TXT 文件数量 ≠ 1
        """
        # 1. 校验目录存在性
        if not os.path.isdir(event_dir):
            raise FileNotFoundError(f"目录不存在: {event_dir}")

        # 2. 初始化存储容器
        image_list = []
        txt_file_path = None
        txt_content = None

        # 3. 遍历目录下所有文件（非递归，仅当前层级）
        for filename in os.listdir(event_dir):
            file_path = os.path.join(event_dir, filename)

            # 跳过子目录，仅处理文件
            if not os.path.isfile(file_path):
                continue

            # 4. 筛选 JPG 图片（支持大小写，如.JPG/.jPg）
            if filename.lower().endswith(".jpg"):

                # 首先判断图片分析模式（合并模式）
                if self.img_mode == "merge":
                    if filename.lower().startswith("merge"):
                        image_list.append(file_path)  # 存储绝对路径
                    else:
                        continue

                # 子图模式
                else:
                    if filename.lower().startswith("merge"):
                        continue
                    else:
                        image_list.append(file_path)  # 存储绝对路径

            # 5. 定位检测信息 TXT 文件（必须同时满足：以 itemsID_ 开头 且 以 .txt 结尾）
            elif (filename.lower().startswith("itemsid") and
                filename.lower().endswith(".txt")):
                if txt_file_path is not None:
                    raise ValueError(f"目录下存在多个 itemsID_*.txt 文件: {txt_file_path} 与 {file_path}")
                txt_file_path = file_path

        # 6. 读取 TXT 内容（若存在）
        if txt_file_path:
            try:
                with open(txt_file_path, "r", encoding="utf-8") as f:
                    txt_content = f.read()
            except Exception as e:
                raise IOError(f"读取TXT文件失败: {str(e)}")
        else:
            txt_content = None  # 无 TXT 时返回 None

        return (image_list, txt_content)

    def get_one_event_analyze(self, event_dir, client_id=None):
        """
        输入:事件路径
        获取1个事件的分析结果
        返回 string
        内部自动根据事件触发类型加载对应提示词
        """
        # 载入对应类别的提示词
        normalized_path = os.path.normpath(event_dir)  # 去除末尾冗余分隔符（如\）
        _, event_name = os.path.split(normalized_path)  # 分割路径，取最后一部分文件夹名(获取事件名称)

        # 提取触发事件目标的 ID 和 类别
        item_id, class_name = extract_info(event_name)

        if class_name is None:
            logger.warning(f"无法从事件名称中提取类别信息: {event_name}")
            return None

        prompt = f"触发本次事件的目标ID:{item_id}\n"

        prompt_template_path = os.path.join(self.base_prompt_dir, class_name + '.txt')

        with open(prompt_template_path, 'r', encoding="utf-8") as f:
            prompt_template = f.read()

        # 获取路径下的图片路径和目标信息(文本)
        img_list, items_info = self.get_event_assets(event_dir)

        logger.debug(img_list)

        final_prompt = prompt + (items_info if items_info else "") + prompt_template

        # 保存分析结果的路径
        result_path = os.path.join(event_dir, 'analyze_results.md')

        # 传入 write_to_file 参数，边生成边写入文件
        analyze_results = self.infer(final_prompt, img_list, write_to_file=result_path)

        # VLM 分析完成 → 回填数据库(失败不影响已入库的 YOLO 字段,也不影响返回)
        self._backfill_to_db(event_dir, item_id, class_name, analyze_results, client_id=client_id)

        # VLM 分析完成 → 推给前端,feed 的「已分析」徽章即时刷新
        # (即使回填失败也推:md 已落盘,前端「已分析」判定以 md 为准)
        cid = client_id or os.path.basename(os.path.dirname(os.path.normpath(str(event_dir))))
        self._emit_analysis_done(cid, event_name)

        return analyze_results

    def _backfill_to_db(self, event_dir, item_id, class_name, analyze_results, client_id=None):
        """
        VLM 分析完成后,把结果回填到 events 表。
        client_id 优先用上游传入的值(get_client_analyze 手里就有,最可靠);
        未传入时才回退为从事件目录 snapshots/<client_id>/<event_name> 反推(兜底)。
        任何失败都只记日志、不抛出 —— 分析结果已写入 analyze_results.md,YOLO 字段不受影响。
        """
        try:
            from vp.db.repo import update_event_analysis  # 延迟导入,避免启动期循环依赖

            if not client_id:
                # 兜底:上游没给 client_id 时,才从事件目录路径反推
                client_id = os.path.basename(os.path.dirname(os.path.normpath(str(event_dir))))
            if not client_id:
                logger.warning("[DB] VLM回填跳过: 无法确定 client_id event_dir=%s", event_dir)
                return

            parsed = parse_analyze_result(analyze_results)
            fields = dict(parsed)
            fields['analyze_result'] = analyze_results if analyze_results else None

            update_event_analysis(
                session_id=client_id,
                trigger_id=item_id,
                category=class_name,
                **fields,
            )
        except Exception as e:
            logger.error("[DB] VLM回填异常 event_dir=%s: %s", event_dir, e)

    def _emit_analysis_done(self, client_id, event_name):
        """分析完成后推送给对应客户端（room=client_id），前端 feed 立即刷新。
        失败只记日志 —— 前端有 10s 轮询兜底。"""
        try:
            from vp.streaming import stream_service
            sio = getattr(stream_service, '_socketio', None)
            if sio is not None and client_id:
                sio.emit('analysis_done', {
                    'client_id': client_id,
                    'event_name': event_name,
                }, room=client_id)
        except Exception as ex:
            logger.debug("[emit] analysis_done 推送失败: %s", ex)

    def get_evenlist(self, client_id):
        """
        获取当前客户 id 的事件列表，以路径形式返回
        """
        target_path = os.path.join(self.base_dir, client_id)
        return self.get_direct_folders(target_path)

    def get_direct_folders(self, target_path):
        """
        统计目标路径下直接子文件夹的个数（非递归）
        参数: target_path - 目标路径字符串
        返回: 文件路径列表
        """
        dir_path_list = []
        with os.scandir(target_path) as entries:  # 自动关闭资源
            for entry in entries:
                if entry.is_dir():  # 仅判断直接子项是否为文件夹
                    dir_path_list.append(entry)
        return dir_path_list

    def get_conclusion(self, cur_histoy, write_to_file=None):
        """
        client 所有事件分析完成之后调用该函数生成总结性文档
        参数:
            cur_histoy (list): 所有事件的分析结果字符串列表
            write_to_file (str): 如果指定，结果会流式写入该文件
        返回:
            str: 生成的巡检总结报告文本
        """
        generated_text = ""

        # 1. 加载总结提示词模板（必须放在 prompt_template/conclusion.txt）
        conclusion_prompt_path = os.path.join(self.base_prompt_dir, "conclusion.txt")
        if not os.path.exists(conclusion_prompt_path):
            raise FileNotFoundError(f"总结提示词模板不存在: {conclusion_prompt_path}")

        with open(conclusion_prompt_path, 'r', encoding='utf-8') as f:
            conclusion_template = f.read()

        # 2. 如果没有任何事件，直接返回空报告
        if not cur_histoy:
            generated_text = "本次巡检未触发任何事件。\n巡检正常，无需处理。"
            if write_to_file:
                with open(write_to_file, 'w', encoding='utf-8') as f:
                    f.write(generated_text)
            return generated_text

        # 3. 拼接所有事件分析结果（每个事件之间用分隔线，便于 VLM 区分）
        history_text = "\n\n" + "=" * 80 + "\n\n".join(cur_histoy) + "\n\n" + "=" * 80

        # 4. 构造最终输入提示
        final_prompt = conclusion_template + "\n\n【本次巡检所有事件分析结果如下】\n" + history_text

        # 5. 调用 VLM 生成总结报告（流式写入文件）
        generated_text = self.infer(final_prompt, img_path=None, write_to_file=write_to_file)

        return generated_text

    def convert_to_base64(self, pil_image):
        """
        Convert PIL images to Base64 encoded strings
        :param pil_image: PIL image
        :return: Re-sized Base64 string
        """
        buffered = BytesIO()
        pil_image.save(buffered, format="JPEG")
        img_str = base64.b64encode(buffered.getvalue()).decode("utf-8")
        return img_str

    def add_client(self, client_id):
        """
        增加 client, 必须要先添加 client, 才能开始 LLM 推理
        """
        if not self.enable:
            logger.info("LLM 分析模块已禁用，跳过 client_id=%s", client_id)
            self.add_processed_client(client_id)
            return
        self.client_queue.put(client_id)

    def add_processed_client(self, client_id):
        """
        添加已经处理完成后的 client
        """
        self.processed_client.add(client_id)
        if len(self.processed_client) > 200:
            self.processed_client.clear()

    def worker(self):
        while True:
            try:
                if self.enable:
                    logger.debug("LLM检索中")
                    client_id = self.client_queue.get(timeout=0.5)
                    self.get_client_analyze(client_id)
                    self.add_processed_client(client_id)

                time.sleep(1)

            except queue.Empty:
                logger.debug("LLM队列为空, 等待中")
                time.sleep(1)
                continue
            except Exception as e:
                logger.error(f"Analyzer分析错误: {e}")
                break
