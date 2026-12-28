import asyncio
from contextlib import redirect_stderr
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
import unittest

import httpx
from bumble.att import ATT_Error

from receiver.ble import Model, VirtualBle
from receiver.delivery import Delivery
from receiver.protocol import WIRE, decode


def wire(pulse=72, temperature=325, flags=0):
    return WIRE.pack(1, bytes(range(14)), flags, pulse, temperature)


class ProtocolTests(unittest.TestCase):
    def test_decoding(self):
        self.assertEqual(decode(wire()).metrics, ((72, "ok"), (32.5, "ok")))
        self.assertEqual(decode(wire(0, -100, 1)).metrics, ((None, "contact_error"), (-10.0, "ok")))
        self.assertEqual(decode(wire(72, 0, 32)).metrics[1], (None, "missing"))
        for bad in (wire()[:-1], wire() + b"\x00", b"\x02" + wire()[1:], wire(flags=4),
                    wire(301), wire(0), wire(flags=1), wire(72, 601)):
            with self.subTest(size=len(bad)), self.assertRaises(ValueError):
                decode(bad)


class DeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_partial_transport_and_persisted_time(self):
        attempts, bodies = [], []

        def respond(request):
            if request.url.path == "/auth/login":
                return httpx.Response(200, json={"access_token": "test-token"})
            payload = json.loads(request.content)
            bodies.append(payload)
            attempts.append(payload["metric"])
            if attempts == ["pulse", "surface_temp"]:
                raise httpx.ConnectError("mock offline", request=request)
            return httpx.Response(201)

        async with httpx.AsyncClient(base_url="https://localhost", transport=httpx.MockTransport(respond)) as client:
            credentials = dict(email="test@example.org", password="fixture")
            with TemporaryDirectory() as root:
                archive = Path(root) / "outbox.sqlite3"
                first = Delivery(client, credentials, archive)
                self.assertEqual(await first.flush(), [])
                with self.assertRaises(ValueError):
                    first.accept(wire()[:10])
                self.assertEqual(attempts, [])
                key = first.accept(wire())
                self.assertEqual(await first.flush(), [("pulse", 201), ("surface_temp", None)])
                first.close()
                second = Delivery(client, credentials, archive)
                try:
                    self.assertEqual(second.accept(wire()), key)
                    with self.assertRaises(ValueError):
                        second.accept(wire(pulse=73))
                    self.assertEqual(await second.flush(), [("surface_temp", 201)])
                    self.assertEqual(await second.flush(), [])
                finally:
                    second.close()
        self.assertEqual(attempts, ["pulse", "surface_temp", "surface_temp"])
        for body in bodies:
            self.assertEqual((body["session_id"], body["observed_at"]), key)
            self.assertEqual(set(body), {"session_id", "observed_at", "source", "metric", "value", "quality"})

    async def test_token_refresh_and_terminal_codes(self):
        codes = iter((401, 409, 422))
        requests = []

        def respond(request):
            if request.url.path == "/auth/login":
                requests.append("login")
                return httpx.Response(200, json={"access_token": "test-token"})
            requests.append(json.loads(request.content)["metric"])
            return httpx.Response(next(codes))

        async with httpx.AsyncClient(base_url="https://localhost", transport=httpx.MockTransport(respond)) as client:
            delivery = Delivery(client, dict(email="test@example.org", password="fixture"), ":memory:")
            try:
                delivery.accept(wire())
                self.assertEqual(await delivery.flush(), [("pulse", 409), ("surface_temp", 422)])
                self.assertEqual(await delivery.flush(), [])
            finally:
                delivery.close()
        self.assertEqual(requests, ["login", "pulse", "login", "pulse", "surface_temp"])


class BleTests(unittest.IsolatedAsyncioTestCase):
    async def test_model_forwards_utf8_diagnostics(self):
        diagnostics = StringIO()
        with TemporaryDirectory() as root, redirect_stderr(diagnostics):
            async with Model(Path(root) / "settings.cfg") as model:
                self.assertTrue(await model.command(bytes([1])))
                decode(await asyncio.wait_for(model.packets.get(), 3))
        self.assertIn("Сеанс", diagnostics.getvalue())
        self.assertIn("Температура поверхні", diagnostics.getvalue())

    async def test_settings_timing_and_reconnect(self):
        with TemporaryDirectory() as root:
            settings = Path(root) / "settings.cfg"
            async with Model(settings) as model, VirtualBle(model) as ble:
                await ble.connect(subscribe=False)
                await ble.command(1)
                with self.assertRaises(asyncio.TimeoutError):
                    await ble.packet(0.15)
                await ble.disconnect()
                await ble.connect()
                self.assertEqual(await ble.control.read_value(), bytes((1, 5, 5, 0, 0, 0, 0)))
                await ble.command(4, 1)
                await ble.command(3, 3, 1)
                await ble.command(1)
                first = decode(await ble.packet())
                self.assertEqual(first.metrics, ((74, "ok"), (32.1, "ok")))
                for command in ((3, 4, 1), (3, 3, 0)):
                    with self.assertRaises(ATT_Error):
                        await ble.command(*command)
                self.assertEqual((await ble.control.read_value())[1:3], bytes((3, 1)))
                await ble.command(3, 5, 2)
                await ble.command(8)
                await ble.command(2)
                second = decode(await ble.packet())
                self.assertNotEqual(second.session_id, first.session_id)
                self.assertEqual(second.metrics, ((73, "ok"), (32.2, "ok")))

                await ble.command(6)
                started = monotonic()
                await ble.packet(3)
                slow = monotonic() - started
                await ble.command(3, 5, 1)
                started = monotonic()
                await ble.packet(2)
                fast = monotonic() - started
                self.assertTrue(1.8 <= slow < 2.8 and 0.8 <= fast < 1.8, (slow, fast))
                await ble.command(7)
                with self.assertRaises(asyncio.TimeoutError):
                    await ble.packet(1.15)
                print(f"Автоматичний сеанс: {slow:.2f} с → {fast:.2f} с; після стопу сповіщень немає.")

            async with Model(settings) as model, VirtualBle(model) as ble:
                await ble.connect()
                self.assertEqual((await ble.control.read_value())[1:3], bytes((5, 2)))
                await ble.command(1)
                self.assertNotIn(decode(await ble.packet()).session_id, {first.session_id, second.session_id})
                await ble.command(9)
                self.assertEqual((await ble.control.read_value())[1:3], bytes((5, 5)))
            self.assertEqual(settings.read_text(encoding="ascii").strip(), "5 5")
            settings.write_text("4 0 інші дані", encoding="utf-8")
            async with Model(settings) as model:
                self.assertEqual((await model.status())[1:3], bytes((5, 5)))
