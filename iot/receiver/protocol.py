"""Декодування одного повного GATT-повідомлення з результатом сеансу."""

from dataclasses import dataclass
from struct import Struct

SERVICE = "6ef09201-2851-4dac-9237-187a6e82dfea"
CONTROL = "6ef09202-2851-4dac-9237-187a6e82dfea"
RESULT = "6ef09203-2851-4dac-9237-187a6e82dfea"
WIRE = Struct("<B14sBHh")
QUALITY = ("ok", "contact_error", "missing", "signal_error")
METRICS = ("pulse", "surface_temp")


@dataclass(frozen=True)
class Frame:
    session_id: str
    metrics: tuple


def decode(packet):
    if len(packet) != WIRE.size:
        raise ValueError("Неповний пакет GATT")
    version, identifier, flags, pulse, temperature = WIRE.unpack(packet)
    if version != 1:
        raise ValueError("Невідома версія пакета GATT")

    values = []
    for raw, quality, minimum, maximum, scale in (
        (pulse, flags & 15, 1, 300, 1),
        (temperature, flags >> 4, -100, 600, 10),
    ):
        if quality >= len(QUALITY):
            raise ValueError("Невідома якість у пакеті GATT")
        if (quality == 0 and not minimum <= raw <= maximum) or (quality != 0 and raw != 0):
            raise ValueError("Некоректне значення у пакеті GATT")
        value = (raw if scale == 1 else raw / scale) if quality == 0 else None
        values.append((value, QUALITY[quality]))
    return Frame("sim-" + identifier.hex(), tuple(values))
