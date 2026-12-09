"""Planning tools: pure Python over GameData (prototype facts) and plain dicts.

No RCON in here: the MCP layer (tools.py) fetches what a planning function needs (ap_dump, ap_tiles)
and passes it in. Same input, same output: no clock, no randomness.
"""
