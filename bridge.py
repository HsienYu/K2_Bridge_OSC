#!/usr/bin/env python3
"""
MIDI to OSC Bridge for Allen & Heath XONE:K2 Controller

This script creates a bridge between MIDI input from an Allen & Heath XONE:K2
controller and OSC output for controlling external applications.

Original Author: nik gaffney <nik@fo.am>
Author: chenghsienyu
Created: 2024-09-10
Modified: 2025-10-22
SPDX-License-Identifier: GPL-3.0-or-later
"""

import argparse
import logging
import sys
import mido
import mido.backends.rtmidi
from oscpy.client import OSCClient
from typing import Optional, Union


def parse_arguments():
    """Parse command line arguments.
    
    Returns:
        argparse.Namespace: Parsed command line arguments
    """
    parser = argparse.ArgumentParser(
        prog='k2osc',
        description='MIDI->OSC bridge for Allen & Heath XONE:K2 controller',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  %(prog)s --host 192.168.1.100 --port 8000 --midi "XONE:K2"
  %(prog)s -v --list-ports
        """)
    parser.add_argument("--host", metavar='OSC-host',
                        help='hostname or address of OSC destination (default: 127.0.0.1)',
                        dest='osc_host', default='127.0.0.1')
    parser.add_argument("--port", metavar='OSC-port', type=int,
                        help='port for OSC messages (default: 5111)',
                        dest='osc_port', default=5111)
    parser.add_argument("--midi", metavar='MIDI-port',
                        help='port name of MIDI device (default: XONE:K2)',
                        dest='midi_port', default='XONE:K2')
    parser.add_argument("-v", "--verbose", action='store_true',
                        help='enable verbose output',
                        dest='verbose')
    parser.add_argument("-q", "--quiet", action='store_true',
                        help='suppress non-error output',
                        dest='quiet')
    parser.add_argument("--list-ports", action='store_true',
                        help='list available MIDI ports and exit',
                        dest='list_ports')
    args = parser.parse_args()
    return args


# XONE:K2 controller mapping
"""
Valid types of controllers:
    rp - rotary potentiometers (0-127)
    re - rotary encoders (incremental)
    fader - linear faders (0-127)
    button - button presses/releases (MIDI notes)
"""
CONTROLLERS = ["rp", "re", "fader", "button"]

# Controller types and corresponding MIDI control_id
# Layer 1 (RED): CC0-21
ROTARY_ENCODER_CHANNELS = [0, 1, 2, 3, 20, 21]
ROTARY_POTENTIOMETER_CHANNELS = [4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15]
FADER_CHANNELS = [16, 17, 18, 19]

# Encoder state tracking: {(layer, encoder_id): current_value}
encoder_values = {}

# Layer 2 (AMBER): CC22-43
ROTARY_ENCODER_CHANNELS_L2 = [22, 23, 24, 25, 42, 43]
ROTARY_POTENTIOMETER_CHANNELS_L2 = [26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37]
FADER_CHANNELS_L2 = [38, 39, 40, 41]

# Layer 3 (GREEN): CC44-69
ROTARY_ENCODER_CHANNELS_L3 = [44, 45, 46, 47, 68, 69]
ROTARY_POTENTIOMETER_CHANNELS_L3 = [48, 49, 50, 51, 52, 53, 54, 55, 56, 57, 58, 59]
FADER_CHANNELS_L3 = [60, 61, 62, 63]


def normalise_control_id(control_id: int) -> int:
    """Map MIDI control_id to normalized controller number.
    
    Args:
        control_id: Raw MIDI control change ID
        
    Returns:
        Normalized controller number (1-based indexing)
    """
    # Layer 1 (RED): CC0-21
    id_map_l1 = [1, 2, 3, 4, 1,
                 2, 3, 4, 5, 6,
                 7, 8, 9, 10, 11,
                 12, 1, 2, 3, 4,
                 5, 6]
    # Layer 2 (AMBER): CC22-43 (same logical mapping)
    id_map_l2 = [1, 2, 3, 4, 1,
                 2, 3, 4, 5, 6,
                 7, 8, 9, 10, 11,
                 12, 1, 2, 3, 4,
                 5, 6]
    # Layer 3 (GREEN): CC44-69 (same logical mapping)
    id_map_l3 = [1, 2, 3, 4, 1,
                 2, 3, 4, 5, 6,
                 7, 8, 9, 10, 11,
                 12, 1, 2, 3, 4,
                 5, 6, 0, 0, 0, 0,
                 0, 0]
    
    if 0 <= control_id < 22:
        return id_map_l1[control_id]
    elif 22 <= control_id < 44:
        return id_map_l2[control_id - 22]
    elif 44 <= control_id < 70:
        return id_map_l3[control_id - 44]
    
    logging.warning(f"Unknown control_id: {control_id}")
    return 0


def normalise_button_id(note: int) -> Optional[Union[int, str]]:
    """Map MIDI note to button identifier.
    
    Args:
        note: MIDI note number
        
    Returns:
        Button identifier (int or str) or None if not found
    """
    # Layer 1 (RED) - Based on manual pages 14-15
    id_map_l1 = {
        # Row 1 (top, numeric buttons 1-4)
        48: 1, 49: 2, 50: 3, 51: 4,
        # Row 2 (numeric buttons 5-8)
        44: 5, 45: 6, 46: 7, 47: 8,
        # Row 3 (numeric buttons 9-12)
        40: 9, 41: 10, 42: 11, 43: 12,
        # Row 4 (letter buttons A-D)
        36: "A", 37: "B", 38: "C", 39: "D",
        # Row 5 (letter buttons E-H)
        32: "E", 33: "F", 34: "G", 35: "H",
        # Row 6 (letter buttons I-L)
        28: "I", 29: "J", 30: "K", 31: "L",
        # Row 7 (bottom, letter buttons M-P)
        24: "M", 25: "N", 26: "O", 27: "P",
        # Square buttons and encoder switches (bottom row)
        12: "LAYER", 13: "ENCODER_LEFT", 14: "ENCODER_RIGHT", 15: "EXIT"
    }
    
    # Layer 2 (AMBER) - Notes C6-B5 (from manual page 14)
    id_map_l2 = {
        # Row 1 (top, numeric buttons 1-4): C6, C#6, D6, D#6
        84: 1, 85: 2, 86: 3, 87: 4,
        # Row 2 (numeric buttons 5-8): G#5, A5, A#5, B5
        80: 5, 81: 6, 82: 7, 83: 8,
        # Row 3 (numeric buttons 9-12): E5, F5, F#5, G5
        76: 9, 77: 10, 78: 11, 79: 12,
        # Row 4 (letter buttons A-D): C5, C#5, D5, D#5
        72: "A", 73: "B", 74: "C", 75: "D",
        # Row 5 (letter buttons E-H): G#4, A4, A#4, B4
        68: "E", 69: "F", 70: "G", 71: "H",
        # Row 6 (letter buttons I-L): E4, F4, F#4, G4
        64: "I", 65: "J", 66: "K", 67: "L",
        # Row 7 (bottom, letter buttons M-P): C4, C#4, D4, D#4
        60: "M", 61: "N", 62: "O", 63: "P",
        # Square buttons and encoder switches (bottom row)
        16: "LAYER", 17: "ENCODER_LEFT", 18: "ENCODER_RIGHT", 19: "EXIT"
    }
    
    # Layer 3 (GREEN) - Notes C9-B8 (from manual page 14)
    id_map_l3 = {
        # Row 1 (top, numeric buttons 1-4): C9, C#9, D9, D#9
        120: 1, 121: 2, 122: 3, 123: 4,
        # Row 2 (numeric buttons 5-8): G#8, A8, A#8, B8
        116: 5, 117: 6, 118: 7, 119: 8,
        # Row 3 (numeric buttons 9-12): E8, F8, F#8, G8
        112: 9, 113: 10, 114: 11, 115: 12,
        # Row 4 (letter buttons A-D): C8, C#8, D8, D#8
        108: "A", 109: "B", 110: "C", 111: "D",
        # Row 5 (letter buttons E-H): G#7, A7, A#7, B7
        104: "E", 105: "F", 106: "G", 107: "H",
        # Row 6 (letter buttons I-L): E7, F7, F#7, G7
        100: "I", 101: "J", 102: "K", 103: "L",
        # Row 7 (bottom, letter buttons M-P): C7, C#7, D7, D#7
        96: "M", 97: "N", 98: "O", 99: "P",
        # Square buttons and encoder switches (bottom row)
        20: "LAYER", 21: "ENCODER_LEFT", 22: "ENCODER_RIGHT", 23: "EXIT"
    }
    
    # Try all layer mappings
    return id_map_l1.get(note) or id_map_l2.get(note) or id_map_l3.get(note)


# Predicates for controller identification
def is_rp(control_id: int) -> bool:
    """Check if control_id is a rotary potentiometer."""
    return (control_id in ROTARY_POTENTIOMETER_CHANNELS or 
            control_id in ROTARY_POTENTIOMETER_CHANNELS_L2 or 
            control_id in ROTARY_POTENTIOMETER_CHANNELS_L3)


def is_re(control_id: int) -> bool:
    """Check if control_id is a rotary encoder."""
    return (control_id in ROTARY_ENCODER_CHANNELS or 
            control_id in ROTARY_ENCODER_CHANNELS_L2 or 
            control_id in ROTARY_ENCODER_CHANNELS_L3)


def is_fader(control_id: int) -> bool:
    """Check if control_id is a fader."""
    return (control_id in FADER_CHANNELS or 
            control_id in FADER_CHANNELS_L2 or 
            control_id in FADER_CHANNELS_L3)


def is_button(note: int) -> bool:
    """Check if note is a valid button."""
    return normalise_button_id(note) is not None


def get_layer(control_or_note: int, is_note: bool = False) -> int:
    """Determine which layer a control or note belongs to.
    
    Args:
        control_or_note: MIDI CC number or note number
        is_note: True if this is a note, False if CC
        
    Returns:
        Layer number (1, 2, or 3)
    """
    if is_note:
        # Notes have overlapping ranges between layers
        # Layer 1: 12-51 (C0-D#3)
        # Layer 2: 48-87 (C3-D#6) - overlaps with Layer 1 at 48-51
        # Layer 3: 96-123 (C7-B8) - no overlap
        # Priority: Layer 3 > Layer 2 > Layer 1
        if control_or_note >= 96:
            return 3
        elif control_or_note >= 48:
            return 2
        else:
            return 1
    else:
        # CC: Layer 1 (0-21), Layer 2 (22-43), Layer 3 (44-69)
        if control_or_note < 22:
            return 1
        elif control_or_note < 44:
            return 2
        else:
            return 3


def parse_midi_message(msg):
    """Parse incoming MIDI message and convert to OSC.
    
    Args:
        msg: MIDI message object from mido
    """
    msg_type = msg.type
    logging.debug(f"Received MIDI message: type='{msg_type}', msg={msg}")
    
    try:
        if msg_type == 'control_change':
            control_id, value = msg.control, msg.value
            normalized_id = normalise_control_id(control_id)
            layer = get_layer(control_id, is_note=False)
            
            if is_rp(control_id):
                send_osc("rp", normalized_id, value, layer)
            elif is_re(control_id):
                # Rotary encoder: convert inc/dec to absolute 0-127
                global encoder_values
                encoder_key = (layer, normalized_id)
                
                # Initialize encoder value if not seen before
                if encoder_key not in encoder_values:
                    encoder_values[encoder_key] = 64  # Start at middle
                
                # Update value: value 1 = increment, value > 1 = decrement
                if value == 1:
                    encoder_values[encoder_key] = min(127, encoder_values[encoder_key] + 1)
                else:
                    encoder_values[encoder_key] = max(0, encoder_values[encoder_key] - 1)
                
                send_osc("re", normalized_id, encoder_values[encoder_key], layer)
            elif is_fader(control_id):
                send_osc("fader", normalized_id, value, layer)
            else:
                logging.warning(f"Unknown control_change ID: {control_id}")
                
        elif msg_type in ['note_on', 'note_off']:
            note = msg.note
            logging.info(f"RAW MIDI NOTE: {note} ({msg_type})")
            if is_button(note):
                button_id = normalise_button_id(note)
                state = "pressed" if msg_type == 'note_on' else "released"
                layer = get_layer(note, is_note=True)
                logging.info(f"Mapped to button_id={button_id}, layer={layer}")
                send_osc("button", button_id, state, layer)
            else:
                logging.debug(f"Unrecognized note: {note}")
        else:
            logging.debug(f"Unhandled message type: {msg_type}")
            
    except Exception as e:
        logging.error(f"Error parsing MIDI message: {e}", exc_info=True)


def osc_setup(address: str = "127.0.0.1", port: int = 5111) -> OSCClient:
    """Initialize OSC client.
    
    Args:
        address: OSC destination hostname or IP
        port: OSC destination port
        
    Returns:
        Configured OSCClient instance
        
    See also:
        https://github.com/kivy/oscpy
    """
    try:
        osc = OSCClient(address, port)
        logging.info(f"OSC client initialized: {address}:{port}")
        return osc
    except Exception as e:
        logging.error(f"Failed to initialize OSC client: {e}")
        sys.exit(1)


def send_osc(control_type: str, control_id: Union[int, str], 
             value: Union[int, str] = "", layer: int = 1):
    """Send OSC message for controller event.
    
    Args:
        control_type: Type of controller (rp, re, fader, button)
        control_id: Controller identifier
        value: Controller value or state
        layer: Layer number (1=red, 2=amber, 3=green)
    """
    global osc
    
    if control_type not in CONTROLLERS:
        logging.warning(f"Invalid controller type: {control_type}")
        return
    
    try:
        # Include layer in OSC path: /xone/k2/layer{N}/{type}/{id}
        path = f"/xone/k2/layer{layer}/{control_type}/{control_id}"
        logging.info(f"OSC → {path} {value}")
        
        # Convert value to bytes if it's a string
        if isinstance(value, str):
            osc.send_message(path.encode(), [value.encode()])
        else:
            osc.send_message(path.encode(), [value])
    except Exception as e:
        logging.error(f"Error sending OSC message: {e}")


def looper():
    """Main event loop.
    
    Keeps the program running to process MIDI callbacks.
    """
    logging.info("Bridge active. Press Ctrl+C to exit.")
    try:
        while True:
            # MIDI messages are handled via callback
            pass
    except KeyboardInterrupt:
        logging.info("\nShutdown requested by user")
    except Exception as e:
        logging.error(f"Error in event loop: {e}", exc_info=True)
    finally:
        cleanup()


def list_midi_ports():
    """List all available MIDI input and output ports."""
    print("\nAvailable MIDI Input Ports:")
    for port in mido.get_input_names():
        print(f"  - {port}")
    print("\nAvailable MIDI Output Ports:")
    for port in mido.get_output_names():
        print(f"  - {port}")


def midi_setup(label: str):
    """Initialize MIDI ports.
    
    Args:
        label: MIDI device name/label
        
    Returns:
        MIDI output port (input handled via callback)
    """
    try:
        # Open input with callback for incoming MIDI
        mido.open_input(label, callback=parse_midi_message)
        logging.info(f"MIDI input opened: {label}")
        
        # Open output port for sending MIDI (e.g., LED control)
        port = mido.open_output(label)
        logging.info(f"MIDI output opened: {label}")
        
        return port
    except Exception as e:
        logging.error(f"Failed to open MIDI port '{label}': {e}")
        logging.info("\nAvailable MIDI ports:")
        list_midi_ports()
        sys.exit(1)


def cleanup():
    """Clean up resources before exit."""
    global midi
    if midi:
        try:
            midi.close()
            logging.info("MIDI port closed")
        except Exception as e:
            logging.error(f"Error closing MIDI port: {e}")


def main():
    """Main entry point for the bridge application."""
    global osc, midi
    
    args = parse_arguments()
    
    # Configure logging
    if args.quiet:
        log_level = logging.ERROR
    elif args.verbose:
        log_level = logging.DEBUG
    else:
        log_level = logging.INFO
    
    logging.basicConfig(
        level=log_level,
        format='%(asctime)s - %(levelname)s - %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S'
    )
    
    # List ports and exit if requested
    if args.list_ports:
        list_midi_ports()
        sys.exit(0)
    
    logging.info("="*60)
    logging.info("XONE:K2 MIDI to OSC Bridge")
    logging.info("="*60)
    
    # Initialize OSC and MIDI
    osc = osc_setup(args.osc_host, args.osc_port)
    midi = midi_setup(args.midi_port)
    
    # Start event loop
    looper()


if __name__ == '__main__':
    main()
