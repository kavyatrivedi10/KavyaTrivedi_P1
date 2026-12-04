from fastapi import FastAPI


app = FastAPI(title="Omnichannel Inventory Reservation & Allocation")


@app.get("/healthz", tags=["health"])
async def healthz() -> dict[str, str]:
    return {"status": "ok"}
