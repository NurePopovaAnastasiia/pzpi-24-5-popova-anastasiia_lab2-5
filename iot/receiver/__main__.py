"""Керування моделлю через віртуальний BLE і доставка вимірювань до API."""

import argparse
import asyncio
from contextlib import suppress
from getpass import getpass
from pathlib import Path
import ssl
from urllib.parse import urlsplit

from bumble import att
import httpx

from receiver.ble import Model, VirtualBle
from receiver.delivery import Delivery


COMMANDS = {
    "seans": (1, 0), "povtor": (2, 0), "param": (3, 2), "mode": (4, 1),
    "error": (5, 2), "start": (6, 0), "stop": (7, 0), "save": (8, 0), "reset": (9, 0),
}


async def forward(ble, delivery):
    failure = None
    while True:
        try:
            packet = await ble.packet(timeout=2)
        except TimeoutError:
            pass  # Доставити залишок черги, навіть якщо нових вимірювань немає.
        else:
            try:
                session, _ = delivery.accept(packet)
            except ValueError as exc:
                print(f"Пакет GATT відхилено ({exc}).", flush=True)
            else:
                print(f"GATT {len(packet)} байтів, сеанс {session}", flush=True)

        for metric, status in await delivery.flush():
            if status in (201, 409, 422):
                failure = None
                print(f"{metric} → HTTPS {status}", flush=True)
            elif failure != (metric, status):
                failure = (metric, status)
                detail = f"HTTP {status}" if status is not None else "мережа недоступна"
                print(f"{metric}: {detail}. Запис збережено в черзі.", flush=True)


async def console(ble):
    print("BLE: сервіс знайдено, підписку встановлено.", flush=True)
    print("seans | povtor | param N секунди | mode 0–8 | error канал режим | pokaz")
    print("start | stop | save | reset | disconnect | connect | exit", flush=True)
    while True:
        try:
            words = (await asyncio.to_thread(input, "BLE> ")).split()
        except EOFError:
            return
        if not words:
            continue
        name, *values = words
        if name == "exit" and not values:
            return
        if name == "disconnect" and not values:
            await ble.disconnect()
            print("BLE відключено.", flush=True)
            continue
        if name == "connect" and not values:
            if ble.connection is None:
                await ble.connect()
            print("BLE підключено, підписку встановлено.", flush=True)
            continue
        if ble.connection is None:
            print("Спочатку підключіться командою connect.", flush=True)
            continue
        if name == "pokaz" and not values:
            _, window, period, fixture, channel, fault, running = await ble.status()
            print(f"N={window}, період={period} с, серія={fixture}, "
                  f"канал={channel}, помилка={fault}, автоматично={'так' if running else 'ні'}", flush=True)
            continue
        try:
            code, count = COMMANDS[name]
            if len(values) != count:
                raise ValueError
            await ble.command(*bytes([code, *map(int, values)]))
        except (KeyError, ValueError, att.ATT_Error):
            print("Відхилено команду або її параметри.", flush=True)


async def run(url, ca, state, credentials):
    context = ssl.create_default_context(cafile=ca)
    async with httpx.AsyncClient(base_url=url, verify=context, trust_env=False, timeout=8) as client:
        delivery = Delivery(client, credentials, state / "outbox.sqlite3")
        try:
            status = await delivery.login()
            if status != 200:
                raise SystemExit(f"Вхід до API відхилено (HTTP {status}).")
            async with Model(state / "iot-settings.cfg") as model, VirtualBle(model) as ble:
                await ble.connect()
                worker = asyncio.create_task(forward(ble, delivery))
                try:
                    await console(ble)
                finally:
                    worker.cancel()
                    with suppress(asyncio.CancelledError):
                        await worker
        finally:
            delivery.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    parser.add_argument("--ca", type=Path, required=True)
    parser.add_argument("--state", type=Path, required=True)
    args = parser.parse_args()
    url = urlsplit(args.url)
    if url.scheme != "https" or not url.hostname or url.username or url.password:
        parser.error("--url має бути адресою HTTPS без облікових даних")
    credentials = {"email": input("Електронна пошта: ").strip().lower(), "password": getpass("Пароль: ")}
    try:
        asyncio.run(run(args.url, args.ca, args.state, credentials))
    except httpx.RequestError as exc:
        raise SystemExit("Не вдалося підключитися до API через HTTPS.") from exc
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
