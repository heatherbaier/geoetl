from typer.testing import CliRunner

import geoetl.cli as cli_module
from geoetl.cli import _expand_env_vars, app

runner = CliRunner()


def test_plain_string_passes_through_unchanged():
    assert _expand_env_vars("plain value") == "plain value"


def test_substitutes_a_set_env_var(monkeypatch):
    monkeypatch.setenv("MY_API_KEY", "secret123")
    assert _expand_env_vars("key=${MY_API_KEY}") == "key=secret123"


def test_unset_env_var_expands_to_empty_string(monkeypatch):
    monkeypatch.delenv("DEFINITELY_NOT_SET", raising=False)
    assert _expand_env_vars("${DEFINITELY_NOT_SET}") == ""


def test_recurses_into_nested_dicts_and_lists(monkeypatch):
    monkeypatch.setenv("REGION", "us-west")
    value = {
        "auth": {"token": "${REGION}-token"},
        "regions": ["${REGION}", "static"],
    }
    assert _expand_env_vars(value) == {
        "auth": {"token": "us-west-token"},
        "regions": ["us-west", "static"],
    }


def test_non_string_scalars_pass_through_unchanged():
    assert _expand_env_vars(42) == 42
    assert _expand_env_vars(True) is True
    assert _expand_env_vars(None) is None


def test_run_subcommand_is_accepted(tmp_path, monkeypatch):
    # Regression: a Typer() app with exactly one command and no callback
    # silently collapses into single-command mode, dropping the
    # subcommand name -- `geoetl run --config ...` (every documented
    # usage) then fails with "Got unexpected extra argument(s) (run)".
    # The app.callback() in cli.py opts out of that collapse; this pins
    # it down.
    config_path = tmp_path / "config.yml"
    config_path.write_text("catalog: {sensor: planet}\n")

    calls = []
    monkeypatch.setattr(cli_module, "run_pipeline", lambda cfg: calls.append(cfg))

    result = runner.invoke(app, ["run", "--config", str(config_path)])

    assert result.exit_code == 0, result.output
    assert calls == [{"catalog": {"sensor": "planet"}}]


def test_bare_config_option_still_works_without_run(tmp_path, monkeypatch):
    # Existing scripts call `geoetl --config ...` directly (no `run`),
    # which worked only because of the single-command collapse the fix
    # above opts out of. The top-level callback must keep accepting
    # --config itself so that form doesn't regress.
    config_path = tmp_path / "config.yml"
    config_path.write_text("catalog: {sensor: planet}\n")

    calls = []
    monkeypatch.setattr(cli_module, "run_pipeline", lambda cfg: calls.append(cfg))

    result = runner.invoke(app, ["--config", str(config_path)])

    assert result.exit_code == 0, result.output
    assert calls == [{"catalog": {"sensor": "planet"}}]


def test_no_args_shows_help_without_error(monkeypatch):
    calls = []
    monkeypatch.setattr(cli_module, "run_pipeline", lambda cfg: calls.append(cfg))

    result = runner.invoke(app, [])

    assert result.exit_code == 0, result.output
    assert "Usage:" in result.output
    assert calls == []
