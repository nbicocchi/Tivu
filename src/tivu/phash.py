"""64-bit perceptual hashes from 32x32 grayscale frames."""

import math
import statistics
from operator import mul

FRAME_SIZE = 32
LOW_FREQ_SIZE = 8
HASH_BYTES = FRAME_SIZE * FRAME_SIZE
HASH_HEX_LENGTH = 16

_DCT_BASIS = tuple(
    tuple(
        math.cos(math.pi * (2 * position + 1) * frequency / (2 * FRAME_SIZE))
        for position in range(FRAME_SIZE)
    )
    for frequency in range(LOW_FREQ_SIZE)
)


def frame_hash(frame):
    if len(frame) != HASH_BYTES:
        raise ValueError("Expected a 32x32 grayscale frame")

    rows = [
        [
            sum(map(mul, frame[y * FRAME_SIZE:(y + 1) * FRAME_SIZE], basis))
            for basis in _DCT_BASIS
        ]
        for y in range(FRAME_SIZE)
    ]
    coefficients = []
    for u in range(LOW_FREQ_SIZE):
        column = [rows[y][u] for y in range(FRAME_SIZE)]
        for v in range(LOW_FREQ_SIZE):
            coefficients.append(sum(map(mul, column, _DCT_BASIS[v])))

    median = statistics.median(coefficients)
    bits = 0
    for coefficient in coefficients:
        bits = (bits << 1) | int(coefficient > median)
    return bits


def format_hash(bits):
    return f"{bits:0{HASH_HEX_LENGTH}x}"


def parse_hash(value):
    return int(value, HASH_HEX_LENGTH)
