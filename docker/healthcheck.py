#!/usr/bin/env python3
from __future__ import annotations

import os
import sys
import urllib.request

port = os.getenv("PORT", "8000")
try:
    with urllib.request.urlopen(
        f"http://127.0.0.1:{port}/healthz",
        timeout=3,
    ) as response:
        sys.exit(0 if response.status == 200 else 1)
except Exception:
    sys.exit(1)