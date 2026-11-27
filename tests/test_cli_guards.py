"""Demo data never reaches a production server, and --wipe-all runs only on local or dev."""

import pytest

DEMO_COMMANDS = [
    ["scca", "seed-demo", "--signer", "a@example.com", "--password", ""],
    ["scca", "reset-demo"],
    ["scca", "seed-dr"],
    ["ra", "seed-demo", "--signer", "a@example.com", "--password", ""],
    ["ra", "reset-demo"],
    ["bianca", "seed-demo"],
    ["bianca", "reset-demo"],
    ["users", "fill-phones"],
]


@pytest.mark.parametrize("app_env", ["prod", "production"])
@pytest.mark.parametrize("args", DEMO_COMMANDS)
def test_demo_commands_refuse_production(app, app_env, args):
    app.config["APP_ENV"] = app_env
    result = app.test_cli_runner().invoke(args=args)
    assert result.exit_code != 0
    assert "production" in result.output


@pytest.mark.parametrize("app_env", ["test", "prod"])
def test_wipe_all_runs_only_on_local_or_dev(app, app_env):
    app.config["APP_ENV"] = app_env
    result = app.test_cli_runner().invoke(
        args=["scca", "seed-demo", "--signer", "a@example.com", "--password", "", "--wipe-all"],
        input="y\n",
    )
    assert result.exit_code != 0
    assert "local or dev" in result.output or "production" in result.output
