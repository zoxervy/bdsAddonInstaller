"""
Bedrock manifest parsing, JSON comment stripping, .lang localization, version processing, and dependency validation.
"""
import json
import logging
import re
from pathlib import Path
from typing import Optional

log = logging.getLogger("bedrock_addon")

UUID_RE = re.compile(
    r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$',
    re.IGNORECASE
)


def strip_json_comments(text: str) -> str:
    """Remove single-line // comments, block /* */ comments, and trailing commas while respecting double-quoted JSON strings."""
    pattern = r'("(?:\\.|[^"\\])*")|//.*$|/\*.*?\*/'
    def replacer(match):
        s = match.group(0)
        if s.startswith('"'):
            return s
        return ""
    cleaned = re.sub(pattern, replacer, text, flags=re.MULTILINE | re.DOTALL)
    trailing_pattern = r'("(?:\\.|[^"\\])*")|,\s*([}\]])'
    cleaned = re.sub(
        trailing_pattern,
        lambda match: match.group(1) if match.group(1) is not None else match.group(2),
        cleaned,
    )
    return cleaned


def parse_json_string(text: str):
    """Parse JSON string with BOM stripping, comment removal, and trailing comma tolerance."""
    cleaned = strip_json_comments(str(text).lstrip('\ufeff'))
    return json.loads(cleaned)


def load_json(path: Path):
    """Load JSON from path with utf-8-sig BOM stripping and comment tolerance."""
    raw = path.read_text(encoding="utf-8-sig", errors="replace")
    return parse_json_string(raw)


def load_manifest(path: Path) -> dict:
    """Load JSON manifest, ensuring the response is always a dictionary. Returns empty dict on failure/mismatch."""
    try:
        data = load_json(path)
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {}


def version_array(version):
    """Safely convert any version input (list, string with suffixes, int, etc.) into a 3-element numeric list [X, Y, Z]."""
    if isinstance(version, list):
        nums = []
        for v in version:
            if isinstance(v, int):
                nums.append(v)
            elif isinstance(v, (str, float)):
                extracted = re.findall(r'\d+', str(v))
                nums.extend(int(x) for x in extracted)
    elif isinstance(version, (str, int, float)):
        extracted = re.findall(r'\d+', str(version))
        nums = [int(x) for x in extracted]
    else:
        nums = []

    if not nums:
        nums = [0, 0, 0]

    return (nums + [0, 0, 0])[:3]


def safe_language_code(language: str) -> Optional[str]:
    """Return a plain Bedrock language identifier, rejecting path-like values."""
    value = language.strip()
    if not value or value in {".", ".."}:
        return None
    if any(char in value for char in ("/", "\\", ":")):
        return None
    if Path(value).is_absolute() or value.startswith(("~", "\\\\")):
        return None
    return value


def safe_world_name(name: str) -> str:
    """Validate world names so they cannot become path traversal."""
    cleaned = name.strip()
    if not cleaned:
        raise RuntimeError("World name cannot be empty.")
    if Path(cleaned).is_absolute() or Path(cleaned).name != cleaned:
        raise RuntimeError(f"Unsafe world name: {name}")
    if cleaned in {".", ".."}:
        raise RuntimeError(f"Unsafe world name: {name}")
    return cleaned


def validate_uuid(uuid, context=""):
    """Validate and return a canonical UUID identity key."""
    label = f" in {context}" if context else ""
    if not isinstance(uuid, str) or not UUID_RE.match(uuid):
        raise RuntimeError(f"Invalid UUID{label}: {uuid!r}")
    return uuid.lower()


def uuid_key(value) -> str:
    """Return a case-insensitive UUID comparison key."""
    return str(value or "").lower()


def validate_manifest_structure(manifest, context: str = "") -> dict:
    """Validate the manifest shapes used by installer code before accessing them."""
    label = f" in {context}" if context else ""
    if not isinstance(manifest, dict):
        raise RuntimeError(f"Manifest must be a JSON object{label}.")
    header = manifest.get("header")
    if not isinstance(header, dict):
        raise RuntimeError(f"Manifest header must be a JSON object{label}.")
    modules = manifest.get("modules")
    if not isinstance(modules, list) or any(not isinstance(item, dict) for item in modules):
        raise RuntimeError(f"Manifest modules must be a list of JSON objects{label}.")
    dependencies = manifest.get("dependencies", [])
    if not isinstance(dependencies, list) or any(not isinstance(item, dict) for item in dependencies):
        raise RuntimeError(f"Manifest dependencies must be a list of JSON objects{label}.")
    return manifest


def validate_bedrock_version(version, context: str = "") -> list[int]:
    """Require the exact three non-negative integer version format Bedrock writes."""
    label = f" in {context}" if context else ""
    if (
        not isinstance(version, list)
        or len(version) != 3
        or any(not isinstance(part, int) or isinstance(part, bool) or part < 0 for part in version)
    ):
        raise RuntimeError(f"Manifest version must be three non-negative integers{label}: {version!r}")
    return list(version)


def manifest_module_types(manifest):
    if not isinstance(manifest, dict):
        return []
    modules = manifest.get("modules")
    if not isinstance(modules, list):
        return []
    return [str(module.get("type", "unknown")) for module in modules if isinstance(module, dict)]


def detect_pack_kinds(manifest):
    types = manifest_module_types(manifest)
    kinds = []
    if "resources" in types:
        kinds.append("rp")
    if "data" in types or "script" in types:
        kinds.append("bp")
    return kinds


def kind_name(kind: str) -> str:
    if kind == "rp":
        return "Resource Pack"
    if kind == "bp":
        return "Behavior Pack"
    return str(kind).upper()


def manifest_kind_label(manifest) -> str:
    labels = [kind_name(kind) for kind in detect_pack_kinds(manifest)]
    types = manifest_module_types(manifest)
    if "world_template" in types:
        labels.append("World Template")
    return ", ".join(labels) if labels else "Unknown"


def strip_bedrock_formatting(text: str) -> str:
    """Remove Minecraft formatting codes such as §l and §6 from display names."""
    return re.sub(r"§.", "", str(text or ""))


def clean_name(name):
    cleaned = "".join(c if c.isalnum() or c in "._- " else "_" for c in strip_bedrock_formatting(name)).strip()
    return cleaned.replace(" ", "_") or "pack"


def clean_pack_title(name: str) -> str:
    """Return a readable pack title without color codes, comments, version text, or BP/RP suffixes."""
    text = strip_bedrock_formatting(name).replace("_", " ")
    text = re.sub(r"\s+#{2,}.*$", "", text).strip()
    text = re.sub(r"[\[\(]\s*v?\d+(?:\.\d+){1,3}\s*[\]\)]", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"[\[\(]\s*(bp|rp|resource|resources|behavior|behaviour|texture|textures|addon|add-on|pack|world)\s*[\]\)]", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"[\[\(]\s*[\]\)]", " ", text)
    text = re.sub(r"\b(resource|resources|behavior|behaviour|texture|textures)\s+pack\b", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\badd-?on\b", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"(?:\s*[-–—|:]\s*)?\b(bp|rp|resource|resources|behavior|behaviour|texture|textures)\s+(\d+)\b", r" \2", text, flags=re.IGNORECASE)
    text = re.sub(r"\bv?\d+(?:\.\d+){1,3}\b", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"(?:\s*[-–—|:]\s*)?\b(bp|rp|resource|resources|behavior|behaviour|texture|textures|world)\b\s*", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text).strip(" -–—_|:")
    return text or "Pack"


def safe_folder_component(name: str) -> str:
    """Sanitize a readable folder name without turning spaces into underscores."""
    cleaned = "".join(c if c.isalnum() or c in " ._-&()[]" else " " for c in strip_bedrock_formatting(name))
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ._-&")
    return cleaned or "Pack"


def source_stem(source_name) -> str:
    name = Path(str(source_name).split("!", 1)[0]).name
    lower_name = name.lower()
    from .archive import PACK_EXTS, TAR_EXTS
    for ext in sorted(TAR_EXTS | PACK_EXTS, key=len, reverse=True):
        if lower_name.endswith(ext):
            return name[:-len(ext)]
    return Path(name).stem


def source_title(source_name) -> str:
    text = source_stem(source_name)
    text = re.sub(r"\s+#{2,}.*$", "", text).strip()
    text = re.sub(r"\bv?\d+(?:\.\d+){1,3}\b", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"[._]+", " ", text)
    text = re.sub(r"\s*[-–—]+\s*", " ", text)
    text = re.sub(r"\b(?:r\d+[a-z0-9]*|r?[a-z]+\d+[a-z0-9]*)\b\s*$", "", text, flags=re.IGNORECASE)
    return clean_pack_title(text)


def title_compare_key(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()


def title_for_pack(pack_dir: Path, manifest: dict, source_name=None) -> str:
    manifest_title = clean_pack_title(manifest_display_name(pack_dir, manifest))
    if not source_name:
        return manifest_title

    file_title = source_title(source_name)
    if not file_title or file_title == "Pack":
        return manifest_title

    manifest_key = title_compare_key(manifest_title)
    file_key = title_compare_key(file_title)
    if manifest_key.startswith(file_key + " "):
        return manifest_title
    if file_key.startswith(manifest_key + " "):
        extra = file_key[len(manifest_key):].strip()
        if re.fullmatch(r"r?[a-z0-9]*\d+[a-z0-9]*", extra):
            return manifest_title
    return file_title


def format_version(version) -> str:
    if isinstance(version, list):
        return ".".join(str(x) for x in version)
    return str(version or "unknown")


def manifest_version_label(manifest: dict) -> str:
    if not isinstance(manifest, dict):
        return "unknown"
    header = manifest.get("header")
    if not isinstance(header, dict):
        return "unknown"
    version = version_array(header.get("version"))
    while len(version) > 1 and version[-1] == 0:
        version.pop()
    return format_version(version)


def read_lang_entries(path: Path) -> dict:
    """Read Bedrock .lang key/value entries."""
    entries = {}
    try:
        lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except OSError:
        return entries
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if key and value:
            entries[key] = value
    return entries


def language_files_for_pack(pack_dir: Path) -> list[Path]:
    """Return likely language files in preference order."""
    texts_dir = pack_dir / "texts"
    if not texts_dir.exists():
        return []

    files = []
    for language in ("en_US", "en_GB"):
        path = texts_dir / f"{language}.lang"
        if path.exists():
            files.append(path)

    languages_json = texts_dir / "languages.json"
    if languages_json.exists():
        try:
            languages = load_json(languages_json)
        except Exception:
            languages = []
        if isinstance(languages, list):
            for language in languages:
                if not isinstance(language, str):
                    continue
                language_code = safe_language_code(language)
                if language_code is None:
                    log.warning("Ignore unsafe languages.json entry in %s: %r", pack_dir, language)
                    continue
                path = texts_dir / f"{language_code}.lang"
                if path.exists() and path not in files:
                    files.append(path)

    for path in sorted(texts_dir.glob("*.lang"), key=lambda p: p.name.lower()):
        if path not in files:
            files.append(path)
    return files


def resolve_pack_text(pack_dir: Path, text_key: str):
    """Resolve manifest text keys like pack.name from texts/*.lang with case-insensitive fallback."""
    if not text_key:
        return None
    for path in language_files_for_pack(pack_dir):
        entries = read_lang_entries(path)
        value = entries.get(text_key)
        if value and value != text_key:
            return value
        lower_key = text_key.lower()
        for k, v in entries.items():
            if k.lower() == lower_key and v != text_key:
                return v
    return None


def manifest_display_name(pack_dir: Path, manifest: dict) -> str:
    """Return localized pack name when manifest header.name is a text key."""
    header = manifest.get("header") if isinstance(manifest, dict) else None
    raw_name = header.get("name") if isinstance(header, dict) else None
    raw_name = raw_name if isinstance(raw_name, str) and raw_name else pack_dir.name
    resolved = resolve_pack_text(pack_dir, raw_name) or raw_name
    return strip_bedrock_formatting(resolved)


def manifest_dependencies(manifest):
    if not isinstance(manifest, dict):
        return []
    dependencies = manifest.get("dependencies")
    if not isinstance(dependencies, list):
        return []
    deps = []
    for dep in dependencies:
        if not isinstance(dep, dict):
            continue
        uuid = dep.get("uuid")
        version = dep.get("version")
        if uuid:
            deps.append({"uuid": uuid, "version": version})
    return deps


def normalized_dependency_version(version):
    if version is None:
        return None
    try:
        return version_array(version)
    except Exception:
        return version


def pack_version_index(packs):
    index = {}
    for pack in packs:
        pack_id = uuid_key(pack.get("pack_id"))
        if not pack_id:
            continue
        version = normalized_dependency_version(pack.get("version"))
        index.setdefault(pack_id, set()).add(tuple(version) if isinstance(version, list) else version)
    return index


def dependency_status(dep, available_versions):
    versions = available_versions.get(uuid_key(dep["uuid"]))
    if not versions:
        return "missing"
    required = normalized_dependency_version(dep.get("version"))
    if required is None:
        return "found"
    required_key = tuple(required) if isinstance(required, list) else required
    return "found" if required_key in versions else "version_mismatch"


def check_dependencies(installed, available_packs=None):
    available_versions = pack_version_index(available_packs or installed)
    issues = []
    for pack in installed:
        for dep in pack.get("dependencies", []):
            status = dependency_status(dep, available_versions)
            if status != "found":
                issues.append((pack, dep, status))
    return issues
