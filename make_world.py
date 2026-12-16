from mc_world_builder import MinecraftWorld

world = MinecraftWorld()

# 지지 블록
world.set_block(10, 63, 20, "stone")

# 리피터
world.set_block(
    10, 64, 20, "repeater",
    facing="east",
    delay=4,
    powered=False,
    locked=False
)

# 레드스톤 와이어
world.set_block(
    11, 63, 20, "stone"
)
world.set_block(
    11, 64, 20, "redstone_wire",
    power=15,
    east="side"
)

# 입력 레버
world.set_block(19, 64, 20, "lime_concrete")
world.set_block(
    20, 64, 20, "lever",
    facing="east",
    powered=True
)

# 출력 램프
world.set_block(
    30, 64, 20, "redstone_lamp",
    lit=False
)

# 저장
world.save("r.0.0.mca")