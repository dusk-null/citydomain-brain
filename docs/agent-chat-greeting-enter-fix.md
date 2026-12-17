# 修复：输入 `hello` 为什么没有回答 / Enter 发送 / 友好寒暄

## 1. 原因定位（实测）

1. **输入框此前只支持点击「发送」或 `Ctrl/Cmd+Enter`**：`ChatComposer.vue::onKeydown` 只在 `(event.ctrlKey || event.metaKey) && event.key === 'Enter'` 时调用 `send()`。只按 `Enter` 时不会发送（在 textarea 中只是换行/无操作），所以会表现为“输入 hello 没回答”。原按钮 title/提示仅写 `Ctrl + Enter`，不显眼。
2. **即使点击发送，`hello` 此前也会被当成药店分析需求处理**：LLM 解析无区域/无参数 → `REGION_REQUIRED` + 缺 `newFacilityCount` 长澄清（“区域解析未完成…还需要补充…”），而不是友好的寒暄回答；用户也可能因此觉得“没回答”。

实测修复前 `POST /api/v1/agent/chat {"message":"hello"}` 返回 `supported=true, parseSource=LLM, needsRegion=true, needsClarification=true`，`reply` 为“区域解析未完成…”；浏览器通过按钮点击可显示该回复（说明不是后端完全无响应）。

## 2. 修复内容

### 2.1 Enter 发送（`frontend/src/components/chat/ChatComposer.vue`）

```ts
function onKeydown(event: KeyboardEvent): void {
  if (event.isComposing) return            // IME 组字时不误发送
  // Enter 发送；Shift+Enter 换行；Ctrl/Cmd+Enter 也发送（兼容旧提示）
  if (event.key === 'Enter' && !event.shiftKey) {
    event.preventDefault()
    void send()
  }
}
```

- 按钮 title 与 flow-hint 更新为：`Enter 发送，Shift+Enter 换行`；
- 中文输入法候选确认（`isComposing`）不会误发送；
- 发送仍受 `agent.parsing/starting` 防重入保护。

### 2.2 友好寒暄（`backend/app/application/agent_chat_service.py`）

- 新增 `_is_small_talk(text)`（忽略大小写/空白/中英文标点）与 `_small_talk_response(prepared)`：
  - 支持：`hello`、`hi`、`hey`、`hiya`、`yo`、`hello there`、`hi there`、`hey there`、`greetings`、`你好`、`您好`、`嗨`、`哈喽`、`嗨喽`、`在吗`、`在不在`、`早上好/下午好/晚上好/早安/午安/晚安` 等**整句寒暄**（含简单“你好呀/你好啊/hello啊”变体）；
  - 在 `chat()` / `chat_stream()` 的 `_prepare_turn` 后检查：若 `not confirmation_requested` 且为寒暄，**直接返回友好回复**：
    - 不调用 LLM / 高德；不进入对话图；不创建任务；不改既有会话草稿/区域/参数；
    - `supported=true, parseSource="SMALL_TALK"`；
    - `uiEvents=[{type:"agent_text",data:{text:...}}]`；
    - `turnAudit.parseSource="SMALL_TALK"`、`llm.skipped=true, attempts=0, validation.status="SKIPPED"`；
    - `needsRegion=false, needsClarification=false, clarifications=[], taskCreated=null`；
    - 回复内容：自我介绍 + 需要提供的区域/是否新增/服务半径说明 + 示例（含“分析深圳市南山区药店覆盖，推荐 3 家，服务半径 800 米”）+ 确认后才创建任务的说明；
  - 流式：先 `agent_progress(start/started)` 再 `agent_result(SMALL_TALK 响应)`，不发 `agent_error`；
  - 若寒暄发生在已有草稿之后：不改草稿（响应 `draft:null` 仅表示本回合不回显新草稿），用户仍可直接确认之前的分析。

### 2.3 前端处理寒暄（`frontend/src/stores/agent.ts`）

- `parsePrompt` 在 `resp.parseSource === 'SMALL_TALK'` 时：`chat.addAssistant(resp.reply, 'info')`、`lastTurnAudit` 更新、直接 `return true`；**不调用 `applyResponse`**（避免把已有区域/参数/草稿清空）。
- 输入框发送后照常清空；对话流显示本轮审计 `SMALL_TALK · 0 ms · 0 tokens`。
- 同步更新初始欢迎语与输入框 placeholder 的示例为完整“深圳市南山区”（行政区重名必须带上级城市，旧示例“南山区”会触发澄清）。

## 3. 文件

新增：
- `backend/tests/api/test_agent_chat_small_talk.py`（3 项）
- `frontend/scripts/e2e-hello.mjs`（Enter 发送 + 寒暄回归）
- `docs/screenshots/20-hello-response.png`（hello 友好回复截图）
- `docs/agent-chat-greeting-enter-fix.md`（本文件）

修改：
- `backend/app/application/agent_chat_service.py`：`_is_small_talk`/`_GREETINGS`/`_GREETING_REPLY`/`_small_talk_response`；`chat()`/`chat_stream()` 寒暄快路径
- `frontend/src/components/chat/ChatComposer.vue`：Enter 发送、Shift+Enter 换行、title/hint/placeholder
- `frontend/src/stores/agent.ts`：`SMALL_TALK` 响应处理（不改草稿）
- `frontend/src/stores/chat.ts`：欢迎语示例改“深圳市南山区”
- README / 测试/开发报告：后端计数 257→260、新增说明

## 4. 验证（2026-12-17）

- 后端 Ruff：`All checks passed!`
- 后端全量 pytest：**260 passed, 1 skipped, 1238 warnings**（新增 3 项寒暄测试全部通过，无回归）。
- 新增 `tests/api/test_agent_chat_small_talk.py`：
  1. `hello/Hello!/你好/hi~` → `supported=true, parseSource=SMALL_TALK`，友好回复包含“城域智脑”“深圳市南山区”，`needsRegion/needsClarification=false`，无 clarifications/regionError、`taskCreated=null`、`skillCalls=[]`、`uiEvents` 仅 `agent_text`、`turnAudit.llm.skipped=true`；
  2. 已有草稿后的 `hello!` 不丢草稿：随后 `confirm:true` + MOCK 成功创建任务并到 `COMPLETED`；
  3. 流式 `hello`：`agent_progress(start)` → `agent_result`（SMALL_TALK），无 `agent_error`。
- 前端：`typecheck` 通过、`lint` 0 warnings、`npm test` 10 passed、`npm run build` 通过（770 modules；JS 1,453.77 kB / gzip 495.01 kB；CSS 66.69 kB / gzip 12.28 kB）。
- **新增 `node frontend/scripts/e2e-hello.mjs` → ALL GOOD**：打开 `/workspace` → 输入 `hello` → **按 Enter**（不是点击发送）→ 显示友好回复“你好！我是城域智脑 CityDomain Brain，可以帮你做药店选址与覆盖分析。…”→ 不出现“还需要补充”澄清，URL 仍 `/workspace`，输入框清空，无 console/pageerror；截图 `20-hello-response.png`。
- **`e2e-mock.mjs` 回归 ALL GOOD**：Enter 发送改动/寒暄快路径未影响正常分析流程；`task_c4c2197c9386408b` COMPLETED（16 设施/65 候选/3 picked），`task_f543c0ff567f4f36` `SKIPPED_COVERAGE_ONLY`；截图 01–10 刷新。
- 后端/前端已重启到修复后代码：`http://127.0.0.1:8000`、`http://127.0.0.1:5173/workspace`。

## 5. 使用说明与边界

- 现在直接输入 `hello` / `你好` 后**按 Enter** 或点击「发送」即可得到友好回复；`Shift+Enter` 换行；`Ctrl/Cmd+Enter` 仍可发送。
- 寒暄识别为**整句简单问候**（去空白/大小写/中英文标点后匹配白名单）。更长的闲聊（如“你好，今天天气怎么样”）不属于白名单，仍按分析需求解析并触发区域/参数澄清；本产品仍是药店选址与覆盖分析工作台，不是通用聊天机器人。
- 寒暄不调用 LLM/高德，因此响应极快（本地实测 0 ms 级、0 tokens），不产生任务、不写入会话草稿；`turnAudit` 中 `SMALL_TALK` 表明本轮跳过 LLM。
- 之前遗留的“非 token 级流式/单 Worker 内存/审计等边界”仍按 `docs/agent-chat-final-report.md` §5 所述，本次修复未改变。
