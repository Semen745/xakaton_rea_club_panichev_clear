"""Run on a disposable empty PostgreSQL database named ilfa_test_*."""
import os
import tempfile
from pathlib import Path
from zipfile import ZipFile
from io import BytesIO

from fastapi.testclient import TestClient
from backend.app.main import app
from backend.tests.verify_parser import fixture


def verify():
    assert os.environ["PGDATABASE"].startswith("ilfa_test_")
    with tempfile.TemporaryDirectory() as temp:
        client = TestClient(app)
        path = Path(temp) / "visit.xlsx"
        fixture(path, name="ДЕМО А")
        first = path.read_bytes()
        fixture(path, name="ДЕМО Б", patient_id="qa-0002")
        second = path.read_bytes()
        files = [("files", ("a/visit.xlsx", first)), ("files", ("b/visit.xlsx", second))]
        endpoint = "/api/etl/upload-folder"
        for expected in (2, 0):
            response = client.post(endpoint, files=files)
            assert response.status_code == 200, response.status_code
            result = response.json()
            assert result["new_visits"] == expected and result["files_processed"] == 2
            if not expected:
                assert result["statuses"] == {"SKIPPED": 2}
        bad = client.post(endpoint, files=[("files", ("../visit.xlsx", first))])
        assert bad.status_code == 400
        partial = client.post(endpoint, files=[("files", ("broken.xlsx", b"broken")), files[0]])
        assert partial.json()["statuses"] == {"ERROR": 1, "SKIPPED": 1}
        single = client.post("/api/etl/upload", files={"file": ("visit.xlsx", first)})
        assert single.json()["statuses"] == {"SKIPPED": 1}
        buf = BytesIO()
        with ZipFile(buf, "w") as archive:
            archive.writestr("visit.xlsx", first)
        zipped = client.post("/api/etl/upload", files={"file": ("cards.zip", buf.getvalue())})
        assert zipped.json()["statuses"] == {"SKIPPED": 1}
        assert len(client.get("/api/etl/logs").json()["batches"]) == 5
    print("PASS folder, nested names, duplicate import, mixed errors, single file, ZIP and batch log")


if __name__ == "__main__":
    verify()
