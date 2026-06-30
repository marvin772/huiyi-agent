"""Doubao Memo API adapter for recording/video organization.

Official API doc: https://www.volcengine.com/docs/6561/1798094
"""
import asyncio
import json
import logging
import os
import time
import uuid
from typing import Any, Optional
from urllib.parse import urlparse

import httpx

from app.config import settings

logger = logging.getLogger(__name__)


class DoubaoMemoError(Exception):
    pass


class DoubaoMemoProvider:
    """Volcengine Doubao Memo adapter.

    It returns the same internal shape the app already stores after DeepSeek
    summarization, so only the recording/video path needs to change.
    """

    _VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".avi", ".flv", ".wmv", ".mpeg", ".mpg"}
    _ABSENT_VALUES = {"", "无", "暂无", "none", "null", "n/a", "没有", "未提及"}

    def __init__(self, app_key: Optional[str] = None, access_key: Optional[str] = None):
        self.app_key = app_key or settings.DOUBAO_MEMO_APP_KEY
        self.access_key = access_key or settings.DOUBAO_MEMO_ACCESS_KEY
        self.resource_id = settings.DOUBAO_MEMO_RESOURCE_ID
        self.submit_url = settings.DOUBAO_MEMO_SUBMIT_URL
        self.query_url = settings.DOUBAO_MEMO_QUERY_URL
        self.all_activate = settings.DOUBAO_MEMO_ALL_ACTIVATE
        self.poll_interval_seconds = settings.DOUBAO_MEMO_POLL_INTERVAL_SECONDS
        self.max_wait_seconds = settings.DOUBAO_MEMO_MAX_WAIT_SECONDS
        self.timeout_seconds = settings.DOUBAO_MEMO_TIMEOUT_SECONDS

    def is_available(self) -> bool:
        return bool(self.app_key and self.access_key)

    async def analyze(
        self,
        audio_url: Optional[str] = None,
        audio_urls: Optional[list[str]] = None,
        language: str = "zh",
    ) -> dict[str, Any]:
        if not self.is_available():
            raise DoubaoMemoError("DOUBAO_MEMO_APP_KEY/DOUBAO_MEMO_ACCESS_KEY not configured")
        urls = [str(u).strip() for u in (audio_urls or []) if str(u).strip()]
        if not urls and audio_url:
            urls = [str(audio_url).strip()]
        if not urls:
            raise DoubaoMemoError("no audio_url/audio_urls")

        if len(urls) == 1:
            result = await self._analyze_one(urls[0], language=language)
            result["parts_count"] = 1
            return result

        results = await asyncio.gather(
            *[self._analyze_one(url, language=language) for url in urls],
            return_exceptions=True,
        )
        ok_results = []
        for idx, result in enumerate(results):
            if isinstance(result, Exception):
                logger.warning("doubao_memo_part_failed idx=%s err=%s", idx, result)
                continue
            ok_results.append(result)
        if not ok_results:
            first_error = next((r for r in results if isinstance(r, Exception)), None)
            raise DoubaoMemoError(str(first_error) if first_error else "all parts failed")
        return self._merge_results(ok_results)

    async def _analyze_one(self, file_url: str, language: str) -> dict[str, Any]:
        task_id = await self._submit(file_url, language)
        query_payload = await self._wait_for_result(task_id)
        files = self._extract_result_file_urls(query_payload)
        file_payloads = await self._download_result_files(files)
        return self._normalize_result(file_payloads, query_payload)

    async def _submit(self, file_url: str, language: str) -> str:
        request_id = str(uuid.uuid4())
        translate = self._translation_enabled(language)
        body = {
            "Input": {
                "Offline": {
                    "FileURL": file_url,
                    "FileType": self._infer_file_type(file_url),
                }
            },
            "Params": {
                "AllActivate": self.all_activate,
                "SourceLang": self._source_lang(language),
                "AudioTranscriptionEnable": True,
                "AudioTranscriptionParams": {
                    "SpeakerIdentification": True,
                    "NumberOfSpeaker": 0,
                    "HotWords": "",
                    "NeedWordTimeSeries": False,
                },
                "TranslationEnable": translate,
                "TranslationParams": {"TargetLang": self._target_lang(language) if translate else "zh_cn"},
                "InformationExtractionEnabled": True,
                "InformationExtractionParams": {"Types": ["todo_list", "question_answer"]},
                "SummarizationEnabled": True,
                "SummarizationParams": {"Types": ["summary"]},
                "ChapterEnabled": True,
            },
        }
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            resp = await client.post(
                self.submit_url,
                headers=self._headers(request_id, submit=True),
                json=body,
            )
        payload = self._response_json(resp)
        self._raise_for_api_error(resp, payload, action="submit")
        task_id = self._extract_task_id(payload)
        if not task_id:
            raise DoubaoMemoError("Doubao Memo submit failed: missing TaskID")
        logger.info("doubao_memo_submitted task_id=%s request_id=%s url=%s", task_id, request_id, file_url)
        return task_id

    async def _wait_for_result(self, task_id: str) -> dict[str, Any]:
        start = time.monotonic()
        while True:
            try:
                payload = await self._query(task_id)
            except (httpx.HTTPError, TimeoutError) as e:
                if time.monotonic() - start > self.max_wait_seconds:
                    raise DoubaoMemoError(f"Doubao Memo query failed after retry: {e}")
                logger.warning("doubao_memo_query_retry task_id=%s err=%s", task_id, e)
                await asyncio.sleep(self.poll_interval_seconds)
                continue
            task_status = self._extract_task_status(payload)
            if task_status == "success":
                return payload
            if task_status == "failed":
                raise DoubaoMemoError(self._extract_error_message(payload) or "Doubao Memo task failed")
            if time.monotonic() - start > self.max_wait_seconds:
                raise DoubaoMemoError(f"Doubao Memo task timed out after {self.max_wait_seconds}s")
            await asyncio.sleep(self.poll_interval_seconds)

    async def _query(self, task_id: str) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            resp = await client.post(
                self.query_url,
                headers=self._headers(str(uuid.uuid4())),
                json={"TaskID": task_id},
            )
        payload = self._response_json(resp)
        if resp.status_code >= 400:
            self._raise_for_api_error(resp, payload, action="query")
        return payload

    async def _download_result_files(self, files: dict[str, str]) -> dict[str, Any]:
        async def fetch_one(name: str, url: str) -> tuple[str, Any]:
            try:
                resp = await client.get(url)
                resp.raise_for_status()
                return name, self._response_json(resp)
            except Exception as e:
                logger.warning("doubao_memo_result_download_failed name=%s url=%s err=%s", name, url, e)
                return name, None

        async with httpx.AsyncClient(timeout=max(30.0, self.timeout_seconds)) as client:
            results = await asyncio.gather(*(fetch_one(name, url) for name, url in files.items()))
        return {name: payload for name, payload in results if payload is not None}

    def _headers(self, request_id: str, submit: bool = False) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "X-Api-App-Key": self.app_key,
            "X-Api-Access-Key": self.access_key,
            "X-Api-Resource-Id": self.resource_id,
            "X-Api-Request-Id": request_id,
        }
        if submit:
            headers["X-Api-Sequence"] = "-1"
        return headers

    def _extract_result_file_urls(self, payload: dict[str, Any]) -> dict[str, str]:
        data = self._payload_data(payload)
        result = data.get("Result") or data.get("result") or {}
        mapping = {
            "transcription": "AudioTranscriptionFile",
            "chapters": "ChapterFile",
            "information": "InformationExtractionFile",
            "summary": "SummarizationFile",
            "translation": "TranslationFile",
        }
        files: dict[str, str] = {}
        for name, key in mapping.items():
            value = result.get(key) or result.get(key[:1].lower() + key[1:])
            if isinstance(value, str) and value.strip():
                files[name] = value.strip()
            elif isinstance(value, list):
                first = next((str(v).strip() for v in value if str(v).strip()), "")
                if first:
                    files[name] = first
        return files

    def _normalize_result(self, file_payloads: dict[str, Any], query_payload: dict[str, Any]) -> dict[str, Any]:
        transcript, segments, duration = self._normalize_transcription(file_payloads.get("transcription"))
        translation = self._normalize_translation(file_payloads.get("translation"))
        summary_doc = self._normalize_summary_doc(file_payloads.get("summary"))
        chapters = self._normalize_chapters(file_payloads.get("chapters"))
        tasks = self._normalize_tasks(file_payloads.get("information"))

        timeline = list(chapters.get("timeline") or [])
        key_decisions = list(chapters.get("key_decisions") or [])
        title = summary_doc.get("title") or chapters.get("title") or "录音整理"
        conclusion = summary_doc.get("conclusion") or self._fallback_conclusion(transcript, key_decisions)
        next_steps = self._build_next_steps(tasks)
        structure_chart = self._build_structure_chart(title, conclusion, chapters.get("items") or [], tasks)

        summary = {
            "conclusion": conclusion,
            "key_decisions": key_decisions,
            "tasks": tasks,
            "timeline": timeline,
            "next_steps": next_steps,
            "structure_chart": structure_chart,
            "tokens_used": None,
        }
        return {
            "transcript": transcript,
            "translation": translation,
            "duration_seconds": duration,
            "segments": segments,
            "summary": summary,
            "raw": {
                "query": query_payload,
                "files": file_payloads,
            },
        }

    def _merge_results(self, results: list[dict[str, Any]]) -> dict[str, Any]:
        transcripts: list[str] = []
        translations: list[str] = []
        all_segments: list[dict[str, Any]] = []
        summaries: list[dict[str, Any]] = []
        total_duration = 0.0
        offset = 0.0
        for idx, result in enumerate(results):
            transcript = (result.get("transcript") or "").strip()
            if transcript:
                transcripts.append(transcript)
            translation = (result.get("translation") or "").strip()
            if translation:
                translations.append(translation)
            for seg in result.get("segments", []) or []:
                all_segments.append({
                    "start": round(float(seg.get("start") or 0) + offset, 3),
                    "end": round(float(seg.get("end") or 0) + offset, 3),
                    "text": seg.get("text", ""),
                })
            duration = result.get("duration_seconds")
            if not duration and result.get("segments"):
                duration = max((s.get("end") or 0) for s in result.get("segments", []) or [])
            duration = float(duration or 0)
            total_duration += duration
            offset += duration
            summary = result.get("summary") or {}
            summaries.append({"index": idx + 1, "summary": summary})

        tasks: list[dict[str, Any]] = []
        timeline: list[dict[str, Any]] = []
        key_decisions: list[str] = []
        conclusions: list[str] = []
        for part in summaries:
            idx = part["index"]
            summary = part["summary"]
            if summary.get("conclusion"):
                conclusions.append(f"第{idx}段：{summary['conclusion']}")
            tasks.extend(summary.get("tasks") or [])
            key_decisions.extend(summary.get("key_decisions") or [])
            timeline.extend(summary.get("timeline") or [])

        conclusion = "\n".join(conclusions).strip()
        summary = {
            "conclusion": conclusion or self._fallback_conclusion("\n".join(transcripts), key_decisions),
            "key_decisions": key_decisions,
            "tasks": tasks,
            "timeline": timeline,
            "next_steps": self._build_next_steps(tasks),
            "structure_chart": {
                "label": "录音整理",
                "children": [
                    {
                        "label": f"第{part['index']}段",
                        "children": self._chart_children_from_summary(part["summary"]),
                    }
                    for part in summaries
                ],
            },
            "tokens_used": None,
        }
        return {
            "transcript": "\n".join(transcripts),
            "translation": "\n".join(translations),
            "duration_seconds": round(total_duration, 2) if total_duration > 0 else None,
            "segments": all_segments,
            "parts_count": len(results),
            "summary": summary,
            "raw": {"parts": [r.get("raw") for r in results]},
        }

    @classmethod
    def _normalize_transcription(cls, data: Any) -> tuple[str, list[dict[str, Any]], Optional[float]]:
        sentences: list[dict[str, Any]] = []
        cls._collect_sentence_items(data, sentences)
        texts: list[str] = []
        segments: list[dict[str, Any]] = []
        duration = 0.0

        for item in sentences:
            text = cls._clean_text(item.get("content") or item.get("text") or item.get("sentence") or item.get("utterance"))
            if not text:
                continue
            texts.append(text)
            start_key = "start_time" if "start_time" in item else "start"
            end_key = "end_time" if "end_time" in item else "end"
            start = cls._time_to_seconds(item.get(start_key), assume_ms=start_key == "start_time") or 0.0
            end = cls._time_to_seconds(item.get(end_key), assume_ms=end_key == "end_time")
            if end is None:
                end = start
            duration = max(duration, end)
            segments.append({"start": round(start, 3), "end": round(end, 3), "text": text})

        if not texts:
            blob = cls._extract_text_blob(data)
            if blob:
                texts.append(blob)
        return "\n".join(texts), segments, round(duration, 2) if duration > 0 else None

    @classmethod
    def _collect_sentence_items(cls, node: Any, out: list[dict[str, Any]]) -> None:
        if isinstance(node, list):
            for item in node:
                cls._collect_sentence_items(item, out)
            return
        if not isinstance(node, dict):
            return
        has_text = any(node.get(k) for k in ("content", "text", "sentence", "utterance"))
        has_sentence_shape = any(k in node for k in ("sentence_id", "paragraph_id", "speaker", "start_time", "end_time", "words"))
        if has_text and has_sentence_shape:
            out.append(node)
            return
        for value in node.values():
            cls._collect_sentence_items(value, out)

    @classmethod
    def _normalize_summary_doc(cls, data: Any) -> dict[str, str]:
        if isinstance(data, str):
            return {"title": "", "conclusion": cls._clean_text(data)}
        if not isinstance(data, dict):
            return {"title": "", "conclusion": ""}
        return {
            "title": cls._clean_text(data.get("title") or data.get("name")),
            "conclusion": cls._clean_text(
                data.get("paragraph") or data.get("summary") or data.get("content") or data.get("text")
            ),
        }

    @classmethod
    def _normalize_translation(cls, data: Any) -> str:
        if data is None:
            return ""
        if isinstance(data, str):
            return cls._clean_text(data)
        sentences: list[dict[str, Any]] = []
        cls._collect_sentence_items(data, sentences)
        texts = [
            cls._clean_text(item.get("content") or item.get("text") or item.get("sentence") or item.get("utterance"))
            for item in sentences
        ]
        texts = [text for text in texts if text]
        if texts:
            return "\n".join(texts)
        if isinstance(data, list):
            out: list[str] = []
            for item in data:
                text = cls._normalize_translation(item)
                if text:
                    out.append(text)
            return "\n".join(out)
        if isinstance(data, dict):
            for key in ("translation", "translated_text", "translatedText", "text", "content", "paragraph"):
                value = data.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
            for key in ("sentences", "transcripts", "results", "data", "items"):
                value = data.get(key)
                text = cls._normalize_translation(value)
                if text:
                    return text
        return ""

    @classmethod
    def _normalize_chapters(cls, data: Any) -> dict[str, Any]:
        if isinstance(data, dict):
            raw_items = data.get("chapter_summary") or data.get("chapters") or data.get("items") or []
        elif isinstance(data, list):
            raw_items = data
        else:
            raw_items = []
        items: list[dict[str, Any]] = []
        timeline: list[dict[str, Any]] = []
        key_decisions: list[str] = []
        for item in raw_items or []:
            if not isinstance(item, dict):
                continue
            title = cls._clean_text(item.get("title") or item.get("topic") or item.get("name")) or "章节"
            summary = cls._clean_text(item.get("summary") or item.get("content") or item.get("paragraph"))
            start = cls._time_to_seconds(item.get("start_time") or item.get("start"), assume_ms="start_time" in item)
            end = cls._time_to_seconds(item.get("end_time") or item.get("end"), assume_ms="end_time" in item)
            items.append({"title": title, "summary": summary, "start": start, "end": end})
            timeline.append({
                "time": cls._format_time(start),
                "event": title,
                "description": summary or None,
            })
            key_decisions.append(summary or title)
        title = ""
        if isinstance(data, dict):
            title = cls._clean_text(data.get("title") or data.get("name"))
        return {"title": title, "items": items, "timeline": timeline, "key_decisions": key_decisions}

    @classmethod
    def _normalize_tasks(cls, data: Any) -> list[dict[str, Any]]:
        if isinstance(data, dict):
            raw_tasks = (
                data.get("todo_list")
                or data.get("todos")
                or data.get("tasks")
                or data.get("action_items")
                or []
            )
        elif isinstance(data, list):
            raw_tasks = data
        else:
            raw_tasks = []
        tasks: list[dict[str, Any]] = []
        for item in raw_tasks or []:
            if not isinstance(item, dict):
                continue
            polished = item.get("polished_res") if isinstance(item.get("polished_res"), dict) else {}
            content = cls._clean_text(polished.get("content") or item.get("content") or item.get("text"))
            if not content:
                continue
            assignee = cls._first_meaningful(item.get("executor") or item.get("assignee") or item.get("owner"))
            due_date = cls._first_meaningful(item.get("execution_ddl") or item.get("due_date") or item.get("execution_time"))
            tasks.append({
                "content": content,
                "assignee": assignee,
                "due_date": due_date,
                "priority": cls._clean_text(item.get("priority")) or "medium",
            })
        return tasks

    @classmethod
    def _build_structure_chart(
        cls,
        title: str,
        conclusion: str,
        chapters: list[dict[str, Any]],
        tasks: list[dict[str, Any]],
    ) -> dict[str, Any]:
        children: list[dict[str, Any]] = []
        for item in chapters:
            child = {"label": item.get("title") or "章节"}
            if item.get("summary"):
                child["children"] = [{"label": cls._short_label(item["summary"])}]
            children.append(child)
        if tasks:
            children.append({
                "label": "待办",
                "children": [{"label": cls._short_label(t.get("content", ""))} for t in tasks[:8]],
            })
        if not children and conclusion:
            children.append({"label": cls._short_label(conclusion)})
        return {"label": cls._short_label(title or "录音整理"), "children": children}

    @classmethod
    def _chart_children_from_summary(cls, summary: dict[str, Any]) -> list[dict[str, Any]]:
        children: list[dict[str, Any]] = []
        if summary.get("conclusion"):
            children.append({"label": cls._short_label(summary["conclusion"])})
        decisions = summary.get("key_decisions") or []
        if decisions:
            children.append({"label": "要点", "children": [{"label": cls._short_label(x)} for x in decisions[:6]]})
        tasks = summary.get("tasks") or []
        if tasks:
            children.append({"label": "待办", "children": [{"label": cls._short_label(t.get("content", ""))} for t in tasks[:6]]})
        return children

    @classmethod
    def _fallback_conclusion(cls, transcript: str, key_decisions: list[str]) -> str:
        if key_decisions:
            return "\n".join(str(x) for x in key_decisions[:5])
        return cls._short_label(transcript, limit=400)

    @classmethod
    def _build_next_steps(cls, tasks: list[dict[str, Any]]) -> Optional[str]:
        if not tasks:
            return None
        return "\n".join(f"- {t.get('content', '')}" for t in tasks[:8])

    @classmethod
    def _source_lang(cls, language: str) -> str:
        lang = (language or "zh").lower()
        if lang.startswith("en"):
            return "en_us"
        return "zh_cn"

    @classmethod
    def _translation_enabled(cls, language: str) -> bool:
        return cls._source_lang(language) == "en_us"

    @classmethod
    def _target_lang(cls, language: str) -> str:
        return "zh_cn" if cls._source_lang(language) == "en_us" else "en_us"

    @classmethod
    def _infer_file_type(cls, file_url: str) -> str:
        ext = os.path.splitext(urlparse(file_url).path.lower())[1]
        return "video" if ext in cls._VIDEO_EXTS else "audio"

    @classmethod
    def _payload_data(cls, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            return {}
        data = payload.get("Data") or payload.get("data")
        return data if isinstance(data, dict) else payload

    @classmethod
    def _extract_task_status(cls, payload: dict[str, Any]) -> str:
        data = cls._payload_data(payload)
        for source in (data, payload):
            for key in ("Status", "status", "TaskStatus", "task_status"):
                value = source.get(key) if isinstance(source, dict) else None
                if value:
                    return str(value).lower()
        return "running"

    @classmethod
    def _extract_task_id(cls, payload: dict[str, Any]) -> str:
        data = cls._payload_data(payload)
        for source in (data, payload):
            for key in ("TaskID", "task_id", "TaskId", "taskId"):
                value = source.get(key) if isinstance(source, dict) else None
                if value:
                    return str(value).strip()
        return ""

    @classmethod
    def _extract_error_message(cls, payload: dict[str, Any]) -> str:
        data = cls._payload_data(payload)
        for source in (data, payload):
            for key in ("Message", "message", "Error", "error", "ErrMsg", "err_msg"):
                value = source.get(key) if isinstance(source, dict) else None
                if value:
                    return str(value)
        return ""

    @classmethod
    def _response_json(cls, resp: httpx.Response) -> Any:
        try:
            return resp.json()
        except Exception:
            text = resp.text.strip()
            if not text:
                return {}
            try:
                return json.loads(text)
            except Exception:
                return {"raw": text}

    @classmethod
    def _raise_for_api_error(cls, resp: httpx.Response, payload: Any, action: str) -> None:
        status_code = str(resp.headers.get("X-Api-Status-Code") or "")
        message = resp.headers.get("X-Api-Message") or cls._extract_error_message(payload if isinstance(payload, dict) else {})
        if resp.status_code >= 400:
            raise DoubaoMemoError(f"Doubao Memo {action} HTTP {resp.status_code}: {message or resp.text[:200]}")
        if status_code and status_code != "20000000":
            raise DoubaoMemoError(f"Doubao Memo {action} failed: {status_code} {message}".strip())

    @classmethod
    def _extract_text_blob(cls, node: Any) -> str:
        if isinstance(node, str):
            return cls._clean_text(node)
        if isinstance(node, dict):
            for key in ("transcript", "text", "content", "paragraph", "summary"):
                value = cls._clean_text(node.get(key))
                if value:
                    return value
        return ""

    @classmethod
    def _clean_text(cls, value: Any) -> str:
        if value is None:
            return ""
        return str(value).strip()

    @classmethod
    def _short_label(cls, value: Any, limit: int = 60) -> str:
        text = cls._clean_text(value).replace("\n", " ")
        return text[:limit].strip() if len(text) > limit else text

    @classmethod
    def _first_meaningful(cls, value: Any) -> Optional[str]:
        if isinstance(value, list):
            for item in value:
                found = cls._first_meaningful(item)
                if found:
                    return found
            return None
        if isinstance(value, dict):
            for key in ("name", "text", "content", "value", "time", "date"):
                found = cls._first_meaningful(value.get(key))
                if found:
                    return found
            return None
        text = cls._clean_text(value)
        return None if text.lower() in cls._ABSENT_VALUES else text

    @classmethod
    def _time_to_seconds(cls, value: Any, assume_ms: bool = False) -> Optional[float]:
        if value is None or value == "":
            return None
        try:
            number = float(value)
        except Exception:
            return None
        if assume_ms or abs(number) > 1000:
            number = number / 1000.0
        return number

    @classmethod
    def _format_time(cls, seconds: Optional[float]) -> Optional[str]:
        if seconds is None:
            return None
        total = max(0, int(seconds))
        minute, second = divmod(total, 60)
        hour, minute = divmod(minute, 60)
        if hour:
            return f"{hour:02d}:{minute:02d}:{second:02d}"
        return f"{minute:02d}:{second:02d}"


doubao_memo = DoubaoMemoProvider()
