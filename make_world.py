from mc_world_builder import World

world = World()

for r in range(16):
    for c in range(16):
        world.set_block(r, 0, c, "stone")

# (x, y, z)에 블록 설치
world.set_block((0, 1, 0), "lime_concrete")

# 블록 상태 지정
world.set_block((1, 1, 0), "lever", face="wall", facing="east", powered=False)

# 딕셔너리로도 상태 지정 가능
world.set_block(
    (2, 1, 0),
    "repeater",
    state={"facing": "east", "delay": 1, "locked": False, "powered": False},
)

# 저장
world.save("r.0.0.mca", compact=True, compressor="zopfli", one_section=True)
