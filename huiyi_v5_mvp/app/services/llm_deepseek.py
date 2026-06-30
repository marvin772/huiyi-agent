"""DeepSeek LLM 适配器 - 会议总结"""
import json
import logging
from typing import Optional, Dict, Any
from openai import AsyncOpenAI
from app.config import settings

logger = logging.getLogger(__name__)


class DeepSeekError(Exception):
    pass


SUMMARY_PROMPT_ZH = """你是专业的学习、科研、面试与会议内容整理助手。请根据下面的文字记录，生成结构化纪要。

要求：
1. 输出必须是合法的 JSON 对象（不要 markdown 包裹）
2. 准确提炼，不要虚构内容
3. 时间线按事件发生顺序排列
4. 任务必须包含负责人（assignee）和优先级（priority: high/medium/low）
5. due_date：内容里明确提到具体时间点（如「明早8点」「周三下午3点」「6月20日15:00」）时，写成 "YYYY-MM-DD HH:MM"；只说到某天就写 "YYYY-MM-DD"；没提就用 null
6. **structure_chart 要根据内容性质选择最合适的图表类型**（很重要）

structure_chart 的 chart_type 取值及适用场景：
  - "mindmap"   思维导图，适合：会议总览、知识点全景、议题发散
  - "flowchart" 流程图，适合：步骤型内容、有先后/因果关系
  - "timeline"  时间线，适合：按时间顺序的事件序列
  - "tree"      层级树，适合：分类清晰的层级关系（项目分解、组织架构）
  - "graph"     关系图，适合：实体之间的相互联系、网络关系

输出 JSON 格式：
{
    "conclusion": "核心结论摘要（不超过 200 字）",
    "key_decisions": ["决策 1", "决策 2"],
    "tasks": [
        {"content": "任务内容", "assignee": "张三", "due_date": "2026-06-30", "priority": "high"}
    ],
    "timeline": [
        {"time": "14:05", "event": "事件标题", "description": "事件描述"}
    ],
    "next_steps": "下一步总结（可空）",
    "structure_chart": <见下方对应类型的结构>
}

🔑 五种 chart_type 的具体 schema（极其重要，请严格按照对应结构生成）：

【mindmap 思维导图】
{
  "chart_type": "mindmap",
  "label": "中心主题",
  "children": [
    {"label": "分支1", "children": [
        {"label": "子点1"}, {"label": "子点2"}
    ]},
    {"label": "分支2", "children": [
        {"label": "子点A"}
    ]}
  ]
}

【flowchart 流程图】（必须有连线方向，children 顺序代表流向）
{
  "chart_type": "flowchart",
  "label": "开始",
  "children": [
    {"label": "步骤1", "children": [
      {"label": "步骤2", "children": [
        {"label": "步骤3"}
      ]}
    ]}
  ]
}
（即每一步都嵌套在上一步的 children 里，形成链式）

【timeline 时间线】（极其重要，children 是时间点，每个时间点的 children 是该时间发生的事）
{
  "chart_type": "timeline",
  "label": "本周工作时间线",
  "children": [
    {"label": "周一 05-25", "children": [
      {"label": "Kickoff 启动会"},
      {"label": "项目立项"}
    ]},
    {"label": "周二 05-26", "children": [
      {"label": "写设计文档"}
    ]},
    {"label": "周三 05-27", "children": [
      {"label": "设计评审"}
    ]}
  ]
}
⚠️ timeline 的事件**必须放在每个时间点的 children 里**，不能只放时间点没事件！

【tree 层级树】（典型层级结构）
{
  "chart_type": "tree",
  "label": "公司",
  "children": [
    {"label": "技术部", "children": [
      {"label": "刘工"}, {"label": "张凯"}
    ]},
    {"label": "产品部", "children": [
      {"label": "王经理"}, {"label": "赵雅"}
    ]}
  ]
}

【graph 关系图】（双向/多向，用 edge_label 标注关系）
{
  "chart_type": "graph",
  "label": "李总",
  "children": [
    {"label": "王经理", "edge_label": "汇报"},
    {"label": "张总监", "edge_label": "汇报", "children": [
      {"label": "刘工", "edge_label": "管理"}
    ]}
  ]
}

🎯 通用质量要求：
1. label 必须有意义的文字，不要空字符串
2. 每个叶子节点要有具体内容，不要只有泛泛的标签
3. timeline 的每个时间点必须有 children（事件），否则图渲染出来是空的
4. flowchart 的步骤要嵌套在 children 里形成链
5. 节点深度通常 2-4 层最佳，太浅没信息，太深难看
"""


class DeepSeekProvider:
    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None):
        # 云中转模式：不带真 key，base_url 指向中转，用设备号鉴权；否则直连 DeepSeek
        self.relay = bool(settings.AI_RELAY_URL)
        if self.relay:
            self.api_key = settings.DEVICE_TOKEN or "relay"
            self.base_url = settings.AI_RELAY_URL
        else:
            self.api_key = api_key or settings.DEEPSEEK_API_KEY
            self.base_url = settings.DEEPSEEK_BASE_URL
        self.model = model or settings.DEEPSEEK_MODEL
        self._client: Optional[AsyncOpenAI] = None

    @property
    def client(self) -> Optional[AsyncOpenAI]:
        """延迟初始化，避免无 key 时模块导入失败"""
        if self._client is None and (self.relay or self.api_key):
            self._client = AsyncOpenAI(api_key=self.api_key or "relay", base_url=self.base_url)
        return self._client

    def is_available(self) -> bool:
        return self.relay or bool(self.api_key) or settings.MOCK_AI

    async def summarize(self, transcript: str, language: str = "zh",
                        custom_instructions: Optional[str] = None) -> Dict[str, Any]:
        """根据 transcript 生成结构化纪要"""
        if settings.MOCK_AI:
            first = transcript.strip().replace("\n", " ")[:80] or "本次内容"
            return {
                "conclusion": f"本地演示总结：{first}",
                "key_decisions": ["已整理核心信息", "已沉淀到总知识库"],
                "tasks": [
                    {"content": "确认真实 DeepSeek API Key 后切换到正式模式", "assignee": None, "due_date": None, "priority": "medium"}
                ],
                "timeline": [{"time": "现在", "event": "本地演示处理", "description": "MOCK_AI=true 未调用外部模型"}],
                "next_steps": "继续测试历史记录和总知识库 UI；上线前换成真实 API Key。",
                "structure_chart": {
                    "chart_type": "mindmap",
                    "label": "本地演示知识",
                    "children": [
                        {"label": "核心内容", "children": [{"label": first}]},
                        {"label": "下一步", "children": [{"label": "配置真实 API Key"}]},
                    ],
                },
                "tokens_used": 0,
            }
        if not self.is_available():
            raise DeepSeekError("DEEPSEEK_API_KEY not configured")

        system_prompt = SUMMARY_PROMPT_ZH
        if custom_instructions:
            system_prompt += f"\n\n补充指令：{custom_instructions}"

        try:
            resp = await self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": f"内容记录：\n\n{transcript}"},
                ],
                response_format={"type": "json_object"},
                temperature=0.3,
                max_tokens=4096,
            )
        except Exception as e:
            logger.error("deepseek_call_failed err=%s", e)
            raise DeepSeekError(f"DeepSeek API call failed: {e}")

        raw = resp.choices[0].message.content or "{}"
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as e:
            raise DeepSeekError(f"DeepSeek returned invalid JSON: {e}")

        # 安全保底字段
        data.setdefault("conclusion", "")
        data.setdefault("key_decisions", [])
        data.setdefault("tasks", [])
        data.setdefault("timeline", [])
        data["tokens_used"] = getattr(resp.usage, "total_tokens", None) if resp.usage else None
        return data

    async def classify_scenario(self, transcript: str) -> Optional[str]:
        """三块融合自动识别：把内容判成 lecture / research / interview，只在启发式模糊时调用。"""
        if settings.MOCK_AI or not self.is_available() or self.client is None:
            return None
        snippet = (transcript or "")[:1500]
        if not snippet.strip():
            return None
        try:
            resp = await self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": (
                        "你是一个分类器。判断用户内容属于以下哪一类，只输出一个英文词："
                        "lecture（课堂/讲座/知识学习）、research（论文/文献/科研资料）、"
                        "interview（面试/简历/求职复盘）。只输出这三个词之一，不要解释。"
                    )},
                    {"role": "user", "content": snippet},
                ],
                temperature=0,
                max_tokens=4,
            )
        except Exception as e:
            logger.warning("classify_scenario_failed err=%s", e)
            return None
        out = (resp.choices[0].message.content or "").strip().lower()
        for s in ("interview", "research", "lecture"):
            if s in out:
                return s
        return None

    async def match_resume_jd(self, resume: str, jd: str) -> dict:
        """简历 × JD 匹配卡：返回结构化匹配分析。"""
        if settings.MOCK_AI:
            return {
                "overall_score": 72,
                "verdict": "可竞争",
                "summary": "（演示数据）整体方向匹配，技能与项目经历基本对得上，主要差距在岗位强调的数据指标经验和团队协作规模。",
                "dimensions": [
                    {"name": "技能匹配", "score": 80, "comment": "掌握 JD 要求的主要技术栈", "gap": "缺少 JD 提到的某专项工具经验"},
                    {"name": "经验与年限", "score": 65, "comment": "项目经历相关，但年限略低于要求", "gap": "正式工作年限不足"},
                    {"name": "项目相关性", "score": 78, "comment": "有 2 个高度相关项目可讲", "gap": "缺少规模化落地案例"},
                    {"name": "教育背景", "score": 85, "comment": "专业对口", "gap": ""},
                ],
                "strengths": ["技术栈与岗位高度重合", "有可量化的项目成果", "专业背景对口"],
                "gaps": ["数据指标驱动的经验偏弱", "大团队协作经验有限"],
                "missing_keywords": ["A/B 测试", "指标体系", "跨部门协作"],
                "actions": ["把项目成果改写成带数字的 STAR 叙事", "准备一个数据驱动决策的案例", "复习 JD 中的专项工具并准备说法"],
            }
        if not self.is_available() or self.client is None:
            raise DeepSeekError("DEEPSEEK_API_KEY not configured")
        system = (
            "你是资深招聘官 + 求职教练。基于【简历】和【岗位 JD】做匹配分析，"
            "只依据给出的文本，不要虚构简历经历或岗位要求。严格输出 JSON，字段：\n"
            "overall_score（0-100 整数，总体匹配度）、verdict（仅在 强匹配/可竞争/差距较大 三者中选一）、"
            "summary（一句话总览）、dimensions（数组，覆盖 技能匹配/经验与年限/项目相关性/教育背景/其他硬性要求；每项 {name, score:0-100, comment, gap}）、"
            "strengths（命中的亮点，字符串数组）、gaps（差距与风险，字符串数组）、"
            "missing_keywords（JD 要求但简历未体现的关键词，字符串数组）、"
            "actions（面试前要准备/强调的具体动作，字符串数组）。中文输出。"
        )
        user = f"【简历】\n{(resume or '')[:8000]}\n\n【岗位 JD】\n{(jd or '')[:8000]}"
        try:
            resp = await self.client.chat.completions.create(
                model=self.model,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                response_format={"type": "json_object"},
                temperature=0.2,
                max_tokens=2000,
            )
        except Exception as e:
            logger.error("match_resume_jd_failed err=%s", e)
            raise DeepSeekError(f"DeepSeek API call failed: {e}")
        raw = resp.choices[0].message.content or "{}"
        try:
            return json.loads(raw)
        except json.JSONDecodeError as e:
            raise DeepSeekError(f"DeepSeek returned invalid JSON: {e}")

    async def compare_papers(self, papers: list, dimensions: list) -> dict:
        """文献对比矩阵：多篇文献按固定维度对比 + 共性/分歧/研究空白。"""
        if settings.MOCK_AI:
            cells1 = {d: f"（演示）文献一的{d}" for d in dimensions}
            cells2 = {d: f"（演示）文献二的{d}" for d in dimensions}
            return {
                "papers": [
                    {"title": (papers[0].get("title") or "文献一"), "cells": cells1},
                    {"title": (papers[1].get("title") or "文献二") if len(papers) > 1 else "文献二", "cells": cells2},
                ],
                "commonalities": ["都关注同一研究主题", "方法上都用了实证数据"],
                "differences": ["样本与场景不同", "对核心变量的定义有差异"],
                "gaps": ["缺少跨场景的长期追踪", "可补一个统一口径的对比研究"],
            }
        if not self.is_available() or self.client is None:
            raise DeepSeekError("DEEPSEEK_API_KEY not configured")
        dim_str = "、".join(dimensions)
        system = (
            "你是科研助理。对下面多篇文献做横向对比，只依据给出的文本，"
            "不要编造作者、期刊、DOI、数据或未提及的结论。严格输出 JSON，字段：\n"
            f"papers（数组，顺序与输入一致，每项 {{title, cells}}；cells 是对象，键必须正好是这几个维度：{dim_str}；"
            "每个值为简洁中文，1-2 句，文本没提到就写「未提及」）、"
            "commonalities（共性，字符串数组）、differences（关键分歧，字符串数组）、"
            "gaps（研究空白 / 可写方向，字符串数组）。中文输出。"
        )
        parts = []
        for i, p in enumerate(papers, 1):
            title = (p.get("title") or f"文献{i}").strip()
            parts.append(f"【文献{i}：{title}】\n{(p.get('content') or '')[:4000]}")
        user = "\n\n".join(parts)
        try:
            resp = await self.client.chat.completions.create(
                model=self.model,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                response_format={"type": "json_object"},
                temperature=0.2,
                max_tokens=3000,
            )
        except Exception as e:
            logger.error("compare_papers_failed err=%s", e)
            raise DeepSeekError(f"DeepSeek API call failed: {e}")
        raw = resp.choices[0].message.content or "{}"
        try:
            return json.loads(raw)
        except json.JSONDecodeError as e:
            raise DeepSeekError(f"DeepSeek returned invalid JSON: {e}")

    async def _json_call(self, system: str, user: str, max_tokens: int = 3000) -> dict:
        resp = await self.client.chat.completions.create(
            model=self.model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            response_format={"type": "json_object"},
            temperature=0.2,
            max_tokens=max_tokens,
        )
        raw = resp.choices[0].message.content or "{}"
        try:
            return json.loads(raw)
        except json.JSONDecodeError as e:
            raise DeepSeekError(f"DeepSeek returned invalid JSON: {e}")

    async def generate_quiz(self, content: str, count: int) -> dict:
        """知识点自测（单选）。两遍：先出题，再让模型对照材料自检，只留站得住的题。"""
        if settings.MOCK_AI:
            return {"items": [{
                "question": "（演示）以下哪项最符合材料里的说法？",
                "options": ["选项 A（正确）", "选项 B", "选项 C", "选项 D"],
                "answer": 0, "explanation": "材料中明确支持 A。", "source": "材料相关段落（演示）", "point": "示例知识点",
            }], "generated": 1}
        if not self.is_available() or self.client is None:
            raise DeepSeekError("DEEPSEEK_API_KEY not configured")
        material = (content or "")[:12000]
        gen_system = (
            "你是严谨的出题老师。只依据【材料】出单选题，材料没提到的内容绝对不出、不超纲、不靠常识脑补。\n"
            "严格输出 JSON：{items:[{question, options（正好 4 个、互不相同、其中只有 1 个正确）, "
            "answer（正确项下标 0-3）, explanation（为什么这个答案对）, "
            "source（材料中支持该答案的原文片段或知识点，必须填、不能空）, point（对应知识点）}]}。\n"
            "题型在 概念理解 / 应用 / 辨析 之间混合，尽量覆盖不同知识点；干扰项要像但确实是错的。中文。"
        )
        gen = await self._json_call(gen_system, f"【材料】\n{material}\n\n请出 {count} 道单选题。", max_tokens=3500)
        items = gen.get("items") if isinstance(gen, dict) else None
        if not isinstance(items, list) or not items:
            return {"items": [], "generated": 0}
        generated = len(items)
        # 第二遍：对照材料自检，删掉无依据/答案存疑/选项重复/超纲的题，可纠正 answer。
        chk_system = (
            "你是审题老师。对照【材料】逐题检查候选单选题：\n"
            "1) 正确答案是否真被材料支持；2) 是否只有一个正确选项；3) 4 个选项是否互不相同；"
            "4) 题目是否超出材料范围。\n"
            "只保留经得起检查的题（可纠正 answer 下标使其指向正确项），删掉有问题或材料里没依据的题；"
            "不要新增材料以外的新题。严格输出 JSON：{items:[...保留下来的题，结构同输入...]}。"
        )
        chk_user = f"【材料】\n{material[:8000]}\n\n【候选题目 JSON】\n{json.dumps({'items': items}, ensure_ascii=False)[:9000]}"
        try:
            verified = await self._json_call(chk_system, chk_user, max_tokens=3500)
            vitems = verified.get("items") if isinstance(verified, dict) else None
            if isinstance(vitems, list):
                items = vitems
        except DeepSeekError as e:
            logger.warning("quiz_selfcheck_failed err=%s", e)  # 自检失败就用第一遍结果，后端结构校验仍兜底
        return {"items": items, "generated": generated}


deepseek = DeepSeekProvider()
