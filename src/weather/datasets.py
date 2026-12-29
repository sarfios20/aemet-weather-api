"""The datasets we have, and their stations."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta


@dataclass(frozen=True)
class Dataset:
    provider: str
    name: str
    sample_interval: timedelta
    station_ids: Sequence[str]
    station_name_field: str  # where each row of the source has the station's name


AEMET_ANTARTIDA = Dataset(
    provider="aemet",
    name="antartida",
    sample_interval=timedelta(minutes=10),
    station_ids=(
        "89064",  # Juan Carlos I
        "89070",  # Gabriel de Castilla
    ),
    station_name_field="nombre",
)
