"""Tests for host-target rtk installation overrides."""

from __future__ import annotations

import io
import stat
import tarfile
from pathlib import Path
from unittest.mock import patch

from headroom.rtk import get_rtk_path, installer


def test_get_rtk_path_finds_windows_managed_binary(tmp_path: Path) -> None:
    managed_dir = tmp_path / ".headroom" / "bin"
    managed_dir.mkdir(parents=True)
    managed_path = managed_dir / "rtk.exe"
    managed_path.write_bytes(b"binary")

    with patch("headroom.rtk.RTK_BIN_DIR", managed_dir):
        with patch("headroom.rtk.RTK_BIN_PATH", managed_dir / "rtk"):
            with patch("headroom.rtk.shutil.which", return_value=None):
                assert get_rtk_path() == managed_path


def test_get_target_triple_uses_override(monkeypatch) -> None:
    monkeypatch.setenv("HEADROOM_RTK_TARGET", "x86_64-pc-windows-msvc")
    assert installer._get_target_triple() == "x86_64-pc-windows-msvc"


def test_download_rtk_skips_verify_for_non_native_target(monkeypatch, tmp_path: Path) -> None:
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w:gz") as tf:
        info = tarfile.TarInfo(name="rtk")
        payload = b"fake-binary"
        info.size = len(payload)
        tf.addfile(info, io.BytesIO(payload))
    archive_bytes = archive.getvalue()

    class _Response:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def read(self) -> bytes:
            return archive_bytes

    monkeypatch.setenv("HEADROOM_RTK_TARGET", "x86_64-apple-darwin")

    with patch.object(installer, "RTK_BIN_DIR", tmp_path):
        with patch.object(installer, "urlopen", return_value=_Response()):
            with patch.object(installer.subprocess, "run") as subprocess_run:
                installed_path = installer.download_rtk("v0.42.4")

    assert installed_path == tmp_path / "rtk"
    assert installed_path.exists()
    subprocess_run.assert_not_called()


def test_patch_settings_json_rtk_path_replaces_bare_rtk(tmp_path: Path) -> None:
    """Bare ``rtk`` hook commands in settings.json are rewritten to the absolute path."""
    settings = tmp_path / "settings.json"
    settings.write_text(
        """{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Bash",
        "hooks": [{"type": "command", "command": "rtk hook claude"}]
      }
    ]
  }
}
""",
        encoding="utf-8",
    )
    rtk_path = tmp_path / ".headroom" / "bin" / "rtk"

    patched = installer._patch_settings_json_rtk_path(rtk_path, settings_path=settings)

    assert patched is True
    import json

    data = json.loads(settings.read_text())
    cmd = data["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    assert str(rtk_path) in cmd
    assert not cmd.startswith("rtk ")


def test_patch_settings_json_rtk_path_leaves_absolute_path_untouched(tmp_path: Path) -> None:
    """Hook commands that already use an absolute path are not modified."""
    rtk_path = tmp_path / ".headroom" / "bin" / "rtk"
    original_cmd = f"{rtk_path} hook claude"
    settings = tmp_path / "settings.json"
    settings.write_text(
        f'{{"hooks": {{"PreToolUse": [{{"matcher": "Bash", "hooks": [{{"type": "command", "command": "{original_cmd}"}}]}}]}}}}',
        encoding="utf-8",
    )

    patched = installer._patch_settings_json_rtk_path(rtk_path, settings_path=settings)

    assert patched is False
    import json

    data = json.loads(settings.read_text())
    assert data["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == original_cmd


def test_patch_settings_json_rtk_path_no_op_when_file_missing(tmp_path: Path) -> None:
    """Missing settings.json is handled gracefully — returns False, no error."""
    rtk_path = tmp_path / "rtk"
    missing = tmp_path / "nonexistent" / "settings.json"

    assert installer._patch_settings_json_rtk_path(rtk_path, settings_path=missing) is False


def test_register_claude_hooks_survives_forked_daemon(tmp_path: Path) -> None:
    """rtk init that exits fast but leaves a child holding stdout must not hang.

    Regression: capturing through pipes made subprocess.run drain until EOF,
    which a lingering grandchild deferred past the 10s timeout even though the
    hooks were already registered. Output now goes to a temp file, so we wait
    only on the direct child.
    """
    fake_rtk = tmp_path / "rtk"
    fake_rtk.write_text("#!/bin/bash\n( sleep 30 ) &\necho done\nexit 0\n")
    fake_rtk.chmod(fake_rtk.stat().st_mode | stat.S_IEXEC)

    assert installer.register_claude_hooks(fake_rtk) is True
