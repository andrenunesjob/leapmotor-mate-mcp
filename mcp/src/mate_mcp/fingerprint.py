import hashlib
import json


def fingerprint(view) -> str:
    """Hash the normalized JSON view: sorted keys, compact UTF-8, no non-JSON numbers."""
    encoded = json.dumps(view, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()
