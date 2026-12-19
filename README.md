# Dolphin Boiler for Home Assistant

[Home Assistant](https://www.home-assistant.io/) Integration for [Dolphin](https://www.dolphinboiler.com) Boiler - Smart Water Heating Control

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://github.com/custom-components/hacs)

<p align="center"><img src="https://raw.githubusercontent.com/home-assistant/brands/43fe40e19cc76a6d9b18a38bb178f6dcc6ba05d5/custom_integrations/dolphin/logo.png" width="647" height="128" alt=""/></p>

Originally developed by [Alon Teplitsky](https://www.linkedin.com/in/alon-teplitsky/) ([`0xAlon/dolphin`](https://github.com/0xAlon/dolphin)). Maintained and modernized for Home Assistant 2026+ by [@eliyahweinberg](https://github.com/eliyahweinberg) with thanks to the original developer.

## Requirements

- **Home Assistant `2026.10.0`** or newer

## Installation

### HACS

1. Install [HACS](https://hacs.xyz/)

<a href="https://my.home-assistant.io/redirect/hacs_repository/?owner=eliyahweinberg&repository=Dolphin-Boiler&category=integration" target="_blank"><img src="https://my.home-assistant.io/badges/hacs_repository.svg" alt="Open your Home Assistant instance and open a repository inside the Home Assistant Community Store." /></a>

2. Go to HACS "Integrations >" section
3. In the lower right click "+ Explore & Download repositories"
4. Search for "Dolphin Boiler" and add it
5. Restart Home Assistant

<a href="https://my.home-assistant.io/redirect/config_flow_start/?domain=dolphin_boiler" target="_blank"><img src="https://my.home-assistant.io/badges/config_flow_start.svg" alt="Open your Home Assistant instance and start setting up a new integration." /></a>

6. In the Home Assistant UI go to "Settings"
7. Click "Devices & Services"
8. Click "+ Add Integration"
9. Search for "Dolphin Boiler"

### Manual

1. Using the tool of choice open the directory (folder) for your [HA configuration](https://www.home-assistant.io/docs/configuration/) (where you find `configuration.yaml`).
2. If you do not have a `custom_components` directory (folder) there, you need to create it.
3. In the `custom_components` directory (folder) create a new folder called `dolphin_boiler`.
4. Download _all_ the files from the `custom_components/dolphin_boiler/` directory (folder) in this repository.
5. Place the files you downloaded in the new directory (folder) you created.
6. Restart Home Assistant
7. In the Home Assistant UI go to "Configuration"
8. Click "Integrations"
9. Click "+ Add Integration"
10. Search for "Dolphin Boiler"

## Devices

A device is created for each dolphin unit. Each device contains:

- `Water heater`
- `Available showers sensor`
- `Electric current sensor (on supported devices)`
- `Estimated target time sensor`
- `Fixed temperature switch`
- `Fixed temperature schedule mode switch` *(optional, experimental, when Native Mobile API is enabled)*
- `Sabbath mode switch`
- `Shower switches`
- `Schedule switches` *(optional, experimental, when Native Mobile API is enabled)*

## Native Mobile API & Schedules (Optional, Experimental)

> **Experimental:** All native mobile API–based features (schedules and fixed-temperature schedule mode) are experimental because they rely on Dolphin's undocumented mobile app API.

During initial integration setup, you can toggle the **Enable native mobile API (experimental, schedules)** switch (disabled by default), or enable/disable it later under **Settings → Devices & Services → Dolphin Boiler → Configure → Integration settings**. You can also optionally enable **Assign Home Assistant label to schedule switches** (disabled by default) and customize the label name (defaults to `Dolphin Boiler Schedule`) to automatically tag schedule switch entities in Home Assistant.

When enabled, the integration authenticates with Dolphin's native mobile API (`/API/`) using your same account credentials solely for cloud schedule management, while all boiler control and telemetry continue using the standard Home Assistant API (`/HA/V1/`). Each Dolphin device also exposes a **Fixed temperature schedule mode** configuration switch (`switch.<device>_fixed_temperature_schedule_mode`) to toggle between regular schedules and fixed-temperature period schedules.

### Schedule Entities

Each configured cloud schedule is added directly under the **Dolphin device** as a dynamic `switch` entity:

- **Regular schedules** (`switch.<device>_schedule_<schedule_id>`):
  - Named `HH:MM <showers>shw <days> · <temp>°` (e.g., `07:00 1shw Sun, Fri · 41°`, `08:00 1.4shw Mon-Fri · 45°`, `07:00 1.3shw Once · 44°`, `07:30 3shw Daily · 50°`), with `· <label>` appended if a schedule label is set. Shower counts are converted from degree targets using the same pre-computed lookup table as the Available showers sensor (falling back to `°` in the configured Home Assistant temperature unit temporarily if shower temperatures have not loaded yet).
  - State attributes include `schedule_id`, `time`, `days`, `is_once`, `quantity`, and `label`.
- **Fixed-temperature schedules** (`switch.<device>_fixed_schedule_<schedule_id>`):
  - Named `HH:MM-HH:MM <showers>shw <days> · <temp>°` (or `HH:MM <showers>shw <days> · <temp>°` when configured as a 1-minute `Target time only` window), with `· <label>` appended if a schedule label is set.
  - State attributes include `schedule_id`, `begin_time`, `end_time`, `days`, `is_once`, `temperature`, `trigger_threshold`, `preheat_for_start_time`, and `label`.
- Turn any schedule switch **on** or **off** from the device page or dashboards to enable or disable the schedule.
- Entities are automatically added and removed as schedules are created or deleted.

### Managing Schedules in the UI

When the native mobile API is enabled, click **Configure** under **Settings → Devices & Services → Dolphin Boiler** to open the options menu:

- **Integration settings**: Enable or disable the native mobile API and Home Assistant schedule switch labeling (including the custom label name).
- **Add schedule**: Create a new regular or fixed-temperature cloud schedule (matching the selected device's active schedule mode) using native time, weekday multi-select, run-once, target, and optional label selectors.
- **Edit schedule**: Select an existing regular or fixed-temperature cloud schedule and update its settings.
- **Delete schedule**: Remove an existing cloud schedule.

Changes refresh immediately and automatically add, update, or remove the corresponding schedule `switch` entities on your Dolphin device.

### Schedule Actions (Services)

For automations and scripts (or manual calls via **Developer Tools → Actions**), the integration also provides Home Assistant actions (services):

- **`dolphin_boiler.set_schedule`**: Create a new regular schedule.
  - `time` *(required)*: Start time in `HH:MM` or `HH:MM:SS` (24-hour format).
  - `quantity` *(required)*: Shower count (`1–6`) or target water temperature (`37–71` °C).
  - `days` *(optional)*: List of days (`Sun`, `Mon`, `Tue`, `Wed`, `Thu`, `Fri`, `Sat`); required unless `is_once` is `true`.
  - `is_once` *(optional)*: Set `true` for a one-time schedule instead of repeating weekly.
  - `label` *(optional)*: Optional label for this schedule.
  - `device_name` *(optional)*: Dolphin device identifier (optional when only one device is configured).
- **`dolphin_boiler.edit_schedule`**: Update an existing regular schedule.
  - `schedule_id` *(required)*: Identifier of the schedule to update.
  - `time`, `quantity`, `days`, `is_once`, `label`, `device_name`: Same fields as `set_schedule`.
- **`dolphin_boiler.delete_schedule`**: Delete an existing regular schedule.
  - `schedule_id` *(required)*: Identifier of the schedule to delete.
  - `device_name` *(optional)*: Dolphin device identifier (optional when only one device is configured).
- **`dolphin_boiler.set_fixed_schedule`**: Create a new fixed-temperature period schedule.
  - `begin_time` *(required)*: Start time in `HH:MM` or `HH:MM:SS` (24-hour format).
  - `end_time` *(optional)*: End time in `HH:MM` or `HH:MM:SS` (24-hour format; required unless `target_time_only` is `true`).
  - `target_time_only` *(optional)*: Heat to target temperature by `begin_time` using an automatic 1-minute window and `preheat_for_start_time` enabled.
  - `days` *(optional)*: List of days (`Sun`, `Mon`, `Tue`, `Wed`, `Thu`, `Fri`, `Sat`); required unless `is_once` is `true`.
  - `is_once` *(optional)*: Set `true` for a one-time schedule instead of repeating weekly.
  - `temperature` *(required)*: Target water temperature (`20–71` °C).
  - `trigger_threshold` *(required)*: Reheat drop threshold in °C (`0` = 1 shower reduction; `1–20` = degree drop below target).
  - `preheat_for_start_time` *(optional, default `true`)*: Reach target temperature by `begin_time` instead of starting to heat at `begin_time` (forced `true` when `target_time_only` is `true`).
  - `label` *(optional)*: Optional label for this schedule.
  - `device_name` *(optional)*: Dolphin device identifier (optional when only one device is configured).
- **`dolphin_boiler.edit_fixed_schedule`**: Update an existing fixed-temperature period schedule.
  - `schedule_id` *(required)*: Identifier of the schedule to update.
  - `begin_time`, `end_time`, `target_time_only`, `days`, `is_once`, `temperature`, `trigger_threshold`, `preheat_for_start_time`, `label`, `device_name`: Same fields as `set_fixed_schedule`.
- **`dolphin_boiler.delete_fixed_schedule`**: Delete an existing fixed-temperature period schedule.
  - `schedule_id` *(required)*: Identifier of the schedule to delete.
  - `device_name` *(optional)*: Dolphin device identifier (optional when only one device is configured).

### Limitations

- `isTemperatureReduction` and `maxShowers` on fixed-temperature schedules require a paid Dolphin subscription and cannot be configured from Home Assistant. New schedules created from Home Assistant send `0` for both fields, while existing values configured in the Dolphin app are preserved unchanged when editing a schedule from Home Assistant.
