"""Read one compressed item at a time. Never unpack question files to disk."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from . import LEVELS, PACK_HASHES, VERSION, slots

PACK = Path(__file__).with_name(f"v{VERSION}.sbq")


class Bank:
    def __init__(self, path=None, *, version=VERSION):
        if version not in PACK_HASHES:
            raise ValueError("Unknown Quality pack version.")
        self.version = version
        self.path = path if path is not None else PACK.with_name(f"v{version}.sbq")

    def __enter__(self):
        if not self.path.is_file():
            raise ValueError("Missing Quality question pack. Reinstall the complete SpeedBench package.")
        self.source = self.path.open("rb")
        try:
            digest = hashlib.sha256()
            for block in iter(lambda: self.source.read(131072), b""):
                digest.update(block)
            if digest.hexdigest() != PACK_HASHES[self.version]:
                raise ValueError("Quality pack integrity check failed. Reinstall SpeedBench.")
            self.archive = ZipFile(self.source)
            if self.archive.namelist() != [str(i) for i in range(1, LEVELS["extreme"] + 1)]:
                raise ValueError("Incompatible Quality question bank.")
        except BaseException:
            self.source.close()
            raise
        return self

    def __exit__(self, *exc):
        self.archive.close()
        self.source.close()

    def items(self, difficulty):
        for index, tier, domain in slots(difficulty):
            try:
                member = self.archive.getinfo(str(index))
                if member.file_size > 2_000_000 or member.compress_type != ZIP_DEFLATED:
                    raise ValueError
                item = json.loads(self.archive.read(member))
                if (item["tier"] != tier or item["domain"] != domain or item["number"] != index
                        or not re.fullmatch(r"[A-Za-z0-9 ,()+&-]{1,64}", item["title"])):
                    raise ValueError
                if self.version == VERSION and domain == "instructions":
                    expected = {"hard": 3, "very-hard": 5, "extreme": 7}[tier]
                    if (item["judge"] != "constrained" or not item["target"]
                            or len(item["format_rules"]) != expected
                            or item["format_rules"].keys() != item["rule_sources"].keys()):
                        raise ValueError
            except (BadZipFile, KeyError, ValueError, TypeError):
                raise ValueError(f"Invalid Quality pack record {index}.") from None
            yield item
            del item
