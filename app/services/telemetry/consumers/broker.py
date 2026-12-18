"""Consumer 2: RBAC-aware WebSocket TelemetryBroker for live telemetry, alerts & SOS."""

import asyncio
from dataclasses import dataclass
from typing import Any

from fastapi import WebSocket

from app.core.logging import get_logger
from app.core.security import TokenPayload, UserRole

logger = get_logger(__name__)


@dataclass(slots=True)
class _WsClient:
    websocket: WebSocket
    user: TokenPayload


class TelemetryBroker:
    """Manages authenticated WebSocket subscribers with strict DOCTOR/PATIENT RBAC filtering."""

    def __init__(self) -> None:
        self._clients: dict[int, _WsClient] = {}
        self._lock = asyncio.Lock()

    async def connect(self, websocket: WebSocket, user: TokenPayload) -> None:
        """Accept and register an authenticated WebSocket connection."""
        await websocket.accept()
        async with self._lock:
            self._clients[id(websocket)] = _WsClient(websocket=websocket, user=user)
        logger.info("ws_client_connected", user_id=user.user_id, role=user.role.value)

    async def disconnect(self, websocket: WebSocket) -> None:
        """Remove a closed WebSocket connection."""
        async with self._lock:
            removed = self._clients.pop(id(websocket), None)
        if removed is not None:
            logger.info("ws_client_disconnected", user_id=removed.user.user_id)

    @property
    def active_connections(self) -> int:
        return len(self._clients)

    def _is_authorized(self, user: TokenPayload, patient_id: int) -> bool:
        if user.role == UserRole.DOCTOR:
            return True
        return user.linked_patient_id == patient_id

    async def broadcast_event(
        self,
        *,
        event_type: str,
        patient_id: int,
        wound_id: int,
        payload: dict[str, Any],
    ) -> int:
        """Broadcast a JSON event only to RBAC-authorized subscribers."""
        message = {
            "event": event_type,
            "patient_id": patient_id,
            "wound_id": wound_id,
            "data": payload,
        }
        async with self._lock:
            targets = [
                client
                for client in self._clients.values()
                if self._is_authorized(client.user, patient_id)
            ]

        delivered = 0
        stale: list[WebSocket] = []
        for client in targets:
            try:
                await client.websocket.send_json(message)
                delivered += 1
            except Exception:
                stale.append(client.websocket)

        for ws in stale:
            await self.disconnect(ws)
        return delivered
