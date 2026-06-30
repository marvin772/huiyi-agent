"""端到端测试：API Key 鉴权 + 转写（mock 阿里云）+ 总结（mock DeepSeek）"""
import os, sys, asyncio, json
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ['DATABASE_URL'] = 'sqlite+aiosqlite:////tmp/huiyi_v5_test.db'
os.environ['DASHSCOPE_API_KEY'] = 'mock-key'
os.environ['DEEPSEEK_API_KEY'] = 'mock-key'
os.environ['RECORD_ENGINE'] = 'legacy'
os.environ['STORAGE_BACKEND'] = 'local'

# 清掉旧 db
try: os.remove('/tmp/huiyi_v5_test.db')
except: pass

from fastapi.testclient import TestClient
from app.main import app
from app.db import engine, Base, AsyncSessionLocal
from app.auth import bootstrap_tenant_and_key
from app import services
from app.routers import asr as asr_router
from app.routers import summary as summary_router


# 建表
async def init():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
asyncio.run(init())

# 创建测试租户和 key
async def make_key():
    async with AsyncSessionLocal() as db:
        _, key = await bootstrap_tenant_and_key(db, name="测试", contact_email="t@x.com")
        return key.key
api_key = asyncio.run(make_key())
print(f"测试 API Key: {api_key[:24]}...")

c = TestClient(app)


def must(r, msg):
    assert r.status_code < 400, f'{msg}: {r.status_code} {r.text}'
    return r


# 1. 健康检查 + 鉴权
print("\n=== 1. 鉴权测试 ===")
r = c.get("/health"); print(f"/health: {r.status_code} {r.json()}")
r = c.get("/status"); assert r.status_code == 200, f"/status 应 200, 实际 {r.status_code}"
status_json = r.json()
assert "mock_ai" in status_json
assert status_json["storage"]["backend"] in ("local", "s3")
print(f"/status: mock_ai={status_json['mock_ai']}, storage={status_json['storage']['backend']} ✓")
r = c.get("/metrics"); assert r.status_code == 200 and "huiyi_request_total" in r.text
print("/metrics ✓")
r = c.get("/ready"); assert r.status_code == 200, f"/ready 应 200, 实际 {r.status_code} {r.text}"
print(f"/ready: {r.status_code} {r.json()['status']} ✓")
r = c.post("/v1/asr", json={"audio_url":"https://x.com/a.mp3"})
assert r.status_code == 401, f"无 token 应 401, 实际 {r.status_code}"
print(f"无 token → 401 ✓")
r = c.post("/v1/asr", headers={"Authorization":"Bearer wrong"}, json={"audio_url":"https://x.com/a.mp3"})
assert r.status_code == 401, f"错 token 应 401, 实际 {r.status_code}"
print(f"错 token → 401 ✓")

H = {"Authorization": f"Bearer {api_key}"}

# 2. Mock 阿里云 ASR
print("\n=== 2. ASR 转写测试 ===")
async def mock_transcribe(self, audio_url, language="zh"):
    await asyncio.sleep(0.05)
    return {
        "transcript": "今天我们讨论 v5 上线计划。张三：周三上线吧。李四：周五更稳。",
        "duration_seconds": 122.5,
        "segments": [
            {"start": 0.0, "end": 5.2, "text": "今天我们讨论 v5 上线计划。"},
            {"start": 5.2, "end": 10.8, "text": "张三：周三上线吧。"},
            {"start": 10.8, "end": 16.3, "text": "李四：周五更稳。"},
        ],
    }
from app.services import asr_aliyun
asr_aliyun.AliyunAsrProvider.transcribe = mock_transcribe
async def mock_transcribe_batch(self, audio_urls, language="zh"):
    return {
        "transcript": "\n".join([f"第{i+1}段内容" for i, _ in enumerate(audio_urls)]),
        "duration_seconds": 60.0 * len(audio_urls),
        "segments": [
            {"start": i * 60.0, "end": i * 60.0 + 10.0, "text": f"第{i+1}段内容"}
            for i, _ in enumerate(audio_urls)
        ],
        "parts_count": len(audio_urls),
    }
asr_aliyun.AliyunAsrProvider.transcribe_batch = mock_transcribe_batch
asr_aliyun.aliyun_asr.api_key = "mock"  # 让 is_available() = True

r = must(c.post("/v1/asr", headers=H, json={"audio_url":"https://x.com/test.mp3","language":"zh"}), "submit asr")
data = r.json()
print(f"提交转写: {r.status_code}, task_id={data['task_id']}, status={data['status']}")
task_id = data['task_id']
assert data['status'] in ('queued','running','succeeded')

# 等后台任务跑完（BackgroundTasks 在 TestClient 中是同步执行的）
import time; time.sleep(0.5)

r = must(c.get(f"/v1/asr/{task_id}", headers=H), "poll asr")
data = r.json()
print(f"查询结果: status={data['status']}")
if data['status'] == 'succeeded':
    print(f"  transcript: {data['result']['transcript'][:30]}...")
    print(f"  duration: {data['result']['duration_seconds']}s")
    print(f"  segments: {len(data['result']['segments'])} 句")
assert data['status'] == 'succeeded', f"应成功，实际 {data['status']}, err: {data.get('error_message')}"

# 多 URL 切片转写
r = must(c.post("/v1/asr", headers=H, json={
    "audio_urls": ["https://x.com/part1.mp3", "https://x.com/part2.mp3"],
    "language": "zh",
}), "submit batch asr")
batch_task_id = r.json()["task_id"]
time.sleep(0.5)
r = must(c.get(f"/v1/asr/{batch_task_id}", headers=H), "poll batch asr")
batch = r.json()
assert batch["status"] == "succeeded"
assert batch["result"]["parts_count"] == 2
assert "第1段内容" in batch["result"]["transcript"]
print("多 URL 转写拼接 ✓")

# audio_url / audio_urls 必须二选一
r = c.post("/v1/asr", headers=H, json={
    "audio_url": "https://x.com/a.mp3",
    "audio_urls": ["https://x.com/b.mp3"],
})
assert r.status_code == 422, f"双输入应 422, 实际 {r.status_code}"
print("audio_url/audio_urls 二选一校验 ✓")

# 3. 跨租户隔离
print("\n=== 3. 租户隔离测试 ===")
async def another_key():
    async with AsyncSessionLocal() as db:
        _, k = await bootstrap_tenant_and_key(db, name="他人", contact_email="o@x.com")
        return k.key
other_key = asyncio.run(another_key())
r = c.get(f"/v1/asr/{task_id}", headers={"Authorization": f"Bearer {other_key}"})
assert r.status_code == 403, f"跨租户应 403, 实际 {r.status_code}"
print(f"他人查我的任务 → 403 ✓")

r = c.get(f"/v1/asr/{batch_task_id}", headers={"Authorization": f"Bearer {other_key}"})
assert r.status_code == 403, f"跨租户 batch 应 403, 实际 {r.status_code}"
print(f"他人查我的切片任务 → 403 ✓")

# 基础限流
from app import auth as auth_mod
old_limit = auth_mod.settings.RATE_LIMIT_PER_MINUTE
auth_mod.settings.RATE_LIMIT_PER_MINUTE = 1
auth_mod._RATE_BUCKETS.clear()
r = c.get("/v1/meetings", headers={"Authorization": f"Bearer {other_key}"})
assert r.status_code == 200
r = c.get("/v1/meetings", headers={"Authorization": f"Bearer {other_key}"})
assert r.status_code == 429, f"超限应 429, 实际 {r.status_code}"
auth_mod.settings.RATE_LIMIT_PER_MINUTE = old_limit
auth_mod._RATE_BUCKETS.clear()
print("API Key 每分钟限流 → 429 ✓")

# 4. Mock DeepSeek summary
print("\n=== 4. 总结测试 ===")
from app.services import llm_deepseek
async def mock_summarize(self, transcript, language="zh", custom_instructions=None):
    return {
        "conclusion": "团队决定下周三上线 v5，但必须先完成压测。",
        "key_decisions": ["v5 上线时间定为周三", "上线前必须完成压测"],
        "tasks": [
            {"content": "完成压测脚本", "assignee": "张三", "due_date": "2026-06-15", "priority": "high"},
            {"content": "准备发布稿", "assignee": "李四", "due_date": None, "priority": "medium"},
        ],
        "timeline": [{"time": "14:00", "event": "讨论上线时间", "description": "张三提议周三，李四提议周五"}],
        "next_steps": "本周内完成压测并发布",
        "structure_chart": {"label": "v5 上线讨论", "children": []},
        "tokens_used": 1234,
    }
llm_deepseek.DeepSeekProvider.summarize = mock_summarize
llm_deepseek.deepseek.api_key = "mock"  # 让 is_available() = True

# 用 transcript 直接传
r = must(c.post("/v1/summary", headers=H, json={"transcript":"今天讨论 v5 上线..."}), "summary by text")
s = r.json()
print(f"直接传文字: conclusion={s['conclusion'][:30]}...")
print(f"  tasks: {len(s['tasks'])} 项")
print(f"  decisions: {s['key_decisions']}")
print(f"  tokens_used: {s['tokens_used']}")

# 用 asr_task_id
r = must(c.post("/v1/summary", headers=H, json={"asr_task_id": task_id}), "summary by asr_id")
s = r.json()
print(f"用 asr_task_id: conclusion={s['conclusion'][:30]}...")

# 总结跨租户
r = c.post("/v1/summary", headers={"Authorization": f"Bearer {other_key}"},
           json={"asr_task_id": task_id})
assert r.status_code == 403, f"跨租户总结应 403, 实际 {r.status_code}"
print(f"他人总结我的转写 → 403 ✓")

# 5. 错误输入
print("\n=== 5. 错误处理 ===")
r = c.post("/v1/summary", headers=H, json={})
assert r.status_code == 400, f"空入参应 400, 实际 {r.status_code}"
print(f"空入参 → 400 ✓")

r = c.post("/v1/summary", headers=H, json={"asr_task_id": "asr_nonexistent"})
assert r.status_code == 404, f"不存在 task → 404, 实际 {r.status_code}"
print(f"不存在 task → 404 ✓")

# 大文本
r = c.post("/v1/summary", headers=H, json={"transcript": "啊" * 70000})
assert r.status_code == 400, f"过长应 400, 实际 {r.status_code}"
print(f"过长文本 → 400 ✓")

# 6. Schema 字段
print("\n=== 6. OpenAPI Schema ===")
r = must(c.get("/openapi.json"), "openapi")
spec = r.json()
paths = spec['paths']
expected = ["/v1/asr", "/v1/asr/{task_id}", "/v1/summary", "/health", "/status", "/metrics", "/"]
for p in expected:
    assert p in paths, f"缺接口: {p}"
print(f"OpenAPI 接口齐全: {list(paths.keys())}")

print("\n🎉 全部 e2e 测试通过\n")
