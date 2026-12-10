# 从零读懂 Go 素材导出 Worker

这份导读以 `ba9effd` 为基线。当前导出 Worker 的编译与测试要求 Go 1.25 或以上。建议先跟一条工单走完，再回头看协程和二进制格式。

## 项目里有几个 Go 程序

按 Git 跟踪的 `.go` 文件计，修改前共有 11 个文件、2,211 个物理行，包含空行、注释和测试。

| 程序 | 实现行 | 测试行 | 合计 | 角色 |
| --- | ---: | ---: | ---: | --- |
| `backend/tools/exportworker` | 1,404 | 452 | 1,856 | Compose 服务 `worker-export` 的常驻 Go 进程 |
| `backend/tools/streamzip` | 307 | 48 | 355 | 由 Python 素材打包路径按条件调用的命令行助手，当前后端 Dockerfile 只构建 exportworker |

其余 Compose worker 走 `backend/worker-entrypoint.sh`，由它执行 `python -m app.worker`。这里的主项目「导出全部」把每个子项目分别入队。后续「下载全部」提交另一个工单，用已有的子项目 ZIP 做汇总包。

## 第一遍：跟着一张工单读

| 文件 | 先找这些函数 | 进去以后看什么 |
| --- | --- | --- |
| [main.go](../backend/tools/exportworker/main.go) | `run → serve → execute → process` | Docker 启动的入口，健康检查、领单、续租、停机以及进度回调 |
| [config.go](../backend/tools/exportworker/config.go) | `readConfig` | 全环境和本进程各一个槽位，默认 180 秒租约以及 OSS 环境约束 |
| [repository.go](../backend/tools/exportworker/repository.go) | `claim → manifest → progress → finish` | SQL 事务，工单如何占槽，用户数据怎么隔离，进度和终态怎么写回 |
| [zip64.go](../backend/tools/exportworker/zip64.go) | `buildArchive → prepareEntry → appendEntry` | 50 个一组并发读取，逐条按顺序写 ZIP，内存不足时暂存磁盘 |
| [archive.go](../backend/tools/exportworker/archive.go) | `getOnce → Write → submitReader` | 内网与历史媒体读取，字节如何成为 OSS 分片 |
| [progress.go](../backend/tools/exportworker/progress.go) | `signal → report → display` | 读取字节、已确认上传字节与页面进度如何对应 |

费曼复述：后台接到一张装箱清单。一次开工一箱，每箱最多同时取 50 件货。取货完成顺序自由，入箱顺序按清单。箱子通过分段运输送到 OSS。仓库确认所有分段合并成完整的一箱，数据库才记完成。

## 第二遍：逐个学实际用到的 Go 语法

### 文件、声明与控制流

| 语法 | 用自己的话解释 | 在本项目哪里看 |
| --- | --- | --- |
| `package main`、`import (...)` | 同目录下同包的文件一起编译。可执行程序从 `func main()` 开始。import 指明这一文件使用的包。 | `main.go` 文件头，`go.mod` 管理模块和依赖版本。 |
| `const`、`var`、`:=`、`=` | 常量、变量声明、函数内简短声明、给已存在的变量赋值。简短声明至少引入一个同作用域的新变量。 | `partSize = 16 << 20`，`var used int`，`tx, err := ...`，`active++`。 |
| 零值、`nil`、`_` | 数字默认 0，布尔默认 false，部分引用类型默认 nil。下划线是明确丢弃某个值。 | `err == nil` 表示本次调用无错误，`_ = ...AbortMultipartUpload(...)` 放弃处理清理错误。 |
| `if 初始化; 条件` | 把只用于判断的变量限制在这段 if 的作用域内。 | `if err := publish(snapshot); err != nil`。 |
| `for` 与 `range` | Go 用 for 同时表达条件循环和计数循环。range 可遍历切片，也可对整数重复指定次数。 | `for range fixedPartBuffers` 初始化缓冲池，`for n, item := range ...` 取得索引和元素。 |
| 数字与转换 | `int64` 可表达大文件大小，`uint64` 用于 ZIP64 的无符号字段。不同数值类型之间通常显式转换。 | `int64(len(header))`，`uint64(offset)`，`float64(p.uploaded)/mib`。 |
| 位运算 `<<` | 左移 n 位相当于乘以 2 的 n 次方。 | `1 << 20` 是 1 MiB，`3 << 30` 是 3 GiB。 |

### 数据、函数与接口

| 语法 | 用自己的话解释 | 在本项目哪里看 |
| --- | --- | --- |
| `type ... struct` 与 `T{Field: value}` | struct 把有关的数据放在一起，花括号字面量按字段名构造值。 | `job` 保存工单标识，`manifest` 保存清单，`archiveSnapshot{...}` 是一次进度快照。 |
| 大写字段、反引号标签 | 包级名字或字段以大写开头可被其他包访问。结构体标签提供给 JSON 等库。 | `source.URL` 的标签是 `json:"url"`，`source.Name` 对应 `arcname`。 |
| `[]T`、`make`、`append` | 切片表示一段连续元素。make 创建切片或通道。append 可分配新底层空间，所以要接回返回值。 | `make([]zipEntry, 0, len(m.sources)+1)` 初始长度为 0、预留容量。 |
| `items[first:last]` | 左边包含，右边排除。 | 分组读取每批最多 50 条。 |
| 指针 `*T`、取地址 `&x`、解引用 `*p` | 指针指向同一份数据。持有指针可以修改原值，Go 调用时仍按值传参，传的是地址的副本。 | `&multipart{...}`，`*part = uploaded`，数据库 `Scan(&healthy)`。 |
| 接收者 `func (r repository) ...` 与 `func (m *multipart) ...` | 接收者把方法关联到类型。值接收者拿到值的副本，指针接收者可修改原对象。 | `r.claim`、`m.Write`。复制 repository 仍共享其数据库池指针。 |
| 多返回值、`error`、命名返回 | 函数可以同时返回数据和错误。调用方通常立即判断错误。命名结果在退出前可被 defer 读取。 | `prepareEntry(...)(entry preparedEntry)` 的清理会检查 `entry.err`。 |
| 函数值与闭包 | 函数可以作为参数，可以读取声明位置附近的变量。 | `archiveProgress` 是函数类型，`process` 传入访问工单和数据库的进度回调。 |
| 接口 | 类型有匹配的方法就实现接口。调用侧只依赖方法约定。 | `io.Writer` 要求 `Write([]byte) (int, error)`。`entryBody`、`downloadBudget` 与 `multipart` 分别接住不同阶段的字节。 |
| 可变参数与 `...` | 调用时可以传多个值，也可以用 `slice...` 展开一组参数。 | `io.MultiWriter(budget, body, checksum)` 将同一段数据交给三个写入器，ZIP 编码中用 append 展开字节。 |
| 原始字符串和格式化 | 反引号字符串保留换行，适合嵌入 SQL。`fmt.Sprintf` 用格式动词构造字符串。 | SQL 的 `$1` 是数据库绑定参数，`videos/%02d.mp4` 将镜头序号格式化成至少两位。 |
| 错误包装 | `%w` 保留底层错误，`errors.Is` 可跨包装识别错误，`errors.Join` 合并多个错误。 | 启动报错、识别 `errLost`、压缩器写入与关闭错误。 |

### 并发与资源管理

| 语法或库类型 | 用自己的话解释 | 在本项目哪里看 |
| --- | --- | --- |
| `go func() { ... }()` | 在独立协程执行函数，当前协程继续走。Go 模块版本下 range 的循环变量每轮独立。 | 分组读取协程捕获每轮的 item，经参数接收当前成员的结果通道。 |
| `chan T`、`chan<- T`、`<-ch`、`ch <- x` | 通道搬运值。发送方向可以写入，接收操作可等待顺序所需的结果。 | 每素材一个容量为一的通道，主循环按清单顺序接收。 |
| `struct{}{}`、`close(ch)` | 零字段值适合发信号。关闭通道可让接收者知道发送方已退出。 | `changed` 合并进度事件，`reportDone` 用来等待进度协程退出。 |
| `select`、`default` | 等待多个事件任选一个就绪分支。有 default 时可以立即返回。 | `serve` 等停止、心跳、轮询和完成。`signal` 遇到已满的进度通道就合并到已有通知。 |
| `defer` | 当前函数退出时逆序执行清理。直接传入 defer 的调用参数会先求值。 | 关闭 HTTP 响应、清理临时文件、回滚未提交事务、失败时撤销 OSS 上传。 |
| `context.Context` 与取消 | 标准库将超时、停机或错误作为信号向下传递。相关 I/O 或循环需要观察该信号才能退出。 | `WithCancelCause` 保留打包失败原因，`WithoutCancel` 让撤销上传可使用新设的清理超时。 |
| `sync.WaitGroup` | 用 Add 登记任务，用 Done 结束任务，用 Wait 等待已登记任务。 | 分片提交后并发上传，每组结束前等待已经发出的请求。 |
| `atomic.Int64`、加权信号量 | 原子计数允许多协程安全读取和累加单个数字。加权信号量按申请字节数管理预算。 | `progress.go` 统计读写两端，`prepareEntry` 用 `TryAcquire` 争取内存额度。多个原子值组成的快照允许采样时刻有细微差异。 |

## 第三遍：自己推演三段代码

先把真实代码里的这段读出来。它位于 `main.go` 的 `serve` 函数中。

```go
batch, err := r.claim(ctx, c.slots, c.workers-active)
if err != nil {
    if stop.Err() == nil {
        log.Printf("claim exports: %v", err)
    }
    return
}
```

第一行同时接收批次和错误。第二行判断是否出错。第三行区分异常领取失败与停机造成的取消，停机过程中无需把取消当成领单故障。实际函数随后从本轮领单返回。可以用同一种方法阅读下方循环。每看到一个 `go`，就追问它由谁启动、结果发给谁、失败时如何退出。

1. **领单。** A、B 同时调用 `claim`。A 先拿事务锁，把一单写为 running 后释放锁。B 随后看到槽位已用完。反过来问，进程被杀后谁释放名额？答案是后续巡检根据过期租约改回 queued 或写入终态。
2. **读第 1 和第 2 个素材。** 第 2 个先读完，结果缓存在它自己的通道。主循环仍等第 1 个，因此 ZIP 条目顺序稳定。读取字节由独立进度协程上报，可以先增加。素材大约每 250 毫秒合并上报一次。只有 OSS 返回成功和 ETag 的分片才增加已确认上传字节。预估总大小缺失时，读取进度可用完成条目数估算。源数据字节与 ZIP 字节采用不同口径，最终组包完成时可使用实际 ZIP 大小。
3. **看 95% 与 100%。** 分片全部成功后，上报 95%，再请求 OSS 合并。合并成功并在数据库事务里写入 ready 后，才是 100%。组边界只等已发出的分片上传，尾缓冲可以留到下一组；最后的 ZIP 目录也从同一个写入器提交。

自测问题：为什么没有把 ZIP 的中央目录和每个视频同时写？中央目录要记录每个条目已经确定的偏移和大小，而且它的位置在成员之后。并发适合拿数据和传分片，写 ZIP 字节的逻辑顺序由一个写入端管理。

## 测试代码怎么读

- `archive_test.go` 用本地 HTTP 服务模拟 OSS，收集分片并核对拼出的包。
- `zip64_test.go` 检查内存不足时落盘、先报告进度再完成一整组，以及 ZIP64 大条目的可读性。
- `repository_test.go` 验证 PostgreSQL 工单生命周期。默认的 `go test ./...` 会跳过此测试。只有显式设置 `GO_EXPORT_WORKER_DISPOSABLE_DB=1`，且连接隔离的 `mv_local_proof` 数据库时才执行。
