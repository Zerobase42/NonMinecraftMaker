#!/usr/bin/env python3
"""Build BOJ A+B (MC) region files without installing Minecraft.

The NBT layout intentionally matches the parser in kipa00/AplusB-mc:
root/Level/{xPos,zPos,Sections[]}, and each section contains
Y, Palette and BlockStates. BlockStates use the pre-1.16 continuous
bit packing expected by that contest compiler.

Two output modes are supported:
  * compact=True  : contest-only single-region/single-chunk layout. It omits
                    the unused timestamp sector and sector padding, exactly
                    as the contest compiler permits. Not a normal Minecraft
                    .mca file.
  * compact=False : ordinary sector-aligned Anvil region layout with the
                    two 4 KiB headers and padded chunk records.

The optional Zopfli compressor emits a standard zlib stream, which the
contest compiler's zlib inflate() can decode.
"""

from __future__ import annotations

import os
import struct
import zlib
from collections import defaultdict
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional, Tuple

SECTOR_BYTES = 4096
HEADER_BYTES = 2 * SECTOR_BYTES

XZ_MIN, XZ_MAX = 0, 511
Y_MIN, Y_MAX = 0, 254  # contest compiler world::getXYZ checks y < 255

COLORS = (
    "white",
    "orange",
    "magenta",
    "light_blue",
    "yellow",
    "lime",
    "pink",
    "gray",
    "light_gray",
    "cyan",
    "purple",
    "blue",
    "brown",
    "green",
    "red",
    "black",
)

PLAIN_BLOCKS = {
    "air",
    "bedrock",
    "stone",
    "sandstone",
    "redstone_wire",
    "redstone_torch",
    "redstone_wall_torch",
    "comparator",
    "repeater",
    "redstone_lamp",
    "lever",
}

# Defaults correspond to the complete property sets checked by the contest
# compiler. They are only defaults; every property can be overridden.
DEFAULT_STATES: Dict[str, Dict[str, str]] = {
    "redstone_wire": {
        "power": "0",
        "east": "none",
        "west": "none",
        "south": "none",
        "north": "none",
    },
    "redstone_torch": {"lit": "true"},
    "redstone_wall_torch": {"lit": "true", "facing": "north"},
    "comparator": {"facing": "north", "mode": "compare", "powered": "false"},
    "repeater": {
        "facing": "north",
        "delay": "1",
        "locked": "false",
        "powered": "false",
    },
    "redstone_lamp": {"lit": "false"},
    "lever": {"face": "wall", "facing": "north", "powered": "false"},
}

ALLOWED_VALUES = {
    "facing": {"east", "west", "south", "north"},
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

EXPECTED_KEYS = {
    "redstone_wire": {"power", "east", "west", "south", "north"},
    "redstone_torch": {"lit"},
    "redstone_wall_torch": {"lit", "facing"},
    "comparator": {"facing", "mode", "powered"},
    "repeater": {"facing", "delay", "locked", "powered"},
    "redstone_lamp": {"lit"},
    "lever": {"face", "facing", "powered"},
}

BlockState = Tuple[str, Tuple[Tuple[str, str], ...]]
Position = Tuple[int, int, int]


def _short_name(block_name: str) -> str:
    name = block_name.strip().lower()
    if name.startswith("minecraft:"):
        name = name[len("minecraft:") :]
    if name in PLAIN_BLOCKS:
        return name
    if name.endswith("_concrete") and name[: -len("_concrete")] in COLORS:
        return name
    raise ValueError(f"Unsupported block name: {block_name!r}")


def _normalise_state(
    name: str, state: Optional[Mapping[str, object]], properties: Mapping[str, object]
) -> Tuple[Tuple[str, str], ...]:
    merged = dict(DEFAULT_STATES.get(name, {}))
    if state is not None:
        if not isinstance(state, Mapping):
            raise TypeError("state must be a mapping, e.g. {'facing': 'east'}")
        for key, value in state.items():
            if key in properties:
                raise TypeError(f"State {key!r} was supplied twice")
            merged[key] = str(value).lower()
    merged.update({key: str(value).lower() for key, value in properties.items()})

    expected = EXPECTED_KEYS.get(name, set())
    if set(merged) != expected:
        missing = sorted(expected - set(merged))
        extra = sorted(set(merged) - expected)
        raise ValueError(f"Invalid states for {name}; missing={missing}, extra={extra}")

    if "power" in merged:
        try:
            power = int(merged["power"])
        except ValueError as exc:
            raise ValueError(
                "redstone_wire power must be an integer from 0 to 15"
            ) from exc
        if not 0 <= power <= 15:
            raise ValueError("redstone_wire power must be from 0 to 15")
        merged["power"] = str(power)

    for key, value in merged.items():
        if key != "power" and value not in ALLOWED_VALUES[key]:
            raise ValueError(f"Invalid state {name}.{key}={value!r}")
    return tuple(sorted(merged.items()))


# ----------------------------- NBT primitives -----------------------------
# NBT types: byte=1, int=3, long=4, string=8, list=9, compound=10,
# long array=12.
def _nbt_name(value: str) -> bytes:
    raw = value.encode("utf-8")
    if len(raw) > 65535:
        raise ValueError("NBT string exceeds 65535 UTF-8 bytes")
    return struct.pack(">H", len(raw)) + raw


def _tag(tag_type: int, name: str, payload: bytes) -> bytes:
    return bytes((tag_type,)) + _nbt_name(name) + payload


def _compound(tags: Iterable[bytes]) -> bytes:
    return b"".join(tags) + b"\x00"


def _palette_entry(block_name: str, states: Tuple[Tuple[str, str], ...]) -> bytes:
    tags = [_tag(8, "Name", _nbt_name(block_name))]
    if states:
        property_tags = [_tag(8, key, _nbt_name(value)) for key, value in states]
        tags.append(_tag(10, "Properties", _compound(property_tags)))
    return _compound(tags)


def _pack_indices(indices: List[int], palette_size: int) -> bytes:
    """Pack 4096 indices continuously across 64-bit words (pre-1.16)."""
    bits = max(4, (palette_size - 1).bit_length())
    total_bits = len(indices) * bits
    longs = [0] * ((total_bits + 63) // 64)
    mask = (1 << bits) - 1
    for i, value in enumerate(indices):
        if value & ~mask:
            raise ValueError("Palette index does not fit the selected bit width")
        bit_pos = i * bits
        word = bit_pos >> 6
        offset = bit_pos & 63
        longs[word] |= value << offset
        spill = offset + bits - 64
        if spill > 0:
            longs[word + 1] |= value >> (bits - spill)
    return struct.pack(">i", len(longs)) + b"".join(
        struct.pack(">Q", value & 0xFFFFFFFFFFFFFFFF) for value in longs
    )


def _build_section(
    section_y: int, placed: Mapping[int, BlockState]
) -> Tuple[bytes, int, int]:
    # Populate exactly the states used. Air is included only where the section
    # has an unplaced block; this avoids wasting a palette slot in full sections.
    air: BlockState = ("minecraft:air", ())
    values: List[BlockState] = [air] * 4096
    for block_index, state in placed.items():
        values[block_index] = state

    palette: List[BlockState] = []
    palette_index: Dict[BlockState, int] = {}
    indices: List[int] = []
    for state in values:
        index = palette_index.get(state)
        if index is None:
            index = len(palette)
            palette_index[state] = index
            palette.append(state)
        indices.append(index)

    palette_data = b"".join(_palette_entry(name, states) for name, states in palette)
    palette_tag = _tag(
        9, "Palette", bytes((10,)) + struct.pack(">i", len(palette)) + palette_data
    )
    block_states_tag = _tag(12, "BlockStates", _pack_indices(indices, len(palette)))
    section = _compound(
        [
            _tag(1, "Y", struct.pack(">b", section_y)),
            palette_tag,
            block_states_tag,
        ]
    )
    bits = max(4, (len(palette) - 1).bit_length())
    return section, len(palette), bits


def _build_chunk_nbt(
    chunk_x: int, chunk_z: int, sections: Mapping[int, Mapping[int, BlockState]]
) -> Tuple[bytes, List[Tuple[int, int, int]]]:
    # sections: section_y -> (local YZX block index -> blockstate)
    section_blobs: List[bytes] = []
    palette_stats: List[Tuple[int, int, int]] = []
    for section_y in sorted(sections):
        blob, count, bits = _build_section(section_y, sections[section_y])
        section_blobs.append(blob)
        palette_stats.append((section_y, count, bits))

    sections_tag = _tag(
        9,
        "Sections",
        bytes((10,)) + struct.pack(">i", len(section_blobs)) + b"".join(section_blobs),
    )
    # The contest compiler only needs xPos, zPos and Sections. Deliberately
    # omit DataVersion, lighting, heightmaps, entities, ticks and other metadata.
    level_tag = _tag(
        10,
        "Level",
        _compound(
            [
                _tag(3, "xPos", struct.pack(">i", chunk_x)),
                _tag(3, "zPos", struct.pack(">i", chunk_z)),
                sections_tag,
            ]
        ),
    )
    root = _tag(10, "", _compound([level_tag]))
    return root, palette_stats


def _compress(payload: bytes, compressor: str) -> bytes:
    compressor = compressor.lower()
    if compressor == "zlib":
        return zlib.compress(payload, level=9)
    if compressor == "zopfli":
        try:
            import zopfli.zlib  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "Zopfli is not installed; run: python -m pip install zopfli"
            ) from exc
        result = zopfli.zlib.compress(payload)
        # Guard against an incompatible package/build.
        zlib.decompress(result)
        return result
    raise ValueError("compressor must be 'zopfli' or 'zlib'")


class MinecraftWorld:
    """Builder for the BOJ challenge's x/z=0..511 and y=0..254 space."""

    def __init__(self, validate_supports: bool = True) -> None:
        self.blocks: Dict[Position, BlockState] = {}
        self.validate_supports = validate_supports
        self.last_stats: Dict[str, object] = {}

    def set_block(self,coord: Tuple[int, int, int],block_name: str,state: Optional[Mapping[str, object]] = None,**properties: object,) -> None:
        """Set one block at (x, y, z), replacing any previous block there.

        Properties can be passed as keywords or in a state mapping:
            set_block((1, 2, 3), "repeater", facing="east", delay=2)
            set_block((1, 2, 3), "repeater", state={"facing": "east", "delay": 2})
        """
        x,y,z=coord
        if not all(isinstance(v, int) and not isinstance(v, bool) for v in (x, y, z)):
            raise TypeError("x, y and z must be integers")
        if not (
            XZ_MIN <= x <= XZ_MAX and Y_MIN <= y <= Y_MAX and XZ_MIN <= z <= XZ_MAX
        ):
            raise ValueError(f"Coordinate outside contest bounds: ({x}, {y}, {z})")

        short = _short_name(block_name)
        if short == "air":
            if state or properties:
                raise ValueError("air does not accept block states")
            self.blocks.pop((x, y, z), None)
            return
        full_name = "minecraft:" + short
        normal_state = _normalise_state(short, state, properties)
        self.blocks[(x, y, z)] = (full_name, normal_state)

    def remove_block(self, x: int, y: int, z: int) -> None:
        self.blocks.pop((x, y, z), None)

    @staticmethod
    def _is_opaque(block: Optional[BlockState]) -> bool:
        if block is None:
            return False
        name = block[0]
        return name in {
            "minecraft:bedrock",
            "minecraft:stone",
            "minecraft:sandstone",
            "minecraft:redstone_lamp",
        } or name.endswith("_concrete")

    def _validate(self) -> None:
        if not self.validate_supports:
            return
        for (x, y, z), (name, properties) in self.blocks.items():
            short = name.split(":", 1)[1]
            props = dict(properties)
            support: Optional[Position] = None
            if short in {"redstone_wire", "redstone_torch", "repeater", "comparator"}:
                support = (x, y - 1, z)
            elif short in {"lever", "redstone_wall_torch"}:
                # The facing direction points away from the supporting block.
                dx, dz = {
                    "east": (-1, 0),
                    "west": (1, 0),
                    "south": (0, -1),
                    "north": (0, 1),
                }[props["facing"]]
                support = (x + dx, y, z + dz)
            if support is not None and not self._is_opaque(self.blocks.get(support)):
                raise ValueError(
                    f"{name} at ({x},{y},{z}) needs an opaque support at {support}"
                )

    def statistics(self) -> Dict[str, object]:
        chunks = {(x >> 4, z >> 4) for x, y, z in self.blocks}
        sections = {(x >> 4, z >> 4, y >> 4) for x, y, z in self.blocks}
        blockstates = {state for state in self.blocks.values()}
        return {
            "blocks": len(self.blocks),
            "chunks": len(chunks),
            "sections": len(sections),
            "distinct_block_states": len(blockstates),
            "chunk_coordinates": sorted(chunks, key=lambda p: (p[1], p[0])),
            "section_coordinates": sorted(sections, key=lambda p: (p[2], p[1], p[0])),
        }

    def save(self,filename: str = "r.0.0.mca",*,compact: bool = True,compressor: str = "zopfli",one_section: bool = False,) -> Path:
        """Write a region file.

        compact=True is the smallest contest-specific representation and
        requires all placed blocks to belong to exactly one chunk. The chunk
        record is written immediately after the 4096-byte location header,
        without timestamp sector or end padding. This is NOT a valid regular
        Minecraft Anvil file, but is accepted by the referenced BOJ compiler.

        one_section=True additionally requires all placed blocks to fit in
        one 16x16x16 section (the blog's most compact target).

        compact=False writes a normal sector-aligned region container.
        """
        self._validate()
        chunks: Dict[Tuple[int, int], Dict[int, Dict[int, BlockState]]] = defaultdict(
            lambda: defaultdict(dict)
        )
        for (x, y, z), state in self.blocks.items():
            cx, cz = x >> 4, z >> 4
            section_y = y >> 4
            lx, ly, lz = x & 15, y & 15, z & 15
            block_index = (ly << 8) | (lz << 4) | lx  # YZX order
            chunks[(cx, cz)][section_y][block_index] = state

        if not chunks:
            raise ValueError("Cannot save an empty world: no chunk would be present")
        if one_section:
            section_keys = {(x >> 4, z >> 4, y >> 4) for x, y, z in self.blocks}
            if len(section_keys) != 1:
                raise ValueError(
                    "one_section=True requires every placed block to fit in "
                    "the same 16x16x16 section"
                )

        built: Dict[
            Tuple[int, int], Tuple[bytes, bytes, List[Tuple[int, int, int]]]
        ] = {}
        for (cx, cz), sections in chunks.items():
            nbt, stats = _build_chunk_nbt(cx, cz, sections)
            compressed = _compress(nbt, compressor)
            record = struct.pack(">I", len(compressed) + 1) + b"\x02" + compressed
            built[(cx, cz)] = (nbt, record, stats)

        if compact:
            if len(built) != 1:
                raise ValueError(
                    "compact=True requires exactly one non-empty chunk. "
                    "Keep every block within one 16x16 X/Z chunk, or use compact=False."
                )
            (cx, cz), (_, record, palette_stats) = next(iter(built.items()))
            sector_count = (len(record) + SECTOR_BYTES - 1) // SECTOR_BYTES
            if sector_count > 255:
                raise ValueError("Chunk record exceeds the Anvil sector-count field")
            header = bytearray(SECTOR_BYTES)  # only the location table
            slot = cx + cz * 32
            header[slot * 4 : (slot + 1) * 4] = (1).to_bytes(3, "big") + bytes(
                (sector_count,)
            )
            output = bytes(header) + record  # intentionally no timestamp or padding
        else:
            header = bytearray(HEADER_BYTES)
            payload = bytearray()
            sector_offset = 2
            palette_stats = []
            for (cx, cz), (_, record, chunk_stats) in sorted(
                built.items(), key=lambda item: (item[0][1], item[0][0])
            ):
                sector_count = (len(record) + SECTOR_BYTES - 1) // SECTOR_BYTES
                if not 1 <= sector_count <= 255:
                    raise ValueError(f"Chunk ({cx},{cz}) exceeds the 255-sector limit")
                slot = cx + cz * 32
                header[slot * 4 : (slot + 1) * 4] = sector_offset.to_bytes(
                    3, "big"
                ) + bytes((sector_count,))
                # The timestamp table is present and initialized to zero.
                start = SECTOR_BYTES + slot * 4
                header[start : start + 4] = b"\x00\x00\x00\x00"
                payload.extend(record)
                payload.extend(b"\x00" * (sector_count * SECTOR_BYTES - len(record)))
                sector_offset += sector_count
                palette_stats.extend(chunk_stats)
            output = bytes(header) + bytes(payload)

        out_path = Path(filename)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(output)

        unique_sections = sum(len(v[2]) for v in built.values())
        self.last_stats = {
            **self.statistics(),
            "format": (
                "contest-compact (not vanilla Anvil)"
                if compact
                else "sector-aligned Anvil container"
            ),
            "compressor": compressor,
            "file_bytes": len(output),
            "chunk_record_bytes": sum(len(v[1]) for v in built.values()),
            "palette_sections": unique_sections,
            "palette_details": [
                {"section_y": y, "palette_entries": n, "bits_per_block": b}
                for y, n, b in palette_stats
            ],
        }
        file_size = os.path.getsize(filename)

        print(f"[+] 저장 완료: {filename}")
        print(f"[+] 파일 크기: {file_size:,} bytes ({file_size / 1024:.2f} KB)")
        return out_path


# Short alias for users who prefer the requested function-style API.
World = MinecraftWorld


if __name__ == "__main__":
    world = MinecraftWorld()
    # A tiny one-chunk example. The wire is supported by the stone below it.
    world.set_block(10, 63, 10, "stone")
    world.set_block(10, 64, 10, "redstone_wire", power=0)
    world.set_block(11, 63, 10, "stone")
    world.set_block(11, 64, 10, "redstone_lamp", lit=False)
    path = world.save("r.0.0.mca", compact=True, compressor="zopfli")
    print(f"Created {path.resolve()} ({path.stat().st_size:,} bytes)")
    print(world.last_stats)
