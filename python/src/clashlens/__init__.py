"""Clash Lens Python services.

NumPy's OpenBLAS is held to one thread here, before anything imports NumPy,
because it only reads the setting then. Otherwise every service process
starts a thread per core, and scoring the board takes five times the
processor time for the same wait.
"""

import os

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
