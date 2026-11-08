"""ccgui - local backend of the cc-free GUI (standard library only).

Drives a real Claude Code process (through cc-free.bat) over stream-json, translates its events for the browser UI and
keeps permission requests pending until the user answers. See E:\\cc-free\\gui\\PROTOCOL.md for the engine protocol.
"""
__version__ = "0.1.0"
