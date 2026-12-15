# System Architecture & Design Decisions

> 格式沿用 `Resume-Revision-and-Interview-mocker/Architecture_Template.md`。每个 Phase 完成时追加一节，重要结论同步到最上面的 Overall Architecture。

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
- **跨 Phase 的关键决策（汇总）：**
  1. **先查后删**：链接检查必须在剥离个人链接之前做，否则永远报告"没有链接"。
  2. **隐私两段式**：文本先正则脱敏；图片按 PII 在页面上的坐标打黑框，PNG 先存本地可人工检查。纯图片 PDF 定位不到 PII，默认**拒绝**发送图片，除非显式 `--mask-header`。
  3. **Vision 可选且可降级**：免费多模态额度可能只有 ~20 RPD，所以 `--vision` 默认关闭；失败/超额只把 `layout.status` 记为 `failed`，文本流水线照常完成。
  4. **Phase 1 → 2 的数据契约**：`ReaderReport` 自带 `scrubbed_text` 和已切好、已编号的 `bullets`，Phase 2 永远不需要再打开原始 PDF，也不会接触未脱敏数据。
  5. **打分交给 Python**：模型只回答 5 个 Yes/No，分数在 Python 里求和；两模型分差 ≥2 即使平均分高也强制改写。
  6. **"verified" = 被 Python 在原文中核验过**：模型抽出的事实不在原文就丢掉并记录原因，防止幻觉事实变成 Phase 3 的"白名单"。
  7. **固定双模型面板，不做轮换**：保证不同简历之间分数可比，为 Phase 5 基准评测保留一致性。
  8. **`--mock` 离线模式**：无 key、无额度也能跑通全流程并证明并发；测试全部走 mock，不消耗配额。
  9. **密钥安全**：只从 `.env` 读 `GEMINI_API_KEY`，`.env` 在 `.gitignore` 中；`outputs/`（可能含简历内容）也被忽略。
  10. **免费层实测（2026-12-15）**：配置里的 `gemini-3.5-flash-lite`（轻）+ `gemini-4-hydrogen`（强）两个模型免费层都能调用，**保持不换**。hydrogen 高峰期会回 503/504，所以 `llm_client` 对 5xx 自动重试 2 次（2s、6s）；429 是额度用完，重试没用，直接报错。
  11. **bullet 按章节过滤**：Education / Skills / Coursework / Awards 下的条目是事实而不是成就，不送去打分，否则 GPA、课程列表会被大量误判为"需要改写"。
  12. **量表去技术偏见**：第 3 项从 `specific_tech` 改为 `specific_detail`（任何行业的具体工具/方法/交付物都算，如 QuickBooks、DCF、财报分析）。在 8 份真实格式简历上，该项失败率 74% → 27%，整体"需改写"比例 70% → 52%。
  13. **测试数据两层**：`samples/` 里自造的 3 份 PDF 用于确定性单元测试；`samples/external/` 里 10 份网上公开的样例简历（会计、金融、生物、公共发展、咨询、CS、LaTeX 双栏等）用于真实格式验证，文件不进 git，用 `samples/fetch_external.py` 重新下载。

### 代码结构

```
pyproject.toml / uv.lock      uv 管理依赖（pymupdf, pydantic, google-genai, python-dotenv; dev: pytest）
.env.example                  复制成 .env 填 key；模型名可在此覆盖
src/resume_revision/
  schemas.py                  所有 Pydantic 数据契约（Phase 1/2 输入输出 + 模型必须返回的结构）
  llm_client.py   [C8]        单 key Gemini 封装：generate_json(model, prompt, schema, images)
  config.py                   读 .env（模型名、是否有 key）
  reader/         [C3]        pdf_checks.py  pii.py  bullets.py  vision.py  pipeline.py
  grading/        [C4]        rubric.py  panel.py  facts.py  mock.py  pipeline.py
  cli.py                      resume-revision read | grade | run
samples/                      make_samples.py 生成的假简历：单栏 / 双栏 / 纯图片 + sample_jd.txt
samples/external/             10 份公开样例简历（git-ignored，fetch_external.py 下载）
tests/                        30 个 pytest（全部离线，不耗额度）
```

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
  2. **ATS 判定**：每页非空白字符 < 100 → 该页无可选文本；全部页都没有 → `image_only`；私有区/替换字符占比 > 5% → `garbled`；另报告多栏、"写成文字却不可点击的 URL"数量。
  3. **PII 脱敏**：顺序为 邮箱 → URL → 电话 → 姓名（先替换 URL/邮箱，电话正则就不会吃掉 URL 里的数字）。姓名来自 PDF 元数据 `author` + 首行（2–4 个首字母大写的英文词或 2–4 个汉字），并把全名的各部分也替换。年份区间（`2019 - 2023`）不会被当成电话。
  4. **bullet 切分**：识别 `• · - * 1.` 等符号开头的行；折行的续行（小写/数字开头，或上一行以 `and/with/,` 等连接词结尾）合并回去；含年份的职位行和全大写标题永远不算续行。Python 分配 `b1..bn`。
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
  "bullets": [{"bullet_id": "b1", "text": "Built Redis caching layer in FastAPI reducing API latency by 40% ...", "page": 1}],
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
- **姓名猜测是启发式**：只看元数据和首行。名字不在首行（如 "Resume of Jane Doe"、Logo 图片里的名字）、或只在正文中出现的其他人名（推荐人）都会漏掉。地址未处理。
- **图片脱敏依赖文本坐标**：头像、二维码、图片里的联系方式不会被自动遮挡；所以 PNG 一定会先存本地，**发送前请人工看一眼**，或用 `--mask-header 0.12` 再遮一条页眉带。
- **bullet 切分是启发式**：没有符号的段落式经历、以专有名词开头的折行（"…built with" ↵ "Redis"）以外的情况可能切错；含年份的续行会被截断。
- **多栏检测只认两栏竖直空隙**：三栏或复杂表格布局可能识别不出。
- **链接 `well_formed` 只是语法检查**，没有联网验证 URL 是否 404（避免把个人链接发出去，也保持 $0、可离线）。


### 5. 真实简历实测记录（2026-12-15）
用 10 份不同来源的 PDF（Word / Google Docs / Adobe / LaTeX 导出）跑 Phase 1，暴露并修复了这些问题：

| 现象 | 原因 | 修复 |
|---|---|---|
| Word 导出的简历 bullet 数为 0 | `•` 单独占一行，文字在下一行 | 识别"只有符号的行"，把下一行当作 bullet 开头 |
| MIT 样例名字没被脱敏 | 第 1 页是封面，姓名猜测只看了封面首行 | 从"第一个有足够文字的页面"的前 6 行里找像名字的行，跳过含 resume/example/updated 的标题行 |
| `JANE DOE`、`A.N. ALUM`、`Jane Q Doe` 没识别 | 名字正则只认首字母大写的单词 | 支持全大写、缩写 `A.N.`、单字母中间名 |
| `[[NAME]]` | 名字片段 "Name" 又匹配进了占位符里 | 替换时跳过 `[...]` 内部 |
| 个人网站 `debarghyadas.com` 原样保留 | 没有 http/www 前缀的裸域名 | ① 用 PDF 自己的个人链接反推其显示文字并删除；② 页眉前 8 行内额外删除裸域名（正文不删，避免误伤 `ASP.NET`） |
| `(+82) 10-9030-1843` 漏掉 | 电话正则不支持括号国家码 | 新增该格式 |
| 封面页被报 ATS `partial` 误报偏多 | 字少的页都算"无文本" | 只有完全无字、或字少且以图片为主的页才算 |
| GPA、课程列表被当成 bullet | 不区分章节 | 识别章节标题，Education/Skills 等章节的条目不打分 |
| LaTeX 断词 `imag-` / `ination` | 行尾连字符 | 合并时去掉连字符 |

仍未解决（已知限制）：
- **段落式简历**（MIT PhD III）没有 bullet 符号，Phase 2 会给出"未检测到 bullet"的明确提示而不是崩溃；要支持需要按句子切分，留待后续。
- **侧栏简历的名字**（Twenty Seconds CV：名字是单个词 "Alice"）识别不到，还会把 "United Kingdom" 误当名字。说明首行启发式在侧栏布局下不可靠，Phase 4A 用本地 NER 解决。

---

## Phase 2: Grade Bullets & Save Facts (`[C4]`, starter `[C8]`)

### 1. Goal & Scope
- **解决的问题：** 自动找出弱 bullet（空泛、无量化、无影响），并抽取一份全简历级别、已核验的事实清单（tools / metrics / projects），作为 Phase 3 改写时不能越界的"真相来源"。
- **刻意不做：** 改写本身（Phase 3）；检索增强的示例（Phase 5）；多 key/多 provider failover（Phase 4A）。

### 2. Workflow & Data Contract
- **Input:** Phase 1 的 `ReaderReport` JSON（只用 `scrubbed_text` 和 `bullets`）+ 可选 JD 文本。
- **My Designed Steps:**
  1. 构造**同一个** prompt：5 项 Yes/No 量表 + 带 ID 的 bullets（JSON）+ 全文（用 `<<< >>>` 包裹，声明为数据而非指令，降低简历里的提示注入）。JD 只用于可选的 `jd_relevant` 字段，不影响分数。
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
- **结构化输出依赖 `response_json_schema`**：Gemini 对 JSON Schema 的支持范围可能变化；`llm_client` 同时会剥离 Markdown 代码块并用 Pydantic 严格校验，校验失败会作为该模型的失败处理。
- **免费层模型可用性会变**：模型下线（404）或额度归零（429）时只需改 `.env`，但换模型会改变打分尺度，Phase 5 前要重新跑基准。

### 5. 免费层实测记录（2026-12-15）
**可用模型**（同一个免费 key，各发 1 次最小请求）：

| 模型 | 结果 | 结论 |
|---|---|---|
| gemini-3.5-flash-lite | ✅ ~1s | 面板 A + 看图模型，保留 |
| gemini-4-hydrogen | ✅（首次 503 高峰，重试成功） | 面板 B，保留 |
| gemini-3.5-flash / 3.6-flash / 3.1-flash-lite | ✅ | 备选：若 hydrogen 长期不可用，用 3.6-flash 替补 B |
| gemini-3.7-flash / 3.8-flash / gemma-4-31b | ❌ 503/504 | 当时高峰不可用 |
| gemini-4-carbon / 4-neon | ❌ 429，免费层每日额度为 0 | 免费层不可用 |
| gemini-2.5-* / 4-argon | ❌ 404，对新用户已下线 | 不可用 |

**8 份可评分简历的真实运行结果：**
- **并发成立**：每份都是 `wall ≈ max(A, B)`，例如 6.9s vs 求和 9.2s；hydrogen 通常比 flash-lite 慢 2–4 倍，所以总耗时由 hydrogen 决定。
- **重试生效**：实测出现过 1 次 503、1 次 504，重试后成功；504 那次单份耗时 74s（含 60s 超时），说明超时设置 60s 偏长，可考虑调到 30s。
- **两模型一致性高**：99 条 bullet 的分差分布为 0 分 54 条 / 1 分 40 条 / ≥2 分 5 条；分差 ≥2 的条目被强制送去改写，符合设计。
- **量表偏差被发现并修正**：原 `specific_tech` 对会计/金融/生物 bullet 的失败率 74%（模型把"财报分析""账户核对"都判为非技术），改为行业中立的 `specific_detail` 后降到 27%；"需改写"比例从 70% 降到 52%。目前失败最多的是 `quantified`（64%）和 `clear_impact`（59%），这与这些学生样例确实缺量化一致。
- **事实清洗**：去掉无上下文的裸数字（如 GPA `3.6`、`5`）和被更长 metric 包含的片段；"ten schools""twice a week"这类英文数字词现在也算 metric（必须在原文中出现）。

**尚未验证 / 下一步：**
- 同一份简历重复跑 2–3 次看分数稳定性（temperature=0 也不保证完全一致）。
- 阈值 3.5 / 2 先不动：52% 的改写比例对"学生样例"来说合理，等 Phase 5 有人工标注后再校准。
