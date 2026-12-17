from __future__ import annotations

import logging
from typing import Any, Callable

from homeassistant.components.sensor import (
    SensorEntity,
    SensorDeviceClass,
    SensorStateClass,
)
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.helpers.entity import EntityCategory

from .aiohtp1 import Htp1
from .const import DIRAC_FILTER_NAMES, DOMAIN
from .entity import htp1_device_info
from .peak import PEAK_SUBJECT

_LOGGER = logging.getLogger(__name__)

UPMIX_DISPLAY = {
    "off": "No Upmix",
    "native": "Auto",
    "dolby": "Dolby Surround",
    "dts": "DTS Neural:X",
    "auro": "Auro-3D",
    "mono": "All Mono",
    "stereo": "All Stereo",
}

LOUDNESS_CURVE_DISPLAY = {
    "iso": "ISO 226:2003",
    "vintage": "Vintage",
    "vintageCustom": "Vintage Custom",
}

NIGHT_MODE_DISPLAY = {
    "off": "Off",
    "on": "On",
    "auto": "Auto",
}

# /status/SurroundMode is display text built by the device (mso.cpp getSurroundMode),
# not an MSO selection value. Labels follow the front-panel status page.
SURROUND_MODE_DISPLAY = {
    "Direct": "No Upmix",
    "Native": "No Upmix",
    "Native Dolby": "Native",
    "Native DTS": "Native",
    "Native Dolby ATMOS": "Native",
    "Native DTS:X": "Native",
    "Dolby Surround": "Dolby Surround",
    "DTS Neural:X": "DTS Neural:X",
    "Auro3D": "Auro-3D",
    "AuroMatic": "Auromatic",
    "MultiChannel Stereo": "All Stereo",
    "MultiChannel Mono": "All Mono",
    "Wide Synth": "Wide Synth",
    "unrecognized": "None",
}



SENSOR_DEFINITIONS = [
    {
        "key": "power",
        "name": "Power",
        "path": "/powerIsOn",
        "value_fn": lambda htp1: STATE_ON if htp1.power else STATE_OFF,
        "icon": "mdi:power",
    },
    {
        "key": "volume",
        "name": "Volume",
        "path": "/volume",
        "value_fn": lambda htp1: htp1.volume,
        "native_unit_of_measurement": "dB",
        "device_class": SensorDeviceClass.SOUND_PRESSURE,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:volume-high",
    },
    {
        "key": "mute",
        "name": "Mute",
        "path": "/muted",
        "value_fn": lambda htp1: STATE_ON if htp1.muted else STATE_OFF,
        "icon": "mdi:volume-off",
    },
    {
        "key": "secondary_volume",
        "name": "Mix Out Volume",
        "path": "/secondaryVolume",
        "value_fn": lambda htp1: htp1.secondary_volume,
        "native_unit_of_measurement": "dB",
        "device_class": SensorDeviceClass.SOUND_PRESSURE,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:volume-high",
    },
    {
        "key": "secondary_poweron_volume",
        "name": "Mix Out Power On Volume",
        "path": "/secondaryPowerOnVolume",
        "value_fn": lambda htp1: htp1.secondary_poweron_volume,
        "native_unit_of_measurement": "dB",
        "device_class": SensorDeviceClass.SOUND_PRESSURE,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:volume-high",
    },
    {
        "key": "secondary_muted",
        "name": "Mix Out Mute",
        "path": "/secondaryMuted",
        "value_fn": lambda htp1: STATE_ON if htp1.secondary_muted else STATE_OFF,
        "icon": "mdi:volume-off",
    },
    {
        "key": "dialogenh",
        "name": "Dialog Enhance",
        "path": "/dialogEnh",
        "value_fn": lambda htp1: htp1.dialogenh,
        "native_unit_of_measurement": "dB",
        "device_class": SensorDeviceClass.SOUND_PRESSURE,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:volume-high",
    },
    {
        "key": "input",
        "name": "Input",
        "path": "/input",
        "value_fn": lambda htp1: htp1.input,
        "icon": "mdi:format-list-bulleted",
    },
    {
        "key": "upmix",
        "name": "Upmix",
        "path": "/upmix/select",
        "value_fn": lambda htp1: (
            UPMIX_DISPLAY.get(htp1.upmix, htp1.upmix) if htp1.upmix is not None else None
        ),
        "icon": "mdi:arrow-expand-up",
    },
    {
        "key": "bass_level",
        "name": "Bass Level",
        "path": "/eq/bass/level",
        "value_fn": lambda htp1: htp1.bass_level,
        "native_unit_of_measurement": "dB",
        "device_class": SensorDeviceClass.SOUND_PRESSURE,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:knob",
    },
    {
        "key": "bass_frequency",
        "name": "Bass Corner Frequency",
        "path": "/eq/bass/freq",
        "value_fn": lambda htp1: htp1.bass_frequency,
        "native_unit_of_measurement": "Hz",
        "device_class": SensorDeviceClass.FREQUENCY,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:sine-wave",
    },
    {
        "key": "treble_level",
        "name": "Treble Level",
        "path": "/eq/treble/level",
        "value_fn": lambda htp1: htp1.treble_level,
        "native_unit_of_measurement": "dB",
        "device_class": SensorDeviceClass.SOUND_PRESSURE,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:knob",
    },
    {
        "key": "treble_frequency",
        "name": "Treble Corner Frequency",
        "path": "/eq/treble/freq",
        "value_fn": lambda htp1: htp1.treble_frequency,
        "native_unit_of_measurement": "Hz",
        "device_class": SensorDeviceClass.FREQUENCY,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:sine-wave",
    },
    {
        "key": "display_brightness",
        "name": "Display Brightness",
        "path": "/hw/fpBright",
        "value_fn": lambda htp1: htp1.display_brightness,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:brightness-4",
    },
    {
        "key": "tone_control",
        "name": "Tone Control",
        "path": "/eq/tc",
        "value_fn": lambda htp1: STATE_ON if htp1.tone_control else STATE_OFF,
        "icon": "mdi:music-note",
    },
    {
        "key": "widesynth",
        "name": "Wide Synth",
        "path": "/upmix/dts/ws",
        "value_fn": lambda htp1: STATE_ON if htp1.widesynth else STATE_OFF,
        "icon": "mdi:arrow-split-vertical",
    },
    {
        "key": "aurohs",
        "name": "Auro High Sides",
        "path": "/upmix/auro/highSides",
        "value_fn": lambda htp1: STATE_ON if htp1.aurohs else STATE_OFF,
        "icon": "mdi:align-vertical-top",
    },
    {
        "key": "loudness_cal",
        "name": "Loudness Calibration",
        "path": "/loudnessCal",
        "value_fn": lambda htp1: htp1.loudness_cal,
        "native_unit_of_measurement": "dB",
        "device_class": SensorDeviceClass.SOUND_PRESSURE,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:knob",
    },
    {
        "key": "loudness_status",
        "name": "Loudness Status",
        "path": "/loudness",
        "value_fn": lambda htp1: htp1.loudness_raw,
        "icon": "mdi:ear-hearing",
    },
    {
        "key": "loudness_curve",
        "name": "Loudness Curve",
        "path": "/lcvc/selectedCurve",
        "value_fn": lambda htp1: (
            LOUDNESS_CURVE_DISPLAY.get(htp1.lcvc_selected_curve, htp1.lcvc_selected_curve)
            if htp1.lcvc_selected_curve is not None
            else None
        ),
        "icon": "mdi:chart-bell-curve",
    },
    {
        "key": "night_mode",
        "name": "Night Mode",
        "path": "/night",
        "value_fn": lambda htp1: (
            NIGHT_MODE_DISPLAY.get(str(htp1.night_mode), str(htp1.night_mode))
            if htp1.night_mode is not None
            else None
        ),
        "icon": "mdi:weather-night",
    },
    {
        "key": "lipsync_delay",
        "name": "Input Delay",
        "path": "/cal/lipsync",
        "value_fn": lambda htp1: htp1.lipsync_delay,
        "native_unit_of_measurement": "ms",
        "device_class": SensorDeviceClass.DURATION,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:knob",
    },
    {
        "key": "video_resolution",
        "name": "Video Resolution",
        "path": "/videostat/VideoResolution",
        "value_fn": lambda htp1: htp1.video_resolution,
        "icon": "mdi:television",
        "entity_category": EntityCategory.DIAGNOSTIC,
    },
    {
        "key": "video_colorspace",
        "name": "Video Color Space",
        "path": "/videostat/VideoColorSpace",
        "value_fn": lambda htp1: htp1.video_colorspace,
        "icon": "mdi:television",
        "entity_category": EntityCategory.DIAGNOSTIC,
    },
    {
        "key": "video_mode",
        "name": "Video Mode",
        "path": "/videostat/VideoMode",
        "value_fn": lambda htp1: htp1.video_mode,
        "icon": "mdi:television",
        "entity_category": EntityCategory.DIAGNOSTIC,
    },
    {
        "key": "video_bitdepth",
        "name": "Video Bit Depth",
        "path": "/videostat/VideoBitDepth",
        "value_fn": lambda htp1: htp1.video_bitdepth,
        "icon": "mdi:television",
        "entity_category": EntityCategory.DIAGNOSTIC,
    },
    {
        "key": "video_hdrstatus",
        "name": "Video HDR Status",
        "path": "/videostat/HDRstatus",
        "value_fn": lambda htp1: htp1.video_hdrstatus,
        "icon": "mdi:television",
        "entity_category": EntityCategory.DIAGNOSTIC,
    },
    {
        "key": "sourceprogram",
        "name": "Audio Source Program",
        "path": "/status/DECSourceProgram",
        "value_fn": lambda htp1: htp1.sourceprogram,
        "icon": "mdi:speaker",
        "entity_category": EntityCategory.DIAGNOSTIC,
    },
    {
        "key": "surroundmode",
        "name": "Audio Surround Mode",
        "path": "/status/SurroundMode",
        "value_fn": lambda htp1: SURROUND_MODE_DISPLAY.get(htp1.surroundmode, htp1.surroundmode),
        "icon": "mdi:speaker",
        "entity_category": EntityCategory.DIAGNOSTIC,
    },
    {
        "key": "decsamplerate",
        "name": "Audio Samplerate",
        "path": "/status/DECSampleRate",
        "value_fn": lambda htp1: htp1.decsamplerate,
        "icon": "mdi:speaker",
        "entity_category": EntityCategory.DIAGNOSTIC,
    },
    {
        "key": "decprogramformat",
        "name": "Audio Program Format",
        "path": "/status/DECProgramFormat",
        "value_fn": lambda htp1: htp1.decprogramformat,
        "icon": "mdi:speaker",
        "entity_category": EntityCategory.DIAGNOSTIC,
    },
    {
        "key": "currentLayout",
        "name": "Speaker layout",
        "path": "/cal/currentLayout",
        "value_fn": lambda htp1: htp1.currentlayout,
        "icon": "mdi:speaker",
        "entity_category": EntityCategory.DIAGNOSTIC,
    },
    {
        "key": "enclisteningformat",
        "name": "Audio Listening Format",
        "path": "/status/ENCListeningFormat",
        "value_fn": lambda htp1: htp1.enclisteningformat,
        "icon": "mdi:speaker",
        "entity_category": EntityCategory.DIAGNOSTIC,
    },
    {
        "key": "channeltrim_left",
        "name": "Trim Left",
        "path": "/channeltrim/channels/lf",
        "value_fn": lambda htp1: htp1.channeltrim_left,
        "native_unit_of_measurement": "dB",
        "suggested_display_precision": 2,
        "device_class": SensorDeviceClass.SOUND_PRESSURE,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:knob",
    },
    {
        "key": "channeltrim_right",
        "name": "Trim Right",
        "path": "/channeltrim/channels/rf",
        "value_fn": lambda htp1: htp1.channeltrim_right,
        "native_unit_of_measurement": "dB",
        "suggested_display_precision": 2,
        "device_class": SensorDeviceClass.SOUND_PRESSURE,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:knob",
    },
    {
        "key": "channeltrim_center",
        "name": "Trim Center",
        "path": "/channeltrim/channels/c",
        "value_fn": lambda htp1: htp1.channeltrim_center,
        "native_unit_of_measurement": "dB",
        "suggested_display_precision": 2,
        "device_class": SensorDeviceClass.SOUND_PRESSURE,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:knob",
    },
    {
        "key": "channeltrim_lfe",
        "name": "Trim LFE",
        "path": "/channeltrim/channels/lfe",
        "value_fn": lambda htp1: htp1.channeltrim_lfe,
        "native_unit_of_measurement": "dB",
        "suggested_display_precision": 2,
        "device_class": SensorDeviceClass.SOUND_PRESSURE,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:knob",
    },
    {
        "key": "channeltrim_rightsurround",
        "name": "Trim Right Surround",
        "path": "/channeltrim/channels/rs",
        "value_fn": lambda htp1: htp1.channeltrim_rightsurround,
        "native_unit_of_measurement": "dB",
        "suggested_display_precision": 2,
        "device_class": SensorDeviceClass.SOUND_PRESSURE,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:knob",
    },
    {
        "key": "channeltrim_leftsurround",
        "name": "Trim Left Surround",
        "path": "/channeltrim/channels/ls",
        "value_fn": lambda htp1: htp1.channeltrim_leftsurround,
        "native_unit_of_measurement": "dB",
        "suggested_display_precision": 2,
        "device_class": SensorDeviceClass.SOUND_PRESSURE,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:knob",
    },
    {
        "key": "channeltrim_rightback",
        "name": "Trim Right Back",
        "path": "/channeltrim/channels/rb",
        "value_fn": lambda htp1: htp1.channeltrim_rightback,
        "native_unit_of_measurement": "dB",
        "suggested_display_precision": 2,
        "device_class": SensorDeviceClass.SOUND_PRESSURE,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:knob",
    },
    {
        "key": "channeltrim_leftback",
        "name": "Trim Left Back",
        "path": "/channeltrim/channels/lb",
        "value_fn": lambda htp1: htp1.channeltrim_leftback,
        "native_unit_of_measurement": "dB",
        "suggested_display_precision": 2,
        "device_class": SensorDeviceClass.SOUND_PRESSURE,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:knob",
    },
    {
        "key": "channeltrim_ltf",
        "name": "Trim Left Top Front",
        "path": "/channeltrim/channels/ltf",
        "value_fn": lambda htp1: htp1.channeltrim_ltf,
        "native_unit_of_measurement": "dB",
        "suggested_display_precision": 2,
        "device_class": SensorDeviceClass.SOUND_PRESSURE,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:knob",
        "entity_registry_enabled_default": False,
    },
    {
        "key": "channeltrim_rtf",
        "name": "Trim Right Top Front",
        "path": "/channeltrim/channels/rtf",
        "value_fn": lambda htp1: htp1.channeltrim_rtf,
        "native_unit_of_measurement": "dB",
        "suggested_display_precision": 2,
        "device_class": SensorDeviceClass.SOUND_PRESSURE,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:knob",
        "entity_registry_enabled_default": False,
    },
    {
        "key": "channeltrim_ltm",
        "name": "Trim Left Top Middle",
        "path": "/channeltrim/channels/ltm",
        "value_fn": lambda htp1: htp1.channeltrim_ltm,
        "native_unit_of_measurement": "dB",
        "suggested_display_precision": 2,
        "device_class": SensorDeviceClass.SOUND_PRESSURE,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:knob",
        "entity_registry_enabled_default": False,
    },
    {
        "key": "channeltrim_rtm",
        "name": "Trim Right Top Middle",
        "path": "/channeltrim/channels/rtm",
        "value_fn": lambda htp1: htp1.channeltrim_rtm,
        "native_unit_of_measurement": "dB",
        "suggested_display_precision": 2,
        "device_class": SensorDeviceClass.SOUND_PRESSURE,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:knob",
        "entity_registry_enabled_default": False,
    },
    {
        "key": "channeltrim_ltr",
        "name": "Trim Left Top Rear",
        "path": "/channeltrim/channels/ltr",
        "value_fn": lambda htp1: htp1.channeltrim_ltr,
        "native_unit_of_measurement": "dB",
        "suggested_display_precision": 2,
        "device_class": SensorDeviceClass.SOUND_PRESSURE,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:knob",
        "entity_registry_enabled_default": False,
    },
    {
        "key": "channeltrim_rtr",
        "name": "Trim Right Top Rear",
        "path": "/channeltrim/channels/rtr",
        "value_fn": lambda htp1: htp1.channeltrim_rtr,
        "native_unit_of_measurement": "dB",
        "suggested_display_precision": 2,
        "device_class": SensorDeviceClass.SOUND_PRESSURE,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:knob",
        "entity_registry_enabled_default": False,
    },
    {
        "key": "channeltrim_lw",
        "name": "Trim Left Wide",
        "path": "/channeltrim/channels/lw",
        "value_fn": lambda htp1: htp1.channeltrim_lw,
        "native_unit_of_measurement": "dB",
        "suggested_display_precision": 2,
        "device_class": SensorDeviceClass.SOUND_PRESSURE,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:knob",
        "entity_registry_enabled_default": False,
    },
    {
        "key": "channeltrim_rw",
        "name": "Trim Right Wide",
        "path": "/channeltrim/channels/rw",
        "value_fn": lambda htp1: htp1.channeltrim_rw,
        "native_unit_of_measurement": "dB",
        "suggested_display_precision": 2,
        "device_class": SensorDeviceClass.SOUND_PRESSURE,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:knob",
        "entity_registry_enabled_default": False,
    },
    {
        "key": "channeltrim_lfh",
        "name": "Trim Left Front Height",
        "path": "/channeltrim/channels/lfh",
        "value_fn": lambda htp1: htp1.channeltrim_lfh,
        "native_unit_of_measurement": "dB",
        "suggested_display_precision": 2,
        "device_class": SensorDeviceClass.SOUND_PRESSURE,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:knob",
        "entity_registry_enabled_default": False,
    },
    {
        "key": "channeltrim_rfh",
        "name": "Trim Right Front Height",
        "path": "/channeltrim/channels/rfh",
        "value_fn": lambda htp1: htp1.channeltrim_rfh,
        "native_unit_of_measurement": "dB",
        "suggested_display_precision": 2,
        "device_class": SensorDeviceClass.SOUND_PRESSURE,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:knob",
        "entity_registry_enabled_default": False,
    },
    {
        "key": "channeltrim_lhb",
        "name": "Trim Left Height Back",
        "path": "/channeltrim/channels/lhb",
        "value_fn": lambda htp1: htp1.channeltrim_lhb,
        "native_unit_of_measurement": "dB",
        "suggested_display_precision": 2,
        "device_class": SensorDeviceClass.SOUND_PRESSURE,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:knob",
        "entity_registry_enabled_default": False,
    },
    {
        "key": "channeltrim_rhb",
        "name": "Trim Right Height Back",
        "path": "/channeltrim/channels/rhb",
        "value_fn": lambda htp1: htp1.channeltrim_rhb,
        "native_unit_of_measurement": "dB",
        "suggested_display_precision": 2,
        "device_class": SensorDeviceClass.SOUND_PRESSURE,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:knob",
        "entity_registry_enabled_default": False,
    },
    {
        "key": "cal_current_slot_name",
        "name": "Calibration Slot",
        "path": "/cal/currentdiracslot",
        "extra_paths": Htp1.CAL_SLOT_PATHS,
        "value_fn": lambda htp1: htp1.cal_current_slot_name,
        "icon": "mdi:playlist-check",
    },
    {
        "key": "dirac_filter_type",
        "name": "Dirac Filter Type",
        "path": "/cal/currentdiracslot",
        "extra_paths": Htp1.CAL_SLOT_PATHS,
        "value_fn": lambda htp1: (
            DIRAC_FILTER_NAMES.get(htp1.cal_current_filter_type, htp1.cal_current_filter_type)
            if htp1.cal_current_filter_type
            else "None"
        ),
        "icon": "mdi:alpha-d-box",
    },
    {
        "key": "peq_status",
        "name": "PEQ Status",
        "path": "/peq/peqsw",
        "value_fn": lambda htp1: STATE_ON if htp1.peq_status else STATE_OFF,
        "icon": "mdi:music-note",
    },
    {
        "key": "beq_active",
        "name": "BEQ Filter",
        "path": "/peq/beqActive",
        "value_fn": lambda htp1: htp1.beq_active or "None",
        "icon": "mdi:equalizer",
    },
    {
        "key": "shaker_mute",
        "name": "Seat Shaker Mute",
        "path": "/shaker/mute",
        "value_fn": lambda htp1: STATE_ON if htp1.shaker_mute else STATE_OFF,
        "icon": "mdi:vibrate-off",
    },
    {
        "key": "shaker_trim",
        "name": "Seat Shaker Trim",
        "path": "/shaker/trim",
        "value_fn": lambda htp1: htp1.shaker_trim,
        "icon": "mdi:vibrate",
    },
    {
        "key": "shaker_active_preset",
        "name": "Seat Shaker Active Preset",
        "path": "/shaker/activePreset",
        "value_fn": lambda htp1: str(int(htp1.shaker_active_preset) + 1) if htp1.shaker_active_preset is not None else None,
        "icon": "mdi:vibrate",
    },
    {
        "key": "shaker_output",
        "name": "Seat Shaker Output",
        "path": "/shaker/output",
        "value_fn": lambda htp1: {
            "off":     "Off",
            "nextsub": "Sub Out",
            "mono17":  "Mix Out",
            "diff17":  "Mix Out Diff",
        }.get(htp1.shaker_output, htp1.shaker_output),
        "icon": "mdi:vibrate",
    },
]

# Total delay per output channel: the Dirac delay plus the user delay of the
# selected slot, as the WebUI's Calibration page shows it. Labels as the Trim
# sensors; delays are per subwoofer, not LFE. Disabled by default.
TOTAL_DELAY_CHANNELS = (
    ("lf", "Left"), ("rf", "Right"), ("c", "Center"),
    ("ls", "Left Surround"), ("rs", "Right Surround"),
    ("lb", "Left Back"), ("rb", "Right Back"),
    ("ltf", "Left Top Front"), ("rtf", "Right Top Front"),
    ("ltm", "Left Top Middle"), ("rtm", "Right Top Middle"),
    ("ltr", "Left Top Rear"), ("rtr", "Right Top Rear"),
    ("lw", "Left Wide"), ("rw", "Right Wide"),
    ("lfh", "Left Front Height"), ("rfh", "Right Front Height"),
    ("lhb", "Left Height Back"), ("rhb", "Right Height Back"),
    ("sub1", "Sub 1"), ("sub2", "Sub 2"), ("sub3", "Sub 3"), ("sub4", "Sub 4"), ("sub5", "Sub 5"),
)

SENSOR_DEFINITIONS += [
    {
        "key": f"total_delay_{code}",
        "name": f"Total Delay {label}",
        "path": "/cal/currentdiracslot",
        "extra_paths": Htp1.total_delay_paths(code),
        "value_fn": lambda htp1, code=code: htp1.total_delay(code),
        "native_unit_of_measurement": "ms",
        "suggested_display_precision": 1,
        "device_class": SensorDeviceClass.DURATION,
        "state_class": SensorStateClass.MEASUREMENT,
        "icon": "mdi:timer-outline",
        "entity_registry_enabled_default": False,
    }
    for code, label in TOTAL_DELAY_CHANNELS
]


async def async_setup_entry(hass, entry, async_add_entities):
    htp1 = hass.data[DOMAIN][entry.entry_id]

    sensors = [
        Htp1Sensor(
            htp1=htp1,
            entry_id=entry.entry_id,
            **definition,
        )
        for definition in SENSOR_DEFINITIONS
    ]

    sensors += [
        Htp1PeakSensor(htp1, entry.entry_id, "peak_level"),
        Htp1PeakSensor(htp1, entry.entry_id, "peak_channel"),
    ]

    # Request an immediate first update so entities don't sit at unknown.
    async_add_entities(sensors, True)


class Htp1Sensor(SensorEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(
        self,
        htp1,
        entry_id: str,
        key: str,
        name: str,
        path: str,
        value_fn: Callable[[Any], Any],
        icon: str | None = None,
        native_unit_of_measurement: str | None = None,
        device_class: SensorDeviceClass | None = None,
        state_class: SensorStateClass | None = None,
        suggested_display_precision: int | None = None,
        entity_registry_enabled_default: bool = True,
        entity_category: EntityCategory | str | None = None,
        extra_paths: tuple[str, ...] = (),
    ):
        self._htp1 = htp1
        self._path = path
        self._paths = tuple(dict.fromkeys((path, *extra_paths)))
        self._value_fn = value_fn

        self._attr_unique_id = f"{entry_id}_{key}"
        self._attr_name = name
        self._attr_icon = icon
        self._attr_native_unit_of_measurement = native_unit_of_measurement
        self._attr_device_class = device_class
        self._attr_state_class = state_class
        self._attr_suggested_display_precision = suggested_display_precision
        self._attr_entity_registry_enabled_default = entity_registry_enabled_default

        # Keep backward compatibility with string categories, but prefer EntityCategory enums.
        if isinstance(entity_category, str):
            if entity_category.lower() == "diagnostic":
                self._attr_entity_category = EntityCategory.DIAGNOSTIC
            elif entity_category.lower() == "config":
                self._attr_entity_category = EntityCategory.CONFIG
            else:
                self._attr_entity_category = None
        else:
            self._attr_entity_category = entity_category

        self._attr_device_info = htp1_device_info(entry_id)

    @property
    def available(self) -> bool:
        return self._htp1.connected

    @property
    def native_value(self):
        try:
            return self._value_fn(self._htp1)
        except Exception:
            _LOGGER.debug("Failed to compute sensor value for %s (%s)", self.entity_id, self._path, exc_info=True)
            return None

    async def async_added_to_hass(self):
        # Subscribe to path updates from the device.
        # Callback is sync to avoid accidental coroutine creation if subscribe() calls it synchronously.
        # "#connection": values can differ after a reconnect, and are gone while disconnected.
        self._unsubs = [
            self._htp1.subscribe(p, self._handle_update) for p in (*self._paths, "#connection")
        ]

    async def async_will_remove_from_hass(self) -> None:
        for unsub in getattr(self, "_unsubs", []):
            if callable(unsub):
                try:
                    unsub()
                except Exception:
                    pass
        self._unsubs = []

    def _handle_update(self, value=None):
        # Schedule a state update on the HA loop.
        self.async_schedule_update_ha_state()


class Htp1PeakSensor(SensorEntity):
    """Highest output level of the last window, or the channel that had it.

    Disabled by default: while one of the peak entities is enabled and the unit
    is on, the integration reads the unit's meter feed (see peak.py).
    """

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_entity_registry_enabled_default = False

    def __init__(self, htp1, entry_id: str, key: str) -> None:
        self._htp1 = htp1
        self._key = key
        self._attr_unique_id = f"{entry_id}_{key}"
        self._attr_device_info = htp1_device_info(entry_id)
        if key == "peak_level":
            self._attr_name = "Peak Level"
            self._attr_icon = "mdi:waveform"
            self._attr_native_unit_of_measurement = "dBFS"
            self._attr_state_class = SensorStateClass.MEASUREMENT
        else:
            self._attr_name = "Peak Channel"
            self._attr_icon = "mdi:speaker"
        self._unsubs: list[Callable[[], None]] = []

    @property
    def available(self) -> bool:
        return self._htp1.connected and self._htp1.peak.value is not None

    @property
    def native_value(self):
        value = self._htp1.peak.value
        if value is None:
            return None
        return value["level"] if self._key == "peak_level" else value["channel"]

    async def async_added_to_hass(self) -> None:
        for subject in (PEAK_SUBJECT, "#connection"):
            self._unsubs.append(self._htp1.subscribe(subject, self._handle_update))
        self._htp1.peak.acquire()

    async def async_will_remove_from_hass(self) -> None:
        self._htp1.peak.release()
        for unsub in self._unsubs:
            unsub()
        self._unsubs = []

    def _handle_update(self, value=None) -> None:
        self.async_schedule_update_ha_state()
