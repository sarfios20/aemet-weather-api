"""The datasets we have, and their stations."""

from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class Dataset:
    provider: str
    name: str
    stations: Mapping[str, str]  # name of each station, by its identifier


AEMET_ANTARTIDA = Dataset(
    provider="aemet",
    name="antartida",
    # The names are the ones AEMET sends in `nombre`.
    stations={
        "89064": "JCI Estacion meteorologica",  # Juan Carlos I
        "89070": "GdC Estacion meteorologica",  # Gabriel de Castilla
    },
)
