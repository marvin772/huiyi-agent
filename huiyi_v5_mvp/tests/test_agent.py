"""m2 Agent 端到端测试：mock DeepSeek 调用，验证整套链路"""
import os, sys, asyncio, json, io, zipfile, shutil, subprocess, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ['DATABASE_URL'] = 'sqlite+aiosqlite:////tmp/huiyi_v5_agent_test.db'
os.environ['DEEPSEEK_API_KEY'] = 'mock'
os.environ['RECORD_ENGINE'] = 'doubao_memo'
os.environ['DOUBAO_MEMO_APP_KEY'] = 'mock-app'
os.environ['DOUBAO_MEMO_ACCESS_KEY'] = 'mock-access'
os.environ['STORAGE_BACKEND'] = 'local'

try: os.remove('/tmp/huiyi_v5_agent_test.db')
except: pass

from fastapi.testclient import TestClient
from app.main import app
from app.db import engine, Base, AsyncSessionLocal
from app.auth import bootstrap_tenant_and_key

async def init():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
asyncio.run(init())

async def make_key():
    async with AsyncSessionLocal() as db:
        _, k = await bootstrap_tenant_and_key(db, name="测试", contact_email="t@x.com")
        return k.key
api_key = asyncio.run(make_key())
H = {"Authorization": f"Bearer {api_key}"}

c = TestClient(app)
def must(r, msg):
    assert r.status_code < 400, f'{msg}: {r.status_code} {r.text}'
    return r

# 1. /chat HTML
print("=== 1. Chat UI ===")
r = must(c.get("/chat"), "chat ui")
assert "会意" in r.text
print("✓ /chat 页面正常返回")

# 2. /v1/meetings 空列表
print("\n=== 2. 空列表 ===")
r = must(c.get("/v1/meetings", headers=H), "list")
assert r.json() == []
print("✓ 空列表 OK")

# 3. Mock Agent + DeepSeek
print("\n=== 3. Agent 一键处理 ===")
from app.services import llm_deepseek
from app.services import agent as agent_mod

auto_scenario = asyncio.run(agent_mod._resolve_student_scenario(
    "论文讨论平台利润、消费者剩余、司机剩余、模型和仿真实验。",
    provider=None,
    priority_text="网约车平台资产模式研究",
))
assert auto_scenario == "research"
print("✓ 学生归档 auto 分类不会把论文题目误归为面试")

deepseek_calls = {"summarize": 0}
async def mock_summarize(self, transcript, language="zh", custom_instructions=None):
    deepseek_calls["summarize"] += 1
    return {
        "conclusion": "今天讨论了 Q3 上线计划，决定周三灰度发布。",
        "key_decisions": ["周三灰度发布", "周五正式上线"],
        "tasks": [
            {"content": "完成压测脚本", "assignee": "张三", "due_date": "2026-06-15", "priority": "high"},
            {"content": "准备发布稿", "assignee": "李四", "due_date": "2026-06-18", "priority": "medium"},
        ],
        "timeline": [{"time": "14:00", "event": "讨论上线", "description": "..."}],
        "next_steps": "本周完成压测",
        "structure_chart": {"label": "Q3上线", "children": [{"label": "压测"}, {"label": "发布"}]},
        "tokens_used": 1234,
    }
llm_deepseek.DeepSeekProvider.summarize = mock_summarize
llm_deepseek.deepseek.api_key = "mock"

# 模拟 run_agent：直接调 _process_text，跳过 LLM 调度
from app.models import Tenant
from sqlalchemy import select
async def call_process():
    async with AsyncSessionLocal() as db:
        res = await db.execute(select(Tenant).limit(1))
        tenant = res.scalar_one()
        out = await agent_mod._process_text(db, tenant, title="Q3 周会",
                                              content="李总：周三上线吧。张三：压测要先做完。",
                                              participants=["李总", "张三"])
        return json.loads(out)
res = asyncio.run(call_process())
print(f"  meeting_id: {res['meeting_id']}")
print(f"  conclusion: {res['conclusion']}")
print(f"  tasks_created: {res['tasks_created']}")
print(f"  has_structure_chart: {res['has_structure_chart']}")
assert res["success"] and res["tasks_created"] == 2
print("✓ process_text 成功")

r = must(c.post("/v1/mvp/text", headers=H, json={
    "title": "经济学课堂",
    "content": "今天讲机会成本。老师要求周五前复习第一章。",
    "scenario": "lecture",
    "tags": ["经济学", "复习"],
}), "mvp text")
mvp_res = r.json()
assert mvp_res["success"] and mvp_res["scenario"] == "lecture"
assert "经济学" in mvp_res["tags"]
print("✓ /v1/mvp/text 成功")

async def mock_doubao_analyze(self, audio_url=None, audio_urls=None, language="zh"):
    return {
        "transcript": "第一段课堂内容。\n第二段课堂内容。",
        "duration_seconds": 2400,
        "segments": [],
        "parts_count": len(audio_urls or ([audio_url] if audio_url else [])),
        "summary": {
            "conclusion": "课堂主要讲了两段内容，并安排了复习任务。",
            "key_decisions": ["第一段课堂内容", "第二段课堂内容"],
            "tasks": [
                {"content": "整理第一段课堂笔记", "assignee": None, "due_date": "2026-06-19", "priority": "medium"},
                {"content": "复习第二段课堂内容", "assignee": None, "due_date": "2026-06-20", "priority": "medium"},
            ],
            "timeline": [{"time": "00:00", "event": "课堂内容", "description": "两段切片内容"}],
            "next_steps": "复习两段课堂内容",
            "structure_chart": {"label": "切片课堂", "children": [{"label": "第一段"}, {"label": "第二段"}]},
            "tokens_used": None,
        },
    }
from app.services import doubao_memo
doubao_memo.DoubaoMemoProvider.analyze = mock_doubao_analyze
doubao_memo.doubao_memo.app_key = "mock-app"
doubao_memo.doubao_memo.access_key = "mock-access"

provider = doubao_memo.DoubaoMemoProvider(app_key="mock-app", access_key="mock-access")
english_payload = provider._normalize_result({
    "transcription": [
        {"sentence_id": 1, "content": "Opportunity cost matters.", "start_time": 0, "end_time": 1200},
    ],
    "translation": [
        {"sentence_id": 1, "content": "机会成本很重要。", "start_time": 0, "end_time": 1200},
    ],
    "summary": {"title": "Economics lecture", "paragraph": "Discussed opportunity cost."},
}, {"Data": {"Status": "success"}})
assert provider._translation_enabled("en")
assert provider._target_lang("en") == "zh_cn"
assert english_payload["translation"] == "机会成本很重要。"
assert not provider._translation_enabled("zh")
print("✓ 豆包英文音视频自动开启中文翻译")

async def call_process_audio_batch():
    async with AsyncSessionLocal() as db:
        res = await db.execute(select(Tenant).limit(1))
        tenant = res.scalar_one()
        out = await agent_mod._process_audio(
            db, tenant, title="切片课堂",
            audio_urls=["https://x.com/p1.webm", "https://x.com/p2.webm"],
            scenario="lecture",
        )
        return json.loads(out)
deepseek_before_audio = deepseek_calls["summarize"]
audio_res = asyncio.run(call_process_audio_batch())
assert audio_res["success"] and audio_res["has_structure_chart"]
assert deepseek_calls["summarize"] == deepseek_before_audio
print("✓ process_audio 多 URL 成功")

r = must(c.get("/v1/knowledge", headers=H), "knowledge")
knowledge = r.json()
assert len(knowledge) == 3
assert any(k["title"] == "Q3 周会" for k in knowledge)
assert any(k["title"] == "切片课堂" for k in knowledge)
assert any(k["title"] == "经济学课堂" and "复习" in k["tags"] for k in knowledge)
print("✓ 总知识库自动沉淀")

r = must(c.get("/v1/knowledge?source_type=lecture&tag=经济学&keyword=机会成本", headers=H), "knowledge filters")
filtered = r.json()
assert len(filtered) == 1 and filtered[0]["title"] == "经济学课堂"
print("✓ 知识库按主题/标签/关键词检索")

from docx import Document
doc = Document()
doc.add_paragraph("DOCX Word course material: marginal cost and homework.")
doc_buf = io.BytesIO()
doc.save(doc_buf)
r = must(c.post("/v1/mvp/material/extract", headers=H, files={
    "file": ("word_material.docx", doc_buf.getvalue(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
}), "extract docx")
assert "marginal cost" in r.json()["text"]

from pptx import Presentation
prs = Presentation()
slide = prs.slides.add_slide(prs.slide_layouts[1])
slide.shapes.title.text = "PPTX course material"
slide.placeholders[1].text = "Opportunity cost and review plan."
ppt_buf = io.BytesIO()
prs.save(ppt_buf)
r = must(c.post("/v1/mvp/material/extract", headers=H, files={
    "file": ("slides_material.pptx", ppt_buf.getvalue(), "application/vnd.openxmlformats-officedocument.presentationml.presentation")
}), "extract pptx")
assert "Opportunity cost" in r.json()["text"]

from reportlab.pdfgen import canvas
pdf_buf = io.BytesIO()
cvs = canvas.Canvas(pdf_buf)
cvs.drawString(72, 720, "PDF course material: elasticity and exam review.")
cvs.save()
r = must(c.post("/v1/mvp/material/extract", headers=H, files={
    "file": ("pdf_material.pdf", pdf_buf.getvalue(), "application/pdf")
}), "extract pdf")
assert "elasticity" in r.json()["text"]

soffice = shutil.which("soffice") or shutil.which("libreoffice")
if soffice:
    with tempfile.TemporaryDirectory() as td:
        docx_path = os.path.join(td, "legacy.docx")
        with open(docx_path, "wb") as f:
            f.write(doc_buf.getvalue())
        subprocess.run([soffice, "--headless", "--convert-to", "doc", "--outdir", td, docx_path], check=True, capture_output=True)
        doc_path = os.path.join(td, "legacy.doc")
        if os.path.exists(doc_path):
            with open(doc_path, "rb") as f:
                r = must(c.post("/v1/mvp/material/extract", headers=H, files={
                    "file": ("legacy.doc", f.read(), "application/msword")
                }), "extract doc")
            assert "marginal cost" in r.json()["text"]

        pptx_path = os.path.join(td, "legacy.pptx")
        with open(pptx_path, "wb") as f:
            f.write(ppt_buf.getvalue())
        subprocess.run([soffice, "--headless", "--convert-to", "ppt", "--outdir", td, pptx_path], check=True, capture_output=True)
        ppt_path = os.path.join(td, "legacy.ppt")
        if os.path.exists(ppt_path):
            with open(ppt_path, "rb") as f:
                r = must(c.post("/v1/mvp/material/extract", headers=H, files={
                    "file": ("legacy.ppt", f.read(), "application/vnd.ms-powerpoint")
                }), "extract ppt")
            assert "Opportunity cost" in r.json()["text"]
print("✓ PDF / PPT / Word 文件解析")

r = must(c.post("/v1/mvp/text", headers=H, json={
    "title": "待重命名课程",
    "content": "这是一条用于测试课程重命名和删除的课堂记录，包含知识点、复习安排和一条作业。",
    "scenario": "lecture",
}), "create rename/delete lecture")
temp_id = r.json()["meeting_id"]
r = must(c.patch(f"/v1/meetings/{temp_id}", headers=H, json={"title": "已重命名课程"}), "rename lecture")
assert r.json()["title"] == "已重命名课程"
r = must(c.get("/v1/knowledge?source_type=lecture&keyword=已重命名课程", headers=H), "renamed knowledge")
assert any(k["title"] == "已重命名课程" for k in r.json())
r = must(c.delete(f"/v1/meetings/{temp_id}", headers=H), "delete lecture")
assert r.json()["ok"] is True
r = c.get(f"/v1/meetings/{temp_id}", headers=H)
assert r.status_code == 404
r = must(c.get("/v1/knowledge?source_type=lecture&keyword=已重命名课程", headers=H), "deleted knowledge gone")
assert not any(k["title"] == "已重命名课程" for k in r.json())
print("✓ 课程重命名 / 删除同步知识库")

r = must(c.post("/v1/mvp/text", headers=H, json={
    "title": "待重命名会议",
    "content": "这是一条用于测试组织端会议重命名和删除的会议记录，包含决议、负责人和待办。",
    "scenario": "meeting",
}), "create rename/delete meeting")
org_temp_id = r.json()["meeting_id"]
r = must(c.patch(f"/v1/meetings/{org_temp_id}", headers=H, json={"title": "已重命名会议"}), "rename meeting")
assert r.json()["title"] == "已重命名会议"
r = must(c.get("/v1/knowledge?source_type=meeting&keyword=已重命名会议", headers=H), "renamed meeting knowledge")
assert any(k["title"] == "已重命名会议" for k in r.json())
r = must(c.delete(f"/v1/meetings/{org_temp_id}", headers=H), "delete meeting")
assert r.json()["ok"] is True
r = c.get(f"/v1/meetings/{org_temp_id}", headers=H)
assert r.status_code == 404
r = must(c.get("/v1/knowledge?source_type=meeting&keyword=已重命名会议", headers=H), "deleted meeting knowledge gone")
assert not any(k["title"] == "已重命名会议" for k in r.json())
print("✓ 会议重命名 / 删除同步知识库")

from app.services import report_ppt
async def mock_generate_deck(self, **kwargs):
    return report_ppt.fallback_deck(kwargs["topic"], kwargs["source_items"], kwargs["slide_count"])
report_ppt.DoubaoSeedProvider.generate_deck = mock_generate_deck

r = c.post("/v1/reports/pptx", headers=H, json={
    "topic": "经济学课堂汇报",
    "scenario": "lecture",
    "keyword": "机会成本",
    "slide_count": 5,
})
assert r.status_code == 200, f"report pptx: {r.status_code} {r.text[:200]}"
assert len(r.content) > 1000
assert r.headers.get("content-type", "").startswith("application/vnd.openxmlformats-officedocument.presentationml.presentation")
print(f"✓ 知识库生成 PPTX: {len(r.content)} bytes")

office_base = {
    "topic": "机会成本课堂材料",
    "natural_language": "围绕机会成本、边际分析和复习任务生成课堂材料。",
    "outline": ["课程目标", "核心概念", "例题分析", "复习计划"],
    "page_count": 6,
    "palette": "teal",
    "template_name": "课堂汇报",
}
for fmt, ctype in [
    ("pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
    ("docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    ("xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
]:
    r = c.post("/v1/office/generate", headers=H, json={**office_base, "format": fmt})
    assert r.status_code == 200, f"office {fmt}: {r.status_code} {r.text[:200]}"
    assert len(r.content) > 1000
    assert r.headers.get("content-type", "").startswith(ctype)
    print(f"✓ Office 生成 {fmt.upper()}: {len(r.content)} bytes")

r = c.post("/v1/office/batch", headers=H, json={"files": [
    {**office_base, "format": "pptx", "topic": "机会成本课堂材料-PPT"},
    {**office_base, "format": "docx", "topic": "机会成本课堂材料-Word"},
    {**office_base, "format": "xlsx", "topic": "机会成本课堂材料-Excel"},
]})
assert r.status_code == 200, f"office batch: {r.status_code} {r.text[:200]}"
with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
    names = zf.namelist()
assert any(x.endswith(".pptx") for x in names)
assert any(x.endswith(".docx") for x in names)
assert any(x.endswith(".xlsx") for x in names)
print(f"✓ Office 批量 ZIP: {names}")

r = c.post("/v1/office/generate/link", headers=H, json={**office_base, "format": "docx"})
assert r.status_code == 200, f"office link: {r.status_code} {r.text[:200]}"
link = r.json()
assert link["download_url"].startswith("/v1/office/download/")
r = c.get(link["download_url"], headers=H)
assert r.status_code == 200 and len(r.content) > 1000
print(f"✓ Office 下载链接: {link['download_url']}")

from app.services import office_agent
async def mock_office_seed_spec(self, *, format_, request_spec, source_items):
    return office_agent.fallback_office_spec(format_, request_spec, source_items)
office_agent.OfficeSeedProvider.generate_spec = mock_office_seed_spec

r = c.post("/v1/office/agent/spec", headers=H, json={**office_base, "format": "pptx", "scenario": "lecture", "keyword": "机会成本"})
assert r.status_code == 200, f"office agent spec: {r.status_code} {r.text[:200]}"
agent_spec = r.json()
assert agent_spec["engine"] == "doubao_seed"
assert agent_spec["source_count"] >= 1
assert agent_spec["spec"]["format"] == "pptx"
print("✓ Agent + Seed 生成 Office 结构")

r = c.post("/v1/office/agent/generate", headers=H, json={**office_base, "format": "docx", "scenario": "lecture", "keyword": "机会成本"})
assert r.status_code == 200, f"office agent docx: {r.status_code} {r.text[:200]}"
assert len(r.content) > 1000
assert r.headers.get("x-huiyi-office-engine") == "doubao_seed"
print(f"✓ Agent + Seed 渲染 DOCX: {len(r.content)} bytes")

r = c.post("/v1/office/agent/link", headers=H, json={**office_base, "format": "xlsx", "scenario": "lecture", "keyword": "机会成本"})
assert r.status_code == 200, f"office agent link: {r.status_code} {r.text[:200]}"
agent_link = r.json()
assert agent_link["download_url"].startswith("/v1/office/download/")
r = c.get(agent_link["download_url"], headers=H)
assert r.status_code == 200 and len(r.content) > 1000
print(f"✓ Agent Office 下载链接: {agent_link['download_url']}")

r = c.post("/v1/office/agent/batch", headers=H, json={**office_base, "format": "pptx", "formats": ["pptx", "docx", "xlsx"], "scenario": "lecture", "keyword": "机会成本"})
assert r.status_code == 200, f"office agent batch: {r.status_code} {r.text[:200]}"
with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
    agent_names = zf.namelist()
assert any(x.endswith(".pptx") for x in agent_names)
assert any(x.endswith(".docx") for x in agent_names)
assert any(x.endswith(".xlsx") for x in agent_names)
print(f"✓ Agent Office 批量 ZIP: {agent_names}")

async def call_generate_office_tool():
    async with AsyncSessionLocal() as db:
        res = await db.execute(select(Tenant).limit(1))
        tenant = res.scalar_one()
        out = await agent_mod.execute_tool("generate_office", {
            "format": "pptx",
            "topic": "机会成本课堂汇报",
            "natural_language": "用课堂知识库内容生成 6 页可编辑 PPT。",
            "keyword": "机会成本",
            "source_type": "lecture",
            "page_count": 6,
        }, db, tenant)
        return json.loads(out)
office_tool = asyncio.run(call_generate_office_tool())
assert office_tool["action"] == "office_export"
assert office_tool["download_url"].startswith("/v1/office/download/")
r = c.get(office_tool["download_url"], headers=H)
assert r.status_code == 200 and len(r.content) > 1000
print("✓ Agent 对话工具生成 Office 文件")

async def call_search_knowledge_tool():
    async with AsyncSessionLocal() as db:
        res = await db.execute(select(Tenant).limit(1))
        tenant = res.scalar_one()
        out = await agent_mod._search_knowledge(db, tenant, keyword="机会成本", source_type="lecture")
        return json.loads(out)
knowledge_search = asyncio.run(call_search_knowledge_tool())
assert knowledge_search["count"] == 1 and knowledge_search["matches"][0]["title"] == "经济学课堂"
print("✓ Agent 可按场景检索知识库")

mid = res["meeting_id"]

# 4. CRUD: 拉详情
print("\n=== 4. CRUD ===")
r = must(c.get("/v1/meetings", headers=H), "list")
assert len(r.json()) == 3
print(f"  会议列表: {[m['title'] for m in r.json()]}")

r = must(c.get(f"/v1/meetings/{mid}", headers=H), "detail")
d = r.json()
print(f"  详情: conclusion={d['conclusion'][:20]}..., tasks={len(d['tasks'])}, has_chart={d['structure_chart'] is not None}")
assert d["structure_chart"] is not None
assert len(d["key_decisions"]) == 2

r = must(c.get("/v1/tasks", headers=H), "list tasks")
tasks = r.json()
print(f"  任务列表: {len(tasks)} 项")
assert len(tasks) == 6

# 学生端 typed item：用 notes 存隐藏类型，但接口返回干净备注 + student_kind
r = must(c.post("/v1/tasks", headers=H, json={
    "content": "面试：字节跳动 产品经理（一面）",
    "notes": "线上会议链接：https://example.com/interview",
    "priority": "high",
    "due_date": "2026-06-20T10:00:00",
    "scheduled_start": "2026-06-20T10:00:00",
    "scene": "student",
    "student_kind": "interview",
}), "create student interview item")
student_task = r.json()
assert student_task["student_kind"] == "interview"
assert "huiyi:student_kind" not in (student_task["notes"] or "")
r = must(c.get("/v1/calendar?date=2026-06-20", headers=H), "calendar student kinds")
blocks = r.json()["blocks"]
assert any(b["id"] == student_task["id"] and b["student_kind"] == "interview" for b in blocks)
print("  学生事项类型 / 日历标注 ✓")

r = must(c.post("/v1/tasks", headers=H, json={
    "content": "准备组会汇报材料",
    "notes": "只在我自己决定汇报时添加",
    "scene": "student",
    "student_kind": "research_report",
}), "create research report item")
research_task = r.json()
assert research_task["student_kind"] == "research_report"
r = must(c.patch(f"/v1/tasks/{research_task['id']}", headers=H, json={
    "notes": "改为综述写作引用检查",
    "student_kind": "research_writing",
}), "update research task kind")
assert r.json()["student_kind"] == "research_writing"
print("  科研动作类型 / 可编辑 ✓")

r = must(c.get("/v1/writing/suggest?q=Q3", headers=H), "writing suggest formats")
matches = r.json()["matches"]
assert matches and "management_science" in matches[0]["citations"] and "ieee" in matches[0]["citations"]
print("  引用辅助多格式 ✓")

# 改状态
tid = tasks[0]["id"]
r = must(c.patch(f"/v1/tasks/{tid}", headers=H, json={"status": "done"}), "update")
assert r.json()["status"] == "done"
print(f"  任务 #{tid} 改为 done ✓")

# 5. Agent 工具：check_deadlines / search / stats
print("\n=== 5. Agent 工具 ===")
async def call_tools():
    async with AsyncSessionLocal() as db:
        res = await db.execute(select(Tenant).limit(1))
        tenant = res.scalar_one()
        deadlines = json.loads(await agent_mod._check_deadlines(db, tenant, days_ahead=365))
        stats = json.loads(await agent_mod._get_stats(db, tenant))
        meetings = json.loads(await agent_mod._search_meetings(db, tenant, keyword="Q3"))
        return deadlines, stats, meetings

dl, st, ms = asyncio.run(call_tools())
print(f"  check_deadlines: {dl['summary']}")
print(f"  stats: {st['meetings_total']} 会议, {st['tasks_total']} 任务, 完成率 {st['completion_rate']}%")
print(f"  search 'Q3': {len(ms['meetings'])} 条结果")
assert ms["meetings"][0]["title"] == "Q3 周会"

prepared = json.loads(asyncio.run(agent_mod._prepare_student_item(
    kind="interview",
    title="产品经理一面",
    date_time="2026-06-22 15:00",
    company="字节跳动",
    job_title="产品经理",
    stage="一面",
    location="线上",
)))
assert prepared["action"] == "confirm_student_item"
assert prepared["payload"]["student_kind"] == "interview"
missing = json.loads(asyncio.run(agent_mod._prepare_student_item(
    kind="assignment",
    title="Problem Set 2",
    date_time="2026-06-23",
)))
assert missing["needs_more_info"] and "课程名" in missing["missing_fields"]
print("  prepare_student_item 待确认协议 ✓")

async def call_task_edit_tools():
    async with AsyncSessionLocal() as db:
        res = await db.execute(select(Tenant).limit(1))
        tenant = res.scalar_one()
        created = json.loads(await agent_mod._create_task(
            db, tenant, content="补读方法章节", scene="student", student_kind="research_reading"
        ))
        updated = json.loads(await agent_mod._update_task(
            db, tenant, task_id=created["task_id"], content="补读方法与数据章节",
            notes="当前问题：方法假设不清\n改进动作：补读并摘证据",
            student_kind="research_writing", status="in_progress"
        ))
        deleted = json.loads(await agent_mod._delete_task(db, tenant, task_id=created["task_id"]))
        return created, updated, deleted

created_tool, updated_tool, deleted_tool = asyncio.run(call_task_edit_tools())
assert created_tool["student_kind"] == "research_reading"
assert updated_tool["student_kind"] == "research_writing" and updated_tool["status"] == "in_progress"
assert deleted_tool["success"] is True
print("  Agent 任务修改 / 删除工具 ✓")

# 6. /v1/agent/chat 接口形态（mock 完整 ReAct 不容易，先验证接口本身）
print("\n=== 6. Agent Chat 接口 ===")
# 替换 run_agent 为 mock
seen_agent_scenario = {}
async def mock_run_agent(message, db, tenant, conversation_history=None, scenario=None):
    seen_agent_scenario["scenario"] = scenario
    return {"reply": "Mock response", "tool_calls": [], "thinking": []}
import app.routers.agent as agent_router
agent_router.run_agent = mock_run_agent
import app.routers.coze as coze_router
coze_router.run_agent = mock_run_agent

r = must(c.post("/v1/agent/chat", headers=H, json={"message": "你好", "scenario": "research"}), "agent")
assert seen_agent_scenario["scenario"] == "research"
print(f"  reply: {r.json()['reply']}")

r = must(c.post("/v1/coze/agent", headers=H, json={"query": "查一下待办", "user_id": "u1"}), "coze agent")
assert r.json()["answer"] == "Mock response"
assert r.json()["data"]["user_id"] == "u1"
print("  coze: answer/data ✓")

seen_stream_scenario = {}
async def mock_run_agent_events(message, db, tenant, conversation_history=None, scenario=None):
    seen_stream_scenario["scenario"] = scenario
    yield {"event": "thinking", "data": {"thought": "先理解问题"}}
    yield {"event": "tool_start", "data": {"name": "get_stats", "args": {}}}
    yield {"event": "tool_result", "data": {"name": "get_stats", "result": "{}"}}
    yield {"event": "final", "data": {"reply": "Stream response", "tool_calls": [], "thinking": ["先理解问题"]}}
agent_router.run_agent_events = mock_run_agent_events

with c.stream("POST", "/v1/agent/chat/stream", headers=H, json={"message": "你好", "scenario": "interview"}) as sr:
    body = "".join(sr.iter_text())
assert seen_stream_scenario["scenario"] == "interview"
assert "event: thinking" in body
assert "event: tool_start" in body
assert "event: final" in body
assert "Stream response" in body
print("  stream: thinking/tool/final ✓")

# 聊天历史接口
r = must(c.post("/v1/chat/sessions", headers=H, json={"title": "测试历史"}), "create chat session")
sid = r.json()["id"]
must(c.post(f"/v1/chat/sessions/{sid}/messages", headers=H,
            json={"role": "user", "content": "第一条消息"}), "append user msg")
must(c.post(f"/v1/chat/sessions/{sid}/messages", headers=H,
            json={"role": "assistant", "content": "回答", "meta": {"meeting_id": 1}}), "append ai msg")
r = must(c.get("/v1/chat/sessions", headers=H), "list chat sessions")
assert any(s["id"] == sid and s["message_count"] == 2 for s in r.json())
r = must(c.get(f"/v1/chat/sessions/{sid}/messages", headers=H), "list chat messages")
assert len(r.json()) == 2 and r.json()[1]["meta"]["meeting_id"] == 1
print("  history: session/messages ✓")

# 7. OpenAPI 含新接口
print("\n=== 7. OpenAPI ===")
spec = c.get("/openapi.json").json()
endpoints = list(spec["paths"].keys())
needed = ["/v1/agent/chat", "/v1/agent/chat/stream", "/v1/coze/agent", "/v1/mvp/text", "/v1/mvp/audio", "/v1/reports/pptx", "/v1/office/generate", "/v1/office/generate/link", "/v1/office/download/{file_id}", "/v1/office/generate/upload", "/v1/office/batch", "/v1/office/agent/spec", "/v1/office/agent/generate", "/v1/office/agent/link", "/v1/office/agent/batch", "/v1/chat/sessions", "/v1/chat/sessions/{session_id}/messages", "/v1/knowledge", "/v1/meetings", "/v1/meetings/{meeting_id}", "/v1/tasks", "/v1/tasks/{task_id}", "/v1/upload"]
for ep in needed:
    assert ep in endpoints, f"缺接口 {ep}"
print(f"  所有接口齐全: {[e for e in endpoints if '/v1/' in e]}")

# 8. /v1/upload 上传测试
print("\n=== 8. 上传接口 ===")
from app.routers import upload as upload_router
upload_router.UPLOAD_DIR = "/private/tmp/huiyi_v5_agent_uploads"
os.makedirs(upload_router.UPLOAD_DIR, exist_ok=True)
fake_audio = b"FAKE_WEBM_BYTES" * 100  # 假音频
files = {"file": ("test.webm", fake_audio, "audio/webm")}
data = {"title": "测试录音", "scenario": "meeting"}
r = c.post("/v1/upload", headers=H, files=files, data=data)
assert r.status_code == 200, f"upload: {r.status_code} {r.text}"
u = r.json()
print(f"  file_id: {u['file_id']}")
print(f"  audio_url: {u['audio_url'][:60]}...")
print(f"  size_bytes: {u['size_bytes']}")
assert u["parts_count"] == 1
assert u["audio_urls"] == [u["audio_url"]]
assert u["meeting_id"]

r = must(c.get(f"/v1/meetings/{u['meeting_id']}", headers=H), "pending upload meeting")
pending_detail = r.json()
assert pending_detail["status"] == "pending"
print(f"  上传后生成待处理记录 #{u['meeting_id']} ✓")

# 拿这个 audio_url 去访问应该 200
import re
m = re.search(r'/v1/upload/(\S+)', u['audio_url'])
relpath = u['audio_url'].split('/', 3)[3]  # 'v1/upload/xxx?...'
r = c.get("/" + relpath)
assert r.status_code == 200, f"audio fetch: {r.status_code}"
print(f"  签名 URL 可正常访问 ✓")

# 篡改签名
bad = u['audio_url'].replace('sig=', 'sig=BADDD').split('/', 3)[3]
r = c.get("/" + bad)
assert r.status_code == 403
print(f"  错误签名 → 403 ✓")

r = must(c.post("/v1/mvp/audio", headers=H, json={
    "title": u["title"],
    "meeting_id": u["meeting_id"],
    "audio_url": u["audio_url"],
    "scenario": "meeting",
}), "process uploaded pending meeting")
processed_upload = r.json()
assert processed_upload["meeting_id"] == u["meeting_id"]
r = must(c.get(f"/v1/meetings/{u['meeting_id']}", headers=H), "processed upload meeting")
assert r.json()["status"] == "completed"
print("  待处理记录可被同一条更新为已完成 ✓")

# 长音频切片：mock ffprobe/ffmpeg 包装函数，不依赖本机安装
old_threshold = upload_router.settings.AUDIO_SPLIT_THRESHOLD_SECONDS
upload_router.settings.AUDIO_SPLIT_THRESHOLD_SECONDS = 0
upload_router._probe_duration_seconds = lambda path: 2400.0
def fake_split(path, tenant_dir, file_id, ext):
    stem = file_id.rsplit(".", 1)[0]
    names = [f"{stem}_part000{ext}", f"{stem}_part001{ext}"]
    for name in names:
        with open(os.path.join(tenant_dir, name), "wb") as f:
            f.write(b"PART")
    return names
upload_router._split_audio_file = fake_split

r = c.post("/v1/upload", headers=H, files=files, data=data)
assert r.status_code == 200, f"upload split: {r.status_code} {r.text}"
split_u = r.json()
assert split_u["parts_count"] == 2
assert len(split_u["audio_urls"]) == 2
assert split_u["duration_seconds"] == 2400.0
upload_router.settings.AUDIO_SPLIT_THRESHOLD_SECONDS = old_threshold
print(f"  长音频切片 URL: {split_u['parts_count']} 段 ✓")

# S3/OSS 兼容存储：mock client，不依赖真实云账号
class FakeS3Client:
    uploaded = []

    def upload_file(self, path, bucket, key, ExtraArgs=None):
        assert os.path.exists(path)
        self.uploaded.append((bucket, key, ExtraArgs or {}))

    def generate_presigned_url(self, operation, Params, ExpiresIn):
        assert operation == "get_object"
        return f"https://signed.example/{Params['Bucket']}/{Params['Key']}?ttl={ExpiresIn}"

old_backend = upload_router.settings.STORAGE_BACKEND
old_bucket = upload_router.settings.S3_BUCKET
old_access = upload_router.settings.S3_ACCESS_KEY_ID
old_secret = upload_router.settings.S3_SECRET_ACCESS_KEY
old_s3_client = upload_router._s3_client
upload_router.settings.STORAGE_BACKEND = "s3"
upload_router.settings.S3_BUCKET = "huiyi-test"
upload_router.settings.S3_ACCESS_KEY_ID = "ak"
upload_router.settings.S3_SECRET_ACCESS_KEY = "sk"
upload_router._s3_client = lambda: FakeS3Client()
r = c.post("/v1/upload", headers=H, files=files, data=data)
assert r.status_code == 200, f"upload s3: {r.status_code} {r.text}"
s3_u = r.json()
assert s3_u["audio_url"].startswith("https://signed.example/huiyi-test/uploads/t")
assert FakeS3Client.uploaded and FakeS3Client.uploaded[-1][0] == "huiyi-test"
upload_router.settings.STORAGE_BACKEND = old_backend
upload_router.settings.S3_BUCKET = old_bucket
upload_router.settings.S3_ACCESS_KEY_ID = old_access
upload_router.settings.S3_SECRET_ACCESS_KEY = old_secret
upload_router._s3_client = old_s3_client
print("  S3/OSS 兼容上传 URL ✓")

# 9. 导出测试
print("\n=== 9. 导出 ===")
mid = 1
r = must(c.get(f"/v1/meetings/{mid}/export?format=md", headers=H), "export md")
assert "# Q3 周会" in r.text or "Q3 周会" in r.text
print(f"  md: {len(r.text)} 字符 ✓")

r = c.get(f"/v1/meetings/{mid}/export?format=docx", headers=H)
assert r.status_code == 200, f"docx: {r.status_code}"
assert len(r.content) > 1000
print(f"  docx: {len(r.content)} bytes ✓")

r = must(c.get(f"/v1/meetings/{mid}/export?format=anki", headers=H), "export anki")
assert "\t" in r.text
print(f"  anki: {len(r.text)} 字符 ✓")

# 10. PWA 资源
print("\n=== 10. PWA ===")
r = must(c.get("/static/manifest.json"), "manifest")
import json as _json
mani = _json.loads(r.text)
assert mani["name"] == "会意 · 智能笔记"
print(f"  manifest.json ✓ (name={mani['name']})")

r = must(c.get("/static/sw.js"), "sw")
assert "huiyi" in r.text
print(f"  sw.js ✓ ({len(r.text)} 字符)")

r = must(c.get("/static/icon-192.png"), "icon")
assert r.headers.get("content-type", "").startswith("image/")
print(f"  icon-192.png ✓ ({len(r.content)} bytes)")

print("\n🎉 全部 m2/m3/m4 测试通过\n")
