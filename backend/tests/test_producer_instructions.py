from pathlib import Path

from agents.producer import PRODUCER


def test_splitting_the_producer_keeps_its_instructions_byte_for_byte() -> None:
    # Captured from main before the split in #811, with intentional wording changes applied.
    before_split = Path(__file__).parent / "fixtures" / "producer_instructions.txt"

    assert PRODUCER.instructions.encode() == before_split.read_bytes()
