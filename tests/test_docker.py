"""Docker deployment (tech-design 18): Chrome reached by IP, settings from the container's environment, and the
compose/ignore files keep the UI on this PC and secrets and data out of the image."""

from __future__ import annotations

import socket

import yaml

from jobagent.browser.session import cdp_by_ip
from jobagent.config import PROJECT_ROOT, load_app_settings


def test_cdp_url_is_connected_by_ip(monkeypatch):
    monkeypatch.setattr(socket, "gethostbyname", lambda host: {"host.docker.internal": "192.168.127.254"}[host])
    assert cdp_by_ip("http://host.docker.internal:9222") == "http://192.168.127.254:9222"
    assert cdp_by_ip("http://127.0.0.1:9222") == "http://127.0.0.1:9222"
    assert cdp_by_ip("http://localhost:9222") == "http://localhost:9222"
    assert cdp_by_ip("http://[::1]:9222") == "http://[::1]:9222"

    def fail(host):
        raise OSError("no such host")

    monkeypatch.setattr(socket, "gethostbyname", fail)
    assert cdp_by_ip("http://nowhere.example:9222") == "http://nowhere.example:9222"  # the connect explains


def test_cdp_url_from_the_environment(monkeypatch, tmp_path):
    monkeypatch.delenv("JOBAGENT_CDP_URL", raising=False)
    assert load_app_settings(tmp_path).browser.cdp_url is None
    monkeypatch.setenv("JOBAGENT_CDP_URL", "http://host.docker.internal:9222")
    assert load_app_settings(tmp_path).browser.cdp_url == "http://host.docker.internal:9222"


def test_user_from_the_environment(monkeypatch):
    from typer.testing import CliRunner

    from jobagent import cli

    monkeypatch.setenv("JOBAGENT_USER", "Bad User!")
    out = CliRunner().invoke(cli.app, ["schedule", "status"])
    assert out.exit_code != 0 and "user" in out.output.lower()  # the env value is validated like --user


def test_compose_keeps_the_ui_local_and_the_image_free_of_secrets_and_data():
    compose = yaml.safe_load((PROJECT_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    assert compose["name"] == "lagentory" and list(compose["services"]) == ["agent"]  # one container
    svc = compose["services"]["agent"]
    assert svc["container_name"] == "job-apply-agent"
    assert svc["ports"][0] == "127.0.0.1:8765:8765" and all(p.startswith("127.0.0.1:") for p in svc["ports"])  # PC only
    assert svc["env_file"] == [{"path": ".env", "required": False}]  # optional: Settings page instead
    assert svc["volumes"] == ["./data:/app/data"]  # everything kept is in ./data
    assert svc["environment"]["HF_HOME"] == "/app/data/cache/huggingface" and "volumes" not in compose
    assert svc["command"][:2] == ["jobagent", "ui"] and "--no-daily" not in svc["command"]  # runs the daily run
    ignored = (PROJECT_ROOT / ".dockerignore").read_text(encoding="utf-8").split()
    assert {".env", "data/", ".venv/"} <= set(ignored)
    dockerfile = (PROJECT_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "USER jobagent" in dockerfile and "COPY .env" not in dockerfile and "libatomic1" in dockerfile
    final = dockerfile.rsplit("\nFROM ", 1)[1]  # the image you run: no build tools, no PyTorch
    assert "uv sync" not in final and "pip install" not in final and "COPY --from=builder /opt/venv" in final
    assert "embeddings-torch" not in dockerfile


def test_a_location_can_have_its_own_workplace_types():
    from jobagent.config import SearchCriteria
    from jobagent.search.models import JobCard
    from jobagent.search.run import card_filter_reason

    c = SearchCriteria.model_validate(
        {
            "titles": ["Staff Engineer"],
            "locations": ["Vancouver, BC", {"name": "Canada", "workplace_types": ["remote"]}],
            "workplace_types": ["remote", "hybrid", "onsite"],
        }
    )
    van, canada = c.locations
    assert canada.geo_id == "101174742" and canada.label() == "Canada (remote only)" and van.label() == "Vancouver, BC"
    assert c.for_location(van) is c and c.for_location(canada).workplace_types == ["remote"]
    onsite = JobCard(job_id="1", url="u", title="t", company="c", easy_apply=True, workplace_type="onsite")
    assert card_filter_reason(onsite, c.for_location(van)) is None
    assert card_filter_reason(onsite, c.for_location(canada)) == "workplace onsite"


def test_mac_scripts_keep_unix_line_endings_and_match_the_container() -> None:
    import shutil
    import subprocess

    compose = yaml.safe_load((PROJECT_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    name = compose["services"]["agent"]["container_name"]
    assert "*.sh text eol=lf" in (PROJECT_ROOT / ".gitattributes").read_text(encoding="utf-8")
    for script in ("install-chrome-launcher.sh", "docker-setup-mac.sh", "setup-mac.sh", "start-mac.sh"):
        raw = (PROJECT_ROOT / "scripts" / script).read_bytes()
        assert raw.startswith(b"#!/usr/bin/env bash\n") and b"\r\n" not in raw, script
        bash = shutil.which("bash")
        if bash:
            subprocess.run([bash, "-n", str(PROJECT_ROOT / "scripts" / script)], check=True)
    assert name in (PROJECT_ROOT / "scripts" / "docker-setup-mac.sh").read_text(encoding="utf-8")


def test_windows_setup_script_is_ascii_and_matches_the_container() -> None:
    # Windows PowerShell 5.1 reads a script without a BOM as ANSI: keep it ASCII so nothing is garbled
    raw = (PROJECT_ROOT / "scripts" / "docker-setup-windows.ps1").read_bytes()
    assert raw.isascii()
    compose = yaml.safe_load((PROJECT_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    text = raw.decode()
    assert compose["services"]["agent"]["container_name"] in text and "install-chrome-launcher.ps1" in text


def test_local_install_scripts_match_the_image_and_each_other() -> None:
    """The default install (no Docker): same extras as the image, same Chrome port, ASCII for PowerShell 5.1."""
    import re

    scripts = PROJECT_ROOT / "scripts"
    extras = re.search(r'ARG EXTRAS="([^"]+)"', (PROJECT_ROOT / "Dockerfile").read_text(encoding="utf-8")).group(1)
    for setup, start in (("setup-windows.ps1", "start-windows.ps1"), ("setup-mac.sh", "start-mac.sh")):
        text = (scripts / setup).read_text(encoding="utf-8")
        assert f"sync --frozen {extras}" in text and "npm" in text and "run build" in text and start in text, setup
        assert "install-chrome-launcher" in text and not re.search(r"^\s*(&\s*)?docker ", text, re.M), setup
        for name in (setup, start):
            body = (scripts / name).read_text(encoding="utf-8")
            assert "127.0.0.1:9222" in body and "data" in body and "8765/api/session" in body, name
    for name in ("setup-windows.ps1", "start-windows.ps1"):
        assert (scripts / name).read_bytes().isascii(), name


def test_connections_read_through_memory_mapping(tmp_path) -> None:
    """data/ on a Windows 9p mount is only fast when mapped (docs: memory/db.py connect)."""
    from jobagent.memory.db import MMAP_BYTES, connect

    conn = connect(tmp_path / "app.db")
    assert conn.execute("PRAGMA mmap_size").fetchone()[0] == MMAP_BYTES
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
