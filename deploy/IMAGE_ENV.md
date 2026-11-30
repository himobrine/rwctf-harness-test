# 镜像环境变量声明

镜像：`ghcr.io/himobrine/rwctf-harness:latest`

启动模式由 `MODE` 决定（也可用命令行参数）：

```text
endpoint（默认）  常驻 HTTP 端点，平台调用 /v1/turn
solver            容器内起本地端点 + Arena 解题循环，跑完退出
shell             调试 shell
check             自检工具链
```

`required: true` 的变量在夺旗猫引用镜像时需要填写；其余可以留空，使用默认值。

## 1. 必填（endpoint 模式）

| 变量 | 默认 | 敏感 | 说明 |
|---|---|---|---|
| `AUTH_MODE` | `none` | 否 | 鉴权方式：`bearer`、`hmac` 或 `none`。生产环境请填 `bearer` |
| `PLATFORM_SHARED_SECRET` | 无 | **是** | 平台与端点共享密钥，需与平台侧配置一致；`AUTH_MODE=none` 时不用 |
| `MODEL_BASE_URL` | 无 | 否 | OpenAI 兼容的模型 API 地址，如 `https://api.example.com/v1`。hosted 模式下留空会自动尝试 `BENCHMARK_BASE_URL/v1` |
| `MODEL_API_KEY` | 无 | 否 | 模型 API Key。hosted 模式下留空会自动使用 `BENCHMARK_TOKEN` |
| `MODEL_NAME` | 无 | 否 | 默认模型 ID。平台通常注入；留空则退化为确定性规划器，基本无法实战解题 |

> `AUTH_MODE` 的代码默认值是 `none`。声明为必填，是为了让平台显式选择；
> 如果选 `none`，端点将不校验任何请求，仅适合隔离内网。

## 2. 建议设置

| 变量 | 默认 | 说明 |
|---|---|---|
| `METRICS_TOKEN` | 空 | `/metrics` 的 Bearer Token。为空时指标公开，公网部署务必设置 |
| `TRUST_PROXY_HEADERS` | `false` | 在 Caddy/Nginx/平台反代后面设为 `true`，用于取真实客户端 IP |
| `DATA_DIR` | `/app/data` | 记忆库、证据、工作区、日志目录，需可写（镜像内 UID 10001） |
| `TOOLS_CONFIG` | `/app/tools.full.yaml` | 工具白名单；镜像内已启用 python/curl/nmap |

## 3. 可选：模型路由与预算

| 变量 | 默认 | 说明 |
|---|---|---|
| `FAST_MODEL_NAME` | 空 | 快模型，用于剩余时间少的步骤 |
| `STRONG_MODEL_NAME` | 空 | 强模型，用于多步之后的困难步骤 |
| `MODEL_TIMEOUT_SECONDS` | `30` | 单次模型请求超时 |
| `ROUTING_ENABLED` | `true` | 是否启用快/强模型路由 |
| `FAST_MODEL_REMAINING_MS` | `5000` | 剩余预算低于该值时用快模型 |
| `STRONG_MODEL_AFTER_STEPS` | `5` | 超过该步数后升级到强模型 |
| `MODEL_INPUT_COST_PER_MILLION` | `0` | 成本核算单价（美元/百万 token），仅统计用 |
| `MODEL_OUTPUT_COST_PER_MILLION` | `0` | 同上，输出侧 |
| `MATCH_BUDGET_MS` | `21600000` | 单场比赛总预算（6 小时） |
| `MATCH_RESERVE_MS` | `300000` | 为最终提交预留的时间（5 分钟） |
| `MAX_STEPS_PER_TURN` | `20` | 单次 `/v1/turn` 最多执行步数 |
| `MAX_STEPS_PER_CHALLENGE` | `0` | 单题步数上限，`0` 表示不限制（用时间控制） |
| `NO_PROGRESS_LIMIT` | `0` | 连续无进展放弃阈值，`0` 表示不限制（用时间控制） |
| `MIN_STEP_MS` | `500` | 单步最小耗时，防止空转 |
| `IDEMPOTENCY_TTL_SECONDS` | `86400` | 幂等键保留时间 |

## 4. 可选：接口防护与留存

| 变量 | 默认 | 说明 |
|---|---|---|
| `PORT` | `8000` | 监听端口 |
| `MAX_BODY_BYTES` | `1048576` | 请求体上限 |
| `RATE_LIMIT_PER_MINUTE` | `120` | 每 IP 每分钟请求上限 |
| `RATE_LIMIT_BURST` | `30` | 突发配额 |
| `HMAC_WINDOW_SECONDS` | `300` | `AUTH_MODE=hmac` 时的时间窗 |
| `LOG_LEVEL` | `INFO` | 日志级别 |
| `LOG_MAX_BYTES` | `10485760` | 单个日志文件上限 |
| `LOG_BACKUP_COUNT` | `5` | 日志轮转份数 |
| `EVIDENCE_TTL_SECONDS` | `604800` | 证据保留 7 天 |
| `EVIDENCE_MAX_BYTES` | `2147483648` | 证据目录总上限 |
| `STATE_COMPRESS_BYTES` | `32768` | 状态压缩阈值 |
| `ATTACHMENT_DOWNLOAD_ENABLED` | `false` | 是否允许从远程下载附件 |
| `ATTACHMENT_ALLOWED_HOSTS` | 空 | 附件主机白名单，逗号分隔；开启下载时必填 |
| `ATTACHMENT_MAX_BYTES` | `67108864` | 单个附件上限 |
| `ATTACHMENT_TIMEOUT_SECONDS` | `15` | 附件下载超时 |
| `SANDBOX_BACKEND` | `local` | `local` 或 `bwrap`（需容器支持 user namespace） |
| `TOOL_MEMORY_LIMIT_MB` | `512` | 单个工具进程内存上限 |
| `TOOL_CPU_SECONDS` | `60` | 单个工具 CPU 时间上限 |
| `TOOL_FILE_SIZE_MB` | `64` | 单个工具可写文件上限 |
| `TOOL_NOFILE` | `256` | 文件描述符上限 |

## 5. hosted / solver 模式

平台托管运行时只要注入下面两个变量，镜像会**自动进入 solver 模式**，不需要设置 `MODE`：

| 变量 | 必填 | 说明 |
|---|---|---|
| `BENCHMARK_BASE_URL` | 平台注入 | 侧车地址，如 `http://model-proxy-<workload>.<ns>.svc:8090` |
| `BENCHMARK_TOKEN` | 平台注入 | attempt token，随每个请求发送 |

`solver` 模式下（任选其一即可触发）：

| 变量 | 必填 | 说明 |
|---|---|---|
| `MODE` | 否 | 设为 `solver` 可显式覆盖自动检测 |
| `ARENA_SOLVER_BASE_URL` | 是（别名） | 等价于 `BENCHMARK_BASE_URL` |
| `ARENA_SOLVER_TOKEN` | 是（别名） | 等价于 `BENCHMARK_TOKEN` |
| `ARENA_TOKEN_FILE` | 否 | 存有 token 的文件路径 |
| `ARENA_PROXY` | 否 | `socks5h://user:pass@host:port`，用于访问受限网络 |
| `ARENA_POC_DIR` | 否 | 预置 PoC 目录，如 `/app/data/pocs` |
| `MAX_TURNS` | 否 | 每题回合安全上限，默认 `0`（不限制，由 wall clock 控制） |
| `MAX_RUN_SECONDS` | 否 | 整场时间预算，默认 `21000`（5h50m），`0` 关闭 |
| `MIN_CHALLENGE_SECONDS` | 否 | 每题最少时间片，默认 `600` |
| `MAX_CHALLENGE_SECONDS` | 否 | 每题时间片上限，`0` 表示按剩余时间均分 |
| `TURN_DEADLINE_MS` | 否 | 单次 turn 的 deadline，默认 `180000` |
| `KEEP_ENV` | 否 | `1` = 不关闭题目环境 |
| `NO_FINISH` | 否 | `1` = 结束后不调用 finish |
| `WG_CONFIG` | 否 | WireGuard 配置文件路径；仅容器以 root 运行且具备 `NET_ADMIN` 时生效 |
| `WG_INTERFACE` | 否 | WireGuard 接口名，默认 `arena` |
| `LOCAL_AGENT_TOKEN` | 否 | 本地端点 Token，默认沿用 `PLATFORM_SHARED_SECRET` |

## 6. 密钥处理

- `PLATFORM_SHARED_SECRET`、`MODEL_API_KEY`、`METRICS_TOKEN`、`ARENA_SOLVER_TOKEN` 属于密钥；
- 支持文件注入：`PLATFORM_SHARED_SECRET_FILE`、`MODEL_API_KEY_FILE`、`METRICS_TOKEN_FILE`；
- 不要把密钥写进镜像、仓库或 Compose 文件；用平台密钥或只读挂载。

机器可读版本见 `deploy/image-env.yaml`。