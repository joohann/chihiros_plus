<p align="center">
  <img src="docs/images/banner.png" alt="Chihiros Plus. Your aquarium light in Home Assistant. Local Bluetooth, no cloud.">
</p>

<!-- ha-marketplace:exclude-start -->
<p align="center">
  <a href="https://my.home-assistant.io/redirect/marketplace_repository/?owner=joohann&repository=chihiros_plus&category=integration"><img src="https://my.home-assistant.io/badges/marketplace_repository.svg" height="48" alt="Open your Home Assistant instance and open a repository in the Marketplace."></a>
  <br>
  <sub>Opens Chihiros Plus in the Marketplace of your Home Assistant</sub>
</p>
<!-- ha-marketplace:exclude-end -->

<p align="center">
  <a href="https://github.com/joohann/chihiros_plus/releases/latest"><img src="https://img.shields.io/github/v/release/joohann/chihiros_plus?style=for-the-badge&color=f13f49&label=release" alt="Latest release"></a>
  <img src="https://img.shields.io/badge/Home%20Assistant-2026.3%2B-18bcf2?style=for-the-badge" alt="Home Assistant 2026.3 or newer">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-0a9d94?style=for-the-badge" alt="MIT license"></a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/panel-dark.png">
    <img src="docs/images/panel-light.png" alt="The Chihiros Plus panel on a laptop: today's light curve, brightness, colour channels and the active program">
  </picture>
</p>

## Will it work for me?

| Lamp | Status |
|---|---|
| WRGB II Slim | Tested on a real lamp |
| WRGB II Pro | Tested on a real lamp |
| Heater Pro (`DYHET…`) | Beta, untested by us: readings, target, power and warnings. Only in the beta version |
| Other Chihiros lights and dosers | Not supported yet |

You also need:

- **Home Assistant 2026.3** or newer, running all the time. It sends the
  schedule to the lamp live; the lamp does not store it.
- **Bluetooth close to the tank**: a local adapter or an
  [ESPHome Bluetooth proxy](https://esphome.io/components/bluetooth_proxy.html).
  Weak signal is the most common cause of problems.

Have another model? [Open an issue](https://github.com/joohann/chihiros_plus/issues)
if you can help test it.

## What you get

- **A full day of light.** Sunrise, full light, sunset and moonlight, with
  smooth transitions. Pick one of 11 programs.
- **A schedule that follows the sunset**, or fixed times if you prefer.
- **Moonlight your way.** All night, for a few hours, until a set time, or
  linked to a helper such as your night mode.
- **CO₂ in step with the light.** Link a switch and it goes on and off a set
  time before the light does.
- **Treatments that end by themselves.** Run a blackout or algae protection for
  a number of days, then return to your program.
- **Honest status.** The panel says "Confirmed by the lamp" only when the lamp
  acknowledged the command.
- **Automatic reconnect**, with a message to your phone if the lamp stays
  unreachable.
- **Several lamps, one aquarium.** Give them the same tank name and the panel
  controls them together.

The panel is available in English and Dutch.

<!-- ha-marketplace:exclude-start -->

## Install

1. Click the blue button at the top of this page. Or go to
   **Settings → Marketplace → Add from link** and enter
   `joohann/chihiros_plus`.
2. Select **Install**, and restart Home Assistant if it asks you to.

The Marketplace asks you to connect a GitHub account, because this project is
added from a link.

<details>
<summary><strong>Home Assistant 2026.10 or older, or installing by hand</strong></summary>

The Marketplace is built in since 2026.11. On older versions, add
`https://github.com/joohann/chihiros_plus` in HACS as a custom repository of
the type **Integration**.

By hand: copy `custom_components/chihiros_plus/` to
`config/custom_components/` and restart Home Assistant.

</details>

<!-- ha-marketplace:exclude-end -->

## Add your lamp

**Close the My Chihiros app first.** The lamp accepts one connection at a time.

<p align="center">
  <img src="docs/images/add-lamp.gif" alt="Adding a lamp: under Settings, Devices and services, select Add on the discovered lamp and confirm. Open Chihiros Plus in the sidebar, name the aquarium, pick a program and select Apply.">
</p>

Not discovered? Choose **Settings → Devices & services → Add integration →
Chihiros Plus**. Everything else is behind the gear in the panel, for
administrators.

## Programs

| Program | What it does |
|---|---|
| Natural Day | Balanced day, a good start |
| Plant Growth | Higher intensity, no moonlight of its own |
| Low Tech | Gentle light with long transitions |
| High Tech | The strongest program |
| Siesta | A day with a dark break in the early afternoon |
| Cloudy Day | Dim and slightly cooler |
| Plant Recovery | Moderate and steady |
| Vacation | Short, dim day while you are away |
| Moonlight | Only a soft evening glow |
| Algae Protection | Short, dim day with a dark break |
| Blackout | Completely dark |

Programs are careful starting points, not guarantees. Algae Protection and
Blackout support other measures and do not cure algae. A blackout also stresses
your plants.

## Use it in automations

Each lamp is a device with a light, a program selector, sliders for red, green,
blue and white, sensors, and buttons for things like maintenance and reconnect.

This starts a three-day blackout. Replace the entity with your own lamp:

```yaml
action: chihiros_plus.start_blackout
target:
  entity_id: light.your_lamp
data:
  days: 3
```

<details>
<summary><strong>All actions</strong></summary>

| Action | What it does |
|---|---|
| `chihiros_plus.apply_preset` | Switch to a program |
| `chihiros_plus.set_rgbw` | Set red, green, blue and white yourself |
| `chihiros_plus.start_algae_protection` | Run Algae Protection for a number of days |
| `chihiros_plus.start_blackout` | Run Blackout for a number of days |
| `chihiros_plus.emergency_off` | Switch off right away. Check *Output confirmed* for the result |
| `chihiros_plus.sync_time` | Set the lamp's clock to Home Assistant's time |
| `chihiros_plus.set_panel_enabled` | Choose whether the gear on the integration page opens the panel (administrators) |

</details>

## Good to know

**If the lamp can't be reached, it stays at its last brightness.** The same
happens while Home Assistant is not running. The program continues once the
connection is back. Home Assistant shows a notice after 2 minutes without
contact and updates it at 10 and 30 minutes.

## Troubleshooting

<details>
<summary><strong>The lamp is not found</strong></summary>

Close the My Chihiros app on every phone and tablet, check that the lamp has
power, and move a Bluetooth adapter or proxy closer.

</details>

<details>
<summary><strong>It keeps reconnecting, or the log shows <code>ESP_GATT_ERROR</code></strong></summary>

The signal is probably too weak. Being found works from far away, but a
connection needs roughly −80 dBm or better. A small ESP32 Bluetooth proxy next
to the tank is the best fix. Old CSR8510 USB dongles are unreliable; a Realtek
RTL8761B dongle works better.

</details>

<details>
<summary><strong>The panel does not load</strong></summary>

Refresh the browser without its cache first. Still empty? Run
`chihiros_plus.set_panel_enabled` with `enabled: false`. The gear on the
integration page then opens a simple options window.

</details>

<details>
<summary><strong>Reporting a problem</strong></summary>

On the integration page, open the ⋮ menu and choose **Enable debug logging**.
Repeat the problem, then switch it off to download the log. Download the
**diagnostics** from the same page. Check the log for private details before you
attach both to an [issue](https://github.com/joohann/chihiros_plus/issues).

</details>

## Credits

The Bluetooth protocol builds on public research, especially
[TheMicDiet/chihiros-led-control](https://github.com/TheMicDiet/chihiros-led-control).
Chihiros Plus is an independent, unofficial project and is not affiliated with
Chihiros.

[Changelog](CHANGELOG.md) · [MIT license](LICENSE) © Johann Huwaë
