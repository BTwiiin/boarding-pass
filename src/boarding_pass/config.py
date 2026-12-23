"""Experiment and model configs: plain YAML validated by Pydantic (unknown keys are errors).

configs/models/<name>.yaml        one model behind an OpenAI-compatible server
configs/experiments/<name>.yaml   one experiment; `model` names a model file

`load_experiment` reads an experiment, replaces its `model` name with the model file's content (the
"resolved" config), applies `--set key=value` overrides with dotted keys (`model.sampling.temperature=0.7`,
`trials=1`) and validates the result. Override values are read as YAML (`0.7` is a number, `null` is
None, `[a, b]` a list).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_serializer, model_validator

from boarding_pass.env.layout import REPO_ROOT

CONFIGS_DIR = REPO_ROOT / "configs"
PROMPTS_DIR = REPO_ROOT / "prompts"

# Sampling keys the OpenAI chat API knows; the others go through extra_body.
OPENAI_SAMPLING_KEYS = ("temperature", "top_p", "presence_penalty")


class ConfigError(Exception):
    pass


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Sampling(Strict):
    temperature: float | None = None
    top_p: float | None = None
    top_k: int | None = None
    min_p: float | None = None
    presence_penalty: float | None = None
    repetition_penalty: float | None = None


class Price(Strict):
    input: float = Field(0, ge=0)  # EUR per million input tokens
    output: float = Field(0, ge=0)  # EUR per million output tokens


class ModelConfig(Strict):
    name: str
    base_url: str
    model: str  # the id sent to the server
    api_key_env: str | None = None  # name of an environment variable; local servers need no key
    sampling: Sampling = Field(default_factory=Sampling)
    max_tokens: int = Field(gt=0)
    extra_body: dict[str, Any] = Field(default_factory=dict)  # passed as-is
    request_timeout_s: float = Field(600, gt=0)
    stream_usage: bool = True  # ask for token usage in the stream (stream_options.include_usage)
    price_eur_per_mtok: Price = Field(default_factory=Price)

    @model_validator(mode="after")
    def _no_clash(self) -> ModelConfig:
        clash = sorted(k for k, v in self.sampling.model_dump().items() if v is not None and k in self.extra_body)
        if clash:
            raise ValueError(f"set in both sampling and extra_body: {', '.join(clash)}")
        return self


class ExperimentConfig(Strict):
    name: str
    rung: int = Field(ge=0)
    model: ModelConfig
    prompt: str  # a path under prompts/, relative to the repo root
    retrieved: str | None = None  # a file in data/private/retrieved/ for the {{retrieved}} slot (rung 2b)
    split: str
    task_ids: list[str] | None = None  # a subset of the split
    limit: int | None = Field(None, gt=0)  # only the first N tasks (CLI --limit)
    trials: int = Field(3, gt=0)
    concurrency: int = Field(1, gt=0)
    bootstrap_seed: int = 0

    @model_validator(mode="after")
    def _prompt_under_prompts(self) -> ExperimentConfig:
        path = (REPO_ROOT / self.prompt).resolve()
        if not path.is_relative_to(PROMPTS_DIR.resolve()):
            raise ValueError(f"prompt must be a path under prompts/, got {self.prompt!r}")
        return self

    @model_serializer(mode="wrap")
    def _leave_out_unused(self, handler: Any) -> dict[str, Any]:
        """Without `retrieved` the config, and so its hash, is what it was before the key existed."""
        data = handler(self)
        if self.retrieved is None:
            data.pop("retrieved", None)
        return data

    @property
    def prompt_path(self) -> Path:
        return REPO_ROOT / self.prompt

    def config_hash(self) -> str:
        """8 hex digits of the sha256 of the resolved config (canonical JSON)."""
        text = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(text.encode()).hexdigest()[:8]


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise ConfigError(f"config file not found: {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: must be a YAML mapping")
    return data


def experiment_path(name_or_path: str, configs_dir: Path = CONFIGS_DIR) -> Path:
    """`rung0-dev` -> configs/experiments/rung0-dev.yaml; a path ending in .yaml is used as given."""
    if name_or_path.endswith((".yaml", ".yml")):
        return Path(name_or_path)
    return configs_dir / "experiments" / f"{name_or_path}.yaml"


def apply_override(data: dict[str, Any], override: str) -> None:
    """Apply one `dotted.key=value` to a nested dict in place (value read as YAML)."""
    key, sep, raw = override.partition("=")
    if not sep or not key.strip():
        raise ConfigError(f"override must look like key=value, got {override!r}")
    parts = key.strip().split(".")
    node = data
    for part in parts[:-1]:
        child = node.get(part)
        if child is None:
            child = node[part] = {}
        if not isinstance(child, dict):
            raise ConfigError(f"override {override!r}: {part!r} is not a mapping")
        node = child
    node[parts[-1]] = yaml.safe_load(raw) if raw.strip() else ""


def resolve(data: dict[str, Any], overrides: list[str] = ()) -> ExperimentConfig:
    data = json.loads(json.dumps(data))  # a deep copy
    for override in overrides:
        apply_override(data, override)
    try:
        return ExperimentConfig.model_validate(data)
    except ValidationError as err:
        lines = [f"  {'.'.join(str(p) for p in e['loc']) or 'config'}: {e['msg']}" for e in err.errors()]
        raise ConfigError("invalid config:\n" + "\n".join(lines)) from None


def load_experiment(name_or_path: str, overrides: list[str] = (), configs_dir: Path = CONFIGS_DIR) -> ExperimentConfig:
    """The resolved experiment config: model file merged in, overrides applied, validated. An experiment
    given as a path (.../experiments/x.yaml) takes its model from the sibling folder .../models/."""
    path = experiment_path(name_or_path, configs_dir)
    if name_or_path.endswith((".yaml", ".yml")):
        configs_dir = path.resolve().parent.parent
    data = _read_yaml(path)
    model_name = data.get("model")
    if not isinstance(model_name, str):
        raise ConfigError(f"{name_or_path}: 'model' must name a file in {configs_dir / 'models'}")
    data["model"] = _read_yaml(configs_dir / "models" / f"{model_name}.yaml")
    return resolve(data, overrides)


def dump_config(cfg: ExperimentConfig) -> str:
    return yaml.safe_dump(cfg.model_dump(mode="json"), sort_keys=False, allow_unicode=True)
