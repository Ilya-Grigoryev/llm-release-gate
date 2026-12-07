"""The study's analysis, from recorded runs to every registered table and figure: see study/analysis/README.md.

uv run python study/analyze.py --out data/analysis/RUN [--blind] [options]
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from analysis.cli import main

if __name__ == "__main__":
    sys.exit(main())
