# 部署指南（v1.0.0 前）

本文给维护人员和 Code Agent 提供可直接照做的部署手册。当前维护本地、独立测试和正式环境。

## 环境对应与发布顺序（强制）

| 环境 | 本项目入口                    | 本项目服务器         | all in one 入口               | all in one 服务器        |
| ---- | ----------------------------- | -------------------- | ----------------------------- | ------------------------ |
| 测试 | `https://mv-test.epaipix.com` | `root@120.77.71.145` | `https://mg-test.epaipix.com` | `ecs-user@47.106.21.152` |
| 正式 | `https://mv.epaipix.com`      | `root@120.24.38.200` | `https://mg.epaipix.com`      | `ecs-user@120.77.172.57` |

两台 MV 服务器项目目录均为 `/opt/mv-agent-frontend`。本地开发不作为服务器验收环境，接平台时默认使用测试域名及测试 Key，禁止默认使用正式凭据。

- 非紧急变更（新功能、优化、普通 Bug 修复、配置、权限和部署变更）必须依次经过：本地检查 → 测试服务器部署 → 测试验收通过 → 用户明确授权正式发布 → 同一已验证提交发布正式 → 正式冒烟和健康检查。测试失败、仅本地通过或尚未验收，均不得发布正式；正式失败回滚到上一版本。
- 未指定环境的发布请求只授权测试。不得将“开发完成”“测试通过”解释为正式发布授权；已有明确正式发布授权时，无须再次确认，但必须先完成测试。
- 测试记录应保留提交 SHA、版本化镜像标签、测试目标、用例/结果、健康检查、Agent 批次与回滚版本。测试后再改业务代码，必须重新走测试验收；正式不得夹带未经测试的新提交。
- 唯一可跳过测试服务器前置步骤的情况是正在影响正式业务的紧急 Bug 修复。必须记录事故影响、紧急原因、跳过原因、修复提交、必要本地检查、正式验证和回滚版本，修复后补部署测试服务器并完成回归。常规功能开发不能以紧急修复名义绕过。
- `ALL_IN_ONE_BASE_URL` 必须按上表配置。测试与正式平台分别使用独立客户端 Key；测试认证失败应修复测试凭据，禁止切换到正式平台兜底。上游供应商账号可能共用，测试仍有真实成本，必须保留 Agent 三头及费用归因。
- PostgreSQL、Redis、JWT、用户/项目和平台账本分别隔离；不得迁移或伪造历史工单来源。已有工单按其原始平台记录查询，切换前检查在途任务；未完成的旧平台任务先处理完再切换。
- 两台服务器均沿用 `.env.production` 和 `DEPLOY_ENV=production` 的历史加固覆盖文件名，不能据此判断环境。测试设置 `DEPLOYMENT_TIER=test`、`TLS_DOMAIN=mv-test.epaipix.com`；正式设置 `DEPLOYMENT_TIER=production`、`TLS_DOMAIN=mv.epaipix.com`。`configure-single-platform.py` 按 tier 固定平台地址，拒绝 tier/domain 冲突，平台 Key 仍由受控 Secret 单独配置。

本手册环境表与发布规则优先于早期部署报告中的历史“测试服务器”称呼。

2026-10-19 起使用正式域名 `mv.epaipix.com`，HTTP `80` 自动跳转 HTTPS `443`。新媒体按环境写入 OSS，详见[存储配置](#oss-媒体存储与素材导出)；历史 TOS 对象保留原址。两台服务器从 Git 获取同一提交。测试环境验证带完整 SHA 的镜像，正式环境导入验收过的镜像包。

## 1. 部署原则

- 只部署已经提交并推送到 Git 远端的代码，服务器工作区必须干净。
- 禁止直接在服务器修改源码；修复必须在本地完成、测试、提交、推送后重新部署。
- 镜像标签固定为 `git-<完整 commit SHA>`，便于定位和回滚。
- `.env`、供应商 Token、TOS 密钥、数据库密码和 JWT 密钥只保存在服务器，不提交 Git。
- 数据库结构只通过 Alembic 更新；发布时后端入口会自动执行迁移。
- backend 采用一次性 green 容器切换：新版本通过健康检查后，由 `scripts/switch-backend.sh` 修改并 reload Nginx 上游，再重建 backend；正式 backend 健康后切回并排空 green。Nginx 通过 Docker 内嵌 DNS 运行时解析上游。
- PostgreSQL 和 Redis 不开放公网，维护时使用 SSH 隧道。
- 发布前在本地执行 `make preflight`；发布后执行服务器健康检查和远程自动化测试。

## 2. 本地部署与验证

### 2.1 首次准备

```bash
git clone <仓库地址> mv-agent-frontend
cd mv-agent-frontend
cp backend/.env.example backend/.env
```

填写 `backend/.env`，并按项目现有供应商配置准备 `backend/.provider_config.py`。这两个文件均被 Git 忽略。然后运行：

```bash
make dev
docker compose -f docker-compose.yml -f docker-compose.local-build.yml ps
curl -fsS http://127.0.0.1:5173/api/health  # 对外仅返回 {"ok":true}
```

浏览器访问 `http://127.0.0.1:5173`。应用不自动创建账号或按用户名授予超级管理员权限；首次管理员由受控运维流程显式配置，无默认密码。

### 2.2 发布前验证

```bash
make preflight
git status --short
git rev-parse HEAD
```

`make preflight` 必须通过，`git status --short` 应无输出。涉及用户旅程、API、权限或部署时，继续按 [`TESTING.md`](TESTING.md) 运行对应 Playwright。确认后提交并推送：

```bash
git push origin <当前分支>
```

记录准备部署的完整 SHA；服务器必须检出同一个 SHA，不能仅凭本地文件内容判断版本。

以下 SSH、推送与部署示例默认指向测试服务器；正式发布必须先满足上面的测试验收与授权规则，再显式替换为环境表中的正式目标。

## 3. 登录服务器

当前服务器：

```text
主机：120.77.71.145
用户：ubuntu
项目目录：/opt/mv-agent-frontend
Web 端口：5173
```

### 3.1 配置 SSH 公钥（首次执行）

在开发机检查已有公钥：

```bash
ls -l ~/.ssh/*.pub
```

如没有，创建专用密钥。不要把私钥发给任何人，也不要提交仓库：

```bash
ssh-keygen -t ed25519 -C "mv-agent-deploy" -f ~/.ssh/mv_agent_deploy
```

将公钥安装到服务器（该步骤可能需要输入服务器登录密码）：

```bash
ssh-copy-id -i ~/.ssh/mv_agent_deploy.pub root@120.77.71.145
```

如果开发机没有 `ssh-copy-id`，显示公钥并由服务器管理员把这一整行追加到 `/home/ubuntu/.ssh/authorized_keys`：

```bash
cat ~/.ssh/mv_agent_deploy.pub
```

服务器端权限应为：

```bash
chmod 700 /home/ubuntu/.ssh
chmod 600 /home/ubuntu/.ssh/authorized_keys
chown -R ubuntu:ubuntu /home/ubuntu/.ssh
```

### 3.2 建议的本机 SSH 配置

在 `~/.ssh/config` 添加以下内容，并执行 `chmod 600 ~/.ssh/config`：

```sshconfig
Host mv-agent-test
  HostName 120.77.71.145
  User root
  IdentityFile ~/.ssh/mv_agent_deploy
  IdentitiesOnly yes
  ServerAliveInterval 30
  ServerAliveCountMax 3
```

之后直接登录：

```bash
ssh mv-agent-test
```

未配置别名时使用：

```bash
ssh -i ~/.ssh/mv_agent_deploy root@120.77.71.145
```

首次连接要核对服务器指纹；不要在不确认主机身份时盲目接受变更后的指纹。登录后先确认身份和主机：

```bash
whoami
hostname
sudo -n true && echo "sudo 可用"
```

## 4. 服务器首次初始化

以下操作只在新服务器首次部署时执行。服务器当前为 Ubuntu，使用 `sudo`，不要假设存在 `root` 登录或 `sudo` 用户组。

### 4.1 安装基础工具和 Docker

优先按照 Docker 官方 Ubuntu 仓库安装 Docker Engine 与 Compose v2。安装后验证：

```bash
docker --version
docker compose version
git --version
curl --version
```

将 `ubuntu` 加入 Docker 用户组，然后重新登录使组权限生效：

```bash
sudo usermod -aG docker ubuntu
exit
```

重新 SSH 登录后：

```bash
docker info >/dev/null && echo "Docker 可用"
```

### 4.2 创建项目目录并克隆

```bash
sudo mkdir -p /opt/mv-agent-frontend
sudo chown ubuntu:ubuntu /opt/mv-agent-frontend
git clone <仓库 SSH 或 HTTPS 地址> /opt/mv-agent-frontend
cd /opt/mv-agent-frontend
```

私有仓库需要给服务器单独配置只读 deploy key 或其他受控 Git 凭证；不要复制个人 Git 私钥到服务器。

#### GitHub 不可达时的服务器裸仓库通道

中国大陆服务器访问 GitHub 可能超时。当前服务器已经准备了专用裸仓库 `/opt/mv-agent-frontend.git`，线上工作区将它配置为 `server` 远端。该通道仍是完整 Git 发布：开发机把已提交的对象推入裸仓库，线上工作区只执行 `fetch` 和 `--ff-only` 快进；禁止用 `scp`、`rsync` 或压缩包直接覆盖线上源码。

新服务器首次配置该通道时，在服务器执行：

```bash
sudo git init --bare /opt/mv-agent-frontend.git
sudo chown -R ubuntu:ubuntu /opt/mv-agent-frontend.git
cd /opt/mv-agent-frontend
git remote add server /opt/mv-agent-frontend.git
git remote -v
```

如果 `server` 已存在，不要重复添加。开发机不必永久增加远端，可以直接使用 SSH URL 推送。先确认开发机已把同一提交推送到 GitHub；随后在开发机执行：

```bash
git status --short
git rev-parse HEAD
git push ssh://root@120.77.71.145/opt/mv-agent-frontend.git main:main
```

如使用 `mv-agent-test` SSH 别名，URL 可写成 `ssh://mv-agent-test/opt/mv-agent-frontend.git`。出现“Git LFS locking API 不受支持”的提示不影响当前仓库，因为发布内容不依赖 Git LFS 锁；真正的推送失败必须处理，不能继续部署。

### 4.3 创建服务器配置

当前脚本内部沿用 `.env.production` 这个历史文件名；测试、正式均使用它，务必按本文环境表核对 `DEPLOYMENT_TIER`、域名和目标服务器：

```bash
cd /opt/mv-agent-frontend
cp .env.deploy.example .env.production
cp backend/.env.example backend/.env
chmod 600 .env.production backend/.env
```

`.env.production` 只保存非敏感部署参数：

```dotenv
REGISTRY=mvagent-local
POSTGRES_DB=mvagent
POSTGRES_USER=mvagent
FRONTEND_PORT=80
BACKEND_PORT=8000
```

可用以下命令分别生成 JWT 和数据库密码，输出只写入服务器配置，不发到聊天或日志：

```bash
openssl rand -hex 32
openssl rand -base64 36
```

首次从旧部署迁移时，先保留原配置并执行：

```bash
python3 scripts/migrate-runtime-secrets.py
scripts/validate-secret-layout.sh
```

脚本会把 JWT、数据库密码、模型 Key 和 TOS 凭据集中写入 `backend/.runtime_secrets.env`，把数据库密码单独写入 `backend/.postgres_password`，两者权限均为 `600`；backend/worker 运行 UID/GID 为 10001，发布脚本会把 runtime secret 属主设为 10001，数据库 password secret 保留数据库服务所需的宿主权限；随后从旧 `.env` 文件中移除敏感项。容器只读挂载 Secret，Docker metadata 中只保留空占位或 Secret 路径。轮换时修改 Secret 文件后滚动重建 backend 和 workers，禁止在命令行参数、聊天或日志中传值。

启用单机Worker拆分时，在服务器 `.env.production` 增加：

```dotenv
JOB_EXECUTION_MODE=worker
COMPOSE_PROFILES=workers
IMAGE_WORKER_CONCURRENCY=32
VIDEO_WORKER_CONCURRENCY=32
EXPORT_WORKER_CONCURRENCY=5
EXPORT_UPLOAD_PART_SIZE_MB=5
TOS_REQUEST_TIMEOUT_SECONDS=180
TOS_SOCKET_TIMEOUT_SECONDS=180
TOS_MAX_RETRY_COUNT=5
CHAT_WORKER_CONCURRENCY=2
STORYBOARD_WORKER_CONCURRENCY=64
STORYBOARD_GENERATION_CONCURRENCY=64
STORYBOARD_LINE_TIMEOUT_SECONDS=720
BUSINESS_BALANCE_CACHE_SECONDS=60
BALANCE_FORCE_COALESCE_SECONDS=10
BUSINESS_KEY_QUOTA_CACHE_SECONDS=300
BUSINESS_KEY_QUOTA_STALE_SECONDS=900
BUSINESS_RATE_LIMIT_COOLDOWN_SECONDS=60
BUSINESS_API_RATE_LIMIT_PER_MINUTE=45
WORKER_STALE_SECONDS=180
```

生产单机建议使用 `sudo PROJECT_DIR=/opt/mv-agent-frontend scripts/install-monitoring-systemd.sh` 安装 30 秒监控 timer；`install-maintenance-cron.sh` 会检测该 timer，仅在未启用时保留一分钟采集兜底。监控字段、容量口径和告警阈值见 `docs/ARCHITECTURE-CAPACITY-AND-OBSERVABILITY.md`。

所有 Worker 和 backend 使用同一个版本化后端镜像。视频拆为 `worker-wan`（WAN 3.0）、`worker-seedance`（Seedance 2.0）及 `worker-media`（其余视频），图片由 `worker-image` 独立领取。Compose 中对应的领取并发为 `WAN_WORKER_CONCURRENCY`（默认 1000）、`SEEDANCE_WORKER_CONCURRENCY`（默认 1000）、`VIDEO_WORKER_CONCURRENCY`（默认 32）。实际视频执行还受跨副本总槽位（默认 2000）、每模型槽位（默认 1000）和创建限速（默认 16 QPS）约束。素材导出并发见下方 OSS 配置。部署需启用 workers profile，并检查各视频队列、图片、导出、Chat 和分镜 Worker 的健康状态。

生产仅使用 `ALL_IN_ONE_*` 配置；旧 `AIGC_TOKEN` 与其他直连渠道配置在发布时清除。任何核验命令都不得打印 Token。

当前测试服务器安全组/防火墙对验收人员开放 SSH `22/tcp`，Web `80/tcp` 用于跳转，`443/tcp` 用于 HTTPS。后端 `8000` 只绑定回环地址，PostgreSQL/Redis 在服务器部署覆盖中不映射宿主机端口。

## 5. 每次发布的标准流程

### 5.0 生产 HTTPS 前置条件

域名解析和证书就绪后，在服务器准备只读证书目录，文件名固定为 `fullchain.pem`、`privkey.pem`。发布环境设置 `TLS_DOMAIN`、`TLS_CERT_DIR`，使用：

```bash
TLS_DOMAIN=mv-test.epaipix.com \
TLS_CERT_DIR=/etc/letsencrypt/live/example.com \
DEPLOY_TLS=1 DEPLOY_ENV=production ./scripts/deploy-local-images.sh
```

部署脚本会校验证书文件，并组合 `docker-compose.tls.yml`：80 自动 308 跳转、443 仅启用 TLS 1.2/1.3、响应带 HSTS，后端 Refresh Cookie 自动启用 Secure，发布准备同时更新共享 runtime 配置，Worker 可正常启动。生产应用禁止在 Secure 未开启时启动；当前仍为 HTTP 的服务器测试环境必须先完成域名和证书配置。发布会验证证书链、域名和密钥匹配，解引用复制证书到忽略目录后只读挂载，并在切换前执行 nginx -t；续期后再次发布会平滑 reload。成功后保存非敏感 TLS 配置，后续普通发布和回滚默认沿用，避免意外退回 HTTP。没有 DNS 与证书控制权时禁止用自签证书冒充完成。

HTTP 与 HTTPS 入口的 Nginx 使用实际对端地址重建 `X-Forwarded-For`。Compose 为 backend 设置 `TRUST_COMPOSE_FRONTEND=1`，API 只信任 Compose DNS 返回的 `frontend` 容器地址，最多缓存 5 秒。首次部署期间健康检查可直接访问 backend。解析失败时 API 使用 TCP 对端地址，1 秒后可重试解析。宿主机入口默认使用 TCP 对端地址。额外代理须在部署环境的 `TRUSTED_PROXY_NETWORKS` 中显式列出 IP 或 CIDR，以逗号分隔，并确保这些代理覆盖或正确追加转发头。多跳链从最近的代理向外取第一个未受信对端。

### 5.1 本地侧

```bash
cd <本机仓库目录>/mv-agent-frontend
make preflight
git status --short
git rev-parse HEAD
git push origin <当前分支>
```

只有目标提交已进入服务器跟踪的分支后才继续。如果采用 `main`，应先通过正常合并流程进入 `main`。

### 5.2 服务器获取精确版本

优先使用 GitHub 远端。在服务器执行：

```bash
ssh mv-agent-test
cd /opt/mv-agent-frontend
git status --short
git fetch --prune origin
git switch main
git pull --ff-only origin main
git rev-parse HEAD
```

若 `git status --short` 有输出，立即停止。不要 stash、覆盖或删除未知文件；先查明服务器为何存在源码改动。确认 `git rev-parse HEAD` 与待发布 SHA 完全一致。

如果 `git fetch origin` 长时间无输出，用带超时的只读命令确认是否为 GitHub 网络问题：

```bash
timeout 20 git ls-remote origin HEAD
curl -I --max-time 10 https://github.com
```

两者均超时时，不要持续重试占用发布窗口，也不要改线上源码。改用上一节的服务器裸仓库通道：先在开发机执行 `git push ssh://root@120.77.71.145/opt/mv-agent-frontend.git main:main`，再在服务器执行：

```bash
cd /opt/mv-agent-frontend
git status --short
git fetch server main
git switch main
git merge --ff-only server/main
git rev-parse HEAD
git status --short
```

最终必须同时满足：服务器完整 SHA 与开发机待发布 SHA 完全一致、服务器 `git status --short` 无输出。不要手工拼写完整 SHA；直接复制 `git rev-parse HEAD` 的输出，或使用以下双端核对方式：

```bash
# 开发机
git rev-parse HEAD

# 服务器
ssh mv-agent-test 'cd /opt/mv-agent-frontend && git rev-parse HEAD && git status --short'
```

### 5.3 在测试环境构建版本化镜像并部署

```bash
cd /opt/mv-agent-frontend
chmod +x scripts/deploy-local-images.sh scripts/deploy.sh
DEPLOY_ENV=production ./scripts/deploy-local-images.sh
```

这个命令会：

1. 拒绝脏工作区；
2. 读取当前完整 Git SHA；
3. 构建 `mvagent-local/mv-agent-frontend:git-<sha>` 和后端镜像；
4. 不从远程镜像仓库拉取；首次部署会先启动并等待 PostgreSQL、Redis 健康，后续发布为空操作；
5. 保持当前 frontend 服务，预检新镜像配置；
6. 启动带时间戳和进程号的一次性 green 容器（`compose run` 继承服务的环境、密钥与网络）。通过容器内和 Nginx 容器内两次健康检查后，显式将 Nginx 上游切至 green，再重建正式 backend。切流配置校验或 reload 失败会恢复旧配置并退出；green 健康检查失败则清理本次 green，当前 backend 继续服务；
7. 正式 backend 健康后将 Nginx 切回 backend，给 green 最多 60 秒终止排空窗口后删除。若切流之后发生失败，脚本保留可能承载流量的 green 并输出名称；修复 backend、确认切回后才能清理该容器。首次发布在正式 backend 就绪后启动 frontend。已有服务随后更新 Worker 和 frontend；
8. 用最终 frontend 的公开端口分别检查首页、经 Nginx 转发的 API 健康接口，均须返回 200。TLS 模式先校验并重载最终容器的证书，使用本机地址及真实域名验证 HTTPS。通过检查后将当前版本、上一版本和时间原子写入 `.deployment/info.json`，同步两个兼容版本文件。部署和回滚共用主机上的排他锁。工作台与管理后台顶部栏通过 `/api/release` 展示这次实际部署完成时间及 Git 版本短号，测试人员可据此确认页面是否为最新部署。

首次跨过数据库版本 `eb617531ca10` 时，镜像构建完成后先优雅排空并停止旧 `worker-image`，确认旧实例已停止再启动 green 执行迁移。Worker 模式下 API 仍会持久化受理图片请求，新 Worker 启动后消费积压，详见[分镜当前图片的唯一约束](ROLLBACK.md#分镜当前图片的唯一约束)。

默认完整发布会重建 backend 与全部 Worker。原因是运行时 Secret 虽以只读文件挂载，但应用只在进程启动时加载；即使镜像版本未变化，Key 轮换也必须启动新进程才能生效。

正常 Worker 模式按 `chat → storyboard → image → media → export → render → wan → seedance` 逐类排空和重建，不同时替换各类进程。SIGTERM 后旧进程停止领取并等待在途任务，Compose 宽限期分别为 2、10、20、30 分钟；这期间新提交仍保留在 PostgreSQL 队列。管理后台“服务器监控”可查看 `draining` 和在途数量。gpt-image-2 与 Seedance 创建请求使用按本地工单 ID 派生并预先持久化的稳定 `Idempotency-Key`，提交窗口中断后可安全恢复；未声明幂等能力的其他供应商仍进入人工核对而不是自动重提。

仅前端发布与末尾验收续跑使用独立入口，前置条件、失败处理和回滚见[切换与续验收](DEPLOY-ROLLOUT.md)。

切换期间新旧 backend 短暂共存并共同承接流量（共享同一数据库），因此每次发布必须保持 API 向后兼容；数据库迁移遵循 expand/contract。

构建期间另开一个 SSH 会话观察资源，避免误以为进程卡死：

```bash
docker stats
df -h
docker system df
```

不要在构建未结束时重复启动第二次构建。失败时先保留完整日志，根据“8. 排障”处理。

### 5.4 封存测试验收结果并晋级正式

两端使用同一 Git 提交和相同的镜像命名空间。测试镜像可以来自 §5.3 的构建，也可以导入同一 SHA 的 CI 候选；采用 CI 镜像时，校验两个归档的 SHA-256 与 image.id，配置本环境 Secret，执行 `DEPLOY_ENV=production python3 scripts/configure-single-platform.py` 准备平台配置，再使用 `DEPLOY_SKIP_PULL=1 scripts/deploy.sh "git-$sha"` 发布测试。业务验收覆盖本次实际改动。

在测试机的干净检出中运行下面的命令，使用无交互的可执行业务验收脚本，脚本失败时须返回非零退出码。调用方可在其中运行已有远程 E2E，凭据保存在测试环境。核验程序持有本机发布锁，调用线上健康检查和业务验收，在验收前后对照前后端和启用的 Worker 镜像、容器及数据库迁移版本与本机的发布记录。只有按正常拓扑完成发布的版本可封存。涉及真实生成时，沿用本次唯一 Agent 验收批次和三个归因请求头。重跑先核对该批次已有工单、归档与费用。镜像包放在源码树外的数据盘，各批次使用新目录。

```bash
sha=$(git rev-parse HEAD)
read -r -p '本次业务验收脚本的绝对路径: ' checks
batch="${sha}-$(date -u +%Y%m%dT%H%M%SZ)"
bundle="/data/mv-agent-maintenance/accepted/$batch"
printf 'sha=%s\nbatch=%s\n' "$sha" "$batch"
python3 scripts/release_bundle.py accept "$sha" "$bundle" -- "$checks"
```

保存测试提交、批次名及成功输出的 **receipt SHA-256** 到本次发布记录。包中有 `images.tar` 和 `receipt.json`。收据记录完整提交、镜像标签、两个不可变镜像 ID、归档哈希、测试环境、验收时间和发布模式。测试机随后可以继续发布其他版本。

获得本次正式发布授权后，从受信 SSH 通道复制这两个文件。下面的命令在具备两端权限的发布机运行，正式机用自己的数据盘目录。已有内网直传通道时可直接复制同一目录。重复传输只影响接收目录，正式导入前会再次校验整个归档。

```bash
read -r -p '测试发布记录中的批次名（SHA-UTC时间）: ' batch
[[ "$batch" =~ ^[0-9a-f]{40}-[0-9]{8}T[0-9]{6}Z$ ]] || exit 1
bundle="/data/mv-agent-maintenance/accepted/$batch"
incoming="/var/lib/docker/mv-agent-maintenance/release-transfers/$batch"
ssh root@120.24.38.200 "install -d -m 700 '$incoming'"
scp -3 "root@120.77.71.145:$bundle/images.tar" "root@120.24.38.200:$incoming/"
scp -3 "root@120.77.71.145:$bundle/receipt.json" "root@120.24.38.200:$incoming/"
```

在正式机按 §5.2 检出完整 SHA，按本次变更完成数据库备份与配置准备。使用先前独立保存的测试收据校验值，执行：

```bash
sha=$(git rev-parse HEAD)
read -r -p '测试发布记录中的批次名: ' batch
read -r -p '测试发布记录中的 receipt SHA-256: ' receipt_sha256
incoming="/var/lib/docker/mv-agent-maintenance/release-transfers/$batch"
python3 scripts/release_bundle.py promote "$sha" "$incoming" "$receipt_sha256"
```

晋级入口检查环境和域名、工作区、提交、收据、归档与镜像 ID，全量模式先准备本环境平台配置，再经 `scripts/deploy.sh` 切换，完成后复核运行镜像并执行线上健康检查。正式业务验收按第 6 节执行。断点续验收只用于已形成切换检查点的版本，见[切换与续验收](DEPLOY-ROLLOUT.md)。

## 6. 发布后验证

### 6.1 服务器内检查

```bash
cd /opt/mv-agent-frontend
export RELEASE_VERSION="$(python3 -c 'import json; print(json.load(open(".deployment/info.json"))["version"])')"
printf 'RELEASE_VERSION=%s\n' "$RELEASE_VERSION"
docker compose --env-file .env.production \
  -f docker-compose.yml -f docker-compose.production.yml ps
curl -fsS http://127.0.0.1:8000/api/health
curl -fsS http://127.0.0.1:80/api/health
./scripts/online-health-check.sh
```

检查迁移和最近日志：

```bash
docker compose --env-file .env.production \
  -f docker-compose.yml -f docker-compose.production.yml exec backend alembic current
docker compose --env-file .env.production \
  -f docker-compose.yml -f docker-compose.production.yml logs --tail=200 backend frontend
```

`docker-compose.production.yml` 的镜像名要求 `RELEASE_VERSION`。若未先从 `.deployment/info.json` 导出，会出现 `required variable RELEASE_VERSION is missing`；这是检查命令缺少参数，不代表容器故障。

日志中不得出现持续重启、迁移失败、数据库认证失败或供应商密钥缺失。

### 6.2 开发机远程验收

```bash
curl -fsS https://mv-test.epaipix.com/api/health
# 凭据写入 e2e/.env（模板见 e2e/.env.example）后免环境变量直跑
npm run test:remote:api && npm run test:remote:frontend
```

真实模型与媒体生成会产生费用，仅在明确需要全链路验收时按 [`TESTING.md`](TESTING.md)「真实生成全链路」显式开启；远程验收命令与上线验收清单见同一文档。

### 6.3 安装维护任务（首次成功部署后）

```bash
cd /opt/mv-agent-frontend
MAINTENANCE_LOG_DIR=/var/lib/docker/mv-agent-maintenance/logs \
BACKUP_DIR=/var/lib/docker/mv-agent-maintenance/backups \
  ./scripts/install-maintenance-cron.sh
crontab -l
```

该脚本安装每5分钟健康检查、每分钟宿主机资源采样、每日03:15 PostgreSQL备份及每周日04:15隔离恢复验证。测试服务器把日志和本机备份放在200 GB数据盘的 `/var/lib/docker/mv-agent-maintenance/`，避免占满40 GB系统盘。资源采样读取默认路由公网网卡，只把发送字节增量计入自然月流量；配额按 `300 × 1024³` 字节计算。备份还需按 [`BACKUP-RESTORE.md`](BACKUP-RESTORE.md) 同步到 TOS 备份目录。

## 7. 数据库和 Redis 安全访问

默认不开放数据库端口。需要从开发机维护 PostgreSQL 时建立 SSH 隧道：

```bash
ssh -N -L 15433:127.0.0.1:5433 mv-agent-test
```

但服务器部署覆盖默认移除了宿主机 PostgreSQL 端口；更稳妥的日常检查是在服务器容器内执行：

```bash
cd /opt/mv-agent-frontend
set -a
source .env.production
set +a
docker compose --env-file .env.production \
  -f docker-compose.yml -f docker-compose.production.yml \
  exec postgres psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"
```

若确需 GUI 隧道访问，应创建只绑定 `127.0.0.1` 的运维覆盖文件，部署后立即移除；禁止将 `5432/5433` 或 `6379/6380` 暴露到 `0.0.0.0`。Redis 检查优先使用：

```bash
docker compose --env-file .env.production \
  -f docker-compose.yml -f docker-compose.production.yml exec redis redis-cli ping
```

## 8. 常见故障排查

### SSH 连接失败

```bash
ssh -vvv mv-agent-test
```

依次检查云安全组 `22/tcp`、用户名是否为 `ubuntu`、IdentityFile 是否正确、服务器 `authorized_keys` 权限和磁盘是否已满。`REMOTE HOST IDENTIFICATION HAS CHANGED` 必须先人工核对服务器指纹，不要直接删除 known_hosts 记录后重试。

### Git 更新失败

- `git status --short` 非空：停止部署，确认改动来源。
- `git pull --ff-only` 失败：说明服务器分支发生分叉，禁止强制 reset；在本地整理分支后再部署。
- 私有仓库认证失败：检查服务器 deploy key 是否仍有仓库只读权限。
- 服务器访问 GitHub 超时：按 4.2 和 5.2 使用 `/opt/mv-agent-frontend.git` 裸仓库通道，仍然只允许 Git fast-forward 发布。

### Docker 构建慢或失败

```bash
docker system df
df -h
free -h
journalctl -u docker --since "30 min ago" --no-pager
```

不要同时运行多个构建。只清理确认不再用于回滚的旧镜像；不要执行会删除卷的命令。依赖源变更必须先在本地验证并提交到 Git，禁止只改服务器 Dockerfile。

Compose 输出 `buildx isn't installed` 时会回退到 Docker 默认 builder；只要后续镜像构建完成即可。若要消除警告，应在独立维护窗口安装与当前 Docker Engine 匹配的 Buildx 插件，不要在发布过程中临时切换构建器。

### 服务不健康

```bash
docker compose --env-file .env.production \
  -f docker-compose.yml -f docker-compose.production.yml ps
docker compose --env-file .env.production \
  -f docker-compose.yml -f docker-compose.production.yml logs --tail=300 backend
curl -v http://127.0.0.1:8000/api/health
```

优先定位迁移、配置、数据库、Redis、磁盘和上游供应商错误，不要反复重启掩盖首个异常。

### 部署中止于 green 健康检查

`deploy.sh` 输出 `green backend health check failed` 表示新版本容器未通过健康检查，脚本已打印 green 容器最后 100 行日志并中止，当前版本仍在正常服务。按日志定位迁移、配置或供应商问题，修复后重新部署；不要跳过失败直接强启旧流程。

## 9. 回滚

先读取版本记录：

```bash
cd /opt/mv-agent-frontend
python3 -m json.tool .deployment/info.json
```

服务器本地仍保留上一版本镜像时执行：

```bash
DEPLOY_ENV=production ./scripts/rollback.sh
```

回滚后重复第 6 节全部健康检查和核心远程测试。数据库迁移一般不自动 downgrade；涉及不兼容数据或破坏性迁移时，立即停止写入并按 [`ROLLBACK.md`](ROLLBACK.md) 与 [`INCIDENT-RUNBOOK.md`](INCIDENT-RUNBOOK.md) 处理。

## 10. v1.0.0 后再评估的事项

正式域名/HTTPS 已纳入当前部署路径；预发布、多节点和远程镜像仓库另行评估。backend 已在单机上用一次性 green 容器实现平滑切换（消除部署 502 窗口），多副本蓝绿/滚动发布、远程镜像仓库和容量扩展另行评估。独立测试/正式隔离及本文测试先行的发布规则当前已生效，不属于未来事项。

## all in one 渠道

`c9d52e8b310a` 前向迁移仅注册当前 MV 使用的三个图片模型、SD2.0 / Wan3.0 / H3，以及 GPT-6.1-Sol、GPT-6-Astra、GPT-6-Sol。文本模型处于启用状态，但不替换现有全局默认。模型编码使用 `-all-in-one` 后缀；SD2.0 提交给该渠道的编码是 `seedance-2.0`，H3 是 `MiniMax-H3`。不继承英和账户的 `asset://` 或报价规则。

在受限的 `backend/.runtime_secrets.env` 中配置 `ALL_IN_ONE_API_KEY`；测试必须设 `ALL_IN_ONE_BASE_URL=https://mg-test.epaipix.com`，正式必须设 `ALL_IN_ONE_BASE_URL=https://mg.epaipix.com`，并分别使用对应平台的 Key。个人 Key 使用 `ALL_IN_ONE_SYSTEM_KEY=false`，省略 `X-User-Id`；只有平台提供的系统 Key 才设为 `true`，由持久化任务用户提供稳定身份。所有调用携带原 Agent 批次归因，不能把个人 Key 的用户绑定错误改为忽略隔离。

管理后台文本模型对比入口可以选择三个新增文本模型。媒体生成与子项目批量修改都使用动态模型目录。图片与视频走异步平台工单，保存平台任务 ID 和稳定幂等键；恢复只查询同一工单。提交 5xx/断网且未拿到任务 ID 时进入人工核对，不盲目重提；已拿到 ID 时查询原任务。平台计费状态与原始用量保留在 usage 中，缺少报价规则或待核账不能当作免费。

2026-10-13 验证中，当前 Key 有效，但文本/媒体创建与大部分报价返回上游 500，GPT-6.1-Sol 未开放生成。须由平台修复后完成真实创建、恢复、交付和费用验收，再发布；目录启用并不代表验收通过。

## 正式域名证书与历史 TOS 配置（2026-10-19）

此节的 TOS 媒体路径用于历史素材。当前写入配置见[OSS 媒体存储与素材导出](#oss-媒体存储与素材导出)。

域名 `mv.epaipix.com` 指向当前服务器。首次安装 certbot 后执行 HTTP-01：

```bash
certbot certonly --manual --preferred-challenges http --non-interactive --agree-tos \
  --register-unsafely-without-email -d mv.epaipix.com \
  --manual-auth-hook /opt/mv-agent-frontend/scripts/acme-http-hook.sh
```

认证钩子只向当前 frontend 容器写入 ACME challenge，不停止网站。证书目录为 `/etc/letsencrypt/live/mv.epaipix.com`，按 §5.0 部署。成功后将版本化 `scripts/reload-tls-certificate.sh` 链接到 `/etc/letsencrypt/renewal-hooks/deploy/`，启用 certbot.timer，并执行 `certbot renew --dry-run`。续期钩子仅复制证书并检查、平滑重载 nginx，不触发模型调用。

历史正式媒体路径为 `mv/production/references/` 和 `mv/production/videos/`；测试默认 `mv/test/references/`、`mv/test/videos/`。备份使用同 Bucket 的 `mv/production/backups/database/`；必须提供服务端 Secret 中的 `BACKUP_TOS_ENCRYPTION_KEY`（配置脚本首次生成，后续保留），上传和下载均使用 SSE-C AES256。即使媒体 Bucket 允许公开读，无该密钥也不能下载备份。密钥必须另存受控密码管理器，丢失后无法恢复这些备份；不得放在 TOS 同目录或 Git 中。

## 独立测试服务器

测试环境为 `root@120.77.71.145`，入口 `https://mv-test.epaipix.com`；正式环境保持 `https://mv.epaipix.com`。两台机器各自拥有 PostgreSQL、Redis、JWT、管理员和加密备份密钥，不复制生产用户/项目数据。all in one 平台入口和 Key 按环境隔离；历史测试媒体路径为 `mv/test/references/`、`mv/test/videos/`，备份使用 `mv/test/backups/database/`。

测试服务器 `.env.production`（仅是 Docker 加固覆盖的历史文件名）必须设置 `DEPLOYMENT_TIER=test`、`TLS_DOMAIN=mv-test.epaipix.com`、`APP_CORS_ORIGINS=https://mv-test.epaipix.com`。发布准备脚本从该文件持久读取 tier/domain，后续不显式传环境变量也不会重置为正式目录。4核机器采用图片4、视频4、导出1、分镜2并发。

新服务器先启动 PostgreSQL/Redis，用版本化镜像执行 Alembic，再由受控运维流程显式建立管理员、密码哈希及超级管理员角色关联。应用初始化仅补齐系统配置、只读人物和权限定义，不创建账号，不按 `admin` 用户名授予权限。测试环境旧 `admin` 已按用户授权永久删除，仅保留 `dev01` 超级管理员；已删除自动建号函数、启动调用、开关和一次性默认建号脚本。

首次证书可在80端口临时提供 `.deployment/acme` webroot，执行 certbot `certonly --webroot`。正式 nginx 以只读卷持续提供同一 challenge 目录。续期定时器和部署钩子与正式环境相同，证书独立签发、续期，不共享私钥。


### OSS 媒体存储与素材导出

新上传、模型素材归档、缩略图与导出包使用 `STORAGE_BACKEND=oss`。两个环境分别在 runtime secret 中设置对应环境的 `OSS_BUCKET`、`OSS_REGION`、`OSS_ACCESS_KEY_ID`、`OSS_ACCESS_KEY_SECRET` 与 `OSS_PREFIX`。视频交付要求 MV 与同环境平台共用同地域 OSS 桶及标准公网域名。发布切流前用平台 /v1/account/archive-config 核对；独立桶或自定义交付域名会中止发布。MV 目录为 `mv/<tier>/media`，使用个人平台 Key 时追加 `/users/<平台归属段>`。从该环境 Key 的认证接口 `/v1/account/credits` 读取绑定账号，经平台的 `user_path_segment` 取得归属段。MV 自身的 `users/<MV user_id>/...` 作为下一级隔离目录。保留 TOS 凭据供历史原图下载签名和备份使用。OSS 使用同地域内网传输，浏览器和模型引用使用稳定 HTTPS 公网对象地址，桶需支持已有媒体交付所需的公开读。测试与正式必须分开验收。

系统人物头像由 Alembic 修订 `0dc71af19e32` 切换。升级前须配置该环境的 OSS 写入和公网读取权限，并保留原头像的 TOS 读取能力。迁移复制内置人物原图和缩略图，验证 OSS 公网对象可读后提交地址。空库在 seed 前准备头像对象，已有库按实际头像版本复制。迁移可重试，源 TOS 对象保留。测试发布后检查系统人物 API 返回的原图和缩略图以及浏览器显示，再验收正式环境。历史生成工单、私有人物与备份均不在此迁移范围内。

素材 ZIP 按用户最多等待 100 个（`EXPORT_PER_USER_QUEUE_LIMIT`），领取后释放等待名额。同子项目重复提交复用在途工单。Go `worker-export` 在 PostgreSQL 同一领取规则下全环境逐包导出，覆盖多个副本。容器限额为 2.5 vCPU、1.5 GiB。独立的 `worker-render` 仅领成片，单进程并发 1，PostgreSQL 同时限制全环境最多执行 1 个成片；容器限额为 2.5 vCPU、4 GiB。两项均为上限，CPU 仍共享宿主机容量。发布时先排空并替换原共享 worker，再启动成片 worker。部署环境的 `worker-export` 直接运行 `mv-export-worker`。Go 进程负责数据库领取、租约续期和恢复、历史 TOS 读取、ZIP 组包、OSS V4 签名上传及进度回写。同环境 OSS 且已知大小的素材包按每组最多 30 条视频并行，每条视频一个 OSS 分片，各组之间等待上传完成，同组共享内存缓冲预算。人物图、Markdown 和 ZIP 目录合并为最后一个分片。历史混合来源、缺失大小或超出 ZIP32 布局的包继续按 16 MiB 分片流式上传。FastAPI 保持原有导出提交、状态查询和下载接口。成片渲染仍由独立执行池限流，并使用独立的临时文件和上传参数。回滚至仅支持 TOS 的旧镜像前，同时恢复旧环境配置；已发放的 OSS 公网 URL 保持有效。

拆分容量验收使用测试服独立 PostgreSQL、Redis 和同环境 OSS。4 个约 177 MiB 的素材 ZIP 与 1 个 4K 成片（16 段 × 4 秒，含歌曲和 ASS 字幕）同时执行，ZIP 容器峰值 344 MiB，4 个导出分别用时 6.88～6.99 秒；成片容器峰值 2,687 MiB，导出用时 282 秒。两个峰值均取自容器 cgroup，5 个工单全部完成，两个容器均未触发 OOM。此组数据覆盖上述输入规模。
