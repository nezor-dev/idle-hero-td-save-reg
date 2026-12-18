#!/usr/bin/env python3
"""Idle Hero TD (Steam App ID 2897580) Linux/Proton save registry reader.

Read-only extraction of the game's PlayerPrefs registry key from a Wine/Proton
``user.reg`` and decoding of the gzip+base64 ``NewUserData`` save blob into JSON
for inspection or simulation. This tool never writes to ``user.reg``.

Identity-bearing fields are obfuscated by default. Use ``--no-obfuscate`` or
``--obfuscate none`` to explicitly opt out.
"""

from __future__ import annotations

import argparse
import base64
import copy
import fnmatch
import gzip
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional

GAME_TITLE = "Idle Hero TD"
APP_ID = "2897580"

# Wine user.reg stores the key without HKEY_CURRENT_USER and with escaped \.
REG_SECTION_LINE = "[Software\\\\Swell Games LLC\\\\IdleHeroTD]"
REG_KEY_WINDOWS = r"HKEY_CURRENT_USER\Software\Swell Games LLC\IdleHeroTD"
NEW_USER_DATA_NAME = "NewUserData_h991587992"

# Default "identity" preset. Matching is case-insensitive glob matching.
# Keep token patterns specific: the game save contains many gameplay fields
# with words like "Token" (e.g. prestigeUltimusTokens) that are not secrets.
DEFAULT_IDENTITY_PATTERNS = [
    "playerName*",
    "*player_name*",
    "*player_id*",
    "*playerId*",
    "*session_token*",
    "*sessionToken*",
    "*authToken*",
    "*accessToken*",
    "*refreshToken*",
    "*lastDeviceIdentifier*",
    "*deviceIdentifier*",
    "*cloudUserId*",
    "*cloud_userid*",
    "*player_sessionid*",
    "*player_sessionId*",
    "*installation_id*",
    "*installationId*",
    "*mega_session_id*",
    "*megaSessionId*",
    "*session_id*",
    "*sessionId*",
    "*accountId*",
    "*email*",
]

OBFUSCATED_PREFIX = "OBFUSCATED_"
MAX_PLACEHOLDER_LENGTH = 32


class SaveToolError(Exception):
    """A user-facing error."""


@dataclass
class RegEntry:
    name: str
    kind: str  # "dword", "hex", "str", "other"
    start: int
    end: int
    dword: Optional[int] = None
    data: Optional[bytes] = None
    raw: Optional[str] = None


# ---------------------------------------------------------------------------
# Obfuscation
# ---------------------------------------------------------------------------


def resolve_obfuscation(
    obfuscate_args: Optional[Iterable[str]], no_obfuscate: bool = False
) -> list[str]:
    """Return field patterns to obfuscate.

    Obfuscation is ON by default (identity preset). Pass ``--no-obfuscate`` or
    ``--obfuscate none`` to explicitly opt out.
    """
    if no_obfuscate:
        return []

    specs = list(obfuscate_args) if obfuscate_args else ["identity"]
    patterns: list[str] = []
    for spec in specs:
        for raw_part in spec.split(","):
            part = raw_part.strip()
            if not part:
                continue
            low = part.lower()
            if low in {"none", "off", "raw"}:
                return []
            if low in {"identity", "default"}:
                patterns.extend(DEFAULT_IDENTITY_PATTERNS)
            elif low == "all":
                patterns.append("*")
            else:
                patterns.append(part)

    # De-duplicate while preserving order.
    seen: set[str] = set()
    result: list[str] = []
    for pattern in patterns:
        key = pattern.lower()
        if key not in seen:
            seen.add(key)
            result.append(pattern)
    return result


def matches_any(name: str, patterns: Iterable[str]) -> bool:
    low = name.lower()
    for pattern in patterns:
        if fnmatch.fnmatchcase(low, pattern.lower()):
            return True
    return False


def placeholder_for(name: str) -> str:
    """Return a safe, game/site-compatible placeholder string for a field.

    Placeholders are limited to 32 ASCII characters and use only ``[A-Za-z0-9_]``
    so consumers such as web save importers accept them as ordinary strings.
    """
    safe = re.sub(r"[^A-Za-z0-9_]", "_", name)
    room = MAX_PLACEHOLDER_LENGTH - len(OBFUSCATED_PREFIX)
    return f"{OBFUSCATED_PREFIX}{safe[:room]}"


def obfuscate_registry_name(name: str, patterns: list[str]) -> str:
    """Hide account-like UUIDs embedded in registry entry names."""
    if not patterns:
        return name
    return re.sub(
        r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
        r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
        "OBFUSCATED-id",
        name,
    )


def placeholder_value(name: str, value: Any) -> Any:
    """Return a placeholder that keeps the original JSON value's type."""
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return 0
    if isinstance(value, float):
        return 0.0
    if isinstance(value, str):
        return placeholder_for(name)
    if isinstance(value, list):
        return [placeholder_value(name, item) for item in value]
    if isinstance(value, dict):
        return {
            key: placeholder_value(str(key), child)
            for key, child in value.items()
        }
    return None


def obfuscate_json(value: Any, patterns: list[str]) -> Any:
    """Return a deep-copied JSON structure with matching fields obfuscated."""
    if not patterns:
        return copy.deepcopy(value)
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, child in value.items():
            if matches_any(str(key), patterns):
                out[key] = placeholder_value(str(key), child)
            else:
                out[key] = obfuscate_json(child, patterns)
        return out
    if isinstance(value, list):
        return [obfuscate_json(child, patterns) for child in value]
    return copy.deepcopy(value)


# ---------------------------------------------------------------------------
# Registry parsing / formatting
# ---------------------------------------------------------------------------


def read_text(path: Path) -> str:
    with open(
        path, encoding="utf-8", errors="surrogateescape", newline=""
    ) as handle:
        return handle.read()


def split_lines(text: str) -> list[str]:
    return text.splitlines(keepends=True)


def line_body(line: str) -> str:
    return line.rstrip("\r\n")


def find_section_bounds(lines: list[str]) -> tuple[int, int]:
    start: Optional[int] = None
    for index, line in enumerate(lines):
        if line_body(line).startswith(REG_SECTION_LINE):
            start = index
            break
    if start is None:
        raise SaveToolError(
            "Idle Hero TD registry key not found in user.reg "
            f"(expected section {REG_SECTION_LINE})"
        )
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if line_body(lines[index]).startswith("["):
            end = index
            break
    return start, end


def _unescape_reg_name(name: str) -> str:
    return re.sub(r"\\([\\\"])", r"\1", name)


def _escape_reg_name(name: str) -> str:
    return name.replace("\\", "\\\\").replace('"', r"\"")


def parse_registry_entries(lines: list[str]) -> list[RegEntry]:
    start, end = find_section_bounds(lines)
    entries: list[RegEntry] = []
    index = start + 1
    while index < end:
        raw_line = line_body(lines[index])
        if not raw_line.strip() or raw_line.lstrip().startswith(";"):
            index += 1
            continue
        match = re.match(r'^"((?:[^"\\]|\\.)*)"=(.*)$', raw_line)
        if not match:
            index += 1
            continue
        name = _unescape_reg_name(match.group(1))
        rhs = match.group(2)
        block_start = index
        index += 1

        if rhs.startswith("hex:"):
            chunks = [rhs[4:]]
            while index < end and line_body(lines[index]).startswith((" ", "\t")):
                chunks.append(line_body(lines[index]).strip())
                index += 1
            joined = (
                "".join(chunks)
                .replace("\\", "")
                .replace(" ", "")
                .replace("\t", "")
                .replace("\r", "")
                .replace("\n", "")
                .replace(",", "")
            )
            try:
                data = bytes.fromhex(joined)
            except ValueError as exc:
                raise SaveToolError(
                    f"cannot parse hex value for registry entry {name!r}: {exc}"
                ) from exc
            entries.append(
                RegEntry(name, "hex", block_start, index, data=data)
            )
        elif rhs.startswith("dword:"):
            try:
                value = int(rhs[len("dword:") :], 16)
            except ValueError as exc:
                raise SaveToolError(
                    f"cannot parse dword value for registry entry {name!r}: {exc}"
                ) from exc
            entries.append(
                RegEntry(name, "dword", block_start, index, dword=value)
            )
        elif rhs.startswith('"'):
            entries.append(
                RegEntry(name, "str", block_start, index, raw=rhs)
            )
        else:
            joined_other = rhs
            while (
                joined_other.rstrip().endswith("\\")
                and index < end
                and line_body(lines[index]).startswith((" ", "\t"))
            ):
                joined_other = (
                    joined_other.rstrip()[:-1]
                    + line_body(lines[index]).strip()
                )
                index += 1
            entries.append(
                RegEntry(name, "other", block_start, index, raw=joined_other)
            )
    return entries


def get_entry(entries: Iterable[RegEntry], name: str) -> RegEntry:
    for entry in entries:
        if entry.name == name:
            return entry
    raise SaveToolError(f"registry entry {name!r} not found")


def find_entry_by_short_name(entries: Iterable[RegEntry], short_name: str) -> RegEntry:
    entries = list(entries)
    for entry in entries:
        if entry.name == short_name:
            return entry
    candidates = [
        entry
        for entry in entries
        if entry.name.startswith(short_name + "_h")
    ]
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        raise SaveToolError(f"no registry entry matches {short_name!r}")
    names = ", ".join(entry.name for entry in candidates[:10])
    raise SaveToolError(f"registry name {short_name!r} is ambiguous: {names}")


def format_hex_value(name: str, data: bytes, width: int = 78) -> list[str]:
    """Format a Wine registry hex value, matching regedit line width."""
    prefix = f'"{_escape_reg_name(name)}"=hex:'
    tokens = [f"{byte:02x}" for byte in data]
    if not tokens:
        return [prefix]

    lines: list[str] = []
    line = prefix
    for index, token in enumerate(tokens):
        is_last = index == len(tokens) - 1
        piece = token if is_last else token + ","
        reserve = 0 if is_last else 1  # room for continuation backslash
        if len(line) + len(piece) + reserve > width and len(line) > len(prefix):
            lines.append(line + "\\")
            line = "  " + piece
        else:
            line += piece
    lines.append(line)
    return lines


def decode_ascii_null(data: bytes) -> Optional[str]:
    raw = data
    if raw.endswith(b"\x00"):
        raw = raw[:-1]
    if all(32 <= byte < 127 for byte in raw):
        return raw.decode("ascii")
    return None


# ---------------------------------------------------------------------------
# Save blob encode / decode
# ---------------------------------------------------------------------------


def decode_save_blob(data: bytes) -> dict[str, Any]:
    b64 = data.rstrip(b"\x00").strip()
    try:
        raw = base64.b64decode(b64, validate=False)
        payload = gzip.decompress(raw)
    except Exception as exc:
        raise SaveToolError(f"failed to decode NewUserData save blob: {exc}") from exc
    try:
        obj = json.loads(payload.decode("utf-8"))
    except Exception as exc:
        raise SaveToolError(f"failed to parse decoded save JSON: {exc}") from exc
    if not isinstance(obj, dict):
        raise SaveToolError("decoded save JSON is not an object")
    return obj


def encode_save_blob(obj: dict[str, Any]) -> bytes:
    """Encode JSON the same way the game stores NewUserData (base64 + gzip)."""
    payload = json.dumps(
        obj, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    compressed = gzip.compress(payload, mtime=0)
    return base64.b64encode(compressed) + b"\x00"


# ---------------------------------------------------------------------------
# Steam / Proton path detection
# ---------------------------------------------------------------------------


def _parse_library_folders(vdf_path: Path) -> list[Path]:
    try:
        text = vdf_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    paths: list[Path] = []
    for raw in re.findall(r'"path"\s+"((?:[^"\\]|\\.)*)"', text):
        cleaned = raw.replace(r"\\", "\\")
        paths.append(Path(cleaned).expanduser())
    return paths


def candidate_user_reg_paths() -> list[Path]:
    home = Path.home()
    default_roots = [
        home / ".local/share/Steam",
        home / ".steam/steam",
        home / ".steam/root",
        home / ".var/app/com.valvesoftware.Steam/.local/share/Steam",
    ]

    roots: list[Path] = []
    seen_roots: set[str] = set()

    def add_root(path: Path) -> None:
        try:
            resolved = path.expanduser().resolve()
        except OSError:
            resolved = path.expanduser()
        key = str(resolved)
        if key not in seen_roots:
            seen_roots.add(key)
            roots.append(resolved)

    for root in default_roots:
        if root.exists():
            add_root(root)

    # Expand Steam libraries listed in libraryfolders.vdf.
    for root in list(roots):
        for vdf in (root / "steamapps/libraryfolders.vdf",):
            if vdf.is_file():
                for library in _parse_library_folders(vdf):
                    if library.exists():
                        add_root(library)

    # Optional override: path to the compatdata/2897580 directory or prefix.
    env_compat = os.environ.get("STEAM_COMPAT_DATA_PATH")
    if env_compat:
        env_path = Path(env_compat).expanduser()
        for candidate in (env_path / "pfx/user.reg", env_path / "user.reg"):
            if candidate.is_file():
                return [candidate.resolve()]
        if env_path.name == APP_ID or (env_path / "pfx").is_dir():
            add_root(
                env_path.parent.parent.parent
                if env_path.name == APP_ID
                else env_path.parent
            )

    candidates: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        reg = root / "steamapps" / "compatdata" / APP_ID / "pfx" / "user.reg"
        key = str(reg)
        if reg.is_file() and key not in seen:
            seen.add(key)
            candidates.append(reg)
    return candidates


def user_reg_has_game_section(path: Path) -> bool:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return REG_SECTION_LINE in text


def find_user_reg(explicit: Optional[str] = None) -> Path:
    if explicit:
        path = Path(explicit).expanduser()
        if not path.is_file():
            raise SaveToolError(f"user.reg not found: {path}")
        return path

    candidates = candidate_user_reg_paths()
    matching = [path for path in candidates if user_reg_has_game_section(path)]
    pool = matching or candidates
    if not pool:
        raise SaveToolError(
            "could not find a Proton/Wine user.reg for Idle Hero TD "
            f"(Steam App ID {APP_ID}). Use --reg /path/to/user.reg."
        )
    # Prefer the most recently updated file if multiple libraries have one.
    if matching:
        pool.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return pool[0]


# ---------------------------------------------------------------------------
# Output formatters
# ---------------------------------------------------------------------------


def format_readable_registry(
    entries: list[RegEntry], patterns: list[str]
) -> str:
    lines = [
        "HKEY_CURRENT_USER\\Software\\Swell Games LLC\\IdleHeroTD",
        "=" * 100,
    ]
    for entry in entries:
        lines.append(obfuscate_registry_name(entry.name, patterns))
        obfuscated = matches_any(entry.name, patterns)
        if entry.kind == "dword":
            lines.append(f"    type: REG_DWORD  size: 0x{entry.dword:08x}")
            value = placeholder_for(entry.name) if obfuscated else str(entry.dword)
            lines.append(f"    value: {value}")
        elif entry.kind == "hex":
            data = entry.data or b""
            lines.append(f"    type: REG_BINARY  size: {len(data)} bytes")
            if entry.name == NEW_USER_DATA_NAME:
                if patterns:
                    lines.append(
                        "    value: '<obfuscated save blob; see save_decoded.json>'"
                    )
                else:
                    lines.append(
                        "    value: '<binary save data omitted; see save_decoded.json>'"
                    )
            elif obfuscated:
                lines.append(f"    value: '{placeholder_for(entry.name)}'")
            else:
                as_text = decode_ascii_null(data)
                if as_text is not None:
                    lines.append(f"    value: '{as_text}'")
                else:
                    preview = data[:64].hex()
                    suffix = "..." if len(data) > 64 else ""
                    lines.append(f"    value: '{preview}{suffix}'")
        elif entry.kind == "str":
            value = (
                f'"{placeholder_for(entry.name)}"' if obfuscated else entry.raw
            )
            lines.append("    type: REG_SZ")
            lines.append(f"    value: {value}")
        else:
            lines.append("    type: OTHER")
            value = placeholder_for(entry.name) if obfuscated else entry.raw
            lines.append(f"    value: {value}")
    return "\n".join(lines) + "\n"


def format_windows_reg(entries: list[RegEntry], patterns: list[str]) -> str:
    lines = [
        "Windows Registry Editor Version 5.00",
        "",
        f"[{REG_KEY_WINDOWS}]",
    ]
    for entry in entries:
        obfuscated = matches_any(entry.name, patterns)
        output_name = obfuscate_registry_name(entry.name, patterns)
        if entry.kind == "dword":
            if obfuscated:
                lines.append(
                    f'"{_escape_reg_name(output_name)}"=dword:00000000'
                )
            else:
                lines.append(
                    f'"{_escape_reg_name(output_name)}"=dword:{entry.dword:08x}'
                )
        elif entry.kind == "hex":
            data = entry.data or b""
            if entry.name == NEW_USER_DATA_NAME and patterns:
                # Keep NewUserData as a valid base64+gzip JSON save, but with
                # identity fields replaced by safe placeholders so importers
                # can still decode it.
                obfuscated_save = obfuscate_json(
                    decode_save_blob(data), patterns
                )
                data = encode_save_blob(obfuscated_save)
            elif obfuscated:
                data = placeholder_for(entry.name).encode("utf-8") + b"\x00"
            lines.extend(format_hex_value(output_name, data))
        elif entry.kind == "str":
            if obfuscated:
                lines.append(
                    f'"{_escape_reg_name(output_name)}"="{placeholder_for(entry.name)}"'
                )
            else:
                lines.append(
                    f'"{_escape_reg_name(output_name)}"={entry.raw}'
                )
        else:
            if obfuscated:
                data = placeholder_for(entry.name).encode("utf-8") + b"\x00"
                lines.extend(format_hex_value(output_name, data))
            else:
                lines.append(
                    f'"{_escape_reg_name(output_name)}"={entry.raw}'
                )
    return "\r\n".join(lines) + "\r\n"


def write_private_bytes(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(content)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def write_private_file(path: Path, content: str) -> None:
    write_private_bytes(path, content.encode("utf-8"))


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def _load_registry(reg_path: Path) -> list[RegEntry]:
    lines = split_lines(read_text(reg_path))
    return parse_registry_entries(lines)


def cmd_path(args: argparse.Namespace) -> int:
    if args.all:
        candidates = candidate_user_reg_paths()
        if not candidates:
            raise SaveToolError(
                "no Proton/Wine user.reg candidates found for Idle Hero TD"
            )
        for candidate in candidates:
            marker = " (contains IdleHeroTD key)" if user_reg_has_game_section(candidate) else ""
            print(f"{candidate}{marker}")
        return 0
    print(find_user_reg(getattr(args, "reg", None)))
    return 0


def perform_extract(
    reg_path: Path,
    patterns: list[str],
    out_dir: Path,
    compact: bool = False,
) -> tuple[Path, Path, Path]:
    entries = _load_registry(reg_path)
    save_entry = get_entry(entries, NEW_USER_DATA_NAME)
    save_obj = decode_save_blob(save_entry.data or b"")
    exported = obfuscate_json(save_obj, patterns)

    out_dir = Path(out_dir).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)

    json_path = out_dir / "save_decoded.json"
    readable_path = out_dir / "IdleHeroTD-key-readable.txt"
    reg_export_path = out_dir / "IdleHeroTD-HKCU.reg"

    indent = None if compact else 2
    separators = (",", ":") if compact else None
    json_text = json.dumps(
        exported, ensure_ascii=False, indent=indent, separators=separators
    )
    write_private_file(json_path, json_text + "\n")
    write_private_file(
        readable_path, format_readable_registry(entries, patterns)
    )
    reg_text = format_windows_reg(entries, patterns)
    write_private_bytes(
        reg_export_path,
        b"\xff\xfe" + reg_text.encode("utf-16-le"),
    )
    return json_path, readable_path, reg_export_path


def cmd_extract(args: argparse.Namespace) -> int:
    reg_path = find_user_reg(args.reg)
    patterns = resolve_obfuscation(args.obfuscate, args.no_obfuscate)
    json_path, readable_path, reg_export_path = perform_extract(
        reg_path, patterns, Path(args.out), compact=args.compact
    )

    mode = (
        "obfuscated (" + ",".join(patterns) + ")"
        if patterns
        else "raw identity (obfuscation disabled)"
    )
    print(f"Registry: {reg_path}")
    print(f"Identity handling: {mode}")
    print(f"Wrote {json_path}")
    print(f"Wrote {readable_path}")
    print(f"Wrote {reg_export_path}")
    if patterns:
        print(
            "Note: known identity-named fields are obfuscated with safe "
            "placeholders by default (best-effort; review before sharing). "
            "The .reg keeps a valid simulation save in NewUserData."
        )
    return 0


def cmd_default(args: argparse.Namespace) -> int:
    """One-command default extraction for non-technical users."""
    reg_path = find_user_reg(args.reg)
    patterns = resolve_obfuscation(["identity"], False)
    out_dir = Path(args.out).expanduser()
    json_path, readable_path, reg_export_path = perform_extract(
        reg_path, patterns, out_dir
    )
    print(f"Found Idle Hero TD save: {reg_path}")
    print(
        "Known identity fields are obfuscated automatically "
        "(best-effort; review before sharing)."
    )
    print(f"Saved files to: {out_dir}")
    print(f"  - {json_path.name}")
    print(f"  - {readable_path.name}")
    print(f"  - {reg_export_path.name}")
    print("Done! No save files were changed.")
    return 0


def cmd_info(args: argparse.Namespace) -> int:
    reg_path = find_user_reg(args.reg)
    patterns = resolve_obfuscation(args.obfuscate, args.no_obfuscate)
    entries = _load_registry(reg_path)
    save_entry = get_entry(entries, NEW_USER_DATA_NAME)
    save_obj = decode_save_blob(save_entry.data or b"")

    print(f"Game: {GAME_TITLE} (App ID {APP_ID})")
    print(f"Registry: {reg_path}")
    print(
        "Identity handling: "
        + (
            "obfuscated (" + ",".join(patterns) + ")"
            if patterns
            else "raw identity (obfuscation disabled)"
        )
    )
    for short_name in ("HighestWave", "Prestiges", "MoneySpent", "TimePlayed"):
        try:
            entry = find_entry_by_short_name(entries, short_name)
            if entry.kind == "dword":
                print(f"{short_name}: {entry.dword}")
        except SaveToolError:
            pass
    print(f"Decoded save top-level keys: {len(save_obj)}")
    for field in ("playerName", "onMapNum", "lastTimePlayed"):
        if field in save_obj:
            if matches_any(field, patterns):
                shown: Any = placeholder_for(field)
            else:
                shown = save_obj[field]
            print(f"{field}: {shown}")
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def add_common_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--reg",
        metavar="PATH",
        help="Path to Proton/Wine user.reg (auto-detected if omitted)",
    )
    parser.add_argument(
        "--obfuscate",
        action="append",
        metavar="FIELDS",
        help=(
            "Comma-separated field names/globs or preset(s) to obfuscate "
            "(default: identity). Use 'none' to disable."
        ),
    )
    parser.add_argument(
        "--no-obfuscate",
        action="store_true",
        help="Explicitly opt out of obfuscation and export raw values",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="idlehero_save.py",
        description=(
            f"{GAME_TITLE} (Steam App ID {APP_ID}) read-only Linux/Proton "
            "save registry extractor for inspection and simulation."
        ),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    default_parser = subparsers.add_parser(
        "default",
        help="Default export (obfuscated, read-only, recommended)",
    )
    default_parser.add_argument(
        "--reg", metavar="PATH", help="Override user.reg path"
    )
    default_parser.add_argument(
        "--out",
        default=str(Path.home() / "idle-hero-td-save"),
        metavar="DIR",
        help="Output directory (default: ~/idle-hero-td-save)",
    )
    default_parser.set_defaults(func=cmd_default)

    path_parser = subparsers.add_parser(
        "path", help="Print the detected Proton/Wine user.reg path"
    )
    path_parser.add_argument(
        "--reg", metavar="PATH", help="Override user.reg path"
    )
    path_parser.add_argument(
        "--all", action="store_true", help="List all detected candidates"
    )
    path_parser.set_defaults(func=cmd_path)

    extract_parser = subparsers.add_parser(
        "extract",
        help="Extract readable registry data and decoded save JSON",
    )
    add_common_options(extract_parser)
    extract_parser.add_argument(
        "--out",
        default=".",
        metavar="DIR",
        help="Output directory (default: current directory)",
    )
    extract_parser.add_argument(
        "--compact", action="store_true", help="Write compact JSON instead of pretty JSON"
    )
    extract_parser.set_defaults(func=cmd_extract)

    info_parser = subparsers.add_parser(
        "info", help="Show save/registry summary with obfuscation applied"
    )
    add_common_options(info_parser)
    info_parser.set_defaults(func=cmd_info)

    return parser


def main(argv: Optional[list[str]] = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    if not argv:
        argv = ["default"]
    elif argv[0].startswith("-") and argv[0] not in ("-h", "--help"):
        if any(
            arg in ("--no-obfuscate", "--obfuscate")
            or arg.startswith("--obfuscate=")
            for arg in argv
        ):
            print(
                "error: obfuscation cannot be disabled in default mode; "
                "use 'extract --no-obfuscate' explicitly to opt out.",
                file=sys.stderr,
            )
            return 2
        argv = ["default", *argv]
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except SaveToolError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
