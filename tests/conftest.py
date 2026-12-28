"""Chargement des services VidP-Edge hors conteneur (chemins /data rediriges)."""
import os
import sys
import types
from pathlib import Path

import boto3
import pytest
from moto import mock_aws
from prometheus_client import REGISTRY

ROOT = Path(os.getenv("VIDP_ROOT", Path(__file__).resolve().parents[1]))
TOKENS = {"node": "n" * 32, "admin": "a" * 32, "read": "r" * 32, "internal": "i" * 32}


def _reset_registry():
    for c in list(REGISTRY._collector_to_names):
        try:
            REGISTRY.unregister(c)
        except KeyError:
            pass


def load_module(rel: str, tmp: Path, name: str, cut_loop: bool = True) -> types.ModuleType:
    """Execute un service en remplacant /data par tmp. cut_loop retire la boucle infinie."""
    _reset_registry()
    src = (ROOT / rel).read_text().replace('"/data/', f'"{tmp}/data/')
    src = src.replace("start_http_server(9105)", "pass")
    if cut_loop and "\nwhile True:" in src:
        src = src[: src.index("\nwhile True:")]
    mod = types.ModuleType(name)
    mod.__file__ = str(ROOT / rel)
    sys.modules[name] = mod
    exec(compile(src, str(ROOT / rel), "exec"), mod.__dict__)
    return mod


@pytest.fixture
def api(tmp_path, monkeypatch):
    env = {
        "AWS_ACCESS_KEY_ID": "test", "AWS_SECRET_ACCESS_KEY": "test",
        "AWS_DEFAULT_REGION": "eu-west-3", "EDGE_NODE_TOKEN": TOKENS["node"],
        "ADMIN_TOKEN": TOKENS["admin"], "READ_TOKEN": TOKENS["read"],
        "INTERNAL_TOKEN": TOKENS["internal"], "CLOUD_QUEUE_DIR": str(tmp_path / "queue"),
    }
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
    monkeypatch.delenv("NODE_TOKENS_JSON", raising=False)
    with mock_aws():
        boto3.client("s3", region_name="eu-west-3").create_bucket(
            Bucket="vidp-videos", CreateBucketConfiguration={"LocationConstraint": "eu-west-3"})
        boto3.client("dynamodb", region_name="eu-west-3").create_table(
            TableName="vidp-metadata", BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": "segment_id", "AttributeType": "S"}],
            KeySchema=[{"AttributeName": "segment_id", "KeyType": "HASH"}])
        mod = load_module("cloud/api-aggregator/app.py", tmp_path, "vidp_app")
        from fastapi.testclient import TestClient
        with TestClient(mod.app, raise_server_exceptions=False) as client:
            yield types.SimpleNamespace(mod=mod, client=client, queue=tmp_path / "queue")


@pytest.fixture
def sender(tmp_path, monkeypatch):
    monkeypatch.setenv("EDGE_NODE_TOKEN", TOKENS["node"])
    monkeypatch.setenv("CLOUD_API_URL", "http://cloud.test/api/segments")
    mod = load_module("edge/buffer-sender/sender.py", tmp_path, "vidp_sender")
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    yield mod
    mod.conn.close()
