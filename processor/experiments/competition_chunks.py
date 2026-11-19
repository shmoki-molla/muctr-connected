"""Compatibility imports for offline probes."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from competition_model.chunks import read_blocks, make_chunks
