# Note for the Simulator Website Dev

Place this in the **IMPORT CLOUDSAVE · NO EXE** dialog, after the Windows and
macOS instructions:

> **Linux / Steam Deck:** Run the read-only
> [Idle Hero TD Save Registry Extractor](https://github.com/nezor-dev/idle-hero-td-save-reg)
> (`./idlehero_save.py`) to create a safe, importable `IdleHeroTD-HKCU.reg`.
> It reads the save from
> `<SteamLibrary>/steamapps/compatdata/2897580/pfx/user.reg` and replaces
> account/session identifiers with safe placeholders by default. The game save
> is stored in the Unity PlayerPrefs registry key
> `HKCU\Software\Swell Games LLC\IdleHeroTD` as `NewUserData_h991587992`
> (hex → base64 → gzip → JSON), which a browser cannot read from the local
> filesystem. The tool never modifies the save; keep parsing local in the
> browser.

Repository: https://github.com/nezor-dev/idle-hero-td-save-reg
