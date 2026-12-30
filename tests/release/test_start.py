"""The one-click start file."""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from pathlib import Path

import pytest

import start
from apps.api import __main__ as launcher
from core.configuration.envfile import environment, settings_file, user_folder
from core.exceptions import ConfigurationError


def test_windows_installs_outside_the_download_folder_so_paths_stay_short() -> None:
    home = Path("/Users/someone")
    assert start.environment_folder(home, windows=True) == home / ".apex-quantum" / "venv"
    assert start.environment_folder(home, windows=False) == start.ROOT / ".venv"
    # The companion never shares files with the application, which may be updated while the companion runs.
    assert start.environment_folder(home, windows=True, companion=True) == home / ".apex-quantum" / "venv-companion"
    assert start.environment_folder(home, windows=False, companion=True) == start.ROOT / ".venv-companion"


def test_it_installs_once_and_again_only_when_the_packages_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[tuple[str, ...]] = []
    results = [1, 0, 0]
    monkeypatch.setattr(start, "ROOT", tmp_path)
    monkeypatch.setattr(start, "_run", lambda *command: ran.append(command) or results.pop(0))
    packages, folder = tmp_path / "requirements.txt", tmp_path / "env"
    packages.write_text("one==1\n", encoding="utf-8")
    windows = start.os.name == "nt"

    assert not start.install(folder, windows=windows), "a failed installation must not look finished"
    assert start.install(folder, windows=windows) and len(ran) == 2
    assert start.install(folder, windows=windows) and len(ran) == 2
    packages.write_text("one==2\n", encoding="utf-8")
    assert start.install(folder, windows=windows) and len(ran) == 3
    assert ran[0][0] == str(start.interpreter(folder, windows=windows)) and ran[0][-1] == str(packages)


def test_the_companion_has_its_own_packages_and_an_open_one_is_not_replaced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ran: list[tuple[str, ...]] = []
    monkeypatch.setattr(start, "ROOT", tmp_path)
    monkeypatch.setattr(start, "_run", lambda *command: ran.append(command) or 0)
    (tmp_path / "requirements-companion.txt").write_text("one==1\n", encoding="utf-8")
    windows = start.os.name == "nt"
    assert start.install(tmp_path / "env", windows=windows, companion=True)
    assert ran[0][-1] == str(tmp_path / "requirements-companion.txt")

    def held(*_: object, **__: object) -> None:
        raise PermissionError("in use")

    monkeypatch.setattr(start.venv.EnvBuilder, "create", held)
    (tmp_path / "requirements-companion.txt").write_text("one==2\n", encoding="utf-8")
    assert not start.install(tmp_path / "env", windows=windows, companion=True)
    assert "Close the desktop companion first" in capsys.readouterr().out


def test_the_companion_stays_when_the_start_file_ends_and_says_why_it_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    module = tmp_path / "apps" / "companion"
    module.mkdir(parents=True)
    monkeypatch.setattr(start, "ROOT", tmp_path)
    monkeypatch.setattr(start, "refusal", lambda *_: "")
    windows, python = start.os.name == "nt", Path(sys.executable)
    (module / "__main__.py").write_text("print('No screen here.'); raise SystemExit(3)", encoding="utf-8")
    assert start.show_companion(python, tmp_path, windows=windows, patience=30) == 3
    assert "No screen here." in capsys.readouterr().out
    (module / "__main__.py").write_text(
        "import pathlib, time; time.sleep(3); pathlib.Path('alive').write_text('yes')", encoding="utf-8"
    )
    assert start.show_companion(python, tmp_path, windows=windows, patience=0.5) == 0
    assert "Right-click it for its menu" in capsys.readouterr().out
    deadline = time.monotonic() + 30
    while not (tmp_path / "alive").exists():
        assert time.monotonic() < deadline, "it ended together with the start file"
        time.sleep(0.1)


@pytest.mark.parametrize(("reply", "expected"), [("y", "true"), ("Yes ", "true"), ("n", "false"), ("", "false")])
def test_the_upstox_terms_are_accepted_only_by_the_person(tmp_path: Path, reply: str, expected: str) -> None:
    target = tmp_path / ".env"
    start.first_settings(target, lambda _: reply)
    assert f"{start.UPSTOX}={expected}\n" in target.read_text(encoding="utf-8")


def test_nobody_to_ask_means_no_and_an_existing_file_is_kept(tmp_path: Path) -> None:
    target = tmp_path / ".env"
    start.first_settings(target, None)
    assert f"{start.UPSTOX}=false\n" in target.read_text(encoding="utf-8")
    target.unlink()

    def nobody(_: str) -> str:
        raise EOFError

    start.first_settings(target, nobody)
    assert f"{start.UPSTOX}=false\n" in target.read_text(encoding="utf-8")
    target.write_text("APEX_PORT=9000\n", encoding="utf-8")
    start.first_settings(target, lambda _: "y")
    assert target.read_text(encoding="utf-8") == "APEX_PORT=9000\n"


def test_a_newer_download_finds_the_same_settings_and_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "Asha # Rao"  # A space and a mark that would begin a comment.
    first, second = tmp_path / "download 1", tmp_path / "download 2"
    for folder in (home, first, second):
        folder.mkdir()
    example = (start.ROOT / ".env.example").read_text(encoding="utf-8")
    seen: list[dict[str, str]] = []
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr(start, "install", lambda *_, **__: True)
    monkeypatch.setattr(start, "_run", lambda *_: seen.append(environment({})) or 0)

    def open_in(folder: Path) -> None:
        (folder / ".env.example").write_text(example, encoding="utf-8")
        monkeypatch.setattr(start, "ROOT", folder)
        monkeypatch.chdir(folder)
        assert start.main([]) == 0

    open_in(first)
    settings = home / ".apex-quantum" / ".env"
    assert seen[0]["APEX_DATA_DIR"] == (home / ".apex-quantum" / "data").as_posix()
    assert not (first / ".env").exists() and settings_file({}) == settings
    if start.os.name != "nt":
        assert settings.stat().st_mode & 0o077 == 0, "readable by the owner only"
    settings.write_text(settings.read_text(encoding="utf-8") + "APEX_PORT=9100\n", encoding="utf-8")
    open_in(second)
    assert seen[1] == {**seen[0], "APEX_PORT": "9100"}
    # A file in the folder itself wins, and the start file then leaves the other one alone.
    (second / ".env").write_text("APEX_PORT=9200\n", encoding="utf-8")
    settings.unlink()
    open_in(second)
    assert seen[2] == {"APEX_PORT": "9200"} and not settings.exists()


def test_a_folder_from_before_the_new_name_is_used_further(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.chdir(tmp_path)
    assert start.own_folder(tmp_path) == user_folder(tmp_path) == tmp_path / ".apex-quantum"
    old = tmp_path / ".jarvis-trader"
    old.mkdir()
    (old / ".env").write_text(f'JARVIS_DATA_DIR="{old.as_posix()}/data"\nJARVIS_PORT=9100\n', encoding="utf-8")
    assert start.own_folder(tmp_path) == user_folder(tmp_path) == old
    assert settings_file({}) == old / ".env"
    assert environment({}) == {"APEX_DATA_DIR": f"{old.as_posix()}/data", "APEX_PORT": "9100"}
    start.first_settings(start.own_folder(tmp_path) / ".env", lambda _: "y")
    assert "JARVIS_PORT=9100" in (old / ".env").read_text(encoding="utf-8"), "nothing in it is changed"
    (tmp_path / ".apex-quantum").mkdir()
    assert start.own_folder(tmp_path) == user_folder(tmp_path) == tmp_path / ".apex-quantum"


def test_a_part_that_windows_refuses_is_explained(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(start, "ROOT", tmp_path)
    package = tmp_path / "apps" / "api"
    package.mkdir(parents=True)
    main = package / "main.py"
    refused = "DLL load failed while importing _core: An Application Control policy has blocked this file."
    main.write_text(f"raise ImportError({refused!r})\n", encoding="utf-8")
    said = start.refusal(Path(sys.executable))
    assert f"ImportError: {refused}" in said and "Smart App Control" in said
    guide = (Path(start.__file__).parent / "docs" / "INSTALLATION.md").read_text(encoding="utf-8")
    assert "## If Windows blocks it" in guide and "If Windows blocks it" in said
    # Any other reason was already shown by the application itself.
    for other in ("raise ImportError('No module named x')\n", "raise ValueError('x')\n", "\n"):
        main.write_text(other, encoding="utf-8")
        assert start.refusal(Path(sys.executable)) == ""


def test_a_click_into_the_window_does_not_stop_it(tmp_path: Path) -> None:
    with start.clicks_ignored():  # Elsewhere, and without a window, there is nothing to change.
        pass
    if sys.platform != "win32":
        return
    script, result = tmp_path / "in_a_window.py", tmp_path / "result"
    script.write_text(
        """import ctypes, sys
sys.path.insert(0, sys.argv[1])
import start
system = ctypes.WinDLL("kernel32")
system.GetStdHandle.restype = ctypes.c_void_p
window = ctypes.c_void_p(system.GetStdHandle(-10))
def stops_after_a_click():
    mode = ctypes.c_uint32()
    assert system.GetConsoleMode(window, ctypes.byref(mode))
    return bool(mode.value & 0x40)
mode = ctypes.c_uint32()
system.GetConsoleMode(window, ctypes.byref(mode))
system.SetConsoleMode(window, mode.value | 0xC0)
seen = [stops_after_a_click()]
with start.clicks_ignored():
    seen.append(stops_after_a_click())
seen.append(stops_after_a_click())
open(sys.argv[2], "w").write(repr(seen))
""",
        encoding="utf-8",
    )
    command = [sys.executable, str(script), str(start.ROOT), str(result)]
    subprocess.run(command, check=True, timeout=60, creationflags=subprocess.CREATE_NEW_CONSOLE)
    assert result.read_text() == "[True, False, True]"


def test_a_named_settings_file_must_exist_and_a_service_needs_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ConfigurationError, match="does not exist"):
        environment({"APEX_ENV_FILE": str(tmp_path / "missing")})
    named = tmp_path / "other"
    named.write_text("APEX_PORT=1\nAPEX_HOST=a\n", encoding="utf-8")
    assert environment({"APEX_ENV_FILE": str(named), "APEX_HOST": "b"})["APEX_PORT"] == "1"
    assert environment({"APEX_ENV_FILE": str(named), "APEX_HOST": "b"})["APEX_HOST"] == "b"

    def homeless() -> Path:
        raise RuntimeError("no home")

    monkeypatch.setattr(Path, "home", homeless)
    assert environment({"APEX_PORT": "2"}) == {"APEX_PORT": "2"}


def test_the_way_back_to_a_backup_starts_the_chooser_and_not_the_server(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[tuple[str, ...]] = []
    monkeypatch.setattr(start, "install", lambda *_, **__: True)
    monkeypatch.setattr(start, "_run", lambda *command: ran.append(command) or 0)
    assert start.main(["--restore"]) == 0
    assert [command[1:] for command in ran] == [("-m", "scripts.backup", "choose")]


@pytest.mark.parametrize("file", ["start.bat", "companion.bat", "restore-backup.bat"])
def test_the_windows_files_have_windows_line_endings_and_the_repository_keeps_them(file: str) -> None:
    content = (start.ROOT / file).read_bytes()
    assert content.count(b"\n") == content.count(b"\r\n") > 10
    assert "* -text" in (start.ROOT / ".gitattributes").read_text(encoding="utf-8")


def test_opening_it_twice_or_while_another_program_has_the_port_is_explained(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    opened: list[str] = []
    monkeypatch.setattr(launcher.webbrowser, "open", lambda address: opened.append(address) or True)
    monkeypatch.setattr(launcher.uvicorn, "run", lambda *_, **__: pytest.fail("it must not start"))
    replies = {"apex": b'{"ready": true, "version": "5.0.0", "database": "ok"}', "another program": b"hello"}
    for who, reply in replies.items():

        class Site(BaseHTTPRequestHandler):
            content = reply

            def do_GET(self) -> None:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(self.content)

            def log_message(self, *args: object) -> None:
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Site) as web:
            threading.Thread(target=web.serve_forever, daemon=True).start()
            assert launcher.who_answers("127.0.0.1", web.server_port) == who
            monkeypatch.setenv("APEX_PORT", str(web.server_port))
            monkeypatch.setenv("APEX_ENV", "test")
            code = launcher.main(["--open"])
            web.shutdown()
        said = capsys.readouterr()
        if who == "apex":
            assert code == 0 and "already running" in said.out and opened == [f"http://127.0.0.1:{web.server_port}"]
        else:
            assert code == 2 and "APEX_PORT" in said.err and len(opened) == 1
        assert launcher.who_answers("127.0.0.1", web.server_port) == "nobody"


def test_a_live_connection_takes_only_small_messages(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    given: dict[str, object] = {}
    monkeypatch.setattr(launcher.uvicorn, "run", lambda _, **options: given.update(options))
    monkeypatch.setattr(launcher, "who_answers", lambda *_: "nobody")
    monkeypatch.setenv("APEX_ENV", "test")
    monkeypatch.setenv("APEX_DATA_DIR", str(tmp_path))
    assert launcher.main([]) == 0
    assert given["ws_max_size"] == 4096 and given["ws_max_queue"] == 4 and given["proxy_headers"] is False


def test_the_browser_opens_only_when_the_application_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr(launcher.webbrowser, "open", lambda address: opened.append(address) or True)

    class Ready(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200 if self.path == "/api/v1/ready" else 404)
            self.end_headers()

        def log_message(self, *args: object) -> None:
            pass

    with HTTPServer(("127.0.0.1", 0), Ready) as web:
        address = f"http://127.0.0.1:{web.server_port}"
        threading.Thread(target=web.serve_forever, daemon=True).start()
        assert launcher.open_when_ready(address, seconds=10.0)
        web.shutdown()
    assert opened == [address]
    assert not launcher.open_when_ready(address, seconds=0.5)
    assert opened == [address]
