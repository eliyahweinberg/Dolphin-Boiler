# Dolphin Boiler for Home Assistant

[Home Assistant](https://www.home-assistant.io/) Integration for [Dolphin](https://www.dolphinboiler.com) Boiler - Smart Water Heating Control

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://github.com/custom-components/hacs)

<p align="center"><img src="https://raw.githubusercontent.com/home-assistant/brands/43fe40e19cc76a6d9b18a38bb178f6dcc6ba05d5/custom_integrations/dolphin/logo.png" width="647" height="128" alt=""/></p>

Originally developed by [Alon Teplitsky](https://www.linkedin.com/in/alon-teplitsky/) ([`0xAlon/dolphin`](https://github.com/0xAlon/dolphin)). Maintained and modernized for Home Assistant 2026+ by [@eliyahweinberg](https://github.com/eliyahweinberg) with thanks to the original developer.

## Installation

### HACS

1. Install [HACS](https://hacs.xyz/)

<a href="https://my.home-assistant.io/redirect/hacs_repository/?owner=eliyahweinberg&repository=dolphin&category=integration" target="_blank"><img src="https://my.home-assistant.io/badges/hacs_repository.svg" alt="Open your Home Assistant instance and open a repository inside the Home Assistant Community Store." /></a>

2. Go to HACS "Integrations >" section
3. In the lower right click "+ Explore & Download repositories"
4. Search for "dolphin" and add it
5. Restart Home Assistant

<a href="https://my.home-assistant.io/redirect/config_flow_start/?domain=dolphin" target="_blank"><img src="https://my.home-assistant.io/badges/config_flow_start.svg" alt="Open your Home Assistant instance and start setting up a new integration." /></a>

5. In the Home Assistant UI go to "Settings"
6. Click "Devices & Services"
7. Click "+ Add Integration"
8. Search for "dolphin"

### Manual

1. Using the tool of choice open the directory (folder) for your [HA configuration](https://www.home-assistant.io/docs/configuration/) (where you find `configuration.yaml`).
2. If you do not have a `custom_components` directory (folder) there, you need to create it.
3. In the `custom_components` directory (folder) create a new folder called `dolphin`.
4. Download _all_ the files from the `custom_components/dolphin_boiler/` directory (folder) in this repository.
5. Place the files you downloaded in the new directory (folder) you created.
6. Restart Home Assistant
7. In the Home Assistant UI go to "Configuration"
8. Click "Integrations"
9. Click "+ Add Integration"
10. Search for "dolphin"

## Devices

A device is created for each dolphin unit. Each device contains:

- `Water heater`
- `Electric current sensor (on supported devices)`
- `Estimated target time sensor`
- `Fixed temperature switch`
- `Sabbath mode switch`
- `Shower switches`

## Breaking Changes & Upgrade Notes

Upgrading to **v2.0.0** includes the following breaking changes and fixes:

1. **Entity IDs & Unique IDs Changed (`dolphin.*` → `sensor.*` / `switch.*`)**:
   - Previous versions registered `PowerSensor`, `DropSwitch`, `ShabbatSwitch`, and `FixedTemperature` with `dolphin.<device>_*` entity IDs and unique IDs.
   - They now use standard platform-scoped IDs (`sensor.<device>_electric_current`, `switch.<device>_drop1..6`, `switch.<device>_sabbath_mode`, `switch.<device>_fixed_temperature`).
   - **Action required**: After upgrading, remove any orphaned `dolphin.*` entities under **Settings → Devices & Services → Entities** and update automations, scripts, and dashboards to reference the new `sensor.*` and `switch.*` entity IDs.

2. **Device Registry Name Fix**:
   - Boiler devices now consistently use your configured Dolphin nickname (or `"Dolphin"` as fallback) instead of taking an individual entity's name such as `"Sabbath mode"` or `"Electric current"`.

3. **Migrated from `climate` to `water_heater` Platform**:
   - Boilers are now exposed as native Home Assistant `water_heater.*` entities (operation modes: `electric` / `off`) instead of `climate.*` (`heat` / `off`).
   - **First-time installations**: Works out of the box with `water_heater.*` entities.
   - **Existing installations**: Legacy `climate.*` entities owned by this integration are automatically removed from the entity registry on setup (any remaining orphaned entities can also be deleted manually under **Settings → Devices & Services → Entities**). Update automations, scripts, and dashboards to use `water_heater.*` entities, services (`water_heater.turn_on`, `water_heater.turn_off`, `water_heater.set_temperature`, `water_heater.set_operation_mode`), and the `electric` state.

4. **Water Heater `target_temperature` When Off**:
   - The water heater entity now reports the configured target temperature even when powered off instead of reporting `0` (which was below `min_temp = 20`).

5. **Home Assistant 2026.10+ Compatibility**:
   - Modernized for Home Assistant `2026.10+` (including `2026.11+` `WaterHeaterEntity` `native_*` temperature APIs with a compatibility shim for Home Assistant `< 2026.11`).
