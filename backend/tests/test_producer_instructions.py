from pathlib import Path

from agents.producer import PRODUCER


def test_splitting_the_producer_keeps_its_instructions_byte_for_byte() -> None:
    # Captured from main at 50fd79c6 before the split in #811.
    before_split = Path(__file__).parent / "fixtures" / "producer_instructions.txt"

    assert PRODUCER.instructions.encode() == before_split.read_bytes()
