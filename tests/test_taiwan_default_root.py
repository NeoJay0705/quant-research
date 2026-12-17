import json
from pathlib import Path

import pytest

from quant_research.taiwan import storage
from quant_research.taiwan.cli import main
from quant_research.taiwan.storage import default_root

REPO = Path(__file__).resolve().parents[1]


def _simulate_non_checkout(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    fake = tmp_path / "site-packages" / "quant_research" / "taiwan" / "storage.py"
    monkeypatch.setattr(storage, "__file__", str(fake))


def _snapshot(path: Path) -> list[str]:
    return sorted(str(p.relative_to(path)) for p in path.rglob("*"))


def test_default_root_is_repo_artifacts_independent_of_cwd(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    expected = REPO / "artifacts" / "taiwan-official"
    assert default_root() == expected
    monkeypatch.chdir(tmp_path)
    assert default_root() == expected


def test_default_root_outside_checkout_raises_without_side_effects(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _simulate_non_checkout(monkeypatch, tmp_path)
    before = _snapshot(tmp_path)
    with pytest.raises(ValueError, match="--root"):
        default_root()
    assert _snapshot(tmp_path) == before == []


def test_cli_without_root_outside_checkout_fails_cleanly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _simulate_non_checkout(monkeypatch, tmp_path)
    monkeypatch.chdir(tmp_path)
    assert main(["status"]) == 2
    captured = capsys.readouterr()
    assert "error" in json.loads(captured.err)
    assert captured.out == ""
    assert _snapshot(tmp_path) == []


def test_cli_write_schedule_without_root_outside_checkout_fails_cleanly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _simulate_non_checkout(monkeypatch, tmp_path)
    monkeypatch.chdir(tmp_path)
    assert main(["write-schedule", "--directory", str(tmp_path / "units")]) == 2
    captured = capsys.readouterr()
    assert "error" in json.loads(captured.err)
    assert _snapshot(tmp_path) == []
