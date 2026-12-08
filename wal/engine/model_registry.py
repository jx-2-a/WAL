"""File-driven model profiles, aligned with AIO/Local/models.yaml."""
import copy
import os
from pathlib import Path
import yaml

_MODEL_FILE = Path(__file__).with_name("models.yaml")
_DEFAULTS = {"provider": "openai", "protocol": "openai", "api_base": "",
             "api_key": "", "model": "", "thinking": False,
             "reasoning_effort": "", "temperature": 0.7, "max_tokens": 16384,
             "params": ["temperature", "max_tokens"], "max_context_tokens": 0}

class ModelRegistry:
    def __init__(self, path=None):
        self.path = Path(path or _MODEL_FILE)
        self.default = ""
        self.profiles = {}
        self.load()

    def load(self):
        data = yaml.safe_load(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}
        self.default = data.get("default", "")
        self.profiles = {}
        for key, raw in (data.get("models", {}) or {}).items():
            profile = copy.deepcopy(_DEFAULTS)
            profile.update(raw or {})
            profile["key"] = key
            profile["api_key"] = os.environ.get(profile.get("api_key_env", ""), "") or profile.get("api_key", "")
            self.profiles[key] = profile
        if not self.default and self.profiles:
            self.default = next(iter(self.profiles))
        return self

    def resolve_key(self, requested=""):
        requested = requested or self.default
        if requested in self.profiles:
            return requested
        for key, profile in self.profiles.items():
            if requested == profile.get("model"):
                return key
        return self.default

    def resolve(self, config=None):
        config = dict(config or {})
        key = self.resolve_key(config.get("model_profile") or os.environ.get("WAL_MODEL_PROFILE", ""))
        profile = copy.deepcopy(self.profiles.get(key, _DEFAULTS))
        profile["model_profile"] = key
        for field in ("provider", "protocol", "api_base", "api_key", "model", "thinking", "reasoning_effort", "temperature", "max_tokens", "max_context_tokens"):
            if config.get(field) not in (None, ""):
                profile[field] = config[field]
        return profile

def load_registry(path=None):
    return ModelRegistry(path)