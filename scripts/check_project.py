"""一键工程健康检查脚本：校验目录、YAML/JSON 配置、服务协议、安全护栏、微调数据集与黄金评测自检。"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]

REQUIRED_PATHS = [
    ".gitignore",
    ".env.example",
    "docker-compose.yml",
    "README.md",
    "docs/01_architecture.md",
    "docs/02_audiobook_schema.md",
    "docs/03_text2sql_finetune_plan.md",
    "configs/app_config.example.yaml",
    "configs/meta_config.yaml",
    "infra/postgres/init_databases.sql",
    "infra/postgres/01_audiobook_oltp.sql",
    "infra/postgres/02_audiobook_dw_pg.sql",
    "infra/doris/01_audiobook_dw_doris.sql",
    "infra/doris/02_rbac_roles.sql",
    "services/ai-service/app/catalog.py",
    "services/kb-service/app/schema.py",
    "services/data-agent/app/protocol.py",
    "finetune/prompts/text2sql_system.md",
    "finetune/configs/dataset_info.json",
    "finetune/configs/qwen25_7b_sft_lora.yaml",
    "finetune/configs/qwen25_7b_dpo_lora.yaml",
    "finetune/data/synonyms_and_metrics.yaml",
    "finetune/data/seed_sft.jsonl",
    "finetune/data/seed_dpo.jsonl",
    "finetune/data/eval_gold.jsonl",
]


def check_files() -> None:
    missing = [p for p in REQUIRED_PATHS if not (ROOT / p).exists()]
    if missing:
        raise SystemExit(f"缺失必要文件: {missing}")
    print(f"[OK] 核心文件检查通过 ({len(REQUIRED_PATHS)} 项)")


def check_yaml_and_json() -> None:
    yaml_files = [
        "docker-compose.yml",
        "configs/app_config.example.yaml",
        "configs/meta_config.yaml",
        "finetune/configs/qwen25_7b_sft_lora.yaml",
        "finetune/configs/qwen25_7b_dpo_lora.yaml",
        "finetune/data/synonyms_and_metrics.yaml",
    ]
    for yf in yaml_files:
        yaml.safe_load((ROOT / yf).read_text(encoding="utf-8"))
    json.loads((ROOT / "finetune/configs/dataset_info.json").read_text(encoding="utf-8"))
    print(f"[OK] YAML/JSON 语法校验通过 ({len(yaml_files) + 1} 项)")


def check_services_and_guard() -> None:
    sys.path.insert(0, str(ROOT / "services/ai-service"))
    from app.catalog import ACTION_CATALOG, SKILL_CATALOG  # type: ignore

    assert len(SKILL_CATALOG) == 6
    assert len(ACTION_CATALOG) == 4
    sys.path.pop(0)
    for mod in list(sys.modules):
        if mod == "app" or mod.startswith("app."):
            del sys.modules[mod]

    sys.path.insert(0, str(ROOT / "services/kb-service"))
    from app.schema import AudioTextChunk  # type: ignore

    chunk = AudioTextChunk(
        chunk_id="CHK_01",
        doc_type="audio_asr",
        album_id="ALBUM_001",
        book_title="明朝那些事儿",
        chapter_no=3,
        start_ms=452000,
        end_ms=581000,
        content="测试片段",
    )
    assert "07:32-09:41" in chunk.build_source_label(1)
    sys.path.pop(0)
    for mod in list(sys.modules):
        if mod == "app" or mod.startswith("app."):
            del sys.modules[mod]

    sys.path.insert(0, str(ROOT / "services/data-agent"))
    from app.protocol import validate_sql_safety  # type: ignore

    assert validate_sql_safety("SELECT * FROM dim_album", allowed_tables=["dim_album"]).ok
    assert not validate_sql_safety("DROP TABLE dim_album").ok
    assert not validate_sql_safety("SELECT phone FROM dim_listener", forbidden_columns=["phone"]).ok
    assert not validate_sql_safety(
        "SELECT * FROM dim_album",
        allowed_tables=["dim_album"],
        row_filter="copyright_id = 'CP_01'",
    ).ok
    assert validate_sql_safety(
        "SELECT a.album_id FROM dim_album a WHERE a.copyright_id = 'CP_01'",
        allowed_tables=["dim_album"],
        row_filter="copyright_id = 'CP_01'",
    ).ok
    print("[OK] 三大服务契约 (catalog / AudioTextChunk / SQL安全护栏) 单元测试通过")


def run_sub(script_rel: str, *extra_args: str) -> None:
    cmd = [sys.executable, str(ROOT / script_rel), *extra_args]
    res = subprocess.run(cmd, cwd=str(ROOT), check=False)
    if res.returncode != 0:
        raise SystemExit(f"子脚本执行失败: {' '.join(cmd)}")


def main() -> int:
    check_files()
    check_yaml_and_json()
    check_services_and_guard()
    print("\n--- 运行微调数据集校验 ---")
    run_sub("finetune/scripts/validate_dataset.py")
    print("\n--- 运行黄金评测集自检 ---")
    run_sub("finetune/scripts/evaluate_text2sql.py", "--mode", "gold-check")
    print("\n--- 运行数据合成 Dry-Run ---")
    run_sub("finetune/scripts/synthesize_data.py", "--dry-run", "--count", "5")
    print("\n✅ ALL PROJECT CHECKS PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
