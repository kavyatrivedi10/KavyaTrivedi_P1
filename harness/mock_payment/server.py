from fastapi import FastAPI


app = FastAPI(title="Mock payment")


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}
