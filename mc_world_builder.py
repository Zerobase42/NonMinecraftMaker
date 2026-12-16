#!/usr/bin/env python3
"""Create the contest-compatible Minecraft Java Edition region file r.0.0.mca.

No Minecraft installation and no third-party Python packages are required.

The writer targets the 1.15.2 chunk layout (DataVersion 2230):
Level/Sections/Palette/BlockStates, with the pre-1.16 continuous bit packing
that the A+B (MC) contest compiler reads.
"""

from __future__ import annotations

import struct
import zopfli.zlib
from collections import defaultdict
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Tuple

# The contest compiler reads y < 255 (not y <= 255), so y=255 is excluded.
MIN_XZ, MAX_XZ = 0, 511
MIN_Y, MAX_Y = 0, 254
DATA_VERSION = 2230  # Java Edition 1.15.2
SECTOR_BYTES = 4096
HEADER_BYTES = SECTOR_BYTES * 2

CONCRETE_COLORS = {
    "white", "orange", "magenta", "light_blue", "yellow", "lime",
    "pink", "gray", "light_gray", "cyan", "purple", "blue",
    "brown", "green", "red", "black",
}

# Defaults are deliberately complete: the contest compiler checks that every
# supported redstone block has exactly the properties it expects.
DEFAULT_STATES: Dict[str, Dict[str, str]] = {
    "redstone_wire": {
        "power": "0", "east": "none", "west": "none",
        "south": "none", "north": "none",
    },
    "redstone_torch": {"lit": "true"},
    "redstone_wall_torch": {"lit": "true", "facing": "north"},
    "comparator": {"facing": "north", "mode": "compare", "powered": "false"},
    "repeater": {
        "facing": "north", "delay": "1", "locked": "false",
        "powered": "false",
    },
    "redstone_lamp": {"lit": "false"},
    "lever": {"face": "wall", "facing": "north", "powered": "false"},
}

ALLOWED_PLAIN_BLOCKS = {
    "air", "bedrock", "stone", "sandstone", "redstone_wire",
    "redstone_torch", "redstone_wall_torch", "comparator", "repeater",
    "redstone_lamp", "lever",
}

VALID_STATE_VALUES = {
    "facing": {"east", "west", "north", "south"},
    "face": {"wall"},
    "lit": {"true", "false"},
    "powered": {"true", "false"},
    "locked": {"true", "false"},
    "mode": {"compare", "subtract"},
    "delay": {"1", "2", "3", "4"},
    "east": {"none", "side", "up"},
    "west": {"none", "side", "up"},
    "south": {"none", "side", "up"},
    "north": {"none", "side", "up"},
}

EXPECTED_STATE_KEYS = {
    "redstone_wire": {"power", "east", "west", "south", "north"},
    "redstone_torch": {"lit"},
    "redstone_wall_torch": {"lit", "facing"},
    "comparator": {"facing", "mode", "powered"},
    "repeater": {"facing", "delay", "locked", "powered"},
    "redstone_lamp": {"lit"},
    "lever": {"face", "facing", "powered"},
}


def _normalise_block_name(block_name: str) -> str:
    name = block_name.strip().lower()
    if name.startswith("minecraft:"):
        name = name[len("minecraft:"):]
    if name in ALLOWED_PLAIN_BLOCKS:
        return "minecraft:" + name
    if name.endswith("_concrete") and name[:-len("_concrete")] in CONCRETE_COLORS:
        return "minecraft:" + name
    raise ValueError(f"Unsupported block name: {block_name!r}")


def _normalise_states(short_name: str, states: Mapping[str, object]) -> Tuple[Tuple[str, str], ...]:
    merged = dict(DEFAULT_STATES.get(short_name, {}))
    for key, value in states.items():
        if key not in merged:
            raise ValueError(f"{short_name} does not accept state {key!r}")
        merged[key] = str(value).lower()

    # These checks mirror the subset understood by the contest compiler.
    expected = EXPECTED_STATE_KEYS.get(short_name, set())
    if set(merged) != expected:
        raise ValueError(f"{short_name} needs exactly these states: {sorted(expected)}")
    for key, value in merged.items():
        if key == "power":
            try:
                n = int(value)
            except ValueError as exc:
                raise ValueError("redstone_wire power must be an integer 0..15") from exc
            if not 0 <= n <= 15:
                raise ValueError("redstone_wire power must be 0..15")
            merged[key] = str(n)
        elif value not in VALID_STATE_VALUES.get(key, set()):
            raise ValueError(f"Invalid value for {short_name}.{key}: {value!r}")
    return tuple(sorted(merged.items()))


# ------------------------------- NBT writer -------------------------------
# NBT tag IDs used here: Byte=1, Int=3, Long=4, String=8, List=9,
# Compound=10, Long_Array=12.


def _nbt_string_payload(value: str) -> bytes:
    raw = value.encode("utf-8")
    if len(raw) > 65535:
        raise ValueError("NBT string is too long")
    return struct.pack(">H", len(raw)) + raw


def _tag(tag_type: int, name: str, payload: bytes) -> bytes:
    return bytes((tag_type,)) + _nbt_string_payload(name) + payload


def _compound_payload(tags: Iterable[bytes]) -> bytes:
    return b"".join(tags) + b"\x00"  # TAG_End


def _palette_entry(name: str, states: Tuple[Tuple[str, str], ...]) -> bytes:
    tags = [_tag(8, "Name", _nbt_string_payload(name))]
    if states:
        props = [_tag(8, key, _nbt_string_payload(value)) for key, value in states]
        tags.append(_tag(10, "Properties", _compound_payload(props)))
    return _compound_payload(tags)


def _pack_block_states(indices: List[int], palette_size: int) -> bytes:
    """Pack 4096 palette indices in the pre-1.16 continuous bit layout."""
    bits = max(4, (palette_size - 1).bit_length())
    total_bits = len(indices) * bits
    longs = [0] * ((total_bits + 63) // 64)

    for i, value in enumerate(indices):
        bit_pos = i * bits
        long_index = bit_pos >> 6
        offset = bit_pos & 63
        longs[long_index] |= value << offset
        spill = offset + bits - 64
        if spill > 0:
            longs[long_index + 1] |= value >> (bits - spill)

    return struct.pack(">i", len(longs)) + b"".join(
        struct.pack(">Q", value & 0xFFFFFFFFFFFFFFFF) for value in longs
    )


def _build_section(section_y: int, placed: List[Tuple[int, int, int, str, Tuple[Tuple[str, str], ...]]]) -> bytes:
    # Palette index 0 is always air. Unused palette entries are valid and make
    # the one-state case safe for the contest parser, which expects BlockStates.
    palette: List[Tuple[str, Tuple[Tuple[str, str], ...]]] = [("minecraft:air", ())]
    palette_lookup = {palette[0]: 0}
    indices = [0] * 4096

    for lx, ly, lz, name, states in placed:
        key = (name, states)
        palette_index = palette_lookup.get(key)
        if palette_index is None:
            palette_index = len(palette)
            palette_lookup[key] = palette_index
            palette.append(key)
        # The contest compiler uses YZX ordering: y*256 + z*16 + x.
        block_index = (ly << 8) | (lz << 4) | lx
        indices[block_index] = palette_index

    palette_payloads = b"".join(_palette_entry(name, states) for name, states in palette)
    palette_list = _tag(
        9, "Palette",
        bytes((10,)) + struct.pack(">i", len(palette)) + palette_payloads,
    )
    block_states = _tag(12, "BlockStates", _pack_block_states(indices, len(palette)))
    return _compound_payload([
        _tag(1, "Y", struct.pack(">b", section_y)),
        palette_list,
        block_states,
    ])


def _build_chunk_nbt(chunk_x: int, chunk_z: int,
                     sections: Mapping[int, List[Tuple[int, int, int, str, Tuple[Tuple[str, str], ...]]]]) -> bytes:
    section_payloads = b"".join(
        _build_section(section_y, sections[section_y])
        for section_y in sorted(sections)
    )
    sections_list = _tag(
        9, "Sections",
        bytes((10,)) + struct.pack(">i", len(sections)) + section_payloads,
    )
    level = _tag(10, "Level", _compound_payload([
        _tag(3, "xPos", struct.pack(">i", chunk_x)),
        _tag(3, "zPos", struct.pack(">i", chunk_z)),
        _tag(4, "LastUpdate", struct.pack(">q", 0)),
        sections_list,
    ]))
    return _tag(10, "", _compound_payload([
        _tag(3, "DataVersion", struct.pack(">i", DATA_VERSION)),
        level,
    ]))


class MinecraftWorld:
    """In-memory block builder for the contest's 0..511 × 0..254 × 0..511 area."""

    def __init__(self) -> None:
        # (x, y, z) -> (namespaced block ID, sorted state properties)
        self.blocks: Dict[Tuple[int, int, int], Tuple[str, Tuple[Tuple[str, str], ...]]] = {}

    def set_block(self, x: int, y: int, z: int, block_name: str, **states: object) -> None:
        """Place/replace one block at (x,y,z).

        Example:
            world.set_block(10, 63, 10, "stone")
            world.set_block(10, 64, 10, "redstone_wire", power=0,
                            east="side", west="none", north="none", south="none")
        """
        if not (MIN_XZ <= x <= MAX_XZ and MIN_Y <= y <= MAX_Y and MIN_XZ <= z <= MAX_XZ):
            raise ValueError(f"Coordinate outside contest bounds: ({x}, {y}, {z})")
        full_name = _normalise_block_name(block_name)
        short_name = full_name.split(":", 1)[1]
        normal_states = _normalise_states(short_name, states)
        self.blocks[(x, y, z)] = (full_name, normal_states)

    def _validate_supports(self) -> None:
        opaque = {"minecraft:bedrock", "minecraft:stone", "minecraft:sandstone", "minecraft:redstone_lamp"}
        opaque.update("minecraft:" + color + "_concrete" for color in CONCRETE_COLORS)
        for (x, y, z), (name, states) in self.blocks.items():
            state = dict(states)
            support = None
            short = name.split(":", 1)[1]
            if short in {"redstone_wire", "redstone_torch", "repeater", "comparator"}:
                support = (x, y - 1, z)
            elif short in {"lever", "redstone_wall_torch"}:
                # The facing property points away from its supporting wall.
                dx, dz = {
                    "east": (-1, 0), "west": (1, 0),
                    "south": (0, -1), "north": (0, 1),
                }[state["facing"]]
                support = (x + dx, y, z + dz)
            if support is not None:
                placed = self.blocks.get(support)
                if placed is None or placed[0] not in opaque:
                    raise ValueError(
                        f"{name} at ({x},{y},{z}) has no opaque support at {support}"
                    )

    def save(self, filename: str = "r.0.0.mca") -> Path:
        """Write the one required region file and return its path."""
        self._validate_supports()
        # All legal x/z coordinates lie in region (0, 0).
        chunks: Dict[Tuple[int, int], Dict[int, List[Tuple[int, int, int, str, Tuple[Tuple[str, str], ...]]]]] = defaultdict(lambda: defaultdict(list))
        for (x, y, z), (name, states) in self.blocks.items():
            cx, cz = x >> 4, z >> 4
            section_y = y >> 4
            lx, ly, lz = x & 15, y & 15, z & 15
            chunks[(cx, cz)][section_y].append((lx, ly, lz, name, states))

        header = bytearray(HEADER_BYTES)
        payload = bytearray()
        sector_offset = 2

        for (cx, cz) in sorted(chunks, key=lambda p: (p[1], p[0])):
            nbt = _build_chunk_nbt(cx, cz, chunks[(cx, cz)])
            compressed = zopfli.zlib.compress(nbt)
            record = struct.pack(">I", len(compressed) + 1) + b"\x02" + compressed
            sector_count = (len(record) + SECTOR_BYTES - 1) // SECTOR_BYTES
            if not 1 <= sector_count <= 255:
                raise ValueError(f"Chunk ({cx},{cz}) is too large for a normal .mca record")

            # Region slot = local chunk x + local chunk z * 32.
            slot = cx + cz * 32
            location = sector_offset.to_bytes(3, "big") + bytes((sector_count,))
            header[slot * 4:(slot + 1) * 4] = location
            # Timestamps are unused by the contest compiler; zero is valid.
            header[SECTOR_BYTES + slot * 4:SECTOR_BYTES + (slot + 1) * 4] = b"\x00\x00\x00\x00"

            payload.extend(record)
            payload.extend(b"\x00" * (sector_count * SECTOR_BYTES - len(record)))
            sector_offset += sector_count

        out_path = Path(filename)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(header + payload)
        return out_path


if __name__ == "__main__":
    world = MinecraftWorld()

    # Small example. The stone supports the redstone wire.
    world.set_block(10, 63, 10, "stone")
    world.set_block(
        10, 64, 10, "redstone_wire",
        power=0, east="side", west="none", north="none", south="none",
    )
    world.set_block(11, 63, 10, "stone")
    world.set_block(11, 64, 10, "redstone_lamp", lit=False)

    output = world.save("r.0.0.mca")
    print(f"Created {output.resolve()} ({output.stat().st_size:,} bytes)")
