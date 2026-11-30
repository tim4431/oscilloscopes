"""A window for every oscilloscope of the scopes package, on insthub (python -m scopes_gui).

    __main__    finds the scope on the bus (or hosts it from instruments.toml), opens the window
    window      the traces, the panel, the tool dock and the overlays; the one action table
    widgets     chips, cards, value fields, segmented choices, toasts, banner, pill, help card
    theme       the palettes and channel colours (the only place colours are defined)
    icons       toolbar icons drawn in code
    units       numbers with units: formatting and parsing (no Qt)
    analysis    measurements on traces: pure functions over arrays (no Qt)
    config      interface preferences, ~/.config/scopes-gui.json

See docs/gui.md.  Imports nothing heavy: the window's modules import Qt when used.
"""
