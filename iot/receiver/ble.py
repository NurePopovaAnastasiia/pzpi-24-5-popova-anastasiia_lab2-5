"""Два віртуальні HCI-контролери. Отримувач читає тільки GATT-сповіщення."""

import asyncio
import sys
from contextlib import suppress

from bumble import att, gatt
from bumble.controller import Controller
from bumble.core import AdvertisingData, UUID
from bumble.device import Device, Peer
from bumble.hci import Address
from bumble.link import LocalLink

from receiver.protocol import CONTROL, RESULT, SERVICE


class Model:
    def __init__(self, settings):
        self.settings = str(settings)
        self.replies = asyncio.Queue()
        self.packets = asyncio.Queue()
        self.lock = asyncio.Lock()

    async def __aenter__(self):
        self.process = await asyncio.create_subprocess_exec(
            "iot-model", "--bridge", self.settings,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        self.reader = asyncio.create_task(self.read_stdout())
        self.diagnostics = asyncio.create_task(self.forward_stderr())
        return self

    async def forward_stderr(self):
        # The host writes UTF-8 even when Windows uses a legacy console code page.
        while line := await self.process.stderr.readline():
            print(line.decode("utf-8"), end="", file=sys.stderr, flush=True)

    async def read_stdout(self):
        while line := await self.process.stdout.readline():
            kind, value = line.decode("ascii").strip().split()
            if kind == "P":
                self.packets.put_nowait(bytes.fromhex(value))
            else:
                self.replies.put_nowait((kind, value))
        self.replies.put_nowait(("E", "0"))

    async def request(self, message):
        async with self.lock:
            self.process.stdin.write(message.encode("ascii") + b"\n")
            await self.process.stdin.drain()
            kind, value = await asyncio.wait_for(self.replies.get(), 5)
            if kind == "E":
                raise RuntimeError("Модель C++ завершилася")
            return kind, value

    async def command(self, command):
        return await self.request(command.hex()) == ("A", "1")

    async def status(self):
        kind, value = await self.request("status")
        if kind != "S":
            raise RuntimeError("Несумісна відповідь моделі C++")
        return bytes.fromhex(value)

    async def __aexit__(self, *_):
        self.process.stdin.close()
        try:
            await asyncio.wait_for(self.process.wait(), 5)
        except asyncio.TimeoutError:
            self.process.kill()
            await self.process.wait()
        await asyncio.gather(self.reader, self.diagnostics)


class VirtualBle:
    def __init__(self, model):
        self.model = model
        self.received = asyncio.Queue()
        self.connection = None

    async def __aenter__(self):
        link = LocalLink()
        peripheral_controller = Controller("ESP32 peripheral HCI", link=link)
        central_controller = Controller("Receiver central HCI", link=link)
        self.peripheral = Device.with_hci("ESP32 model", Address("F0:F1:F2:F3:F4:01"),
                                          peripheral_controller, peripheral_controller)
        self.central = Device.with_hci("Diary receiver", Address("F0:F1:F2:F3:F4:02"),
                                       central_controller, central_controller)
        self.result = gatt.Characteristic(RESULT, gatt.Characteristic.Properties.NOTIFY, 0)
        control = gatt.Characteristic(
            CONTROL, gatt.Characteristic.Properties.READ | gatt.Characteristic.Properties.WRITE,
            gatt.Characteristic.READABLE | gatt.Characteristic.WRITEABLE,
            gatt.CharacteristicValue(read=self.read_control, write=self.write_control),
        )
        self.peripheral.add_service(gatt.Service(SERVICE, [control, self.result]))
        self.peripheral.advertising_data = bytes(AdvertisingData([
            (AdvertisingData.COMPLETE_LIST_OF_128_BIT_SERVICE_CLASS_UUIDS, UUID(SERVICE).to_bytes()),
        ]))
        await self.peripheral.power_on()
        await self.central.power_on()
        await self.peripheral.start_advertising(auto_restart=True)
        self.publisher = asyncio.create_task(self.publish())
        return self

    async def read_control(self, _):
        return await self.model.status()

    async def write_control(self, _, value):
        if not await self.model.command(value):
            raise att.ATT_Error(att.ErrorCode.VALUE_NOT_ALLOWED)

    async def publish(self):
        while True:
            data = await self.model.packets.get()
            await self.peripheral.notify_subscribers(self.result, data)

    async def connect(self, subscribe=True):
        self.connection = await self.central.connect(self.peripheral.random_address)
        peer = Peer(self.connection)
        service, = await peer.discover_services([UUID(SERVICE)])
        characteristics = await peer.discover_characteristics(service=service)
        self.control = next(item for item in characteristics if item.uuid == UUID(CONTROL))
        self.notification = next(item for item in characteristics if item.uuid == UUID(RESULT))
        if subscribe:
            await self.notification.subscribe(self.received.put_nowait)

    async def command(self, *command):
        await self.control.write_value(bytes(command), with_response=True)

    async def status(self):
        return bytes(await self.control.read_value())

    async def disconnect(self):
        if self.connection is not None:
            await self.connection.disconnect()
            self.connection = None

    async def packet(self, timeout=3):
        return await asyncio.wait_for(self.received.get(), timeout)

    async def __aexit__(self, *_):
        await self.disconnect()
        self.publisher.cancel()
        with suppress(asyncio.CancelledError):
            await self.publisher
