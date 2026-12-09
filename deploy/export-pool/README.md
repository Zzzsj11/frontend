# 内网打包节点

MV 的 Go 导出进程持有现有工单和续租权，通过双向 TLS 提交素材地址、条目名称和 Markdown。节点流式生成 ZIP，使用限本次对象和上传 ID 的签名 URL 直接上传各分片。MV 校验完成回执、提交 OSS 分片并发布原有进度与下载地址。下载全部时每个已就绪的 ZIP 经一个节点返回给调用方，由调用方顺序组装主包并上传。节点无需长期存储密钥和业务数据库连接。

## 发布配置

使用测试验收通过的版本化后端镜像，将它导入各节点的容器运行时。创建命名空间 mv-package，并仅给获准的节点设置标签 mv-package=enabled。将 daemonset.yaml 的 RELEASE_VERSION 替换成实际镜像标签。宿主机私网 IP 的 TCP 9443 只向两台 MV 调用方开放，Pod 使用节点的主机 IP 监听。DaemonSet 与进程内共用的单槽限制同时覆盖打包和归集。镜像更新前从两个调用方的端点列表移除节点并等在途任务排空。

命名空间 Secret mv-package-node 挂载 ca.crt、tls.crt、tls.key 和 callers.json。使用专用 CA，服务端证书含 DNS SAN mv-export-node 及 serverAuth，客户端证书含环境独立的 CN 和 clientAuth。callers.json 把各获准 CN 映射至 BucketHost（当前环境的桶级 OSS 内网域名）和 Prefix（如 mv/test/media）。私钥和签名 URL 禁止入库或写日志。首次仅配置测试身份。

调用方从部署目录 .deployment/export-pool-client 只读挂载 ca.crt、tls.crt、tls.key、endpoints。endpoints 是逗号分隔的私网 HTTPS 节点地址（1 至 4 个）。进程从端点数确定本环境的领取上限；各节点独立拒绝额外的执行请求。删除 endpoints 并排空重启调用方可恢复原有单机执行。恢复旧单机模式前同步恢复旧的内存预算。

按宿主机汇总设置硬限额。打包节点 500m CPU、256MiB 内存。MV 调用方设置 EXPORT_CALLER_CPUS=0.50 和 EXPORT_CALLER_MEMORY=640M。在业务宿主机自建 K3s 时，控制面与运行时合计上限 1 核、1152MiB，核查 cgroup 和各组件实际归属。调用方汇总阶段使用临时磁盘，需预留最大允许汇总包的工作空间。定期检查临时文件、OSS 中断分片、证书剩余有效期、原业务延迟与网卡饱和度。

## 验收

以同一主项目内现有素材做单机、测试双机、正式四机分阶段验收。记录各工单执行节点、每节点网卡流量、容器峰值、进度和归档内容。第 5 单在前 4 单占满时等待。下载全部须对比每个归集成员与原 ZIP 内容，再检查取消、刷新、节点失联和证书隔离。正式晋级沿用 docs/DEPLOYMENT.md 的收据与镜像核验流程。

## Kubernetes Job 模式

每个子项目打包和每个子 ZIP 取回各自对应一个 batch/v1 Job。调用方按同一个随机资源名重发结果不明的创建请求。调度器按主机名跨命名空间执行强制反亲和；测试和正式共享一个机器槽。执行 Pod 连接本环境的 MV 接收端，读取本次签名清单，传输失败以非零退出。替代 Pod 重新领取清单，每次打包使用独立的 OSS 分片上传 ID。接收端按子 ZIP 创建临时文件并核对完整长度，收妥后确认；最终合并沿用原工单、租约和进度接口。

调用方启用条件是挂载目录中存在 jobs/jobs.json。用 provision-jobs.sh 为两个环境分别签发 API 身份和相互认证的传输证书。API 身份仅获本环境命名空间的 Job 创建、读取和删除权限。每个任务 Pod 只挂载本环境的传输身份。调用方监听 9445，宿主机映射由 EXPORT_JOB_BIND_IP 指定，防火墙只允许四台执行机访问。证书到期前轮换。API_IPS 填各控制平面的私网地址，单个 API 失联时尝试下一地址。RECEIVER_IP 指向本环境 MV；正式任务收件和数据库不可依赖 MV 测试机。

节点切换时先排空旧 DaemonSet 任务并移除其节点标签，确认旧 Pod 退出、候选镜像已导入，再设置 mv-job-pool=enabled。回滚时先停止提交并排空 Job，再切回旧节点标签和调用配置。单节点 Job 限额沿用 500m CPU / 256MiB，平台进程和调用方限额见上文。

在各节点为 mv-package-k3s.service 安装额外的 ExecStartPre，执行 job-ports.sh 加本机私网 IP。该规则将 etcd 对等端口和 Docker 转发的接收端口限制在四台主机。首次发布在开放接收端口之前执行一次。升级前备份当前 SQLite 数据库、server token 和配置；首个 Server 用 cluster-init 转换为嵌入式 etcd，然后逐台将两个 Agent 加为 Server，使用 server token、相同的集群参数和独立的节点地址。确认三个成员健康后保存 etcd 快照。

### MV 调用方汇总

Job 模式下，调用方在创建本批取件 Job 前为每个子 ZIP 在临时盘预分配真实磁盘块。每批至多与执行槽数相同，所有主项目共享该文件系统的可用空间。优先使用工单中的归档大小，旧工单通过同环境 OSS 元数据补取。磁盘可用空间不足时页面显示“等待临时磁盘空间”，释放后自动继续。临时文件在打开后即解除目录链接，调用方退出时内核自动释放。Linux 每写入 16 MiB 同步该段并提示内核回收干净缓存。

`EXPORT_TEMP_RESERVE_MB` 是所有预分配后仍须保留的可用空间，默认 1024 MiB。接收和最终 OSS 上传分别使用调用方全局共享的限速器，`EXPORT_BUNDLE_RECEIVE_MIB_S` 和 `EXPORT_BUNDLE_UPLOAD_MIB_S` 默认均为 64 MiB/s，单项配置为 0 可关闭对应限速。执行节点的素材读取限额仍然独立生效。

多个主项目的汇总工单可同时领取，领取仍按全局空余槽数执行；素材打包保留原有主项目顺序。等待磁盘的批次不创建子 ZIP 的 Job。
