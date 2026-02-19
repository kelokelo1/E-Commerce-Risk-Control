# 电商风控系统 API 契约（前端对接版）

- Base URL：`/api/v1`（前端 Vite 已把 `/api` 代理到 `http://127.0.0.1:8000`）
- 认证：`Authorization: Bearer <accessToken>`，令牌由 `POST /auth/login` 下发
- 业务调用方：额外使用 `X-Service-Token` 头（服务身份）
- 幂等：`X-Idempotency-Key` 头，缺省时使用 `eventId`
- 错误体：`{ "error": { "code", "message", "detail", "retryable", "traceId" } }`
- 时间：ISO8601（带时区），前端统一用 dayjs 格式化

## 1. 认证 /auth

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| POST | /auth/login | 公开 | 入参 `{username,password}`；返回 `{accessToken,expiresAt,user:{id,username,displayName,role,roleLabel,permissions[]}}` |
| GET | /auth/me | 登录 | 当前账号与权限点 |
| POST | /auth/change-password | 登录 | `{old_password,new_password}` |
| GET | /auth/users | admin:user | 账号列表 |

**权限点（permissions）**：`event:submit, case:read, case:claim, case:dispose, case:archive, rule:read, rule:write, rule:publish, list:read, list:write, model:read, model:write, model:publish, simulate:run, backtest:run, metric:read, graph:read, audit:read, admin:config, admin:user, business:read, business:reset, llm:use`

角色权限：审核员=案件+只读策略+大盘+仿真；策略师=规则/名单/模型/回测+只读案件；管理员=审计+配置+账号；调用方=仅提交事件。

## 2. 事件网关 /events

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| POST | /events/decision | 服务令牌 | 提交事件，同步返回决策 |
| POST | /events/decision/internal | 登录用户 | 同上（演示/仿真） |
| GET | /events/types | 公开 | 事件类型与字段说明 |
| GET | /events/{eventId} | case:read | 该事件的决策与业务状态 |

决策响应结构见 `frontend/src/types.ts` 的 `DecisionResult`。

## 3. 态势大盘 /metrics

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| GET | /metrics/dashboard?hours=&environment=&bucketMinutes=&timeBasis= | metric:read | 大盘数据（cards / 分布 / 规则排行 / 趋势 / 延迟分位 / 预估防护金额 / 口径说明） |
| GET | /metrics/recent-decisions?limit= | metric:read | 实时事件滚屏 |
| GET | /metrics/consistency?hours= | metric:read | 一致性自检（决策数、证据完整性、Outbox 积压） |
| GET | /metrics/feature-dictionary | metric:read | 特征字典 + 实现一致性检查 |

`timeBasis`：`event_time`（默认，业务发生时间）| `decided_at`（系统决策时间）。
拦截率口径：`rejectRate = 初始 Reject 事件数 / 成功获得初始决策的事件数`。

## 4. 审核工作台 /cases

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| GET | /cases?risk_level=&event_type=&status=&decision=&user_id=&assignee_id=&created_from=&created_to=&page=&page_size= | case:read | 分页列表，返回 `{total,page,pageSize,items[],enums}` |
| GET | /cases/{caseNo} | case:read | 详情（冻结证据 + 处置动作 + 时间线 + 实时画像） |
| GET | /cases/{caseNo}/profile | case:read | 实时画像 |
| POST | /cases/{caseNo}/claim | case:claim | 领取（并发冲突返回 409） |
| POST | /cases/{caseNo}/release?note= | case:claim | 释放 |
| POST | /cases/{caseNo}/transfer?target_user_id=&note= | case:claim | 转派 |
| POST | /cases/{caseNo}/dispose | case:dispose | 提交结论，见下 |
| POST | /cases/{caseNo}/archive?note= | case:archive | 归档 |

dispose 入参：
```json
{
  "conclusion": "confirmed_fraud | false_positive | insufficient | need_more_info",
  "note": "至少 5 个字符的处置原因",
  "confirmed": true,
  "actions": [
    { "actionType": "blacklist_user", "targetType": "user", "targetValue": "U2026001" },
    { "actionType": "ban_device", "targetType": "device", "targetValue": "DEV-FARM-01" },
    { "actionType": "reject_refund", "targetType": "refund", "targetValue": "RFD_0001" }
  ],
  "context": { "order_id": "...", "refund_id": "...", "coupon_id": "..." }
}
```
处置动作类型：`pass_action, reject_action, cancel_order, reject_refund, approve_refund, blacklist_user, ban_device, blacklist_ip, blacklist_address, blacklist_phone, revoke_coupon, freeze_account`。
若任一动作失败，返回 `409`，`error.code = DISPOSAL_PARTIAL_FAILURE`，`error.detail.case` 为最新案件详情。

## 5. 策略与规则 /strategy

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| GET | /strategy/rules?scenario=&enabled=&keyword= | rule:read | 规则列表 |
| POST | /strategy/rules | rule:write | 新增规则 |
| PUT | /strategy/rules/{id} | rule:write | 编辑规则 |
| POST | /strategy/rules/{id}/toggle?enabled=&reason= | rule:write | 启停 |
| POST | /strategy/rules/{id}/retire?reason= | rule:write | 退役 |
| GET | /strategy/rules/{id}/revisions | rule:read | 变更历史 |
| GET | /strategy/versions | rule:read | 版本列表 |
| GET | /strategy/versions/{version} | rule:read | 版本详情（含冻结规则快照） |
| POST | /strategy/publish | rule:publish | `{name,description,config}` 发布新版本 |
| POST | /strategy/rollback?target_version=&reason= | rule:publish | 回滚 |
| GET | /strategy/active | rule:read | 当前生效策略 + 默认策略配置 |
| GET | /strategy/metadata | rule:read | 条件编辑器元数据 |

规则体：`{code,name,scenario,description,condition,score,severity,priority,enabled,challengeResolvable}`
条件树：`{"op":"AND","children":[...]}` 或 `{"field":"device_user_cnt_24h","operator":"gte","value":5}`
操作符：`eq,ne,gt,gte,lt,lte,in,not_in,contains,not_contains,exists,not_exists`
策略配置（config）：`{thresholds:{lowMax,mediumMax}, grayListScore, fusion, requireModel, challenge:{enabled,scenarios,ttlSeconds,maxAttempts,maxRounds,onFailure,onTimeout,blockCriticalSeverity}, lateToleranceSeconds, scoreCap, hardRejectSeverity}`

## 6. 名单库 /lists

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| GET | /lists?listType=&entityType=&keyword=&enabled=&page=&pageSize= | list:read | 查询，返回 `{total,items,stats,enums}` |
| POST | /lists | list:write | 新增 `{listType,entityType,entityValue,reason,effectiveTo,enabled}` |
| PUT | /lists/{id} | list:write | 编辑 |
| DELETE | /lists/{id}?reason= | list:write | 移除 |
| POST | /lists/import | list:write | form-data：`listType,entityType,dryRun,content\|file` |
| GET | /lists/import/template | list:read | 模板 |

导入返回：`{batchId,dryRun,totalRows,inserted,duplicates,failed,errors[],preview[],precheck{}}`

## 7. 二次验证 /challenges

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| GET | /challenges?status=&limit= | case:read | 列表 |
| GET | /challenges/{challengeId} | case:read | 详情 |
| POST | /challenges/verify | case:read | `{challengeId,otp,userId}`，返回 `{challenge,recheck,finalDecisionId}` |

验证码通过本机 Mailpit 投递：UI `http://localhost:8025`。
recheck 只解除 `challengeResolvable=true` 的规则贡献，其余证据保留；结果可能是 Pass / Review / Reject。

## 8. 画像与图谱 /graph

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| GET | /graph/profile/{userId} | graph:read | 画像（facts 事实 / inferences 推测分离） |
| GET | /graph/neighbors?entityType=&entityValue=&depth=&limit=&fromTs=&toTs= | graph:read | 关联实体展开，返回 `{nodes[],edges[],truncated,note}` |
| GET | /graph/rings?entityType=&entityValue=&minShared=&limit= | graph:read | 团伙筛查 |
| GET | /graph/stats | graph:read | 图谱规模 |

## 9. 仿真与回测 /lab

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| POST | /lab/simulate | simulate:run | `{event:{...},scenarioName?,strategyVersion?}` 返回逐步链路 |
| POST | /lab/backtest | backtest:run | `{datasetVersion,baselineStrategyVersion,candidateStrategyVersion,featureMode,limit}` |
| GET | /lab/backtests?limit= | backtest:run | 回测历史 |
| GET | /lab/simulations?limit= | simulate:run | 仿真历史 |
| GET | /lab/templates | simulate:run | 用例模板（含四类风险正反样本） |

simulate 返回 `{runNo,valid,decision,ruleHits,modelEvidence,featureSnapshot,listEvidence,trace:{steps[]},notes[]}`；
`trace.steps` 依次为：事件校验 → 名单匹配 → 特征计算 → 规则判定链路 → 模型推理 → 决策仲裁。

## 10. 风险模型 /models

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| GET | /models | model:read | 版本列表 + 运行时状态 |
| POST | /models/train | model:write | `{datasetVersion,algorithm,testSize,randomState}` |
| POST | /models/{version}/publish | model:publish | 发布 |
| POST | /models/{version}/rollback | model:publish | 回滚 |
| GET | /models/health | model:read | 运行时健康 |
| GET | /models/{version} | model:read | 详情（含产物体积、训练配置） |
| GET | /models/{version}/report | model:read | 评估报告 |

metrics 结构：`{datasetVersion,train{},test{precision,recall,f1,prAuc,rocAuc,confusionMatrix{}},byScenario{},globalImportance{},dataProfile{},disclaimer}`

## 11. 审计与运行 /audit

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| GET | /audit?action=&actor=&objectType=&createdFrom=&createdTo=&page=&pageSize= | audit:read | 审计查询（含 prevHash/hash） |
| GET | /audit/verify | audit:read | 哈希链完整性校验 |
| GET | /audit/actions | audit:read | 动作字典 |
| GET | /audit/system | audit:read | 依赖状态、表规模、Outbox、外部系统链接 |

## 12. 模拟电商业务 /business

| 方法 | 路径 | 权限 |
|---|---|---|
| GET | /business/state/{eventId} | business:read |
| GET | /business/orders?userId=&status=&limit= | business:read |
| GET | /business/refunds?userId=&status=&limit= | business:read |
| GET | /business/coupons?userId=&status=&limit= | business:read |
| GET | /business/users?keyword=&limit= | business:read |

## 13. 系统管理 /admin

| 方法 | 路径 | 权限 |
|---|---|---|
| GET | /admin/configs | admin:config |
| PUT | /admin/configs/{key} | admin:config |
| GET | /admin/outbox | admin:config |
| POST | /admin/outbox/retry | admin:config |
| POST | /admin/rebuild-features?environment= | admin:config |

## 14. 运维端点（非 /api/v1）

- `GET /healthz`：依赖健康（postgres/redis/neo4j/kafka）+ 模型运行时 + LLM 配置状态
- `GET /metrics`：Prometheus 指标
- `GET /docs`：Swagger UI
