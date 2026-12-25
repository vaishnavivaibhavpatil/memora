from pathlib import Path

from memora.config import Settings


def test_database_path_defaults_under_data_dir(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path)
    assert settings.resolved_database_path() == tmp_path / "memora.db"


def test_explicit_database_path_overrides_data_dir(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data", database_path=tmp_path / "custom.db")
    assert settings.resolved_database_path() == (tmp_path / "custom.db").resolve()
