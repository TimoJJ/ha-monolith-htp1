## Home Assistant integration for the Monoprice Monolith HTP-1

Control and monitor a [Monoprice HTP-1](https://www.monoprice.com/product?p_id=37887) home theater processor from [Home Assistant](https://www.home-assistant.io/). The integration talks to the HTP-1 over the local network and follows its state live; no cloud service is needed.

Full functionality needs HTP-1 firmware 2.2.1 or later.

**What you get**

- **Media player:** power, volume (as a percentage), mute, input and upmix (sound mode).
- **Sound:** volume in dB as on the HTP-1, upmix modes with AuroMatic preset and strength, Auro high sides, night mode, dialnorm, dialog enhance, loudness (curve and calibration), bass and treble tone controls, input delay (lipsync) and channel trims.
- **Dirac Live:** calibration slot by name and filter type, Dirac on / bypass / off, the filter type of the selected slot, and the total delay of each channel (Dirac Live plus user delay, disabled by default).
- **Bass EQ (BEQ):** search the BEQ catalogue and load or clear bass correction filters.
- **Seat Shaker and Mix Out:** mute, trim and preset of the Seat Shaker; Mix Out volume, power-on volume and mute.
- **Amp triggers 1–4** with the real output state.
- **Peak level and clipping** of the outputs.
- **Status:** input and output audio format, video resolution and HDR, speaker layout.

<!-- ha-marketplace:exclude-start -->
## Installation

### Marketplace (Home Assistant 2026.11 or later)

1. In Home Assistant, go to **Settings → Marketplace**. The first time, read the notice and accept it.
2. Search for "Monoprice HTP-1" and select **Install**.
3. Follow the setup flow and enter your HTP-1's IP address, or add the unit from **Settings → Devices & Services**, where Home Assistant shows it as discovered.

### HACS (Home Assistant 2026.10 or earlier)

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=TimoJJ&repository=ha-monolith-htp1&category=integration)

1. Make sure [HACS](https://hacs.xyz/) is installed in your Home Assistant instance.
2. In Home Assistant, open **HACS**, search for "Monoprice HTP-1" and click **Download**.
3. Restart Home Assistant.
4. Go to **Settings → Devices & Services**. Add the HTP-1 shown as discovered, or select **Add Integration**, search for "Monoprice", and enter your HTP-1's IP address.

### Manual installation (alternative)

1. Download `monoprice_htp1.zip` from the [latest release](https://github.com/TimoJJ/ha-monolith-htp1/releases/latest).
2. Create the folder `custom_components/monoprice_htp1` under your Home Assistant configuration directory and unzip the file into it.
3. Restart Home Assistant.
4. Go to **Settings → Devices & Services**. Add the HTP-1 shown as discovered, or select **Add Integration**, search for "Monoprice", and enter your HTP-1's IP address.

## Updating

**Via Marketplace or HACS:** an update notification is shown when a new version is released. Install the update, then restart Home Assistant.

**Manual:** Delete the contents of `custom_components/monoprice_htp1`, unzip the new `monoprice_htp1.zip` into it, and restart Home Assistant.

<!-- ha-marketplace:exclude-end -->

After the integration is added, the entities appear in about 10-15 seconds.

## Bass EQ (BEQ)

The integration can load [BEQ](https://beqcatalogue.readthedocs.io/) bass correction filters onto the HTP-1 with the `monoprice_htp1.load_beq_filter` and `monoprice_htp1.clear_beq_filter` services. See [docs/BEQ.md](https://github.com/TimoJJ/ha-monolith-htp1/blob/main/docs/BEQ.md) for usage and automation examples.

## Peak level and clipping

Three entities report how hot the HTP-1 outputs run: **Peak Level** (highest output level in dBFS over a 2 s window), **Peak Channel** (the output that had it) and **Clipping** (on when an output clipped, and for 10 s after it; the attributes name the outputs and the level). Clipping is enabled by default; Peak Level and Peak Channel are disabled by default. While one of them is enabled and the HTP-1 is on, the integration reads the unit's output meter feed (port 8081). They need an HTP-1 firmware with that feed (the live channel level meters of the WebUI); on older firmware they stay unavailable.

Peak Level and Peak Channel can change every 2 s while audio plays and add many rows to the Home Assistant database; if you only want to know when the outputs clip, keep them disabled and use Clipping alone (the default). To keep the peak sensors out of the history, exclude them in the recorder configuration.

## Screens


![Screenshot 1](assets/pic1.png)  ![Screenshot 2](assets/pic2.png)

<br>

![Screenshot 3](assets/pic3.png)  ![Screenshot 4](assets/pic4.png)


## Credits

https://github.com/ross/ha-monoprice-htp1 — used as a starting point.

