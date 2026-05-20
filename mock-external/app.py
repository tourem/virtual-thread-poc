"""
Mock d'une API externe.
Asynchrone (FastAPI + uvicorn) pour pouvoir absorber des milliers de
requêtes concurrentes sans devenir le goulot d'étranglement du benchmark.

Simule une latence de 100 ms (typique d'un appel HTTP réseau).
"""
import asyncio
import os

from fastapi import FastAPI

app = FastAPI(title="mock-external-api")

LATENCY_MS = int(os.getenv("LATENCY_MS", "100"))


@app.get("/shipping/{order_id}")
async def shipping(order_id: int):
    # Simule la latence réseau d'une API externe
    await asyncio.sleep(LATENCY_MS / 1000.0)
    return {
        "orderId": order_id,
        "carrier": "DHL",
        "status": "in_transit",
        "estimatedDelivery": "2026-05-25",
    }


@app.get("/health")
async def health():
    return {"status": "ok"}
