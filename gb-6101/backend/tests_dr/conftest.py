import os
import pathlib
import sys
import tempfile

# 让隔离模式（python -I）也能找到后端源码包。
_BACKEND_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_BACKEND_ROOT))

# 必须在导入应用（进而创建全局 engine）之前配置好环境。
_DB_DIR = pathlib.Path(tempfile.mkdtemp(prefix="dr-api-"))
_DB_PATH = _DB_DIR / "api_test.db"
os.environ.setdefault("DATABASE_URL", f"sqlite:///{_DB_PATH}")
os.environ.setdefault("JWT_SECRET", "test-secret-for-dr-only")
os.environ.setdefault("DEMO_PASSWORD", "Demo-DbWorkbench-2026")
os.environ.setdefault("SEED_DEMO", "false")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from src.config.resources import engine  # noqa: E402
from src.constants.roles import Role  # noqa: E402
from src.main import app  # noqa: E402
from src.models.users import users  # noqa: E402
from src.utils.passwords import hash_password  # noqa: E402

PASSWORD = "Demo-DbWorkbench-2026"


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as test_client:
        # lifespan 已建表；这里手动写入三个演示账号（SEED_DEMO 已关闭）。
        with engine.begin() as conn:
            for role in Role:
                conn.execute(
                    users.insert().values(
                        username=role.value, role=role.value, password_hash=hash_password(PASSWORD)
                    )
                )
        yield test_client


def _token(client, username):
    resp = client.post("/auth/login", json={"username": username, "password": PASSWORD})
    assert resp.status_code == 200, resp.text
    return resp.json()["token"]


@pytest.fixture()
def auth(client):
    def header(role):
        return {"Authorization": f"Bearer {_token(client, role)}"}

    return header


def make_record(station, kind, doc_no, handover_no, payload):
    return {
        "station": station, "kind": kind, "doc_no": doc_no,
        "handover_no": handover_no, "payload": payload,
    }
