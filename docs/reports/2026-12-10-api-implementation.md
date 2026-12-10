# API 优化实施与验收 · 2026-12-10

对应[逐 API 审查与优化计划](2026-12-10-api-review.md)。本轮在本地工作区先修复重复生成候选和重复对账，再调整返回契约、热点 SQL 与后台列表。性能数据来自隔离数据库中的合成记录。所有模型调用场景使用替身。

## 业务正确性

| 场景 | 现行行为 | 回归证据 |
| --- | --- | --- |
| 批量生成视频 | 紧凑任务详情和单镜完整历史都提供 `availableVideoCount`。计数只含未删除且视频 URL 有效的版本；选中标志与历史列表仍各自保留。侧栏、报价、批量派发共用可用性判断。 | 4 个有效视频都未选中时，显示完成并跳过批量生成；4 个空 URL 即使有选中项，仍可生成。打开历史前后结论一致，仍支持手动重生成。[工作区映射](../../src/api/storyboardLines.ts) · [进度判断](../../src/utils/videoProgress.ts) |
| 并发视频账单核对 | 在查找活动工单前取得 PostgreSQL 事务级锁，并在同一事务中创建工单。竞争者复用已创建的 ID，终态允许下一轮核对。 | 两位独立登录的管理员并发请求只派发一次；工单终态后再发才产生第二张。[受理路由](../../backend/app/admin_routes/billing.py) · [PostgreSQL 回归](../../scripts/local_admin_api_proof.py) |
| 工单查询与 SSE | 提交、批量状态、单查和订阅按工单种类返回公开字段；原始供应商响应、幂等和费用证据保存在内部工单。事件流依据公开状态结束，自动核查期间持续订阅。 | 结果白名单、未知类型、历史核查证据、用户归属、终态确认、读请求零写入均有回归。[公开字段](../../backend/app/job_runtime/public_response.py) · [状态查询](../../backend/app/job_runtime/status_reads.py) · [回归](../../backend/tests/test_generation_public_status.py) |

## 高频路径实测

SQL 字节为读取的列值大小，JSON 大小为序列化响应字节；两者口径不同。SQLite 与 PostgreSQL 数字按行内标注分别对照。耗时受环境影响，以下以查询次数、实际字段和结果为主要指标。

| 接口与夹具 | 审查基线 → 本轮结果 |
| --- | --- |
| 120 个各含 8 KiB 提示词的排队视频工单 | SQLite 同夹具仍为 **1 SELECT**；读取 **990,960 → 3,000 B**，公开 JSON 仍为 **15,361 B**。重复两次 GET 的 Redis **SET/PUBLISH 各 2 → 0**。一次性 PostgreSQL 另跑相同数量的工单与执行计划，并以 17 个历史组合同原公开状态逐项核对，包括 JSON 字符串/数字任务号、核查标志及空阶段。 |
| 批量视频受理 | 10 个带参考图的新任务合计 1 次模型与供应商 JOIN、1 次人物两列查询。停用供应商后重放这 10 个已有任务，两项查询均为 0，未重复扣额或分派。 |
| 素材批量导出 | 12 个子项目 **78 → 12 条 SQL**。独占 PostgreSQL 实测 1、12、100 个子项目均为 9 SELECT、1 UPDATE、2 INSERT，重复受理复用批次；模拟第三项失败后新增工单和导出记录均为 0。 |
| 任务详情、导出计划和素材 ZIP | 紧凑任务详情免读样本中 **123,040 B** 的工单输入输出和 **40,960 B** 的资产提示词。计划接口只取任务 ID、标题和进度；Python 和 Go 都在 SQL 中为每镜选有效版本，10 镜各 4 版时 Python 的候选资产从 **40 → 10**。 |
| 大纲订阅与项目排序 | 3 次不变轮询的完整任务配置 **65,740 → 0 B**，保留会话、归属和软删检查。120 个项目的排序 **120 → 1 UPDATE**。部分排序、重复 ID 以及其他用户的项目均有覆盖。 |
| 75 个对话，每份系统提示词 4 KiB | 一次性 PostgreSQL 同一组数据上，目录所取列值 **314,155 → 3,730 B**；连接内查询仍为 1 次，Redis **75 次串行 GET → 1 次 MGET**。中断不读取消息历史，删除已打开的对话会终止订阅。 |
| 监控最近 599 个样本 | 旧接口合成样本序列化 **1,547,659 B**。PostgreSQL 同规模验收中，轻量图表返回 **296 点、51,093 B**，只取最新一份完整 JSON，保留峰值和首末样本。 |
| 管理列表 | 505 个创建时间相同的账号全部可翻页，含 10 位管理员的一页 **11 → 2 SELECT**。27 个已发布提示词模板的目录 **28 → 1 SELECT**。视频账单列表在 SQL 中提取所需标量，切换筛选时保留其他模型选项。 |
| 人物库首屏 | 同一组 33 人完整响应 **73,820 B**，工作区实际使用的摘要为 **24,629 B**。私有人物改名、换分类后，PATCH 与重新读取的分类一致。 |
| 模型对比 | 在仅有两条连接、无溢出连接的 PostgreSQL 池中，同时暂停两个模拟上游调用，普通鉴权读取仍可完成。成功和失败的用量、Agent 批次及审计照常记录。 |

## 客户端与数据契约

- **积分与素材选版。** 普通用户顶栏显示可用余额和更新时间，超级管理员可查看月额度、已用、预占和掩码 Key。服务端按环境平台地址和密钥代际复用短时查询，支持合并并发手动刷新。素材 ZIP 由每个子任务开始打包时的选版决定，两个导出入口都提示排队期间可改选；Python、Go 用同一份改选样本验收。[积分接口](../../backend/app/api/accounts.py) · [顶栏](../../src/components/AppHeader.vue) · [素材导出](../../src/components/ProjectMaterialActions.vue)
- **用户与后台列表。** 人物库使用 `summary=true`，监控面板用 `compact=true`，老调用可继续读取完整格式。管理用户查询支持 `paged=true`、`cursor` 和 `q`，旧数组接口仍可用。对话目录支持 `limit` 和前一页末项 ID `before`；对话历史指定 `limit` 时附带 `nextBeforeId`，按 `before` 继续取较早的消息。[用户目录](../../backend/app/admin_routes/users.py) · [监控](../../backend/app/monitoring_history.py) · [对话](../../backend/app/api/chat_sessions.py)
- **用户鉴权与生成。** 鉴权用一次查询校验账号和有效会话家族；普通浏览不取密码哈希或偏好 JSON。修改密码重新加锁，生成入口显式读取所需偏好。批量视频对新任务按批复用模型、人物和账户选择，历史幂等回放先于新配置校验。用户目录和渠道结果使用公开字段白名单。创意音视频上传用已有 ffprobe 同时检查时长，超限在写入 OSS 前返回。[鉴权](../../backend/app/auth.py) · [批量视频](../../backend/app/api/videos.py) · [模型公开字段](../../backend/app/public_model_catalog.py) · [媒体验证](../../backend/app/upload_validation.py)
- **日志与慢接口榜。** 请求、LLM 和操作审计列表只读取列表列。HTTP 错误列表提供诊断摘要，超管点击单条详情才取排障数据。新 HTTP 日志仅记录允许的诊断字段；模型解析错误记录失败阶段和返回长度。模型调用及费用原始记录仍由专有权限控制。慢接口榜按匹配路由模板聚合，历史记录按路由匹配回退；新面板使用 `includeCoverage=true` 获取样本数、截断状态及时间范围。Alembic 迁移 `d7e219af064b` 增加可空列 `api_request_logs.route_template`。[日志读路径](../../backend/app/admin_routes/logs.py) · [错误详情](../../backend/app/admin_routes/errors.py) · [迁移](../../backend/migrations/versions/d7e219af064b_request_log_route_template.py)

## 分批回归

1. **正确性及公开字段。** 分镜历史映射、报价和实际批次成员；两种数据库下的对账竞争与终态重发；工单提交、GET、批查和 SSE；错误列表与超管详情。管理 API、管理员和内容管理员浏览器旅程分别通过。
2. **高频 SQL 与连接。** SQLite 对照列值和 SQL 次数，一次性 PostgreSQL 验证查询计划、并发、回滚和连接归还。素材排队后选版同时验证 Python 与 Go；用户侧 Playwright 本地场景 28 项通过，3 项需要远端或真实供应商的场景按配置跳过。[并发入口](../../scripts/local_api_concurrency_proof.py) · [跨语言验收](../../scripts/local_export_worker_proof.py)
3. **列表、权限与目录。** 游标翻页、筛选时保留模型候选、日志脱敏、存量格式、请求来源、积分可见性与手动刷新、登出和强制改密。管理端 Playwright 验证错误列表不含正文、打开详情按需加载、不同角色可见范围。空库经 Alembic 升级到新 head，临时数据库和网络由验收脚本清理。[管理读路径回归](../../backend/tests/test_admin_read_paths.py) · [日志回归](../../backend/tests/test_request_logging.py) · [对话回归](../../backend/tests/test_chat_read_contracts.py) · [浏览器场景](../../e2e/admin/admin-console.spec.ts)
