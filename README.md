# Idle Hero TD — Read-Only Linux Save Registry Extractor

A small, dependency-free Python tool for **reading** the **Idle Hero TD**
(Steam App ID `2897580`) save data stored in a Linux Steam/Proton Wine registry
file (`user.reg`).

It is intentionally **read-only**: it extracts data for inspection, analysis,
and simulation, and never modifies `user.reg` or the game save.

## Default usage (recommended)

If you just want to read/export your Idle Hero TD save without learning flags,
make the script executable once and run it with no arguments:

```bash
chmod +x idlehero_save.py
./idlehero_save.py
```

This is the same as running the `default` command:

```bash
./idlehero_save.py default
```

It automatically finds the save, obfuscates identity fields, and writes the
read-only exports to `~/idle-hero-td-save/`. It never modifies the game save and
works even while the game is running.

If auto-detection fails, tell it where `user.reg` is:

```bash
./idlehero_save.py default --reg /path/to/user.reg
```

## Features

- Auto-detects the game's Proton prefix `user.reg` across Steam libraries
  (including secondary libraries listed in `libraryfolders.vdf`).
- Extracts the `HKCU\Software\Swell Games LLC\IdleHeroTD` registry key into
  readable text, a `.reg` export, and decoded JSON.
- Decodes `NewUserData_h991587992` (base64 + gzip + Unity JSON).
- **Obfuscates identity-bearing fields by default** so exported data can be
  inspected or shared for simulation without exposing account/session
  identifiers. Obfuscation is opt-out only via an explicit argument.

## For simulator / optimizer developers

If you maintain a website or tool that accepts Idle Hero TD save exports, see
[NOTE_FOR_SIMULATOR_DEVELOPERS.md](NOTE_FOR_SIMULATOR_DEVELOPERS.md) for the
integration format, the reason the registry key must be extracted, and why
identity obfuscation is enabled by default.

## Registry path

On Linux/Proton the live save lives at:

```text
<SteamLibrary>/steamapps/compatdata/2897580/pfx/user.reg
```

`<SteamLibrary>` is usually one of:

```text
~/.local/share/Steam
~/.steam/steam
```

or a custom Steam library folder listed in `steamapps/libraryfolders.vdf`.

The tool locates this automatically; run:

```bash
./idlehero_save.py path
```

Or point it at a file manually:

```bash
./idlehero_save.py path --reg /path/to/SteamLibrary/steamapps/compatdata/2897580/pfx/user.reg
```

## Requirements

- Linux
- Python 3.9+ (standard library only)
- Steam/Proton installation of **Idle Hero TD**

## Usage

### Show the detected save location

```bash
./idlehero_save.py path
./idlehero_save.py path --all
```

### Extract/read the save

```bash
./idlehero_save.py extract --out ~/idle-hero-td-save
```

This writes three read-only export files into the output directory
(permissions `0600`):

- `save_decoded.json` — decoded save JSON for inspection/simulation
  (identity fields obfuscated by default)
- `IdleHeroTD-key-readable.txt` — human-readable registry key dump
  (identity obfuscated by default)
- `IdleHeroTD-HKCU.reg` — Windows registry export
  (identity obfuscated by default)

The live `user.reg` is never modified.

### Obfuscation (on by default)

Identity obfuscation is **enabled by default** using the `identity` preset:
player name/ID, session tokens, Unity cloud/session/installation IDs, device
identifier, account/email-like fields. Matching values are replaced with safe,
importer-friendly placeholders such as `OBFUSCATED_playerName` (ASCII letters,
digits and underscores only). Types are preserved where possible (for example,
an obfuscated number becomes `0`).

Obfuscation is **best-effort** and matches known field names. Identity data
stored under an unusual key name or inside an unrelated free-form string may
not be detected. Review exports before sharing them.

This reduces the risk of leaking account data when using exported data with
third-party tools/sites or sharing it for simulation.

You only need an argument to customize or explicitly opt out:

```bash
# Default: obfuscate identity fields
./idlehero_save.py extract --out ./out

# Customize which fields/patterns to obfuscate (comma-separated names or globs)
./idlehero_save.py extract --out ./out --obfuscate "identity,resGold"
./idlehero_save.py extract --out ./out --obfuscate "playerName,lastDeviceIdentifier"

# Explicitly opt out and export raw values (NOT recommended)
./idlehero_save.py extract --out ./out --no-obfuscate
./idlehero_save.py extract --out ./out --obfuscate none
```

Presets accepted by `--obfuscate` (repeatable, comma-separated):

- `identity` (default) — account/identity identifiers
- `all` — everything (wildcard)
- `none` / `off` / `raw` — disable obfuscation
- any field name or glob, e.g. `playerName`, `resGold`, `*session*`

`--no-obfuscate` is the explicit opt-out flag. When obfuscation is active, the
`NewUserData` value in `IdleHeroTD-HKCU.reg` is re-encoded from the obfuscated
JSON (still valid base64 + gzip). This keeps the `.reg` usable for simulation
and compatible web importers while replacing known identity values with
placeholders. UUIDs in registry entry names are hidden as well.

Keep any `--no-obfuscate` output private: it contains session tokens and
account/device identifiers.

### Show summary

```bash
./idlehero_save.py info
./idlehero_save.py info --no-obfuscate
```

## Notes

- The save is encoded as `base64(gzip(JSON))` inside the registry value
  `NewUserData_h991587992`.
- This repository intentionally provides read-only extraction only.
- Obfuscation is on by default to prevent accidental account/identity leakage.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

## License

MIT
