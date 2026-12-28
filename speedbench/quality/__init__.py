"""Offline question bank and full-suite quality evaluation."""

from __future__ import annotations

DOMAINS = {
    "math": "Mathematics",
    "science": "Science",
    "logic": "Logical Reasoning",
    "abstract": "Abstract Reasoning",
    "coding": "Coding",
    "instructions": "Instruction Following",
    "context": "Long Context",
    "functions": "Function Calling",
    "agent": "Agentic Reasoning",
    "terminal": "Terminal",
}
LEVELS = {"hard": 100, "very-hard": 150, "extreme": 180}
COLORS = {"hard": (255, 159, 58), "very-hard": (255, 87, 85), "extreme": (182, 130, 255)}
NAMES = {"hard": "Hard", "very-hard": "Very Hard", "extreme": "Extreme"}
VERSION = "1.0.1"
# Kept in source so results from a different pack cannot silently share an ID.
PACK_HASHES = {
    1: "9d0e7cb62e1f4b97cf85ec8f85c25fcaa79211d2a3eeef529fb1ae336fe866aa",
    VERSION: "94332ef634a4e3b6c35fd863fcd27c22895d2d08ed3908b351e1d4b81eea5823",
}
PACK_SHA256 = PACK_HASHES[VERSION]


def slots(difficulty):
    """Every harder suite has an identical prefix, interleaved in ten-domain rounds."""
    for index in range(1, LEVELS[difficulty] + 1):
        tier = next(level for level, end in LEVELS.items() if index <= end)
        yield index, tier, tuple(DOMAINS)[(index - 1) % len(DOMAINS)]
