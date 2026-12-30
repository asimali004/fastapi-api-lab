"""ContractGate: a bounded local CSV/JSON inventory validation service."""
from __future__ import annotations
import csv, io, json, re
from collections import Counter
from typing import Annotated, Literal
from fastapi import FastAPI, File, HTTPException, UploadFile
from pydantic import BaseModel, ConfigDict, Field, ValidationError

MAX_BYTES = 128 * 1024
MAX_ROWS = 2000
FIELDS = ("sku", "quantity", "unit_price_cents", "currency")
class InventoryRow(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    sku: str = Field(pattern=r"^[A-Z0-9][A-Z0-9_-]{1,31}$")
    quantity: int = Field(gt=0, le=100000)
    unit_price_cents: int = Field(ge=0, le=10000000)
    currency: Literal["USD", "PKR", "EUR"]

class Issue(BaseModel):
    row: int
    field: str
    code: str

class AuditReport(BaseModel):
    input_rows: int
    valid_rows: int
    rejected_rows: int
    quality_score: float
    issues: list[Issue]
    issue_counts: dict[str, int]
    accepted_value_by_currency_cents: dict[str, int]

app = FastAPI(title="ContractGate", version="1.0.0", docs_url=None, redoc_url=None)
@app.get("/health")
def health():
    return {"status": "ok", "mode": "local"}

@app.get("/contract")
def contract():
    return {"schema": InventoryRow.model_json_schema(), "max_bytes": MAX_BYTES,
            "max_rows": MAX_ROWS, "score": "100 * accepted rows / input rows; empty input is rejected",
            "duplicate_policy": "All rows sharing a string SKU are rejected."}

def load_rows(raw: bytes, source: str) -> list:
    try:
        text = raw.decode("utf-8-sig")
        if source == "csv":
            reader = csv.DictReader(io.StringIO(text, newline=""), strict=True)
            headers = reader.fieldnames or []
            if len(headers) != len(set(headers)) or set(headers) != set(FIELDS):
                raise HTTPException(422, detail={"code": "invalid_csv_header"})
            rows = []
            for row in reader:
                # CSV is textual; only explicit ASCII decimal conversion is allowed.
                for k in ("quantity", "unit_price_cents"):
                    v = row.get(k)
                    if isinstance(v, str) and re.fullmatch(r"[0-9]{1,10}", v):
                        row[k] = int(v)
                rows.append(row)
                if len(rows) > MAX_ROWS:
                    raise HTTPException(413, detail={"code": "too_many_rows"})
        else:
            def no_duplicate_keys(pairs):
                obj = {}
                for k, v in pairs:
                    if k in obj:
                        raise ValueError("duplicate_key")
                    obj[k] = v
                return obj
            def no_nan(_):
                raise ValueError("nonfinite")
            rows = json.loads(text, object_pairs_hook=no_duplicate_keys, parse_constant=no_nan)
        if not isinstance(rows, list) or not rows:
            raise HTTPException(422, detail={"code": "nonempty_row_array_required"})
        if len(rows) > MAX_ROWS:
            raise HTTPException(413, detail={"code": "too_many_rows"})
        return rows
    except (UnicodeError, csv.Error, ValueError, RecursionError):
        raise HTTPException(422, detail={"code": "malformed_input"}) from None

def audit_rows(rows: list) -> AuditReport:
    counts = Counter(row.get("sku") for row in rows
                     if isinstance(row, dict) and isinstance(row.get("sku"), str))
    valid = 0
    issues = []
    amounts = Counter()
    for i, row in enumerate(rows, 1):
        rejected = False
        if isinstance(row, dict) and isinstance(row.get("sku"), str) and counts[row["sku"]] > 1:
            issues.append(Issue(row=i, field="sku", code="duplicate_sku"))
            rejected = True
        try:
            item = InventoryRow.model_validate(row)
        except ValidationError as exc:
            for error in exc.errors(include_input=False, include_context=False, include_url=False):
                first = error["loc"][0] if error["loc"] else "_row"
                field = first if first in FIELDS else "_row"
                issues.append(Issue(row=i, field=field, code=error["type"]))
            rejected = True
        if not rejected:
            valid += 1
            amounts[item.currency] += item.quantity * item.unit_price_cents
    return AuditReport(input_rows=len(rows), valid_rows=valid, rejected_rows=len(rows)-valid,
                       quality_score=round(100*valid/len(rows), 2), issues=issues,
                       issue_counts=dict(sorted(Counter(x.code for x in issues).items())),
                       accepted_value_by_currency_cents=dict(sorted(amounts.items())))

@app.post("/audit/{source}", response_model=AuditReport)
async def audit(source: Literal["csv", "json"], file: Annotated[UploadFile, File()]):
    # The limit bounds parser work, not total transport bytes; deploy with an ingress cap as well.
    try:
        raw = await file.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise HTTPException(413, detail={"code": "payload_too_large"})
        return audit_rows(load_rows(raw, source))
    finally:
        await file.close()

SAMPLE = b"sku,quantity,unit_price_cents,currency\nPART-A,2,1250,USD\nPART-B,3,500,PKR\nPART-C,0,800,USD\nPART-D,1,200,EUR\nPART-D,2,200,EUR\n"
def main():
    from fastapi.testclient import TestClient
    with TestClient(app) as client:
        report = client.post("/audit/csv", files={"file": ("example.csv", SAMPLE, "text/csv")})
        assert report.status_code == 200, report.text
        print(json.dumps(report.json(), indent=2))
if __name__ == "__main__":
    main()
