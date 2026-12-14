"""Settings shared by the browser and MCP without starting the web application."""
import sys
from pathlib import Path


# Defaults + safe ranges for the Advanced tunables. The reconstruction floor is
# clamped to >=1.0 on purpose: below that, normal SoC sensor noise / BMS recalibration
# while parked would invent phantom charges.
ADVANCED_DEFAULTS = {
    "charge_reconstruct_min_pct": (2.0, 1.0, 10.0),
    "vampire_min_drop_pct":       (0.2, 0.1, 2.0),
    "vampire_min_hours":          (1.0, 1.0, 12.0),
    "charge_dc_min_kw":           (11.0, 11.0, 32.0),
    "soh_temp_min_c":             (15.0, 0.0, 25.0),
}


def ntfy_push():
    """poller/ntfy_push.py, the one sender of both processes (D#515). On the path only for the
    length of the import, because web/ and poller/ share module names."""
    if "ntfy_push" in sys.modules:
        return sys.modules["ntfy_push"]
    _poller = str(Path(__file__).resolve().parent.parent / "poller")
    sys.path.insert(0, _poller)
    try:
        import ntfy_push
    finally:
        sys.path.remove(_poller)
    return ntfy_push
