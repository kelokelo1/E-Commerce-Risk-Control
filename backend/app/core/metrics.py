"""Prometheus 指标：吞吐、延迟、错误、积压、依赖健康。"""
from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

event_requests = Counter(
    "risk_event_requests_total",
    "风控事件接入请求数",
    ["event_type", "outcome"],  # outcome: accepted|invalid|error|replayed
)
decision_total = Counter(
    "risk_decisions_total",
    "风控决策结果数",
    ["decision", "risk_level", "event_type"],
)
decision_latency = Histogram(
    "risk_decision_duration_seconds",
    "风控决策耗时",
    buckets=(0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.15, 0.2, 0.3, 0.5, 1.0, 2.0, 5.0),
)
rule_hits = Counter("risk_rule_hits_total", "规则命中次数", ["rule_code", "scenario"])
feature_latency = Histogram(
    "risk_feature_duration_seconds", "特征计算耗时", buckets=(0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5)
)
model_latency = Histogram(
    "risk_model_duration_seconds", "模型推理耗时", buckets=(0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25)
)
cases_pending = Gauge("risk_cases_pending", "待审案件数")
cases_by_status = Gauge("risk_cases_total", "案件数（按状态）", ["status"])
kafka_consumer_lag = Gauge("risk_kafka_consumer_lag", "异步消费者积压", ["topic", "group"])
kafka_publish_failures = Counter("risk_kafka_publish_failures_total", "Kafka 发布失败次数", ["topic"])
dependency_up = Gauge("risk_dependency_up", "依赖可用性 1=up 0=down", ["dependency"])
challenge_total = Counter("risk_challenge_total", "挑战状态流转", ["status"])
disposal_total = Counter("risk_disposal_actions_total", "处置动作执行", ["action_type", "status"])
llm_calls = Counter("risk_llm_calls_total", "LLM 调用结果", ["status"])
