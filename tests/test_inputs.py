import os

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from conftest import FAKE_TOKEN, FAKE_VIN, write_private
from waypoint_route.errors import ExitCode, WaypointRouteError
from waypoint_route.inputs import load_private_key, validate_vin


def _base(key_file, *extra):
    return ["--dry-run", "--key-file", str(key_file), "--vin", FAKE_VIN, *extra, "FAKE_PLACE_A"]


# --- token never on argv -------------------------------------------------

@pytest.mark.parametrize("argv", [["--token", FAKE_TOKEN], [f"--token={FAKE_TOKEN}"], ["--access-token", FAKE_TOKEN]])
def test_token_on_argv_rejected_without_echo(run_cli, key_file, argv):
    r = run_cli(_base(key_file, *argv))
    assert r.code == ExitCode.USAGE
    assert FAKE_TOKEN not in r.both
    assert "not accepted on the command line" in r.err


def test_places_key_on_argv_rejected(run_cli, key_file, token_file):
    r = run_cli(_base(key_file, "--token-file", str(token_file), "--places-key=SECRETKEY123"))
    assert r.code == ExitCode.USAGE
    assert "SECRETKEY123" not in r.both


def test_unknown_argument_value_not_echoed(run_cli, key_file, token_file):
    r = run_cli(_base(key_file, "--token-file", str(token_file), "--bogus=SECRETVALUE99"))
    assert r.code == ExitCode.USAGE
    assert "SECRETVALUE99" not in r.both


def test_option_abbreviation_disabled(run_cli, key_file):
    r = run_cli(_base(key_file, "--token-s"))
    assert r.code == ExitCode.USAGE


# --- token sources ---------------------------------------------------------

def test_token_from_stdin(run_cli, key_file):
    r = run_cli(_base(key_file, "--token-stdin"), stdin=(FAKE_TOKEN + "\n").encode())
    assert r.code == 0, r.err
    assert FAKE_TOKEN not in r.both


def test_token_from_fd(run_cli, key_file):
    rfd, wfd = os.pipe()
    os.write(wfd, FAKE_TOKEN.encode())
    os.close(wfd)
    r = run_cli(_base(key_file, "--token-fd", str(rfd)))
    assert r.code == 0, r.err
    assert FAKE_TOKEN not in r.both


def test_token_from_0600_file(run_cli, key_file, token_file):
    r = run_cli(_base(key_file, "--token-file", str(token_file)))
    assert r.code == 0, r.err


@pytest.mark.parametrize("mode", [0o640, 0o604, 0o644, 0o660])
def test_token_file_group_or_other_readable_rejected(run_cli, key_file, tmp_path, mode):
    tf = write_private(tmp_path / "loose.token", FAKE_TOKEN, mode)
    r = run_cli(_base(key_file, "--token-file", str(tf)))
    assert r.code == ExitCode.USAGE
    assert "chmod 600" in r.err
    assert FAKE_TOKEN not in r.both


def test_token_file_0400_accepted(run_cli, key_file, tmp_path):
    tf = write_private(tmp_path / "ro.token", FAKE_TOKEN, 0o400)
    assert run_cli(_base(key_file, "--token-file", str(tf))).code == 0


def test_exactly_one_token_source(run_cli, key_file, token_file):
    r = run_cli(_base(key_file, "--token-file", str(token_file), "--token-stdin"), stdin=FAKE_TOKEN.encode())
    assert r.code == ExitCode.USAGE
    assert "exactly one" in r.err


def test_token_required(run_cli, key_file):
    r = run_cli(_base(key_file))
    assert r.code == ExitCode.USAGE
    assert "access token is required" in r.err


def test_empty_token_rejected(run_cli, key_file):
    assert run_cli(_base(key_file, "--token-stdin"), stdin=b"\n").code == ExitCode.USAGE


def test_stdin_only_used_once(run_cli, key_file):
    r = run_cli(
        ["--dry-run", "--key-file", str(key_file), "--token-stdin", "--vin-stdin", "FAKE_PLACE_A"],
        stdin=FAKE_TOKEN.encode(),
    )
    assert r.code == ExitCode.USAGE
    assert "stdin is already used" in r.err


# --- VIN -------------------------------------------------------------------

@pytest.mark.parametrize("bad", ["TESTV1NFAKE00000", "TESTV1NFAKE0000011", "TESTVINFAKE000001", "TESTV1NFAKEO00001", "TESTV1NFAKEQ00001", "TESTV1NFAKE00000!"])
def test_vin_validation(bad):
    with pytest.raises(WaypointRouteError) as e:
        validate_vin(bad)
    assert bad not in str(e.value)


def test_vin_lowercase_normalized():
    assert validate_vin(FAKE_VIN.lower()) == FAKE_VIN


def test_invalid_vin_not_echoed(run_cli, key_file, token_file):
    bad = "TESTVINFAKE000001"  # contains I
    r = run_cli(["--dry-run", "--key-file", str(key_file), "--token-file", str(token_file), "--vin", bad, "FAKE_PLACE_A"])
    assert r.code == ExitCode.USAGE
    assert bad not in r.both


def test_vin_from_file_and_fd(run_cli, key_file, token_file, tmp_path):
    vf = write_private(tmp_path / "vin.txt", FAKE_VIN + "\n")
    r = run_cli(["--dry-run", "--key-file", str(key_file), "--token-file", str(token_file), "--vin-file", str(vf), "FAKE_PLACE_A"])
    assert r.code == 0, r.err
    rfd, wfd = os.pipe()
    os.write(wfd, FAKE_VIN.encode())
    os.close(wfd)
    r = run_cli(["--dry-run", "--key-file", str(key_file), "--token-file", str(token_file), "--vin-fd", str(rfd), "FAKE_PLACE_A"])
    assert r.code == 0, r.err
    assert FAKE_VIN not in r.both


def test_vin_file_mode_checked(run_cli, key_file, token_file, tmp_path):
    vf = write_private(tmp_path / "vin.txt", FAKE_VIN, 0o644)
    r = run_cli(["--dry-run", "--key-file", str(key_file), "--token-file", str(token_file), "--vin-file", str(vf), "FAKE_PLACE_A"])
    assert r.code == ExitCode.USAGE


def test_vin_from_stdin(run_cli, key_file, token_file):
    r = run_cli(
        ["--dry-run", "--key-file", str(key_file), "--token-file", str(token_file), "--vin-stdin", "FAKE_PLACE_A"],
        stdin=FAKE_VIN.encode(),
    )
    assert r.code == 0, r.err


# --- private key -------------------------------------------------------------

def test_missing_key_file_fails_and_is_not_created(run_cli, token_file, tmp_path):
    missing = tmp_path / "does_not_exist.pem"
    r = run_cli(["--dry-run", "--key-file", str(missing), "--token-file", str(token_file), "--vin", FAKE_VIN, "FAKE_PLACE_A"])
    assert r.code == ExitCode.CONFIG
    assert not missing.exists()


def test_missing_key_library_level_not_created(tmp_path):
    missing = tmp_path / "nope.pem"
    with pytest.raises(WaypointRouteError) as e:
        load_private_key(str(missing))
    assert e.value.exit_code == ExitCode.CONFIG
    assert not missing.exists()


def test_rsa_key_rejected(tmp_path):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    p = write_private(tmp_path / "rsa.pem", pem)
    with pytest.raises(WaypointRouteError) as e:
        load_private_key(str(p))
    assert e.value.exit_code == ExitCode.CONFIG


def test_wrong_curve_rejected(tmp_path):
    key = ec.generate_private_key(ec.SECP384R1())
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    p = write_private(tmp_path / "p384.pem", pem)
    with pytest.raises(WaypointRouteError) as e:
        load_private_key(str(p))
    assert "P-256" in str(e.value)


def test_garbage_key_contents_not_echoed(tmp_path):
    p = write_private(tmp_path / "bad.pem", "-----BEGIN PRIVATE KEY-----\nSECRETGARBAGE\n-----END PRIVATE KEY-----\n")
    with pytest.raises(WaypointRouteError) as e:
        load_private_key(str(p))
    assert "SECRETGARBAGE" not in str(e.value)


def test_group_readable_key_rejected(key_file):
    os.chmod(key_file, 0o640)
    with pytest.raises(WaypointRouteError) as e:
        load_private_key(str(key_file))
    assert e.value.exit_code == ExitCode.CONFIG
    load_private_key(str(key_file), require_private_mode=False)
