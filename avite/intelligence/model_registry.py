"""Known local models: files, checksums, licences and runtime settings.

Only models listed here can be loaded. Each entry pins the exact file by
SHA-256 (from the publisher's Hugging Face repository) so a swapped or
corrupted file is refused.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass(frozen=True)
class ModelSpec:
    key: str
    filename: str
    sha256: str
    source: str  # where the file is published
    license: str
    size_bytes: int
    kv_bytes_per_token: int  # f16 KV cache: 2 * layers * kv_heads * head_dim * 2 bytes
    n_ctx: int = 4096
    n_threads: int | None = None  # None: physical cores
    disable_thinking: bool = False  # Qwen3: append "/no_think" and strip <think> blocks
    kind: str = "chat"  # chat | embedding
    runtime_overhead: int = 650_000_000  # compute buffers + runtime, calibrated per model

    def path(self, models_dir: Path) -> Path:
        return models_dir / self.filename

    def estimated_ram(self) -> int:
        """Working-set estimate: weights + KV cache + compute buffers/runtime.
        The overhead was calibrated on the target machine: qwen2.5-1.5b at
        n_ctx=4096 measured 1.84 GB (2026-11-26)."""
        return self.size_bytes + self.kv_bytes_per_token * self.n_ctx + self.runtime_overhead

    def to_worker(self, models_dir: Path) -> dict:
        data = asdict(self)
        data["path"] = str(self.path(models_dir))
        return data


MODELS: dict[str, ModelSpec] = {
    spec.key: spec
    for spec in (
        ModelSpec(
            key="qwen2.5-1.5b",
            filename="qwen2.5-1.5b-instruct-q4_k_m.gguf",
            sha256="6a1a2eb6d15622bf3c96857206351ba97e1af16c30d7a74ee38970e434e9407e",
            source="https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct-GGUF",
            license="Apache-2.0",
            size_bytes=1_117_320_736,
            kv_bytes_per_token=2 * 28 * 2 * 128 * 2,
        ),
        ModelSpec(
            key="qwen3-4b",
            filename="Qwen3-4B-Q4_K_M.gguf",
            sha256="7485fe6f11af29433bc51cab58009521f205840f5b4ae3a32fa7f92e8534fdf5",
            source="https://huggingface.co/Qwen/Qwen3-4B-GGUF",
            license="Apache-2.0",
            size_bytes=2_497_280_256,
            kv_bytes_per_token=2 * 36 * 8 * 128 * 2,
            disable_thinking=True,
        ),
        ModelSpec(
            key="minilm-l6",
            filename="all-MiniLM-L6-v2-f16.gguf",
            sha256="797b70c4edf85907fe0a49eb85811256f65fa0f7bf52166b147fd16be2be4662",
            source="https://huggingface.co/second-state/All-MiniLM-L6-v2-Embedding-GGUF "
                   "(byte-identical to leliuga/all-MiniLM-L6-v2-GGUF F16)",
            license="Apache-2.0",
            size_bytes=45_949_216,
            kv_bytes_per_token=0,
            n_ctx=512,
            kind="embedding",
            runtime_overhead=150_000_000,
        ),
    )
}


def get_model(key: str) -> ModelSpec:
    try:
        return MODELS[key]
    except KeyError:
        raise KeyError(f"Unknown model '{key}'. Known: {', '.join(sorted(MODELS))}") from None
