"""Conservative config allowlist and heuristic secret screening; not a DLP guarantee."""
import re
from pathlib import PurePosixPath

CONFIG_EXTENSIONS = {'.yaml', '.yml', '.properties', '.toml'}
APPLICATION_CONFIG = re.compile(r'src/(?:main|test)/resources/application(?:-[A-Za-z0-9_-]+)?\.(?:yaml|yml|properties)')
BUILD_CONFIG = {'gradle.properties', 'gradle/wrapper/gradle-wrapper.properties', 'gradle/libs.versions.toml'}
# Avoid allowing arbitrary deployment manifests, env files or private configuration.
def config_path_allowed(path):
    return (PurePosixPath(path).suffix.lower() not in CONFIG_EXTENSIONS
            or path in BUILD_CONFIG or bool(APPLICATION_CONFIG.fullmatch(path)))


SENSITIVE_KEY = re.compile(r'password|passwd|secret|credential|(?:api|access|private|signing|encryption)[_.-]?key|token|authorization|client[_.-]?secret', re.I)
ASSIGNMENT = re.compile(r'''^\s*["']?([\w.-]+)["']?\s*[:=]\s*(.*?)\s*$''')
PLACEHOLDER = re.compile(r'\$\{[A-Z_][A-Z0-9_]*(?::)?\}')
URL_SECRET = re.compile(r"[?&;](?:password|passwd|secret|token|api[_-]?key)=[^\s&;]+", re.I)
AUTH_URL = re.compile(r'[a-z][a-z0-9+.-]*://[^\s/@:]+:[^\s/@]+@', re.I)
# Inline flow mappings can conceal sensitive assignments; omit the patch conservatively.
INLINE_SENSITIVE = re.compile(r'''[,{]\s*["']?[^\s{}:,=]*?(?:password|passwd|secret|credential|api[_-]?key|token|authorization|private[_-]?key)[\w.-]*["']?\s*[:=]''', re.I)


def safe_config_text(path, text):
    if PurePosixPath(path).suffix.lower() not in CONFIG_EXTENSIONS | {'.gradle', '.kts'}:
        return True
    if AUTH_URL.search(text) or URL_SECRET.search(text) or INLINE_SENSITIVE.search(text):
        return False
    for raw in text.splitlines():
        if raw.startswith(('@@', '+++ ', '--- ')):
            continue
        # Unified diffs carry a single +/- prefix, including for removed secrets.
        line = raw[1:] if raw.startswith(('+', '-')) else raw
        line = re.sub(r"^\s*-\s+", "", line)
        match = ASSIGNMENT.match(line)
        if not match or not SENSITIVE_KEY.search(match.group(1)):
            continue
        value = match.group(2).strip()
        if value in {'""', "''"}:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if PLACEHOLDER.fullmatch(value):
            continue
        # Reject literals, fallback passwords, block scalars and nested sensitive maps.
        return False
    return True


def safe_patch(path, patch, secret_pattern):
    return (isinstance(patch, str) and bool(patch) and not secret_pattern.search(patch)
            and 'PRIVATE KEY-----' not in patch and safe_config_text(path, patch))
