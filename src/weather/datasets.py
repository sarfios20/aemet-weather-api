"""The datasets we have, and their stations."""

from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class Dataset:
    provider: str
    name: str
    station_ids: Sequence[str]


AEMET_ANTARTIDA = Dataset(
    provider="aemet",
    name="antartida",
    station_ids=(
        "89064",  # Juan Carlos I
        "89070",  # Gabriel de Castilla
    ),
)
