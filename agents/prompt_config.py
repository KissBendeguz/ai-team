"""Load a trusted default-branch role, without replacing the core QA contract."""
from pathlib import Path
import yaml

ENGINE_ROOT = Path(__file__).resolve().parents[1]
CONFIG = Path(".ai-team/config.yaml")
ROLE = Path(".ai-team/agents/sam.md")
MAX_BYTES = 16000


def read_local(root, relative):
    root = Path(root).resolve()
    path = root / relative
    for i in range(1, len(relative.parts) + 1):
        if (root / Path(*relative.parts[:i])).is_symlink():
            raise ValueError("AI Team config/prompt must not be a symlink")
    if not path.exists():
        return None
    if not path.is_file() or not path.resolve().is_relative_to(root):
        raise ValueError("Invalid AI Team config/prompt file")
    try:
        with path.open("rb") as handle:
            data = handle.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES or b"\x00" in data:
            raise ValueError("AI Team config/prompt exceeds size limit or is not text")
        return data.decode("utf-8")
    except (OSError, UnicodeError):
        raise ValueError("Cannot read AI Team config/prompt") from None


def prompt_mode(root):
    text = read_local(root, CONFIG)
    if text is None:
        return "default"
    try:
        cfg = yaml.safe_load(text)
    except yaml.YAMLError:
        raise ValueError("Invalid AI Team YAML configuration") from None
    if cfg is None:
        return "default"
    # First release only supports this explicit configuration hierarchy.
    for key in ("agents", "sam", "prompt"):
        if not isinstance(cfg, dict) or set(cfg) - {key}:
            raise ValueError("Unsupported AI Team configuration keys")
        cfg = cfg.get(key, {})
    if not isinstance(cfg, dict) or set(cfg) - {"mode", "path"}:
        raise ValueError("Unsupported AI Team prompt configuration keys")
    if cfg.get("path", ROLE.as_posix()) != ROLE.as_posix():
        raise ValueError("Custom Sam prompt must use .ai-team/agents/sam.md")
    mode = cfg.get("mode", "default")
    if mode not in ("default", "extend", "replace"):
        raise ValueError("Sam prompt mode must be default, extend or replace")
    return mode


def load_prompt(root, secret_pattern):
    mode = prompt_mode(root)
    policy = (ENGINE_ROOT / "policies/core.md").read_text(encoding="utf-8")
    default = (ENGINE_ROOT / "agents/sam.md").read_text(encoding="utf-8")
    if mode == "default":
        role = default
    else:
        custom = read_local(root, ROLE)
        if not custom or not custom.strip():
            raise ValueError("Custom Sam prompt is missing or empty")
        if secret_pattern.search(custom) or "PRIVATE KEY-----" in custom:
            raise ValueError("Possible secret in custom Sam prompt")
        role = default + "\n\n# Repository-specific role extension\n" + custom if mode == "extend" else custom
    print(f"Sam prompt mode: {mode}")
    return policy + "\n\n# Agent role (subordinate to mandatory policy)\n" + role
