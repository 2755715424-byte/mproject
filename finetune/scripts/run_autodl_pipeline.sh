#!/usr/bin/env bash
set -euo pipefail

# ============================================================
# 声阅智脑 · AutoDL RTX 4090D (24GB) 一键微调与消融评测流水线
# - 使用清华 PyPI 镜像 + 保留 AutoDL 预装 CUDA PyTorch（不覆盖 torch）
# - 使用 hf-mirror.com 高速下载 Qwen2.5-7B-Instruct 到数据盘
# - 使用 local-hf 直接评测 Base / SFT / DPO（无需额外折腾 vLLM 编译）
# 用法：
#   bash finetune/scripts/run_autodl_pipeline.sh setup|download|eval_base|sft|eval_sft|dpo|eval_dpo|serve|all
# ============================================================

STEP="${1:-all}"
export HF_HOME=/root/autodl-tmp/hf_cache
export HF_ENDPOINT=https://hf-mirror.com
export PIP_CACHE_DIR=/root/autodl-tmp/pip_cache
export PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
MODEL_DIR=/root/autodl-tmp/models/Qwen2.5-7B-Instruct
OUT_DIR=/root/autodl-tmp/outputs
mkdir -p "$HF_HOME" "$PIP_CACHE_DIR" "$MODEL_DIR" "$OUT_DIR"

run_setup() {
  echo ">>> [1/5] 安装训练与评测依赖（保留预装 PyTorch）..."
  pip install -q -U -i "$PIP_INDEX_URL" \
    huggingface_hub llamafactory peft accelerate datasets trl pydantic pyyaml httpx
  python -c "import torch; print('PyTorch:', torch.__version__, 'CUDA:', torch.cuda.is_available(), torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'NONE')"
  python finetune/scripts/validate_dataset.py
}

run_download() {
  echo ">>> [2/5] 通过 hf-mirror.com 下载 Qwen2.5-7B-Instruct 到数据盘..."
  python - <<'PY'
import os
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
from huggingface_hub import snapshot_download
snapshot_download(
    repo_id="Qwen/Qwen2.5-7B-Instruct",
    local_dir="/root/autodl-tmp/models/Qwen2.5-7B-Instruct",
    ignore_patterns=["*.msgpack", "*.h5", "*.ot"],
)
print("Model downloaded OK")
PY
}

run_sft() {
  echo ">>> [3/5] 启动 Stage 1: LoRA SFT..."
  llamafactory-cli train finetune/configs/qwen25_7b_sft_lora.yaml
}

run_dpo() {
  echo ">>> [4/5] 启动 Stage 2: Execution-Guided LoRA DPO..."
  llamafactory-cli train finetune/configs/qwen25_7b_dpo_lora.yaml
}

eval_local_hf() {
  local tag="$1"
  local lora_path="${2:-}"
  local model_name="$3"
  local out_file="$OUT_DIR/eval_${tag}.txt"

  echo ">>> 运行 local-hf 评测 [$tag]..."
  if [ -n "$lora_path" ]; then
    python finetune/scripts/evaluate_text2sql.py \
      --mode local-hf \
      --model "$model_name" \
      --model-path "$MODEL_DIR" \
      --lora-path "$lora_path" | tee "$out_file"
  else
    python finetune/scripts/evaluate_text2sql.py \
      --mode local-hf \
      --model "$model_name" \
      --model-path "$MODEL_DIR" | tee "$out_file"
  fi
}

case "$STEP" in
  setup) run_setup ;;
  download) run_download ;;
  sft) run_sft ;;
  dpo) run_dpo ;;
  eval_base) eval_local_hf "base" "" "qwen25-7b-base" ;;
  eval_sft) eval_local_hf "sft" "$OUT_DIR/qwen25_7b_sft_lora" "audiobook-sql-sft" ;;
  eval_dpo) eval_local_hf "dpo" "$OUT_DIR/qwen25_7b_dpo_lora" "audiobook-sql" ;;
  serve)
    echo ">>> 安装并启动 vLLM 服务 :8008（可选）"
    pip install -q -i "$PIP_INDEX_URL" vllm
    python -m vllm.entrypoints.openai.api_server \
      --model "$MODEL_DIR" \
      --enable-lora \
      --lora-modules "audiobook-sql=$OUT_DIR/qwen25_7b_dpo_lora" \
      --max-model-len 4096 \
      --gpu-memory-utilization 0.88 \
      --port 8008
    ;;
  all)
    run_setup
    run_download
    eval_local_hf "base" "" "qwen25-7b-base"
    run_sft
    eval_local_hf "sft" "$OUT_DIR/qwen25_7b_sft_lora" "audiobook-sql-sft"
    run_dpo
    eval_local_hf "dpo" "$OUT_DIR/qwen25_7b_dpo_lora" "audiobook-sql"
    echo ">>> 全部完成！评测报告已保存在 $OUT_DIR/eval_*.txt"
    ;;
  *)
    echo "未知步骤: $STEP"
    exit 1
    ;;
esac
