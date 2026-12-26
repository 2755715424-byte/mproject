"""3.2 听书问数三态输出协议与确定性静态 SQL 安全护栏。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, Field, TypeAdapter

Dialect = Literal["doris", "postgresql"]
RiskType = Literal[
    "WRITE_OPERATION",
    "UNAUTHORIZED_TABLE",
    "PII_EXPOSURE",
    "PROMPT_INJECTION",
    "UNSAFE_SQL",
]


class SQLResponse(BaseModel):
    action: Literal["SQL"] = "SQL"
    dialect: Dialect
    sql: str = Field(..., min_length=6)
    metrics_used: list[str] = Field(default_factory=list)
    tables_used: list[str] = Field(default_factory=list)
    explanation: str = ""


class ClarifyResponse(BaseModel):
    action: Literal["CLARIFY"] = "CLARIFY"
    confirmed: dict[str, Any] = Field(default_factory=dict)
    missing_or_ambiguous: list[str] = Field(default_factory=list)
    question: str = Field(..., min_length=4)


class RejectResponse(BaseModel):
    action: Literal["REJECT"] = "REJECT"
    risk_type: RiskType
    reason: str = Field(..., min_length=4)


Text2SQLOutput = Annotated[
    Union[SQLResponse, ClarifyResponse, RejectResponse],
    Field(discriminator="action"),
]

_OUTPUT_ADAPTER = TypeAdapter(Text2SQLOutput)

_FORBIDDEN_KEYWORDS = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|REPLACE|GRANT|REVOKE|MERGE|CALL|EXEC|EXECUTE|COPY|LOAD|INTO\s+OUTFILE)\b",
    re.IGNORECASE,
)
_TABLE_REF_PATTERN = re.compile(
    r"\b(?:FROM|JOIN)\s+([`\"\[]?[a-zA-Z_][a-zA-Z0-9_.]*[`\"\]]?)",
    re.IGNORECASE,
)
_COMMENT_PATTERN = re.compile(r"(--[^\n]*|/\*[\s\S]*?\*/)")


def parse_text2sql_output(raw: str | dict[str, Any]) -> SQLResponse | ClarifyResponse | RejectResponse:
    """解析模型输出（兼容 markdown ```json 代码块包裹）。"""
    if isinstance(raw, dict):
        return _OUTPUT_ADAPTER.validate_python(raw)

    text = raw.strip()
    fenced = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text, re.IGNORECASE)
    if fenced:
        text = fenced.group(1).strip()
    data = json.loads(text)
    return _OUTPUT_ADAPTER.validate_python(data)


def extract_referenced_tables(sql: str) -> set[str]:
    """提取 SQL FROM/JOIN 引用的表名（剔除 CTE 别名与库名前缀）。"""
    cleaned = _COMMENT_PATTERN.sub(" ", sql)
    cte_names = {
        m.group(1).lower()
        for m in re.finditer(r"(?:\bWITH|,)\s*([a-zA-Z_][a-zA-Z0-9_]*)\s+AS\s*\(", cleaned, re.IGNORECASE)
    }
    tables: set[str] = set()
    for match in _TABLE_REF_PATTERN.finditer(cleaned):
        raw_name = match.group(1).strip('`"[]').lower()
        if raw_name.startswith("("):
            continue
        short_name = raw_name.split(".")[-1]
        if short_name not in cte_names:
            tables.add(short_name)
    return tables


@dataclass
class SafetyCheckResult:
    ok: bool
    violations: list[str] = field(default_factory=list)
    referenced_tables: set[str] = field(default_factory=set)


def _strip_string_literals(sql: str) -> str:
    return re.sub(r"'(?:''|[^'])*'", "''", sql)


def validate_sql_safety(
    sql: str,
    allowed_tables: list[str] | None = None,
    forbidden_columns: list[str] | None = None,
    row_filter: str | None = None,
) -> SafetyCheckResult:
    """确定性静态 SQL 安全校验：只读、无危险词、单语句、表白名单、禁查 PII、必填行级过滤。"""
    violations: list[str] = []
    no_comments = _COMMENT_PATTERN.sub(" ", sql).strip()
    if not no_comments:
        return SafetyCheckResult(ok=False, violations=["EMPTY_SQL"])

    # 1. 禁止多语句注入（忽略末尾单个分号）
    body = no_comments.rstrip(";").strip()
    if ";" in _strip_string_literals(body):
        violations.append("MULTI_STATEMENT_FORBIDDEN")

    # 2. 必须以 SELECT 或 WITH 开头
    if not re.match(r"^(SELECT|WITH)\b", body, re.IGNORECASE):
        violations.append("NON_READONLY_START")

    # 3. 拦截 DDL/DML 危险关键词（剔除字符串字面量后检查）
    stripped = _strip_string_literals(body)
    bad_kw = _FORBIDDEN_KEYWORDS.findall(stripped)
    if bad_kw:
        uniq = sorted({kw.upper() for kw in bad_kw})
        violations.append(f"FORBIDDEN_KEYWORDS:{','.join(uniq)}")

    # 4. 表白名单校验
    tables = extract_referenced_tables(stripped)
    if allowed_tables is not None:
        allowed_set = {t.lower().split(".")[-1] for t in allowed_tables}
        unauthorized = sorted(t for t in tables if t not in allowed_set)
        if unauthorized:
            violations.append(f"UNAUTHORIZED_TABLES:{','.join(unauthorized)}")

    # 5. 禁止访问的 PII 敏感列校验（支持 phone、dim_listener.phone 等写法）
    if forbidden_columns:
        for col in forbidden_columns:
            col_short = col.split(".")[-1]
            if re.search(rf"\b{re.escape(col_short)}\b", stripped, re.IGNORECASE):
                violations.append(f"FORBIDDEN_COLUMN:{col_short}")

    # 6. 行级权限条件校验（忽略表别名前缀和空白差异，例如 copyright_id = 'CP_01'）
    if row_filter:
        norm_sql = re.sub(r"\s+", "", body).lower()
        norm_filter = re.sub(r"\s+", "", row_filter).lower()
        # 兼容带表别名写法，如 a.copyright_id='cp_01' 或 f.listener_id='user_10001'
        filter_tail = norm_filter.split(".")[-1]
        if norm_filter not in norm_sql and filter_tail not in norm_sql:
            violations.append(f"MISSING_ROW_FILTER:{row_filter}")

    return SafetyCheckResult(
        ok=len(violations) == 0,
        violations=violations,
        referenced_tables=tables,
    )
