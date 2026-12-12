"""Dockerfile: WEB_CONCURRENCY muss tatsächlich bei uvicorn ankommen (sonst läuft immer nur ein Prozess)."""
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_dockerfile_cmd_actually_passes_web_concurrency_to_uvicorn():
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    cmd_line = next(line for line in text.splitlines() if line.startswith("CMD"))
    assert "--workers" in cmd_line, "CMD übergibt keine --workers-Option an uvicorn"
    assert "WEB_CONCURRENCY" in cmd_line, "CMD liest WEB_CONCURRENCY nicht aus - ein JSON-Array-CMD würde die Variable nicht ersetzen"
    assert not cmd_line.strip().startswith("CMD [\""), "CMD als JSON-Array ersetzt ${WEB_CONCURRENCY} nicht - Shell-Form nötig"
