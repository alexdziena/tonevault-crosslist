"""Fuzzy category matcher mapping ToneVault gear categories to each marketplace's taxonomy."""

from __future__ import annotations

import difflib
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple


# Official Meta Facebook Product Categories (en_US) for Musical Instruments & Audio
# Source: https://www.facebook.com/products/categories/en_US.txt
FACEBOOK_PRODUCT_CATEGORIES: List[Dict[str, Any]] = [
    {
        "id": "133",
        "name": "Musical Instruments > Pro Audio Equipment",
        "keywords": (
            "pro audio",
            "studio",
            "effects",
            "effect",
            "pedal",
            "pedals",
            "stompbox",
            "overdrive",
            "distortion",
            "fuzz",
            "delay",
            "reverb",
            "chorus",
            "multi effects",
            "multi-effects",
            "processor",
            "rack",
            "amplifier",
            "amplifiers",
            "amp",
            "amps",
            "combo",
            "cabinet",
            "mixer",
            "dj",
            "turntable",
            "microphone",
            "mic",
            "preamp",
            "interface",
            "monitor",
            "pa",
            "compressor",
            "equalizer",
            "eq",
            "signal processor",
            "recorder",
        ),
    },
    {
        "id": "135",
        "name": "Musical Instruments > Guitars & Basses",
        "keywords": (
            "electric guitar",
            "acoustic guitar",
            "classical guitar",
            "guitar",
            "guitars",
            "bass",
            "basses",
            "bass guitar",
            "stratocaster",
            "telecaster",
            "les paul",
            "hollowbody",
            "semi-hollow",
        ),
    },
    {
        "id": "138",
        "name": "Musical Instruments > Pianos & Keyboard Instruments",
        "keywords": (
            "synth",
            "synths",
            "synthesizer",
            "synthesizers",
            "keyboard",
            "keyboards",
            "piano",
            "pianos",
            "organ",
            "midi",
            "controller",
            "workstation",
            "eurorack",
            "modular",
            "sampler",
            "groovebox",
            "rhodes",
            "wurlitzer",
        ),
    },
    {
        "id": "137",
        "name": "Musical Instruments > Drums & Percussion Instruments",
        "keywords": (
            "drum",
            "drums",
            "percussion",
            "cymbal",
            "cymbals",
            "snare",
            "kick",
            "drum kit",
            "drum machine",
            "electronic drums",
            "cajon",
            "conga",
            "bongo",
            "timpani",
        ),
    },
    {
        "id": "134",
        "name": "Musical Instruments > Music Accessories",
        "keywords": (
            "accessories",
            "accessory",
            "tuner",
            "metronome",
            "strap",
            "stand",
            "case",
            "gig bag",
            "strings",
            "picks",
            "capo",
            "pedalboard",
            "footswitch",
            "parts",
            "pickup",
            "pickups",
            "tubes",
            "knobs",
        ),
    },
    {
        "id": "136",
        "name": "Musical Instruments > Brass Instruments",
        "keywords": ("brass", "trumpet", "trombone", "french horn", "tuba", "cornet", "flugelhorn", "euphonium"),
    },
    {
        "id": "139",
        "name": "Musical Instruments > Woodwind Instruments",
        "keywords": ("woodwind", "woodwinds", "saxophone", "sax", "clarinet", "flute", "oboe", "bassoon", "piccolo"),
    },
    {
        "id": "140",
        "name": "Musical Instruments > String Instruments",
        "keywords": ("string", "strings", "violin", "viola", "cello", "banjo", "mandolin", "ukulele", "harp", "fiddle", "upright bass"),
    },
    {
        "id": "141",
        "name": "Musical Instruments",
        "keywords": ("musical", "instrument", "instruments", "music", "gear"),
    },
    {
        "id": "204",
        "name": "Electronics > Home Audio & Video",
        "keywords": ("home audio", "receiver", "hi-fi", "hifi", "stereo", "speakers", "subwoofer", "turntable"),
    },
    {
        "id": "203",
        "name": "Electronics > Portable Audio & Video",
        "keywords": ("portable audio", "headphones", "earphones", "in-ear", "iem", "field recorder"),
    },
    {
        "id": "236",
        "name": "Electronics > Accessories > Cables, Chargers & Adapters",
        "keywords": ("cable", "cables", "xlr", "patch cable", "adapter", "charger"),
    },
    {
        "id": "234",
        "name": "Electronics > Accessories > Batteries & Power Supplies",
        "keywords": ("power supply", "power supplies", "battery", "isolated power"),
    },
]

# Official Google Product Taxonomy (en-US) for Facebook's `category` (Google Product Category) field
GOOGLE_PRODUCT_CATEGORIES: List[Dict[str, Any]] = [
    {
        "id": "80",
        "name": "Arts & Entertainment > Hobbies & Creative Arts > Musical Instruments > String Instruments > Guitars",
        "keywords": ("electric guitar", "acoustic guitar", "classical guitar", "guitar", "guitars", "bass guitar", "basses"),
    },
    {
        "id": "78",
        "name": "Arts & Entertainment > Hobbies & Creative Arts > Musical Instruments > String Instruments > Upright Basses",
        "keywords": ("upright bass", "double bass", "contrabass"),
    },
    {
        "id": "77",
        "name": "Arts & Entertainment > Hobbies & Creative Arts > Musical Instruments > String Instruments",
        "keywords": ("string instrument", "violin", "cello", "banjo", "mandolin", "ukulele", "harp"),
    },
    {
        "id": "59",
        "name": "Arts & Entertainment > Hobbies & Creative Arts > Musical Instrument & Orchestra Accessories > Musical Instrument Amplifiers",
        "keywords": ("amplifier", "amplifiers", "amp", "amps", "guitar amp", "bass amp", "tube amp", "combo amp", "amp head", "cabinet"),
    },
    {
        "id": "55",
        "name": "Arts & Entertainment > Hobbies & Creative Arts > Musical Instrument & Orchestra Accessories",
        "keywords": (
            "effects",
            "effect",
            "pedal",
            "pedals",
            "effects pedals",
            "stompbox",
            "overdrive",
            "distortion",
            "fuzz",
            "delay",
            "reverb",
            "multi effects",
            "pedalboard",
            "musical instrument accessories",
            "music accessories",
            "tuner",
            "strap",
            "case",
        ),
    },
    {
        "id": "6003",
        "name": "Arts & Entertainment > Hobbies & Creative Arts > Musical Instruments > Electronic Musical Instruments > Sound Synthesizers",
        "keywords": ("synth", "synths", "synthesizer", "synthesizers", "eurorack", "modular", "analog synth", "digital synth", "workstation"),
    },
    {
        "id": "74",
        "name": "Arts & Entertainment > Hobbies & Creative Arts > Musical Instruments > Electronic Musical Instruments > Musical Keyboards",
        "keywords": ("keyboard", "keyboards", "digital piano", "stage piano", "organ", "electric piano"),
    },
    {
        "id": "6002",
        "name": "Arts & Entertainment > Hobbies & Creative Arts > Musical Instruments > Electronic Musical Instruments > MIDI Controllers",
        "keywords": ("midi", "midi controller", "pad controller", "sequencer"),
    },
    {
        "id": "245",
        "name": "Arts & Entertainment > Hobbies & Creative Arts > Musical Instruments > Electronic Musical Instruments > Audio Samplers",
        "keywords": ("sampler", "drum machine", "groovebox", "mpc"),
    },
    {
        "id": "2518",
        "name": "Arts & Entertainment > Hobbies & Creative Arts > Musical Instruments > Percussion > Drum Kits",
        "keywords": ("drums", "drum kit", "drums & percussion", "snare", "cymbal", "acoustic drums"),
    },
    {
        "id": "2856",
        "name": "Arts & Entertainment > Hobbies & Creative Arts > Musical Instruments > Percussion > Electronic Drums",
        "keywords": ("electronic drums", "e-drum", "drum pad", "v-drums"),
    },
    {
        "id": "75",
        "name": "Arts & Entertainment > Hobbies & Creative Arts > Musical Instruments > Percussion",
        "keywords": ("percussion", "cajon", "conga", "bongo", "tambourine", "xylophone"),
    },
    {
        "id": "76",
        "name": "Arts & Entertainment > Hobbies & Creative Arts > Musical Instruments > Pianos",
        "keywords": ("piano", "pianos", "grand piano", "upright piano"),
    },
    {
        "id": "63",
        "name": "Arts & Entertainment > Hobbies & Creative Arts > Musical Instruments > Brass Instruments",
        "keywords": ("brass", "trumpet", "trombone", "horn", "tuba"),
    },
    {
        "id": "87",
        "name": "Arts & Entertainment > Hobbies & Creative Arts > Musical Instruments > Woodwinds",
        "keywords": ("woodwind", "woodwinds", "saxophone", "clarinet", "flute", "oboe"),
    },
    {
        "id": "4921",
        "name": "Electronics > Audio > Audio Components > DJ & Specialty Audio",
        "keywords": ("dj", "dj mixer", "bpm", "turntable", "scratch", "controller", "crossfader", "club mixer"),
    },
    {
        "id": "2165",
        "name": "Electronics > Audio > Audio Components",
        "keywords": (
            "pro audio",
            "studio",
            "pro audio / studio",
            "signal processor",
            "reverb unit",
            "rackmount",
            "rack",
            "mixer",
            "preamp",
            "compressor",
            "equalizer",
            "audio interface",
            "dac",
            "studio monitor",
            "microphone",
        ),
    },
    {
        "id": "2154",
        "name": "Electronics > Audio > Public Address Systems",
        "keywords": ("pa system", "public address", "live sound", "powered speaker"),
    },
    {
        "id": "1420",
        "name": "Electronics > Audio > Audio Accessories",
        "keywords": ("audio cable", "xlr", "mic stand", "pop filter", "shock mount", "audio accessories"),
    },
    {
        "id": "54",
        "name": "Arts & Entertainment > Hobbies & Creative Arts > Musical Instruments",
        "keywords": ("musical instruments", "music", "gear"),
    },
]

# Curated fallback Etsy Seller Taxonomy nodes (used when live Etsy taxonomy hasn't been fetched)
ETSY_FALLBACK_CATEGORIES: List[Dict[str, Any]] = [
    {
        "id": "1164",
        "name": "Books, Movies & Music > Music > Musical Instruments > Guitars",
        "keywords": ("electric guitar", "acoustic guitar", "guitar", "guitars", "bass", "basses", "bass guitar"),
    },
    {
        "id": "1165",
        "name": "Books, Movies & Music > Music > Musical Instruments > Keyboards & Synthesizers",
        "keywords": ("synth", "synthesizer", "keyboard", "keyboards", "piano", "organ", "midi", "synths & keyboards"),
    },
    {
        "id": "1166",
        "name": "Books, Movies & Music > Music > Musical Instruments > Drums & Percussion",
        "keywords": ("drums", "percussion", "cymbal", "snare", "drum kit", "drums & percussion"),
    },
    {
        "id": "1167",
        "name": "Books, Movies & Music > Music > Musical Instruments > Amplifiers & Effects",
        "keywords": (
            "effects",
            "effect",
            "pedal",
            "pedals",
            "effects pedals",
            "stompbox",
            "overdrive",
            "distortion",
            "delay",
            "reverb",
            "multi-effects",
            "amplifier",
            "amplifiers",
            "amp",
        ),
    },
    {
        "id": "1168",
        "name": "Books, Movies & Music > Music > Musical Instruments > Sound & Audio Equipment",
        "keywords": (
            "pro audio",
            "studio",
            "pro audio / studio",
            "audio",
            "mixer",
            "dj",
            "microphone",
            "rack",
            "signal processor",
            "reverb unit",
            "interface",
            "preamp",
        ),
    },
    {
        "id": "1169",
        "name": "Books, Movies & Music > Music > Musical Instruments > Stringed Instruments",
        "keywords": ("violin", "cello", "banjo", "mandolin", "ukulele", "harp", "string"),
    },
    {
        "id": "1170",
        "name": "Books, Movies & Music > Music > Musical Instruments > Wind Instruments",
        "keywords": ("brass", "woodwind", "trumpet", "trombone", "saxophone", "clarinet", "flute"),
    },
    {
        "id": "1162",
        "name": "Books, Movies & Music > Music > Musical Instruments",
        "keywords": ("musical instruments", "music", "gear"),
    },
]

# Channel-specific official taxonomies for Reverb, eBay, Depop, and CSV/JSON export channels
CHANNEL_TAXONOMIES: Dict[str, List[Dict[str, Any]]] = {
    "facebook": FACEBOOK_PRODUCT_CATEGORIES,
    "etsy": ETSY_FALLBACK_CATEGORIES,
    "reverb": [
        {"id": "electric-guitars", "name": "Electric Guitars", "keywords": ("electric guitar", "strat", "tele", "les paul", "sg", "solid body")},
        {"id": "acoustic-guitars", "name": "Acoustic Guitars", "keywords": ("acoustic guitar", "dreadnought", "classical", "nylon")},
        {"id": "bass-guitars", "name": "Bass Guitars", "keywords": ("bass", "basses", "bass guitar", "precision bass", "jazz bass")},
        {"id": "amps", "name": "Amps", "keywords": ("amplifier", "amplifiers", "amp", "combo", "head", "cabinet", "tube amp")},
        {"id": "effects-and-pedals", "name": "Effects and Pedals", "keywords": ("effects", "pedals", "effects pedals", "stompbox", "overdrive", "distortion", "fuzz", "delay", "reverb", "multi-effects")},
        {"id": "keyboards-and-synths", "name": "Keyboards and Synths", "keywords": ("synth", "synths", "synthesizer", "keyboard", "keyboards", "piano", "organ", "midi", "eurorack")},
        {"id": "drums-and-percussion", "name": "Drums and Percussion", "keywords": ("drums", "percussion", "snare", "cymbal", "drum kit", "drum machine")},
        {"id": "pro-audio", "name": "Pro Audio", "keywords": ("pro audio", "studio", "rack", "processor", "mixer", "preamp", "interface", "compressor", "microphone", "monitor", "reverb unit")},
        {"id": "dj-and-lighting-gear", "name": "DJ and Lighting Gear", "keywords": ("dj", "dj mixer", "turntable", "bpm", "controller", "lighting")},
        {"id": "accessories", "name": "Accessories", "keywords": ("accessories", "cable", "stand", "case", "strap", "tuner", "power supply")},
        {"id": "band-and-orchestra", "name": "Band and Orchestra", "keywords": ("brass", "woodwind", "trumpet", "saxophone", "violin", "cello", "flute")},
    ],
    "ebay": [
        {"id": "33034", "name": "Musical Instruments & Gear > Guitars & Basses > Electric Guitars", "keywords": ("electric guitar", "electric guitars", "strat", "tele", "les paul")},
        {"id": "33021", "name": "Musical Instruments & Gear > Guitars & Basses > Acoustic Guitars", "keywords": ("acoustic guitar", "acoustic guitars", "classical guitar")},
        {"id": "4713", "name": "Musical Instruments & Gear > Guitars & Basses > Bass Guitars", "keywords": ("bass", "basses", "bass guitar")},
        {"id": "38072", "name": "Musical Instruments & Gear > Guitars & Basses > Guitar Amplifiers", "keywords": ("amplifier", "amplifiers", "amp", "combo", "tube amp", "cabinet")},
        {"id": "41419", "name": "Musical Instruments & Gear > Guitars & Basses > Parts & Accessories > Effects Pedals > Multi-Effects", "keywords": ("multi-effects", "multi effects", "rp-20", "9002pro", "guitar processor", "pedalboard processor")},
        {"id": "41416", "name": "Musical Instruments & Gear > Guitars & Basses > Parts & Accessories > Effects Pedals > Distortion & Overdrive", "keywords": ("overdrive", "distortion", "fuzz", "baatsin", "tube screamer", "ts9", "boost pedal")},
        {"id": "41415", "name": "Musical Instruments & Gear > Guitars & Basses > Parts & Accessories > Effects Pedals > Delay, Echo & Reverb", "keywords": ("delay pedal", "reverb pedal", "echo pedal", "bigsky", "strymon", "dd-3")},
        {"id": "22669", "name": "Musical Instruments & Gear > Guitars & Basses > Parts & Accessories > Effects Pedals > Other Guitar Effects Pedals", "keywords": ("effects", "pedal", "pedals", "effects pedals", "stompbox", "chorus", "phaser", "flanger", "tuner")},
        {"id": "38071", "name": "Musical Instruments & Gear > Pro Audio Equipment > Synthesizers", "keywords": ("synth", "synths", "synthesizer", "synthesizers", "eurorack", "modular", "control synthesizer", "cs2x", "prophet")},
        {"id": "38088", "name": "Musical Instruments & Gear > Pianos, Keyboards & Organs > Electronic Keyboards", "keywords": ("keyboard", "keyboards", "synths & keyboards", "digital piano", "midi keyboard")},
        {"id": "38097", "name": "Musical Instruments & Gear > Percussion > Drums > Sets & Kits", "keywords": ("drums", "percussion", "drums & percussion", "snare", "cymbal", "drum kit")},
        {"id": "23791", "name": "Musical Instruments & Gear > Pro Audio Equipment > Signal Processors/Rack Effects", "keywords": ("pro audio", "studio", "reverb unit", "rack", "signal processor", "midiverb", "compressor", "eq", "preamp")},
        {"id": "19699", "name": "Musical Instruments & Gear > DJ Equipment > DJ Mixers", "keywords": ("dj", "dj mixer", "bpm", "bpm 500", "gemini", "turntable", "dj controller")},
        {"id": "4785", "name": "Musical Instruments & Gear > Pro Audio Equipment > Live & Studio Mixers", "keywords": ("mixer", "mixing console", "studio mixer", "live mixer")},
        {"id": "123445", "name": "Musical Instruments & Gear > Pro Audio Equipment > Audio/MIDI Interfaces", "keywords": ("audio interface", "midi interface", "usb interface", "portman")},
        {"id": "29946", "name": "Musical Instruments & Gear > Pro Audio Equipment > Microphones & Wireless Systems", "keywords": ("microphone", "mic", "condenser", "dynamic mic", "wireless")},
    ],
    "depop": [
        {"id": "music-audio-equipment", "name": "Other > Music & Audio Equipment", "keywords": ("pro audio", "studio", "effects", "pedals", "amplifier", "amp", "dj", "mixer", "microphone", "reverb unit", "synth", "synthesizer")},
        {"id": "musical-instruments", "name": "Other > Musical Instruments", "keywords": ("electric guitar", "acoustic guitar", "guitar", "bass", "keyboard", "piano", "drums", "percussion", "brass", "woodwind", "instrument")},
        {"id": "music-accessories", "name": "Other > Electronics & Audio Accessories", "keywords": ("accessories", "cable", "strap", "case", "tuner", "headphones")},
    ],
    "sweetwater": [],  # Populated below from official SWEETWATER_GX_CATEGORIES (top_category, sub_category) slugs
    "mercari": [
        {"id": "merc-electric-guitars", "name": "Musical instruments > Guitars > Electric guitars", "keywords": ("electric guitar", "electric guitars")},
        {"id": "merc-acoustic-guitars", "name": "Musical instruments > Guitars > Acoustic guitars", "keywords": ("acoustic guitar", "acoustic guitars")},
        {"id": "merc-basses", "name": "Musical instruments > Guitars > Bass guitars", "keywords": ("bass", "basses", "bass guitar")},
        {"id": "merc-pedals", "name": "Musical instruments > Guitar & bass accessories > Guitar effects pedals", "keywords": ("effects", "pedal", "pedals", "effects pedals", "stompbox", "overdrive", "distortion", "multi-effects")},
        {"id": "merc-amps", "name": "Musical instruments > Amplifiers", "keywords": ("amplifier", "amplifiers", "amp", "combo", "cabinet")},
        {"id": "merc-synths", "name": "Musical instruments > Keyboards & synthesizers", "keywords": ("synth", "synths", "synthesizer", "keyboard", "keyboards", "piano", "midi")},
        {"id": "merc-drums", "name": "Musical instruments > Drums & percussion", "keywords": ("drums", "percussion", "snare", "cymbal", "drum kit")},
        {"id": "merc-studio", "name": "Musical instruments > Studio recording equipment", "keywords": ("pro audio", "studio", "reverb unit", "rack", "interface", "preamp", "microphone", "compressor", "mixer")},
        {"id": "merc-dj", "name": "Musical instruments > DJ equipment", "keywords": ("dj", "dj mixer", "bpm", "turntable", "controller")},
        {"id": "merc-acc", "name": "Musical instruments > Musical instrument accessories", "keywords": ("accessories", "cable", "stand", "case", "tuner", "strap")},
    ],
    "offerup": [
        {"id": "offerup-instruments", "name": "Musical instruments", "keywords": ("guitar", "bass", "synth", "keyboard", "piano", "drums", "percussion", "effects", "pedals", "amplifier", "amp", "musical")},
        {"id": "offerup-audio", "name": "Audio & speakers", "keywords": ("pro audio", "studio", "mixer", "dj", "bpm", "microphone", "monitor", "speaker", "reverb unit", "rack", "pa")},
        {"id": "offerup-electronics", "name": "Electronics", "keywords": ("electronics", "cable", "power supply", "adapter")},
    ],
    "poshmark": [
        {"id": "posh-audio", "name": "Electronics > Audio", "keywords": ("effects", "pedals", "pro audio", "studio", "synth", "keyboard", "mixer", "dj", "microphone", "amp", "headphones")},
        {"id": "posh-instruments", "name": "Other > Musical Instruments", "keywords": ("guitar", "bass", "drums", "percussion", "piano", "musical", "accessories")},
    ],
    "bonanza": [
        {"id": "bon-guitars", "name": "Musical Instruments & Gear > Guitars & Basses", "keywords": ("electric guitar", "acoustic guitar", "guitar", "bass", "basses")},
        {"id": "bon-pedals", "name": "Musical Instruments & Gear > Guitar Effects Pedals", "keywords": ("effects", "pedals", "stompbox", "overdrive", "distortion", "multi-effects")},
        {"id": "bon-amps", "name": "Musical Instruments & Gear > Guitar Amplifiers", "keywords": ("amplifier", "amplifiers", "amp", "combo", "cabinet")},
        {"id": "bon-keys", "name": "Musical Instruments & Gear > Keyboards & Synthesizers", "keywords": ("synth", "synthesizer", "keyboard", "piano", "midi")},
        {"id": "bon-drums", "name": "Musical Instruments & Gear > Percussion & Drums", "keywords": ("drums", "percussion", "snare", "cymbal")},
        {"id": "bon-audio", "name": "Musical Instruments & Gear > Pro Audio Equipment", "keywords": ("pro audio", "studio", "mixer", "dj", "microphone", "rack", "reverb unit")},
    ],
    "facebook_personal": [
        {"id": "fbp-guitars", "name": "Musical Instruments > Guitars & Basses", "keywords": ("electric guitar", "acoustic guitar", "guitar", "bass", "basses")},
        {"id": "fbp-amps", "name": "Musical Instruments > Amplifiers", "keywords": ("amplifier", "amplifiers", "amp", "combo", "cabinet")},
        {"id": "fbp-pedals", "name": "Musical Instruments > Pro Audio & Effects", "keywords": ("effects", "pedals", "stompbox", "overdrive", "distortion", "delay", "reverb", "multi-effects")},
        {"id": "fbp-synths", "name": "Musical Instruments > Pianos & Keyboards", "keywords": ("synth", "synthesizer", "keyboard", "keyboards", "piano", "midi")},
        {"id": "fbp-drums", "name": "Musical Instruments > Drums & Percussion", "keywords": ("drums", "percussion", "snare", "cymbal", "drum kit")},
        {"id": "fbp-proaudio", "name": "Electronics > Pro Audio Equipment", "keywords": ("pro audio", "studio", "mixer", "dj", "bpm", "microphone", "rack", "reverb unit", "interface")},
        {"id": "fbp-music", "name": "Musical Instruments", "keywords": ("musical instruments", "gear", "instrument")},
    ],
}

# Official Sweetwater Gear Exchange bulk-import category slugs
# Source: https://www.sweetwater.com/used/csv-cat-template (GX_Mass_Upload_categories.csv)
SWEETWATER_GX_CATEGORIES: Dict[str, Tuple[str, ...]] = {
    "guitars": (
        "electric-guitars",
        "solidbody-guitars",
        "hollowbody-guitars",
        "semi-hollow-guitars",
        "acoustic-guitars",
        "6-string-guitars",
        "12-string-guitars",
        "guitar-wireless-systems",
        "guitar-accessories",
        "guitar-cables",
        "guitar-capos",
        "guitar-cases-and-gig-bags",
        "guitar-slides",
        "guitar-stands",
        "guitar-straps",
        "guitar-tuners",
        "guitar-other",
        "guitar-parts",
        "replacement-guitar-necks",
        "guitar-pickguards",
        "guitar-pickups",
    ),
    "effects-and-pedals": (
        "bass-pedals",
        "acoustic-guitar-effects",
        "chorus-pedals",
        "compressor-and-eq-pedals",
        "distortion-overdrive-boost-and-fuzz-pedals",
        "flanger-pedals",
        "footswitch-and-selector-pedals",
        "volume-and-expression-pedals",
        "looper-pedals",
        "multi-effects-pedals",
        "pedal-accessories",
        "phaser-pedals",
        "other-effects",
        "reverb-and-delay-pedals",
        "tremolo-pedals",
        "wah-and-filter-pedals",
        "pedalboards-and-power-supplies",
        "harmony-pedals-and-processors",
        "guitar-preamps",
        "amp-and-cabinet-simulators",
        "noise-gate-and-suppressor-pedals",
        "synth-pedals",
    ),
    "amplifiers": (
        "guitar-amps",
        "guitar-amp-heads",
        "guitar-amp-cabinets",
        "guitar-combo-amps",
        "bass-guitar-amps",
        "bass-amp-cabinets",
        "bass-amp-heads",
        "bass-combo-amps",
        "amp-accessories",
        "bass-amp-accessories",
        "amplifiers-other",
    ),
    "bass-gear": (
        "bass-guitars",
        "4-string-bass-guitars",
        "5-string-bass-guitars",
        "6-plus-string-bass-guitars",
        "acoustic-bass-guitars",
        "fretless-bass-guitars",
        "bass-guitar-accessories",
        "bass-guitar-cases",
        "guitar-wireless-systems",
        "bass-guitar-other",
        "bass-guitar-pickups",
    ),
    "keyboards-and-synthesizers": (
        "synthesizers",
        "eurorack-modular-synths",
        "eurorack-modules",
        "pianos",
        "electric-organs",
        "portable-arranger-keyboards",
        "keyboard-workstations",
        "beat-production-equipment",
        "midi-controllers",
        "accordions",
        "keyboard-amps",
        "keyboard-accessories",
        "keyboard-other",
        "theremins",
    ),
    "microphones-and-wireless": (
        "condenser-microphones",
        "dynamic-microphones",
        "wireless-systems",
        "ribbon-microphones",
        "drum-microphones",
        "headset-microphones",
        "lavalier-microphones",
        "shotgun-microphones",
        "usb-microphones",
        "ipad-iphone-microphones",
        "microphone-accessories",
        "microphones-wireless-other",
    ),
    "live-sound-and-lighting": (
        "live-sound-mixers",
        "pa-systems-and-speakers",
        "live-sound-monitoring",
        "power-amplifiers",
        "lighting",
        "staging",
        "portable-racks-and-cases",
        "essential-audio-tools",
        "live-sound-lighting-other",
        "power-supplies",
        "direct-boxes",
    ),
    "studio-recording-gear": (
        "studio-mixers-and-control-surfaces",
        "headphones",
        "studio-monitors",
        "preamps-and-channel-strips",
        "signal-processors",
        "audio-interfaces",
        "computers",
        "ios-ipad",
        "studio-furniture-and-acoustic-treatments",
        "recorders",
        "video-equipment",
        "essential-audio-tools",
        "recording-other",
    ),
    "drums-and-percussion": (
        "acoustic-drums",
        "acoustic-drum-sets",
        "snare-drums",
        "bass-drums",
        "floor-toms",
        "mounted-toms",
        "specialty-drums",
        "electronic-drums",
        "electronic-drum-sets",
        "electronic-drum-modules",
        "electronic-drum-controllers-and-multipads",
        "drum-triggers-and-pads",
        "drum-machines-and-samplers",
        "drum-amplifiers",
        "drum-hardware",
        "drum-stands-and-mounts",
        "drum-thrones",
        "drum-pedals-and-beaters",
        "drum-clamps",
        "cymbals",
        "ride-cymbals",
        "crash-cymbals",
        "hi-hat-cymbals",
        "china-cymbals",
        "splash-cymbals",
        "cymbal-packs",
        "gongs",
        "electronic-cymbal-pads",
        "hand-drums",
        "cajons",
        "djembes",
        "bongos",
        "congas",
        "hand-drum-accessories",
        "world-percussion",
        "tambourines",
        "shakers",
        "cowbells",
        "timbales",
        "kalimbas",
        "chimes",
        "percussion-accessories",
        "drum-shields",
        "drum-cases-and-bags",
        "drumsticks-mallets-and-brushes",
        "drum-heads",
        "drum-replacement-parts",
        "drum-practice-pads",
        "drum-mutes-and-dampening-devices",
        "drum-keys-and-tuning-tools",
        "drum-accessory-hardware",
        "drum-percussion-other",
    ),
    "band-and-orchestra": (
        "woodwinds",
        "clarinets",
        "flutes",
        "piccolos",
        "saxophones",
        "oboes",
        "bassoons",
        "english-horns",
        "woodwind-cases-covers-and-bags",
        "woodwind-mouthpieces",
        "woodwind-accessories",
        "brass-instruments",
        "trumpets",
        "trombones",
        "french-horns",
        "tubas",
        "baritone-horns",
        "euphoniums",
        "flugelhorns",
        "bugles",
        "cornets",
        "alto-and-tenor-horns",
        "mellophones",
        "sousaphones",
        "brass-cases-covers-and-bags",
        "brass-mouthpieces",
        "brass-accessories",
        "orchestral-strings",
        "violins",
        "violas",
        "cellos",
        "double-bass",
        "orchestral-bows",
        "harps",
        "orchestral-accessories",
        "concert-percussion",
        "concert-bass-drums",
        "concert-snare-drums",
        "concert-toms",
        "timpani",
        "marimbas",
        "vibraphones",
        "bells-and-glockenspiels",
        "hand-and-mounted-percussion",
        "xylophones",
        "concert-percussion-accessories",
        "marching-percussion",
        "marching-bass-drums",
        "marching-snare-drums",
        "marching-tenor-drums",
        "marching-harnesses",
        "music-stands",
        "marching-drum-cases-covers-and-bags",
        "marching-percussion-accessories",
        "band-and-orchestra-other",
    ),
    "dj-electronic": (
        "dj-controllers",
        "dj-mixers",
        "dj-media-players",
        "dj-turntables",
        "midi-controllers",
        "beat-production-equipment",
        "sequencers",
        "dj-effects",
        "dj-headphones",
        "pa-systems-and-speakers",
        "dj-accessories",
        "dj-electronic-other",
    ),
    "folk-instruments": (
        "ukuleles",
        "banjos",
        "mandolins",
        "folk-instrument-accessories",
        "folk-instruments-other",
    ),
    "home-audio-gear": (
        "home-speakers",
        "soundbar-speakers",
        "bookshelf-speakers",
        "surround-sound-speakers",
        "home-subwoofers",
        "home-theater-systems",
        "home-theater-amplifiers",
        "home-theater-receivers",
        "home-headphone-amps-and-dacs",
        "turntables",
        "dj-turntables",
        "home-turntables",
        "home-audio-headphones",
        "audiophile-headphones",
        "studio-headphones",
    ),
}

_SWEETWATER_GX_EXTRA_KEYWORDS: Dict[Tuple[str, str], Tuple[str, ...]] = {
    ("guitars", "electric-guitars"): ("electric guitar", "electric guitars", "stratocaster", "telecaster", "les paul", "jazzmaster", "jaguar", "ibanez rg"),
    ("guitars", "solidbody-guitars"): ("solidbody", "solid body"),
    ("guitars", "hollowbody-guitars"): ("hollowbody", "hollow body", "archtop"),
    ("guitars", "semi-hollow-guitars"): ("semi-hollow", "semi hollow", "es-335", "thinline"),
    ("guitars", "acoustic-guitars"): ("acoustic guitar", "acoustic guitars", "dreadnought", "classical guitar"),
    ("guitars", "guitar-straps"): ("guitar strap", "strap"),
    ("guitars", "guitar-tuners"): ("guitar tuner", "tuner", "clip-on tuner"),
    ("guitars", "guitar-cables"): ("guitar cable", "instrument cable", "patch cable"),
    ("guitars", "guitar-cases-and-gig-bags"): ("guitar case", "gig bag", "hardshell case"),
    ("guitars", "guitar-accessories"): ("guitar accessories", "instrument accessories"),
    ("guitars", "guitar-other"): ("guitars", "guitar"),
    ("effects-and-pedals", "distortion-overdrive-boost-and-fuzz-pedals"): (
        "overdrive", "distortion", "fuzz", "boost", "baatsin", "tube screamer", "tubescreamer", "ts9", "ts808", "klon", "big muff", "rat", "sd-1", "ds-1", "blues driver",
    ),
    ("effects-and-pedals", "reverb-and-delay-pedals"): (
        "reverb", "delay", "echo", "bigsky", "timeline", "strymon", "hall of fame", "rv-6", "dd-7", "dd-8", "carbon copy", "el capistan", "bluesky",
    ),
    ("effects-and-pedals", "multi-effects-pedals"): (
        "multi-effects", "multi effects", "multieffects", "multi-fx", "rp-20", "rp20", "rp-20 valve", "helix", "hx stomp", "gt-1000", "pod go", "headrush", "quad cortex", "kemper",
    ),
    ("effects-and-pedals", "chorus-pedals"): ("chorus", "ce-2", "ce-2w", "small clone", "julia"),
    ("effects-and-pedals", "flanger-pedals"): ("flanger", "electric mistress", "bf-3"),
    ("effects-and-pedals", "phaser-pedals"): ("phaser", "phase 90", "small stone"),
    ("effects-and-pedals", "tremolo-pedals"): ("tremolo", "vibrato", "tr-2", "flint"),
    ("effects-and-pedals", "wah-and-filter-pedals"): ("wah", "cry baby", "crybaby", "envelope filter", "auto wah"),
    ("effects-and-pedals", "compressor-and-eq-pedals"): ("compressor", "compression", "eq pedal", "equalizer", "dyna comp", "ge-7"),
    ("effects-and-pedals", "looper-pedals"): ("looper", "loop station", "ditto", "rc-1", "rc-5"),
    ("effects-and-pedals", "noise-gate-and-suppressor-pedals"): ("noise gate", "noise suppressor", "ns-2", "decimator"),
    ("effects-and-pedals", "volume-and-expression-pedals"): ("volume pedal", "expression pedal"),
    ("effects-and-pedals", "pedalboards-and-power-supplies"): ("pedalboard", "pedal board", "power supply", "pedaltrain", "voodoo lab"),
    ("effects-and-pedals", "harmony-pedals-and-processors"): ("pitch shifter", "harmonizer", "whammy", "octaver", "pog"),
    ("effects-and-pedals", "amp-and-cabinet-simulators"): ("amp sim", "cab sim", "iridium", "ir loader"),
    ("effects-and-pedals", "other-effects"): ("stompbox", "guitar effects"),
    ("amplifiers", "guitar-amps"): ("guitar amp", "guitar amplifier"),
    ("amplifiers", "guitar-combo-amps"): ("combo", "combo amp", "princeton", "deluxe reverb", "twin reverb", "ac30", "ac15", "blues junior", "katana", "hot rod"),
    ("amplifiers", "guitar-amp-heads"): ("amp head", "guitar head", "tube head", "jcm800", "dual rectifier", "5150"),
    ("amplifiers", "guitar-amp-cabinets"): ("cabinet", "speaker cab", "4x12", "2x12", "1x12"),
    ("amplifiers", "bass-guitar-amps"): ("bass amp", "bass amplifier", "ampeg", "rumble", "svt"),
    ("bass-gear", "bass-guitars"): ("basses", "bass", "bass guitar", "precision bass", "jazz bass", "stingray"),
    ("keyboards-and-synthesizers", "synthesizers"): (
        "synths & keyboards", "synth", "synths", "synthesizer", "synthesizers", "cs2x", "prophet", "juno", "minimoog", "moog", "nord lead", "microkorg", "minilogue", "dx7",
    ),
    ("keyboards-and-synthesizers", "pianos"): ("piano", "digital piano", "stage piano", "rhodes", "wurlitzer"),
    ("keyboards-and-synthesizers", "midi-controllers"): ("midi controller", "midi keyboard", "keystep", "launchkey", "keylab"),
    ("keyboards-and-synthesizers", "keyboard-workstations"): ("workstation", "motif", "fantom", "kronos", "montage", "keyboard", "keyboards"),
    ("keyboards-and-synthesizers", "eurorack-modules"): ("eurorack", "modular"),
    ("microphones-and-wireless", "dynamic-microphones"): ("dynamic mic", "sm57", "sm58", "sm7b", "re20", "microphone", "microphones"),
    ("microphones-and-wireless", "condenser-microphones"): ("condenser", "u87", "tlm 103", "at2020", "c414"),
    ("microphones-and-wireless", "ribbon-microphones"): ("ribbon mic", "r-121"),
    ("studio-recording-gear", "signal-processors"): (
        "pro audio", "signal processor", "rack", "rackmount", "reverb unit", "midiverb", "quadraverb", "effects processor", "outboard", "compressor", "limiter",
    ),
    ("studio-recording-gear", "audio-interfaces"): (
        "pro audio", "audio interface", "usb interface", "thunderbolt interface", "midi interface", "portman", "scarlett", "apollo", "focusrite", "motu", "rme",
    ),
    ("studio-recording-gear", "studio-mixers-and-control-surfaces"): ("pro audio", "studio mixer", "mixing console", "control surface"),
    ("studio-recording-gear", "preamps-and-channel-strips"): ("pro audio", "preamp", "mic pre", "channel strip", "1073"),
    ("studio-recording-gear", "studio-monitors"): ("pro audio", "studio monitor", "nearfield", "hs8", "hs5", "krk rokit", "genelec"),
    ("studio-recording-gear", "headphones"): ("studio headphones", "dt 770", "mdr-7506", "ath-m50x", "headphones"),
    ("studio-recording-gear", "recording-other"): ("pro audio", "studio recording"),
    ("live-sound-and-lighting", "live-sound-mixers"): ("live sound", "live mixer", "pa mixer", "x32"),
    ("live-sound-and-lighting", "pa-systems-and-speakers"): ("pa speaker", "pa system", "powered speaker", "qsc"),
    ("drums-and-percussion", "acoustic-drums"): ("drums & percussion", "drum & percussion", "drums", "percussion"),
    ("drums-and-percussion", "acoustic-drum-sets"): ("drum kit", "drum set", "shell pack"),
    ("drums-and-percussion", "snare-drums"): ("snare", "supraphonic", "acrolite"),
    ("drums-and-percussion", "cymbals"): ("cymbal", "zildjian", "sabian", "meinl", "paiste"),
    ("drums-and-percussion", "drum-machines-and-samplers"): ("drum machine", "sampler", "tr-808", "tr-909", "mpc", "elektron", "digitakt", "sp-404"),
    ("dj-electronic", "dj-mixers"): ("dj equipment", "dj & electronic", "dj / electronic", "dj mixer", "dj", "bpm", "bpm 500", "gemini", "djm", "rane"),
    ("dj-electronic", "dj-controllers"): ("dj controller", "ddj", "traktor", "serato"),
    ("dj-electronic", "dj-turntables"): ("turntable", "technics", "sl-1200"),
    ("folk-instruments", "ukuleles"): ("ukulele", "uke"),
    ("folk-instruments", "banjos"): ("banjo",),
    ("folk-instruments", "mandolins"): ("mandolin",),
    ("band-and-orchestra", "saxophones"): ("saxophone", "sax"),
    ("band-and-orchestra", "trumpets"): ("trumpet",),
    ("band-and-orchestra", "violins"): ("violin", "fiddle"),
}


def _build_sweetwater_candidates() -> List[Dict[str, Any]]:
    candidates: List[Dict[str, Any]] = []
    for top_slug, sub_slugs in SWEETWATER_GX_CATEGORIES.items():
        for sub_slug in sub_slugs:
            extra_kw = _SWEETWATER_GX_EXTRA_KEYWORDS.get((top_slug, sub_slug), ())
            candidates.append(
                {
                    "id": f"{top_slug}/{sub_slug}",
                    "name": f"{top_slug} > {sub_slug}",
                    "top_category": top_slug,
                    "sub_category": sub_slug,
                    "keywords": extra_kw,
                }
            )
    return candidates


CHANNEL_TAXONOMIES["sweetwater"] = _build_sweetwater_candidates()
CHANNEL_TAXONOMIES["goat"] = [
    {"id": "goat-sneakers", "name": "Sneakers", "keywords": ("sneakers", "shoes", "jordan", "nike", "adidas", "yeezy", "dunk", "footwear", "new balance")},
    {"id": "goat-apparel", "name": "Apparel", "keywords": ("apparel", "clothing", "hoodie", "jacket", "shirt", "tee", "pants", "streetwear", "supreme")},
    {"id": "goat-accessories", "name": "Accessories", "keywords": ("accessories", "bag", "hat", "cap", "backpack", "sunglasses", "watch", "jewelry")},
    {"id": "goat-collectibles", "name": "Collectibles", "keywords": ("collectibles", "toys", "figures", "art", "vinyl", "gear", "electronics")},
]
CHANNEL_TAXONOMIES["whatnot"] = [
    {"id": "wn-electronics", "name": "Electronics > Audio & Music Gear", "keywords": ("guitar", "pedal", "amp", "synth", "audio", "electronics", "camera", "dj", "studio", "headphones")},
    {"id": "wn-video-games", "name": "Video Games > Consoles & Games", "keywords": ("video games", "gaming", "console", "nintendo", "playstation", "xbox", "retro")},
    {"id": "wn-sneakers", "name": "Sneakers & Streetwear > Sneakers", "keywords": ("sneakers", "shoes", "jordan", "nike", "streetwear", "hoodie", "apparel")},
    {"id": "wn-cards", "name": "Trading Card Games > Singles & Sealed", "keywords": ("cards", "pokemon", "magic", "mtg", "sports cards", "collectibles", "graded")},
    {"id": "wn-fashion", "name": "Fashion > Designer & Vintage", "keywords": ("fashion", "clothing", "vintage", "designer", "bag", "handbag", "watch", "jewelry")},
    {"id": "wn-fitness", "name": "Sporting Goods > Fitness & Outdoor", "keywords": ("fitness", "weights", "bike", "cycling", "golf", "outdoor", "sports")},
]
CHANNEL_TAXONOMIES["stockx"] = [
    {"id": "sx-sneakers", "name": "Sneakers", "keywords": ("sneakers", "shoes", "jordan", "nike", "adidas", "yeezy", "new balance", "asics")},
    {"id": "sx-apparel", "name": "Apparel", "keywords": ("apparel", "streetwear", "supreme", "hoodie", "jacket", "shirt", "clothing")},
    {"id": "sx-electronics", "name": "Electronics", "keywords": ("electronics", "gpu", "console", "playstation", "xbox", "nintendo", "audio", "headphones", "camera", "synth")},
    {"id": "sx-collectibles", "name": "Collectibles", "keywords": ("collectibles", "kaws", "lego", "bearbrick", "pokemon", "trading cards", "figures")},
    {"id": "sx-handbags-watches", "name": "Accessories & Luxury", "keywords": ("handbag", "bag", "watch", "wallet", "accessories", "luxury", "designer")},
]
CHANNEL_TAXONOMIES["grailed"] = [
    {"id": "gr-tops", "name": "Tops", "keywords": ("shirt", "tee", "t-shirt", "hoodie", "sweatshirt", "sweater", "knit", "polo", "apparel")},
    {"id": "gr-outerwear", "name": "Outerwear", "keywords": ("jacket", "coat", "bomber", "parka", "blazer", "vest", "leather jacket")},
    {"id": "gr-bottoms", "name": "Bottoms", "keywords": ("pants", "jeans", "denim", "trousers", "shorts", "sweatpants")},
    {"id": "gr-footwear", "name": "Footwear", "keywords": ("shoes", "sneakers", "boots", "loafers", "sandals", "footwear", "jordan", "nike")},
    {"id": "gr-accessories", "name": "Accessories", "keywords": ("accessories", "bag", "backpack", "belt", "hat", "watch", "jewelry", "sunglasses", "gear")},
]
CHANNEL_TAXONOMIES["thredup"] = [
    {"id": "tu-tops", "name": "Women > Tops", "keywords": ("top", "shirt", "blouse", "sweater", "tee", "hoodie", "cardigan", "apparel", "clothing")},
    {"id": "tu-dresses", "name": "Women > Dresses", "keywords": ("dress", "gown", "jumpsuit", "romper")},
    {"id": "tu-outerwear", "name": "Women > Coats & Jackets", "keywords": ("jacket", "coat", "blazer", "trench", "parka", "outerwear")},
    {"id": "tu-bottoms", "name": "Women > Pants & Denim", "keywords": ("jeans", "denim", "pants", "trousers", "skirt", "shorts", "leggings")},
    {"id": "tu-shoes", "name": "Women > Shoes", "keywords": ("shoes", "sneakers", "boots", "heels", "flats", "sandals", "footwear")},
    {"id": "tu-handbags", "name": "Women > Handbags & Accessories", "keywords": ("handbag", "purse", "tote", "bag", "wallet", "scarf", "accessories")},
]
CHANNEL_TAXONOMIES["vinted"] = [
    {"id": "vi-clothing", "name": "Clothing > Tops & Outerwear", "keywords": ("clothing", "apparel", "shirt", "hoodie", "jacket", "coat", "jeans", "dress", "vintage")},
    {"id": "vi-shoes", "name": "Shoes > Sneakers & Footwear", "keywords": ("shoes", "sneakers", "boots", "footwear", "nike", "adidas")},
    {"id": "vi-bags", "name": "Bags & Accessories", "keywords": ("bag", "handbag", "backpack", "watch", "jewelry", "accessories")},
    {"id": "vi-electronics", "name": "Electronics > Audio, Gaming & Tech", "keywords": ("electronics", "audio", "guitar", "pedal", "synth", "video games", "console", "camera", "headphones")},
    {"id": "vi-home-sports", "name": "Home & Sports > Fitness & Hobby", "keywords": ("fitness", "sports", "home", "collectibles", "vinyl", "books")},
]
CHANNEL_TAXONOMIES["vestiaire"] = [
    {"id": "vc-bags", "name": "Bags > Designer Handbags", "keywords": ("bag", "handbag", "tote", "clutch", "crossbody", "backpack", "louis vuitton", "chanel", "hermes", "gucci")},
    {"id": "vc-clothing", "name": "Clothing > Ready-to-Wear", "keywords": ("clothing", "apparel", "jacket", "coat", "dress", "sweater", "shirt", "jeans", "designer")},
    {"id": "vc-shoes", "name": "Shoes > Designer Footwear", "keywords": ("shoes", "sneakers", "boots", "heels", "loafers", "footwear")},
    {"id": "vc-watches-jewelry", "name": "Watches & Jewellery", "keywords": ("watch", "rolex", "omega", "jewelry", "ring", "necklace", "bracelet", "accessories")},
    {"id": "vc-accessories", "name": "Accessories > Luxury Small Goods", "keywords": ("belt", "scarf", "sunglasses", "wallet", "hat", "accessories")},
]
CHANNEL_TAXONOMIES["facebook_groups"] = FACEBOOK_PRODUCT_CATEGORIES
CHANNEL_TAXONOMIES["reddit_bst"] = FACEBOOK_PRODUCT_CATEGORIES

_STOP_WORDS = {"and", "or", "the", "of", "for", "with", "in", "on", "a", "an", "to", "by", "other"}

# Domain synonyms that bridge ToneVault/Reverb terms to channel taxonomy terms
_SYNONYM_EXPANSIONS: Dict[str, Tuple[str, ...]] = {
    "pedal": ("effect", "effects", "pedal", "stompbox", "pro audio", "guitar"),
    "pedals": ("effect", "effects", "pedal", "stompbox", "pro audio", "guitar"),
    "effects": ("effect", "pedal", "processor", "pro audio"),
    "effect": ("effects", "pedal", "processor", "pro audio"),
    "overdrive": ("effect", "pedal", "guitar", "pro audio"),
    "distortion": ("effect", "pedal", "guitar", "pro audio"),
    "fuzz": ("effect", "pedal", "guitar", "pro audio"),
    "delay": ("effect", "pedal", "processor", "pro audio"),
    "reverb": ("effect", "pedal", "processor", "pro audio", "studio"),
    "midiverb": ("reverb", "rack", "signal processor", "pro audio", "studio"),
    "multi": ("effect", "pedal", "processor", "pro audio"),
    "valve": ("tube", "effect", "pedal", "amp"),
    "synth": ("synthesizer", "keyboard", "piano", "electronic"),
    "synths": ("synthesizer", "keyboard", "piano", "electronic"),
    "synthesizer": ("synth", "keyboard", "piano", "electronic"),
    "keyboard": ("keyboard", "synthesizer", "piano"),
    "keyboards": ("keyboard", "synthesizer", "piano"),
    "amp": ("amplifier", "pro audio", "guitar"),
    "amps": ("amplifier", "pro audio", "guitar"),
    "amplifier": ("amp", "pro audio", "guitar"),
    "amplifiers": ("amp", "pro audio", "guitar"),
    "studio": ("pro audio", "recording", "audio", "signal processor"),
    "audio": ("pro audio", "studio", "sound"),
    "bpm": ("dj", "mixer", "pro audio"),
    "gemini": ("dj", "mixer", "pro audio"),
    "mixer": ("dj", "pro audio", "studio", "audio"),
    "mic": ("microphone", "pro audio", "studio"),
    "drums": ("drum", "percussion"),
    "percussion": ("drum", "drums"),
    "basses": ("bass", "guitar"),
    "bass": ("bass", "guitar"),
    "guitars": ("guitar", "string"),
    "guitar": ("guitar", "string"),
}

_ETSY_MUSIC_ALLOW_TOKENS = (
    "music",
    "musical",
    "instrument",
    "guitar",
    "bass",
    "synth",
    "keyboard",
    "piano",
    "drum",
    "percussion",
    "audio",
    "sound",
    "amplifier",
    "speaker",
    "microphone",
    "dj",
    "turntable",
    "studio",
    "recording",
    "brass",
    "woodwind",
    "stringed",
    "violin",
    "banjo",
    "mandolin",
    "ukulele",
    "headphone",
)
_ETSY_BLOCK_TOKENS = (
    "bike",
    "bicycle",
    "cycling",
    "sewing",
    "hearing",
    "car",
    "automotive",
    "boat",
    "clothing",
    "shoe",
    "jewelry",
    "bath",
    "beauty",
    "pet",
    "wedding",
    "baby",
    "toy",
    "doll",
    "kitchen",
    "garden",
    "furniture",
)


def _norm_text(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def _singular(tok: str) -> str:
    if len(tok) > 4 and tok.endswith("ies"):
        return tok[:-3] + "y"
    if len(tok) > 4 and tok.endswith("es") and not tok.endswith(("ses", "zes")):
        return tok[:-1]
    if len(tok) > 3 and tok.endswith("s") and not tok.endswith("ss"):
        return tok[:-1]
    return tok


def _tokenize(text: str, expand_synonyms: bool = False) -> set[str]:
    raw = [t for t in _norm_text(text).split() if t and t not in _STOP_WORDS]
    toks: set[str] = set()
    for t in raw:
        toks.add(t)
        toks.add(_singular(t))
        if expand_synonyms:
            for syn in _SYNONYM_EXPANSIONS.get(t, ()):
                for st in _norm_text(syn).split():
                    if st and st not in _STOP_WORDS:
                        toks.add(st)
                        toks.add(_singular(st))
    return toks


def _score_candidate(
    source_category: str,
    title: str,
    brand: str,
    model: str,
    candidate: Dict[str, Any],
) -> float:
    """Compute a 0.0..1.0 fuzzy match score between item category/hints and a channel category."""
    cat_norm = _norm_text(source_category)
    hint_text = " ".join(x for x in (brand, model, title) if x).strip()
    cand_name = str(candidate.get("name") or "")
    cand_norm = _norm_text(cand_name)
    leaf_name = cand_name.split(">")[-1].strip() if ">" in cand_name else cand_name
    leaf_norm = _norm_text(leaf_name)
    kw_list = [str(k) for k in (candidate.get("keywords") or ())]

    # Exact category/leaf match shortcut
    if cat_norm and (cat_norm == leaf_norm or cat_norm == cand_norm):
        return 1.25

    # 1. String similarity against leaf name, full path, and curated keywords
    sim_leaf = difflib.SequenceMatcher(None, cat_norm, leaf_norm).ratio() if (cat_norm and leaf_norm) else 0.0
    sim_path = difflib.SequenceMatcher(None, cat_norm, cand_norm).ratio() if (cat_norm and cand_norm) else 0.0
    best_kw_sim = 0.0
    kw_exact_hit = False
    hint_kw_hit = False
    hint_norm = _norm_text(hint_text)
    for kw in kw_list:
        kn = _norm_text(kw)
        if not kn:
            continue
        if cat_norm and (cat_norm == kn or kn in cat_norm or cat_norm in kn):
            kw_exact_hit = True
            best_kw_sim = max(best_kw_sim, 0.94 if cat_norm == kn else 0.86)
        elif cat_norm:
            best_kw_sim = max(best_kw_sim, difflib.SequenceMatcher(None, cat_norm, kn).ratio() * 0.85)
        if hint_norm and re.search(rf"\b{re.escape(kn)}\b", hint_norm):
            hint_kw_hit = True
            best_kw_sim = max(best_kw_sim, 0.82)

    # 2. Token overlap (category tokens have higher weight than title/model hints)
    cat_toks = _tokenize(source_category, expand_synonyms=False)
    cat_exp_toks = _tokenize(source_category, expand_synonyms=True)
    hint_toks = _tokenize(hint_text, expand_synonyms=True)
    cand_toks = _tokenize(cand_name, expand_synonyms=False)
    leaf_toks = _tokenize(leaf_name, expand_synonyms=False)
    kw_toks: set[str] = set()
    for kw in kw_list:
        kw_toks |= _tokenize(kw, expand_synonyms=False)
    all_cand_toks = cand_toks | kw_toks

    direct_cat_overlap = (
        len(cat_toks & all_cand_toks) / max(1, len(cat_toks))
        if cat_toks
        else 0.0
    )
    leaf_direct_overlap = (
        len(cat_toks & leaf_toks) / max(1, len(leaf_toks))
        if (cat_toks and leaf_toks)
        else 0.0
    )
    exp_cat_overlap = (
        len(cat_exp_toks & all_cand_toks) / max(1, len(cat_exp_toks))
        if cat_exp_toks
        else 0.0
    )
    hint_overlap = (
        len(hint_toks & (leaf_toks | kw_toks)) / max(1, min(4, len(hint_toks)))
        if hint_toks
        else 0.0
    )

    # Blend signals cleanly
    base_score = max(
        sim_leaf * 0.92,
        sim_path * 0.80,
        best_kw_sim * 0.95,
        direct_cat_overlap * 0.88,
        exp_cat_overlap * 0.72,
    )
    # Add complementary boost from token overlap + title/model disambiguation + leaf specificity
    bonus = 0.0
    if kw_exact_hit:
        bonus += 0.06
    if leaf_direct_overlap >= 0.5:
        bonus += 0.08 * leaf_direct_overlap
    if hint_kw_hit:
        bonus += 0.14 if direct_cat_overlap >= 0.5 else 0.08
    bonus += min(0.08, hint_overlap * 0.08)

    # Slight preference for deeper (more specific) categories over root catch-all
    depth = cand_name.count(">")
    specificity = min(0.03, depth * 0.008)
    if leaf_norm in ("musical instruments", "musical instruments gear", "electronics", "other"):
        specificity -= 0.06

    return max(0.0, base_score + bonus + specificity)


def _filter_etsy_live_nodes(live_nodes: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Restrict live Etsy taxonomy tree to musical/audio subtrees to prevent cross-domain false matches."""
    music_nodes: List[Dict[str, Any]] = []
    for node in live_nodes:
        path = str(node.get("path") or node.get("name") or "")
        low = path.lower()
        if any(bad in low for bad in _ETSY_BLOCK_TOKENS):
            continue
        if any(good in low for good in _ETSY_MUSIC_ALLOW_TOKENS):
            music_nodes.append(
                {
                    "id": str(node["id"]),
                    "name": path,
                    "keywords": _derive_etsy_node_keywords(path),
                }
            )
    return music_nodes


def _derive_etsy_node_keywords(path: str) -> Tuple[str, ...]:
    low = path.lower()
    extra: List[str] = []
    if "guitar" in low:
        extra.extend(("electric guitar", "acoustic guitar", "guitar", "guitars"))
    if "bass" in low:
        extra.extend(("bass", "basses", "bass guitar"))
    if "synth" in low or "keyboard" in low or "piano" in low:
        extra.extend(("synth", "synths", "synthesizer", "keyboard", "keyboards", "synths & keyboards", "midi"))
    if "drum" in low or "percussion" in low:
        extra.extend(("drums", "percussion", "drums & percussion", "cymbal", "snare"))
    if "amp" in low or "effect" in low or "pedal" in low:
        extra.extend(("effects", "pedals", "effects pedals", "stompbox", "overdrive", "distortion", "amplifier", "amp"))
    if "audio" in low or "sound" in low or "studio" in low or "electronic" in low or "dj" in low or "stereo" in low or "speaker" in low:
        extra.extend(("pro audio", "studio", "pro audio / studio", "mixer", "dj", "reverb unit", "rack", "effects pedals", "signal processor"))
    return tuple(extra)


def _best_from_list(
    candidates: Sequence[Dict[str, Any]],
    source_category: str,
    title: str = "",
    brand: str = "",
    model: str = "",
) -> Tuple[Dict[str, Any], float]:
    best_cand = candidates[0]
    best_score = -1.0
    for cand in candidates:
        sc = _score_candidate(source_category, title, brand, model, cand)
        if sc > best_score:
            best_score = sc
            best_cand = cand
    return best_cand, max(0.0, best_score)


def match_channel_category(
    marketplace_id: str,
    source_category: str,
    title: str = "",
    brand: str = "",
    model: str = "",
    live_nodes: Optional[Sequence[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Fuzzy-match a ToneVault item category against the official taxonomy of a marketplace."""
    mp_id = (marketplace_id or "").strip().lower()
    src = (source_category or "").strip() or "Musical Instruments"

    candidates: List[Dict[str, Any]]
    method = "fuzzy_match"
    if mp_id == "etsy" and live_nodes:
        filtered = _filter_etsy_live_nodes(live_nodes)
        if filtered:
            candidates = filtered
            method = "etsy_live_taxonomy_fuzzy"
        else:
            candidates = ETSY_FALLBACK_CATEGORIES
            method = "etsy_fallback_fuzzy"
    else:
        candidates = CHANNEL_TAXONOMIES.get(mp_id) or FACEBOOK_PRODUCT_CATEGORIES

    best_cand, best_score = _best_from_list(candidates, src, title=title, brand=brand, model=model)
    confidence = max(1, min(99, int(round(best_score * 100))))

    result: Dict[str, Any] = {
        "marketplace_id": mp_id,
        "source_category": src,
        "category_id": str(best_cand["id"]),
        "category_name": str(best_cand["name"]),
        "confidence": confidence,
        "method": method,
    }

    if mp_id == "sweetwater" or ("top_category" in best_cand and "sub_category" in best_cand):
        result["top_category"] = str(best_cand.get("top_category") or "guitars")
        result["sub_category"] = str(best_cand.get("sub_category") or "guitar-other")

    # For Facebook Commerce Catalog, also resolve the most specific Google Product Category
    # so both `fb_product_category` (Meta FPC) and `category` (Google GPC) are populated accurately.
    if mp_id == "facebook":
        g_cand, g_score = _best_from_list(GOOGLE_PRODUCT_CATEGORIES, src, title=title, brand=brand, model=model)
        result["google_category_id"] = str(g_cand["id"])
        result["google_category_name"] = str(g_cand["name"])
        result["google_confidence"] = max(1, min(99, int(round(g_score * 100))))

    return result
