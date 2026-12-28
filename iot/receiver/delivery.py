"""Приймання GATT і окрема доставка кожної метрики зі сталим ID та часом."""

import sqlite3
from datetime import UTC, datetime

import httpx

from receiver.protocol import METRICS, decode


class Delivery:
    def __init__(self, client, credentials, outbox):
        self.client = client
        self.credentials = credentials
        self.token = None
        self.db = sqlite3.connect(outbox)
        self.db.execute("""
            CREATE TABLE IF NOT EXISTS frames (
                account TEXT, session_id TEXT, packet BLOB, observed_at TEXT,
                pulse INTEGER, surface_temp INTEGER,
                PRIMARY KEY (account, session_id)
            )
        """)

    def close(self):
        self.db.close()

    def accept(self, packet):
        frame = decode(packet)
        key = (self.credentials["email"], frame.session_id)
        existing = self.db.execute(
            "SELECT packet, observed_at FROM frames WHERE account=? AND session_id=?", key
        ).fetchone()
        if existing:
            if existing[0] != packet:
                raise ValueError("Конфлікт даних з однаковим ID")
            return frame.session_id, existing[1]

        observed_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        with self.db:
            self.db.execute("INSERT INTO frames VALUES (?, ?, ?, ?, 0, 0)", (*key, packet, observed_at))
        return frame.session_id, observed_at

    async def login(self):
        self.token = None
        response = await self.client.post("/auth/login", json=self.credentials)
        if response.status_code != 200:
            return response.status_code
        self.token = response.json()["access_token"]
        return 200

    async def request(self, method, path, **options):
        for _ in range(2):
            if not self.token:
                status = await self.login()
                if status != 200:
                    return httpx.Response(status)
            response = await self.client.request(
                method, path, headers={"Authorization": "Bearer " + self.token}, **options
            )
            if response.status_code != 401:
                return response
            self.token = None
        return response

    async def flush(self, limit=None):
        account = self.credentials["email"]
        rows = self.db.execute(
            "SELECT session_id, packet, observed_at, pulse, surface_temp FROM frames "
            "WHERE account=? AND (pulse=0 OR surface_temp=0) ORDER BY observed_at, session_id",
            (account,),
        ).fetchall()
        results = []
        for session_id, packet, observed_at, pulse, temperature in rows:
            frame = decode(packet)
            for metric, state, (value, quality) in zip(METRICS, (pulse, temperature), frame.metrics, strict=True):
                if state:
                    continue
                if limit is not None and len(results) >= limit:
                    return results
                body = dict(session_id=session_id, observed_at=observed_at, source="esp32_sim",
                            metric=metric, value=value, quality=quality)
                try:
                    response = await self.request("POST", "/measurements", json=body)
                except httpx.RequestError:
                    results.append((metric, None))
                    return results
                status = response.status_code
                results.append((metric, status))
                if status in (201, 409, 422):
                    with self.db:
                        # Назва стовпця походить тільки з METRICS.
                        self.db.execute(
                            f"UPDATE frames SET {metric}=? WHERE account=? AND session_id=?",
                            (2 if status == 422 else 1, account, session_id),
                        )
                else:
                    return results
        return results
