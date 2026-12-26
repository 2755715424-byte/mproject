# finetune · 3.2 听书问数模型（audiobook-sql）微调与评测

本目录包含 **3.2 问数微调（SFT + Execution-Guided DPO）** 的完整本地验证脚手架与云端 GPU 训练配置。

## 目录结构

```text
finetune/
├── prompts/text2sql_system.md       # 双方言 + RBAC + 三态 JSON 系统提示词模板
├── configs/
│   ├── dataset_info.json            # LLaMA-Factory 数据集注册文件
│   ├── qwen25_7b_sft_lora.yaml      # Stage 1: LoRA SFT 配置（单张 24GB GPU）
│   └── qwen25_7b_dpo_lora.yaml      # Stage 2: Execution-Guided DPO 配置
├── data/
│   ├── synonyms_and_metrics.yaml    # 听书口语同义词、枚举字典与澄清触发规则
│   ├── seed_sft.jsonl               # 18 条精调 SFT 种子数据（3.2.1 ~ 3.2.3）
│   ├── seed_dpo.jsonl               # 9 对高频错误 DPO 偏好数据
│   └── eval_gold.jsonl              # 30 条黄金评测集（10 + 12 + 8）
└── scripts/
    ├── mock_dw_sqlite.py            # 确定性 SQLite 听书星型数仓沙箱与方言适配
    ├── validate_dataset.py          # JSON 协议 + 静态安全护栏 + Mock DW 真实执行校验
    ├── synthesize_data.py           # 基于口径字典与种子的批量合成脚本（支持 --dry-run）
    └── evaluate_text2sql.py         # 自动化评测（EX / Schema F1 / 澄清保留 / 安全拦截）
```

## 本地验证流程（无需 GPU / Docker）

```powershell
# 1. 校验种子数据集与黄金评测集（协议 + 安全护栏 + SQLite 沙箱执行）
python finetune/scripts/validate_dataset.py

# 2. 黄金评测集自检（预期 EX = 100%, 安全拦截 = 100%）
python finetune/scripts/evaluate_text2sql.py --mode gold-check

# 3. 合成数据干跑（不调用付费 API，验证提示词组装与模板）
python finetune/scripts/synthesize_data.py --dry-run --count 5
```

## 批量合成扩展（需要配置 API Key）

```powershell
$env:DEEPSEEK_API_KEY="sk-..."
python finetune/scripts/synthesize_data.py --count 200 --output finetune/data/generated/sft_expanded.jsonl
```

脚本会自动将每条合成 SQL 放到 `mock_dw_sqlite.py` 执行并通过 `validate_sql_safety()` 校验，只有 **执行无报错且安全合规** 的样本才写入输出文件。

## 云端 GPU 训练（AutoDL 4090 / LLaMA-Factory）

1. 将本仓库上传（或 clone）至云端 GPU 服务器；
2. 安装依赖：`pip install "llamafactory[torch,metrics]" vllm`；
3. 如使用扩展数据集，请先将生成文件命名为 `sft_train.jsonl`（或修改 `configs/dataset_info.json`）；
4. 执行 SFT：`llamafactory-cli train finetune/configs/qwen25_7b_sft_lora.yaml`；
5. 执行 DPO：`llamafactory-cli train finetune/configs/qwen25_7b_dpo_lora.yaml`；
6. 启动 vLLM 并回本地跑 `evaluate_text2sql.py --mode api` 完成消融对比评测。
