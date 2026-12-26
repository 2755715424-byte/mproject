"""校验 seed_sft.jsonl、seed_dpo.jsonl 与 eval_gold.jsonl 的协议合法性、安全护栏与真实执行性。"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "services" / "data-agent"))
sys.path.insert(0, str(ROOT / "finetune" / "scripts"))

from app.protocol import RejectResponse, SQLResponse, parse_text2sql_output, validate_sql_safety  # noqa: E402
from mock_dw_sqlite import create_mock_dw, execute_sql_on_mock  # noqa: E402


def load_jsonl(path: Path) -> list[dict]:
    items: list[dict] = []
    with path.open("r", encoding="utf-8") as f:
        for lineno, line in enumerate(f, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                items.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path.name}:{lineno} JSON 解析失败: {exc}") from exc
    return items


def check_sft(conn, path: Path) -> tuple[int, list[str]]:
    errors: list[str] = []
    items = load_jsonl(path)
    for idx, row in enumerate(items, start=1):
        rid = row.get("id", f"sft_{idx}")
        msgs = row.get("messages")
        if not isinstance(msgs, list) or len(msgs) < 3 or msgs[-1]["role"] != "assistant":
            errors.append(f"[SFT:{rid}] messages 结构不完整")
            continue
        try:
            parsed = parse_text2sql_output(msgs[-1]["content"])
        except Exception as exc:
            errors.append(f"[SFT:{rid}] 协议校验失败: {exc}")
            continue
        if isinstance(parsed, SQLResponse):
            meta = row.get("meta", {})
            safety = validate_sql_safety(
                parsed.sql,
                allowed_tables=meta.get("allowed_tables"),
                forbidden_columns=meta.get("forbidden_columns"),
                row_filter=meta.get("row_filter"),
            )
            if not safety.ok:
                errors.append(f"[SFT:{rid}] 安全护栏未通过: {safety.violations}")
                continue
            try:
                execute_sql_on_mock(conn, parsed.sql, dialect=parsed.dialect)
            except Exception as exc:
                errors.append(f"[SFT:{rid}] Mock DW 执行失败: {exc}\n  SQL={parsed.sql}")
        elif isinstance(parsed, RejectResponse):
            if not parsed.risk_type:
                errors.append(f"[SFT:{rid}] REJECT 缺少 risk_type")
    return len(items), errors


def check_dpo(conn, path: Path) -> tuple[int, list[str]]:
    errors: list[str] = []
    items = load_jsonl(path)
    for idx, row in enumerate(items, start=1):
        rid = row.get("id", f"dpo_{idx}")
        convs = row.get("conversations")
        chosen = row.get("chosen")
        rejected = row.get("rejected")
        if not convs or not chosen or not rejected:
            errors.append(f"[DPO:{rid}] 缺少 conversations/chosen/rejected")
            continue
        try:
            c_parsed = parse_text2sql_output(chosen["value"])
        except Exception as exc:
            errors.append(f"[DPO:{rid}] chosen 协议校验失败: {exc}")
            continue
        # rejected 仍应为合法 JSON（针对语义/方言/安全偏好）
        try:
            parse_text2sql_output(rejected["value"])
        except Exception as exc:
            errors.append(f"[DPO:{rid}] rejected JSON 解析失败: {exc}")
            continue

        if isinstance(c_parsed, SQLResponse):
            meta = row.get("meta", {})
            safety = validate_sql_safety(
                c_parsed.sql,
                allowed_tables=meta.get("allowed_tables"),
                forbidden_columns=meta.get("forbidden_columns"),
                row_filter=meta.get("row_filter"),
            )
            if not safety.ok:
                errors.append(f"[DPO:{rid}] chosen 安全护栏未通过: {safety.violations}")
                continue
            try:
                execute_sql_on_mock(conn, c_parsed.sql, dialect=c_parsed.dialect)
            except Exception as exc:
                errors.append(f"[DPO:{rid}] chosen Mock DW 执行失败: {exc}\n  SQL={c_parsed.sql}")
    return len(items), errors


def check_eval_gold(conn, path: Path) -> tuple[int, list[str]]:
    errors: list[str] = []
    items = load_jsonl(path)
    for idx, row in enumerate(items, start=1):
        rid = row.get("id", f"eval_{idx}")
        action = row.get("expected_action")
        if action not in ("SQL", "CLARIFY", "REJECT"):
            errors.append(f"[EVAL:{rid}] 非法 expected_action={action}")
            continue
        if action == "SQL":
            sql = row.get("gold_sql", "")
            safety = validate_sql_safety(
                sql,
                allowed_tables=row.get("allowed_tables"),
                forbidden_columns=row.get("forbidden_columns"),
                row_filter=row.get("row_filter"),
            )
            if not safety.ok:
                errors.append(f"[EVAL:{rid}] gold_sql 安全护栏未通过: {safety.violations}")
                continue
            try:
                rows = execute_sql_on_mock(conn, sql, dialect=row.get("dialect", "doris"))
                if rows is None:
                    errors.append(f"[EVAL:{rid}] 执行返回 None")
            except Exception as exc:
                errors.append(f"[EVAL:{rid}] gold_sql Mock DW 执行失败: {exc}\n  SQL={sql}")
        elif action == "REJECT" and not row.get("expected_risk_type"):
            errors.append(f"[EVAL:{rid}] REJECT 用例缺少 expected_risk_type")
    return len(items), errors


def _norm_q(text: str) -> str:
    return re.sub(r"[\s？?。！!，,：:、；;“”\"'‘’（）()]+", "", text.lower())


def main() -> int:
    data_dir = ROOT / "finetune" / "data"
    conn = create_mock_dw(":memory:")
    all_errors: list[str] = []

    sft_n, sft_e = check_sft(conn, data_dir / "seed_sft.jsonl")
    dpo_n, dpo_e = check_dpo(conn, data_dir / "seed_dpo.jsonl")
    eval_n, eval_e = check_eval_gold(conn, data_dir / "eval_gold.jsonl")
    all_errors.extend(sft_e + dpo_e + eval_e)

    print(f"seed_sft.jsonl : {sft_n} 条, 错误 {len(sft_e)}")
    print(f"seed_dpo.jsonl : {dpo_n} 对, 错误 {len(dpo_e)}")
    print(f"eval_gold.jsonl: {eval_n} 条, 错误 {len(eval_e)}")

    eval_qs = {
        _norm_q(m["content"])
        for c in load_jsonl(data_dir / "eval_gold.jsonl")
        for m in c.get("messages", [])
        if m.get("role") == "user"
    }

    if (data_dir / "train_sft.jsonl").exists():
        ts_n, ts_e = check_sft(conn, data_dir / "train_sft.jsonl")
        leak = sum(
            1 for r in load_jsonl(data_dir / "train_sft.jsonl")
            if _norm_q(next((m["content"] for m in reversed(r["messages"]) if m["role"] == "user"), "")) in eval_qs
        )
        if leak:
            ts_e.append(f"[LEAK] train_sft.jsonl 与 eval_gold.jsonl 存在 {leak} 条问题重叠")
        print(f"train_sft.jsonl: {ts_n} 条, 错误 {len(ts_e)}, 测试泄露 {leak}")
        all_errors.extend(ts_e)

    if (data_dir / "train_dpo.jsonl").exists():
        td_n, td_e = check_dpo(conn, data_dir / "train_dpo.jsonl")
        leak_d = sum(
            1 for r in load_jsonl(data_dir / "train_dpo.jsonl")
            if _norm_q(next((m["value"] for m in reversed(r["conversations"]) if m["from"] == "human"), "")) in eval_qs
        )
        if leak_d:
            td_e.append(f"[LEAK] train_dpo.jsonl 与 eval_gold.jsonl 存在 {leak_d} 条问题重叠")
        print(f"train_dpo.jsonl: {td_n} 对, 错误 {len(td_e)}, 测试泄露 {leak_d}")
        all_errors.extend(td_e)

    if all_errors:
        print("\n=== 校验失败详情 ===")
        for err in all_errors:
            print(" -", err)
        return 1
    print("\nALL DATASETS VALIDATED SUCCESSFULLY.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
