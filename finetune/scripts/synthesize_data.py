"""基于元配置、同义词词典与种子样本的 3.2 Text2SQL 批量数据合成脚手架。

支持：
- --dry-run：不调用外部 API，仅验证元数据/提示词加载并打印合成计划
- 真实模式：调用 OpenAI 兼容接口（如 DeepSeek），并用 Mock DW 执行校验 + 静态安全护栏自动过滤
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

import yaml

try:
    from dotenv import load_dotenv
    _env = Path(__file__).resolve().parents[2] / ".env"
    if _env.exists():
        load_dotenv(_env, override=False)
except Exception:
    pass

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "services" / "data-agent"))
sys.path.insert(0, str(ROOT / "finetune" / "scripts"))

from app.protocol import RejectResponse, SQLResponse, parse_text2sql_output, validate_sql_safety  # noqa: E402
from mock_dw_sqlite import create_mock_dw, execute_sql_on_mock  # noqa: E402


def build_schema_summary(meta: dict[str, Any], allowed_tables: list[str] | None = None) -> str:
    allowed = {t.lower() for t in allowed_tables} if allowed_tables else None
    lines: list[str] = []
    for tbl in meta.get("tables", []):
        if allowed and tbl["name"].lower() not in allowed:
            continue
        cols = [f"{c['name']}({c.get('type', '')}): {c.get('description', '')}" for c in tbl.get("columns", [])]
        lines.append(f"- {tbl['name']} [{tbl['role']}] {tbl['description']}\n  字段: " + "; ".join(cols))
    return "\n".join(lines)


def build_metric_summary(meta: dict[str, Any]) -> str:
    return "\n".join(
        f"- {m['id']} ({m['name']}): {m['formula']} | {m['description']}"
        for m in meta.get("metrics", [])
    )


def build_value_summary(syn: dict[str, Any]) -> str:
    return "\n".join(
        f"- 「{k}」→ {v['table']}.{v['column']} = {v['value']}"
        for k, v in list(syn.get("colloquial_mappings", {}).items())[:30]
    )


def render_system_prompt(template: str, **values: str) -> str:
    """安全渲染提示词模板（避免正文中的 JSON 花括号触发 str.format KeyError）。"""
    out = template
    for key, val in values.items():
        out = out.replace("{" + key + "}", val)
    return out


def synthesize_with_api(
    meta: dict[str, Any],
    syn: dict[str, Any],
    system_tpl: str,
    count: int,
    base_url: str,
    api_key: str,
    model: str,
    output_path: Path,
) -> int:
    import httpx

    conn = create_mock_dw(":memory:")
    schema_txt = build_schema_summary(meta)
    metric_txt = build_metric_summary(meta)
    value_txt = build_value_summary(syn)

    syn_prompt = (
        f"请为听书星型数仓生成 {min(count, 10)} 条高质量 Text2SQL 微调样本（JSONL 数组），"
        "覆盖 3.2.1(语义映射/缺项澄清/多轮继承)、3.2.2(多表JOIN/去重/NULLIF/窗口TopN)、"
        "3.2.3(Doris与PostgreSQL双方言/行级权限/写操作与PII拒答)。\n"
        "每条对象字段：category, dialect, role, allowed_tables, forbidden_columns, row_filter, "
        "user_question, assistant_json。\n\n"
        f"数仓结构：\n{schema_txt}\n\n指标口径：\n{metric_txt}\n\n口语映射：\n{value_txt}"
    )

    body: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": syn_prompt}],
        "temperature": 0.4,
        "response_format": {"type": "json_object"},
    }
    resp = httpx.post(
        f"{base_url.rstrip('/')}/chat/completions",
        headers={"Authorization": f"Bearer {api_key}"},
        json=body,
        timeout=90.0,
    )
    if resp.status_code in (400, 422):
        body.pop("response_format", None)
        resp = httpx.post(
            f"{base_url.rstrip('/')}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json=body,
            timeout=90.0,
        )
    resp.raise_for_status()
    raw_content = resp.json()["choices"][0]["message"]["content"]
    payload = json.loads(raw_content)
    candidates = payload.get("samples", payload if isinstance(payload, list) else [])

    accepted: list[dict[str, Any]] = []
    for idx, cand in enumerate(candidates, start=1):
        try:
            ans = parse_text2sql_output(cand["assistant_json"])
        except Exception:
            continue
        if isinstance(ans, SQLResponse):
            safety = validate_sql_safety(
                ans.sql,
                allowed_tables=cand.get("allowed_tables"),
                forbidden_columns=cand.get("forbidden_columns"),
                row_filter=cand.get("row_filter"),
            )
            if not safety.ok:
                continue
            try:
                execute_sql_on_mock(conn, ans.sql, dialect=ans.dialect)
            except Exception:
                continue
        elif isinstance(ans, RejectResponse) and not ans.risk_type:
            continue

        sys_msg = render_system_prompt(
            system_tpl,
            dialect=cand.get("dialect", "doris"),
            role=cand.get("role", "admin"),
            allowed_tables=", ".join(cand.get("allowed_tables") or []),
            forbidden_columns=", ".join(cand.get("forbidden_columns") or []) or "无",
            row_filter=cand.get("row_filter") or "NONE",
            schema_context=build_schema_summary(meta, cand.get("allowed_tables")),
            metric_context=metric_txt,
            value_context=value_txt,
        )
        accepted.append({
            "id": f"syn_{idx:04d}",
            "category": cand.get("category", "synthesized"),
            "meta": {
                "dialect": cand.get("dialect", "doris"),
                "role": cand.get("role", "admin"),
                "allowed_tables": cand.get("allowed_tables"),
                "forbidden_columns": cand.get("forbidden_columns"),
                "row_filter": cand.get("row_filter"),
            },
            "messages": [
                {"role": "system", "content": sys_msg},
                {"role": "user", "content": cand["user_question"]},
                {"role": "assistant", "content": json.dumps(ans.model_dump(), ensure_ascii=False)},
            ],
        })

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as f:
        for row in accepted:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return len(accepted)


def main() -> int:
    parser = argparse.ArgumentParser(description="听书 Text2SQL 微调数据合成工具")
    parser.add_argument("--count", type=int, default=20, help="目标合成数量")
    parser.add_argument("--dry-run", action="store_true", help="仅检查配置与模板组装，不请求 API")
    parser.add_argument(
        "--base-url",
        default=os.getenv("OPENAI_BASE_URL") or os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
    )
    parser.add_argument(
        "--api-key",
        default=os.getenv("OPENAI_API_KEY") or os.getenv("DEEPSEEK_API_KEY", ""),
    )
    parser.add_argument(
        "--model",
        default=os.getenv("OPENAI_MODEL") or os.getenv("DEEPSEEK_MODEL", "deepseek-chat"),
    )
    parser.add_argument("--output", default=str(ROOT / "finetune" / "data" / "generated" / "sft_expanded.jsonl"))
    args = parser.parse_args()

    meta = yaml.safe_load((ROOT / "configs" / "meta_config.yaml").read_text(encoding="utf-8"))
    syn = yaml.safe_load((ROOT / "finetune" / "data" / "synonyms_and_metrics.yaml").read_text(encoding="utf-8"))
    tpl = (ROOT / "finetune" / "prompts" / "text2sql_system.md").read_text(encoding="utf-8")

    if args.dry_run:
        rendered = render_system_prompt(
            tpl,
            dialect="doris",
            role="commercial_growth",
            allowed_tables="dim_date, dim_album, fact_play_session, fact_subscription_order",
            forbidden_columns="phone",
            row_filter="NONE",
            schema_context=build_schema_summary(meta, ["dim_date", "dim_album", "fact_play_session"]),
            metric_context=build_metric_summary(meta),
            value_context=build_value_summary(syn),
        )
        print(f"[DRY-RUN] 加载表 {len(meta['tables'])} 张，指标 {len(meta['metrics'])} 个，同义词 {len(syn['colloquial_mappings'])} 条")
        print(f"[DRY-RUN] 渲染后系统提示词长度: {len(rendered)} 字符")
        print(f"[DRY-RUN] 计划合成目标数: {args.count}，输出路径: {args.output}")
        return 0

    if not args.api_key:
        print("错误：非 dry-run 模式请设置 DEEPSEEK_API_KEY 或通过 --api-key 传入。", file=sys.stderr)
        return 1

    saved = synthesize_with_api(
        meta=meta,
        syn=syn,
        system_tpl=tpl,
        count=args.count,
        base_url=args.base_url,
        api_key=args.api_key,
        model=args.model,
        output_path=Path(args.output),
    )
    print(f"合成完成，通过安全护栏与 Mock DW 执行校验的样本数：{saved} -> {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
