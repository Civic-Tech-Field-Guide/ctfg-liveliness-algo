"""scripts/set-resend-secret.sh reads which server to ask from config."""
import os
import re
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "set-resend-secret.sh")


def _fakes(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "ssh").write_text(
        '#!/bin/sh\nprintf "%s\\n" "$@" > "$FAKE_LOG/ssh.args"\n'
        'echo "RESEND_API_KEY=re_test123"\n')
    (bin_dir / "gh").write_text(
        '#!/bin/sh\nif [ "$2" = "set" ]; then cat > "$FAKE_LOG/gh.stdin"; '
        'printf "%s" "${GITHUB_TOKEN-unset}" > "$FAKE_LOG/gh.token"; fi\n'
        'echo "RESEND_API_KEY"\n')
    for f in ("ssh", "gh"):
        os.chmod(bin_dir / f, 0o755)
    return bin_dir


def _run(tmp_path, extra, dotenv=None):
    bin_dir = _fakes(tmp_path)
    env_file = tmp_path / "test.env"
    if dotenv is not None:
        env_file.write_text(dotenv)
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "FAKE_LOG": str(tmp_path),
           "CTFG_DOTENV": str(env_file), **extra}
    return subprocess.run(["bash", SCRIPT], env=env, capture_output=True, text=True)


def test_the_server_and_its_env_file_come_from_config(tmp_path):
    r = _run(tmp_path, {"CTFG_SERVER": "someone@203.0.113.7",
                        "CTFG_SERVER_ENV_FILE": "/srv/site/.env"})
    assert r.returncode == 0, r.stderr
    args = (tmp_path / "ssh.args").read_text()
    assert "someone@203.0.113.7" in args
    assert "/srv/site/.env" in args
    assert (tmp_path / "gh.stdin").read_text() == "re_test123"


def test_the_server_is_read_from_the_dotenv_file_and_nothing_else(tmp_path):
    r = _run(tmp_path, {}, dotenv=(
        "AIRTABLE_PAT=pat_test\n"
        "GITHUB_TOKEN=github_pat_readonly\n"
        "CTFG_SERVER=someone@203.0.113.7\n"
        'CTFG_SERVER_ENV_FILE="/srv/site/.env"\n'))
    assert r.returncode == 0, r.stderr
    args = (tmp_path / "ssh.args").read_text()
    assert "someone@203.0.113.7" in args
    assert "/srv/site/.env" in args and '"' not in args
    # gh keeps its own login: a scorer token in .env must not reach it.
    assert (tmp_path / "gh.token").read_text() == "unset"


def test_without_config_it_stops_before_ssh(tmp_path):
    r = _run(tmp_path, {})
    assert r.returncode != 0
    assert "CTFG_SERVER" in r.stderr
    assert not (tmp_path / "ssh.args").exists()


def test_a_dotenv_without_the_server_says_what_is_missing(tmp_path):
    r = _run(tmp_path, {}, dotenv="AIRTABLE_PAT=pat_test\n")
    assert r.returncode != 0
    assert "CTFG_SERVER" in r.stderr
    assert not (tmp_path / "ssh.args").exists()


def test_the_script_names_no_server():
    with open(SCRIPT, encoding="utf-8") as f:
        src = f.read()
    assert not re.search(r"\b\d{1,3}(\.\d{1,3}){3}\b", src)
    assert "root@" not in src
