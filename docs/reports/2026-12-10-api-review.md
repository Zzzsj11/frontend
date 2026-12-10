# API 审查与优化计划 · 2026-12-10

本报告保留审查时的基线。后续变更和同夹具对照见[API 优化实施与验收](2026-12-10-api-implementation.md)。

本次从运行时 FastAPI OpenAPI 枚举出 **136 条路径、159 个方法与路径组合**。其中 69 个操作在 `/api/admin/` 下，其余 90 个包括用户、认证和基础设施接口。逐项定位到处理函数，沿重点路径核对 Vue 调用方、权限依赖、实际 SQL 和对外响应。注册清单也包含在 all-in-one 环境统一返回 410 的历史接口。文末给出全部入口。

建议首先处理两条可能改变业务结果的路径。历史分镜已有可用视频时仍可能进入付费生成候选，管理员同时发起账单核对也可能产生两张工单。随后集中优化工作区轮询、导出受理和监控历史读取，这些路径分别反复读取大 JSON、在用户行锁内多次往返数据库，或把仅供最新状态使用的诊断数据发给浏览器。

## 测量口径

请求在本机对真实处理函数或应用发起，使用合成记录、SQLite 与 Redis 替身。涉及历史分镜的验证使用前端实际映射及进度逻辑；涉及平台请求的验证使用替身。SQL 次数以各处注明的范围为准，直接调用处理函数的数字不含 HTTP 鉴权。SQL 列值大小按所读值的 UTF-8 大小计算，响应大小按各实验所注明的 JSON 序列化口径计算。它们用来定位浪费，不能换算成生产 PostgreSQL 延迟或带宽。审查期间真实模型调用为零。

## 工单、会话与账号 API

### P1 · 生成状态轮询读取了整份输入，查询单个工单还会写 Redis

`POST /api/generations/status` 已经按用户和有效工单批量读取，但每行仍选取完整 `request`、`result`。120 个排队视频工单，每个含 8 KiB 合成提示词，**1 次 SELECT 取回 990,960 B，响应只有 15,361 B**。加载输入的实际原因是失败核查依赖几个 JSON 字段。建议普通排队、运行态只选状态、进度及所需标量；异常和旧数据用 SQL JSON 投影或单独按 ID 批取核查字段，终态结果按工单类型投影。活动任务列表复用同一套公开状态语义。验收覆盖旧记录、人工核查、自动核查、首次结果确认及两名用户的隔离。[批量状态](../../backend/app/api/generation_queries.py#L83) · [核查判定](../../backend/app/job_runtime/state.py#L38)

`GET /api/generations/{job_id}` 和对应 `/events` 调用的 `jobs.get` 会在查询后无条件写缓存并发布事件。对同一未变化工单连续读取两次，观察到 **2 次 SELECT、2 次 Redis SET、2 次 PUBLISH**。SSE 每秒执行一轮，浏览器端去重发生在这些操作之后。此外，构造一张仍在自动核查的失败工单后，事件流发出 `running / auto_reconciling` 随即关闭。建议把授权读取与状态变化通知分开，以公开状态决定事件流终点；保留撤销会话检查和丢失通知后的数据库补读。验收应断言重复 GET 不发布，核查中持续观察至真正终态。[工单读取](../../backend/app/jobs.py#L411) · [Redis 写入](../../backend/app/redis_store.py#L139) · [SSE 结束条件](../../backend/app/api/generation_queries.py#L205)

### P1 · 用户工单应按任务类型返回结果，内部对账与诊断保留独立权限

生成提交、工单详情、状态批查和 SSE 有多处共用原始结果。单条工单还会输出供应商任务 ID、幂等键，图片或视频归档可带上游 `sourceUrl(s)`，部分结果可含 `usage.platformBilling`。这些字段的实际值取决于供应商和工单类型。当前图片消费方主要读取归档 URL 和缩略图，视频消费方读取归档媒体、封面、时长等。建议为各任务类型明确公开结果字段、允许缺省值及历史数据回退，在提交、轮询和 SSE 复用同一序列化函数。前端依赖盘点须包含创意、文本、分镜、导出及管理诊断；保留原始工单、Agent 批次与用量记录供管理和对账。验收用两位用户、历史结果、签名来源 URL、核查与重试场景，逐字段比对契约。[工单契约](../../backend/app/job_runtime/state.py#L114) · [归档字段](../../backend/app/platform_archive.py#L61) · [图像使用方](../../src/api/imageGen.ts#L83) · [视频使用方](../../src/api/mediaGen.ts#L167)

### P2 · 对话目录和权限探测承担了读取正文的成本

`GET /api/chat/sessions` 对一个拥有 75 个会话、每份系统提示词 4 KiB 的用户，**1 次 SELECT 取回 313,105 B，再串行执行 75 次 Redis GET 获取事件序号，返回约 6.95 KB**。改为仅取摘要列，批量获取事件游标并增加可选分页，保持原排序；需要保留 Redis 不可用时的原行为。单条会话的 70 条 2 KiB 消息样本，详情返回约 145.5 KB。详情页面确实要展示消息，可用游标渐进加载；interrupt 与 events 建连仅需权限或摘要，现在也复用完整详情查询。为这两条路径单独查询所有者、软删除状态和必要的会话字段。发送消息供模型使用的上下文要独立验收。[会话读路径](../../backend/app/chat.py#L79) · [中断与事件](../../backend/app/api/chat_sessions.py#L61)

### P2 · 批量视频受理可以复用窄查询，保留逐项准入语义

`POST /api/generations/videos/batch` 最多 200 项，当前逐项执行单条受理逻辑。验证人物身份图时查询整个人物实体，只需头像与缩略图两列。每次批次已经缓存有效模型的上游目录。原始模型与最终选定模型有可能不同，应先批取本次所需模型和可见人物的必要列，再复用相同配置、逐项验证最终模型与费用。优先处理可独立验证的两列投影。批次验收须包含跨用户资产、重复请求、过期目录、新建与重放混合、整批回滚和配额竞争；按现行事务边界保留锁、扣额/用量、提交后分派，以及“重放旧请求先于校验新配置”的顺序。[身份图片查询](../../backend/app/api/videos.py#L33) · [单条受理](../../backend/app/api/videos.py#L139) · [批量入口](../../backend/app/api/videos.py#L287)

### P2 · 平台目录与额度需要明确普通用户能看到的字段

`GET /api/model-options/{model}/channels` 对上游响应作基础校验后返回整份字典；`GET /api/aigc/models` 也需要明确嵌套目录字段。为用户侧响应定义字段白名单，保留选择器使用的渠道标识、名称、可用性和优先级，以及确有消费者的模型能力。这样上游新增诊断字段时可以独立决定是否公开。缓存键需区分环境、模型和影响可见性的上下文。[渠道接口](../../backend/app/generation_preferences.py#L138) · [模型目录](../../backend/app/admin_routes/public_models.py#L31) · [前端偏好](../../src/stores/generationPreferences.ts#L10)

`GET /api/account/all-in-one-credits` 按环境的平台 Key 查询额度，任何已登录用户都能在顶栏悬浮提示看到该 Key 的掩码前缀、总额、已用及预占。当前 UI 确实消费这些字段，需产品确认这是否为预期的共享财务视图。若普通用户只需知道能否继续生成，可只给可用余额和更新时间，明细交给有相应权限的角色。当前每个可见页签每五分钟刷新，可按环境及 Key 代际短时合并请求，同时保留手动刷新和不可用状态。[用户接口](../../backend/app/api/accounts.py#L41) · [额度来源和返回字段](../../backend/app/balance.py#L302) · [顶栏实际用途](../../src/components/AppHeader.vue#L9)

## 用户工作区 API

在一次性 SQLite 内存库中调用当前路由函数，用 SQLAlchemy 记录实际 SQL 次数和载入字段。人物样本采用仓库内 32 名系统人物，另加 1 名私有人物。分镜与导出样本包含 12 个子项目，每项 10 镜，每镜 4 个视频版本。字节数分别注明 HTTP 响应或 ORM 字段，不代表 PostgreSQL 延迟。派发器使用本地替身，未访问外部模型、媒体或业务数据库。

### P1　已有历史视频的分镜仍会进入批量生成候选

`GET /api/tasks/{task_id}?history=0` 返回当前选中版本，并用 `shotAssetCount` 统计未删除且 `video_url` 非空的版本。单镜详情返回全部未删除版本，客户端缺少 `shotAssetCount` 时用数组长度填充 `shot.assetCount`。因此，同名字段随读取路径有两种含义。侧栏以 URL 或计数判定完成，批量报价和执行则读取由数组长度推导的 `shot.status`。[任务查询](../../backend/app/workspace/tasks.py#L80) · [映射](../../src/api/storyboardLines.ts#L103) · [侧栏](../../src/utils/videoProgress.ts#L3) · [批次执行](../../src/stores/project/media.ts#L249)

用真实后端响应执行前端映射，得到以下结果。批量候选一列按提示词已就绪且不在人工核查的分镜计算，未发起生成。

| 同一镜头的资产状态 | 读取路径 | 返回版本数 | 前端 assetCount | 视频状态 | 侧栏完成 | 进入批量候选 |
|---|---|---:|---:|---|---|---|
| 4 个非空视频 URL，均未选中 | 紧凑详情 | 0 | 4 | none | 是 | 是 |
| 4 个空 URL，其中 1 个被选中 | 紧凑详情 | 1 | 0 | done | 否 | 否 |
| 同上 | 单镜全历史 | 4 | 4 | done | 是 | 否 |

建议新增明确的 `availableVideoCount`，在两种响应均按非空 URL、未删除计数。历史列表继续保留完整条目和选中标记。侧栏、批量报价、执行和恢复共用同一可用视频判定，手动重生成照常提供。验收同时覆盖上述两种样本、已删除视频以及正常选中视频，断言打开历史前后完成数一致，并用派发替身核对批次成员。[历史详情合并](../../src/stores/project/storyboard.ts#L396) · [批量报价](../../src/components/ScriptEditorToolbar.vue#L28)

### 其他可验证的优化

| 优先级和端点 | 实测与影响 | 兼容改法与验收 |
|---|---|---|
| P1　`POST /api/projects/{project_id}/material-exports` | 12 个子项目一次受理执行 30 SELECT、24 UPDATE、24 INSERT，共 78 条。PostgreSQL 受理事务从锁定用户行开始，各子项依次查两次角色名、清理旧记录并写入导出和工单，同一账号的其他受理操作可能等待。 | 按项目批量读取两类角色并保留命名顺序，批量软删除旧失败记录，分阶段写入导出和工单。用 1、12、100 子项比较 SQL 次数，检查同账号重复提交、配额、同一批次和失败回滚。[受理入口](../../backend/app/material_exports/export_routes.py#L120) · [受理循环](../../backend/app/material_exports/admission.py#L65) · [命名查询](../../backend/app/material_filename.py#L24) |
| P1　`GET /api/tasks/{task_id}?history=0` 与单镜详情 | 10 镜紧凑详情 13 SELECT，10 个当前视频的工单载入 123,040 B 的 request/result，镜头资产另载 40,960 B 的 prompt。响应只用工单 ID 和时间计算耗时。单镜全历史亦读取完整工单。 | 两条路由共用窄列耗时查询，只取 ID、创建、开始和结束时间。资产查询排除未序列化的 prompt。对比现有 JSON、耗时、历史排序和空值，同时断言 SQL 不读取上述大字段。[任务详情](../../backend/app/workspace/tasks.py#L98) · [单镜详情](../../backend/app/storyboards/line_read.py#L128) |
| P1　`GET /api/tasks/{task_id}/storyboard-outline/events` | 每 750 ms 检查会话并读整个任务。连续 3 次进度相同，含首读共 7 SELECT、65,740 B 配置载入，仅发送 1 条事件。 | 先仅选 status 和 JSON 中的 outlineProgress，保留会话撤销、归属与软删除检查。验收进度不变不重复推送、更新后可见、终态关闭及登出失效。[事件流](../../backend/app/storyboards/outline_routes.py#L165) · [会话检查](../../backend/app/auth.py#L174) |
| P2　`GET /api/digital-humans` | 33 人完整响应 73,820 B。仅保留 ID、姓名、分类、缩略图、原图、说明、权限等 11 个候选展示字段为 24,629 B，减少 66.6%。工作区初始化会等待人物库与项目目录同时完成。 | 新增可选摘要视图，旧默认保留完整档案。核对网格展示、分类、原图预览、编辑和生成时的身份信息，在同一数据集量取响应字节。[人物响应](../../backend/app/workspace/characters.py#L124) · [首屏加载](../../src/stores/project/workspace.ts#L22) |
| P2　`PATCH /api/digital-humans/{human_id}` | 只改私有人物姓名，PATCH 返回原 styleId 和“未分类”，随后 GET 人物列表中该条记录却返回正确分类名。当前编辑器使用本地补丁，直接消费更新响应的客户端会展示错误。 | PATCH 按保存后的 styleId 解析可见分类，只有无分类时回退。验收只改名、换分类、清空分类的 PATCH 与随后 GET 一致。[更新](../../backend/app/workspace/characters.py#L232) · [响应组装](../../backend/app/workspace/characters.py#L124) |
| P2　项目及子项目排序 PATCH | `/api/projects/reorder` 对 120 项发出 120 UPDATE。`/api/projects/{project_id}/tasks/reorder` 对 12 项执行 1 SELECT 加 12 UPDATE。前端拖拽还会为每个 ID 再扫一次数组。 | 按账户和有效记录条件用分块 CASE 或 VALUES 更新，前端预建 ID 映射。验收前后顺序、部分排序、软删除和其他用户数据，并比较 10/100 项 SQL 次数。[排序端点](../../backend/app/workspace/projects.py#L103) · [前端排序](../../src/stores/project/workspace.ts#L259) |
| P2　素材导出计划与 Python ZIP 清单 | `GET /api/projects/{project_id}/material-exports/plan` 返回 85 B 的 12 个任务 ID，却载入 196,752 B 配置。Python 为 10 镜读取 40 个完整资产及 163,840 B 未用 prompt，最终归档 10 个视频。 | 计划端点投影 ID、标题和计数。Python 按 Go 相同顺序在 SQL 端选每镜 1 个有效版本，优先选中版，再按创建时间、ID 降序。用已有双语言 fixture 比对镜头次序、回退、软删除及 Markdown。[计划](../../backend/app/material_exports/bundle.py#L22) · [Python](../../backend/app/material_exports/manifest.py#L45) · [Go](../../backend/tools/exportworker/repository.go#L289) |

### 素材 ZIP 的选版时点需明确

`POST /api/tasks/{task_id}/material-exports` 及项目批量受理共用入队逻辑。实测批量受理后子包的 input_snapshot 为空，排队时正常切换首镜版本，Python Worker 使用的清单从版本 3 变为版本 1。项目文档明确“受理时固定名称”，对视频选版时点没有同样约定。若产品要求点击即定版，受理时固化有序资产引用，旧空快照继续按原路径读取；若保留领取时定版，应在下载界面说明。验收覆盖排队后换版、软删除和任务重试，分别核对 Python 与 Go 的 ZIP 内容。[入队](../../backend/app/material_exports/admission.py#L92) · [清单读取](../../backend/app/material_exports/archive.py#L29) · [原约定](../ARCHITECTURE.md#图片工单与素材下载接口)

项目目录和侧栏轮询已经使用集合查询。在该样本中，`GET /api/projects` 的 100 个主项目页含 12 个子项目，执行 4 SELECT，响应 18,816 B；`GET /api/sidebar/video-progress` 的 12 个计数只需 2 SELECT、440 B。两条路径继续作为验收基线，按归属、软删除、空 URL 和游标分页校验。[目录](../../backend/app/workspace/projects.py#L20) · [进度](../../backend/app/project_progress.py#L38)

## 管理端 API

以下路径均以 `/api/admin` 为前缀。测量使用隔离 SQLite、真实查询和合成记录。对比调用和工单调度使用替身，未访问供应商。示例大小为未压缩 JSON 的序列化大小，查询数不包含 HTTP 认证。

### P1｜并发对账会重复入队

`POST /video-billing/reconcile` 先查询进行中的工单，再以随机 ID 新建。两个请求同时查到空结果后，实测数据库出现两张工单，两次响应均为 `reused=false`，调度替身被调用两次。后台会重复扫描历史工单、查询供应商原账单。本次验证未观察到重复扣费。[入队判断](../../backend/app/admin_routes/billing.py#L238) · [工单 ID](../../backend/app/jobs.py#L110) · [历史查单](../../backend/app/video_billing.py#L429)

用事务锁或进行中工单的部分唯一索引保证全局单例，发生竞争时回读已有工单。验收时两个管理员并发请求应得到相同 `jobId`，只有一个响应表示新建，终态后仍可主动发起下一轮。

### P1｜用户面板看不到较晚创建的账号

`GET /users` 按创建时间升序，默认返回前 100 人，上限 500，没有翻页参数。合成 505 人时，即使指定 500，最后五人仍无法通过列表访问。前十人为管理员时，一页执行 11 次 SELECT，额外十次分别读取角色权限。前端直接使用默认参数。[用户列表](../../backend/app/admin_routes/users.py#L37) · [权限查询](../../backend/app/rbac.py#L17) · [用户面板](../../src/components/admin-console/AdminUsersPanel.vue#L10)

增加可选游标和账号搜索，用创建时间和 ID 确定顺序，批量读取当前页管理员的角色。验收应覆盖 505 人全量翻页、同时间戳、软删除和无权限访问，旧调用保留数组响应，页内 SELECT 数不随管理员人数增加。

### P1｜服务器监控读取整段历史后才抽样

`GET /server-monitoring` 将窗口内完整样本加载为 ORM 对象，再在 Python 中按步长抽点。30 秒采样、35 天上限对应约 100,800 条。实测 599 条样本返回 599 点，每点在容器及工作负载字段各放入 1 KiB 数据，结果序列化为 1,547,659 字节。面板每 30 秒轮询，曲线只消费 CPU、内存、磁盘和网络收发五个数值。[采样查询](../../backend/app/server_monitoring.py#L292) · [采集周期](../../scripts/install-monitoring-systemd.sh#L24) · [面板轮询](../../src/components/AdminServerMonitoringPanel.vue#L29) · [曲线字段](../../src/components/ServerResourceMetrics.vue#L9)

让数据库按时间桶返回有上限的曲线点，仅最新样本读取完整明细。先让面板选择轻量历史格式以兼容旧客户端。验收应覆盖 599 点与 35 天窗口、峰值、首末时间、最新容器明细与空窗口。

### P1｜模型对比等待上游时占用数据库连接

`POST /chat-comparison/run` 和 `POST /chat-comparison/general-outline` 共用认证读取过的数据库会话，等模型返回后才提交审计与用量。Chat 路由在模型替身入口实测事务活跃、连接仍被借出。平台客户端超时设为 300 秒，PostgreSQL 默认每进程有 5 个池内连接和 2 个溢出连接。[认证读库](../../backend/app/auth.py#L123) · [Chat 对比](../../backend/app/admin_routes/comparisons.py#L93) · [大纲对比](../../backend/app/admin_routes/comparisons.py#L167) · [客户端超时](../../backend/app/llm_comparison.py#L56) · [连接池](../../backend/app/database.py#L12)

授权完成后保存后续所需的用户及归因信息，在渠道查询和模型调用前释放认证事务，完成后在短事务中写入用量、留痕和审计。验收用可暂停的模型替身检查等待期间连接已归还，并逐条核对成功、部分失败、Agent 归因及返回顺序。

### P2｜慢接口榜按实际资源 ID 分桶

`GET /request-logs/summary` 按实际 URL 和方法分组。三条访问不同任务 ID 的 GET 请求属于同一任务详情路由，默认榜单却返回空数组。服务端取窗口最近 20,000 条，之前的耗时样本不参与统计。前端最低样本数为 2，仍会排除只出现一次的资源路径。[路径记录](../../backend/app/request_logging.py#L86) · [统计查询](../../backend/app/admin_routes/logs.py#L227) · [面板参数](../../src/components/admin-console/AdminPerformancePanel.vue#L41)

分别保存原始路径和匹配的路由模板，按模板计算接口统计；为历史行提供回退。若仍采用有界样本，在接口中提供截断标志和覆盖区间。验收应让上述三条请求归为一组，并验证超出上限时的覆盖说明与既有 P95 定义。

### P2｜日志摘要查询仍读取请求与响应正文

`GET /request-logs` 实测发给数据库的 SELECT 包含 `request_payload`、`response_body`，返回的列表不含这两项。静态检查显示 `GET /llm-calls` 同样读取完整消息及响应文本。两个接口已经有独立详情入口。[请求列表](../../backend/app/admin_routes/logs.py#L205) · [请求详情](../../backend/app/admin_routes/logs.py#L267) · [LLM 列表](../../backend/app/admin_routes/logs.py#L109) · [LLM 详情](../../backend/app/admin_routes/logs.py#L113)

明确投影摘要所需的字段。验收用大正文记录捕获 SQL，断言列表查询不读取正文字段，并对比调整前后的摘要、筛选、总数与详情。

### P2｜视频账单列表加载工单快照，筛选模型后候选集收缩

`GET /video-billing` 一次翻页实测执行三个 SELECT。列表读取 `generation_jobs.request`、`generation_jobs.result` 和账单 `raw_usage`；页面只用快照中的时长、分辨率等少数字段。两种模型筛为其中一种后，响应里的 `models` 也只剩该模型，面板下拉框随之收缩。[账单行](../../backend/app/admin_routes/billing.py#L131) · [汇总](../../backend/app/admin_routes/billing.py#L181) · [候选模型](../../backend/app/admin_routes/billing.py#L203) · [下拉框](../../src/components/AdminVideoBillingPanel.vue#L159)

列表投影所需标量与归因字段，保留详情快照。查询候选模型时排除模型自身的过滤条件。验收应能在两种模型间直接切换，筛选后的总额、失败金额、来源统计和详情与现有口径一致。

### P2｜提示词目录每个模板再查一次已发布版本

`GET /prompts` 对每个含当前版本的模板执行一次 `db.get`。用项目的 27 个内置模板各创建一个已发布版本，目录执行 28 次 SELECT，27 次包含版本正文，合计读取 18,742 个 UTF-8 字节的正文，目录仅展示版本摘要。[查询循环](../../backend/app/admin_routes/prompt_templates.py#L76) · [版本摘要](../../backend/app/admin_routes/prompt_templates.py#L36)

按当前版本 ID 左连接，投影版本号、状态、说明、作者和时间等摘要字段。验收应让 27 个模板一次查询完成，未发布和已软删的当前版本仍返回 `currentVersion=null`，详情继续提供完整版本正文。

## 其他用户入口

**P2｜创意素材可以在上传时就给出时长错误。** 创意状态接口标明音视频最长 15 秒。上传已限制 50 MiB，并调用 ffprobe 校验容器和流，但探测结果没有时长。Gemini 路径在素材已写 OSS、优化工单已创建并扣减一次聊天额度后，又下载素材检查时长。可在上传时复用探测结果拒绝超长文件，并保留执行阶段对历史素材的复核。[上传与限额](../../backend/app/creative.py#L68) · [探测字段](../../backend/app/upload_validation.py#L57) · [额度扣减](../../backend/app/creative.py#L143) · [执行阶段复核](../../backend/app/optimizer_media.py#L57)

**已覆盖的边界。** 图片下载先验证平台存储地址及权限，再签发 300 秒链接；远程导入在下载前和最终地址落库前分别校验平台素材归属，下载按声明长度和实际累计字节双重限制。登录按来源和账户限频，刷新轮换同一家族令牌，登出撤销会话并清 Cookie。[图片下载](../../backend/app/image_download.py#L60) · [导入归属](../../backend/app/api/uploads.py#L50) · [字节限制](../../backend/app/storage.py#L315) · [认证入口](../../backend/app/api/accounts.py#L45) · [令牌轮换](../../backend/app/auth.py#L219)

## 日志与权限边界

**P1 · 错误日志列表默认把创作内容和诊断细节传给浏览器。** `GET /api/admin/api-errors` 有超级管理员权限校验，但每行仍包含 `requestPayload`、`traceback`、客户端地址等，通用表格隐藏了部分字段。请求日志也会在指定测试运行或启用全量记录时截取请求及响应正文。现有脱敏针对凭据、签名等，歌词、提示词、人物描述仍可能以普通文本被记录。建议错误列表只取错误编号、时间、路径、状态和简短摘要；需要排障时以单条权限端点按需取详情。按端点采用允许记录的诊断字段，保留审计、用量、Agent 与测试批次所需信息。验收用合成创作文本和测试凭据分别检查持久化、列表及详情边界。[错误列表](../../backend/app/admin_routes/errors.py#L27) · [表格显示](../../src/components/admin-console/AdminRecordTable.vue#L13) · [普通请求日志](../../backend/app/request_logging.py#L39) · [错误日志取样](../../backend/app/error_logging.py#L103)

**P2 · 公共鉴权依赖可少读取一个完整用户实体。** 大多数受保护请求先按主键载入用户全行，再查询有效的刷新会话。可在只读鉴权路径按需选取用户标识、状态、角色、认证版本、强制改密标志，并通过关联 EXISTS 同时校验会话家族。修改密码、用户资料和生成偏好仍需各自明确的读取或写入路径，管理员继续检查有效角色和权限。先整理全部 `CurrentUser` 消费字段，验证登出、强制改密、角色变化与长连接撤销，再替换公共依赖；不宜在异步 ORM 上靠隐式懒加载补列。[鉴权依赖](../../backend/app/auth.py#L108) · [权限装配](../../backend/app/rbac.py#L17)

## 实施顺序与验收

| 批次 | 建议变更 | 通过条件 |
| --- | --- | --- |
| 1 · 正确性与暴露面 | 统一视频可用性和批量报价/执行判定；对账受理在数据库内去重；统一 SSE 公开终态；收窄错误列表和用户工单结果 | PostgreSQL 并发提交只有一张新工单；已有可用视频的样本不再自动进入付费批次；核查事件持续到公开终态；普通用户、超级管理员、跨账号及历史格式分别比对。 |
| 2 · 高频读取及数据库占用 | 从工单状态、任务详情、监控历史、对话列表开始做 SQL 列投影；隔离模型等待与数据库事务；随后优化导出受理、计划及选版查询 | 同一夹具记录 SQL 次数、每列读取字节、Redis 命令数和 HTTP 响应；提交次数、归属、软删除和选版结果逐条比对。在一次性 PostgreSQL 上复测执行计划、连接占用和锁等待。 |
| 3 · 列表契约和维护成本 | 为用户列表加分页、为模板和角色改用集合查询；按权限明确账单筛选、共享额度、渠道目录与人物摘要；慢查询榜采用路由模板 | 用前端实际消费字段定义摘要和详情响应。新查询参数先可选、旧调用可用，前端切换后再评估收窄默认响应。覆盖 505 用户、跨页同时间戳、空页、旧数据和无权限。 |

优先给高频接口补小而明确的响应模型，例如状态、素材摘要、账单摘要。将“哪些字段可看”“最少读取哪些列”“哪个状态可结束订阅”各落到一个可共用的函数或查询；在调用方保留能读懂的字段名。验收对照同一批数据与现有契约。对账唯一约束或新增统计维度等数据库变更通过 Alembic；授权、软删除、Agent 生成用量与费用归因继续纳入对照。

## 本轮已执行的清理

- 删除 RunningHub、Kling、H3 对比三个退役 Vue 面板，以及已无调用方的两个专用客户端和对应单测。全仓 `src` 下 114 个 Vue 文件中，超过 300 行的现为 0 个。all-in-one 的历史接口仍由退役中间件返回 410，历史数据可按既有入口读取。[退役路由](../../backend/app/main.py#L103)
- 移除 SQLite 全库升级的预期失败用例。该用例在历史外键 DDL 即停止，末端还期望删除项目有意保留的兼容列。退役数据、软删除、保留列、单头及迁移链的专项断言继续执行；一次性 PostgreSQL 空库升级后新增 `alembic current --check-heads`，实测到达 `c31b8d702f4a`。[迁移回归](../../backend/tests/test_supplier_retirement_migration.py#L178) · [空库验收](../../scripts/local_runtime.py#L262)
- 根据早期测试记录还原参考图与缩略图的精确对象键，复算两者 ETag 并核对大小（76 B、519 B）。两个历史 TOS 对象分别删除返回 204，随后分别 HEAD 返回 404。[原测试记录](2026-12-09-code-review-and-split-plan.md#验证环境与记录)

## 完整 API 入口索引

以下按路由模块列出 159 个操作。链接指向处理函数。前文列出的场景有静态证据或单独的本地夹具，其余入口属于静态覆盖。路由表之外另核对鉴权、退役中间件、读写辅助函数和对应调用方。

<details>
<summary>用户、认证及公共接口（90 个操作）</summary>

| 方法 | 路径 | 处理函数 |
| --- | --- | --- |
| GET | `/api/account/all-in-one-credits` | [all_in_one_credits](../../backend/app/api/accounts.py#L44) |
| GET | `/api/account/balance` | [account_balance](../../backend/app/api/accounts.py#L39) |
| GET | `/api/aigc/models` | [aigc_provider_models](../../backend/app/admin_routes/public_models.py#L29) |
| POST | `/api/auth/change-password` | [change_password](../../backend/app/api/accounts.py#L104) |
| POST | `/api/auth/login` | [auth_login](../../backend/app/api/accounts.py#L54) |
| POST | `/api/auth/logout` | [auth_logout](../../backend/app/api/accounts.py#L92) |
| GET | `/api/auth/me` | [auth_me](../../backend/app/api/accounts.py#L99) |
| POST | `/api/auth/refresh` | [auth_refresh](../../backend/app/api/accounts.py#L83) |
| GET | `/api/chat/sessions` | [list_chat_sessions](../../backend/app/api/chat_sessions.py#L23) |
| POST | `/api/chat/sessions` | [create_chat_session](../../backend/app/api/chat_sessions.py#L28) |
| DELETE | `/api/chat/{session_id}` | [delete_chat](../../backend/app/api/chat_sessions.py#L63) |
| GET | `/api/chat/{session_id}` | [get_chat_session](../../backend/app/api/chat_sessions.py#L34) |
| GET | `/api/chat/{session_id}/events` | [chat_events](../../backend/app/api/chat_sessions.py#L70) |
| POST | `/api/chat/{session_id}/interrupt` | [interrupt_chat](../../backend/app/api/chat_sessions.py#L55) |
| POST | `/api/chat/{session_id}/messages` | [post_chat_message](../../backend/app/api/chat_sessions.py#L42) |
| POST | `/api/creative/optimizations` | [create_optimization](../../backend/app/creative.py#L114) |
| GET | `/api/creative/optimizations/{task_id}` | [get_optimization](../../backend/app/creative.py#L173) |
| GET | `/api/creative/status` | [creative_status](../../backend/app/creative.py#L69) |
| POST | `/api/creative/upload` | [creative_upload](../../backend/app/creative.py#L80) |
| GET | `/api/digital-human-styles` | [list_styles](../../backend/app/workspace/characters.py#L26) |
| POST | `/api/digital-human-styles` | [create_style](../../backend/app/workspace/characters.py#L42) |
| DELETE | `/api/digital-human-styles/{style_id}` | [delete_style](../../backend/app/workspace/characters.py#L108) |
| PATCH | `/api/digital-human-styles/{style_id}` | [rename_style](../../backend/app/workspace/characters.py#L66) |
| GET | `/api/digital-humans` | [list_humans](../../backend/app/workspace/characters.py#L160) |
| POST | `/api/digital-humans` | [create_human](../../backend/app/workspace/characters.py#L192) |
| DELETE | `/api/digital-humans/{human_id}` | [delete_human](../../backend/app/workspace/characters.py#L262) |
| PATCH | `/api/digital-humans/{human_id}` | [update_human](../../backend/app/workspace/characters.py#L231) |
| GET | `/api/generation-preferences` | [get_preferences](../../backend/app/generation_preferences.py#L161) |
| PUT | `/api/generation-preferences/{modality}` | [save_preference](../../backend/app/generation_preferences.py#L166) |
| POST | `/api/generations/images` | [create_image_generation](../../backend/app/api/images.py#L70) |
| POST | `/api/generations/images/portrait-prompt` | [preview_portrait_prompt](../../backend/app/api/images.py#L58) |
| POST | `/api/generations/observed` | [acknowledge_generation_results](../../backend/app/api/generation_queries.py#L89) |
| POST | `/api/generations/status` | [get_generation_status_batch](../../backend/app/api/generation_queries.py#L83) |
| POST | `/api/generations/videos` | [create_video_generation](../../backend/app/api/videos.py#L90) |
| POST | `/api/generations/videos/batch` | [create_video_generations_batch](../../backend/app/api/videos.py#L301) |
| POST | `/api/generations/videos/{job_id}/retry` | [retry_video_creation](../../backend/app/api/videos.py#L101) |
| GET | `/api/generations/{job_id}` | [get_generation](../../backend/app/api/generation_queries.py#L24) |
| POST | `/api/generations/{job_id}/check-image` | [check_image_generation](../../backend/app/api/generation_queries.py#L32) |
| GET | `/api/generations/{job_id}/events` | [generation_events](../../backend/app/api/generation_queries.py#L116) |
| GET | `/api/health` | [health](../../backend/app/api/health.py#L15) |
| GET | `/api/material-exports/{export_id}` | [get_material_export](../../backend/app/material_exports/export_routes.py#L151) |
| GET | `/api/material-exports/{export_id}/download` | [material_download](../../backend/app/material_exports/export_routes.py#L159) |
| GET | `/api/material-exports/{export_id}/events` | [material_export_events](../../backend/app/material_exports/export_routes.py#L183) |
| GET | `/api/media/image-download` | [image_download](../../backend/app/image_download.py#L61) |
| GET | `/api/model-options` | [model_options](../../backend/app/admin_routes/public_models.py#L20) |
| GET | `/api/model-options/{model}/channels` | [model_channels](../../backend/app/generation_preferences.py#L153) |
| GET | `/api/projects` | [list_projects](../../backend/app/workspace/projects.py#L21) |
| POST | `/api/projects` | [create_project](../../backend/app/workspace/projects.py#L134) |
| PATCH | `/api/projects/reorder` | [reorder_projects](../../backend/app/workspace/projects.py#L117) |
| DELETE | `/api/projects/{project_id}` | [delete_project](../../backend/app/workspace/projects.py#L153) |
| PATCH | `/api/projects/{project_id}` | [update_project](../../backend/app/workspace/projects.py#L143) |
| GET | `/api/projects/{project_id}/material-exports` | [get_project_material_exports](../../backend/app/material_exports/export_routes.py#L38) |
| POST | `/api/projects/{project_id}/material-exports` | [create_project_material_exports](../../backend/app/material_exports/export_routes.py#L122) |
| POST | `/api/projects/{project_id}/material-exports/bundle` | [create_project_material_bundle](../../backend/app/material_exports/bundle.py#L71) |
| GET | `/api/projects/{project_id}/material-exports/plan` | [plan_project_material_exports](../../backend/app/material_exports/bundle.py#L50) |
| POST | `/api/projects/{project_id}/material-exports/{batch_id}/cancel` | [cancel_project_material_exports](../../backend/app/material_exports/export_routes.py#L79) |
| POST | `/api/projects/{project_id}/storyboards/general` | [create_general_storyboard](../../backend/app/storyboards/creation.py#L73) |
| POST | `/api/projects/{project_id}/storyboards/general/random` | [create_random_general_storyboard](../../backend/app/storyboards/creation.py#L192) |
| POST | `/api/projects/{project_id}/tasks` | [create_task](../../backend/app/workspace/projects.py#L167) |
| PATCH | `/api/projects/{project_id}/tasks/reorder` | [reorder_tasks](../../backend/app/workspace/projects.py#L125) |
| GET | `/api/release` | [release_info](../../backend/app/api/health.py#L23) |
| GET | `/api/sidebar/video-progress` | [sidebar_video_progress](../../backend/app/project_progress.py#L39) |
| DELETE | `/api/storyboard-lines/{line_id}` | [delete_line](../../backend/app/storyboards/line_routes.py#L134) |
| PATCH | `/api/storyboard-lines/{line_id}` | [update_line](../../backend/app/storyboards/line_routes.py#L72) |
| PUT | `/api/storyboard-lines/{line_id}/current-shot/{asset_id}` | [select_current_shot](../../backend/app/storyboards/line_routes.py#L106) |
| POST | `/api/storyboards/ass` | [create_ass_storyboard](../../backend/app/api/ass_import.py#L70) |
| GET | `/api/storyboards/general/options` | [general_storyboard_options](../../backend/app/storyboards/creation.py#L27) |
| DELETE | `/api/tasks/{task_id}` | [delete_task](../../backend/app/workspace/tasks.py#L183) |
| GET | `/api/tasks/{task_id}` | [get_task](../../backend/app/workspace/tasks.py#L37) |
| PATCH | `/api/tasks/{task_id}` | [update_task](../../backend/app/workspace/tasks.py#L166) |
| PATCH | `/api/tasks/{task_id}/audio-track` | [update_audio_track](../../backend/app/workspace/tasks.py#L157) |
| PUT | `/api/tasks/{task_id}/cast` | [replace_cast](../../backend/app/workspace/cast.py#L17) |
| GET | `/api/tasks/{task_id}/generations/active` | [list_active_task_generations](../../backend/app/api/generation_queries.py#L108) |
| GET | `/api/tasks/{task_id}/material-exports` | [list_material_exports](../../backend/app/material_exports/export_routes.py#L129) |
| POST | `/api/tasks/{task_id}/material-exports` | [create_material_export](../../backend/app/material_exports/export_routes.py#L28) |
| GET | `/api/tasks/{task_id}/storyboard-batch-progress` | [get_storyboard_batch_progress](../../backend/app/workspace/tasks.py#L31) |
| POST | `/api/tasks/{task_id}/storyboard-lines/generate-batch` | [generate_storyboard_lines_batch](../../backend/app/storyboards/line_generation.py#L24) |
| GET | `/api/tasks/{task_id}/storyboard-lines/{line_id}` | [get_storyboard_line](../../backend/app/storyboards/line_routes.py#L159) |
| POST | `/api/tasks/{task_id}/storyboard-lines/{line_id}/generate` | [generate_one_storyboard_line](../../backend/app/storyboards/line_generation.py#L19) |
| GET | `/api/tasks/{task_id}/storyboard-outline/events` | [storyboard_outline_events](../../backend/app/storyboards/outline_routes.py#L159) |
| POST | `/api/tasks/{task_id}/storyboard-outline/regenerate` | [regenerate_storyboard_outline](../../backend/app/storyboards/outline_routes.py#L27) |
| POST | `/api/tasks/{task_id}/storyboard-outline/segments/{scene_index}/regenerate` | [regenerate_storyboard_outline_segment](../../backend/app/storyboards/outline_routes.py#L191) |
| POST | `/api/tasks/{task_id}/storyboard/lines` | [create_line](../../backend/app/storyboards/line_routes.py#L30) |
| POST | `/api/tasks/{task_id}/storyboard/reorder` | [reorder_lines](../../backend/app/storyboards/line_routes.py#L146) |
| POST | `/api/tasks/{task_id}/storyboard/retry-failed` | [reset_failed_storyboard_lines](../../backend/app/storyboards/line_generation.py#L33) |
| POST | `/api/tasks/{task_id}/video-exports` | [create_video_export](../../backend/app/mv_export.py#L94) |
| POST | `/api/tasks/{task_id}/video-model` | [change_task_video_model](../../backend/app/task_video_model.py#L91) |
| GET | `/api/token-usage` | [list_token_usage](../../backend/app/workspace/usage.py#L16) |
| POST | `/api/uploads` | [upload](../../backend/app/api/uploads.py#L26) |
| POST | `/api/uploads/import` | [remote_import](../../backend/app/api/uploads.py#L51) |

</details>

<details>
<summary>管理接口（69 个操作）</summary>

| 方法 | 路径 | 处理函数 |
| --- | --- | --- |
| GET | `/api/admin/api-errors` | [list_api_errors](../../backend/app/admin_routes/errors.py#L30) |
| DELETE | `/api/admin/api-errors/{error_id}` | [delete_api_error](../../backend/app/admin_routes/errors.py#L71) |
| GET | `/api/admin/audit-logs` | [audits](../../backend/app/admin_routes/logs.py#L23) |
| POST | `/api/admin/chat-comparison/general-outline` | [run_general_outline_comparison](../../backend/app/admin_routes/comparisons.py#L152) |
| GET | `/api/admin/chat-comparison/models` | [chat_comparison_models](../../backend/app/admin_routes/comparisons.py#L54) |
| GET | `/api/admin/chat-comparison/models/{model}/channels` | [comparison_model_channels](../../backend/app/admin_routes/comparisons.py#L62) |
| POST | `/api/admin/chat-comparison/run` | [run_chat_comparison](../../backend/app/admin_routes/comparisons.py#L91) |
| GET | `/api/admin/dashboard` | [dashboard](../../backend/app/admin_routes/overview.py#L23) |
| GET | `/api/admin/image-billing` | [image_billing](../../backend/app/admin_routes/billing.py#L23) |
| GET | `/api/admin/jobs` | [jobs](../../backend/app/admin_routes/job_management.py#L24) |
| POST | `/api/admin/jobs/release-user-video-reviews` | [release_user_video_reviews](../../backend/app/admin_routes/job_management.py#L112) |
| POST | `/api/admin/jobs/{job_id}/allow-retry-with-uncertain-supplier` | [allow_retry_with_uncertain_supplier](../../backend/app/admin_routes/job_management.py#L190) |
| POST | `/api/admin/jobs/{job_id}/release-review` | [release_job_review](../../backend/app/admin_routes/job_management.py#L159) |
| POST | `/api/admin/jobs/{job_id}/sync` | [sync_generation_job](../../backend/app/admin_routes/job_management.py#L242) |
| GET | `/api/admin/kling/status` | [kling_status](../../backend/app/admin_routes/kling_lab.py#L33) |
| POST | `/api/admin/kling/tasks` | [kling_task_create](../../backend/app/admin_routes/kling_lab.py#L80) |
| GET | `/api/admin/kling/tasks/{task_id}` | [kling_task_query](../../backend/app/admin_routes/kling_lab.py#L86) |
| GET | `/api/admin/llm-calls` | [llm_calls](../../backend/app/admin_routes/logs.py#L98) |
| GET | `/api/admin/llm-calls/{log_id}` | [llm_call_detail](../../backend/app/admin_routes/logs.py#L170) |
| GET | `/api/admin/models` | [models](../../backend/app/admin_routes/catalog.py#L59) |
| POST | `/api/admin/models` | [create_model](../../backend/app/admin_routes/catalog.py#L80) |
| PATCH | `/api/admin/models/{model_id}` | [update_model](../../backend/app/admin_routes/catalog.py#L90) |
| GET | `/api/admin/projects` | [projects](../../backend/app/admin_routes/overview.py#L115) |
| GET | `/api/admin/prompt-optimizer/status` | [prompt_optimizer_status](../../backend/app/admin_routes/optimization.py#L69) |
| GET | `/api/admin/prompt-optimizer/tasks` | [prompt_optimizer_tasks](../../backend/app/admin_routes/optimization.py#L116) |
| POST | `/api/admin/prompt-optimizer/tasks` | [prompt_optimizer_create](../../backend/app/admin_routes/optimization.py#L134) |
| GET | `/api/admin/prompt-optimizer/tasks/{task_id}` | [prompt_optimizer_query](../../backend/app/admin_routes/optimization.py#L185) |
| POST | `/api/admin/prompt-optimizer/upload` | [prompt_optimizer_upload](../../backend/app/admin_routes/optimization.py#L80) |
| GET | `/api/admin/prompts` | [prompt_templates](../../backend/app/admin_routes/prompt_templates.py#L74) |
| GET | `/api/admin/prompts/{key}` | [prompt_template_detail](../../backend/app/admin_routes/prompt_templates.py#L104) |
| POST | `/api/admin/prompts/{key}/preview` | [prompt_preview](../../backend/app/admin_routes/prompt_templates.py#L173) |
| POST | `/api/admin/prompts/{key}/publish` | [prompt_publish](../../backend/app/admin_routes/prompt_templates.py#L151) |
| POST | `/api/admin/prompts/{key}/versions` | [prompt_create_draft](../../backend/app/admin_routes/prompt_templates.py#L130) |
| DELETE | `/api/admin/prompts/{key}/versions/{version_id}` | [prompt_delete_draft](../../backend/app/admin_routes/prompt_templates.py#L198) |
| GET | `/api/admin/providers` | [providers](../../backend/app/admin_routes/catalog.py#L40) |
| POST | `/api/admin/providers` | [create_provider](../../backend/app/admin_routes/catalog.py#L47) |
| GET | `/api/admin/request-logs` | [request_logs](../../backend/app/admin_routes/logs.py#L230) |
| GET | `/api/admin/request-logs/runs` | [request_log_runs](../../backend/app/admin_routes/logs.py#L195) |
| GET | `/api/admin/request-logs/summary` | [request_log_summary](../../backend/app/admin_routes/logs.py#L296) |
| GET | `/api/admin/request-logs/{log_id}` | [request_log_detail](../../backend/app/admin_routes/logs.py#L371) |
| GET | `/api/admin/runninghub/comparison-sources` | [runninghub_comparison_sources](../../backend/app/admin_routes/runninghub_lab.py#L113) |
| POST | `/api/admin/runninghub/comparisons` | [runninghub_comparison_create](../../backend/app/admin_routes/runninghub_lab.py#L193) |
| GET | `/api/admin/runninghub/presets` | [runninghub_presets](../../backend/app/admin_routes/runninghub_lab.py#L77) |
| POST | `/api/admin/runninghub/query` | [runninghub_task_query](../../backend/app/admin_routes/runninghub_lab.py#L252) |
| GET | `/api/admin/runninghub/status` | [runninghub_status](../../backend/app/admin_routes/runninghub_lab.py#L91) |
| POST | `/api/admin/runninghub/tasks` | [runninghub_task_create](../../backend/app/admin_routes/runninghub_lab.py#L240) |
| POST | `/api/admin/runninghub/upload` | [runninghub_upload](../../backend/app/admin_routes/runninghub_lab.py#L204) |
| GET | `/api/admin/server-monitoring` | [server_monitoring](../../backend/app/admin_routes/overview.py#L51) |
| POST | `/api/admin/server-monitoring/maintenance/dry-run` | [server_maintenance_dry_run](../../backend/app/admin_routes/overview.py#L89) |
| GET | `/api/admin/song-emotion-profiles` | [song_emotion_profiles_list](../../backend/app/admin_routes/songs.py#L123) |
| POST | `/api/admin/song-emotion-profiles` | [song_emotion_profile_create](../../backend/app/admin_routes/songs.py#L290) |
| POST | `/api/admin/song-emotion-profiles/import-xlsx` | [song_emotion_profiles_import](../../backend/app/admin_routes/songs.py#L183) |
| DELETE | `/api/admin/song-emotion-profiles/{song_code}` | [song_emotion_profile_delete](../../backend/app/admin_routes/songs.py#L322) |
| GET | `/api/admin/song-emotion-profiles/{song_code}` | [song_emotion_profile_detail](../../backend/app/admin_routes/songs.py#L281) |
| PATCH | `/api/admin/song-emotion-profiles/{song_code}` | [song_emotion_profile_update](../../backend/app/admin_routes/songs.py#L307) |
| GET | `/api/admin/storyboard-options` | [storyboard_options_list](../../backend/app/admin_routes/options.py#L88) |
| POST | `/api/admin/storyboard-options` | [storyboard_option_create](../../backend/app/admin_routes/options.py#L108) |
| PATCH | `/api/admin/storyboard-options/reorder` | [storyboard_options_reorder](../../backend/app/admin_routes/options.py#L147) |
| DELETE | `/api/admin/storyboard-options/{item_id}` | [storyboard_option_delete](../../backend/app/admin_routes/options.py#L229) |
| PATCH | `/api/admin/storyboard-options/{item_id}` | [storyboard_option_update](../../backend/app/admin_routes/options.py#L199) |
| GET | `/api/admin/usage` | [usage](../../backend/app/admin_routes/billing.py#L54) |
| GET | `/api/admin/users` | [list_users](../../backend/app/admin_routes/users.py#L40) |
| POST | `/api/admin/users` | [create_user](../../backend/app/admin_routes/users.py#L88) |
| DELETE | `/api/admin/users/{user_id}` | [delete_user](../../backend/app/admin_routes/users.py#L234) |
| PATCH | `/api/admin/users/{user_id}` | [update_user](../../backend/app/admin_routes/users.py#L117) |
| PUT | `/api/admin/users/{user_id}/admin-role` | [update_user_admin_role](../../backend/app/admin_routes/users.py#L153) |
| GET | `/api/admin/video-billing` | [video_billing](../../backend/app/admin_routes/billing.py#L103) |
| POST | `/api/admin/video-billing/reconcile` | [video_billing_reconcile](../../backend/app/admin_routes/billing.py#L248) |
| GET | `/api/admin/video-billing/{record_id}` | [video_billing_detail](../../backend/app/admin_routes/billing.py#L312) |

</details>
