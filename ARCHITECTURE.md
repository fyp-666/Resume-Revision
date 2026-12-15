# System Architecture & Design Decisions

> 格式沿用 `Architecture_Template.md`，只写模板里的条目。每个 Phase 完成时追加一块，重要结论同步到最上面的 Overall Architecture。

## Overall Architecture (Updated Each Phase)

- **Current Scope:** 一条本地运行的 Python 流水线：读取 PDF 简历 → 本地做确定性检查（页数、可点击链接、ATS 可选中文本、多栏检测）→ 在任何外部调用前脱敏 PII → 可选地把**已打码**的页面图片发给多模态模型做版式点评（Phase 1）；再把脱敏文本交给**两个模型并发**按 5 项 Yes/No 量表打分，在 Python 里求和、取平均、按规则路由需要改写的 bullet，并抽取经 Python 原文核验的 `verified_facts`（Phase 2）。还没有 Web API、前端、部署。
- **System Flow / Diagram:**

```
                 ┌──────────────────────────── [C3] Reader (Phase 1, 全部本地) ───────────────────────────┐
 resume.pdf ──►  │ 1. PyMuPDF 读原始 PDF：页数 / 链接注释 / 文本块(分栏感知排序)                            │
                 │ 2. ATS 检查：每页字符数、乱码率、多栏、未加链接的 URL                                     │
                 │ 3. PII 脱敏：邮箱 → 链接 → 电话 → 姓名（正则 + 首行/元数据猜姓名）                          │
                 │ 4. bullet 切分，Python 分配稳定 ID b1..bn                                                │
                 │ 5. (--vision) 按坐标黑框遮挡 PII + 个人链接 → PNG 存本地 ──► [C8] 多模态模型 → layout notes │
                 └───────────────────────────────┬──────────────────────────────────────────────────────┘
                                                 │ ReaderReport JSON (scrubbed_text + bullets，无原始 PII)
                                                 ▼
                 ┌──────────────────────────── [C4] Grader (Phase 2) ───────────────────────────────────┐
 (可选) jd.txt ─► │ 同一 prompt ──┬─► [C8] Model A (gemini-3.5-flash-lite) ─┐  asyncio.gather +           │
                 │              └─► [C8] Model B (gemini-4-hydrogen)    ─┘  asyncio.to_thread 并发       │
                 │ Python: 5 项布尔求和 → [a, b] → avg / gap → needs_rewrite = avg<3.5 OR gap>=2          │
                 │ Python: 两模型 facts 合并去重 → 逐条对照原文核验 → verified_facts (+ dropped_facts)     │
                 └───────────────────────────────┬──────────────────────────────────────────────────────┘
                                                 ▼
                         GradingReport JSON  ──► (Phase 3: 只改写 needs_rewrite 的 bullet)
```

- **Components Built So Far:** `[C3]` Reader（完整 Phase 1 版）、`[C4]` Grader（完整 Phase 2 版）、`[C8]` llm_client（单 key 起步版，Phase 4A 升级三层 failover）。

---

## Phase 1: Read & Check the Resume (`[C3]`, starter `[C8]`)

### 1. Goal & Scope
- **解决的问题：** 同时以"招聘者的眼睛"（版式、可读性）和"ATS 软件的眼睛"（可选中文本、可点击链接）读简历，并且在任何数据离开本机前清除个人信息。
- **刻意不做（留到后面）：**
  - 全自动、覆盖侧栏/页脚/头像的坐标级脱敏（规格放在 Phase 4A；现在已有"按文本坐标打框"的基础版）。
  - 地址、学校所在城市等位置信息脱敏（正则覆盖不了，见风险）。
  - OCR：纯图片 PDF 只报告 `image_only`，不尝试识别文字。
  - 多页图片：vision 最多发前 2 页，控制额度。

### 2. Workflow & Data Contract
- **Input:** 一个 PDF 文件路径；可选 `--vision`、`--mask-header FRAC`。
- **My Designed Steps:**
  1. **原始 PDF 本地检查**（PyMuPDF）：`page_count`；`page.get_links()` 读取链接注释并做格式校验（`mailto:` 邮箱格式 / `http(s)` 域名）；按文本块抽取文字，用"竖直空隙（gutter）"检测双栏并按栏排序。
  2. **ATS 判定**：页面完全无字，或字数 < 100 且以图片为主 → 该页无可选文本；全部页都没有 → `image_only`；私有区/替换字符占比 > 5% → `garbled`；另报告多栏、"写成文字却不可点击的 URL"数量。
  3. **PII 脱敏**：顺序为 邮箱 → URL → 电话 → 姓名（先替换 URL/邮箱，电话正则就不会吃掉 URL 里的数字）。姓名来自 PDF 元数据 `author` + 第一个有正文的页面前 6 行里第一行"像名字"的文字（跳过封面和 "Resume Example" 之类标题；支持全大写、`A.N.` 缩写、中文 2–4 字），全名各部分也替换。PDF 自带的个人链接反推其显示文字一并删除；页眉前 8 行额外删除不带 http 的裸域名。年份区间（`2019 - 2023`）不会被当成电话。
  4. **bullet 切分**：识别 `• · - * 1.` 等符号开头的行，以及符号单独占一行、文字在下一行的 Word 导出格式；折行的续行合并回去（LaTeX 行尾连字符会去掉）；含年份的职位行和标题永远不算续行。识别章节标题，Education / Skills / Coursework / Awards 下的条目不打分。Python 分配 `b1..bn`。
  5. **(可选) 版式点评**：在内存中的 PDF 副本上，用 `page.search_for()` 找到每个 PII 字符串的坐标 + 个人链接的矩形，加 redact 注释并应用，渲染为 PNG（1.5x）并保存到 `outputs/masked/` 供人工检查，再一次请求发给多模态模型。
- **Output Shape:**

```json
{
  "source_file": "sample_resume.pdf",
  "page_count": 1,
  "links": [{"page": 1, "kind": "linkedin", "uri_redacted": "[LINKEDIN_LINK]", "well_formed": true, "personal": true}],
  "ats": {"status": "ok", "chars_per_page": [768], "pages_without_text": [], "garbled_ratio": 0.0,
          "multi_column_suspected": false, "unlinked_urls_in_text": 0, "notes": []},
  "redactions": {"emails": 1, "phones": 1, "urls": 2, "names": 1},
  "scrubbed_text": "[NAME]\n[EMAIL]  |  [PHONE]  |  [URL] ...",
  "bullets": [{"bullet_id": "b1", "text": "Built Redis caching layer in FastAPI reducing API latency by 40% ...", "page": 1, "section": "experience"}],
  "layout": {"status": "skipped", "reason": "vision disabled (run with --vision)", "masked_image_paths": []}
}
```

### 3. Key Decision & Trade-Offs
- **Chosen Approach:** Option 1 — Lightweight Hybrid（本地确定性 Python 检查 + 可选多模态版式点评）。
- **Why:**
  1. 页数、链接是否可点、文本是否可选中这三件事用 Python 是 100% 准确且 $0；视觉模型看不到"Canva 导出的纯图片 PDF 对 ATS 是空白"这种不可见故障，也无法验证超链接。
  2. 版式（留白、密度、层级）是纯文本解析看不到的，所以保留一条可选的视觉通道。
  3. Vision 设计成可选 + 可降级，免费额度用完也不影响后续 Phase。
- **Alternatives Considered:**
  - *Pure Multimodal Vision*：代码最少，但对 ATS 故障和链接不可见，还会偶尔看错小数字（18% vs 13%）——而这些数字正是 Phase 2/3 的事实依据。
  - *Pure Python Parsing*：快且精确，但看不到版式；多栏简历阅读顺序会乱。我用了一个很轻的 gutter 检测来缓解，而不是写一套复杂的坐标规则。
  - *PII：正则 vs 模型脱敏*：选正则 + 启发式。原因：脱敏必须在调用任何外部模型**之前**完成，用外部模型做脱敏本身就是泄露；本地 NER 模型（spaCy 等）体积和依赖较重，留作 Phase 4A 的升级选项。
- **When I Would Switch:**
  - 真实用户上传（Phase 4A）时：加入本地 NER 识别姓名/地名，并对侧栏/页脚/头像做自动坐标遮挡。
  - 如果大量用户上传扫描件：加入本地 OCR（如 Tesseract）而不是把未脱敏图片发出去。
  - 如果有付费多模态额度：`--vision` 可改为默认开启。

### 4. Known Limitations & Risks
- **姓名猜测是启发式**：只看元数据和首页前几行。侧栏简历里只写单名（如 "Alice"）会漏掉，还可能把 "United Kingdom" 这类两个大写词误当名字；Logo 图片里的名字、正文里的其他人名（推荐人）也会漏掉。地址未处理。
- **图片脱敏依赖文本坐标**：头像、二维码、图片里的联系方式不会被自动遮挡；所以 PNG 一定会先存本地，**发送前请人工看一眼**，或用 `--mask-header 0.12` 再遮一条页眉带。
- **bullet 切分是启发式**：没有 bullet 符号的段落式简历切不出条目（Phase 2 会明确提示而不是崩溃）；以专有名词开头的折行可能切错；含年份的续行会被截断。
- **多栏检测只认两栏竖直空隙**：三栏或复杂表格布局可能识别不出。
- **链接 `well_formed` 只是语法检查**，没有联网验证 URL 是否 404（避免把个人链接发出去，也保持 $0、可离线）。



---

## Phase 2: Grade Bullets & Save Facts (`[C4]`, starter `[C8]`)

### 1. Goal & Scope
- **解决的问题：** 自动找出弱 bullet（空泛、无量化、无影响），并抽取一份全简历级别、已核验的事实清单（tools / metrics / projects），作为 Phase 3 改写时不能越界的"真相来源"。
- **刻意不做：** 改写本身（Phase 3）；检索增强的示例（Phase 5）；多 key/多 provider failover（Phase 4A）。

### 2. Workflow & Data Contract
- **Input:** Phase 1 的 `ReaderReport` JSON（只用 `scrubbed_text` 和 `bullets`）+ 可选 JD 文本。
- **My Designed Steps:**
  1. 构造**同一个** prompt：5 项 Yes/No 量表（强动词 / 量化 / 具体工具或方法 / 影响 / 简洁；第 3 项不分行业，财报分析、QuickBooks、Python 都算） + 带 ID 的 bullets（JSON）+ 全文（用 `<<< >>>` 包裹，声明为数据而非指令，降低简历里的提示注入）。JD 只用于可选的 `jd_relevant` 字段，不影响分数。
  2. 每个模型**一次请求**（量表打分 + 事实抽取合并在一起，省额度），用 `asyncio.gather` + `asyncio.to_thread` 包装同步 SDK 调用并发执行，记录每个调用相对 t0 的开始/结束时间。
  3. Python 求和：每个模型的 5 个布尔值 → 0–5 分；`avg = mean(scores)`，`gap = max - min`。
  4. 路由规则：`needs_rewrite = avg < 3.5 OR gap >= 2`，并在 `reasons` 写明触发原因。
  5. 事实：两模型结果合并去重 → tools/projects 必须在原文中按整词出现；metrics 中的每个数字必须在原文中出现（`50,000` 与 `50000` 视为同一个数）；不通过的进 `dropped_facts` 并写明原因。
- **Output Shape:**

```json
{
  "panel": ["gemini-3.5-flash-lite", "gemini-4-hydrogen"],
  "routing_rule": "needs_rewrite = avg_score < 3.5 OR score_gap >= 2",
  "panel_complete": true,
  "bullets": [
    {"bullet_id": "b1", "text": "Built Redis caching layer ...", "scores": [4, 4], "avg_score": 4.0, "score_gap": 0,
     "needs_rewrite": false, "reasons": [], "votes": [{"model": "...", "score": 4, "answers": {"action_verb": true, "...": "..."}}]},
    {"bullet_id": "b2", "text": "...", "scores": [3, 5], "avg_score": 4.0, "score_gap": 2,
     "needs_rewrite": true, "reasons": ["models disagree (gap 2 >= 2)"]}
  ],
  "verified_facts": {"tools": ["Redis", "FastAPI"], "metrics": ["40% latency reduction"], "projects": ["ResumeLens"]},
  "dropped_facts": [{"category": "tools", "value": "Kafka", "reason": "not found in resume text"}],
  "timing": {"wall_clock_s": 1.50, "sum_of_calls_s": 2.50, "max_call_s": 1.50, "concurrent": true, "calls": ["..."]},
  "jd_provided": false
}
```

### 3. Key Decision & Trade-Offs
- **Chosen Approach:** Option 1 — 固定双模型面板（并发）+ 5 项 Yes/No 量表（Python 求和）。
- **Why:**
  1. **降低单模型偏见**：不同模型家族的盲点不同（偏爱堆砌术语 / 低估基础设施工作），分歧本身就是"这条 bullet 有歧义"的信号。
  2. **Yes/No 比直接 1–5 更稳定、更好调试**：窄问题更容易每次答得一致；每一分都能追溯到具体哪一项（Phase 3 可以直接据此给改写提示，如"缺量化"）。
  3. **并发不加倍等待**：总耗时 ≈ `max(A, B)` 而不是 `A + B`，日志和 `timing.concurrent` 字段可直接证明。
- **为什么分歧大也要改写**：`[3, 5]` 平均 4.0 会通过只看平均分的规则，但两模型意见相反说明 bullet 表达有歧义；改写成本低，漏掉弱 bullet 的代价更高。
- **为什么 `verified_facts` 放在简历顶层而不是每条 bullet 内**：改写某条 bullet 时可以合法引用简历其他地方的事实（例如 Skills 里的工具）；同一事实只存一次，避免重复和不一致；Phase 3 的事实闸门只需对照一份清单。
- **为什么事实要由 Python 核验**：如果模型把"Kafka"当成事实写进清单，Phase 3 的闸门就会放行一个编造了 Kafka 的改写。mock 模型里故意植入了这种幻觉，测试证明会被丢弃。
- **Alternatives Considered:**
  - *单模型*：延迟和额度减半，但没有第二意见；预算紧或要极低延迟时再考虑。
  - *额度轮换*：能扩展免费额度，但简历 A 和 B 可能被宽严不同的模型打分，Phase 5 的基准会失效——评分/评测场景不用。
  - *每条 bullet 单独请求*：请求数 = bullet 数 × 2，免费额度扛不住；一次请求打全部 bullet。
- **When I Would Switch:**
  - 某个模型的免费额度明显成为瓶颈（面板受额度低的那个模型限制）且付费不可行 → 退回单模型，并在报告里明确标注，基准评测重新跑。
  - 有稳定的付费额度 → 可考虑 3 模型面板取中位数。

### 4. Known Limitations & Risks
- **额度瓶颈**：每份简历 2 次请求（开 vision 再 +1），受面板中额度较低的模型限制。开发/测试默认用 `--mock`，真实 API 只在演示前跑。
- **单模型降级**：一个模型失败时报告仍会产出，但 `panel_complete=false`，bullet 的 `reasons` 会写 "single-model score"；两个都失败才报错退出。这在评测（Phase 5）里应改为直接失败（对应规格里的 `allow_fallback=False`）。
- **模型漏掉某个 bullet_id**：该 bullet 记为 `ungraded`、不送去改写，需要人工看。
- **事实核验是字面匹配**：`Postgres` vs `PostgreSQL`、"doubled" vs "2x" 这类同义表达会被丢掉（偏保守）。Phase 3 规格要求的归一化/同义词表会在那时加入并复用到这里。
- **免费层高峰期会 503/504**：`llm_client` 对 5xx 重试 2 次（2s、6s）；429 是额度用完，不重试直接失败。
- **结构化输出依赖 `response_json_schema`**：Gemini 对 JSON Schema 的支持范围可能变化；`llm_client` 同时会剥离 Markdown 代码块并用 Pydantic 严格校验，校验失败会作为该模型的失败处理。
- **免费层模型可用性会变**：模型下线（404）或额度归零（429）时只需改 `.env`，但换模型会改变打分尺度，Phase 5 前要重新跑基准。
