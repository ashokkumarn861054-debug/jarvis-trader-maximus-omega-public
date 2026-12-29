"""The one-click start file."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from pathlib import Path

import pytest

import start
from apps.api import __main__ as launcher


def test_windows_installs_outside_the_download_folder_so_paths_stay_short() -> None:
    home = Path("/Users/someone")
    assert start.environment_folder(home, windows=True) == home / ".jarvis-trader" / "venv"
    assert start.environment_folder(home, windows=False) == start.ROOT / ".venv"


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
    target.write_text("JARVIS_PORT=9000\n", encoding="utf-8")
    start.first_settings(target, lambda _: "y")
    assert target.read_text(encoding="utf-8") == "JARVIS_PORT=9000\n"


def test_the_windows_file_has_windows_line_endings_and_the_repository_keeps_them() -> None:
    content = (start.ROOT / "start.bat").read_bytes()
    assert content.count(b"\n") == content.count(b"\r\n") > 10
    assert "* -text" in (start.ROOT / ".gitattributes").read_text(encoding="utf-8")


def test_opening_it_twice_or_while_another_program_has_the_port_is_explained(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    opened: list[str] = []
    monkeypatch.setattr(launcher.webbrowser, "open", lambda address: opened.append(address) or True)
    monkeypatch.setattr(launcher.uvicorn, "run", lambda *_, **__: pytest.fail("it must not start"))
    replies = {"jarvis": b'{"ready": true, "version": "4.4.0", "database": "ok"}', "another program": b"hello"}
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
            monkeypatch.setenv("JARVIS_PORT", str(web.server_port))
            monkeypatch.setenv("JARVIS_ENV", "test")
            code = launcher.main(["--open"])
            web.shutdown()
        said = capsys.readouterr()
        if who == "jarvis":
            assert code == 0 and "already running" in said.out and opened == [f"http://127.0.0.1:{web.server_port}"]
        else:
            assert code == 2 and "JARVIS_PORT" in said.err and len(opened) == 1
        assert launcher.who_answers("127.0.0.1", web.server_port) == "nobody"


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
