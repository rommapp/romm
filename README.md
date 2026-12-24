<!-- trunk-ignore-all(markdownlint/MD033) -->
<!-- trunk-ignore(markdownlint/MD041) -->
<div align="center">
  <img src=".github/resources/isotipo.png" height="180px" width="auto" alt="romm logo">

  <h3 style="font-size: 25px;">
    A beautiful, powerful, self-hosted ROM manager and player.
  </h3>
</div>

<div align="center">
  <div dir="auto">
    <a href="https://trendshift.io/repositories/14133?utm_source=repository-badge&amp;utm_medium=badge&amp;utm_campaign=badge-repository-14133" target="_blank" rel="noopener noreferrer"><img src=".github/resources/trendshift-badge.svg" alt="Trendshift" width="250" height="58"/></a>
    <a href="https://news.ycombinator.com/item?id=44247964" target="_blank" rel="noopener noreferrer"><img src=".github/resources/hackernews-badge.svg" width="250px" alt="hackernews badge"></a>
    <br />
    <a href="https://selfh.st/survey/2026-results/#favorite-software" target="_blank" rel="noopener noreferrer"><img src=".github/resources/selfhst-badge.svg" width="250px" alt="selfh.st badge"></a>
    <a href="https://discord.gg/invite/romm" target="_blank" rel="noopener noreferrer"><img src=".github/resources/discord-badge.svg" alt="Discord" width="250" height="58"/></a>
  </div>
</div>

# Overview

Scan, enrich, browse and play your ROM collection from one beautiful and free self-hosted app. It pulls metadata from 10+ providers, syncs saves across your devices, and supports over 400 platforms. RomM is a must-have for anyone who plays on emulators.

<p align="center">
  <a href="https://demo.romm.app/" target="_blank" rel="noopener noreferrer"><img src=".github/resources/screenshots/preview.gif" alt="Browsing a library and playing a game in RomM" width="1000" /></a>
</p>

## Features

- Play in your browser with [EmulatorJS][docs-emulatorjs] and [RuffleRS][docs-rufflers], no setup required
- Keep [saves and states][docs-saves] in sync across your devices, with conflict resolution
- Scan and enrich your library with metadata from [IGDB][igdb-api], [Screenscraper][screenscraper-api], [LaunchBox][launchbox-api] and [MobyGames][mobygames-api]
- Fetch custom artwork from [SteamGridDB][steamgriddb-api] and track your achievements from [Retroachievements][retroachievements-api]
- Get metadata for [400+ platforms][docs-supported-platforms], and manage multi-disk games, DLCs, mods, hacks and manuals
- Apply romhacks and translations on the fly with the built-in [ROM patcher][docs-rom-patcher]
- Share your library with granular [per-user permissions][docs-users-and-roles] and [OIDC single sign-on][docs-oidc]
- Use the official apps for [Playnite][playnite-app], [Android][argosy-launcher] and [custom firmwares][grout]
- Free forever: AGPL-3.0, no tracking, no paid features, and total control of your data

## Installation

The easiest way to start is with the [Quick Start Guide][docs-quick-start-guide] in the docs. If you're having trouble with setup, please review the page for [troubleshooting steps][docs-troubleshooting].

Prefer a hosted install to setting everything up yourself?

<div align="center">
  <table>
    <tr>
      <td align="center">
        <a href="https://www.hostg.xyz/aff_c?offer_id=815&amp;aff_id=243561&amp;url_id=6779" target="_blank" rel="noopener noreferrer"><img src=".github/resources/hostinger-badge.svg" alt="Deploy on Hostinger" width="250" height="58" /></a>
        <br />Starting at <b>$6.49/mo</b> · <a href="https://docs.romm.app/latest/install/hostinger/">Setup guide</a>
      </td>
      <td align="center">
        <a href="https://corehost.io/p/romm" target="_blank" rel="noopener noreferrer"><img src=".github/resources/corehost-badge.svg" alt="Deploy on CoreHost" width="250" height="58" /></a>
        <br />Starting at <b>$2.30/mo</b> · <a href="https://docs.romm.app/latest/install/corehost/">Setup guide</a>
      </td>
    </tr>
  </table>
</div>

<sub><i>Hostinger and CoreHost handle deployment and infrastructure support for these installs. Prices are indicative and may not reflect current offerings. Both send a share of the revenue back to us, which helps fund the project.</i></sub>

## Official apps

### <a href="https://github.com/rommapp/playnite-plugin"><img src=".github/resources/screenshots/app-playnite.webp" width="420" align="left" alt="Playnite library" /></a><a href="https://github.com/rommapp/playnite-plugin"><img src=".github/resources/playnite-logo.svg" height="28" align="top" alt="Playnite logo" /></a> Playnite plugin

Effortlessly integrate your retro game collection into [Playnite](https://playnite.link/), the open-source game library manager that provides a unified interface for all of your games on PC.

`Windows` `Desktop` `QR pairing`

<a href="https://github.com/rommapp/playnite-plugin?tab=readme-ov-file#installation"><img src=".github/resources/playnite-install-button.svg" width="134" height="38" align="middle" alt="Install" /></a>&nbsp;&nbsp;<sub>by <a href="https://github.com/gantoine">@gantoine</a></sub>

<br clear="left" />

### <a href="https://github.com/rommapp/argosy-launcher"><img src=".github/resources/screenshots/app-argosy.webp" width="420" align="left" alt="Argosy library" /></a><a href="https://github.com/rommapp/argosy-launcher"><img src=".github/resources/argosy-logo.svg" height="28" align="top" alt="Argosy logo" /></a> Argosy

Sync your library, download games on demand and track your achievements, from a gamepad-first interface designed for Anbernic, Retroid Pocket, Odin, and similar devices.

`Android` `Handhelds` `QR pairing` `Save sync`

<a href="https://github.com/rommapp/argosy-launcher/releases/latest/"><img src=".github/resources/argosy-download-button.svg" width="134" height="38" align="middle" alt="Download" /></a>&nbsp;&nbsp;<sub>by <a href="https://github.com/tmgast">@tmgast</a></sub>

<br clear="left" />

### <a href="https://github.com/rommapp/grout"><img src=".github/resources/screenshots/app-grout.webp" width="420" align="left" alt="Grout multi-select" /></a><a href="https://github.com/rommapp/grout"><img src=".github/resources/grout-logo.svg" height="28" align="top" alt="Grout logo" /></a> Grout

A lightweight client for your favorite handheld custom firmwares*. Download games, box art and BIOS files wirelessly, and sync your saves automatically as you play.

`Linux` `Handhelds` `Save sync`

<a href="https://grout.romm.app/getting-started/"><img src=".github/resources/grout-quick-start-button.svg" width="134" height="38" align="middle" alt="Quick start" /></a>&nbsp;&nbsp;<sub>by <a href="https://github.com/BrandonKowalski">@BrandonKowalski</a></sub>

<sub><i>*Supports Allium, Batocera, Knulli, MinUI, muOS, NextUI, Onion, ROCKNIX, Spruce and TrimUI.</i></sub>

## Community

Here are some cool projects maintained by members of our community. Please note that our team does not regularly review their source code.

### TV and Mobile

- [Cannoli][cannoli]: Opinionated Android frontend with built-in libretro cores by [@CannoliHQ](https://github.com/CannoliHQ)
- [iiSU][iisu]: Visuals-first Android launcher designed for handhelds (currently in alpha) by [@iisu-network](https://github.com/iisu-network)
- [Manic EMU][manicemu]: All-in-one iOS emulator with a sleek UI and smooth gameplay by [@Manic-EMU](https://github.com/Manic-EMU)
- [R-Shop][r-shop]: Controller-first game manager for Android handhelds and TVs by [@AverageConsumer](https://github.com/AverageConsumer)
- [romm-ios-app][romm-ios-app]: Native iOS app by [@ilyas-hallak](https://github.com/ilyas-hallak)
- [RomMMobile][rommmobile]: Android app that downloads games into your existing frontend's folders by [@pippopapera](https://github.com/pippopapera)
- [RomMulus][rommulus]: Android TV app with built-in emulator cores and save sync by [@DEV-DUFORD](https://github.com/DEV-DUFORD)
- [ZNeko Launcher][zneko-launcher]: Android launcher to manage, discover and play games across devices by [@zneko-org](https://github.com/zneko-org)

### Desktop

- [Freegosy][freegosy]: Cross-platform game manager with save sync by [@abduznik1](https://gitlab.com/abduznik1)
- [LaunchBox RomM Plugin][launchbox-romm-plugin]: Plugin to import, install and uninstall games from a RomM server in LaunchBox by [@phscezario](https://github.com/phscezario)
- [NeoStation][neostation-frontend]: Multiplatform emulation frontend by [@misobadev](https://github.com/misobadev)
- [Omakade][omakade]: Beautiful, local-first game library built for Omarchy by [@btsouth](https://github.com/btsouth)
- [RetroBat][retrobat]: Windows emulation frontend with EmulationStation, RetroArch, and standalone emulators by [@RetroBat-Official](https://github.com/RetroBat-Official)
- [RetroVault][retrovault]: Native macOS library and player by [@kennethreitz](https://github.com/kennethreitz)
- [romm-client][romm-client]: Desktop client by [@chaun14](https://github.com/chaun14)
- [romm-o-cera][romm-o-cera]: Python tool that pulls files from your RomM instance into Batocera by [@fraygox](https://github.com/fraygox)
- [RomMArcade][rommarcade]: Game launcher for Windows, macOS, Linux and Android with save sync and a Big Picture mode by [@jkoehler11](https://github.com/jkoehler11)
- [RomMate][rommate]: Desktop app for browsing your collection by [@brenoprata10](https://github.com/brenoprata10)
- [RomP][romp]: Desktop player for Windows, macOS and Linux that runs each game in its own sandbox by [@RompEmu](https://github.com/RompEmu)
- [Vermouth][vermouth]: KDE-first native Linux launcher for Windows, Steam, GOG and retro games by [@dekomote](https://github.com/dekomote)

### Handhelds

- [ChaOS][chaos]: Custom firmware for the TrimUI Brick with shaders, PortMaster, and RomM by [@SkyWalker541](https://github.com/SkyWalker541)
- [decky-emudeck-romm][decky-emudeck-romm]: Decky plugin that syncs games from RomM into your EmuDeck library by [@chenasraf](https://github.com/chenasraf)
- [Gameflow Deck][gameflow-deck]: Controller-first frontend for handhelds by [@simeonradivoev](https://github.com/simeonradivoev)
- [KONSORU][konsoru]: Home screen launcher for the AYN Thor with a themed UI per console by [@FabianZettl](https://github.com/FabianZettl)
- [romm3ds][romm3ds]: Save-sync manager for Nintendo 3DS by [@owenlejeune](https://github.com/owenlejeune)
- [RomMix][rommix]: Big Picture-style frontend for Linux and Steam Deck by [@leclercb](https://github.com/leclercb)
- [Tender][romm-tender]: Decky Loader plugin with library and save sync for Steam Deck by [@danielcopper](https://github.com/danielcopper)
- [unifideck][unifideck]: Decky Loader plugin that unifies Steam, Epic, GOG and other libraries on Steam Deck by [@mubaraknumann](https://github.com/mubaraknumann)
- [Vita RomM][vita-romm]: PS Vita homebrew client for browsing and downloading games by [@denkacn](https://github.com/denkacn)

### Consoles

- [cabinetos][cabinetos]: Bazzite-based games console for your TV that plays your whole library from your own RomM server with a controller by [@MMagTech](https://github.com/MMagTech)
- [RommDeck][rommdeck]: Steam Deck client with game downloads, bi-directional save sync, and emulator profiles by [@s0liton](https://github.com/s0liton)
- [RommPS][rommps]: Client for jailbroken PS5s with game downloads and save sync by [@s0liton](https://github.com/s0liton)
- [SwitchRomM][switchromm]: Homebrew Switch client for browsing and downloading from your RomM server by [@Shalasere](https://github.com/Shalasere)

### Sync

- [RetroArch Sync][romm-retroarch-sync]: Syncs your RetroArch library with RomM by [@Covin90](https://github.com/Covin90)
- [Syncthing sync][syncthing-sync]: Docker service that pushes a Syncthing library to RomM by [@amn-96](https://github.com/amn-96)

### Integrations

- [GGRequestz][ggrequestz]: Game discovery and request tool by [@XTREEMMAK](https://github.com/XTREEMMAK)
- [JellyEmu][jellyemu]: Jellyfin plugin that adds game support by [@Jellyfin-PG](https://github.com/Jellyfin-PG)
- [Moonfin Plugin][plugin]: Server plugin connecting Moonfin clients to your RomM library by [@Moonfin-Client](https://github.com/Moonfin-Client)
- [Punktfunk][punktfunk]: Self-hosted game streaming host that plays your RomM library on your TV, phone, tablet or PC by [@punktfunk](https://github.com/punktfunk)
- [romm-comm][romm-comm-discord-bot]: Discord bot by [@idio-sync](https://github.com/idio-sync)
- [Wizarr][wizarr]: Automatic user invitations for Plex, Jellyfin, RomM and other media servers by [@wizarrrr](https://github.com/wizarrrr)

## Support the project

Consider supporting this project on Open Collective. Funds cover hosting, development, and maintenance, and we pass some along to community projects to nurture a healthy ecosystem of apps.

<div align="center">
  <div dir="auto">
    <a href="https://opencollective.com/romm" target="_blank" rel="noopener noreferrer"><img src=".github/resources/opencollective-badge.svg" alt="Open Collective" width="250" height="58"/></a>
  </div>
</div>

## Corporate Sponsors

These companies support us by providing their tools for free:

<div align="center">
  <div dir="auto">
    <a href="https://www.greptile.com/?utm_source=oss_badge&amp;utm_medium=readme&amp;utm_campaign=greptile_for_open_source" target="_blank" rel="noopener noreferrer"><img src=".github/resources/greptile-badge.svg" alt="Greptile" width="250" height="58"/></a>
    <a href="https://socket.dev/" target="_blank" rel="noopener noreferrer"><img src=".github/resources/socket-badge.svg" alt="Socket" width="250" height="58"/></a>
  </div>
</div>

## Our Friends

Here are a few projects that we think you might like:

- [Lutris](https://lutris.net/): Open gaming platform for Linux
- [Cocoon](https://cocoon-shell.com/): Controller-first Android frontend for retro handhelds
- [muOS](https://muos.dev/): Custom firmware for Anbernic and other handhelds
- [RetroDECK](https://retrodeck.net/): Retro gaming on SteamOS and Linux
- [Steam ROM Manager](https://steamgriddb.github.io/steam-rom-manager/): An app for managing ROMs in Steam
- [Hasheous](https://hasheous.org/): Hash lookup service that maps ROMs to game metadata
- [Gaseous](https://github.com/gaseous-project/gaseous-server): Another ROM manager with a web-based emulator
- [Playmatch](https://github.com/RetroRealm/playmatch): Microservice for matching ROM hashes to games
- [EmulatorJS](https://emulatorjs.org/): An embeddable, browser-based emulator
- [PortMaster](https://portmaster.games/): Native game ports for Linux handhelds
- [MelonLoader](https://melonloader.co/): Universal mod loader for Unity games
- [NextUI](https://nextui.loveretro.games/): MinUI-based custom firmware for TrimUI handhelds
- [RetroAchievements](https://retroachievements.org/): Achievements for retro games

## Disclaimer

> [!NOTE]
> RomM is a library manager and player. It does not include, distribute, or link to ROMs, BIOS, firmware, or decryption keys.
>
> - Only use files you have the right to use, such as your own dumps, homebrew, or freeware, and follow the laws where you live.
> - **The project does not condone piracy.** Requests for or links to copyrighted material are not allowed in any project space.
> - All trademarks belong to their respective owners and are used only to describe compatibility.

<!-- docs links -->

[docs-quick-start-guide]: https://docs.romm.app/latest/Getting-Started/Quick-Start-Guide/
[docs-supported-platforms]: https://docs.romm.app/latest/Platforms-and-Players/Supported-Platforms/
[docs-emulatorjs]: https://docs.romm.app/latest/Platforms-and-Players/EmulatorJS-Player/
[docs-rufflers]: https://docs.romm.app/latest/Platforms-and-Players/RuffleRS-Player/
[docs-troubleshooting]: https://docs.romm.app/latest/Troubleshooting/Scanning-Issues/
[docs-saves]: https://docs.romm.app/latest/using/saves-and-states/
[docs-rom-patcher]: https://docs.romm.app/latest/using/rom-patcher/
[docs-users-and-roles]: https://docs.romm.app/latest/administration/users-and-roles/
[docs-oidc]: https://docs.romm.app/latest/administration/oidc/

<!-- External links -->

[igdb-api]: https://docs.romm.app/latest/Getting-Started/Metadata-Providers/#igdb
[screenscraper-api]: https://docs.romm.app/latest/Getting-Started/Metadata-Providers/#screenscraper
[mobygames-api]: https://docs.romm.app/latest/Getting-Started/Metadata-Providers/#mobygames
[launchbox-api]: https://docs.romm.app/latest/getting-started/metadata-providers/#launchbox
[steamgriddb-api]: https://docs.romm.app/latest/Getting-Started/Metadata-Providers/#steamgriddb
[retroachievements-api]: https://docs.romm.app/latest/Getting-Started/Metadata-Providers/#retroachievements
[romm-comm-discord-bot]: https://github.com/idio-sync/romm-comm
[romm-tender]: https://github.com/danielcopper/romm-tender
[playnite-app]: https://github.com/rommapp/playnite-plugin
[ggrequestz]: https://github.com/XTREEMMAK/ggrequestz
[romm-client]: https://github.com/chaun14/romm-client
[romm-retroarch-sync]: https://github.com/Covin90/romm-retroarch-sync
[rommate]: https://github.com/brenoprata10/rommate
[freegosy]: https://gitlab.com/abduznik1/Freegosy
[rommulus]: https://github.com/DEV-DUFORD/rommulus
[retrovault]: https://github.com/kennethreitz/RetroVault
[gameflow-deck]: https://github.com/simeonradivoev/gameflow-deck
[rommix]: https://github.com/leclercb/rommix
[vita-romm]: https://github.com/denkacn/vita-romm
[r-shop]: https://github.com/AverageConsumer/R-Shop
[rommmobile]: https://github.com/pippopapera/RomMMobile
[konsoru]: https://github.com/FabianZettl/konsoru-launcher-releases
[grout]: https://github.com/rommapp/grout
[romm-ios-app]: https://github.com/ilyas-hallak/romm-ios-app
[romp]: https://github.com/RompEmu/RomP
[rommps]: https://github.com/s0liton/RommPS
[syncthing-sync]: https://github.com/amn-96/romm_syncthing_sync
[switchromm]: https://github.com/Shalasere/SwitchRomM
[omakade]: https://github.com/btsouth/omakade
[cannoli]: https://github.com/CannoliHQ/cannoli
[decky-emudeck-romm]: https://github.com/chenasraf/decky-emudeck-romm
[vermouth]: https://github.com/dekomote/vermouth
[iisu]: https://github.com/iisu-network/iiSU
[jellyemu]: https://github.com/Jellyfin-PG/JellyEmu
[manicemu]: https://github.com/Manic-EMU/ManicEMU
[neostation-frontend]: https://github.com/misobadev/neostation-frontend
[unifideck]: https://github.com/mubaraknumann/unifideck
[plugin]: https://github.com/Moonfin-Client/Plugin
[romm3ds]: https://github.com/owenlejeune/romm3ds
[launchbox-romm-plugin]: https://github.com/phscezario/launchbox-romm-plugin
[retrobat]: https://github.com/RetroBat-Official/retrobat
[chaos]: https://github.com/SkyWalker541/ChaOS
[wizarr]: https://github.com/wizarrrr/wizarr
[zneko-launcher]: https://github.com/zneko-org/zneko-launcher
[rommdeck]: https://github.com/s0liton/RommDeck
[cabinetos]: https://github.com/MMagTech/cabinetos
[romm-o-cera]: https://github.com/fraygox/romm-o-cera
[punktfunk]: https://github.com/punktfunk/punktfunk
[rommarcade]: https://github.com/jkoehler11/RomMArcade
[argosy-launcher]: https://github.com/rommapp/argosy-launcher
