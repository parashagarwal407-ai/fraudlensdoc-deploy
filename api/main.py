"""HTTP API for lenders' own systems.

    FRAUDLENS_API_KEY=... uvicorn api.main:app        then open http://127.0.0.1:8000/docs

Files are checked in memory and never stored. Without FRAUDLENS_API_KEY the API refuses every
check, so it can't be left open by accident. The key is checked before the upload is read.
"""

from __future__ import annotations

import hmac
import logging
import os
import traceback
from functools import lru_cache
from pathlib import Path
from typing import Annotated

import pymupdf
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.formparsers import MultiPartParser

from doctrace import aa
from doctrace.casenote import case_note
from doctrace.export import to_record
from doctrace.parse import ocr
from doctrace.pipeline import analyze
from doctrace.provenance.fingerprint import ProvenanceModel

log = logging.getLogger("fraudlens.api")
ROOT = Path(__file__).resolve().parents[1]
MODELS = (ROOT / "bench/out/model.json", ROOT / "data/private/model.json")
MAX_BYTES = 25 * 1024 * 1024
MAX_REQUEST = 2 * MAX_BYTES + 1024 * 1024  # the document, the bank data and a little wrapping
MAX_PAGES = 200
MAX_PIXELS = 120_000_000  # drawn for reading: 12 scanned A4 pages need about 26 million
# By default parts over 1 MB go to a temporary file. Statements must stay in memory.
MultiPartParser.spool_max_size = MAX_REQUEST

app = FastAPI(title="FraudLensDoc", version="0.2", description="Suggested actions only. A "
              "reviewer decides; nothing is rejected automatically.", max_body_size=MAX_REQUEST)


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


@app.middleware("http")
async def key_first(request: Request, call_next):
    """The framework reads the whole upload before it checks the key, so check it here too:
    a caller without the key must not be able to fill the memory or the disk."""
    if request.url.path.startswith("/v1/"):
        try:
            key(request.headers.get("x-api-key", ""))
        except HTTPException as exc:
            return JSONResponse({"detail": exc.detail}, exc.status_code)
    return await call_next(request)


async def _read(f: UploadFile) -> bytes:
    data = await f.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "The file is larger than 25 MB")
    if not data:
        raise HTTPException(422, "The file is empty")
    return data


def _unpacked(data: bytes, password: str) -> tuple[int, float]:
    """Pages, and the most pixels that reading the file would draw, without drawing any."""
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")  # also recognises pictures by content
    except Exception:  # noqa: BLE001 - the check itself reports files that can't be opened
        return 0, 0
    with doc:
        if doc.needs_pass and not doc.authenticate(password):
            return 0, 0
        pages = doc.page_count
        if pages > MAX_PAGES:
            return pages, 0
        sizes = [doc[i].rect for i in range(min(pages, ocr.MAX_PAGES))]
        drawn = sum(r.width * r.height for r in sizes) * (ocr.DPI / 72) ** 2
        inside = [w * h for i in range(pages if doc.is_pdf else 0)
                  for _, _, w, h, *_ in doc.get_page_images(i, full=True)]
        return pages, max([drawn, *inside])


def _refuse_huge(data: bytes, password: str) -> None:
    """A small file can unpack into gigabytes; refuse it before anything is drawn."""
    pages, pixels = _unpacked(data, password)
    if pages > MAX_PAGES:
        raise HTTPException(413, f"The file has too many pages: {pages}. The limit is "
                                 f"{MAX_PAGES}.")
    if pixels > MAX_PIXELS:
        raise HTTPException(413, "A page or picture in the file is too large to read safely.")


def _check(data: bytes, password: str, name: str, aa_data: bytes | None) -> dict:
    """Everything slow, kept off the event loop so that other callers don't wait."""
    try:
        bank = None if aa_data is None else aa.load(aa_data)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    try:
        _refuse_huge(data, password)
        rep = analyze(data, model(), [password] if password else [], None, name)
        if bank is not None:
            rep = aa.verify(rep, bank)
        return {**to_record(rep), "bank_check": rep.bank_check or None,
                "case_note": case_note(rep)}
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001 - the error's own text may quote the document
        at = next(f for f in reversed(traceback.extract_tb(exc.__traceback__))
                  if "site-packages" not in f.filename)
        log.error("a check failed: %s at %s:%s", type(exc).__name__, Path(at.filename).name,
                  at.lineno)
        raise HTTPException(500, "This file couldn't be checked. Review it by hand.") from None


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/v1/check", dependencies=[Depends(key)])
async def check(file: Annotated[UploadFile, File()], password: Annotated[str, Form()] = "",
                aa_data: Annotated[UploadFile | None, File()] = None) -> dict:
    """Check one statement or payslip; add AA data to compare it with the bank's record."""
    bank = None if aa_data is None else await _read(aa_data)
    return await run_in_threadpool(_check, await _read(file), password, file.filename or "upload",
                                   bank)
