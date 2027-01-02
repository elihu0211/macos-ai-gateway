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


def _normalize_vk(raw_key: str) -> str:
    """Bifrost 僅接受 sk-bf- 前綴的虛擬金鑰；既有 sk-... 金鑰補上前綴並由 Caddy 透明對應。"""
    return raw_key if raw_key.startswith("sk-bf-") else f"sk-bf-{raw_key}"


def load_extra_keys(path: Path | None) -> list[dict[str, Any]]:
    """從 BIFROST_KEYS_FILE 載入額外虛擬金鑰清單（JSON 陣列，每筆含 name、value 與可選 models）。"""
    if path is None or not path.is_file():
        return []
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise TypeError(f"{path} must contain a JSON array of key objects")
    out: list[dict[str, Any]] = []
    for idx, entry in enumerate(raw, 1):
        if not isinstance(entry, dict) or not entry.get("value"):
            raise ValueError(f"{path}[{idx}] must be an object with a non-empty 'value'")
        out.append({
            "id": str(entry.get("id") or f"vk-extra-{idx}"),
            "name": str(entry.get("name") or f"key-{idx}"),
            "value": _normalize_vk(str(entry["value"])),
            "models": list(entry.get("models") or ["*"]),
        })
    return out


def build_bifrost_config(
    *,
    master_key: str,
    ports: dict[str, int],
    timeouts: dict[str, int],
    extra_keys: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """組裝 Bifrost config.json 內容（含免前綴模型路由規則與多把虛擬金鑰）。"""
    providers: dict[str, Any] = {}
    provider_configs: list[dict[str, Any]] = []
    routing_rules: list[dict[str, Any]] = []
    priority = 1
    for name, port_env, timeout_env, models in LOCAL_PROVIDERS:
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
        for model in models:
            routing_rules.append({
                "id": f"route-{model}",
                "name": f"{model} -> {name}/{model}",
                "enabled": True,
                "scope": "global",
                "priority": priority,
                "cel_expression": f'model == "{model}"',
                "targets": [{"provider": name, "model": model, "weight": 1.0}],
            })
            priority += 1

    virtual_keys: list[dict[str, Any]] = [
        {
            "id": "vk-master",
            "name": "master",
            "value": _normalize_vk(master_key),
            "is_active": True,
            "disable_content_logging": True,
            "provider_configs": provider_configs,
        }
    ]
    for item in extra_keys or []:
        allowed = list(item.get("models") or ["*"])
        virtual_keys.append({
            "id": item["id"],
            "name": item["name"],
            "value": _normalize_vk(item["value"]),
            "is_active": True,
            "disable_content_logging": True,
            "provider_configs": [
                {"provider": name, "weight": 1.0, "allowed_models": allowed}
                for name, _, _, _ in LOCAL_PROVIDERS
            ],
        })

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
            "virtual_keys": virtual_keys,
            "routing_rules": routing_rules,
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

http://:{listen_port} {{
\tbind {listen_host}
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

\t# /v1/models 經 OCR 服務正規化為標準 OpenAI ModelList（補齊 object=list 並剝離 local-*/ 前綴）
\t@models path /v1/models
\thandle @models {{
\t\t@legacy_models {{
\t\t\theader_regexp legacy_m Authorization ^Bearer\\s+(.+)$
\t\t\tnot header Authorization "Bearer sk-bf-*"
\t\t}}
\t\trequest_header @legacy_models x-bf-vk sk-bf-{{re.legacy_m.1}}
\t\treverse_proxy 127.0.0.1:{ocr_port} {{
\t\t\theader_up -X-Gateway-Route
\t\t\theader_up X-Bifrost-Models 1
\t\t\theader_up X-Bifrost-Url http://127.0.0.1:{bifrost_port}
\t\t\theader_down -Server
\t\t}}
\t}}

\t# Chat Completions 交給 Bifrost；由 Caddy 補齊擴充欄位、既有 sk- 金鑰相容與租戶標頭透傳，呼叫端零修改
\t@openai path /v1/chat/completions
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
    keys_file = os.environ.get("BIFROST_KEYS_FILE", "").strip()
    extra_keys = load_extra_keys(Path(keys_file).expanduser()) if keys_file else []
    config = build_bifrost_config(
        master_key=master_key,
        ports=ports,
        timeouts=timeouts,
        extra_keys=extra_keys,
    )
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
