import os
import re
import sys
import typer
import yaml
from geoetl.pipelines.pipeline import run_pipeline

# Python fully block-buffers stdout/stderr when they're not a terminal (e.g.
# redirected to a SLURM log file) -- print() output sits in memory until the
# buffer fills or the process exits cleanly. A SIGKILL from an OOM killer
# never lets that flush happen, so anything still buffered at the moment of
# death is silently lost, including diagnostics that would explain the kill.
# Line-buffer so every print reaches disk immediately.
sys.stdout.reconfigure(line_buffering=True)
sys.stderr.reconfigure(line_buffering=True)

app = typer.Typer(help="GeoETL command-line interface")

_ENV_VAR_RE = re.compile(r"\$\{(\w+)\}")


@app.callback(invoke_without_command=True)
def main(
    ctx: typer.Context,
    config: str = typer.Option(None, "--config", "-c", help="Path to YAML config file"),
):
    """GeoETL command-line interface.

    A Typer app with exactly one command and no callback silently
    collapses into single-command mode, dropping the subcommand name --
    `geoetl run --config ...` (every documented usage) would otherwise
    break with "unexpected extra argument(s) (run)", working only as
    bare `geoetl --config ...`. Existing scripts already rely on that
    bare form, so this callback supports both: it runs the pipeline
    itself when no subcommand is given, and defers to `run` (identical
    behavior) otherwise.
    """
    if ctx.invoked_subcommand is not None:
        return
    if config is None:
        typer.echo(ctx.get_help())
        raise typer.Exit()
    _run_from_config(config)


def _expand_env_vars(value):
    """Recursively replace ${VAR} placeholders with os.environ values.

    A placeholder whose variable isn't set expands to "" (rather than being
    left as the literal "${VAR}" text) so callers can use plain falsy
    checks (`value or default`) to fall back cleanly.
    """
    if isinstance(value, str):
        return _ENV_VAR_RE.sub(lambda m: os.environ.get(m.group(1), ""), value)
    if isinstance(value, dict):
        return {k: _expand_env_vars(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_expand_env_vars(v) for v in value]
    return value


def _run_from_config(config):
    with open(config) as f:
        cfg = yaml.safe_load(f)
    cfg = _expand_env_vars(cfg)
    run_pipeline(cfg)


@app.command()
def run(config: str = typer.Option(..., "--config", "-c", help="Path to YAML config file")):
    """Run the GeoETL imagery pipeline."""
    _run_from_config(config)

if __name__ == "__main__":
    app()
