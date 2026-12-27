"""The datasets we have, and their stations."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta


@dataclass(frozen=True)
class Dataset:
    provider: str
    name: str
    sample_interval: timedelta
    stations: Mapping[str, str]  # name of each station, by its identifier


AEMET_ANTARTIDA = Dataset(
    provider="aemet",
    name="antartida",
    sample_interval=timedelta(minutes=10),
    # The names are the ones AEMET sends in `nombre`.
    stations={
        "89064": "JCI Estacion meteorologica",  # Juan Carlos I
        "89070": "GdC Estacion meteorologica",  # Gabriel de Castilla
    },
)
