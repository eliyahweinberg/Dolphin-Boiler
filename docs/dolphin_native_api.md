# Dolphin Native Mobile API Reference (`/API/*`)

Reference documentation for Dolphin Boiler's undocumented native mobile API (`https://api.dolphinboiler.com/API/*`), compiled from:

- Captured iOS app traffic and live API probes across local conversation history (primarily `d8e3416f` and `61ac5542`, Dec 2026)
- Current integration implementation in [dolphin_native.py](../custom_components/dolphin_boiler/API/dolphin_native.py), [timer_api.py](../custom_components/dolphin_boiler/API/timer_api.py), [models.py](../custom_components/dolphin_boiler/API/models.py), and [coordinator.py](../custom_components/dolphin_boiler/coordinator.py)

> **Security notice:** All credentials, emails, device IDs, session tokens, and push tokens in this document are redacted placeholders.
>
> **Note:** This API is undocumented and unofficial. Observed behavior reflects iOS app captures (`appVersion` `3.4` and `3.6`) recorded against `Apache/2.4.68 (Amazon Linux) OpenSSL/3.5.5` in Nov–Dec 2026.

---

## 1. Transport, Headers & General Conventions

- **Base URL:** `https://api.dolphinboiler.com/API/`
- **HTTP Method:** `POST` for every known endpoint
- **Request Encoding:** `application/x-www-form-urlencoded; charset=utf-8`
- **Response Content-Type:** Server returns `text/html; charset=UTF-8` (one capture of `getSettings.php` even had a typo header `charset=UTF-8a`), while bodies are UTF-8 JSON (except 404 plain text `"File not found."`).
- **Observed Client Headers (iOS app):**
  ```http
  Content-Type: application/x-www-form-urlencoded; charset=utf-8
  Accept: */*
  User-Agent: Dolphin/1 CFNetwork/3896.200.61 Darwin/27.2.0
  Accept-Language: en-GB,en-US;q=0.9,en;q=0.8
  Accept-Encoding: gzip, deflate, br
  ```
- **Observed `appVersion` values:** `3.4` (Nov 2026 captures of `/API/getMainScreenData.php`), `3.6` (Dec 2026 captures of `/API/getMainScreenData.php`, `setFixedTemperatureTimer.php`, `editFixedTemperatureTimer.php`, `enableFixedTemperatureTimer.php`).
- **Common Data Encoding Rules:**
  - **Booleans:** String `"1"` (`true`) / `"0"` (`false`).
  - **Days of week:** Comma-separated 3-letter names: `Sun,Mon,Tue,Wed,Thu,Fri,Sat`.
  - **Times:**
    - Regular timers: `HH:MM:SS` (e.g. `"07:30:21"`). The app sends seconds; the HA client normalizes `H:MM` / `HH:MM` / `H:MM:SS` to `HH:MM:SS`.
    - Fixed-temperature timers: responses return `HH:MM:SS` (e.g. `"07:00:00"`), while app create/edit requests send `HH:MM` (e.g. `"07:00"`).
  - **Action acknowledgements:** Case varies across endpoints (`{"Success": "done"}`, `{"Success": "Done"}`, `{"Success": "DONE"}`). Always compare case-insensitively.
  - **Error responses:** Auth failures commonly return HTTP `200 OK` with JSON `{"Error": "authentication failed"}` (not HTTP `401`). Case-insensitive key lookup (`Error` / `Success`) is recommended. The HA client also treats HTTP `401`/`403` and error messages containing `auth`, `token`, `session`, or `expired` as auth errors requiring re-login.

---

## 2. Authentication & Session Model

### Token Incompatibility Matrix

Dolphin exposes three distinct API namespaces with **incompatible** auth tokens:

| Token Source | Endpoint | Token Format | Accepted by `/API/*`? |
|---|---|---|---|
| Native mobile login | `POST /API/login.php` | 64-char hex `sessionToken` | **Yes** (pass as `accessToken`) |
| Legacy/pre-existing app token | Captured from app (Nov 2026) | 44-char base64 string | **Yes** (verified on `getTimers.php`) |
| Home Assistant API | `POST /HA/V1/getAPIkey.php` | `dlpk_...` (plain text body) | **No** → `{"Error":"authentication failed"}` |
| V2 / Homebridge API | `POST /V2/getSecretKey.php` | `{"access_token":"dlph_...","token_type":"bearer","refresh_token":"dlph_..."}` | **No** → `{"Error":"authentication failed"}` |

### Concurrent Sessions

Verified live on 2026-12-08: calling `POST /API/login.php` a second time issues a new `sessionToken` **without invalidating** the previous token. Home Assistant and the mobile app can therefore stay logged in concurrently.

### Credential Rejection Handling (Integration Behavior)

In [dolphin_native.py](../custom_components/dolphin_boiler/API/dolphin_native.py):

- HTTP `401`/`403` or a JSON dict from `login.php` lacking a non-empty `sessionToken` with a non-empty `Error` field raises `DolphinNativeAuthError` and latches `_auth_failed = True` under `_auth_lock` so subsequent polls do not repeatedly spam `login.php`.
- Transient/network/malformed errors return `False` without latching `_auth_failed`.
- Authenticated requests auto-login lazily, retry once on auth error with a refreshed token, and serialize refreshes with `asyncio.Lock`.

---

## 3. Endpoint Overview

24 `/API/*.php` endpoints are known across chat history and captures (15 implemented in `dolphin_native.py` / `timer_api.py`, 9 documented only).

| Category | Endpoint | Auth | Implemented in Repo |
|---|---|---|---|
| Auth & Push | `/API/login.php` | email + password | Yes |
| Auth & Push | `/API/logout.php` | `accessToken` | No |
| Auth & Push | `/API/setAPNDeviceToken.php` | `accessToken` | No |
| Device & Specs | `/API/getMainScreenData.php` | `accessToken` | No *(repo uses `/HA/V1/`)* |
| Device & Specs | `/API/getSettings.php` | `accessToken` | Yes |
| Device & Specs | `/API/getBoilerSpecs.php` | `accessToken` | No |
| Device & Specs | `/API/getFixedTemperatureDegrees.php` | `accessToken` | No |
| Device & Specs | `/API/getMinMaxQuantity.php` | `accessToken` | No |
| Schedule Mode | `/API/enableFixedTemperature.php` | `accessToken` | Yes |
| Schedule Mode | `/API/disableFixedTemperature.php` | `accessToken` | Yes |
| Regular Timers | `/API/getTimers.php` | `accessToken` | Yes |
| Regular Timers | `/API/setTimer.php` | `accessToken` | Yes |
| Regular Timers | `/API/editTimer.php` | `accessToken` | Yes |
| Regular Timers | `/API/enableTimer.php` | `accessToken` | Yes |
| Regular Timers | `/API/disableTimer.php` | `accessToken` | Yes |
| Regular Timers | `/API/deleteTimer.php` | `accessToken` | Yes |
| Fixed-Temp Timers | `/API/getFixedTemperatureTimers.php` | `accessToken` | Yes |
| Fixed-Temp Timers | `/API/setFixedTemperatureTimer.php` | `accessToken` | Yes |
| Fixed-Temp Timers | `/API/editFixedTemperatureTimer.php` | `accessToken` | Yes |
| Fixed-Temp Timers | `/API/enableFixedTemperatureTimer.php` | `accessToken` | Yes |
| Fixed-Temp Timers | `/API/disableFixedTemperatureTimer.php` | `accessToken` | Yes |
| Fixed-Temp Timers | `/API/deleteFixedTemperatureTimer.php` | `accessToken` | Yes |
| Notifications | `/API/getNotifications.php` | `accessToken` | No |
| Notifications | `/API/getNotificationsHistory.php` | `accessToken` | No |

---

## 4. Detailed Endpoint Reference

### 4.1 Authentication & Push Notifications

#### `POST /API/login.php`
Authenticates a user and returns a session token for subsequent `/API/*` calls.

- **Request parameters:**
  | Parameter | Required | Example | Notes |
  |---|---|---|---|
  | `email` | Yes | `<EMAIL>` | Account email |
  | `password` | Yes | `<PASSWORD>` | Account password |
  | `language` | Observed | `english` | Sent by app & integration |
  | `platform` | Observed | `ios` | Sent by app & integration |

- **Response (`200 OK`):**
  ```json
  {
    "deviceName": "<DEVICE_ID>",
    "nickname": null,
    "sessionToken": "<64-char-hex-token>"
  }
  ```
- **Error response:** Dict with `"Error"` (e.g., invalid credentials).
- **Notes:** Concurrent sessions are supported. Pass `sessionToken` as `accessToken` on all authenticated `/API/*` requests.

#### `POST /API/logout.php`
Logs out a session and unregisters its push token. *(Not implemented in repo.)*

- **Request parameters:** `accessToken`, `deviceName`, `email`, `pushToken`
- **Response (`200 OK`):**
  ```json
  {
    "Success": "Done"
  }
  ```

#### `POST /API/setAPNDeviceToken.php`
Registers an iOS APNs push notification device token after login. *(Not implemented in repo.)*

- **Request parameters:** `APN_deviceToken`, `accessToken`, `email`
- **Response (`200 OK`):**
  ```json
  {
    "Success": "Done"
  }
  ```

---

### 4.2 Device Status, Settings & Capabilities

#### `POST /API/getMainScreenData.php`
Returns live telemetry, permissions, shower lookup points, and (when a fixed-period timer is active) the active timer ID. *(Repo polls `/HA/V1/getMainScreenData.php` instead, which omits `userPermissions` and `fixedTemperatureTimerID`.)*

- **Request parameters:**
  | Parameter | Example | Notes |
  |---|---|---|
  | `accessToken` | `<SESSION_TOKEN>` | Required |
  | `appVersion` | `3.6` (also seen: `3.4`) | Client app version |
  | `deviceName` | `<DEVICE_ID>` | Device identifier |
  | `email` | `<EMAIL>` | Account email |
  | `isAutoRefresh` | `0` | Observed as `0` |

- **Response (`200 OK`, regular mode):**
  ```json
  {
    "Power": "OFF",
    "Energy": 0,
    "PowerW": 0,
    "TotalEnergyWh": 940,
    "Temperature": 62,
    "targetTemperature": null,
    "userPermissions": {
      "turnOnOff": 1,
      "timers": 1,
      "restartTemperatureCalculation": 1,
      "wallSwitchOverride": 1,
      "settings": 1,
      "share": 1
    },
    "showerTemperature": [
      { "drop": 1, "temp": 41 },
      { "drop": 2, "temp": 50 },
      { "drop": 3, "temp": 56 },
      { "drop": 4, "temp": 65 }
    ]
  }
  ```

- **Response (`200 OK`, when a fixed-temperature period timer is actively running):**
  ```json
  {
    "fixedTemperature": "ON",
    "fixedTemperatureTimerID": "32463",
    "Power": "OFF",
    "Energy": 0,
    "PowerW": 0,
    "TotalEnergyWh": 93854,
    "Temperature": 44,
    "targetTemperature": 41,
    "userPermissions": { ... },
    "showerTemperature": [ ... ]
  }
  ```
- **Notes:**
  - `userPermissions` keys observed: `turnOnOff`, `timers`, `restartTemperatureCalculation`, `wallSwitchOverride`, `settings`, `share`.
  - No `min_temp` field is returned.
  - `fixedTemperatureTimerID` appears as a string ID when a fixed-period timer is driving `fixedTemperature: "ON"`. (Currently skipped by the HA integration.)

#### `POST /API/getSettings.php`
Returns device-level settings flags, including the schedule mode flag `isFixedTemperatureEnabled`.

- **Request parameters:** `accessToken`, `deviceName`, `email`
- **Response (`200 OK`):**
  ```json
  {
    "isShabbatEnabled": "0",
    "isFixedTemperatureEnabled": "1",
    "isLegionella": "0",
    "maxManualDuration": "0"
  }
  ```
- **Field notes:**
  - `isShabbatEnabled`: `"0"` / `"1"` — Shabbat mode.
  - `isFixedTemperatureEnabled`: `"0"` / `"1"` — Controls whether the device's **timers/schedules** use fixed-temperature period mode (`"1"`) or regular schedule mode (`"0"`). **Distinct** from immediate boiler-level `fixedTemperature` in `getMainScreenData.php` / `/HA/V1/setFixedTemperature.php`.
  - `isLegionella`: `"0"` / `"1"` — Anti-legionella setting (not used in repo).
  - `maxManualDuration`: String integer (observed `"0"`, not used in repo).

#### `POST /API/getBoilerSpecs.php`
Returns hardware/installation specifications for the boiler. *(Not implemented in repo.)*

- **Request parameters:** `accessToken`, `deviceName`
- **Response (`200 OK`):**
  ```json
  [
    {
      "boilerSize": 150,
      "orientation": "vertical",
      "solarPanels": "privatePanels",
      "isHeatPump": "no",
      "isTurboHeater": "yes"
    }
  ]
  ```

#### `POST /API/getFixedTemperatureDegrees.php`
Returns the mapping of selectable target temperatures (`37`–`71` °C) to whole shower counts (`null` where no exact shower drop maps). *(Not implemented in repo.)*

- **Request parameters:** `accessToken`, `deviceName`, `email`
- **Response (`200 OK`):**
  ```json
  {
    "fixedTemperatureDegrees": [
      { "degree": 37, "amountOfShowers": null },
      { "degree": 41, "amountOfShowers": 1 },
      { "degree": 50, "amountOfShowers": 2 },
      { "degree": 56, "amountOfShowers": 3 },
      { "degree": 65, "amountOfShowers": 4 },
      { "degree": 71, "amountOfShowers": null }
    ]
  }
  ```
  *(Truncated above; captured response contains one entry per integer degree from `37` through `71` inclusive.)*

#### `POST /API/getMinMaxQuantity.php`
Returns allowed min/max shower count (`quantity`) for the device. *(Not implemented in repo.)*

- **Request parameters:** `accessToken`, `deviceName`
- **Response (`200 OK`):**
  ```json
  {
    "maxQuantity": 4,
    "minQuantity": 1
  }
  ```

---

### 4.3 Schedule Mode Switching

Switching modes toggles `isFixedTemperatureEnabled` returned by `/API/getSettings.php`. Regular schedules and fixed-temperature period schedules are **mutually exclusive** modes on the device.

#### `POST /API/enableFixedTemperature.php`
Enables fixed-temperature period timer mode (`isFixedTemperatureEnabled = "1"`).

- **Request parameters:** `accessToken`, `deviceName`
- **Response (`200 OK`):**
  ```json
  { "Success": "DONE" }
  ```

#### `POST /API/disableFixedTemperature.php`
Disables fixed-temperature period timer mode and returns to regular schedule mode (`isFixedTemperatureEnabled = "0"`).

- **Request parameters:** `accessToken`, `deviceName`
- **Response (`200 OK`):**
  ```json
  { "Success": "DONE" }
  ```

---

### 4.4 Regular Timers / Schedules (`isFixedTemperatureEnabled == "0"`)

Regular timers instruct the cloud to pre-heat the boiler so it reaches the target shower count or temperature by `time`.

#### `POST /API/getTimers.php`
Lists all regular timers for a device.

- **Request parameters:** `accessToken`, `deviceName`
- **Response (`200 OK`):**
  ```json
  [
    {
      "ID": "52163",
      "isActive": "1",
      "time": "06:05:31",
      "day": "Sun,Mon,Tue,Wed,Thu,Fri",
      "quantity": "45",
      "label": ""
    },
    {
      "ID": "52194",
      "isActive": "1",
      "time": "07:30:21",
      "day": "Sun,Mon,Tue,Wed,Thu,Fri,Sat",
      "quantity": "1",
      "label": ""
    }
  ]
  ```
- **Field notes:**
  - `label` was absent in the Nov 2026 capture but **present** (as `""`) in the live Dec 2026 responses.
  - `quantity`: String integer representing either **shower count** (e.g. `"1"`–`"4"`, integration allows `1–6`) or **target temperature in °C** (e.g. `"43"`, `"45"`, integration allows `37–71`).
  - `isOnce`: Not returned by `getTimers.php`; the repo infers `is_once = (len(days) == 0)`.

#### `POST /API/setTimer.php`
Creates a new regular timer. *(Captured URL was `/API/setTimer.php?=`; the empty query param is not required by the integration.)*

- **Request parameters:**
  | Parameter | Required | Example | Notes |
  |---|---|---|---|
  | `accessToken` | Yes | `<SESSION_TOKEN>` | Session token |
  | `deviceName` | Yes | `<DEVICE_ID>` | Device identifier |
  | `email` | Yes | `<EMAIL>` | Account email |
  | `day` | Yes | `Sun,Mon,Tue,Wed,Thu,Fri,Sat` or `""` | Empty string when `isOnce=1` |
  | `isOnce` | Yes | `0` or `1` | One-time vs repeating |
  | `quantity` | Yes | `3` or `45` | Showers (`1–6`) or temp °C (`37–71`) |
  | `time` | Yes | `14:30:38` | `HH:MM:SS` |
  | `label` | Optional | `Morning` | Sent by repo only when non-empty |

- **Response (`200 OK`):**
  ```json
  { "Success": "Done" }
  ```

#### `POST /API/editTimer.php`
Updates an existing regular timer.

- **Request parameters:** Same as `setTimer.php`, plus `ID` (timer ID string).
  *(Note: app capture showed `isOnce=1` paired with a non-empty `day=Sun,Mon,Tue,Wed,Thu,Fri,Sat` during an edit; the repo always sends `day=""` when `isOnce=1`.)*
- **Response (`200 OK`):**
  ```json
  { "Success": "Done" }
  ```

#### `POST /API/enableTimer.php`
- **Request parameters:** `ID`, `accessToken`
- **Response (`200 OK`):** `{ "Success": "DONE" }`

#### `POST /API/disableTimer.php`
- **Request parameters:** `ID`, `accessToken`
- **Response (`200 OK`):** `{ "Success": "DONE" }`

#### `POST /API/deleteTimer.php`
- **Request parameters:** `ID`, `accessToken`
- **Response (`200 OK`):** `{ "Success": "done" }`

---

### 4.5 Fixed-Temperature Period Timers (`isFixedTemperatureEnabled == "1"`)

Fixed-temperature timers keep water at `temperature` during `[beginTime, endTime]`, reheating whenever water drops by `triggerThreshold`.

> **Regular-timer emulation:** In fixed-timer mode, simple target-time schedules are unavailable. Dolphin's own app suggests creating a **1-minute window** (`endTime = beginTime + 1 minute`) with `isTargetOnStart = "1"` to emulate a regular schedule.

#### `POST /API/getFixedTemperatureTimers.php`
Lists all fixed-temperature period timers for a device.

- **Request parameters:** `accessToken`, `deviceName`
- **Response (`200 OK`):**
  ```json
  [
    {
      "ID": "32101",
      "isActive": "1",
      "beginTime": "07:00:00",
      "endTime": "07:26:00",
      "day": "Sun,Mon,Tue,Wed,Thu,Fri,Sat",
      "isTargetOnStart": "1",
      "isOnce": "0",
      "isTemperatureReduction": "0",
      "triggerThreshold": "0",
      "maxShowers": "0",
      "temperature": "50",
      "label": ""
    },
    {
      "ID": "32103",
      "isActive": "1",
      "beginTime": "18:30:00",
      "endTime": "18:41:00",
      "day": "Sun,Mon,Tue,Wed,Thu,Fri,Sat",
      "isTargetOnStart": "1",
      "isOnce": "0",
      "isTemperatureReduction": "0",
      "triggerThreshold": "6",
      "maxShowers": "0",
      "temperature": "56",
      "label": ""
    }
  ]
  ```
- **Field semantics:**
  - `beginTime` / `endTime`: `HH:MM:SS` in responses. Overnight windows (`beginTime != endTime`) are supported by the integration.
  - `isOnce`: `"1"` / `"0"`. **Must be parsed explicitly** — captured requests/responses show the cloud can store/send all 7 days even when `isOnce == "1"`.
  - `isTargetOnStart`:
    - `"1"` = pre-heat in advance so water reaches `temperature` **by** `beginTime`.
    - `"0"` = start heating at/after `beginTime`.
  - `triggerThreshold`:
    - `"0"` = trigger reheating on a **single shower** reduction.
    - Non-zero integer (observed: `"2"`, `"3"`, `"6"`; repo bounds: `0–20`) = degrees of temperature drop below target that trigger reheating.
  - `temperature`: Target temperature in °C (observed `"20"`, `"50"`, `"56"`; repo bounds: `20–71`).
  - `isTemperatureReduction` / `maxShowers`: Require a paid **Dolphin Plus** subscription. Unsupported by this integration (hardcoded to `"0"` on create/edit — editing a timer in HA resets them to `"0"`).
  - `label`: Optional string label.

#### `POST /API/setFixedTemperatureTimer.php`
Creates a new fixed-temperature period timer.

- **Request parameters:**
  | Parameter | Required | Example | Notes |
  |---|---|---|---|
  | `accessToken` | Yes | `<SESSION_TOKEN>` | Session token |
  | `appVersion` | Observed | `3.6` | Included by mobile app & repo |
  | `beginTime` | Yes | `22:10` | `HH:MM` (app format) |
  | `endTime` | Yes | `22:14` | `HH:MM` (app format) |
  | `day` | Yes | `Sun,Mon,Tue,Wed,Thu,Fri,Sat` | Comma-separated days (or `""` when `isOnce=1` in repo) |
  | `deviceName` | Yes | `<DEVICE_ID>` | Device identifier |
  | `email` | Yes | `<EMAIL>` | Account email |
  | `isOnce` | Yes | `0` or `1` | One-time vs repeating |
  | `isTargetOnStart` | Yes | `0` or `1` | Pre-heat before `beginTime` (`1`) or start at `beginTime` (`0`) |
  | `isTemperatureReduction` | Yes | `0` | Paid feature (repo sends `"0"`) |
  | `maxShowers` | Yes | `0` | Paid feature (repo sends `"0"`) |
  | `temperature` | Yes | `50` | Target °C (`20–71`) |
  | `triggerThreshold` | Yes | `0`, `2`, `3`, `6` | `0` = 1 shower; `>0` = °C drop (`0–20`) |
  | `label` | Optional | `Evening` | Sent by repo only when non-empty |

- **Response (`200 OK`):**
  ```json
  { "Success": "DONE" }
  ```

#### `POST /API/editFixedTemperatureTimer.php`
Updates an existing fixed-temperature period timer.

- **Request parameters:** Same as `setFixedTemperatureTimer.php`, plus `ID`.
- **Response (`200 OK`):** `{ "Success": "DONE" }`

#### `POST /API/enableFixedTemperatureTimer.php`
- **Request parameters:** `ID`, `accessToken`, `appVersion` (observed `3.6`)
- **Response (`200 OK`):** `{ "Success": "DONE" }`

#### `POST /API/disableFixedTemperatureTimer.php`
- **Request parameters:** `ID`, `accessToken` *(note: `appVersion` was NOT present in capture)*
- **Response (`200 OK`):** `{ "Success": "DONE" }`

#### `POST /API/deleteFixedTemperatureTimer.php`
- **Request parameters:** `ID`, `accessToken`
- **Response (`200 OK`):** `{ "Success": "DONE" }`

---

### 4.6 Notifications

#### `POST /API/getNotifications.php`
Returns configurable notification definitions and current enablement/threshold settings. *(Not implemented in repo.)*

- **Request parameters:** `accessToken`, `deviceName`, `email`
- **Response (`200 OK`):**
  ```json
  [
    {
      "ID": "1",
      "notificationType": "1",
      "descriptionHebrew": "הערכת זמן חימום",
      "descriptionEnglish": "Heating time estimation",
      "requireDolphinPlus": "0",
      "enabled": "1"
    },
    {
      "ID": "2",
      "notificationType": "1",
      "descriptionHebrew": "המים הגיעו לטמפרטורה היעד",
      "descriptionEnglish": "Target temperature reached",
      "requireDolphinPlus": "0",
      "enabled": "1"
    },
    {
      "ID": "4",
      "notificationType": "2",
      "descriptionHebrew": "טמפרטורת מים ירדה מתחת",
      "descriptionEnglish": "Water temperature under",
      "requireDolphinPlus": "1",
      "temperature": 0
    },
    {
      "ID": "5",
      "notificationType": "2",
      "descriptionHebrew": "טמפרטורה עלתה מעל",
      "descriptionEnglish": "Water temperature above",
      "requireDolphinPlus": "1",
      "temperature": 0
    },
    {
      "ID": "6",
      "notificationType": "1",
      "descriptionHebrew": "תקלה בחימום",
      "descriptionEnglish": "Boiler malfunction",
      "requireDolphinPlus": "0",
      "enabled": "1"
    },
    {
      "ID": "7",
      "notificationType": "1",
      "descriptionHebrew": "תוכנית לא הגיע לטמפרטורת היעד",
      "descriptionEnglish": "Timer didn't reach target",
      "requireDolphinPlus": "0",
      "enabled": "0"
    },
    {
      "ID": "8",
      "notificationType": "1",
      "descriptionHebrew": "הודעות חסכון",
      "descriptionEnglish": "Saving",
      "requireDolphinPlus": "0",
      "enabled": "1"
    }
  ]
  ```
- **Observed types:** `notificationType: "1"` items have `enabled` (`"0"`/`"1"`); `notificationType: "2"` items have `temperature` (int) and `requireDolphinPlus: "1"`.

#### `POST /API/getNotificationsHistory.php`
Returns a chronological list of notification text entries (newest first). *(Not implemented in repo.)*

- **Request parameters:** `accessToken`, `deviceName`, `email`
- **Response (`200 OK`):**
  ```json
  [
    {
      "notification": "15-11-26 | 23:30\nYour Dolphin disconnected due to low WiFi signalStregthen signal with WiFi extender"
    },
    {
      "notification": "12-11-26 | 22:24\nHeating ON. \nExpected to reach target temperature at around 22:32. \n"
    },
    {
      "notification": "12-11-26 | 18:42\nTarget temperature reached, heating stopped.\nEnjoy your shower :)"
    }
  ]
  ```
- **Note:** Date/time format inside text is `DD-MM-YY | HH:MM\n<message>`.

---

## 5. Confirmed Non-Existent Endpoints & Companion APIs

### Confirmed 404s (`File not found.`)
- `POST /HA/V1/getTimers.php` → `404 Not Found` (probed 2026-12-08)
- `POST /V2/getTimers.php` → `404 Not Found` (probed 2026-12-08)

### Companion API Namespaces (for disambiguation)

| Namespace | Auth | Known Endpoints Mentioned in History / Repo |
|---|---|---|
| `/HA/V1/*` | `email` + `API_Key` (`dlpk_...` from `getAPIkey.php`) | `getAPIkey.php`, `getDevices.php`, `getMainScreenData.php`, `isEnergyMeter.php`, `turnOnManually.php`, `turnOffManually.php`, `enableShabbat.php`, `disableShabbat.php`, `setFixedTemperature.php`, `turnOffFixedTemperature.php`, plus removed 2022 `getSettings.php` (git `d6a67d4` → `b9d9d92`) |
| `/V2/*` (`homebridge-dolphin`) | `email` + `secretKey` (`dlph_...` from `getSecretKey.php`) | `getSecretKey.php`, `getMainScreenData.php`, `setFixedTemperature.php`, `turnOnManually.php`, `turnOffManually.php`, `getAmountOfShowers.php` |

---

## 6. Uncaptured / Open Questions

- Exact endpoints for mutating settings (`isShabbatEnabled`, `isLegionella`, `maxManualDuration`), updating notification preferences, and Dolphin Plus paid features (`isTemperatureReduction`, `maxShowers` non-zero values).
- Session token TTL / expiration behavior (other than handling `"Error": "authentication failed"` via re-login).
- Exact behavior of `editFixedTemperatureTimer.php` / `setFixedTemperatureTimer.php` when `appVersion` is omitted or mismatched, and whether `enableFixedTemperatureTimer.php` requires `appVersion`.
- Exact behavior when turning off immediate `/HA/V1/turnOffFixedTemperature.php` while a fixed-period timer (`fixedTemperatureTimerID`) is active.
- Exact `getTimers.php` / `getFixedTemperatureTimers.php` behavior for multi-device accounts and error payloads for invalid IDs or out-of-bounds values.
