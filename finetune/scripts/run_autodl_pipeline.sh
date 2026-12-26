#!/usr/bin/env bash
set -euo pipefail

# ============================================================
# 声阅智脑 · AutoDL RTX 4090D (24GB) 一键微调与消融评测流水线
# 用法：
#   bash finetune/scripts/run_autodl_pipeline.sh setup
#   bash finetune/scripts/run_autodl_pipeline.sh download
#   bash finetune/scripts/run_autodl_pipeline.sh sft
#   bash finetune/scripts/run_autodl_pipeline.sh dpo
#   bash finetune/scripts/run_autodl_pipeline.sh eval_base | eval_sft | eval_dpo
#   bash finetune/scripts/run_autodl_pipeline.sh serve
#   bash finetune/scripts/run_autodl_pipeline.sh all
# ============================================================

STEP="${1:-all}"
export HF_HOME=/root/autodl-tmp/hf_cache
export MODELSCOPE_CACHE=/root/autodl-tmp/ms_cache
export PIP_CACHE_DIR=/root/autodl-tmp/pip_cache
MODEL_DIR=/root/autodl-tmp/models/Qwen2.5-7B-Instruct
OUT_DIR=/root/autodl-tmp/outputs
mkdir -p "$HF_HOME" "$MODELSCOPE_CACHE" "$PIP_CACHE_DIR" "$MODEL_DIR" "$OUT_DIR"

if [ -f /etc/network_turbo ]; then
  # shellcheck disable=SC1091
  source /etc/network_turbo || true
fi

run_setup() {
  echo ">>> [1/5] 安装训练与评测依赖..."
  pip install -q -U modelscope "llamafactory[torch,metrics]" vllm pydantic pyyaml httpx
  python -c "import torch; print('CUDA:', torch.cuda.is_available(), torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'NONE')"
  python finetune/scripts/validate_dataset.py
}

run_download() {
  echo ">>> [2/5] 从 ModelScope 高速下载 Qwen2.5-7B-Instruct 到数据盘..."
  python - <<'PY'
from modelscope import snapshot_download
snapshot_download("Qwen/Qwen2.5-7B-Instruct", local_dir="/root/autodl-tmp/models/Qwen2.5-7B-Instruct")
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

eval_with_vllm() {
  local tag="$1"
  local lora_arg="${2:-}"
  local model_name="$3"
  local log_file="$OUT_DIR/vllm_${tag}.log"
  local out_file="$OUT_DIR/eval_${tag}.txt"

  echo ">>> 启动临时 vLLM 评测 [$tag]..."
  if [ -n "$lora_arg" ]; then
    python -m vllm.entrypoints.openai.api_server \
      --model "$MODEL_DIR" \
      --enable-lora \
      --lora-modules "$model_name=$lora_arg" \
      --max-model-len 4096 \
      --gpu-memory-utilization 0.88 \
      --port 8008 > "$log_file" 2>&1 &
  else
    python -m vllm.entrypoints.openai.api_server \
      --model "$MODEL_DIR" \
      --served-model-name "$model_name" \
      --max-model-len 4096 \
      --gpu-memory-utilization 0.88 \
      --port 8008 > "$log_file" 2>&1 &
  fi
  local pid=$!
  trap "kill $pid 2>/dev/null || true; wait $pid 2>/dev/null || true" RETURN

  for i in $(seq 1 90); do
    if curl -fsS http://127.0.0.1:8008/v1/models >/dev/null 2>&1; then
      break
    fi
    sleep 2
  done

  python finetune/scripts/evaluate_text2sql.py \
    --mode api --base-url http://127.0.0.1:8008/v1 --model "$model_name" | tee "$out_file"
}

case "$STEP" in
  setup) run_setup ;;
  download) run_download ;;
  sft) run_sft ;;
  dpo) run_dpo ;;
  eval_base) eval_with_vllm "base" "" "qwen25-7b-base" ;;
  eval_sft) eval_with_vllm "sft" "$OUT_DIR/qwen25_7b_sft_lora" "audiobook-sql-sft" ;;
  eval_dpo) eval_with_vllm "dpo" "$OUT_DIR/qwen25_7b_dpo_lora" "audiobook-sql" ;;
  serve)
    echo ">>> 常驻启动 audiobook-sql (DPO) vLLM 服务 :8008"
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
    eval_with_vllm "base" "" "qwen25-7b-base"
    run_sft
    eval_with_vllm "sft" "$OUT_DIR/qwen25_7b_sft_lora" "audiobook-sql-sft"
    run_dpo
    eval_with_vllm "dpo" "$OUT_DIR/qwen25_7b_dpo_lora" "audiobook-sql"
    echo ">>> 全部完成！评测报告已保存在 $OUT_DIR/eval_*.txt"
    ;;
  *)
    echo "未知步骤: $STEP"
    exit 1
    ;;
esac
