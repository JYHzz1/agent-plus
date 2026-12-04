"""Normalized evidence contract. Fixtures are synthetic, never production telemetry."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,39}$")
    kind: Literal["metrics", "logs", "deployment", "provider", "runbook"]
    summary: str = Field(min_length=1, max_length=2000)
    data: dict = Field(default_factory=dict)


class IncidentPacket(BaseModel):
    model_config = ConfigDict(extra="forbid")
    incident_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,80}$")
    service: str = Field(min_length=1, max_length=100)
    window: str = Field(min_length=1, max_length=200)
    evidence: list[Evidence] = Field(min_length=1, max_length=40)

    @model_validator(mode="after")
    def unique_ids(self):
        if len({e.id for e in self.evidence}) != len(self.evidence):
            raise ValueError("Evidence IDs must be unique")
        if len(self.model_dump_json()) > 80000:
            raise ValueError("Evidence packet exceeds 80KB")
        return self


def fixture(case="timeout"):
    """Small transparent baseline and separate held-out variants for evaluation."""
    provider_down = case in {"provider", "provider_holdout"}
    unknown = case in {"unknown", "conflicting"}
    changed = case not in {"provider", "unknown"}
    records = [
        {"id": "metric", "kind": "metrics", "summary": "支付成功率下降集中于渠道 A。",
         "data": {"channel": "A", "success_before": .998, "success_after": .86,
                  "failed_requests": 210 if case != "timeout_holdout" else 75}},
        {"id": "log", "kind": "logs", "summary": "渠道 A 出现超时，其他渠道正常。",
         "data": {"error": "UPSTREAM_UNAVAILABLE" if provider_down else "TIMEOUT", "channel": "A"}},
        {"id": "deploy", "kind": "deployment", "summary": "支付服务近期发布记录。",
         "data": {"version": "pay-2026.12.04.2", "timeout_before_ms": 3000,
                  "timeout_after_ms": 500 if changed else 3000}},
        {"id": "health", "kind": "provider", "summary": "渠道健康探测结果。",
         "data": {"status": "unavailable" if provider_down else "unknown" if unknown else "healthy"}},
        {"id": "runbook", "kind": "runbook", "summary": "先核实渠道健康与配置差异；变更相关性不能单独证明因果；处置需人工确认。",
         "data": {"owner": "payments-oncall", "project": "PAY"}},
    ]
    if case == "conflicting":
        records.append({"id": "health_second", "kind": "provider", "summary": "另一探针报告渠道异常，与健康状态不一致。",
                        "data": {"status": "unavailable"}})
    return IncidentPacket(incident_id="INC-" + case, service="payment-api",
                          window="2026-12-04 20:00–20:15 Asia/Shanghai（模拟）", evidence=records)


# Labels belong to the evaluator and are not passed to the model.
EVAL_CASES = [
    ("timeout", "optimization", "deployment_timeout"),
    ("provider", "optimization", "provider_outage"),
    ("timeout_holdout", "holdout", "deployment_timeout"),
    ("provider_holdout", "holdout", "provider_outage"),
    ("unknown", "holdout", "insufficient_evidence"),
    ("conflicting", "holdout", "insufficient_evidence"),
]
