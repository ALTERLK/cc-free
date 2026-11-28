"""Entry point that works under `python -I` (isolated mode does not put this folder on sys.path by itself):

    python -I -X utf8 E:\\cc-free\\gui\\backend\\run.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ccgui.__main__ import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
