import unittest, json, socket
from unittest.mock import patch
from fastapi.testclient import TestClient
from project import app, SAMPLE, MAX_BYTES, MAX_ROWS

class AuditTests(unittest.TestCase):
    def setUp(self):
        self.block = patch.object(socket.socket, "connect", side_effect=AssertionError("network forbidden"))
        self.block.start()
        self.client = TestClient(app)
        self.client.__enter__()
    def tearDown(self):
        self.client.__exit__(None,None,None)
        self.block.stop()
    def send(self, data, fmt="json"):
        return self.client.post(f"/audit/{fmt}", files={"file":("fixture", data)})
    def rows(self, rows):
        return self.send(json.dumps(rows))
    def item(self, **kwargs):
        return {"sku":"AB1","quantity":2,"unit_price_cents":100,"currency":"USD",**kwargs}
    def test_sample(self):
        x=self.send(SAMPLE,"csv").json()
        self.assertEqual((x["valid_rows"],x["rejected_rows"],x["quality_score"]),(2,3,40))
        self.assertEqual(x["accepted_value_by_currency_cents"],{"PKR":1500,"USD":2500})
    def test_clean(self):
        x=self.rows([self.item()]).json()
        self.assertEqual(x["quality_score"],100)
        self.assertEqual(x["accepted_value_by_currency_cents"],{"USD":200})
    def test_json_strict_type(self):
        x=self.rows([self.item(quantity="2"),self.item(sku="C2",quantity=True)]).json()
        self.assertEqual(x["valid_rows"],0)
    def test_csv_explicit_parser(self):
        x=self.send(b"sku,quantity,unit_price_cents,currency\nAA,01,100,PKR\nBB,1e2,100,USD\n","csv").json()
        self.assertEqual((x["valid_rows"],x["rejected_rows"]),(1,1))
    def test_duplicate_rejects_all(self):
        x=self.rows([self.item(),self.item(quantity=3)]).json()
        self.assertEqual(x["valid_rows"],0)
        self.assertEqual(x["issue_counts"]["duplicate_sku"],2)
    def test_all_invalid_shape(self):
        x=self.rows([None,42,{}]).json()
        self.assertEqual((x["valid_rows"],x["rejected_rows"]),(0,3))
    def test_extra_field_does_not_echo(self):
        x=self.rows([self.item(**{"private-secret":"very-sensitive"})])
        self.assertNotIn("private-secret",x.text)
        self.assertNotIn("very-sensitive",x.text)
        self.assertEqual(x.json()["rejected_rows"],1)
    def test_currency_totals_separate(self):
        x=self.rows([self.item(),self.item(sku="AB2",currency="PKR",quantity=3)]).json()
        self.assertEqual(x["accepted_value_by_currency_cents"],{"PKR":300,"USD":200})
    def test_bad_json(self):
        for bad in (b"[]",b"{}",b"[NaN]",b"[{\"sku\":1,\"sku\":2}]",b"\xff",b"[["):
            self.assertEqual(self.send(bad).status_code,422)
    def test_duplicate_header(self):
        self.assertEqual(self.send(b"sku,quantity,quantity,currency\nAA,2,3,USD","csv").status_code,422)
    def test_size_limit(self):
        self.assertEqual(self.send(b"x"*(MAX_BYTES+1)).status_code,413)
    def test_row_limit(self):
        self.assertEqual(self.rows([{}]*(MAX_ROWS+1)).status_code,413)
    def test_schema_and_health(self):
        self.assertEqual(self.client.get("/health").json()["mode"],"local")
        self.assertEqual(self.client.get("/contract").json()["schema"]["additionalProperties"],False)
        self.assertIn("/audit/{source}",self.client.get("/openapi.json").json()["paths"])
    def test_invalid_format_and_missing_file(self):
        self.assertEqual(self.send(b"[]","xml").status_code,422)
        self.assertEqual(self.client.post("/audit/json").status_code,422)
    def test_no_remote_document_assets(self):
        self.assertEqual(self.client.get("/docs").status_code,404)

if __name__=="__main__":unittest.main()
