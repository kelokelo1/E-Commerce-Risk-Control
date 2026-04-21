# 部署与运维手册

## 1. 环境要求

| 项目 | 最低 | 建议 | 说明 |
|---|---|---|---|
| 操作系统 | Windows 10 / macOS 12 / Linux | — | 本仓库在 Windows 11 + Docker Desktop 4.92 上验证 |
| CPU | 4 核 | 8 核及以上 | 决策接口压测需要并发余量 |
| 内存 | 12 GB | 16 GB 及以上 | 7 个容器 + WSL 虚拟机开销；详见第 6 节的内存注意事项 |
| 磁盘 | 20 GB 可用 | 40 GB | Docker 镜像约 3.5 GB，数据卷随演示数据增长 |
| Docker | 24+ | Docker Desktop 4.4x | 需支持 `docker compose` v2 |
| Python | 3.12 | 3.12 | 后端与验收脚本 |
| Node.js | 20+ | 22+ | 仅前端需要 |

## 2. 首次部署

```bash
git clone <repo> && cd 电商风控
cp .env.example .env          # 按需修改端口与口令

docker compose up -d          # 启动全部依赖
docker compose ps             # 等待全部 healthy

cd backend
python -m venv .venv
./.venv/Scripts/python.exe -m pip install -r requirements.txt

./.venv/Scripts/python.exe -m scripts.init_db        # 建表 + 收紧 audit_logs 权限
./.venv/Scripts/python.exe -m scripts.seed_demo      # 演示账号 + 商品券 + 规则策略 + 四类风险场景数据
./.venv/Scripts/python.exe -m scripts.train_and_publish   # 训练并发布风险模型
bash scripts/run_api.sh                               # 启动后端（前台）

# 另开终端
cd frontend && npm install && npm run dev             # http://localhost:5174
```

### Windows 端口注意事项

Windows 会保留 8979-9078 端口段（`netsh interface ipv4 show excludedportrange protocol=tcp` 可查），
Docker 映射落到该区间会报 `bind: An attempt was made to access a socket in a way forbidden by its access permissions`。
本仓库已把 Prometheus 映射到 **19090**；若本机 5173 被占用，前端固定使用 **5174**。
如需修改端口，改 `.env` 后重新 `docker compose up -d`。

## 3. 日常运维命令

```bash
# 服务启停
docker compose up -d                       # 启动依赖
docker compose stop                        # 暂停（保留容器与数据）
docker compose down                        # 停止并删除容器（保留数据卷）
docker compose down -v                     # 连同数据卷一起删除（危险）

bash scripts/run_api.sh                    # 启动后端（前台）
bash scripts/stop_api.sh                   # 停止占用 8000 端口的后端进程

# 健康检查
curl http://127.0.0.1:8000/healthz         # 依赖 + 模型 + LLM 状态
curl http://127.0.0.1:8000/metrics         # Prometheus 指标

# 重建演示数据（清空业务与风控数据）
cd backend && ./.venv/Scripts/python.exe -m scripts.seed_demo --reset

# 只重建表结构（保留脚本幂等）
cd backend && ./.venv/Scripts/python.exe -m scripts.init_db --drop
```

## 4. 常见故障处理

### 4.1 `docker` 命令报 500 Internal Server Error

Docker Desktop 引擎崩溃（常见诱因是内存压力，见第 6 节）。处理：

```powershell
# 1) 确认内存
Get-CimInstance Win32_OperatingSystem | Select-Object FreePhysicalMemory, TotalVisibleMemorySize
# 2) 限制 WSL 内存（一次性配置，写入 %USERPROFILE%\.wslconfig）
#    [wsl2] memory=8GB / swap=2GB / sparseVhd=true
#    [experimental] autoMemoryReclaim=gradual
wsl --shutdown
Get-Process 'Docker Desktop' -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Process 'C:\Program Files\Docker\Docker\Docker Desktop.exe'
# 3) 等待约 1 分钟后重启依赖栈
docker compose up -d
```

### 4.2 端口被占用

```bash
bash scripts/stop_api.sh                   # 停止 8000 端口上的后端
netstat -ano | grep LISTENING | grep ':5174'   # 查看占用端口的 PID
```

### 4.3 决策接口返回 503 `DEPENDENCY_UNAVAILABLE`

说明 PostgreSQL 或 Redis 不可用。接口会**快速失败**（数据库连接超时 5 秒、命令超时 15 秒、
Redis socket 超时 2 秒），不会挂死请求。

```bash
docker compose ps                 # 确认容器状态
curl http://127.0.0.1:8000/healthz   # 定位是哪个依赖
```

### 4.4 特征值与历史不一致

可能的原因：Redis 缓存在决策落库失败后被补偿删除但未完全对齐，或缓存被直接清空。处理：

```bash
# 按持久化事件重放重建滑动窗口（管理员接口）
curl -X POST http://127.0.0.1:8000/api/v1/admin/rebuild-features \
  -H "Authorization: Bearer <admin-token>"

# 或直接查一致性自检
curl "http://127.0.0.1:8000/api/v1/metrics/consistency?hours=24" \
  -H "Authorization: Bearer <admin-token>"
```

### 4.5 异步消息积压或失败

```bash
curl http://127.0.0.1:8000/api/v1/admin/outbox -H "Authorization: Bearer <admin-token>"
curl -X POST http://127.0.0.1:8000/api/v1/admin/outbox/retry -H "Authorization: Bearer <admin-token>"
```

Outbox 记录在**决策返回之前**就已随事务提交，因此 Kafka 短时不可用不会丢失已返回的决策；
恢复后 publisher 会自动继续投递（`attempts >= 10` 的记录标记为 failed 并保留错误信息）。

### 4.6 图谱查询失败

`GRAPH_ENABLED=true` 时若 Neo4j 不可用，图谱接口返回明确的依赖故障错误（不会返回空图假装正常）。
检查 `docker compose logs neo4j`；首次启动需要约 40 秒完成初始化。

## 5. 备份与恢复

```bash
# 数据库
docker compose exec -T postgres pg_dump -U risk riskdb > backup_$(date +%F).sql
cat backup_2026-03-20.sql | docker compose exec -T postgres psql -U risk -d riskdb

# Neo4j 图谱可直接从决策事件重建
#   在「审计与运行」页点击「重投失败的异步消息」，或重新执行 sync_decision
```

**注意**：恢复数据库备份时，`audit_logs` 表由 owner 角色导入即可（触发器只阻止 UPDATE/DELETE，
不阻止 INSERT），恢复后请执行一次哈希链校验确认完整性。

## 6. 内存注意事项（重要）

本机实测：Docker Desktop 的 WSL 虚拟机默认可增长到物理内存的 50%（16 GB 机器即 8 GB），
且不会主动归还给 Windows。当 Windows 侧可用内存耗尽时，Docker 引擎会崩溃，
表现为 `docker ps` 返回 500、已映射端口连接被拒、容器内服务无响应。

缓解措施（本仓库已采用）：

1. 在 `%USERPROFILE%\.wslconfig` 中显式限制并开启空闲回收：
   ```ini
   [wsl2]
   memory=8GB
   processors=8
   swap=2GB
   sparseVhd=true
   [experimental]
   autoMemoryReclaim=gradual
   ```
2. 收敛容器内存：Kafka 堆 `-Xmx512m`，Neo4j 堆 768m + pagecache 384m（见 `docker-compose.yml`）。

实测本仓库 7 个容器的常驻内存：

| 容器 | 常驻内存 |
|---|---|
| rc-neo4j | ~670 MB |
| rc-kafka | ~360 MB |
| rc-grafana | ~120 MB |
| rc-prometheus | ~95 MB |
| rc-postgres | ~60 MB |
| rc-mailpit | ~10 MB |
| rc-redis | ~3 MB |
| **合计** | **约 1.3 GB** |

若本机内存紧张，可只启动必需服务：`docker compose up -d postgres redis kafka neo4j mailpit`
（不启动 Prometheus 与 Grafana 时，`/metrics` 端点仍然可用，只是没有采集与看板）。

## 7. 数据重置清单

| 目标 | 操作 |
|---|---|
| 只清空风控业务数据（保留账号与规则） | `TRUNCATE` 相关表后重新执行 `seed_demo --reset` |
| 完全重置演示数据 | `./.venv/Scripts/python.exe -m scripts.seed_demo --reset` |
| 完全重置数据库结构 | `./.venv/Scripts/python.exe -m scripts.init_db --drop` 后再执行 seed |
| 清空 Neo4j 图谱 | `MATCH (n) DETACH DELETE n`（Neo4j Browser 中执行） |
| 清空 Redis 特征窗口 | 调 `POST /api/v1/admin/rebuild-features`，或 `docker compose exec redis redis-cli FLUSHDB` 后重建 |
| 清空 Mailpit 邮件 | Mailpit UI 中删除全部 |
| 清空 Kafka 消息 | `docker compose down -v` 会一并删除（含其它数据卷） |

## 8. 端口被占用时的应急处理

本机可能出现「端口被 WSL 侧残留监听占住」的情况：`netstat -ano` 显示某端口处于 LISTENING，
但对应 PID 在 Windows 进程列表中不存在（属于 WSL 网络命名空间），无法用 taskkill 结束。
此时后端启动会报 `[Errno 10048]`。

处理办法（无需改动代码，全部通过环境变量覆盖）：

```bash
# 后端换端口启动
APP_PORT=8090 bash backend/scripts/run_api.sh

# 前端把代理指向新端口
cd frontend && VITE_API_TARGET=http://127.0.0.1:8090 npm run dev
```

彻底清理则重启 Docker Desktop 并执行 `wsl --shutdown`（会一并停止全部容器）。

### 新增端口映射的生效延迟

修改 `.env` 中任何容器端口后执行 `docker compose up -d --force-recreate <service>`，
Docker Desktop 建立新的端口转发需要**约 30-60 秒**；在此之前连接会表现为超时，
容易误判为服务故障。请等待并重试后再判定。

## 9. 依赖故障时的系统行为

| 故障 | 系统行为 |
|---|---|
| Redis 不可用 | 事件接口返回 §503 DEPENDENCY_UNAVAILABLE§（可重试），不静默跳过特征写入，也不假装放行 |
| PostgreSQL 不可用 | 健康检查返回 degraded；数据库连接 5 秒超时、命令 15 秒超时，请求快速失败而不是挂死 |
| Neo4j 不可用 | 图谱接口返回明确的依赖故障，不返回空图 |
| Kafka 不可用 | 决策仍正常返回（证据已在同一事务写入 Outbox），恢复后自动继续投递 |
| 邮件服务不可用 | 挑战仍正常创建，§delivery_status = failed§ 且错误原因可在挑战详情中查询；**不会伪装成投递成功** |
| 模型未发布 / 加载失败 | 决策证据中产生 §MODEL_UNAVAILABLE§ 理由、§modelScore = null§，综合分仅由规则与名单得出；不会用规则结果冒充模型输出 |
