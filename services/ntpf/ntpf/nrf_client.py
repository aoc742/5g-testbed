"""3GPP TS 29.510 Nnrf_NFManagement client for registering NTPF with Open5GS NRF."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any

import httpx

from .config import NtpfConfig

logger = logging.getLogger("ntpf.nrf")


class NrfRegistrationClient:
    """Manages NTPF NFProfile registration, periodic heartbeats, and deregistration with NRF."""

    def __init__(self, cfg: NtpfConfig) -> None:
        self.cfg = cfg
        self.registered: bool = False
        self.last_attempt: datetime | None = None
        self.last_success: datetime | None = None
        self.last_error: str | None = None
        self.heartbeat_count: int = 0
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()

    def build_nf_profile(self) -> dict[str, Any]:
        """Construct a 3GPP TS 29.510 NFProfile for NTPF."""
        return {
            "nfInstanceId": self.cfg.nf.instance_id,
            "nfType": self.cfg.nrf.nf_type_override,
            "nfStatus": "REGISTERED",
            "heartBeatTimer": self.cfg.nrf.heartbeat_interval_s,
            "plmnList": [{"mcc": self.cfg.nf.mcc, "mnc": self.cfg.nf.mnc}],
            "fqdn": f"{self.cfg.nf.name}.5gc.mnc{self.cfg.nf.mnc}.mcc{self.cfg.nf.mcc}.3gppnetwork.org",
            "ipv4Addresses": [self.cfg.nf.advertised_ip],
            "nfServices": [
                {
                    "serviceInstanceId": f"{self.cfg.nf.instance_id}-registry",
                    "serviceName": "nntpf-registry",
                    "versions": [{"apiVersionInUri": "v1", "apiFullVersion": "1.0.0"}],
                    "scheme": "http",
                    "nfServiceStatus": "REGISTERED",
                    "ipEndPoints": [
                        {
                            "ipv4Address": self.cfg.nf.advertised_ip,
                            "transport": "TCP",
                            "port": self.cfg.nf.bind_port,
                        }
                    ],
                },
                {
                    "serviceInstanceId": f"{self.cfg.nf.instance_id}-position",
                    "serviceName": "nntpf-position",
                    "versions": [{"apiVersionInUri": "v1", "apiFullVersion": "1.0.0"}],
                    "scheme": "http",
                    "nfServiceStatus": "REGISTERED",
                    "ipEndPoints": [
                        {
                            "ipv4Address": self.cfg.nf.advertised_ip,
                            "transport": "TCP",
                            "port": self.cfg.nf.bind_port,
                        }
                    ],
                },
                {
                    "serviceInstanceId": f"{self.cfg.nf.instance_id}-topology",
                    "serviceName": "nntpf-topology",
                    "versions": [{"apiVersionInUri": "v1", "apiFullVersion": "1.0.0"}],
                    "scheme": "http",
                    "nfServiceStatus": "REGISTERED",
                    "ipEndPoints": [
                        {
                            "ipv4Address": self.cfg.nf.advertised_ip,
                            "transport": "TCP",
                            "port": self.cfg.nf.bind_port,
                        }
                    ],
                },
                {
                    "serviceInstanceId": f"{self.cfg.nf.instance_id}-events",
                    "serviceName": "nntpf-events",
                    "versions": [{"apiVersionInUri": "v1", "apiFullVersion": "1.0.0"}],
                    "scheme": "http",
                    "nfServiceStatus": "REGISTERED",
                    "ipEndPoints": [
                        {
                            "ipv4Address": self.cfg.nf.advertised_ip,
                            "transport": "TCP",
                            "port": self.cfg.nf.bind_port,
                        }
                    ],
                },
            ],
            "customInfo": {
                "ntpfSpec": "TS-NTPF-v1",
                "capabilities": [
                    "MOBILE_RAN_POSITIONING",
                    "MULTI_HOP_IAB_TOPOLOGY",
                    "MIAB_INTER_DONOR_TRACKING",
                    "LMF_LOCATION_FUSION",
                    "GEOFENCING",
                ],
            },
        }

    def status(self) -> dict[str, Any]:
        return {
            "enabled": self.cfg.nrf.enabled,
            "nrf_uri": self.cfg.nrf.uri,
            "nf_instance_id": self.cfg.nf.instance_id,
            "registered": self.registered,
            "mode": "NRF_REGISTERED" if self.registered else "STANDALONE",
            "heartbeat_count": self.heartbeat_count,
            "last_attempt": self.last_attempt.isoformat() if self.last_attempt else None,
            "last_success": self.last_success.isoformat() if self.last_success else None,
            "last_error": self.last_error,
        }

    async def register_once(self) -> bool:
        if not self.cfg.nrf.enabled:
            return False
        self.last_attempt = datetime.now(timezone.utc)
        url = f"{self.cfg.nrf.uri.rstrip('/')}/nnrf-nfm/v1/nf-instances/{self.cfg.nf.instance_id}"
        profile = self.build_nf_profile()
        try:
            async with httpx.AsyncClient(http2=True, timeout=2.5) as client:
                resp = await client.put(url, json=profile)
                if resp.status_code in (200, 201, 204):
                    self.registered = True
                    self.last_success = datetime.now(timezone.utc)
                    self.last_error = None
                    logger.info("Registered NTPF with NRF at %s", url)
                    return True
                # Some stock NRF builds restrict nfType enum to TS 29.510 Rel-17 values;
                # fall back to CUSTOM or NWDAF-tagged NFProfile if 400 Bad Request is returned.
                if resp.status_code == 400 and profile["nfType"] != "LMF":
                    profile["nfType"] = "LMF"
                    resp2 = await client.put(url, json=profile)
                    if resp2.status_code in (200, 201, 204):
                        self.registered = True
                        self.last_success = datetime.now(timezone.utc)
                        self.last_error = None
                        logger.info("Registered NTPF (LMF-compat profile) with NRF at %s", url)
                        return True
                self.registered = False
                self.last_error = f"HTTP {resp.status_code}: {resp.text[:160]}"
        except Exception as exc:  # noqa: BLE001
            self.registered = False
            self.last_error = str(exc)
        return False

    async def send_heartbeat(self) -> bool:
        if not self.registered:
            return await self.register_once()
        self.last_attempt = datetime.now(timezone.utc)
        url = f"{self.cfg.nrf.uri.rstrip('/')}/nnrf-nfm/v1/nf-instances/{self.cfg.nf.instance_id}"
        patch = [{"op": "replace", "path": "/nfStatus", "value": "REGISTERED"}]
        try:
            async with httpx.AsyncClient(http2=True, timeout=2.5) as client:
                resp = await client.patch(
                    url,
                    json=patch,
                    headers={"Content-Type": "application/json-patch+json"},
                )
                if resp.status_code in (200, 204):
                    self.heartbeat_count += 1
                    self.last_success = datetime.now(timezone.utc)
                    self.last_error = None
                    return True
                self.registered = False
                self.last_error = f"Heartbeat HTTP {resp.status_code}"
        except Exception as exc:  # noqa: BLE001
            self.registered = False
            self.last_error = str(exc)
        return False

    async def deregister(self) -> None:
        if not self.registered:
            return
        url = f"{self.cfg.nrf.uri.rstrip('/')}/nnrf-nfm/v1/nf-instances/{self.cfg.nf.instance_id}"
        try:
            async with httpx.AsyncClient(http2=True, timeout=2.0) as client:
                await client.delete(url)
        except Exception:  # noqa: BLE001
            pass
        finally:
            self.registered = False

    async def _loop(self) -> None:
        await self.register_once()
        interval = max(5, self.cfg.nrf.heartbeat_interval_s)
        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
                break
            except asyncio.TimeoutError:
                await self.send_heartbeat()

    def start(self) -> None:
        if self.cfg.nrf.enabled and self._task is None:
            self._stop_event.clear()
            self._task = asyncio.create_task(self._loop(), name="ntpf-nrf-heartbeat")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        await self.deregister()
