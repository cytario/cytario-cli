"""Tests for the sandbox mode: CYTARIO_STATE_DIR, --aws-config-file, connections env."""

from __future__ import annotations

import base64
import json
import time

import respx

from cytario_cli import cli
from cytario_cli.config import CliState

HOST = "https://app.example.com"


def make_id_token() -> str:
    def b64url(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")

    header = b64url(b'{"alg":"RS256"}')
    claims = {"sub": "e0e28a62", "email": "user@example.com", "exp": int(time.time()) + 3600}
    payload = b64url(json.dumps(claims).encode())
    return f"{header}.{payload}.{b64url(b'signature')}"


def connection_payload() -> dict:
    return {
        "connections": [
            {
                "id": "c1",
                "organization": "acme",
                "name": "Demo",
                "bucketName": "demo-bucket",
                "prefix": "studies/",
                "region": "eu-central-1",
                "s3Endpoint": "https://s3.eu-central-1.amazonaws.com",
                "stsEndpoint": "https://sts.eu-central-1.amazonaws.com",
                "roleArn": "arn:aws:iam::123:role/cytario/provider-roles/rw",
                "accessLevel": "read-write",
            }
        ]
    }


def make_state() -> CliState:
    return CliState(
        host=HOST,
        issuer="https://auth.example.com/realms/cytario",
        authorization_endpoint="https://auth.example.com/auth",
        token_endpoint="https://auth.example.com/token",
        refresh_token="grant-1",
        id_token=make_id_token(),
        id_token_expires_at=time.time() + 3600,
        access_token="access-1",
        access_token_expires_at=time.time() + 3600,
    )


class TestStateDirRedirect:
    def test_tokens_dir_follows_the_state_dir_redirect(self, tmp_path, monkeypatch):
        """Under CYTARIO_STATE_DIR, token files default to <state-dir>/tokens —
        `connections env` / `auth refresh` never write to ~/.aws."""
        import importlib

        from cytario_cli import config

        monkeypatch.setenv("CYTARIO_STATE_DIR", str(tmp_path / "state"))
        monkeypatch.delenv("CYTARIO_CLI_AWS_HOME", raising=False)
        monkeypatch.delenv("CYTARIO_CLI_HOME", raising=False)
        importlib.reload(config)
        expected = tmp_path / "state" / "tokens"
        try:
            assert expected == config.TOKENS_DIR
        finally:
            monkeypatch.delenv("CYTARIO_STATE_DIR", raising=False)
            importlib.reload(config)

    def test_aws_home_still_wins_for_tokens(self, tmp_path, monkeypatch):
        """CYTARIO_CLI_AWS_HOME stays the more specific token-file override."""
        import importlib

        from cytario_cli import config

        monkeypatch.setenv("CYTARIO_STATE_DIR", str(tmp_path / "state"))
        monkeypatch.setenv("CYTARIO_CLI_AWS_HOME", str(tmp_path / "custom-tokens"))
        importlib.reload(config)
        expected = tmp_path / "custom-tokens"
        try:
            assert expected == config.TOKENS_DIR
        finally:
            monkeypatch.delenv("CYTARIO_STATE_DIR", raising=False)
            monkeypatch.delenv("CYTARIO_CLI_AWS_HOME", raising=False)
            importlib.reload(config)

    def test_reads_default_state_when_override_is_empty(self, tmp_path, monkeypatch):
        """The whole point of CYTARIO_STATE_DIR: an agent reads the user's
        existing session from the default location without a re-login."""
        from cytario_cli import config

        default_dir = tmp_path / "home" / ".config" / "cytario" / "cli"
        default_dir.mkdir(parents=True)
        (default_dir / "state.json").write_text(json.dumps(make_state().__dict__))

        override_dir = tmp_path / "sandbox-state"
        monkeypatch.setattr(config, "STATE_FILE", default_dir / "state.json", raising=True)
        monkeypatch.setattr(config, "WRITE_STATE_DIR", override_dir)
        monkeypatch.setattr(config, "WRITE_STATE_FILE", override_dir / "state.json")
        monkeypatch.setattr(config, "TOKENS_DIR", tmp_path / "tokens")
        monkeypatch.setattr(config, "DEFAULT_CONFIG_DIR", default_dir)

        assert CliState.load() is not None
        assert CliState.load().host == HOST

    def test_refresh_persists_to_override_and_writes_back(self, tmp_path, monkeypatch):
        """A rotated grant lands in the override (writable) and, when the
        default location is writable too, is written back so the user's next
        normal CLI use does not find a dead grant."""
        from cytario_cli import config

        default_dir = tmp_path / "home" / ".config" / "cytario" / "cli"
        default_dir.mkdir(parents=True)
        (default_dir / "state.json").write_text(json.dumps(make_state().__dict__))
        override_dir = tmp_path / "sandbox-state"

        monkeypatch.setattr(config, "STATE_FILE", default_dir / "state.json")
        monkeypatch.setattr(config, "WRITE_STATE_DIR", override_dir)
        monkeypatch.setattr(config, "WRITE_STATE_FILE", override_dir / "state.json")
        monkeypatch.setattr(config, "DEFAULT_CONFIG_DIR", default_dir)

        state = make_state()
        state.refresh_token = "grant-2"
        state.save()

        assert json.loads((override_dir / "state.json").read_text())["refresh_token"] == "grant-2"
        assert json.loads((default_dir / "state.json").read_text())["refresh_token"] == "grant-2"

    def test_refresh_survives_unwritable_default_location(self, tmp_path, monkeypatch):
        """When the sandbox denies the default location, the override still
        carries the rotation and the run does not crash."""
        from cytario_cli import config

        default_dir = tmp_path / "home" / ".config" / "cytario" / "cli"
        default_dir.mkdir(parents=True)
        (default_dir / "state.json").write_text(json.dumps(make_state().__dict__))
        override_dir = tmp_path / "sandbox-state"
        # Simulate the sandbox: the default dir exists but is not writable.
        (default_dir / "state.json").chmod(0o444)
        default_dir.chmod(0o555)

        monkeypatch.setattr(config, "STATE_FILE", default_dir / "state.json")
        monkeypatch.setattr(config, "WRITE_STATE_DIR", override_dir)
        monkeypatch.setattr(config, "WRITE_STATE_FILE", override_dir / "state.json")
        monkeypatch.setattr(config, "DEFAULT_CONFIG_DIR", default_dir)

        state = make_state()
        state.refresh_token = "grant-2"
        state.save()  # must not raise

        assert json.loads((override_dir / "state.json").read_text())["refresh_token"] == "grant-2"
        default_dir.chmod(0o755)  # cleanup for tmp_path removal
        (default_dir / "state.json").chmod(0o644)

    def test_write_failure_is_actionable(self, tmp_path, monkeypatch, capsys):
        """A permission-denied on the state file exits with one hint line,
        not a traceback."""
        import pytest

        from cytario_cli import config

        denied_dir = tmp_path / "denied"
        denied_dir.mkdir()
        denied_dir.chmod(0o555)
        monkeypatch.setattr(config, "STATE_FILE", tmp_path / "missing.json")
        monkeypatch.setattr(config, "WRITE_STATE_DIR", denied_dir)
        monkeypatch.setattr(config, "WRITE_STATE_FILE", denied_dir / "state.json")
        monkeypatch.setattr(config, "DEFAULT_CONFIG_DIR", denied_dir)

        state = make_state()
        with pytest.raises(config.StateWriteError) as excinfo:
            state.save()
        assert "cannot write" in str(excinfo.value)
        assert "CYTARIO_STATE_DIR" in str(excinfo.value)
        denied_dir.chmod(0o755)


class TestAwsConfigFileOption:
    @respx.mock
    def test_setup_writes_profiles_to_the_chosen_file(self, tmp_path, monkeypatch, capsys):
        from cytario_cli import awsconfig, config

        monkeypatch.setattr(config, "STATE_FILE", tmp_path / "state.json")
        monkeypatch.setattr(config, "TOKENS_DIR", tmp_path / "tokens")
        monkeypatch.setattr(awsconfig, "AWS_CONFIG_PATH", tmp_path / "aws" / "config")
        make_state().save()
        respx.get(f"{HOST}/api/me/connections").respond(json=connection_payload())

        target = tmp_path / "sandbox" / "aws" / "config"
        cli.connections_setup(setup_all=True, name=None, host=None, aws_config_file=target)

        output = capsys.readouterr().out
        assert "Demo: profile 'cytario-acme-demo' ready" in output
        assert str(target) in output
        aws_config = target.read_text()
        assert "[profile cytario-acme-demo]" in aws_config
        # token files follow the config file, not ~/.aws
        token_file = target.parent / "cytario" / "acme-demo" / "id_token"
        assert token_file.exists()
        assert not (tmp_path / "tokens").exists()

    @respx.mock
    def test_setup_defaults_to_the_default_config(self, tmp_path, monkeypatch, capsys):
        """Without --aws-config-file, behaviour is exactly as before."""
        from cytario_cli import awsconfig, config

        default_config = tmp_path / "aws" / "config"
        monkeypatch.setattr(config, "STATE_FILE", tmp_path / "state.json")
        monkeypatch.setattr(config, "TOKENS_DIR", tmp_path / "tokens")
        monkeypatch.setattr(awsconfig, "AWS_CONFIG_PATH", default_config)
        make_state().save()
        respx.get(f"{HOST}/api/me/connections").respond(json=connection_payload())

        cli.connections_setup(setup_all=True, name=None, host=None, aws_config_file=None)

        assert "[profile cytario-acme-demo]" in default_config.read_text()
        assert (tmp_path / "tokens" / "acme-demo" / "id_token").exists()


class TestConnectionsEnv:
    @respx.mock
    def test_prints_exports_for_aws_connection(self, tmp_path, monkeypatch, capsys):
        from cytario_cli import awsconfig, config

        monkeypatch.setattr(config, "STATE_FILE", tmp_path / "state.json")
        monkeypatch.setattr(config, "TOKENS_DIR", tmp_path / "tokens")
        monkeypatch.setattr(awsconfig, "AWS_CONFIG_PATH", tmp_path / "aws" / "config")
        make_state().save()
        respx.get(f"{HOST}/api/me/connections").respond(json=connection_payload())

        cli.connections_env(name="Demo", host=None, shell=None)

        output = capsys.readouterr().out
        assert "export AWS_ROLE_ARN=arn:aws:iam::123:role/cytario/provider-roles/rw" in output
        assert (
            f"export AWS_WEB_IDENTITY_TOKEN_FILE={tmp_path / 'tokens' / 'acme-demo' / 'id_token'}" in output
        )
        assert "export AWS_ROLE_SESSION_NAME=cytario-cli" in output
        assert "AWS_ENDPOINT_URL" not in output  # AWS endpoint: no override
        token_file = tmp_path / "tokens" / "acme-demo" / "id_token"
        assert token_file.exists()

    @respx.mock
    def test_prints_endpoint_url_for_s3_compatible(self, tmp_path, monkeypatch, capsys):
        from cytario_cli import awsconfig, config

        monkeypatch.setattr(config, "STATE_FILE", tmp_path / "state.json")
        monkeypatch.setattr(config, "TOKENS_DIR", tmp_path / "tokens")
        monkeypatch.setattr(awsconfig, "AWS_CONFIG_PATH", tmp_path / "aws" / "config")
        make_state().save()
        payload = connection_payload()
        payload["connections"][0].update(
            {
                "s3Endpoint": "https://rustfs.example.com",
                "stsEndpoint": "https://rustfs.example.com",
                "roleArn": None,
                "accessLevel": "read-write",
            }
        )
        respx.get(f"{HOST}/api/me/connections").respond(json=payload)

        cli.connections_env(name="Demo", host=None, shell=None)

        output = capsys.readouterr().out
        assert "export AWS_ROLE_ARN=arn:aws:iam:::role/cytario-rustfs" in output
        assert "export AWS_ENDPOINT_URL=https://rustfs.example.com" in output

    @respx.mock
    def test_fish_shell_syntax(self, tmp_path, monkeypatch, capsys):
        from cytario_cli import awsconfig, config

        monkeypatch.setattr(config, "STATE_FILE", tmp_path / "state.json")
        monkeypatch.setattr(config, "TOKENS_DIR", tmp_path / "tokens")
        monkeypatch.setattr(awsconfig, "AWS_CONFIG_PATH", tmp_path / "aws" / "config")
        make_state().save()
        respx.get(f"{HOST}/api/me/connections").respond(json=connection_payload())

        cli.connections_env(name="Demo", host=None, shell="fish")  # noqa: S604

        output = capsys.readouterr().out
        assert "set -gx AWS_ROLE_ARN arn:aws:iam::123:role/cytario/provider-roles/rw" in output
        assert "export " not in output

    @respx.mock
    def test_public_connection_is_refused(self, tmp_path, monkeypatch, capsys):
        import pytest

        from cytario_cli import awsconfig, config

        monkeypatch.setattr(config, "STATE_FILE", tmp_path / "state.json")
        monkeypatch.setattr(config, "TOKENS_DIR", tmp_path / "tokens")
        monkeypatch.setattr(awsconfig, "AWS_CONFIG_PATH", tmp_path / "aws" / "config")
        make_state().save()
        payload = connection_payload()
        payload["connections"][0].update({"roleArn": None, "accessLevel": "read-only"})
        respx.get(f"{HOST}/api/me/connections").respond(json=payload)

        import typer

        with pytest.raises(typer.Exit) as excinfo:
            cli.connections_env(name="Demo", host=None, shell=None)
        assert excinfo.value.exit_code == 1
        output = capsys.readouterr().out
        assert "no federatable grant" in output

    @respx.mock
    def test_hint_goes_to_stderr_not_stdout(self, tmp_path, monkeypatch, capsys):
        from cytario_cli import awsconfig, config

        monkeypatch.setattr(config, "STATE_FILE", tmp_path / "state.json")
        monkeypatch.setattr(config, "TOKENS_DIR", tmp_path / "tokens")
        monkeypatch.setattr(awsconfig, "AWS_CONFIG_PATH", tmp_path / "aws" / "config")
        make_state().save()
        respx.get(f"{HOST}/api/me/connections").respond(json=connection_payload())

        cli.connections_env(name="Demo", host=None, shell=None)

        captured = capsys.readouterr()
        assert "ExpiredToken" in captured.err
        assert "ExpiredToken" not in captured.out
