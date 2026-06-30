"""阿里云百炼 Paraformer ASR

使用阿里云 DashScope 的录音文件识别 API (paraformer-v2)。
- 申请: https://bailian.console.aliyun.com → API-KEY 管理
- 文档: https://help.aliyun.com/zh/dashscope/developer-reference/api-details
- 限制: 单次最多 12 小时音频，不支持本地文件（需公网 URL）
"""
import json
import asyncio
import logging
import urllib.request
from typing import Optional, List, Dict, Any
from app.config import settings

logger = logging.getLogger(__name__)


class AliyunAsrError(Exception):
    pass


class AliyunAsrProvider:
    """阿里云 DashScope ASR 适配器"""

    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None):
        self.api_key = api_key or settings.DASHSCOPE_API_KEY
        self.model = model or settings.DASHSCOPE_ASR_MODEL

    def is_available(self) -> bool:
        return bool(self.api_key)

    async def transcribe(self, audio_url: str, language: str = "zh") -> Dict[str, Any]:
        """提交转写任务并等待结果。返回 {transcript, duration_seconds, segments}

        阿里云 paraformer-v2 单文件上限是 2GB / 12 小时，足够覆盖绝大多数会议/课程。
        所以"切片"主要解决的是上传 25MB 限制 + 加快用户感知响应。
        v5 m4：批量音频 URL 改为并发提交，最终拼接结果。
        """
        if not self.is_available():
            raise AliyunAsrError("DASHSCOPE_API_KEY not configured")

        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, lambda: self._sync_transcribe(audio_url, language))

    async def transcribe_batch(self, audio_urls: list[str], language: str = "zh") -> Dict[str, Any]:
        """批量并发转写多个 URL，按顺序拼接结果"""
        if not audio_urls:
            raise AliyunAsrError("no audio_urls")
        if len(audio_urls) == 1:
            return await self.transcribe(audio_urls[0], language)

        # 并发提交
        loop = asyncio.get_event_loop()
        tasks = [loop.run_in_executor(None, lambda u=u: self._sync_transcribe(u, language))
                 for u in audio_urls]
        results = await asyncio.gather(*tasks, return_exceptions=True)

        # 按顺序拼接
        all_text: list[str] = []
        all_segments: list[Dict[str, Any]] = []
        total_dur = 0.0
        time_offset = 0.0
        for idx, r in enumerate(results):
            if isinstance(r, Exception):
                logger.warning("asr_batch_part_failed idx=%d err=%s", idx, r)
                continue
            if r.get("transcript"):
                all_text.append(r["transcript"])
            for seg in r.get("segments", []) or []:
                all_segments.append({
                    "start": seg.get("start", 0) + time_offset,
                    "end": seg.get("end", 0) + time_offset,
                    "text": seg.get("text", ""),
                })
            d = r.get("duration_seconds") or 0
            total_dur += d
            time_offset += d
        return {
            "transcript": "\n".join(all_text),
            "duration_seconds": round(total_dur, 2) if total_dur > 0 else None,
            "segments": all_segments,
            "parts_count": len(audio_urls),
        }

    def _sync_transcribe(self, audio_url: str, language: str) -> Dict[str, Any]:
        """阻塞调用阿里云（在线程池中跑）"""
        try:
            import dashscope
            from dashscope.audio.asr import Transcription
        except ImportError:
            raise AliyunAsrError("dashscope SDK not installed: pip install dashscope")

        dashscope.api_key = self.api_key

        # 语言提示
        lang_hints = [language]
        if language == "zh":
            lang_hints.append("en")  # 中英混说

        logger.info("aliyun_asr_submit url=%s model=%s", audio_url, self.model)

        # 提交任务
        submit = Transcription.async_call(
            model=self.model,
            file_urls=[audio_url],
            language_hints=lang_hints,
        )
        if submit.status_code != 200:
            raise AliyunAsrError(f"DashScope submit failed: {getattr(submit, 'message', submit)}")

        # 从 output 拿 task_id（兼容 dict / 对象 两种形式）
        sub_output = submit.output
        task_id = sub_output["task_id"] if isinstance(sub_output, dict) else sub_output.task_id

        # 等待完成（DashScope 内部轮询）
        result = Transcription.wait(task=task_id)
        if result.status_code != 200:
            raise AliyunAsrError(f"DashScope wait failed: {getattr(result, 'message', result)}")

        # 解析结果
        return self._parse_result(result.output)

    @staticmethod
    def _parse_result(output: Any) -> Dict[str, Any]:
        # dashscope 的部分 Response 对象继承自 dict 且重写了 __getattr__，
        # 用 hasattr() 检查 to_dict 会触发 KeyError，必须在 class 上检查
        if isinstance(output, dict):
            pass  # 已经是 dict
        elif hasattr(type(output), "to_dict"):
            output = output.to_dict()
        else:
            try:
                output = dict(output)
            except Exception:
                output = {k: getattr(output, k) for k in dir(output) if not k.startswith("_") and not callable(getattr(output, k, None))}

        results = output.get("results", []) or []
        all_text: List[str] = []
        all_segments: List[Dict[str, Any]] = []
        total_duration = 0.0

        for r in results:
            transcript_url = r.get("transcription_url")
            if not transcript_url:
                if r.get("subtask_status") == "FAILED":
                    raise AliyunAsrError(f"ASR subtask failed: {r.get('message')}")
                continue
            try:
                with urllib.request.urlopen(transcript_url, timeout=30) as resp:
                    transcript_data = json.loads(resp.read().decode("utf-8"))
            except Exception as e:
                logger.error("aliyun_asr_download_failed url=%s err=%s", transcript_url, e)
                raise AliyunAsrError(f"Failed to download transcript: {e}")

            for t in transcript_data.get("transcripts", []) or []:
                text = (t.get("text") or "").strip()
                if text:
                    all_text.append(text)
                for s in t.get("sentences", []) or []:
                    all_segments.append({
                        "start": (s.get("begin_time") or 0) / 1000.0,
                        "end": (s.get("end_time") or 0) / 1000.0,
                        "text": (s.get("text") or "").strip(),
                    })
                end_time = (t.get("end_time") or 0) / 1000.0
                if end_time > total_duration:
                    total_duration = end_time

        return {
            "transcript": "\n".join(all_text),
            "duration_seconds": round(total_duration, 2) if total_duration > 0 else None,
            "segments": all_segments,
        }


# 全局单例
aliyun_asr = AliyunAsrProvider()
