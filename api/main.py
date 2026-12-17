"""HTTP API for lenders' own systems.

    FRAUDLENS_API_KEY=... uvicorn api.main:app        then open http://127.0.0.1:8000/docs

Files are checked in memory and never stored. Without FRAUDLENS_API_KEY the API refuses every
request, so it can't be left open by accident.
"""

from __future__ import annotations

import hmac
import os
from functools import lru_cache
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from starlette.concurrency import run_in_threadpool

from doctrace import aa
from doctrace.casenote import case_note
from doctrace.export import to_record
from doctrace.pipeline import analyze
from doctrace.provenance.fingerprint import ProvenanceModel

ROOT = Path(__file__).resolve().parents[1]
MODELS = (ROOT / "bench/out/model.json", ROOT / "data/private/model.json")
MAX_BYTES = 25 * 1024 * 1024
app = FastAPI(title="FraudLensDoc", version="0.2", description="Suggested actions only. A "
              "reviewer decides; nothing is rejected automatically.")


@lru_cache(maxsize=1)
def model() -> ProvenanceModel | None:
    banks: dict = {}
    for path in MODELS:
        if path.exists():
            banks.update(ProvenanceModel.load(path).banks)
    return ProvenanceModel(banks) if banks else None


def key(x_api_key: Annotated[str, Header()] = "") -> None:
    want = os.environ.get("FRAUDLENS_API_KEY", "")
    if not want or not hmac.compare_digest(want.encode(), x_api_key.encode()):
        raise HTTPException(401, "Missing or wrong X-API-Key")


async def _read(f: UploadFile) -> bytes:
    data = await f.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "The file is larger than 25 MB")
    if not data:
        raise HTTPException(422, "The file is empty")
    return data


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/v1/check", dependencies=[Depends(key)])
async def check(file: Annotated[UploadFile, File()], password: Annotated[str, Form()] = "",
                aa_data: Annotated[UploadFile | None, File()] = None) -> dict:
    """Check one statement or payslip; add AA data to compare it with the bank's record."""
    rep = await run_in_threadpool(analyze, await _read(file), model(), [password] if password
                                  else [], None, file.filename or "upload")
    if aa_data is not None:
        try:
            rep = aa.verify(rep, aa.load(await _read(aa_data)))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    return {**to_record(rep), "bank_check": rep.bank_check or None, "case_note": case_note(rep)}
