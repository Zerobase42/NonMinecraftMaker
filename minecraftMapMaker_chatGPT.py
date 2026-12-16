from pathlib import Path
import struct
import zlib
import io
import math

# ---------- TAGS ----------

TAG_End = 0
TAG_Byte = 1
TAG_Int = 3
TAG_Long = 4
TAG_String = 8
TAG_List = 9
TAG_Compound = 10
TAG_Long_Array = 12

# ---------- NBT HELPERS ----------

def write_tag_header(buf, tag, name):
    buf.write(bytes([tag]))

    b = name.encode()

    buf.write(struct.pack(">H", len(b)))
    buf.write(b)

def write_string(buf, s):
    b = s.encode()

    buf.write(struct.pack(">H", len(b)))
    buf.write(b)

# ---------- BLOCKSTATE PACK ----------

def pack_blockstates(values, bits):

    result = []

    current = 0
    used = 0

    mask = (1 << bits) - 1

    for value in values:

        current |= (value & mask) << used

        used += bits

        while used >= 64:

            result.append(current & ((1 << 64) - 1))

            current >>= 64
            used -= 64

    if used:
        result.append(current)

    return result

# ---------- CHUNK ----------

def make_chunk():

    buf = io.BytesIO()

    # root
    write_tag_header(buf, TAG_Compound, "")

    # Level
    write_tag_header(buf, TAG_Compound, "Level")

    # basic info
    write_tag_header(buf, TAG_Int, "xPos")
    buf.write(struct.pack(">i", 0))

    write_tag_header(buf, TAG_Int, "zPos")
    buf.write(struct.pack(">i", 0))

    write_tag_header(buf, TAG_String, "Status")
    write_string(buf, "full")

    # Sections
    write_tag_header(buf, TAG_List, "Sections")

    buf.write(bytes([TAG_Compound]))

    # section count
    buf.write(struct.pack(">i", 1))

    # ---------- section ----------

    # Y
    write_tag_header(buf, TAG_Byte, "Y")
    buf.write(b"\x00")

    # Palette
    write_tag_header(buf, TAG_List, "Palette")

    buf.write(bytes([TAG_Compound]))

    # palette size
    buf.write(struct.pack(">i", 2))

    # air
    write_tag_header(buf, TAG_String, "Name")
    write_string(buf, "minecraft:air")
    buf.write(bytes([TAG_End]))

    # stone
    write_tag_header(buf, TAG_String, "Name")
    write_string(buf, "minecraft:stone")
    buf.write(bytes([TAG_End]))

    # BlockStates
    write_tag_header(buf, TAG_Long_Array, "BlockStates")

    # all stone
    blocks = [1] * 4096

    bits = 4

    packed = pack_blockstates(blocks, bits)

    buf.write(struct.pack(">i", len(packed)))

    for x in packed:
        buf.write(struct.pack(">q", x))

    # end section
    buf.write(bytes([TAG_End]))

    # end Level
    buf.write(bytes([TAG_End]))

    # end root
    buf.write(bytes([TAG_End]))

    return buf.getvalue()

# ---------- COMPRESS ----------

nbt = make_chunk()

compressed = zlib.compress(nbt)

chunk = (
    struct.pack(">I", len(compressed) + 1)
    + b"\x02"
    + compressed
)

# ---------- REGION ----------

sector_size = 4096

sector_count = (
    (len(chunk) + sector_size - 1)
    // sector_size
)

chunk = chunk.ljust(
    sector_count * sector_size,
    b"\x00"
)

locations = bytearray(4096)
timestamps = bytearray(4096)

offset = 2

locations[0:4] = bytes([
    (offset >> 16) & 255,
    (offset >> 8) & 255,
    offset & 255,
    sector_count
])

region = (
    bytes(locations)
    + bytes(timestamps)
    + chunk
)

# ---------- SAVE ----------

out = Path(__file__).with_name("r.0.0.mca")

out.write_bytes(region)

print("saved:", out)
print("chunk size:", len(chunk))

print("region size:", len(region))
print(region.decode)