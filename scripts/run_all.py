"""一键启动「声阅智脑」全部 5 个本地微服务（Ctrl+C 统一优雅退出）。"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SERVICES = [
    ("audiobook-service", "services/audiobook-service", "audiobook_svc.main:app", 8001),
    ("kb-service", "services/kb-service", "kb_svc.main:app", 8003),
    ("data-agent", "services/data-agent", "data_agent_svc.main:app", 8004),
    ("ai-service", "services/ai-service", "ai_svc.main:app", 8002),
    ("customer-service", "services/customer-service", "cs_svc.main:app", 8000),
]


def main() -> int:
    procs: list[tuple[str, subprocess.Popen]] = []
    base_env = os.environ.copy()
    env_file = ROOT / ".env"
    if env_file.exists():
        from dotenv import dotenv_values
        for k, v in dotenv_values(env_file).items():
            if v is not None and k not in base_env:
                base_env[k] = v
    active_llm = (
        f"{base_env.get('OPENAI_MODEL')} @ {base_env.get('OPENAI_BASE_URL')}"
        if base_env.get("OPENAI_API_KEY") and base_env.get("OPENAI_BASE_URL")
        else ("DeepSeek API" if base_env.get("DEEPSEEK_API_KEY") else "本地确定性引擎（未配置 LLM API）")
    )
    print(f"[LLM] 当前默认模型配置: {active_llm}")
    base_env["PYTHONPATH"] = os.pathsep.join([
        str(ROOT / "services"),
        str(ROOT / "services" / "audiobook-service"),
        str(ROOT / "services" / "kb-service"),
        str(ROOT / "services" / "data-agent"),
        str(ROOT / "services" / "ai-service"),
        str(ROOT / "services" / "customer-service"),
        str(ROOT / "finetune" / "scripts"),
    ])

    try:
        for name, rel_dir, app_path, port in SERVICES:
            cmd = [
                sys.executable, "-m", "uvicorn", app_path,
                "--host", "127.0.0.1", "--port", str(port),
            ]
            p = subprocess.Popen(cmd, cwd=str(ROOT / rel_dir), env=base_env)
            procs.append((name, p))
            print(f"[STARTED] {name:20s} -> http://127.0.0.1:{port} (pid={p.pid})")
            time.sleep(0.35)

        print("\n============================================================")
        print("  声阅智脑 5 服务已全部启动！请浏览器打开：")
        print("  👉 统一工作台 : http://127.0.0.1:8000")
        print("  演示账号：user1/user123 | staff1/staff123 | admin/admin123")
        print("  按 Ctrl+C 停止所有服务。")
        print("============================================================\n")

        while True:
            for name, p in procs:
                if p.poll() is not None:
                    print(f"[EXITED] {name} 已退出，返回码 {p.returncode}")
                    return p.returncode or 1
            time.sleep(1.0)
    except KeyboardInterrupt:
        print("\n正在关闭所有微服务...")
    finally:
        for name, p in procs:
            if p.poll() is None:
                p.terminate()
        for name, p in procs:
            try:
                p.wait(timeout=5)
            except Exception:
                p.kill()
        print("全部微服务已停止。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
