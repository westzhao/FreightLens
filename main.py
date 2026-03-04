import asyncio
import base64
import json
import logging
import os
import re
import secrets
import time

from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from openai import OpenAI

load_dotenv()

# ── 日志配置 ──────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("huoyun-pic")

# ── 认证配置 ──────────────────────────────────────────────
AUTH_USERNAME = os.getenv("AUTH_USERNAME")
AUTH_PASSWORD = os.getenv("AUTH_PASSWORD")
if not AUTH_USERNAME or not AUTH_PASSWORD:
    logger.warning("未配置 AUTH_USERNAME 或 AUTH_PASSWORD，请在 .env 文件中设置")

# 存储有效 token（进程内存，重启失效）
# key: token, value: 创建时间戳
_valid_tokens: dict[str, float] = {}
TOKEN_EXPIRE_SECONDS = 3600  # 1小时过期

# 登录速率限制（防暴力破解）
_login_attempts: dict[str, list[float]] = {}  # key: IP, value: 失败时间戳列表
LOGIN_MAX_ATTEMPTS = 5  # 窗口期内最大失败次数
LOGIN_WINDOW_SECONDS = 300  # 5分钟窗口期

MAX_FILE_SIZE = 10 * 1024 * 1024  # 10MB


def _cleanup_expired_tokens():
    """清理过期 token"""
    now = time.time()
    expired = [t for t, ts in _valid_tokens.items() if now - ts > TOKEN_EXPIRE_SECONDS]
    for t in expired:
        del _valid_tokens[t]

# ── 厂商配置 ──────────────────────────────────────────────

PROVIDERS = {
    "aliyun": {
        "name": "阿里云·通义千问VL",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "model": "qwen-vl-max",
        "api_key": os.getenv("ALIYUN_API_KEY", ""),
    },
    "tencent": {
        "name": "腾讯云·混元Vision",
        "base_url": "https://api.hunyuan.cloud.tencent.com/v1",
        "model": "hunyuan-turbos-vision",
        "api_key": os.getenv("TENCENT_API_KEY", ""),
    },
    "volcengine_vision": {
        "name": "火山·豆包Vision-32k",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "model": os.getenv("VOLCENGINE_MODEL", "doubao-1-5-vision-pro-32k-250115"),
        "api_key": os.getenv("VOLCENGINE_API_KEY", ""),
    },
}

PHOTO_TYPE_LABELS = {
    "full_open": "全开门",
    "loading": "装货一半",
    "half_closed": "半关门",
    "full_closed": "全关门",
    "seal_closeup": "上锁",
}

TRANSPORT_MODE_LABELS = {
    "waterway": "水路",
    "railway": "铁路",
}


# ── Prompt 构建 ───────────────────────────────────────────

def build_prompt(photo_type: str, transport_mode: str, custom_prompt: str = "") -> str:
    photo_label = PHOTO_TYPE_LABELS.get(photo_type, photo_type)
    transport_label = TRANSPORT_MODE_LABELS.get(transport_mode, transport_mode)

    sections = []

    sections.append(f"""你是一个货运照片审核系统。请根据以下规则审核这张照片。

## 照片信息
- 照片类型：{photo_label}
- 运输方式：{transport_label}

## 审核规则

### 必查项（所有照片）
1. 【图片质量】照片是否清晰？是否存在严重模糊、过曝、逆光、遮挡导致无法辨认关键信息的问题？""")

    if photo_type == "half_closed":
        sections.append("""
### 按照片类型检查（半关门）
2. 【门状态】这是"半关门"照片，集装箱应有一扇门已关闭、另一扇门仍打开或半开。请确认照片是否符合"半关门"状态。
3. 【集装箱门信息】门上的文字和数字（箱号、规格参数等）是否清晰可读？请识别出箱号。
4. 【车牌】照片中是否包含车牌？车牌号是否完整、清晰可读？请识别出车牌号。
5. 【铅封/铁丝】铁丝用于固定集装箱柜门，一般安装在集装箱插销位置。请检查：铁丝是否在照片中清晰可见？铁丝是否正确穿过插销位置？铁丝状态是否完好（未剪断、未破损）？如有铅封编号请识别。""")

    elif photo_type == "full_closed":
        sections.append("""
### 按照片类型检查（全关门）
2. 【门关闭状态】这是"全关门"照片，集装箱必须左右两扇门都完全关闭。请仔细检查：左侧门是否完全关闭到位？右侧门是否完全关闭到位？两扇门之间是否有缝隙？如果任何一扇门未完全关闭（如半开、微开、有明显缝隙），则审核不通过。
3. 【集装箱门信息】门上的文字和数字（箱号、规格参数等）是否清晰可读？请识别出箱号。
4. 【车牌】照片中是否包含车牌？车牌号是否完整、清晰可读？请识别出车牌号。
5. 【铅封/铁丝】铁丝用于固定集装箱柜门，一般安装在集装箱插销位置。请检查：铁丝是否在照片中清晰可见？铁丝是否正确穿过插销位置？铁丝状态是否完好（未剪断、未破损）？如有铅封编号请识别。""")

    elif photo_type == "full_open":
        sections.append("""
### 按照片类型检查（全开门）
2. 【车牌】照片中是否包含车牌？车牌号是否完整、清晰可读？请识别出车牌号。""")

    elif photo_type == "seal_closeup":
        sections.append("""
### 按照片类型检查（上锁）
2. 【上锁】上锁情况在照片中清晰可见？是否能看到锁扣已经锁死？锁体状态是否完好（未剪断、未破损）？如有编号请识别。""")

    elif photo_type == "loading":
        sections.append("""
### 按照片类型检查（装货一半）
2. 【装载情况】是否能看到正在装货的场景？""")

    if custom_prompt and custom_prompt.strip():
        sections.append(f"""
### 额外审核要求
{custom_prompt.strip()}""")

    sections.append("""
## 输出格式

请严格以 JSON 格式输出，不要输出其他内容：

```json
{
  "pass": true或false,
  "image_quality": {
    "clear": true或false,
    "issues": ["问题列表，没有则为空数组"]
  },
  "plate": {
    "visible": true或false,
    "clear": true或false,
    "number": "识别到的车牌号，未识别到则为null"
  },
  "container_info": {
    "visible": true或false,
    "clear": true或false,
    "container_number": "识别到的箱号，未识别到则为null"
  },
  "seal": {
    "visible": true或false,
    "intact": true或false,
    "seal_number": "识别到的铅封编号，未识别到则为null",
    "description": "铅封状态描述"
  },
  "reject_reasons": ["不通过的原因列表，通过则为空数组"],
  "suggestion": "给司机的重拍建议，通过则为null"
}
```""")

    return "\n".join(sections)


# ── 单厂商调用 ─────────────────────────────────────────────

# 缓存 OpenAI 客户端实例，复用连接池
_provider_clients: dict[str, OpenAI] = {}


def _get_client(provider_key: str) -> OpenAI:
    """获取或创建 OpenAI 客户端（复用连接池）"""
    if provider_key not in _provider_clients:
        config = PROVIDERS[provider_key]
        _provider_clients[provider_key] = OpenAI(
            api_key=config["api_key"], base_url=config["base_url"]
        )
    return _provider_clients[provider_key]


def call_provider(provider_key: str, b64_image: str, prompt: str) -> dict:
    config = PROVIDERS[provider_key]
    if not config["api_key"]:
        logger.warning("[%s] 未配置 API Key，跳过调用", config["name"])
        return {"error": f"{config['name']} 未配置 API Key", "provider": provider_key}

    start_time = time.time()
    try:
        client = _get_client(provider_key)
        response = client.chat.completions.create(
            model=config["model"],
            messages=[{
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64_image}"}},
                    {"type": "text", "text": prompt},
                ],
            }],
            temperature=0,
            timeout=30,
        )
        elapsed = round(time.time() - start_time, 2)
        raw = response.choices[0].message.content
        usage = {
            "prompt_tokens": response.usage.prompt_tokens,
            "completion_tokens": response.usage.completion_tokens,
            "total_tokens": response.usage.total_tokens,
        } if response.usage else None

        # 记录调用日志：厂商、模型、tokens、耗时
        if usage:
            logger.info(
                "[%s] 模型=%s | 耗时=%.2fs | 输入tokens=%d | 输出tokens=%d | 总tokens=%d",
                config["name"], config["model"], elapsed,
                usage["prompt_tokens"], usage["completion_tokens"], usage["total_tokens"],
            )
        else:
            logger.info(
                "[%s] 模型=%s | 耗时=%.2fs | tokens信息不可用",
                config["name"], config["model"], elapsed,
            )

        # 尝试从 markdown code block 中提取 JSON
        json_match = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw)
        json_str = json_match.group(1).strip() if json_match else raw.strip()

        try:
            result = json.loads(json_str)
        except json.JSONDecodeError:
            result = {"raw_response": raw, "parse_error": "无法解析为JSON"}

        return {
            "provider": provider_key,
            "provider_name": config["name"],
            "model": config["model"],
            "result": result,
            "raw": raw,
            "usage": usage,
            "elapsed_seconds": elapsed,
        }
    except Exception as e:
        elapsed = round(time.time() - start_time, 2)
        logger.error(
            "[%s] 模型=%s | 调用失败 | 耗时=%.2fs | 错误=%s",
            config["name"], config["model"], elapsed, str(e),
        )
        return {
            "provider": provider_key,
            "provider_name": config["name"],
            "model": config["model"],
            "error": str(e),
            "elapsed_seconds": elapsed,
        }


# ── FastAPI App ────────────────────────────────────────────

app = FastAPI(title="货运照片AI审核-效果对比")


def verify_token(authorization: str | None) -> None:
    """验证 Bearer token"""
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="未登录")
    token = authorization.split(" ", 1)[1]
    _cleanup_expired_tokens()
    if token not in _valid_tokens:
        raise HTTPException(status_code=401, detail="登录已失效，请重新登录")


def _check_login_rate_limit(client_ip: str):
    """检查登录速率限制，超限则拒绝"""
    now = time.time()
    attempts = _login_attempts.get(client_ip, [])
    # 清除窗口外的记录
    attempts = [t for t in attempts if now - t < LOGIN_WINDOW_SECONDS]
    _login_attempts[client_ip] = attempts
    if len(attempts) >= LOGIN_MAX_ATTEMPTS:
        raise HTTPException(
            status_code=429,
            detail=f"登录失败次数过多，请 {LOGIN_WINDOW_SECONDS // 60} 分钟后再试",
        )


def _record_login_failure(client_ip: str):
    """记录登录失败"""
    _login_attempts.setdefault(client_ip, []).append(time.time())


@app.post("/api/login")
async def login(request: Request, username: str = Form(...), password: str = Form(...)):
    client_ip = request.client.host if request.client else "unknown"
    _check_login_rate_limit(client_ip)

    if not AUTH_USERNAME or not AUTH_PASSWORD:
        raise HTTPException(status_code=500, detail="服务端未配置登录账号，请检查 .env 文件")
    if username == AUTH_USERNAME and password == AUTH_PASSWORD:
        # 登录成功，清除该 IP 的失败记录
        _login_attempts.pop(client_ip, None)
        _cleanup_expired_tokens()
        # 限制最大活跃 token 数，防止内存泄漏
        if len(_valid_tokens) >= 100:
            oldest = min(_valid_tokens, key=_valid_tokens.get)
            del _valid_tokens[oldest]
        token = secrets.token_hex(32)
        _valid_tokens[token] = time.time()
        return {"token": token}
    _record_login_failure(client_ip)
    raise HTTPException(status_code=401, detail="用户名或密码错误")


ALLOWED_MIME_TYPES = {"image/jpeg", "image/png"}
MAX_CUSTOM_PROMPT_LENGTH = 500


@app.post("/api/check")
async def check_photo(
    file: UploadFile = File(...),
    photo_type: str = Form(...),
    transport_mode: str = Form(...),
    providers: str = Form("aliyun,tencent,volcengine_vision"),
    custom_prompt: str = Form(""),
    authorization: str | None = Header(None),
):
    verify_token(authorization)

    # 输入参数白名单校验
    if photo_type not in PHOTO_TYPE_LABELS:
        raise HTTPException(status_code=400, detail=f"非法照片类型: {photo_type}")
    if transport_mode not in TRANSPORT_MODE_LABELS:
        raise HTTPException(status_code=400, detail=f"非法运输方式: {transport_mode}")

    # 文件 MIME 类型校验
    if file.content_type not in ALLOWED_MIME_TYPES:
        raise HTTPException(status_code=400, detail=f"仅支持 JPEG/PNG 格式，当前: {file.content_type}")

    # 自定义 prompt 长度限制
    if len(custom_prompt) > MAX_CUSTOM_PROMPT_LENGTH:
        raise HTTPException(status_code=400, detail=f"额外审核需求不能超过 {MAX_CUSTOM_PROMPT_LENGTH} 字")

    image_bytes = await file.read()
    if len(image_bytes) > MAX_FILE_SIZE:
        raise HTTPException(status_code=413, detail=f"文件过大，最大允许 {MAX_FILE_SIZE // 1024 // 1024}MB")
    b64 = base64.standard_b64encode(image_bytes).decode()
    prompt = build_prompt(photo_type, transport_mode, custom_prompt)
    selected = [p.strip() for p in providers.split(",") if p.strip() in PROVIDERS]

    image_size_kb = round(len(image_bytes) / 1024, 1)
    logger.info(
        "收到审核请求 | 照片类型=%s | 运输方式=%s | 图片大小=%.1fKB | 厂商=%s",
        PHOTO_TYPE_LABELS.get(photo_type, photo_type),
        TRANSPORT_MODE_LABELS.get(transport_mode, transport_mode),
        image_size_kb,
        ",".join(selected),
    )

    photo_type_label = PHOTO_TYPE_LABELS.get(photo_type, photo_type)
    transport_mode_label = TRANSPORT_MODE_LABELS.get(transport_mode, transport_mode)

    async def event_generator():
        # 先发送元信息（prompt 等）
        meta = {
            "type": "meta",
            "photo_type": photo_type_label,
            "transport_mode": transport_mode_label,
            "prompt": prompt,
            "providers": selected,
        }
        yield f"data: {json.dumps(meta, ensure_ascii=False)}\n\n"

        total_start = time.time()
        loop = asyncio.get_running_loop()

        # 使用 asyncio.as_completed 风格：为每个 provider 创建独立 task
        futures = {
            key: loop.run_in_executor(None, call_provider, key, b64, prompt)
            for key in selected
        }

        total_tokens_all = 0
        for coro in asyncio.as_completed(list(futures.values())):
            result = await coro
            result["type"] = "result"
            if isinstance(result, dict) and result.get("usage"):
                total_tokens_all += result["usage"].get("total_tokens", 0)
            yield f"data: {json.dumps(result, ensure_ascii=False)}\n\n"

        total_elapsed = round(time.time() - total_start, 2)
        logger.info(
            "审核完成 | 总耗时=%.2fs | 厂商数=%d | 总tokens=%d",
            total_elapsed, len(selected), total_tokens_all,
        )

        # 发送完成事件
        done = {
            "type": "done",
            "total_elapsed": total_elapsed,
            "total_tokens": total_tokens_all,
        }
        yield f"data: {json.dumps(done, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/retry")
async def retry_provider(
    file: UploadFile = File(...),
    photo_type: str = Form(...),
    transport_mode: str = Form(...),
    provider: str = Form(...),
    custom_prompt: str = Form(""),
    authorization: str | None = Header(None),
):
    """单个厂商重试接口"""
    verify_token(authorization)
    if provider not in PROVIDERS:
        raise HTTPException(status_code=400, detail=f"未知厂商: {provider}")

    # 输入参数白名单校验
    if photo_type not in PHOTO_TYPE_LABELS:
        raise HTTPException(status_code=400, detail=f"非法照片类型: {photo_type}")
    if transport_mode not in TRANSPORT_MODE_LABELS:
        raise HTTPException(status_code=400, detail=f"非法运输方式: {transport_mode}")

    # 文件 MIME 类型校验
    if file.content_type not in ALLOWED_MIME_TYPES:
        raise HTTPException(status_code=400, detail=f"仅支持 JPEG/PNG 格式，当前: {file.content_type}")

    # 自定义 prompt 长度限制
    if len(custom_prompt) > MAX_CUSTOM_PROMPT_LENGTH:
        raise HTTPException(status_code=400, detail=f"额外审核需求不能超过 {MAX_CUSTOM_PROMPT_LENGTH} 字")

    image_bytes = await file.read()
    if len(image_bytes) > MAX_FILE_SIZE:
        raise HTTPException(status_code=413, detail=f"文件过大，最大允许 {MAX_FILE_SIZE // 1024 // 1024}MB")
    b64 = base64.standard_b64encode(image_bytes).decode()
    prompt = build_prompt(photo_type, transport_mode, custom_prompt)

    logger.info("重试请求 | 厂商=%s | 照片类型=%s", provider, photo_type)

    loop = asyncio.get_running_loop()
    result = await loop.run_in_executor(None, call_provider, provider, b64, prompt)

    return result


@app.get("/api/providers")
async def list_providers(authorization: str | None = Header(None)):
    verify_token(authorization)
    return {
        key: {
            "name": cfg["name"],
            "model": cfg["model"],
            "configured": bool(cfg["api_key"]),
        }
        for key, cfg in PROVIDERS.items()
    }


app.mount("/", StaticFiles(directory="static", html=True), name="static")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
