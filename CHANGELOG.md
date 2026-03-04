# Changelog

## [0.3.3] - 2026-03-04

### 安全加固

- **登录暴力破解防护**：`/api/login` 新增基于 IP 的速率限制，同一 IP 在 5 分钟内登录失败超过 5 次将被临时封锁，返回 HTTP 429
- **自定义 Prompt 长度限制**：`custom_prompt` 参数限制最大 500 字，防止超长输入消耗大量 tokens
- **前端 XSS 加固**：`submitCheck` 和 `retryProvider` 中 loading 卡片的 `getProviderName()` 返回值统一经过 `escapeHtml()` 转义
- **Dockerfile 非 root 运行**：容器内创建 `appuser` 用户，以非 root 身份运行服务，降低提权风险

### 修复

- **弃用 API 替换**：`/api/retry` 中 `asyncio.get_event_loop()` → `asyncio.get_running_loop()`
- **火山引擎 model 环境变量化**：`PROVIDERS` 配置中 model 字段改为 `os.getenv("VOLCENGINE_MODEL", ...)`，与 `.env.example` 保持一致

### 代码质量

- **清理未使用 import**：移除 `hashlib`、`asynccontextmanager`、`HTMLResponse` 三个未使用的导入

## [0.3.2] - 2026-03-04

### 安全加固

- **输入参数校验**：`/api/check` 和 `/api/retry` 接口新增 `photo_type`、`transport_mode` 白名单校验，拒绝非法参数
- **文件类型校验**：上传接口增加 MIME 类型校验，仅允许 `image/jpeg` 和 `image/png`
- **Token 内存泄漏防护**：登录时自动清理过期 Token，限制最大活跃 Token 数为 100，超出时淘汰最旧的

### 修复

- **前端 Prompt 预览与后端同步**：半关门增加【门状态】检查项，全关门增加【门关闭状态】检查项，与后端 `build_prompt()` 保持一致
- **弃用 API 替换**：`/api/retry` 中 `asyncio.get_event_loop()` → `asyncio.get_running_loop()`
- **环境变量修正**：火山引擎配置从 `VOLCENGINE_ENDPOINT_ID` 改为 `VOLCENGINE_MODEL`，model 支持从环境变量读取

### 变更

- **依赖版本锁定**：`requirements.txt` 所有依赖增加版本范围约束（如 `fastapi>=0.115.0,<1.0`），避免不兼容升级

## [0.3.1] - 2026-03-04

### 修复

- **全关门 Prompt 增加门关闭状态检查**：原 Prompt 未明确要求模型检查"两扇门是否完全关闭"，导致部分厂商（腾讯混元）漏判门未关紧的情况
  - 新增【门关闭状态】检查项：左右两扇门是否完全关闭到位、是否有缝隙
  - 任何一扇门未完全关闭则审核不通过
- **半关门 Prompt 增加门状态说明**：明确要求确认照片符合"一扇关闭、一扇打开/半开"的半关门状态

## [0.3.0] - 2026-03-04

### 新增

- **SSE 流式返回**：`/api/check` 接口改为 Server-Sent Events 流式推送
  - 使用 `asyncio.as_completed` 替代 `asyncio.gather`，先完成的厂商先推送
  - 推送 3 种事件：`meta`（请求元信息）→ `result`（逐个厂商结果）→ `done`（汇总统计）
- **前端流式渲染**：使用 `fetch` + `ReadableStream` 逐条接收并即时渲染
  - 最快的厂商结果约 2s 即可展示，无需等待全部完成
- **耗时展示**：每个厂商结果卡片新增响应耗时显示

### 变更

- README 更新：补充 tokens 用量数据、SSE 流式返回说明

## [0.2.0] - 2026-03-04

### 新增

- **Prompt 实时预览**：侧栏新增"查看当前审核 Prompt"可折叠区块，默认折叠隐藏
  - 切换照片类型、运输方式或修改额外审核需求时自动更新预览内容
  - 前端复刻后端 `build_prompt()` 逻辑，保持一致性
- **登录认证**：新增用户名+密码登录功能
  - `/api/login` 接口，返回 Bearer Token
  - 所有业务 API 需携带 Token 访问
  - 登录状态存储在 `sessionStorage`，关闭标签页失效
- **单厂商重试**：新增 `/api/retry` 接口，支持单个厂商请求失败后重新调用

### 变更

- 技术方案文档更新，补充效果对比工具架构说明
- API 超时时间调整为 30 秒

## [0.1.0] - 2026-03-03

### 新增

- **效果对比工具**：Web 端多厂商审核效果对比
  - 支持拖拽/点击上传照片（JPG/PNG）
  - 支持选择照片类型（全开门/装货一半/半关门/全关门/上锁）
  - 支持选择运输方式（水路/铁路）
  - 支持自定义额外审核需求
  - 多厂商并行调用，同时展示审核结果
- **三厂商接入**：阿里云通义千问VL、腾讯云混元Vision、火山豆包Vision-32k
- **结构化结果展示**：自动解析 JSON 结果，卡片化展示审核详情
- **原始 JSON 查看**：支持展开查看模型原始返回
- **Prompt 动态构建**：根据照片类型和运输方式动态拼装审核 Prompt
- **Docker 部署**：提供 Dockerfile，支持容器化部署
