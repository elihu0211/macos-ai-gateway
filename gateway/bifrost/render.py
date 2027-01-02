"""產生 Bifrost（Go）閘道組態（config.json）與 Caddy 邊緣分流組態（Caddyfile）。

只用標準函式庫。設定檔寫到 var/bifrost/，保持受版控檔案乾淨：
- 所有 provider 皆為本機 loopback 無金鑰自訂 provider，絕不對外連網；
- 全域與虛擬金鑰一律啟用 disable_content_logging，確保影像與辨識結果零落盤；
- Caddy 負責把 /v1/documents/*（含 tus 分段續傳）直接串流至 OCR 服務，並為 Bifrost 注入
  x-bf-passthrough-extra-params 與 x-bf-eh-* 標頭，維持呼叫端零修改。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

# 各本機服務提供的模型清單；與 gateway/config.yaml 保持一致
LOCAL_PROVIDERS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    ("local-ocr", "OCR_PORT", "OCR_REQUEST_TIMEOUT",
     ("apple-vision", "pp-ocr", "auto-ocr", "sikadeer-ocr", "hybrid-ocr")),
    ("local-redact", "REDACT_PORT", "REDACT_REQUEST_TIMEOUT", ("redact",)),
    ("local-mlx-ocr", "MLX_OCR_PORT", "MLX_OCR_REQUEST_TIMEOUT", ("paddleocr-vl", "uzhi-ocr")),
)

PASSTHROUGH_HEADERS: tuple[str, ...] = ("x-tenant-id", "x-priority", "x-project-id")


def build_bifrost_config(
    *,
    master_key: str,
    ports: dict[str, int],
    timeouts: dict[str, int],
) -> dict[str, Any]:
    """組裝 Bifrost config.json 內容。"""
    providers: dict[str, Any] = {}
    provider_configs: list[dict[str, Any]] = []
    for name, port_env, timeout_env, _models in LOCAL_PROVIDERS:
        port = ports[port_env]
        timeout = timeouts.get(timeout_env, 600)
        providers[name] = {
            "custom_provider_config": {
                "is_key_less": True,
                "base_provider_type": "openai",
                "allowed_requests": {
                    "chat_completion": True,
                    "chat_completion_stream": True,
                    "list_models": True,
                },
            },
            "network_config": {
                "base_url": f"http://127.0.0.1:{port}",
                "default_request_timeout_in_seconds": timeout,
            },
        }
        provider_configs.append({
            "provider": name,
            "weight": 1.0,
            "allowed_models": ["*"],
        })

    # Bifrost 僅接受 sk-bf- 前綴的虛擬金鑰；既有 Keychain 的 sk-... 金鑰補上前綴並由 Caddy 透明對應
    vk_value = master_key if master_key.startswith("sk-bf-") else f"sk-bf-{master_key}"

    return {
        "client": {
            "enable_logging": True,
            "disable_content_logging": True,
            "enforce_governance_header": False,
            "header_filter_config": {
                "allowlist": list(PASSTHROUGH_HEADERS),
            },
        },
        "governance": {
            "virtual_keys": [
                {
                    "id": "vk-master",
                    "name": "master",
                    "value": vk_value,
                    "is_active": True,
                    "disable_content_logging": True,
                    "provider_configs": provider_configs,
                }
            ],
        },
        "providers": providers,
    }


def build_caddyfile(
    *,
    listen_host: str,
    listen_port: int,
    bifrost_port: int,
    ocr_port: int,
) -> str:
    """組裝閘道邊緣 Caddyfile：分流 /v1/documents/* 並為 Bifrost 轉傳擴充欄位與租戶標頭。"""
    return f"""{{
\tadmin off
\tpersist_config off
\tauto_https off
}}

http://{listen_host}:{listen_port} {{
\t# 健康檢查對齊 scripts/healthcheck.sh 與 scripts/service.sh
\t@health path /health/liveliness /health/readiness
\thandle @health {{
\t\trewrite * /health
\t\treverse_proxy 127.0.0.1:{bifrost_port} {{
\t\t\theader_down -Server
\t\t}}
\t}}

\t# 文件 API 與 tus 分段續傳直接串流給 OCR 服務，不經過 JSON 解析、不落暫存檔
\t@documents path /v1/documents /v1/documents/*
\thandle @documents {{
\t\treverse_proxy 127.0.0.1:{ocr_port} {{
\t\t\theader_up X-Gateway-Route documents
\t\t\theader_down -Server
\t\t}}
\t}}

\t# OpenAI 相容端點交給 Bifrost；由 Caddy 補齊擴充欄位、既有 sk- 金鑰相容與租戶標頭透傳，呼叫端零修改
\t@openai path /v1/chat/completions /v1/models
\thandle @openai {{
\t\t@legacy_bearer {{
\t\t\theader_regexp legacy Authorization ^Bearer\\s+(.+)$
\t\t\tnot header Authorization "Bearer sk-bf-*"
\t\t}}
\t\trequest_header @legacy_bearer x-bf-vk sk-bf-{{re.legacy.1}}
\t\treverse_proxy 127.0.0.1:{bifrost_port} {{
\t\t\theader_up x-bf-passthrough-extra-params true
\t\t\theader_up x-bf-eh-x-tenant-id {{http.request.header.X-Tenant-Id}}
\t\t\theader_up x-bf-eh-x-priority {{http.request.header.X-Priority}}
\t\t\theader_up x-bf-eh-x-project-id {{http.request.header.X-Project-Id}}
\t\t\theader_down -Server
\t\t}}
\t}}

\t# 封鎖 /api/* 管理介面與其他未列路徑
\trespond 404
}}
"""


def main() -> None:
    out_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("var/bifrost")
    out_dir.mkdir(parents=True, exist_ok=True)
    master_key = os.environ["LITELLM_MASTER_KEY"]
    ports = {
        "OCR_PORT": int(os.environ.get("OCR_PORT", "8001")),
        "REDACT_PORT": int(os.environ.get("REDACT_PORT", "8002")),
        "MLX_OCR_PORT": int(os.environ.get("MLX_OCR_PORT", "8004")),
    }
    timeouts = {
        "OCR_REQUEST_TIMEOUT": int(os.environ.get("OCR_REQUEST_TIMEOUT", "600")),
        "REDACT_REQUEST_TIMEOUT": int(os.environ.get("REDACT_REQUEST_TIMEOUT", "900")),
        "MLX_OCR_REQUEST_TIMEOUT": int(os.environ.get("MLX_OCR_REQUEST_TIMEOUT", "600")),
    }
    config = build_bifrost_config(master_key=master_key, ports=ports, timeouts=timeouts)
    config_path = out_dir / "config.json"
    config_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    os.chmod(config_path, 0o600)

    caddy = build_caddyfile(
        listen_host=os.environ.get("GATEWAY_HOST", "127.0.0.1"),
        listen_port=int(os.environ.get("GATEWAY_PORT", "4000")),
        bifrost_port=int(os.environ.get("BIFROST_INTERNAL_PORT", "4001")),
        ocr_port=ports["OCR_PORT"],
    )
    (out_dir / "Caddyfile").write_text(caddy, encoding="utf-8")


if __name__ == "__main__":
    main()
