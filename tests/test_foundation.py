import tempfile
import unittest
from pathlib import Path
from fastapi.testclient import TestClient
from backend.api import create_app
from backend.config import Policy, load_config
from backend.storage import Store


class Foundation(unittest.TestCase):
    def test_health_and_auth(self):
        with TestClient(create_app(path=":memory:",token="test")) as c:
            self.assertEqual(c.get("/api/health").json()["database"],"online")
            self.assertEqual(c.get("/api/nodes").status_code,401)
            self.assertGreaterEqual(len(c.get("/api/nodes",headers={"Authorization":"Bearer test"}).json()),3)

    def test_persistence_and_rollback(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"test.sqlite"
            a=Store(path,load_config())
            with self.assertRaises(ValueError), a.tx():
                a.execute("UPDATE nodes SET mode='MANUAL'")
                raise ValueError("rollback")
            self.assertEqual(a.one("SELECT mode FROM nodes LIMIT 1")["mode"],"AUTO")
            a.execute("UPDATE nodes SET mode='MANUAL' WHERE id='sim-01'")
            a.close()
            b=Store(path,load_config())
            self.assertEqual(b.one("SELECT mode FROM nodes WHERE id='sim-01'")["mode"],"MANUAL")
            b.close()

    def test_bad_settings(self):
        with self.assertRaises(ValueError):
            Policy.model_validate(load_config().policy.model_dump()|{"pwm_min":98})
