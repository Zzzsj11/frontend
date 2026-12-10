# 项目代码审查与大文件拆分计划

审查日期为 2026-12-09。基线为本地 `main` 的 `dc7510b` 加审查时已有的工作区改动，含 Go 导出 Worker 和导出验收的在途修改。覆盖 Vue/Pinia、FastAPI、生成与导出 Worker、测试和本地预检。以下行号与审查数据对应此基线。后续本地实施和验收见文末。

**首轮安排**优先修复 Agent 评测费用归因，给分镜增删改和人物编辑补上已知失败用例，然后并行拆后端领域入口和前端管理控制台。生成工单状态机放在后面，等现有事务和失租恢复有独立验收再动。

## 一、哪些文件集中了改动

行数按工作区物理行统计，含空行、注释及 Vue 样式。变更次数取当前分支最近 100 个非合并提交（2026-10-29 至 2026-12-09），每次提交触及某路径计一次。文件行数用于发现候选，排序另外考虑改动频率、依赖方向、实际入口和异常后果。

| 范围 | 文件数 | 总行数 | ≥500 行 | ≥1,000 行 |
| --- | ---: | ---: | ---: | ---: |
| 前端 `src/` 的 Vue、TS、CSS | 132 | 32,069 | 18 | 4 |
| 后端 `backend/app/` 的 Python | 81 | 25,464 | 10 | 7 |
| `backend/tests/` 的 Python | 83 | 18,085 | 7 | 2 |
| `tests/` 的前端测试与支持文件 | 57 | 8,410 | 1 | 1 |
| `e2e/` 的 TypeScript（含未跟踪的验收辅助模块） | 25 | 4,270 | 2 | 0 |

后端七个千行文件占应用 Python 代码约 53%。`domain.py` 和 `main.py` 各被修改 21 次，`jobs.py` 20 次，`admin.py` 和 `worker.py` 各 14 次。前端 70 个 Vue 文件中 25 个超过仓库规定的 300 行。全部 store 文件都在 500 行以内，最大的为 448 行的 `stores/project/storyboard.ts`。`project.ts` 已缩至 320 行，并保留统一 Pinia 入口。这一版继续沿用现有 store 分工。[前端规范](../FRONTEND-GUIDELINES.md) · [现有 store 架构](../ARCHITECTURE.md#项目前端状态的职责边界)

## 二、拆分前值得单独修复的问题

| 优先级 | 现象与证据 | 修复及验收 |
| --- | --- | --- |
| **P1** | **评测产生的费用记入普通业务。** 大纲评测 CLI 会给上游发送三个 Agent 头，并给工单写 `agent_test`。写用量和 LLM 调用日志时没有建立归因上下文。用内存 SQLite 和禁网供应商替身执行实际 `run()`，成功、失败两种结果都读到两张表的来源为 `business`、批次为空，工单也缺少 `test_run_id`。[CLI](../../backend/scripts/evaluate_outline_model.py#L98) · [账本](../../backend/app/token_usage.py#L51) · [归因上下文](../../backend/app/agent_attribution.py#L51) | 在 CLI 边界使用现有上下文贯穿建单和记账，给工单写同一测试批次。成功和失败都断言三张表的来源、名称、Agent 批次、测试批次。按该批次在后台能查到记录。历史数据如需核对，只按可关联的评测工单核实。 |
| **P2** | **删除中间分镜后追加会有两个同序号镜头。** 本地 API 创建 A、B、C，删除 B 再新增 D，活动顺序落为 A=0、C=2、D=2。子项目读取只按该字段排序，Go ZIP 清单还会按 ID 打破平局，编辑器与导出对同序数据的解释可能不同。[创建](../../backend/app/domain.py#L2444) · [读取](../../backend/app/domain.py#L987) · [ZIP 清单](../../backend/tools/exportworker/repository.go#L293) | 在已有子项目锁内分开计算数量上限和尾序号，给已有同序数据定义统一、可重复的读取顺序。验证删除中间镜头、追加两镜、重新打开，以及导出清单的相对顺序。 |
| **P2** | **分镜 PATCH 的演员列表与随后 GET 不一致。** 对已有一名演员的分镜只修改歌词，实际 PATCH 响应为零人，GET 仍返回一人。数据保留在库内，错误出现在响应组装。[更新](../../backend/app/domain.py#L2470) · [响应](../../backend/app/domain.py#L2484) | PATCH 与 GET 共用持久化选角的读取逻辑。分别测省略演员字段、显式空列表、替换一人，每次都核对 PATCH 与 GET。 |
| **P2** | **人物编辑输入新风格，保存后刷新会回到原风格。** 可自由输入的新名称还没有 ID，前端先发 PATCH，随后才创建分类并把新名称写入本地人物。用实际 TS 方法与内存 API 替身验证了调用顺序。相邻的删除路径也先移除本地人物、选角与分镜关联，DELETE 失败没有恢复动作。[风格输入](../../src/components/AssetLibrary.vue#L541) · [保存](../../src/stores/project/characters.ts#L313) · [删除](../../src/stores/project/characters.ts#L325) | 复用创建人物时“先取得分类 ID”的流程，再更新人物。删除等待服务端确认，失败保留原列表与编辑框。验收新分类保存后重载、删除失败可重试、系统人物只读。 |
| **P2** | **多参考提示词优化器会跳回旧任务。** A 在轮询时选中已完成的 B，A 的查询完成后会无条件覆盖当前记录，还可能再次启动定时器。实际 TS 方法用延迟响应替身复现了 B → A。[查询回写](../../src/components/AdminPromptOptimizerPanel.vue#L231) · [历史选择](../../src/components/AdminPromptOptimizerPanel.vue#L272) | 将列表记录更新与当前选中 ID 分开，切换/卸载时使旧查询失效。测试“选 B 后 A 返回”与“卸载后 A 返回”，分别断言选中项和待执行定时器。 |
| **P2** | **ASS 导入在音频校验前写入 OSS。** 合法 ASS 加非法音频，实际 API 返回 422，模拟存储已接收一次 ASS 写入，创建的任务为零。[先写入再校验的位置](../../backend/app/main.py#L515) | 两个文件均通过格式、长度和可解析性校验后开始写对象。保留现有超长分镜零上传用例，再覆盖无效 MP3 的零写入。 |
| **P2** | **两个耗时面板对 P95 取值不同。** 后端向下取整，浏览器采用最近秩的向上取整。给同一组 10、20、1,000 ms 样本，结果分别是 20 与 1,000 ms。[后端](../../backend/app/admin.py#L1446) · [浏览器](../../src/perf.ts#L85) | 约定一个分位数定义，给两个实现相同的固定样本和断言。端到端耗时与服务端耗时仍可各用自己的采样窗口。 |

## 三、大文件拆分清单

### 后端

| 文件 | 行数 | 建议边界与动手顺序 |
| --- | ---: | --- |
| [domain.py](../../backend/app/domain.py#L376) | 3,839 | 54 条路由。先提取 `owned_project/task/line`、可见人物和共享查询。依次迁移项目/子项目、人物与分类、分镜读写。分镜受理与执行分别迁出。导出单独成组，区分清单/受理、进度发布、执行。已有 `mv_export.py` 与 ZIP 路径共享进度锁，应只有一个锁表实例。 |
| [main.py](../../backend/app/main.py#L213) | 1,369 | 30 条路由。先迁模型目录查询，再按认证/会话、上传与 ASS 导入、图片/视频受理、工单查询/SSE、Chat 迁移。保留 `app.main:app`、生命周期、中间件顺序和路由装配。图片/视频的并发、快照和配额仍由同一受理事务控制。 |
| [admin.py](../../backend/app/admin.py#L101) | 2,735 | 62 条管理路由、2 条公开目录路由。先拆歌曲库/通用分类、提示词版本管理，再拆监控/日志、工单/费用对账、模型实验。将 `domain.py` 中的用户管理与 API 错误入口放进对应管理模块。逐个核对细粒度权限、审计和路由匹配顺序。公开的模型目录保持普通用户可读。 |
| [providers.py](../../backend/app/providers.py#L392) | 2,014 | 先抽错误类型、查询调度器与超时计算，解除现行 `all_in_one.py` 反向导入。再将历史协议的原单查询、响应解码和结果恢复按协议归拢。保留现行创建、原单查询及结果归档的不同语义，覆盖历史记录没有新字段、查询失败和受理结果不明。 |
| [storyboard_prompt.py](../../backend/app/storyboard_prompt.py#L529) | 1,368 | 沿 ASS 大纲/段重试、通用大纲、逐镜提示词、共享结构校验与调用记录拆。复用已有 `ass_storyboard.py`、`story_bible.py` 等已承担的职责。保留 v1/v2 入口、结构修复以及各阶段失败的用量记录。 |
| [seed.py](../../backend/app/seed.py#L115) | 1,054 | 启动种子函数独占 757 行。先把第 874 行起的失联分镜恢复移至任务恢复模块，然后按模型目录、系统人物、歌曲种子拆分。由原入口统一传入 session 和提交。覆盖重启两次、运营改名和软删除记录。 |
| [jobs.py](../../backend/app/jobs.py#L595) 与 [worker.py](../../backend/app/worker.py#L59) | 1,027 / 619 | 最后处理。先提取纯状态映射、池容量判定和 runner 选择，再拆领取与续租、失租恢复、交付落库。媒体资产、用量和终态目前在一次提交内完成，传入同一 session。覆盖重复交付、旧 Worker 失租后回写、已获上游任务号只恢复查询。 |
| [models.py](../../backend/app/models.py) 与 [runninghub.py](../../backend/app/runninghub.py) | 772 / 622 | 次要。前者主要是共享 ORM 声明，保留统一 metadata 和 Alembic 导入路径。仅在修改具体领域模型时分组。后者包含历史工作流模板与协议，先核对历史读取/恢复调用方，按需分开纯模板和协议解析。 |

**后端拆分的第一刀具体落在三处。** `main.py` 依赖 `domain.py` 的归属查询，后者又回头从 `main.py` 导入模型校验。Worker 直接从路由文件导入四个执行/恢复入口。定制通用批量受理也回头使用路由文件的私有入队函数。先提取这三组共享能力，让 HTTP 与 Worker 都调用同一领域实现。单纯给原文件加一层重新导出，无法自动把测试替身转移到新实现查找依赖的位置。[归属查询](../../backend/app/main.py#L53) · [反向模型依赖](../../backend/app/domain.py#L909) · [Worker](../../backend/app/worker.py#L19) · [批量受理](../../backend/app/custom_storyboard.py#L65) · [现有测试替身](../../backend/tests/test_user_journey.py#L114)

### 前端

| 文件 | 行数 | 建议边界与验收重点 |
| --- | ---: | --- |
| [AdminConsoleView.vue](../../src/views/AdminConsoleView.vue#L139) | 1,357 | 壳层只保留权限导航、按用户恢复栏目和面板装配。拆用户管理、工单列表、请求/LLM 日志与详情、性能页。各面板持有自己的筛选、分页、加载和迟到响应保护。先解除下表退役面板的静态依赖，核对普通管理员可见项、分页与 Agent 批次筛选。 |
| [AssetLibrary.vue](../../src/components/AssetLibrary.vue#L94) | 1,274 | 分为分类管理、人物网格、上传/压缩、人物编辑与重新生成。把 scoped 样式随对应模板移动，跨组件持久状态继续使用现有 store。先覆盖新分类重载、失败重试、预览不触发编辑及系统人物只读。 |
| [AdminPromptOptimizerPanel.vue](../../src/components/AdminPromptOptimizerPanel.vue#L224) | 1,101 | 先修任务选中与轮询，随后拆参考素材/输入、任务历史与结果、H3 视频生成三个面板。保留显式渠道和选用参考的顺序，断开页面观察时保留服务端任务。 |
| [GeneralStoryboardModal.vue](../../src/components/GeneralStoryboardModal.vue#L204) | 962 | 拆分类选角、镜数/时长/模型能力联动、随机与定制两类提交。父组件持有一份表单草稿，批量费用确认沿用已有报价逻辑。验收无选角、强制选角、固定秒数模型和取消批量提交。 |
| [ShotDetailModal.vue](../../src/components/ShotDetailModal.vue#L187) | 962 | 拆历史版本与预览、选角、场景/镜头表单。保留单份草稿，按分镜 ID 加载历史并忽略迟到保存。选用历史版本持久化后才能作为导出输入。 |
| [SongSidebar.vue](../../src/components/SongSidebar.vue#L209) | 863 | 拆项目树/拖拽、项目操作菜单、后台进度观察。当前可见页每 30 秒翻完项目列表，仅回填非当前任务的视频进度。另开性能 PR 实测，再决定增量查询策略。 |
| [api/domain.ts](../../src/api/domain.ts#L422) | 778 | 按项目读取、人物资产、分镜、媒体生成、导出分文件。大纲和导出两套 SSE 读取共用解帧器，各自保留事件校验、取消和重连策略。第一阶段保留原路径的具名导出，覆盖分页、分段事件、断线和登出取消。 |
| [ScriptEditor.vue](../../src/components/ScriptEditor.vue#L185) 与 [ScriptLine.vue](../../src/components/ScriptLine.vue) | 682 / 660 | 编辑器拆列表定位/拖拽、大纲进度、批量报价确认。行组件拆提示词与媒体展示、行级操作。把弹窗开闭责任留在拥有草稿的一层。保留新增行定位、批量取消、当前版本刷新。 |
| [PlayerPanel.vue](../../src/components/PlayerPanel.vue#L186) 与 [TimelinePanel.vue](../../src/components/TimelinePanel.vue) | 595 / 429 | 先拆全屏与控件，再按需求拆媒体元素同步。Pinia player 继续维护唯一播放时钟，验证连续播放两段、拖动定位、ASS 音频偏移与全屏退出。 |
| [AdminServerMonitoringPanel.vue](../../src/components/AdminServerMonitoringPanel.vue)、[AdminStoryboardOptionsPanel.vue](../../src/components/AdminStoryboardOptionsPanel.vue) | 717 / 568 | 按监控图表、告警与维护操作拆前者。分类树、节点表单和保存操作拆后者。保留权限、刷新时选中项及失败反馈。 |
| [StoryboardOutlineModal.vue](../../src/components/StoryboardOutlineModal.vue)、[MagicScriptModal.vue](../../src/components/MagicScriptModal.vue)、[types/index.ts](../../src/types/index.ts) | 596 / 578 / 514 | 前两者优先迁大纲展示区块、ASS 选择与参数区块。类型按工作区、镜头、生成、导出域随调用方迁移，沿用统一类型入口。 |
| `AdminRunningHubPanel.vue`、`AdminKlingPanel.vue`、`AdminH3ComparisonPanel.vue` | 1,147 / 722 / 595 | 前两个已从可选导航移出，但仍由管理页静态导入，第三个由 RunningHub 引入。生产模式内存构建证实三者都进入同一个后台 JS 块，整块 155,792 B、gzip 45,484 B。先解除不可达入口的引用，重测块大小并核对现有退役接口行为。上述数字是整个块的基线。 |

其余超过 300 行的组件可随下一次对应业务改动拆分，包括 `ProjectMaterialActions` 400（导出操作/进度观察），`AdminSongEmotionProfilesPanel` 390（筛选列表/编辑），`CreativeVideoModal` 367（参考素材/创意草稿），`AppHeader` 355（账户与项目控件），`AdminPromptDetail` 355（版本详情/操作），`AdminVideoBillingDetailModal` 321、`AdminVideoBillingPanel` 310（账单展示与查询），`AdminChatComparisonPanel` 307（结果卡片）。单纯外置 CSS 会减少行数，模板、状态与请求之间的依赖仍需单独检查。

### 测试与 Go 导出

| 文件 | 建议 |
| --- | --- |
| `test_generation_jobs.py`（3,181 行，84 个测试函数） | 拆为工单生命周期、领取/恢复、媒体交付/对账、历史协议。先提取建单 fixture。另一个测试文件直接导入它。现有清场 SQL 会把共享测试库内所有活跃工单改为失败，先让数据和清理只作用于当前用例，再验证分组单跑及正反执行顺序。基线第 1,370 行 · [跨文件引用](../../backend/tests/test_review_remediation.py#L117) |
| `projectStore.test.ts`（2,042 行，61 项） | 按工作区与账号切换、人物、大纲/逐镜、批量视频、导出、播放时钟拆，继续从公开 store 操作。保留跨模块恢复旅程，集中重置共享时钟、监听器和 mock。 |
| `test_storyboard_quality.py`（1,112 行，39 个测试函数） | 分为 ASS 大纲、通用大纲、逐镜质量、段重试。共享构造器与期望分开。其余五个 500–800 行的后端测试涵盖多用户、视频结算、提示词、身份照脚本及跨域回归，优先随对应业务 PR 迁移最相关用例。 |
| [ass-user-journey.spec.ts](../../e2e/user/ass-user-journey.spec.ts#L329)（605 行）、[digital-human-headshot.spec.ts](../../e2e/user/digital-human-headshot.spec.ts#L49)（615 行） | 提取认证、模型目录和未知请求拦截到仅供本地 mock 使用的 fixture。各旅程保留自己的交互步骤、请求体断言和失败场景，避免拆散唯一的完整 ASS 流程。 |
| [Go 导出 Worker](../../backend/tools/exportworker) | Compose 的素材 ZIP Worker 使用 Go，本地 inline 路径还有 Python 实现。Go 最大实现文件 `zip64.go` 为 464 行，当前优先补验收。常规 CI/预检未执行这个模块的 `go test`。本地验证 4 项通过，PostgreSQL 生命周期 1 项按条件跳过。把普通 Go 单测接入常规 CI。完整预检使用独占临时库建立测试工单，再显式运行 PG 用例。对两种实现用同一份清单核对选中资产、ZIP 成员名称/顺序、取消、最终状态。[预检](../../scripts/preflight.py#L19) · [PG 用例前提](../../backend/tools/exportworker/repository_test.go#L15) · [Compose 服务](../../docker-compose.yml#L160) |

## 四、两项值得测量的性能优化

1. **侧栏进度刷新。** `fetchSongProjects(true)` 每次拉完全部项目页，后端每页还会读取子任务并汇总视频及导出状态。用 1 页与多页项目的本地夹具比较固定可见窗口内的请求数、返回字节和查询耗时，再决定按任务 ID 批量取进度或返回变化项。保留页面重新可见、其他页签发起生成后的校正。[刷新触发](../../src/components/SongSidebar.vue#L209) · [客户端翻页](../../src/api/domain.ts#L36) · [服务端聚合](../../backend/app/domain.py#L524)
2. **监控采样字段。** 默认定时器每 30 秒采样一次。每轮加载过去一小时的终态工单与完整 LLM 日志 ORM 对象，后者包含请求消息和响应全文，实际聚合只读状态、耗时与 token。先选取必要列，用同批夹具验证聚合结果一致，再对比查询传输量、采集耗时和峰值内存。两项均未测线上负载。[定时器](../../scripts/install-monitoring-systemd.sh#L24) · [工单查询](../../backend/app/server_monitoring.py#L64) · [日志查询](../../backend/app/server_monitoring.py#L96)

## 五、实施顺序与合并条件

每个阶段可拆成多个独立 PR。行为修复、性能改动、文件搬迁分别提交，方便审查和逐项回退。

| 阶段 | 建议交付 | 合并条件 |
| --- | --- | --- |
| 1 · 先修可复现问题 | 首个 PR 修评测归因。分镜顺序与 PATCH 回包、人物保存、轮询、上传及 P95 按业务分别修。先为各自失败路径写断言。 | 第二节的用例先能暴露原问题，再对修复版通过。费用归因用假供应商，核对三张表。 |
| 2 · 建立拆分基线 | 测试先提 fixture、限制清理作用域，保存路由方法/路径、典型成功/失败响应、当前 404/409/410、权限与 Agent 筛选。Go 常规测试独立接 CI。 | 拆前拆后收集到相同业务用例，拆出的组可独立跑。真实 DB 用例单列运行结果。当前跳过不能算覆盖。 |
| 3A · 后端先清依赖方向 | 提取归属/模型查询与进度发布。先迁人物、项目读写及管理内容路由，再迁分镜 CRUD、导出受理、分镜执行。每次只搬一个域，并同步改实际导入点与 mock。 | 子项目切换、软删除、跨用户、角色授权和只读系统人物回归。API 与 Worker 共享领域实现。比对路由清单、返回与错误语义，保留 SSE 重连和旧媒体读取。涉及导出先与当前 Go 工作区改动合并对齐。 |
| 3B · 前端可并行 | 首个 PR 解除不可达后台面板静态依赖、核对构建块。然后按用户/工单/日志拆控制台，并分别拆资产库、提示词优化器。通用分镜与镜头详情两个各 962 行的弹窗各开独立 PR，客户端 API 先保持旧导出。 | 管理栏目角色权限、分页/筛选、按账号恢复、编辑失败保留草稿、迟到响应、嵌套弹窗焦点和播放连续性均有对应测试。以相同设置对比后台构建块。 |
| 4 · 生成内核与性能 | 按需拆提示词、种子、供应商查询调度，最后拆工单领取和交付事务。两项性能优化另开 PR，保留前后测量条件。 | 验证同参复用/异参冲突、失租恢复、Agent 三头与工单/账本一致、资产用量终态原子提交、OSS 新写/历史 TOS 读取。待核查只查原单，已取消的导出保持终态。中间件并发与租约用真实临时 PostgreSQL/Redis 验证。 |

建议第一批并行分工为 **后端修评测归因、前端修人物风格保存、测试梳理工单 fixture**。下一批才开始搬路由和管理面板。这三个首单可分别合并，验收条件分别是三张表归因一致、刷新后分类一致、测试分组可独立执行。

### 验收入口

- 前端每个 PR 跑对应的 `npm run test:unit:user` 或 `npm run test:unit:admin`。用户旅程用本地 mock Playwright，例如 ASS 冒烟、人物头像、播放器全屏。管理 API/UI 改动按测试环境跑 `npm run test:admin` 并显式指定目标。
- 后端先从 `backend/` 跑对应 pytest，例如 `tests/test_multi_user.py`、`tests/test_user_journey.py`、`tests/test_admin_console.py`、`tests/test_worker_delivery_atomicity.py`、`tests/test_export_recovery.py`。公开 API、权限或旅程变化追加对应 Playwright。
- 提交前 `make preflight-lite`，发布前 `make preflight`。纯结构拆分沿用现有表和模型注册，涉及数据库结构单独走 Alembic。后续部署按测试服先验收及正式服明确授权执行。

### 审查阶段的验证（实施前）

- 前端全量 Vitest 56 个文件、310 项通过。本地 Chromium 的 ASS mock 主旅程 1 项通过。
- 后端请求记录与超长 ASS 导入的针对性 pytest 共 10 项通过。另以本地 TestClient、一次性 SQLite、内存存储复核了分镜排序、PATCH 回包及 ASS 上传顺序。
- Agent 评测归因用实际脚本、内存 SQLite、上游替身验证成功/失败两条路径。人物新分类与任务轮询使用实际 TS 方法和内存替身复核。
- Go 导出模块普通测试 4 项通过，真实 PostgreSQL 生命周期测试跳过。Vite 使用生产模式内存构建核对管理页依赖。
- 本次未执行全量后端 pytest、完整预检、远程环境或线上负载测试。没有触发真实模型生成或部署。交付变更仅为本报告。


## 六、本地实施与验收

七个审查问题均已修复。CLI 用假供应商覆盖成功与失败，两条路径都核对工单、用量和 LLM 调用日志的来源及批次。分镜保留尾序号并对历史平局按 ID 排序，PATCH 回读持久化选角。人物分类先取得 ID 再保存，删除失败保留人物。优化器只允许当前选中的任务更新详情，ASS 与 MP3 均通过校验后才上传，前后端延迟面板统一采用最近秩 P95。[费用归因用例](../../backend/tests/test_outline_evaluation.py) · [分镜、上传与分位数](../../backend/tests/test_workspace_api_contracts.py) · [人物编辑](../../tests/user/characterPersistence.test.ts) · [优化器轮询](../../tests/admin/optimizerTaskSelection.test.ts)

### 拆分落点

| 范围 | 本地结果 |
| --- | --- |
| 后端路由 | `domain.py` 3,839 → 28 行，`admin.py` 2,735 → 37 行，`main.py` 1,369 → 186 行。原有 135 个 OpenAPI 路径逐项比对，方法、响应和组件契约一致。新增侧栏进度接口。 |
| 生成内核 | `providers.py` 2,014 → 17 行，`storyboard_prompt.py` 1,368 → 8 行，`seed.py` 1,054 → 16 行。`jobs.py` 1,027 → 444 行，`worker.py` 619 → 247 行。领取、失租恢复、分派和交付各有入口。新增长时间中断后按原快照重放的用例。 |
| ORM 与历史协议 | 44 张表按业务分组，同一份 metadata 供 Alembic 使用。对比拆前拆后在 PostgreSQL、SQLite 编译的建表与索引 DDL，结果逐字一致。RunningHub 的静态工作流与历史客户端分开。应用 Python 文件目前最长为 486 行。 |
| 前端 | 管理页 1,357 → 227 行，资产库 1,274 → 163 行，优化器 1,101 → 194 行。通用分镜与镜头详情从各 962 行降到 297、286 行。侧栏、脚本编辑器、行组件、播放器、时间轴及其余在用超限组件均按交互和状态归属拆分。超过 300 行的 Vue 文件从 25 个降到 3 个，均为已脱离生产依赖图的退役实验面板。12 月 10 日已删除三者，现为 0 个。 |
| 客户端与测试 | API 和类型保留统一导出。大纲和导出共用可取消的 SSE 解帧器。工单测试按 11 组、大纲质量按 4 组、Pinia 公共行为按 7 组独立运行。工单数据使用用例独占数据库。ASS 与人物完整浏览器旅程共用本地认证、模型和拦截 fixture。 |
| Go 与 Python 导出 | 普通 Go 单测接入轻量预检和 CI。完整预检用独占 PostgreSQL/Redis 跑领取、续租、失租接管、并发与跨项目调度。两种实现对同一份合成清单核对资产选择、ZIP 名称/顺序、提示词文件和取消/完成终态。 |

模块位置见[架构索引](../ARCHITECTURE.md#代码入口与职责)。新测试入口包括[工单恢复](../../backend/tests/test_jobs_worker_recovery.py)、[侧栏权限与分页](../../backend/tests/test_sidebar_video_progress.py)、[可见性与迟到响应](../../tests/user/sidebarVideoProgress.test.ts)、[Pinia 跨模块旅程](../../tests/user/projectStoreJourney.test.ts)、[共享 SSE](../../tests/user/streamResilience.test.ts)及[跨语言清单验收](../../scripts/local_export_worker_proof.py)。

### 性能实测

侧栏基准使用本地内存 SQLite 与实际 FastAPI 处理函数。每个项目 1 个任务、2 个镜头，1 镜有视频。旧路径按 100 个项目分页，新路径按最多 500 个任务分页。一次预热后取 5 次计时的中位数，HTTP 字节按未压缩紧凑 UTF-8 JSON 计，时间从开始读取到组装完所有页。每个任务的新旧计数逐项比较。

| 每次刷新 | HTTP 页数 | SQL 次数 | 响应字节 | 服务端耗时 |
| --- | --- | --- | --- | --- |
| 60 个项目 | 1 → 1 | 4 → 2 | 20,951 → 2,122 B | 19.23 → 6.32 ms |
| 220 个项目 | 3 → 1 | 12 → 2 | 78,213 → 8,062 B | 103.81 → 15.55 ms |

监控使用 200 条终态工单和 200 条 LLM 调用，每条含两份各 8 KiB 的合成正文。对同一时间点与样本运行基线和新采集器，聚合输出一致。读取的 SQL 列值按 UTF-8 折算为 **6,607,569 → 19,789 B**（不含协议开销），查询仍为 3 次。5 次计时中位数 **69.48 → 12.43 ms**，单独用 `tracemalloc` 测得的 Python 峰值 **9,313,002 → 207,428 B**。此数据只反映上述本地夹具。

生产模式 Vite 内存构建检查了所有输出 chunk 的模块图。三个退役面板均已移出，管理页 JS 从 **155,792 → 119,948 B**，在同一压缩口径下 gzip 从 **45,484 → 35,846 B**。

### 验证环境与记录

- 前端全量单测覆盖 65 个文件、320 项。29 项本地 Chromium 工作区及管理模型配置场景通过，包含两个真实本地媒体片段的全屏连续播放。另以真实 API、一次性 PostgreSQL/Redis、合成管理员、账单、监控与部署标识跑 `npm run test:admin`，管理 API 和两个角色的浏览器场景均通过。
- 工单与大纲相关的 163 项 pytest 按文件正序、反序分别通过。数据库场景另行启用两个默认跳过的测试，分别验证 PostgreSQL 迁移等候旧写事务，以及失败恢复回滚，均通过。本地完整预检的阶段和指纹由 `.codex-build/preflight/passed.json` 记录。
- 一次早期旅程测试遗漏了拆分后的上传替身，使参考图及缩略图两个测试对象实际写入历史 TOS 的 `mv/test/references/` 前缀。12 月 10 日已逐一比对对象大小与 ETag 并删除，两个删除请求均返回 204，随后分别查询对象均返回 404。另一次文本测试以虚拟凭据发出请求并收到上游 401，未取得生成结果。已修正替身、禁止 pytest 经真实 HTTP 传输或套接字访问外网，并将媒体写入入口限定为当前环境 OSS。历史 TOS 读取与原图签名保留。[存储约束](../../backend/app/storage.py) · [离线回归](../../backend/tests/test_offline_network.py)
- 交付范围为当前本地工作区，包含审查开始前已有的 Go 导出与验收改动。未部署或执行真实供应商生成验收。

12 月 10 日的清理与后续逐 API 审查见[API 审查与优化计划](2026-12-10-api-review.md)。
