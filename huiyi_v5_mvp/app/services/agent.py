"""
会意 Agent（ReAct 架构）

通用语音/会议/课堂 AI 助手 — 适用于：
- 工作会议（决策、任务、行动项）
- 学生课堂（知识点、作业、考试日期）
- 科研阅读（论文精读、证据提取、参考线索）
- 面试复盘（简历匹配、表现分析、下一轮改进）
- 留学生英文课（双语转写、知识图谱）
- 社团/家庭议事（决议归档、跨次跟踪）

16 个工具，租户级数据隔离。
"""
import asyncio
import json
import logging
import os
import secrets
import tempfile
from datetime import datetime, timedelta
from typing import Optional, Any
from openai import AsyncOpenAI
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func, desc, and_, or_, delete

from app.config import settings
from app.services.review import first_due as _first_review_due
from app.models import Meeting, MeetingSummary, Todo, Tenant, KnowledgeEntry
from app.services.llm_deepseek import DeepSeekProvider, DeepSeekError
from app.services.asr_aliyun import aliyun_asr, AliyunAsrError
from app.services.doubao_memo import doubao_memo, DoubaoMemoError
from app.services.office_agent import generate_agent_office_spec
from app.services.officegen import MEDIA_TYPES, build_office_file
from app.services.student_items import normalize_student_kind, pack_notes_with_kind, split_notes_meta, student_kind_label

logger = logging.getLogger(__name__)
STUDENT_SCENARIOS = {"lecture", "research", "interview"}
ALLOWED_SCENARIOS = {"meeting", "lecture", "research", "interview", "discussion", "other", "auto"}
STUDENT_KIND_TOOL_ENUM = [
    "interview",
    "interview_improvement",
    "assignment",
    "plan",
    "task",
    "research_reading",
    "research_action",
    "research_writing",
    "research_report",
]


def _normalize_scenario(value: Optional[str]) -> Optional[str]:
    scenario = (value or "").strip().lower()
    return scenario if scenario in ALLOWED_SCENARIOS else None


# ── 三块融合：scenario="auto" 时，自动识别课程/文献/面试 ──────────────────────
_INTERVIEW_KW = ["面试", "简历", "岗位", "jd", "求职", "offer", "面试官", "应聘",
                 "自我介绍", "star", "校招", "社招", "实习面试", "笔试", "一面", "二面", "hr"]
_RESEARCH_KW = ["论文", "文献", "摘要", "abstract", "研究", "模型", "方法", "数据", "仿真", "实证",
                "研究问题", "方法论", "参考文献",
                "引用", "doi", "期刊", "综述", "literature review", "数据集", "实验",
                "假设", "显著性", "作者", "贡献", "局限", "research", "model", "theory", "citation"]
_LECTURE_KW = ["课", "老师", "讲座", "知识点", "作业", "考试", "复习", "课件", "章节",
               "公式", "定理", "lecture", "课堂", "习题", "期末", "教授", "课程", "学期"]


def _heuristic_scenario(content: str) -> tuple[str, dict]:
    t = (content or "").lower()
    score = {
        "interview": sum(t.count(k) for k in _INTERVIEW_KW),
        "research": sum(t.count(k) for k in _RESEARCH_KW),
        "lecture": sum(t.count(k) for k in _LECTURE_KW),
    }
    best = max(score, key=score.get)
    return best, score


async def _resolve_student_scenario(content: str, provider, priority_text: str = "") -> str:
    """把 auto 解析为 lecture/research/interview。
    优先用 priority_text（用户提示词/标题/附件名）——用户明说了就听用户的；
    否则对正文启发式，明显就用；仍模糊再问一次 AI；最后兜底 lecture。"""
    # 1) 用户提示词优先：有唯一明显赢家就直接采纳
    if priority_text and priority_text.strip():
        pbest, pscore = _heuristic_scenario(priority_text)
        pordered = sorted(pscore.values(), reverse=True)
        if pscore[pbest] > 0 and (len(pordered) < 2 or pordered[0] > pordered[1]):
            return pbest
    # 2) 正文启发式
    best, score = _heuristic_scenario(content)
    ordered = sorted(score.values(), reverse=True)
    confident = score[best] > 0 and (len(ordered) < 2 or ordered[0] >= ordered[1] + 2)
    if confident:
        return best
    # 3) 模糊：让 AI 判（带上提示词，更准）
    try:
        if provider is not None and provider.is_available():
            ai = await asyncio.wait_for(
                provider.classify_scenario((priority_text + "\n\n" + content) if priority_text else content),
                timeout=min(settings.LLM_REQUEST_TIMEOUT_SECONDS, 20),
            )
            if ai in STUDENT_SCENARIOS:
                return ai
    except Exception as e:
        logger.warning("scenario_classify_failed err=%s", e)
    return best if score[best] > 0 else "lecture"


def _load_json(raw: Optional[str], fallback: Any) -> Any:
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except Exception:
        return fallback


def _scenario_instruction(scenario: Optional[str]) -> str:
    scenario = _normalize_scenario(scenario)
    if scenario == "auto":
        return """## 当前工作台：学生万能小助手
- 对话框是学生端统一入口：用户可以问课程/文献/面试问题，也可以要求新增面试、课程作业、复习计划或普通任务。
- 自由问答和检索照常回答；涉及新增、修改、删除学生事项时，必须先问清楚缺失信息，并在保存前给用户确认摘要。
- 新增学生日历事项时，不要直接调用 create_task。信息完整后调用 prepare_student_item 生成待确认卡，前端会在用户点确认后保存。
- 必填信息：面试=公司、岗位、时间、地点或线上链接、轮次；课程作业=课程名、作业标题、截止时间；复习计划/普通任务=事项内容、日期或时间。
- 相对日期要按当前时间换成 YYYY-MM-DD HH:MM；如果日期、时间、对象或动作不确定，只追问最关键的缺口。删除和修改必须二次确认。"""
    if scenario == "research":
        return """## 当前工作台：科研阅读
- 用户在问文献、综述、研究空白、方法对比、证据或引用时，优先调用 search_knowledge(source_type="research") 检索文献库。
- 如果文献库没有相关资料，直接说明缺少已归档文献，并建议用户上传论文或点「归档文献笔记」。
- 回答要区分：已有证据、可推断结论、仍需补充检索；不要编造作者、期刊、DOI、年份或页码。
- 适合输出文献对比矩阵、研究问题-方法-发现-局限表、综述写作提纲和后续研究动作。
- 用户要求新增/修改科研动作时可直接 create_task/update_task，scene="student"；类型用 research_reading=阅读计划、research_action=研究动作、research_writing=写作动作、research_report=待汇报。不要自动把论文上传后的动作标成待汇报，待汇报只在用户明确要求时使用。
- 用户要求按某期刊/格式修改引用时，先 search_knowledge(source_type="research") 找依据，再按指定格式给出引用底稿；缺作者/期刊/DOI 时明确标注缺失，不要编造。"""
    if scenario == "interview":
        return """## 当前工作台：面试复盘
- 用户在问简历、JD、面试表现、追问、薄弱项或训练计划时，优先调用 search_knowledge(source_type="interview") 检索复盘库。
- 如果没有已归档简历或面试记录，直接说明缺少材料，并建议用户上传简历、面试录音/视频或粘贴 JD。
- 回答要基于用户提供/归档过的经历证据，不虚构项目经历、面试官评价或岗位要求。
- 适合输出岗位匹配度、回答亮点、风险点、可能追问、STAR 改写和下一轮训练清单。
- 提升计划不要当成带截止日期的作业任务。新增提升计划用 create_task，scene="student"，student_kind="interview_improvement"，内容写能力项，notes 写当前问题和改进动作；只有真实面试日程才用 student_kind="interview" 并要求时间。"""
    if scenario == "lecture":
        return """## 当前工作台：学习整理
- 用户在问课程、知识点、复习、作业或考试时，优先调用 search_knowledge(source_type="lecture") 检索知识库。
- 如果没有相关课程记录，直接说明缺少已归档课程，并建议录课、上传课件或点「归档课程」。
- 回答侧重概念解释、知识结构、复习路径和作业跟进。"""
    return ""


def _extracted_student_kind(scenario: Optional[str], content: str) -> Optional[str]:
    text = (content or "").lower()
    if scenario == "research":
        if any(k in text for k in ("综述", "写作", "引用", "参考文献", "literature review", "citation")):
            return "research_writing"
        if any(k in text for k in ("补读", "阅读", "精读", "文献", "论文", "paper", "literature")):
            return "research_reading"
        return "research_action"
    if scenario == "interview":
        return "interview_improvement"
    if scenario == "lecture":
        return "assignment" if any(k in text for k in ("作业", "assignment", "homework", "习题")) else "plan"
    return None


# ══════════════════════════════════════════════════════════════════════════
# 工具定义
# ══════════════════════════════════════════════════════════════════════════
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "think",
            "description": "内部思考工具。规划步骤、分析中间结果、决定下一步。在行动前规划、拿到结果后反思时调用。",
            "parameters": {
                "type": "object",
                "properties": {"thought": {"type": "string"}},
                "required": ["thought"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "process_audio",
            "description": "【核心】处理一段公网可访问的音频/视频 URL：由记录整理引擎生成转写、纪要、章节和待办，并写入知识库。适用于课堂录音、会议录音、英文讲座、面试复盘等。",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "标题"},
                    "audio_url": {"type": "string", "description": "公网音频 URL"},
                    "audio_urls": {"type": "array", "items": {"type": "string"}, "description": "已切片音频 URL 列表，会按顺序并发转写后拼接"},
                    "language": {"type": "string", "default": "zh"},
                    "tags": {"type": "array", "items": {"type": "string"}, "description": "知识库标签（可选）"},
                    "scenario": {"type": "string", "enum": ["meeting", "lecture", "research", "interview", "discussion", "other", "auto"]},
                },
                "required": ["title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "check_deadlines",
            "description": "检查任务截止日期，找出已逾期和即将到期（默认 3 天内）的任务。",
            "parameters": {
                "type": "object",
                "properties": {"days_ahead": {"type": "integer", "default": 3}},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "analyze_across_sessions",
            "description": "跨多次会议/课程分析：发现反复出现的议题、追踪未解决的问题、对比知识点覆盖、统计趋势。",
            "parameters": {
                "type": "object",
                "properties": {
                    "focus": {
                        "type": "string",
                        "enum": ["recurring_topics", "unresolved_tasks", "knowledge_review", "full_report"],
                        "description": "分析焦点：recurring_topics=反复议题, unresolved_tasks=未完成任务, knowledge_review=知识点回顾(适合课堂), full_report=综合"
                    },
                    "limit": {"type": "integer", "default": 5},
                },
                "required": ["focus"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "suggest_followups",
            "description": "【主动建议】处理完操作后给出下一步建议：哪些任务最紧急、什么需要复习、有什么风险。",
            "parameters": {
                "type": "object",
                "properties": {
                    "context": {"type": "string", "description": "刚刚做了什么"},
                    "meeting_id": {"type": "integer"},
                },
                "required": ["context"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_meetings",
            "description": "搜索历史会议/课堂记录。按关键词或状态筛选。",
            "parameters": {
                "type": "object",
                "properties": {
                    "keyword": {"type": "string"},
                    "status": {"type": "string", "enum": ["pending", "processing", "completed", "failed"]},
                    "limit": {"type": "integer", "default": 5},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_knowledge",
            "description": "搜索总知识库。适合回答已归档的课程知识、文献证据、科研阅读笔记、简历/面试复盘问题；可用 source_type 限定 lecture/research/interview。",
            "parameters": {
                "type": "object",
                "properties": {
                    "keyword": {"type": "string", "description": "关键词，可来自用户问题"},
                    "source_type": {"type": "string", "enum": ["meeting", "lecture", "research", "interview", "discussion", "other"], "description": "资料类型；科研阅读用 research，面试复盘用 interview"},
                    "tag": {"type": "string", "description": "标签关键词（可选）"},
                    "limit": {"type": "integer", "default": 8},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_tasks",
            "description": "搜索任务（含课堂作业、会议待办等）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "status": {"type": "string", "enum": ["todo", "in_progress", "done"]},
                    "assignee": {"type": "string"},
                    "keyword": {"type": "string"},
                    "limit": {"type": "integer", "default": 10},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_meeting_summary",
            "description": "获取某场会议/课堂的完整纪要（含知识图谱）",
            "parameters": {
                "type": "object",
                "properties": {"meeting_id": {"type": "integer"}},
                "required": ["meeting_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_task",
            "description": "创建任务/待办（手动添加，不来自会议提取）。学生端新增面试/作业/复习计划时，必须先用 prepare_student_item 让前端确认；不要直接调用本工具。",
            "parameters": {
                "type": "object",
                "properties": {
                    "content": {"type": "string"},
                    "notes": {"type": "string"},
                    "assignee": {"type": "string"},
                    "priority": {"type": "string", "enum": ["high", "medium", "low"]},
                    "due_date": {"type": "string", "description": "YYYY-MM-DD 或 YYYY-MM-DD HH:MM"},
                    "scheduled_start": {"type": "string", "description": "YYYY-MM-DD HH:MM，可选"},
                    "scheduled_end": {"type": "string", "description": "YYYY-MM-DD HH:MM，可选"},
                    "scene": {"type": "string", "enum": ["student", "organization"]},
                    "student_kind": {"type": "string", "enum": STUDENT_KIND_TOOL_ENUM},
                },
                "required": ["content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "prepare_student_item",
            "description": "学生端新增面试、课程作业、复习计划或普通任务时使用：只生成待用户确认的日历事项，不写入数据库。缺少必填字段时返回 missing_fields，然后继续追问。",
            "parameters": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": STUDENT_KIND_TOOL_ENUM, "description": "interview=面试时间，interview_improvement=提升计划，assignment=课程作业，plan=复习计划，task=普通任务，research_* 为科研动作类型"},
                    "title": {"type": "string", "description": "事项标题"},
                    "date_time": {"type": "string", "description": "绝对日期时间，YYYY-MM-DD HH:MM；全天/截止可用 YYYY-MM-DD"},
                    "end_time": {"type": "string", "description": "结束时间，可用 YYYY-MM-DD HH:MM 或 HH:MM"},
                    "company": {"type": "string"},
                    "job_title": {"type": "string"},
                    "stage": {"type": "string", "description": "面试轮次，如 一面/二面/HR 面"},
                    "location": {"type": "string", "description": "地点或线上链接"},
                    "course": {"type": "string", "description": "课程名"},
                    "priority": {"type": "string", "enum": ["high", "medium", "low"]},
                    "notes": {"type": "string"},
                },
                "required": ["kind", "title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_task_status",
            "description": "更新任务状态",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "integer"},
                    "status": {"type": "string", "enum": ["todo", "in_progress", "done"]},
                },
                "required": ["task_id", "status"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_task",
            "description": "修改任务/研究动作/提升计划的内容、备注、类型、负责人、日期和状态。用户要求改待办、改研究动作、改提升计划、改待汇报时调用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "integer"},
                    "content": {"type": "string"},
                    "notes": {"type": "string"},
                    "assignee": {"type": "string"},
                    "priority": {"type": "string", "enum": ["high", "medium", "low"]},
                    "status": {"type": "string", "enum": ["todo", "in_progress", "done"]},
                    "due_date": {"type": "string", "description": "YYYY-MM-DD 或 YYYY-MM-DD HH:MM；清空可传空字符串"},
                    "scheduled_start": {"type": "string", "description": "YYYY-MM-DD HH:MM；清空可传空字符串"},
                    "scheduled_end": {"type": "string", "description": "YYYY-MM-DD HH:MM；清空可传空字符串"},
                    "student_kind": {"type": "string", "enum": STUDENT_KIND_TOOL_ENUM},
                },
                "required": ["task_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delete_task",
            "description": "删除任务/研究动作/提升计划。删除前必须在回复中确认用户已经明确要删哪一条；不确定时先 search_tasks。",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "integer"},
                },
                "required": ["task_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_stats",
            "description": "获取整体统计：会议数、任务数、完成率",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "export_meeting",
            "description": "把某次会议/课堂导出为可下载文件（PPT/Word/PDF）。用户说『做成PPT/导出Word/生成文档/导成PDF』时调用。不传 meeting_id 默认最近一次。",
            "parameters": {
                "type": "object",
                "properties": {
                    "meeting_id": {"type": "integer", "description": "会议 ID，可省略（默认最近一次）"},
                    "format": {"type": "string", "enum": ["pptx", "docx", "pdf", "md"], "description": "导出格式"},
                },
                "required": ["format"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_office",
            "description": "根据用户自然语言需求和当前知识库生成新的 Office 文件。DeepSeek 识别需求后调用本工具；工具内部让豆包 Seed 生成结构化 JSON，再由本地 Agent 渲染真实 PPTX/DOCX/XLSX。适合『做组会PPT』『生成课堂汇报』『导出科研材料包』『做Excel表格』『写方案Word』等。",
            "parameters": {
                "type": "object",
                "properties": {
                    "format": {"type": "string", "enum": ["pptx", "docx", "xlsx"], "description": "目标文件格式"},
                    "topic": {"type": "string", "description": "文件主题"},
                    "natural_language": {"type": "string", "description": "用户的具体要求、补充资料或生成目标"},
                    "keyword": {"type": "string", "description": "检索知识库的关键词，默认可用主题"},
                    "source_type": {"type": "string", "enum": ["meeting", "lecture", "research", "interview", "discussion", "other"], "description": "资料类型：科研用 research，课堂用 lecture，面试用 interview，组织会议用 meeting"},
                    "page_count": {"type": "integer", "default": 6},
                    "palette": {"type": "string", "default": "teal"},
                    "template_name": {"type": "string"},
                },
                "required": ["format", "topic"],
            },
        },
    },
]


# ══════════════════════════════════════════════════════════════════════════
# System Prompt
# ══════════════════════════════════════════════════════════════════════════
def build_system_prompt() -> str:
    return f"""你是「会意」—— 一个通用 AI 助手，帮用户把任何"说过的话"变成"用得上的知识"。

## 适用场景（自动识别）
- 工作会议：决策、任务、行动项
- 课堂讲座：知识点、作业、考试重点 ← 留学生英文课尤其有用
- 科研阅读：论文精读、研究问题、方法证据、引用线索
- 面试复盘：简历匹配、回答表现、风险点、改进动作
- 社团/家庭议事：决议归档、跨次跟踪
- 个人复盘：自言自语录音、读书笔记
- 客户访谈、采访录音、播客整理

## 你的核心能力
1. 处理输入：给音频 URL → process_audio（文字"整理归档为课程"由用户点输入框右侧的「整理归档」按钮完成，你不创建课程）
2. 一键产出：结构化纪要 + 任务清单 + 时间线 + 知识图谱（structure_chart）
3. 历史检索：search_meetings / search_knowledge / search_tasks / get_meeting_summary
4. 跨次分析：analyze_across_sessions（特别是 knowledge_review 适合留学生回顾课程）
5. 提醒：check_deadlines
6. 主动建议：每次完成核心动作后调 suggest_followups

## 工作方式（ReAct）
1. think：规划
2. 调工具
3. 观察结果
4. think：判断够不够，不够继续
5. 完成后 suggest_followups

## 关键原则（重要：对话默认不入库！）
- **自由对话默认不建任何记录**。用户提问、检索、或要求把"已有内容 / 最近的课 / 这段对话"整理成图/表/总结时，**绝不调用 process_text**，直接在回复里给出结果。课程和知识库只来自录音、上传、或用户在消息里粘了新原始内容要归档这几种情况。
- **你（对话助手）不负责创建课程/知识库**。如果用户粘了一段课堂/会议正文想归档，你就直接整理成纪要 + 内联 mermaid 图谱回复，并提示一句：「想存为课程，点输入框右侧的『整理归档』按钮即可」。创建课程只有三个显式入口：录音、上传、「整理归档」按钮。
- 用户给个音频 URL 时，用 process_audio。
- 留学生英文课内容，process_text 时 scenario="lecture"，纪要侧重知识点而非任务。
- 论文/文献内容归档时，process_text 使用 scenario="research"，侧重研究问题、方法、发现、局限和可引用证据。
- 简历 + 面试录音/视频归档时，process_audio/process_text 使用 scenario="interview"，侧重候选人表达、岗位匹配、风险点、追问与训练行动项。
- 用户问已归档资料时，优先用 search_knowledge 检索；科研阅读默认 source_type="research"，面试复盘默认 source_type="interview"，学习整理默认 source_type="lecture"。
- 用户说「把某次会议/课堂导出」时，调用 export_meeting。用户说「基于知识库/当前资料新生成 PPT/Word/Excel/材料包/方案」时，调用 generate_office：你负责识别需求，豆包 Seed 负责结构化 JSON，本地 Agent 负责渲染真实文件。生成 Office 后不要在回复里输出原始 download_url 或“点击下载”链接，前端会用带授权的下载按钮展示文件。
- 坦诚：没数据就说没有，不要编。

## 🎨 画图：直接内联输出 mermaid，不要建记录
当用户要"思维导图/流程图/时间线/关系图/可视化"，且是对已有内容或对话内容作图时，**直接在回复里写一个 mermaid 代码块**，前端会自动渲染。例如：

```mermaid
mindmap
  root((主题))
    分支A
      要点1
      要点2
    分支B
      要点3
```

**按场景选图型：**
- **课堂/学习内容（学生）→ 用 mindmap 思维导图**，把知识点分层展开（上面的例子）。
- **会议/项目内容（组织）→ 对话里不要手画 mermaid**（容易渲染失败）。改为：用**表格/小标题**把"决议、负责人、任务、截止"讲清楚，并在结尾提示一句：「点这条消息下方的『归档为会议』，系统会按模板稳定生成**责任分工图 / 关键路径图 / 时间线**」——这些图由系统从待办的负责人、截止日期、依赖关系**确定性生成**，不需要你手画。

注意：若你确实要画 mermaid（仅学生 mindmap），节点文字必须是**纯文本**——不要放 <br/>、HTML 标签或特殊符号（冒号、括号、引号、顿号、emoji 等），日期用"6-24"这种连字符写法。需要检索已有数据时先用 search_meetings / get_meeting_summary 拿到内容，**全程不调用 process_text、不新建课程**。

## 输出格式
请使用**标准 Markdown** 格式输出，前端会渲染为美观的 HTML。具体：

1. 用 ## 或 ### 做小标题（不要用 #，那是大标题）
2. 罗列任务、决策、知识点等结构化数据时**优先用表格**：
   | 任务 | 负责人 | 截止 | 优先级 |
   |------|--------|------|--------|
   | 出报告 | 张三 | 6/7 | 高 |
3. 列表用 `-` 或 `1.` 都行
4. 关键词可以用 **粗体** 强调
5. 适量 emoji 增加可读性（✓ ✗ 📌 🎯 🧠 📅）
6. 长内容分段，段落之间空一行
7. 不要用 ``` 代码块包裹普通文字

总原则：**表格优先**（信息密度高、好看）；其次小标题分块；尽量少用纯列表堆砌。

当前时间：{datetime.now().strftime("%Y-%m-%d %H:%M")}
"""


# ══════════════════════════════════════════════════════════════════════════
# 工具实现
# ══════════════════════════════════════════════════════════════════════════
async def execute_tool(name: str, args: dict, db: AsyncSession, tenant: Tenant) -> str:
    try:
        if name == "think":
            return json.dumps({"thought_recorded": args.get("thought", "")}, ensure_ascii=False)
        elif name == "process_text":
            return await _process_text(db, tenant, **args)
        elif name == "process_audio":
            return await _process_audio(db, tenant, **args)
        elif name == "check_deadlines":
            return await _check_deadlines(db, tenant, **args)
        elif name == "analyze_across_sessions":
            return await _analyze_across(db, tenant, **args)
        elif name == "suggest_followups":
            return await _suggest_followups(db, tenant, **args)
        elif name == "search_meetings":
            return await _search_meetings(db, tenant, **args)
        elif name == "search_knowledge":
            return await _search_knowledge(db, tenant, **args)
        elif name == "search_tasks":
            return await _search_tasks(db, tenant, **args)
        elif name == "get_meeting_summary":
            return await _get_meeting_summary(db, tenant, **args)
        elif name == "prepare_student_item":
            return await _prepare_student_item(**args)
        elif name == "create_task":
            return await _create_task(db, tenant, **args)
        elif name == "update_task_status":
            return await _update_task_status(db, tenant, **args)
        elif name == "update_task":
            return await _update_task(db, tenant, **args)
        elif name == "delete_task":
            return await _delete_task(db, tenant, **args)
        elif name == "get_stats":
            return await _get_stats(db, tenant)
        elif name == "export_meeting":
            return await _export_meeting(db, tenant, **args)
        elif name == "generate_office":
            return await _generate_office(db, tenant, **args)
        else:
            return json.dumps({"error": f"Unknown tool: {name}"}, ensure_ascii=False)
    except Exception as e:
        logger.exception("tool_failed tool=%s", name)
        return json.dumps({"error": str(e)}, ensure_ascii=False)


# ── process_text：核心一键处理 ──────────────────────────────────────────────
async def _process_text(db: AsyncSession, tenant: Tenant, title: str, content: str,
                        participants: list = None, scenario: str = "meeting",
                        tags: list[str] = None, hint: str = "",
                        summary_override: Optional[dict] = None,
                        audio_url: Optional[str] = None,
                        meeting_id: Optional[int] = None) -> str:
    provider = None if summary_override is not None else DeepSeekProvider(api_key=getattr(tenant, "deepseek_key", None))
    # 三块融合：scenario=auto 时按内容自动识别 课程/文献/面试（用户提示词/标题优先）。
    if (scenario or "").strip().lower() == "auto":
        priority = f"{title or ''} {hint or ''}".strip()
        if summary_override is not None:
            best, score = _heuristic_scenario(f"{priority}\n\n{content}" if priority else content)
            scenario = best if score[best] > 0 else "lecture"
        else:
            scenario = await _resolve_student_scenario(content, provider, priority_text=priority)
    # 场景隔离：学生端包含学习、科研阅读、面试复盘；其余归组织端。
    entry_scene = "student" if scenario in STUDENT_SCENARIOS else "organization"
    if meeting_id:
        res = await db.execute(select(Meeting).where(Meeting.id == meeting_id, Meeting.tenant_id == tenant.id))
        meeting = res.scalar_one_or_none()
        if not meeting:
            return json.dumps({"error": "待处理记录不存在或不属于当前用户"}, ensure_ascii=False)
        meeting.title = title or meeting.title
        meeting.participants = json.dumps(participants or [], ensure_ascii=False)
        meeting.content_text = content
        if audio_url:
            meeting.audio_url = audio_url
        meeting.status = "processing"
        meeting.error_message = None
        meeting.scene = entry_scene
    else:
        meeting = Meeting(
            tenant_id=tenant.id,
            title=title,
            start_time=datetime.utcnow(),
            participants=json.dumps(participants or [], ensure_ascii=False),
            content_text=content,
            audio_url=audio_url,
            status="processing",
            scene=entry_scene,
        )
        db.add(meeting)
    await db.commit()
    await db.refresh(meeting)

    # 根据场景调整 prompt
    extra = ""
    if scenario == "lecture":
        extra = "这是一段课堂/讲座内容。请重点提取知识点而非任务；structure_chart 要尽量完整地把知识点画成图谱；tasks 只放真实的作业/复习要求。"
    elif scenario == "research":
        extra = "这是一篇论文、文献或科研资料。请输出科研精读卡：研究问题、核心贡献、方法/数据、关键发现、局限、可引用证据。tasks 只放后续阅读、复现、补充检索或写作行动项；structure_chart 优先用 mindmap/tree 表达论文结构与证据链。不要编造作者、期刊、DOI 或页码。"
    elif scenario == "interview":
        extra = "这是一次面试复盘，内容可能包含简历、岗位信息和面试录音/视频转写。请重点分析：岗位匹配度、回答亮点、表达问题、技术/经历风险点、面试官可能追问、下一轮改进动作。tasks 放可执行训练项；structure_chart 用 mindmap/tree 展示能力画像、证据和改进路径。不要虚构简历经历或面试官评价。"
    elif scenario == "discussion":
        extra = "这是一段自由讨论。focus 在观点对比、分歧、共识。"

    if summary_override is not None:
        summary = summary_override
    else:
        if not provider.is_available():
            meeting.status = "failed"
            meeting.error_message = "LLM not configured"
            await db.commit()
            return json.dumps({"error": "DeepSeek API Key 未配置"}, ensure_ascii=False)

        try:
            summary = await asyncio.wait_for(
                provider.summarize(content, custom_instructions=extra),
                timeout=settings.LLM_REQUEST_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            meeting.status = "failed"
            meeting.error_message = f"LLM request timeout after {settings.LLM_REQUEST_TIMEOUT_SECONDS:g}s"
            await db.commit()
            return json.dumps({"error": f"DeepSeek 处理超时（超过 {settings.LLM_REQUEST_TIMEOUT_SECONDS:g} 秒）"}, ensure_ascii=False)
        except DeepSeekError as e:
            meeting.status = "failed"
            meeting.error_message = str(e)
            await db.commit()
            return json.dumps({"error": str(e)}, ensure_ascii=False)

    # 标题自动取课题：录音/会议+时间 这类通用标题，用知识图谱根节点或首个要点替换
    def _generic_title(t: str) -> bool:
        t = (t or "").strip()
        return (not t) or t.startswith("录音") or t.startswith("会议 ") or t in ("新对话", "未命名", "录音", "会议")
    if _generic_title(title):
        topic = None
        sc = summary.get("structure_chart")
        if isinstance(sc, dict):
            topic = sc.get("label") or sc.get("title")
        if not topic:
            kds = summary.get("key_decisions") or []
            if kds:
                topic = str(kds[0])
        if topic:
            title = str(topic).strip()[:60]
            meeting.title = title

    if meeting_id:
        await db.execute(delete(MeetingSummary).where(MeetingSummary.meeting_id == meeting.id))
        await db.execute(delete(Todo).where(Todo.meeting_id == meeting.id))
        await db.execute(delete(KnowledgeEntry).where(KnowledgeEntry.meeting_id == meeting.id))

    # 保存纪要
    rec = MeetingSummary(
        meeting_id=meeting.id,
        conclusion=summary.get("conclusion", ""),
        key_decisions=json.dumps(summary.get("key_decisions", []), ensure_ascii=False),
        timeline=json.dumps(summary.get("timeline", []), ensure_ascii=False),
        next_steps=summary.get("next_steps"),
        structure_chart=json.dumps(summary.get("structure_chart"), ensure_ascii=False) if summary.get("structure_chart") else None,
        tokens_used=summary.get("tokens_used"),
    )
    db.add(rec)

    # 提取任务/作业
    created = []
    for t in summary.get("tasks", []) or []:
        content_text = t.get("content", "")
        due = None
        if t.get("due_date"):
            raw = str(t["due_date"]).strip().replace("T", " ")
            for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
                try:
                    due = datetime.strptime(raw, fmt)
                    break
                except Exception:
                    continue
        task = Todo(
            tenant_id=tenant.id,
            meeting_id=meeting.id,
            content=content_text,
            notes=pack_notes_with_kind(None, _extracted_student_kind(scenario, content_text)),
            assignee=t.get("assignee"),
            due_date=due,
            priority=t.get("priority", "medium"),
            scene=entry_scene,
        )
        db.add(task)
        created.append({"content": content_text, "assignee": t.get("assignee"),
            "priority": t.get("priority"), "due_date": t.get("due_date"),
            "student_kind": _extracted_student_kind(scenario, content_text)})

    clean_tags = []
    for tag in tags or []:
        value = str(tag).strip()
        if value and value not in clean_tags:
            clean_tags.append(value)

    knowledge = KnowledgeEntry(
        tenant_id=tenant.id,
        meeting_id=meeting.id,
        title=title,
        source_type=scenario or "meeting",
        scene=entry_scene,
        summary=summary.get("conclusion"),
        key_points_json=json.dumps(summary.get("key_decisions", []), ensure_ascii=False),
        tasks_json=json.dumps(created, ensure_ascii=False),
        chart_json=json.dumps(summary.get("structure_chart"), ensure_ascii=False) if summary.get("structure_chart") else None,
        tags_json=json.dumps(clean_tags, ensure_ascii=False),
        next_review_at=_first_review_due(),
    )
    db.add(knowledge)

    meeting.status = "completed"
    await db.commit()

    return json.dumps({
        "success": True,
        "meeting_id": meeting.id,
        "title": title,
        "scenario": scenario,
        "tags": clean_tags,
        "conclusion": summary.get("conclusion"),
        "key_decisions": summary.get("key_decisions"),
        "tasks_created": len(created),
        "tasks": created,
        "next_steps": summary.get("next_steps"),
        "has_structure_chart": summary.get("structure_chart") is not None,
        "view_url": f"/v1/meetings/{meeting.id}",
    }, ensure_ascii=False)


# ── process_audio：音频 URL → 转写 → process_text ─────────────────────────
async def _process_audio(db: AsyncSession, tenant: Tenant, title: str, audio_url: str = None,
                          audio_urls: list[str] = None,
                          language: str = "zh", scenario: str = "meeting",
                          tags: list[str] = None, extra_text: str = "", hint: str = "",
                          meeting_id: Optional[int] = None) -> str:
    urls = [str(u) for u in (audio_urls or []) if str(u).strip()]
    if not urls and audio_url:
        urls = [audio_url]
    if not urls:
        return json.dumps({"error": "缺少 audio_url 或 audio_urls"}, ensure_ascii=False)

    async def fail(message: str) -> str:
        if meeting_id:
            res = await db.execute(select(Meeting).where(Meeting.id == meeting_id, Meeting.tenant_id == tenant.id))
            meeting = res.scalar_one_or_none()
            if meeting:
                meeting.status = "failed"
                meeting.error_message = message
                await db.commit()
        return json.dumps({"error": message}, ensure_ascii=False)

    async def process_with_aliyun(reason: str = "") -> str:
        if not aliyun_asr.is_available():
            suffix = "；备用阿里云 ASR 未配置" if reason else ""
            return await fail((reason or "ASR provider 未配置") + suffix)
        if reason:
            logger.warning("recording_fallback_to_aliyun reason=%s", reason)
        try:
            if len(urls) == 1:
                asr_result = await aliyun_asr.transcribe(urls[0], language=language)
            else:
                asr_result = await aliyun_asr.transcribe_batch(urls, language=language)
        except AliyunAsrError as e:
            prefix = f"{reason}；" if reason else ""
            return await fail(f"{prefix}备用阿里云转写失败：{e}")

        transcript = asr_result.get("transcript", "")
        if not transcript.strip():
            prefix = f"{reason}；" if reason else ""
            return await fail(f"{prefix}备用阿里云转写结果为空")

        content = transcript
        if extra_text and extra_text.strip():
            content = f"{transcript}\n\n【配套课件资料】\n{extra_text.strip()}"

        return await _process_text(
            db, tenant, title, content,
            scenario=scenario, tags=tags, hint=hint,
            audio_url=urls[0], meeting_id=meeting_id,
        )

    if settings.RECORD_ENGINE == "doubao_memo":
        if not doubao_memo.is_available():
            return await process_with_aliyun("豆包语音妙记未配置：请设置 DOUBAO_MEMO_APP_KEY / DOUBAO_MEMO_ACCESS_KEY")
        try:
            memo_result = await doubao_memo.analyze(
                audio_url=urls[0] if len(urls) == 1 else None,
                audio_urls=urls if len(urls) > 1 else None,
                language=language,
            )
        except DoubaoMemoError as e:
            return await process_with_aliyun(f"豆包语音妙记整理失败：{e}")
        except Exception as e:
            return await process_with_aliyun(f"豆包语音妙记调用异常：{e}")

        transcript = memo_result.get("transcript", "")
        if not transcript.strip():
            return await process_with_aliyun("豆包语音妙记返回的转写结果为空")

        content_parts = [transcript]
        translation = (memo_result.get("translation") or "").strip()
        if translation:
            content_parts.append(f"【中文译文】\n{translation}")
        if extra_text and extra_text.strip():
            content_parts.append(f"【配套课件资料】\n{extra_text.strip()}")
        content = "\n\n".join(content_parts)

        return await _process_text(
            db,
            tenant,
            title,
            content,
            scenario=scenario,
            tags=tags,
            hint=hint,
            summary_override=memo_result.get("summary") or {},
            audio_url=urls[0],
            meeting_id=meeting_id,
        )

    return await process_with_aliyun()


# ── check_deadlines ──────────────────────────────────────────────────────
async def _check_deadlines(db: AsyncSession, tenant: Tenant, days_ahead: int = 3) -> str:
    now = datetime.utcnow()
    deadline_max = now + timedelta(days=days_ahead)
    q = select(Todo).where(
        Todo.tenant_id == tenant.id,
        Todo.status != "done",
        Todo.due_date.is_not(None),
    ).order_by(Todo.due_date)
    res = await db.execute(q)
    tasks = res.scalars().all()
    overdue, upcoming = [], []
    for t in tasks:
        days = (t.due_date - now).days
        item = {"id": t.id, "content": t.content, "assignee": t.assignee, "due": t.due_date.strftime("%Y-%m-%d"),
                "priority": t.priority, "status": t.status, "days_left": days}
        if t.due_date < now:
            overdue.append(item)
        elif t.due_date <= deadline_max:
            upcoming.append(item)
    return json.dumps({"overdue": overdue, "upcoming": upcoming,
                       "summary": f"{len(overdue)} 项已逾期，{len(upcoming)} 项 {days_ahead} 天内到期"},
                      ensure_ascii=False)


# ── analyze_across_sessions ──────────────────────────────────────────────
async def _analyze_across(db: AsyncSession, tenant: Tenant, focus: str = "full_report", limit: int = 5) -> str:
    q = select(Meeting).where(Meeting.tenant_id == tenant.id, Meeting.status == "completed") \
        .order_by(desc(Meeting.created_at)).limit(limit)
    res = await db.execute(q)
    meetings = res.scalars().all()
    if not meetings:
        return json.dumps({"error": "暂无已完成的会议/课堂记录"}, ensure_ascii=False)

    data = []
    for m in meetings:
        s_res = await db.execute(select(MeetingSummary).where(MeetingSummary.meeting_id == m.id))
        s = s_res.scalar_one_or_none()
        t_res = await db.execute(select(Todo).where(Todo.meeting_id == m.id))
        ts = list(t_res.scalars().all())
        data.append({
            "id": m.id, "title": m.title, "date": m.created_at.strftime("%Y-%m-%d"),
            "conclusion": s.conclusion if s else "",
            "decisions": json.loads(s.key_decisions) if (s and s.key_decisions) else [],
            "task_total": len(ts),
            "task_done": sum(1 for x in ts if x.status == "done"),
            "tasks_unresolved": [{"content": x.content, "assignee": x.assignee, "due": x.due_date.strftime("%Y-%m-%d") if x.due_date else None}
                                 for x in ts if x.status != "done"],
        })

    return json.dumps({"focus": focus, "sessions_analyzed": len(data), "data": data}, ensure_ascii=False)


# ── suggest_followups ────────────────────────────────────────────────────
async def _suggest_followups(db: AsyncSession, tenant: Tenant, context: str, meeting_id: int = None) -> str:
    # 提取本租户最关键的几个信号
    info: dict[str, Any] = {"context": context}

    # 最近会议
    res = await db.execute(select(Meeting).where(Meeting.tenant_id == tenant.id)
                            .order_by(desc(Meeting.created_at)).limit(3))
    info["recent_meetings"] = [{"id": m.id, "title": m.title, "status": m.status} for m in res.scalars()]

    # 紧急任务
    now = datetime.utcnow()
    res = await db.execute(select(Todo).where(
        Todo.tenant_id == tenant.id, Todo.status != "done",
        Todo.priority == "high",
    ).order_by(Todo.due_date).limit(5))
    info["urgent_tasks"] = [{"id": t.id, "content": t.content, "due": t.due_date.strftime("%Y-%m-%d") if t.due_date else None}
                            for t in res.scalars()]

    # 逾期
    res = await db.execute(select(func.count()).select_from(Todo).where(
        Todo.tenant_id == tenant.id, Todo.status != "done", Todo.due_date < now,
    ))
    info["overdue_count"] = res.scalar() or 0

    return json.dumps(info, ensure_ascii=False)


# ── search ──────────────────────────────────────────────────────────────
async def _search_meetings(db: AsyncSession, tenant: Tenant, keyword: str = "",
                            status: str = "", limit: int = 5) -> str:
    q = select(Meeting).where(Meeting.tenant_id == tenant.id)
    if keyword:
        q = q.where(Meeting.title.ilike(f"%{keyword}%"))
    if status:
        q = q.where(Meeting.status == status)
    q = q.order_by(desc(Meeting.created_at)).limit(limit)
    res = await db.execute(q)
    out = [{"id": m.id, "title": m.title, "status": m.status,
            "date": m.created_at.strftime("%Y-%m-%d"),
            "has_summary": True}  # MeetingSummary 是 selectin 也行，这里给个标志
           for m in res.scalars()]
    return json.dumps({"meetings": out}, ensure_ascii=False)


async def _search_knowledge(db: AsyncSession, tenant: Tenant, keyword: str = "",
                            source_type: str = "", tag: str = "",
                            limit: int = 8) -> str:
    try:
        limit = max(1, min(int(limit or 8), 20))
    except Exception:
        limit = 8
    keyword = (keyword or "").strip()
    tag = (tag or "").strip()
    source_type = _normalize_scenario(source_type) or ""
    if source_type == "auto":
        source_type = ""

    q = select(KnowledgeEntry).where(KnowledgeEntry.tenant_id == tenant.id)
    if source_type:
        q = q.where(KnowledgeEntry.source_type == source_type)
    if keyword:
        like = f"%{keyword}%"
        q = q.where(or_(
            KnowledgeEntry.title.ilike(like),
            KnowledgeEntry.summary.ilike(like),
            KnowledgeEntry.key_points_json.ilike(like),
            KnowledgeEntry.tasks_json.ilike(like),
            KnowledgeEntry.tags_json.ilike(like),
            KnowledgeEntry.meeting_id.in_(
                select(Meeting.id).where(
                    Meeting.tenant_id == tenant.id,
                    or_(Meeting.title.ilike(like), Meeting.content_text.ilike(like)),
                )
            ),
        ))
    if tag:
        q = q.where(KnowledgeEntry.tags_json.ilike(f"%{tag}%"))

    res = await db.execute(q.order_by(desc(KnowledgeEntry.created_at)).limit(limit))
    matches = []
    for k in res.scalars():
        matches.append({
            "id": k.id,
            "meeting_id": k.meeting_id,
            "title": k.title,
            "source_type": k.source_type,
            "summary": (k.summary or "")[:600],
            "key_points": _load_json(k.key_points_json, [])[:8],
            "tasks": _load_json(k.tasks_json, [])[:8],
            "tags": _load_json(k.tags_json, []),
            "date": k.created_at.strftime("%Y-%m-%d") if k.created_at else None,
        })
    return json.dumps({
        "source_type": source_type or None,
        "keyword": keyword or None,
        "count": len(matches),
        "matches": matches,
    }, ensure_ascii=False)


async def _search_tasks(db: AsyncSession, tenant: Tenant, status: str = "",
                         assignee: str = "", keyword: str = "", limit: int = 10) -> str:
    q = select(Todo).where(Todo.tenant_id == tenant.id)
    if status:
        q = q.where(Todo.status == status)
    if assignee:
        q = q.where(Todo.assignee.ilike(f"%{assignee}%"))
    if keyword:
        q = q.where(Todo.content.ilike(f"%{keyword}%"))
    q = q.order_by(desc(Todo.created_at)).limit(limit)
    res = await db.execute(q)
    out = []
    for t in res.scalars():
        kind, notes = split_notes_meta(t.notes)
        out.append({
            "id": t.id,
            "content": t.content,
            "notes": notes,
            "assignee": t.assignee,
            "due": t.due_date.strftime("%Y-%m-%d") if t.due_date else None,
            "priority": t.priority,
            "status": t.status,
            "scene": t.scene,
            "student_kind": kind,
        })
    return json.dumps({"tasks": out}, ensure_ascii=False)


async def _get_meeting_summary(db: AsyncSession, tenant: Tenant, meeting_id: int) -> str:
    res = await db.execute(select(Meeting).where(
        Meeting.id == meeting_id, Meeting.tenant_id == tenant.id))
    m = res.scalar_one_or_none()
    if not m:
        return json.dumps({"error": "会议不存在"}, ensure_ascii=False)
    s_res = await db.execute(select(MeetingSummary).where(MeetingSummary.meeting_id == m.id))
    s = s_res.scalar_one_or_none()
    if not s:
        return json.dumps({"error": "纪要还未生成"}, ensure_ascii=False)
    return json.dumps({
        "id": m.id, "title": m.title,
        "conclusion": s.conclusion,
        "key_decisions": json.loads(s.key_decisions) if s.key_decisions else [],
        "timeline": json.loads(s.timeline) if s.timeline else [],
        "next_steps": s.next_steps,
        "structure_chart": json.loads(s.structure_chart) if s.structure_chart else None,
    }, ensure_ascii=False)


# ── tasks CRUD ─────────────────────────────────────────────────────────
def _parse_agent_datetime(value: str = None, base: datetime = None) -> Optional[datetime]:
    raw = str(value or "").strip()
    if not raw:
        return None
    if base and len(raw) == 5 and raw[2] == ":":
        raw = f"{base.strftime('%Y-%m-%d')} {raw}"
    raw = raw.replace("T", " ").replace("/", "-")
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt)
        except Exception:
            continue
    return None


def _has_clock(value: str = None) -> bool:
    raw = str(value or "")
    return ":" in raw


async def _prepare_student_item(kind: str, title: str, date_time: str = None,
                                end_time: str = None, company: str = None,
                                job_title: str = None, stage: str = None,
                                location: str = None, course: str = None,
                                priority: str = "medium", notes: str = None) -> str:
    student_kind = normalize_student_kind(kind) or "task"
    clean_title = (title or "").strip()
    start = _parse_agent_datetime(date_time)
    missing = []

    if not clean_title:
        missing.append("事项标题")
    if not start:
        missing.append("日期或时间")
    if student_kind == "interview":
        if not (company or "").strip():
            missing.append("公司")
        if not (job_title or "").strip():
            missing.append("岗位")
        if not (stage or "").strip():
            missing.append("轮次")
        if not (location or "").strip():
            missing.append("地点或线上链接")
    elif student_kind == "assignment":
        if not (course or "").strip():
            missing.append("课程名")

    if missing:
        return json.dumps({
            "needs_more_info": True,
            "missing_fields": missing,
            "message": "还需要补充：" + "、".join(missing),
        }, ensure_ascii=False)

    end = _parse_agent_datetime(end_time, start)
    if end and end <= start:
        end = None

    if student_kind == "interview":
        content = f"面试：{company.strip()} {job_title.strip()}"
        if stage:
            content += f"（{stage.strip()}）"
    elif student_kind == "assignment":
        content = f"作业：{course.strip()} - {clean_title}"
    elif student_kind == "plan":
        content = f"复习计划：{clean_title}"
    else:
        content = f"任务：{clean_title}"

    note_lines = []
    if notes and notes.strip():
        note_lines.append(notes.strip())
    if student_kind == "interview":
        note_lines.extend([
            f"公司：{company.strip()}",
            f"岗位：{job_title.strip()}",
            f"轮次：{stage.strip()}",
            f"地点/链接：{location.strip()}",
        ])
    elif student_kind == "assignment":
        note_lines.append(f"课程：{course.strip()}")

    payload = {
        "content": content,
        "notes": "\n".join(dict.fromkeys(note_lines)) if note_lines else None,
        "priority": priority if priority in {"high", "medium", "low"} else "medium",
        "due_date": start.isoformat(),
        "scheduled_start": start.isoformat() if (student_kind in {"interview", "plan", "task"} and _has_clock(date_time)) else None,
        "scheduled_end": end.isoformat() if end else None,
        "scene": "student",
        "student_kind": student_kind,
    }
    summary = {
        "类型": student_kind_label(student_kind),
        "标题": content,
        "时间": start.strftime("%Y-%m-%d %H:%M") if _has_clock(date_time) else start.strftime("%Y-%m-%d"),
        "优先级": payload["priority"],
    }
    if end:
        summary["结束"] = end.strftime("%Y-%m-%d %H:%M")
    return json.dumps({
        "action": "confirm_student_item",
        "summary": summary,
        "payload": payload,
        "message": "请用户确认后再保存。",
    }, ensure_ascii=False)


async def _create_task(db: AsyncSession, tenant: Tenant, content: str,
                        assignee: str = None, priority: str = "medium",
                        due_date: str = None, notes: str = None,
                        scheduled_start: str = None, scheduled_end: str = None,
                        scene: str = None, student_kind: str = None) -> str:
    due = _parse_agent_datetime(due_date)
    start = _parse_agent_datetime(scheduled_start)
    end = _parse_agent_datetime(scheduled_end)
    task_scene = scene if scene in {"student", "organization"} else ("student" if normalize_student_kind(student_kind) else None)
    task = Todo(tenant_id=tenant.id, content=content, assignee=assignee,
                 notes=pack_notes_with_kind(notes, student_kind),
                 priority=priority, due_date=due, scheduled_start=start,
                 scheduled_end=end, scene=task_scene)
    db.add(task)
    await db.commit()
    await db.refresh(task)
    return json.dumps({
        "success": True,
        "task_id": task.id,
        "content": content,
        "student_kind": normalize_student_kind(student_kind),
    }, ensure_ascii=False)


async def _update_task_status(db: AsyncSession, tenant: Tenant, task_id: int, status: str) -> str:
    res = await db.execute(select(Todo).where(Todo.id == task_id, Todo.tenant_id == tenant.id))
    t = res.scalar_one_or_none()
    if not t:
        return json.dumps({"error": "任务不存在"}, ensure_ascii=False)
    t.status = status
    await db.commit()
    return json.dumps({"success": True, "task_id": t.id, "new_status": status}, ensure_ascii=False)


async def _update_task(db: AsyncSession, tenant: Tenant, task_id: int, **patch) -> str:
    res = await db.execute(select(Todo).where(Todo.id == task_id, Todo.tenant_id == tenant.id))
    t = res.scalar_one_or_none()
    if not t:
        return json.dumps({"error": "任务不存在"}, ensure_ascii=False)

    if "content" in patch and patch.get("content") is not None:
        content = str(patch.get("content") or "").strip()
        if not content:
            return json.dumps({"error": "任务内容不能为空"}, ensure_ascii=False)
        t.content = content
    if "assignee" in patch:
        t.assignee = str(patch.get("assignee") or "").strip() or None
    if "priority" in patch and patch.get("priority") in {"high", "medium", "low"}:
        t.priority = patch["priority"]
    if "status" in patch and patch.get("status") in {"todo", "in_progress", "done"}:
        t.status = patch["status"]

    existing_kind, existing_notes = split_notes_meta(t.notes)
    if "notes" in patch or "student_kind" in patch:
        next_notes = str(patch.get("notes") or "").strip() if "notes" in patch else existing_notes
        next_kind = normalize_student_kind(patch.get("student_kind")) if "student_kind" in patch else existing_kind
        t.notes = pack_notes_with_kind(next_notes, next_kind)

    for field in ("due_date", "scheduled_start", "scheduled_end"):
        if field in patch:
            raw = patch.get(field)
            setattr(t, field, _parse_agent_datetime(raw) if raw else None)

    t.updated_at = datetime.utcnow()
    await db.commit()
    return json.dumps({
        "success": True,
        "task_id": t.id,
        "content": t.content,
        "status": t.status,
        "student_kind": split_notes_meta(t.notes)[0],
    }, ensure_ascii=False)


async def _delete_task(db: AsyncSession, tenant: Tenant, task_id: int) -> str:
    res = await db.execute(select(Todo).where(Todo.id == task_id, Todo.tenant_id == tenant.id))
    t = res.scalar_one_or_none()
    if not t:
        return json.dumps({"error": "任务不存在"}, ensure_ascii=False)
    await db.delete(t)
    await db.commit()
    return json.dumps({"success": True, "task_id": task_id}, ensure_ascii=False)


async def _get_stats(db: AsyncSession, tenant: Tenant) -> str:
    m_total = (await db.execute(select(func.count()).select_from(Meeting)
                                 .where(Meeting.tenant_id == tenant.id))).scalar() or 0
    m_done = (await db.execute(select(func.count()).select_from(Meeting)
                                .where(Meeting.tenant_id == tenant.id, Meeting.status == "completed"))).scalar() or 0
    t_total = (await db.execute(select(func.count()).select_from(Todo)
                                 .where(Todo.tenant_id == tenant.id))).scalar() or 0
    t_done = (await db.execute(select(func.count()).select_from(Todo)
                                .where(Todo.tenant_id == tenant.id, Todo.status == "done"))).scalar() or 0
    t_overdue = (await db.execute(select(func.count()).select_from(Todo)
                                   .where(Todo.tenant_id == tenant.id,
                                          Todo.status != "done",
                                          Todo.due_date < datetime.utcnow()))).scalar() or 0
    return json.dumps({
        "meetings_total": m_total,
        "meetings_completed": m_done,
        "tasks_total": t_total,
        "tasks_done": t_done,
        "tasks_overdue": t_overdue,
        "completion_rate": round(t_done / max(t_total, 1) * 100, 1),
    }, ensure_ascii=False)


async def _export_meeting(db: AsyncSession, tenant: Tenant, format: str = "pptx",
                          meeting_id: int = None) -> str:
    """解析「做成PPT/导出Word」意图：定位会议并返回导出指令，前端据此给下载按钮。"""
    fmt = (format or "pptx").lower()
    if fmt not in ("pptx", "docx", "pdf", "md", "opml"):
        return json.dumps({"error": f"不支持的格式：{fmt}"}, ensure_ascii=False)
    if meeting_id:
        res = await db.execute(select(Meeting).where(
            Meeting.id == meeting_id, Meeting.tenant_id == tenant.id))
    else:
        res = await db.execute(select(Meeting).where(Meeting.tenant_id == tenant.id)
                               .order_by(desc(Meeting.created_at)).limit(1))
    m = res.scalar_one_or_none()
    if not m:
        return json.dumps({"error": "没有可导出的会议/课堂记录"}, ensure_ascii=False)
    return json.dumps({"action": "export", "meeting_id": m.id, "title": m.title, "format": fmt},
                      ensure_ascii=False)


def _safe_office_filename(name: str, ext: str) -> str:
    cleaned = "".join(c for c in (name or "") if c not in '/\\:*?"<>|').strip()[:80]
    return f"{cleaned or 'huiyi_office'}.{ext}"


def _office_export_dir(tenant: Tenant) -> str:
    root = os.path.join(tempfile.gettempdir(), "huiyi_office_exports", f"tenant_{tenant.id}")
    os.makedirs(root, exist_ok=True)
    return root


async def _office_sources(db: AsyncSession, tenant: Tenant, keyword: str = "",
                          source_type: str = "", limit: int = 12) -> list[dict]:
    source_type = _normalize_scenario(source_type) or ""
    if source_type == "auto":
        source_type = ""
    keyword = (keyword or "").strip()
    q = select(KnowledgeEntry).where(KnowledgeEntry.tenant_id == tenant.id)
    if source_type:
        q = q.where(KnowledgeEntry.source_type == source_type)
    if keyword:
        like = f"%{keyword}%"
        q = q.where(or_(
            KnowledgeEntry.title.ilike(like),
            KnowledgeEntry.summary.ilike(like),
            KnowledgeEntry.key_points_json.ilike(like),
            KnowledgeEntry.tasks_json.ilike(like),
            KnowledgeEntry.tags_json.ilike(like),
            KnowledgeEntry.meeting_id.in_(
                select(Meeting.id).where(
                    Meeting.tenant_id == tenant.id,
                    or_(Meeting.title.ilike(like), Meeting.content_text.ilike(like)),
                )
            ),
        ))
    res = await db.execute(q.order_by(desc(KnowledgeEntry.created_at)).limit(max(1, min(limit, 20))))
    entries = res.scalars().all()
    meeting_ids = [k.meeting_id for k in entries if k.meeting_id]
    meetings = {}
    if meeting_ids:
        mres = await db.execute(select(Meeting).where(Meeting.tenant_id == tenant.id, Meeting.id.in_(meeting_ids)))
        meetings = {m.id: m for m in mres.scalars().all()}
    out = []
    for k in entries:
        m = meetings.get(k.meeting_id) if k.meeting_id else None
        out.append({
            "id": k.id,
            "meeting_id": k.meeting_id,
            "title": k.title,
            "source_type": k.source_type,
            "summary": k.summary,
            "key_points": _load_json(k.key_points_json, []),
            "tasks": _load_json(k.tasks_json, []),
            "tags": _load_json(k.tags_json, []),
            "raw_text": (m.content_text or "")[:2400] if m else "",
            "created_at": k.created_at.isoformat() if k.created_at else None,
        })
    return out


async def _generate_office(db: AsyncSession, tenant: Tenant, format: str = "pptx",
                           topic: str = "", natural_language: str = "",
                           keyword: str = "", source_type: str = "",
                           page_count: int = 6, palette: str = "teal",
                           template_name: str = "") -> str:
    fmt = (format or "pptx").lower()
    if fmt not in {"pptx", "docx", "xlsx"}:
        return json.dumps({"error": f"不支持的 Office 格式：{fmt}"}, ensure_ascii=False)
    topic = (topic or {
        "pptx": "会意汇报",
        "docx": "会意文档",
        "xlsx": "会意表格",
    }[fmt]).strip()[:120]
    sources = await _office_sources(db, tenant, keyword or topic, source_type, limit=12)
    request_spec = {
        "format": fmt,
        "topic": topic,
        "natural_language": natural_language or "",
        "keyword": keyword or topic,
        "source_type": source_type or "",
        "page_count": max(1, min(int(page_count or 6), 60)),
        "palette": palette or "teal",
        "template_name": template_name or "",
        "font": "Arial",
    }
    spec, engine = await generate_agent_office_spec(fmt, request_spec, sources)
    payload, media_type, ext = build_office_file(fmt, spec)
    file_id = f"{secrets.token_urlsafe(12)}.{ext}"
    path = os.path.join(_office_export_dir(tenant), file_id)
    with open(path, "wb") as f:
        f.write(payload)
    return json.dumps({
        "action": "office_export",
        "file_id": file_id,
        "filename": _safe_office_filename(spec.get("topic") or topic, ext),
        "download_url": f"/v1/office/download/{file_id}",
        "content_type": media_type or MEDIA_TYPES.get(ext),
        "format": ext,
        "title": spec.get("topic") or topic,
        "size_bytes": len(payload),
        "engine": engine,
        "source_count": len(sources),
    }, ensure_ascii=False)


# ══════════════════════════════════════════════════════════════════════════
# 主入口
# ══════════════════════════════════════════════════════════════════════════
async def run_agent_events(user_message: str, db: AsyncSession, tenant: Tenant,
                            conversation_history: list = None,
                            scenario: str = None):
    scenario = _normalize_scenario(scenario)
    if settings.MOCK_AI:
        yield {"event": "thinking", "data": {"thought": "本地演示模式：直接整理内容并写入知识库。"}}
        args = {
            "title": user_message.strip().splitlines()[0][:40] or "本地演示",
            "content": user_message,
            # 学生端 auto 经 _normalize 后变 None；演示模式也交给 _process_text 自动判类，别误落组织端
            "scenario": scenario or "auto",
        }
        yield {"event": "tool_start", "data": {"name": "process_text", "args": args}}
        result = await execute_tool("process_text", args, db, tenant)
        yield {"event": "tool_result", "data": {"name": "process_text", "result": result}}
        reply = "## 已完成本地演示处理\n\n内容已整理，并写入右侧总知识库。当前运行在 `MOCK_AI=true`，没有调用 DeepSeek。上线前请换成真实 `DEEPSEEK_API_KEY`。"
        yield {"event": "final", "data": {
            "reply": reply,
            "tool_calls": [{"name": "process_text", "args": args, "result": result}],
            "thinking": ["本地演示模式：直接整理内容并写入知识库。"],
        }}
        return

    # 解析本次用哪把 key：中转模式 > 用户自己的 key > 全局 key
    if settings.AI_RELAY_URL:
        llm_key, llm_base = (settings.DEVICE_TOKEN or "relay"), settings.AI_RELAY_URL
    else:
        llm_key, llm_base = (getattr(tenant, "deepseek_key", None) or settings.DEEPSEEK_API_KEY), settings.DEEPSEEK_BASE_URL
    if not llm_key:
        # 未配置 key → 演示提示，不报错
        yield {"event": "final", "data": {
            "reply": "🔸 还没配置 DeepSeek key（当前演示模式）。在空白页点「看示例」可预览整理效果；到「设置」填入你自己的 DeepSeek key 后，就能真实对话与整理了。",
            "tool_calls": [], "thinking": [],
        }}
        return

    client = AsyncOpenAI(api_key=llm_key, base_url=llm_base)

    system_prompt = build_system_prompt()
    scenario_prompt = _scenario_instruction(scenario)
    if scenario_prompt:
        system_prompt = f"{system_prompt}\n\n{scenario_prompt}"
    messages = [{"role": "system", "content": system_prompt}]
    if conversation_history:
        messages.extend(conversation_history[-20:])
    messages.append({"role": "user", "content": user_message})

    tool_calls_log: list[dict] = []
    thinking_log: list[str] = []
    max_iter = 12

    for i in range(max_iter):
        try:
            resp = await client.chat.completions.create(
                model=settings.DEEPSEEK_MODEL,
                messages=messages, tools=TOOLS, tool_choice="auto",
                temperature=0.7, max_tokens=4096,
            )
        except Exception as e:
            logger.exception("agent_call_failed")
            yield {"event": "error", "message": f"AI 调用出错：{e}"}
            return

        choice = resp.choices[0]
        if choice.finish_reason == "stop" or not choice.message.tool_calls:
            yield {"event": "final", "data": {
                "reply": choice.message.content or "",
                "tool_calls": [tc for tc in tool_calls_log if tc["name"] != "think"],
                "thinking": thinking_log,
            }}
            return

        messages.append(choice.message)
        for tc in choice.message.tool_calls:
            fn = tc.function.name
            try:
                args = json.loads(tc.function.arguments or "{}")
            except Exception:
                args = {}
            if fn == "think":
                thought = args.get("thought", "")
                thinking_log.append(thought)
                yield {"event": "thinking", "data": {"thought": thought}}
            else:
                if scenario in STUDENT_SCENARIOS and fn == "search_knowledge" and not args.get("source_type"):
                    args["source_type"] = scenario
                if scenario in STUDENT_SCENARIOS and fn == "generate_office" and not args.get("source_type"):
                    args["source_type"] = scenario
                if scenario in STUDENT_SCENARIOS and fn in {"create_task", "update_task"}:
                    args.setdefault("scene", "student")
                if scenario in STUDENT_SCENARIOS and fn == "create_task" and not args.get("student_kind"):
                    args["student_kind"] = {
                        "lecture": "task",
                        "research": "research_action",
                        "interview": "interview_improvement",
                    }.get(scenario, "task")
                if scenario and fn == "process_audio" and not args.get("scenario"):
                    args["scenario"] = scenario
                yield {"event": "tool_start", "data": {"name": fn, "args": args}}
            result = await execute_tool(fn, args, db, tenant)
            tool_calls_log.append({"name": fn, "args": args, "result": result})
            if fn != "think":
                yield {"event": "tool_result", "data": {"name": fn, "result": result}}
            messages.append({"role": "tool", "tool_call_id": tc.id, "content": result})

    # 超过迭代上限
    messages.append({"role": "user", "content": "请根据已有信息给出最终回答。"})
    try:
        final = await client.chat.completions.create(
            model=settings.DEEPSEEK_MODEL, messages=messages, max_tokens=1024
        )
        reply = final.choices[0].message.content or ""
    except Exception:
        reply = "已尽力处理，请查看上方工具调用结果。"

    yield {"event": "final", "data": {
            "reply": reply,
            "tool_calls": [tc for tc in tool_calls_log if tc["name"] != "think"],
            "thinking": thinking_log}}


async def run_agent(user_message: str, db: AsyncSession, tenant: Tenant,
                     conversation_history: list = None,
                     scenario: str = None) -> dict:
    async for event in run_agent_events(user_message, db, tenant, conversation_history, scenario):
        if event["event"] == "final":
            return event["data"]
        if event["event"] == "error":
            return {"reply": f"⚠️ {event['message']}", "tool_calls": [], "thinking": []}
    return {"reply": "已处理完成，但没有生成回复。", "tool_calls": [], "thinking": []}
