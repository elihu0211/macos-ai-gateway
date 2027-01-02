"""本機的設定，有型別並經檢查。名稱與預設值在 config/defaults.env，腳本也讀它（scripts/env.sh）；這裡定義
每一項可以是什麼值。只用標準函式庫。

欄位名稱是設定名稱的小寫。服務啟動時載入自己的群組，所以用不了的值會讓它停下並指出設定名稱，其他群組的
錯誤則不會。

    python -m aigw.settings    檢查所有群組（scripts/env.sh 的 check_settings）
"""
from __future__ import annotations

import difflib
import ipaddress
import os
import re
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass, fields
from pathlib import Path
from string import Template
from types import NoneType
from typing import Annotated, Any, TypeVar, get_args, get_origin, get_type_hints

DEFAULTS_FILE = Path(__file__).resolve().parents[2] / "config" / "defaults.env"
_LINE = re.compile(r'([A-Z][A-Z0-9_]*)=("?)(.*)\2')


class SettingsError(ValueError):
    """一項或多項設定的值無法使用。訊息會逐一點名。"""


@dataclass(frozen=True)
class Between:
    low: int
    high: int | None = None

    def problem(self, value: int) -> str | None:
        if value >= self.low and (self.high is None or value <= self.high):
            return None
        return f"must be {self.low} or more" if self.high is None else f"must be {self.low} to {self.high}"


@dataclass(frozen=True)
class Address:
    """可在後面接路徑的位址。"""

    def problem(self, value: str) -> str | None:
        return None if re.fullmatch(r"https?://[^/\s]\S*", value) else "must start with http:// or https://"


@dataclass(frozen=True)
class OneAddress:
    """單一介面的 IP。0.0.0.0 不行：憑證要寫明呼叫端用的位址。"""

    def problem(self, value: str) -> str | None:
        try:
            if not ipaddress.IPv4Address(value).is_unspecified:
                return None
        except ValueError:
            pass
        return "must be one IPv4 address of this Mac"


@dataclass(frozen=True)
class Networks:
    """空格分隔的來源網段。"""

    def problem(self, value: str) -> str | None:
        try:
            for part in value.split():
                if part != "private_ranges":
                    ipaddress.ip_network(part)
        except ValueError:
            return "must be private_ranges or networks such as 192.0.2.0/24, separated by spaces"
        return None if value.split() else "must not be empty"


@dataclass(frozen=True)
class OneOf:
    choices: tuple[str, ...]

    def problem(self, value: str) -> str | None:
        return None if value.upper() in self.choices else "must be " + ", ".join(self.choices[:-1]) + f" or {self.choices[-1]}"


Count = Annotated[int, Between(0)]
Positive = Annotated[int, Between(1)]
Port = Annotated[int, Between(1, 65535)]
Url = Annotated[str, Address()]


@dataclass(frozen=True)
class Gateway:
    """閘道、更新與備份工作。只有腳本使用它們，所以 Python 只做檢查。"""

    gateway_host: str
    gateway_port: Port
    gateway_engine: Annotated[str, OneOf(("LITELLM", "BIFROST"))]
    bifrost_internal_port: Port
    bifrost_keys_file: Path | None
    gateway_local_host: str
    gateway_url: Url
    gateway_workers: Positive
    gateway_max_requests: Positive
    key_max_parallel_requests: Count
    key_rpm_limit: Count
    ui_username: str
    litellm_log: Annotated[str, OneOf(("INFO", "WARNING", "ERROR", "CRITICAL"))]  # DEBUG 會把提示詞與結果寫進紀錄
    api_docs: bool
    disable_env_login: bool
    trust_local_proxy: bool
    require_ci: bool
    auto_update: bool
    wireguard: bool
    lan_address: Annotated[str, OneAddress()] | None
    lan_port: Port
    lan_allow: Annotated[str, Networks()]
    lan_client_ca: Path | None
    log_dir: Path
    backup_dir: Path
    backup_keep: Positive
    log_max_mb: Positive
    pgport: Port


@dataclass(frozen=True)
class Ocr:
    """OCR 服務與它的文件 API。None：由流程設定決定（services/ocr/src/config.py）。"""

    ocr_port: Port
    ocr_fast_workers: Count | None
    ocr_dual_workers: Count | None
    ocr_full_workers: Count | None
    ocr_coreml: bool | None
    ocr_queue_fast: Count
    ocr_queue_dual: Count
    ocr_queue_full: Count
    ocr_batch_lines: Count
    ocr_job_timeout: Positive
    ocr_queue_max_wait: Count
    ocr_fast_max_memory_mb: Count | None  # None：由 services/ocr/worker.py 決定，視 GPU 而定
    ocr_dual_max_memory_mb: Count | None
    ocr_full_max_memory_mb: Count
    ocr_max_body_mb: Positive
    ocr_body_budget_mb: Count
    ocr_max_megapixels: Positive
    ocr_languages: str
    ocr_config: Path | None
    ppocr_model_dir: Path | None
    sikadeer_model_dir: Path | None
    sikadeer_full_model_dir: Path | None
    orientation_model_dir: Path | None
    structure_model_dir: Path | None
    dewarp_model_dir: Path | None
    documents_dir: Path
    documents_max_mb: Positive
    documents_max_pages: Positive
    documents_max_active_jobs: Count
    documents_max_queued_jobs: Count
    documents_ttl_hours: Count
    documents_record_days: Positive
    documents_gateway_url: Url
    documents_redact_url: Url


@dataclass(frozen=True)
class Redact:
    """去識別化服務。None：依效能核心數決定。"""

    redact_port: Port
    redact_workers: Count | None
    redact_queue: Count
    redact_job_timeout: Positive
    redact_queue_max_wait: Count
    redact_ocr_url: Url
    redact_ocr_timeout: Positive
    redact_max_memory_mb: Count
    redact_max_body_mb: Positive
    redact_body_budget_mb: Count
    redact_max_megapixels: Positive
    redact_max_pages: Positive
    redact_pdf_dpi: Annotated[int, Between(72, 300)]
    redact_rules_file: Path | None  # 由 services/redact/src/redaction/detect.py 讀取，它用不到其他設定
    redact_name_model: bool


@dataclass(frozen=True)
class MlxOcr:
    """MLX VLM OCR 服務（services/mlx-ocr/，PaddleOCR-VL-1.8 BF16）。"""

    mlx_ocr_port: Port
    mlx_ocr_queue: Count
    mlx_ocr_job_timeout: Positive
    mlx_ocr_queue_max_wait: Count
    mlx_ocr_max_body_mb: Positive
    mlx_ocr_body_budget_mb: Count
    mlx_ocr_max_megapixels: Positive
    mlx_ocr_max_tokens: Positive
    mlx_ocr_model_dir: Path | None
    mlx_ocr_uzhi_model_dir: Path | None


@dataclass(frozen=True)
class Pdf:
    """解析每個 PDF 的程序（lib/aigw/pdf.py），用於 OCR 服務與去識別化。"""

    pdf_timeout: Positive
    pdf_max_memory_mb: Count


GROUPS: tuple[type[Gateway | Ocr | Redact | MlxOcr | Pdf], ...] = (Gateway, Ocr, Redact, MlxOcr, Pdf)
Group = TypeVar("Group", bound=Gateway | Ocr | Redact | MlxOcr | Pdf)


def resolve(environ: Mapping[str, str]) -> dict[str, str]:
    """每一項設定的文字值：取自環境變數，沒給或為空的取自 config/defaults.env。
    scripts/env.sh 為腳本做同樣的事。"""
    values = {"HOME": environ.get("HOME") or str(Path.home())}
    for line in DEFAULTS_FILE.read_text(encoding="utf-8").splitlines():
        if found := _LINE.fullmatch(line):
            name, _, default = found.groups()
            values[name] = environ.get(name) or Template(default).substitute(values)
    del values["HOME"]
    return values


def _parse(kind: Any, text: str) -> Any:
    """單一設定的值。ValueError 說明它該是什麼。"""
    choices = get_args(kind)
    if NoneType in choices:
        if not text:
            return None
        kind = next(choice for choice in choices if choice is not NoneType)
    rule = None
    if get_origin(kind) is Annotated:
        kind, rule = get_args(kind)
    if kind is bool:
        if text not in ("", "true", "false"):
            raise ValueError("must be true or false")
        return text == "true"
    if not text:
        raise ValueError("must not be empty")
    if kind is int:
        if not re.fullmatch(r"-?[0-9]+", text):
            raise ValueError("must be a whole number")
        value: Any = int(text)
    elif kind is Path:
        if text.startswith("~"):  # 引號會讓 shell 不展開它，結果變成名為 ~ 的資料夾
            raise ValueError("must not start with ~; write $HOME")
        value = Path(text)
    else:
        value = text
    if rule and (problem := rule.problem(value)):
        raise ValueError(problem)
    return value


def load(group: type[Group], environ: Mapping[str, str] | None = None) -> Group:
    """一個群組的設定。SettingsError 會點名所有無法使用的項目，不只第一個。"""
    texts = resolve(os.environ if environ is None else environ)
    kinds = get_type_hints(group, include_extras=True)
    values: dict[str, Any] = {}
    problems: list[str] = []
    for field in fields(group):
        name = field.name.upper()
        try:
            values[field.name] = _parse(kinds[field.name], texts[name])
        except ValueError as error:
            problems.append(f"{name} {error}, not {texts[name]!r}")
    if problems:
        raise SettingsError("; ".join(problems))
    return group(**values)


def misspelt(settings_file: Path) -> list[str]:
    """settings.env 中這裡沒有任何地方會讀、但很像某個設定的名稱。其他名稱不管：該檔案也可能用來設定
    LiteLLM 或某個函式庫讀取的值。"""
    known = list(resolve({}))
    warnings: list[str] = []
    for line in settings_file.read_text(encoding="utf-8").splitlines():
        assigned = re.match(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=", line)
        if assigned and assigned[1] not in known:
            for name in difflib.get_close_matches(assigned[1].upper(), known, 1, 0.85):
                warnings.append(f"{assigned[1]} is not a setting; did you mean {name}?")
    return warnings


def _sysctl(*names: str) -> list[str]:
    return subprocess.run(["sysctl", "-n", *names], capture_output=True, text=True, check=True).stdout.splitlines()


def performance_cores() -> int:
    """自動決定 worker 程序數時的基準：效率核心以外的所有核心。一顆晶片最多有兩種：Performance 與
    Efficiency、Super 與 Efficiency，或 Super 與 Performance（M5 Pro 與 M5 Max）。"""
    try:
        cores = 0
        for level in range(int(_sysctl("hw.nperflevels")[0])):
            kind, count = _sysctl(f"hw.perflevel{level}.name", f"hw.perflevel{level}.physicalcpu")
            cores += int(count) if kind != "Efficiency" else 0
        return cores or os.cpu_count() or 4
    except (OSError, subprocess.CalledProcessError, ValueError, IndexError):
        return os.cpu_count() or 4


def memory_gb() -> int:
    """這台機器的記憶體。"""
    return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // 1024**3


def main() -> int:
    failed = False
    for group in GROUPS:
        try:
            load(group)
        except SettingsError as error:
            failed = True
            print(f"error: {error}", file=sys.stderr)
    settings_file = Path(os.environ.get("SETTINGS_FILE", ""))
    if settings_file.is_file():
        for warning in misspelt(settings_file):
            print(f"warning: {settings_file.name}: {warning}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
