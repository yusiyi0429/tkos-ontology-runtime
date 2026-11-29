"""python -m world_gate：Windows 上用这个入口（同 world 的约定，见接入说明）。"""
import sys

from .cli import main

sys.exit(main())
