"""GameSir controllers Deadband can NAME but can't configure yet.

Recognising a model is not supporting it. Nothing listed here is ever opened for
configuration or written to: these names only let the controller picker and
`--doctor` say what a device is ("Cyclone 3") instead of showing an unknown id, so
its owner knows Deadband saw it and can report it. Ids are the USB product ids
(vendor 0x3537) each controller reports when plugged in.

Supported ids live in their model's profile, not here. When a model gains
support, delete its ids from this table (tests/test_known_ids.py fails while an
id is in both). Same-family ids, such as further G7 Pro 8K PC editions, stay
here until an owner has confirmed the layout: one family can still differ in
what it stores where.
"""

# pid: (model name, connection)
KNOWN = {
    # Cyclone 2 identities other than the ones Deadband was built on
    0x101d: ('Cyclone 2', 'wired'),
    0x102a: ('Cyclone 2', 'receiver'),
    # Cyclone 3 (announced for CES 2027)
    0x108e: ('Cyclone 3', 'wired'),
    0x109f: ('Cyclone 3', 'receiver'),
    # G7 Pro 8K PC editions not yet confirmed by an owner
    0x10c9: ('G7 Pro 8K PC', 'wired'),
    0x10ca: ('G7 Pro 8K PC', 'receiver'),
    0x10cb: ('G7 Pro 8K PC', 'wired'),
    0x10cc: ('G7 Pro 8K PC', 'receiver'),
    0x10cd: ('G7 Pro 8K PC', 'wired'),
    0x10ce: ('G7 Pro 8K PC', 'receiver'),
    0x10fb: ('G7 Pro 8K PC', 'wired'),
    0x10fc: ('G7 Pro 8K PC', 'receiver'),
    0x10fd: ('G7 Pro 8K PC', 'wired'),
    0x10fe: ('G7 Pro 8K PC', 'receiver'),
    # Nova Vision
    0x1141: ('Nova Vision', 'wired'),
    0x10bd: ('Nova Vision', 'receiver'),
    # Tarantula Pro (its receiver reports 0x103e, the same id as the Super
    # Nova's receiver, so it is listed under the Super Nova)
    0x1050: ('Tarantula Pro', 'wired'),
    # Tegenaria Lite (wired only)
    0x1093: ('Tegenaria Lite', 'wired'),
}


def model(pid):
    """Model name for a known-but-unsupported id, else None."""
    entry = KNOWN.get(pid)
    return entry[0] if entry else None


def describe(pid):
    """'Cyclone 3 receiver (not supported yet)' for reports, else None."""
    entry = KNOWN.get(pid)
    if not entry:
        return None
    name, conn = entry
    return f'{name} {conn} (not supported yet)'
