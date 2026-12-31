"""Every suite runs against the fictional team in crew.example.json, never a local crew.json."""

import os
from pathlib import Path

os.environ["CREW_CONFIG"] = str(Path(__file__).with_name("crew.example.json"))
