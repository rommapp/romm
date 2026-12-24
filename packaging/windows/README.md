# RomM for Windows (WSL2)

A Windows installer that runs the stock RomM image as a WSL2 distro, so there's no Docker Desktop and no compose file to manage.

## How it works

```mermaid
flowchart LR
    subgraph Windows
        inst[RomM-Setup.exe] --> ps[RomM.ps1]
        menu[Start menu / sign-in shortcut] --> ps
        lib[("D:\Games\ROMs")]
        env["%LOCALAPPDATA%\RomM\romm.env"]
    end
    subgraph wsl["WSL2 distro: RomM"]
        launcher[romm-wsl] --> db[(MariaDB)]
        launcher --> init["romm-init (nginx, gunicorn, valkey, rq)"]
        mount["/romm/library"]
    end
    ps -- "wsl --import / wsl -d RomM" --> launcher
    env -. read at boot .-> launcher
    lib -. bind mount .-> mount
    browser[Browser] -- "localhost:8080" --> init
```

- `Dockerfile` builds on `rommapp/romm` and adds MariaDB plus the `romm-wsl` launcher. `build-rootfs.sh` exports it as a tarball for `wsl --import` and writes the matching versioned script.
- `release-notes.sh` renders `release-notes.md.tmpl` into a release body.
- `rootfs/romm-wsl.sh` runs in the foreground inside the distro. It generates secrets on first boot, starts MariaDB on 127.0.0.1, bind-mounts the Windows library folder at `/romm/library`, and then runs the image's normal entrypoint with RomM's s6-overlay init, copied to `/usr/local/bin/romm-init` because WSL mounts its own init binary over `/init`. s6-overlay only runs as PID 1, which WSL's init holds, so the launcher starts it in its own PID namespace with `unshare`. On every boot it also runs `mariadb-upgrade`, since an upgrade can restore a database written by an older MariaDB.
- `RomM.ps1` is the Windows-side manager, with the commands `install`, `start`, `stop`, `restart`, `open`, `status`, `logs`, `upgrade`, `uninstall`, `enable-lan` and `disable-lan`. `start` keeps a hidden `wsl.exe` attached to the launcher, because WSL shuts a distro down once nothing is attached to it.
- `romm.iss` is the Inno Setup installer. It checks for WSL, asks for the library folder and port, and adds Start menu entries, an optional sign-in shortcut and optional LAN access. When an existing install is found, it runs `upgrade` instead of `install`.

All of RomM's state (database, covers, saves, states, config, secrets) lives in the distro's virtual disk at `%LOCALAPPDATA%\RomM\wsl`. `upgrade` and `uninstall -KeepData` tar that state to `%LOCALAPPDATA%\RomM\state-backup.tar`, and the next `install` restores it. The ROM library is only mounted, so RomM never copies or moves it.

## Releases

Every published RomM release gets `RomM-Setup-<version>.exe`, `RomM-<version>.ps1` and `romm-wsl-<version>.tar.gz` attached, plus a "Windows (WSL2)" section in its notes with install and upgrade steps. `.github/workflows/windows-wsl.yml` does this: `build.yml` calls it once the release image is pushed. It builds the rootfs and script from that image's digest on Linux, builds the installer with Inno Setup on a Windows runner, then attests and uploads all three. To backfill an existing release, run the workflow by hand with the release tag.

The files carry the version because each script only works with the rootfs it was built with. `build-rootfs.sh` stamps the version into the script, which then defaults `-Rootfs` to the matching tarball in its own folder, and `status` shows both versions. The section in the notes sits between `romm-windows` markers, so a rerun replaces it rather than adding a second copy.

## Building

On any machine with Docker:

```bash
packaging/windows/build-rootfs.sh                             # rommapp/romm:5.5.2, version "dev"
packaging/windows/build-rootfs.sh rommapp/romm:5.5.2 5.5.2    # writes dist/RomM-5.5.2.ps1 and dist/romm-wsl-5.5.2.tar.gz
```

Then on Windows, with [Inno Setup 6](https://jrsoftware.org/isinfo.php), from `packaging\windows`:

```powershell
iscc /DAppVersion=5.5.2 romm.iss   # writes dist\RomM-Setup-5.5.2.exe
```

To try it without the installer:

```powershell
wsl --install --no-distribution   # once, as administrator, then reboot
.\dist\RomM-dev.ps1 install -Library 'D:\Games\ROMs'
.\dist\RomM-dev.ps1 open
```

## Settings

RomM listens on port 8080 by default, which other apps (qBittorrent's Web UI, for one) also use. Pick another with `.\RomM.ps1 install -Port 8090`, or change `ROMM_PORT` in `romm.env` and restart.

`RomM.ps1` runs under both Windows PowerShell 5.1 (`powershell`) and PowerShell 7 (`pwsh`).

`%LOCALAPPDATA%\RomM\romm.env` accepts any RomM [environment variable](https://docs.romm.app/latest/Getting-Started/Environment-Variables/) (metadata API keys, `SCAN_WORKERS`, and so on). Run `.\RomM.ps1 restart` after editing it. The launcher sets `DB_*` and the secrets itself.

## LAN access

WSL2 only forwards `localhost` by default. `.\RomM.ps1 enable-lan` (or the installer's network option) makes RomM reachable from other devices:

- It sets `networkingMode=mirrored` in `%USERPROFILE%\.wslconfig`, so WSL shares the Windows network interfaces. This needs Windows 11 22H2 or later, and applies to every WSL distro, not only RomM.
- It adds a Hyper-V firewall rule named `RomM-LAN` for RomM's port, which needs admin rights, so Windows shows a UAC prompt.
- It restarts WSL to apply the change, which stops any other running distro.

`disable-lan` removes the rule and puts back the previous `networkingMode`. `uninstall` does the same. If you change `ROMM_PORT` afterwards, run `enable-lan` again to move the rule to the new port.

In mirrored mode the distro also shares `localhost` ports with Windows, so MariaDB (3306), valkey (6379) and gunicorn (5000) inside the distro conflict with Windows programs already on those ports.

## Known limitations

- **Requires WSL2**: Windows 10 2004+ or Windows 11, with virtualization enabled. The installer can't enable WSL by itself, because that needs admin rights and a reboot.
- **LAN access on Windows 10**: mirrored networking needs Windows 11 22H2+. On Windows 10, reaching RomM from other devices needs a `netsh interface portproxy` rule to the distro's address, which changes on every boot.
- **Unsigned installer**: `RomM-Setup-<version>.exe` isn't code-signed, so SmartScreen warns before running it.
- **Scan speed**: WSL reads files on Windows drives (`/mnt/<drive>`) through 9P, so scanning and hashing are slower than on native Linux.
- **No rescan on change**: inotify doesn't fire for changes made from Windows, so `ENABLE_RESCAN_ON_FILESYSTEM_CHANGE` does nothing. Use scheduled rescans instead.
- **Per user**: a WSL distro belongs to one Windows user and runs only while that user is signed in. There's no headless service mode.
- **x64 only**: the build exports the `linux/amd64` image.
