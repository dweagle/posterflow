from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace
import io
import threading
import pytest
from loguru import logger

from services.rclone import SIDE_BY_SIDE_FILES, RcloneService, _file_stats, google_token_problem
from core.config import Settings, settings
from core.job_cancel import JobCancelled
from core.logging import LogTags, log_info


def test_rclone_service_creates_minimal_config(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "config_dir", tmp_path)

    service = RcloneService()

    config_path = tmp_path / "rclone.conf"
    assert service.config_path == config_path
    assert config_path.exists()
    content = config_path.read_text()
    assert "[gdrive]" in content
    assert "type = drive" in content



def test_list_files_returns_items_on_success(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "config_dir", tmp_path)
    monkeypatch.setattr("services.rclone.shutil.which", lambda _binary: "/usr/bin/rclone")
    service = RcloneService()
    monkeypatch.setattr(service, "_get_credentials", lambda: ("id", "secret", '{"token":"abc"}', None))

    fake_result = SimpleNamespace(returncode=0, stdout='[{"Name":"one.jpg"}]', stderr="")
    monkeypatch.setattr("services.rclone.subprocess.run", lambda *args, **kwargs: fake_result)

    files = service.list_files("drive-123")
    assert isinstance(files, list)
    assert files[0]["Name"] == "one.jpg"



def test_sync_folder_restricts_to_poster_filetypes_and_size(monkeypatch, tmp_path):
    """sync_folder must constrain the download to poster/PSD file types and a max
    file size so a shared Drive cannot push arbitrary or oversized files to disk."""
    from services.rclone import JUNK_FILTER_ARGS, SYNC_INCLUDE_REGEX, SYNC_MAX_FILE_SIZE

    monkeypatch.setattr(settings, "config_dir", tmp_path)
    monkeypatch.setattr("services.rclone.shutil.which", lambda _binary: "/usr/bin/rclone")
    service = RcloneService()
    monkeypatch.setattr(service, "_get_credentials", lambda: ("id", "secret", '{"token":"abc"}', None))
    monkeypatch.setattr(service, "_sync_refreshed_token_to_db", lambda _original: None)

    captured = {}

    class _FakeProcess:
        stdout = iter([])
        returncode = 0

        def wait(self):
            return None

    def _fake_popen(args, **_kwargs):
        captured["args"] = args
        return _FakeProcess()

    monkeypatch.setattr("services.rclone.subprocess.Popen", _fake_popen)

    result = service.sync_folder("drive-123", tmp_path / "local")
    assert result["success"] is True

    args = captured["args"]
    # One ordered --filter chain: junk excludes first (rclone is first-match-wins, and a
    # plain --include would outrank them), then the image include, then drop the rest.
    filter_rules = [args[i + 1] for i, flag in enumerate(args) if flag == "--filter"]
    junk_rules = [JUNK_FILTER_ARGS[i] for i in range(1, len(JUNK_FILTER_ARGS), 2)]
    assert filter_rules == junk_rules + [f"+ {SYNC_INCLUDE_REGEX}", "- **"]
    assert "- @eaDir/**" in junk_rules, "Synology thumbnail folders are image files; they must be excluded by name"
    assert "--include" not in args, "--include would be compiled ahead of the junk excludes"
    assert "--max-size" in args
    assert args[args.index("--max-size") + 1] == SYNC_MAX_FILE_SIZE
    # The regex is case-insensitive and ends each allowed extension at the path end.
    assert SYNC_INCLUDE_REGEX == r"{{(?i).*\.(jpg|jpeg|png|webp|psd)$}}"
    assert SYNC_MAX_FILE_SIZE == "250M"


def test_sync_folder_excludes_requested_subfolders_before_the_include(monkeypatch, tmp_path):
    """A drive syncing only some of its subfolders (e.g. artwork types) must exclude the rest
    ahead of the '+' include — rclone is first-match-wins, so a later exclude never fires."""
    from services.rclone import JUNK_FILTER_ARGS, SYNC_INCLUDE_REGEX

    monkeypatch.setattr(settings, "config_dir", tmp_path)
    monkeypatch.setattr("services.rclone.shutil.which", lambda _binary: "/usr/bin/rclone")
    service = RcloneService()
    monkeypatch.setattr(service, "_get_credentials", lambda: ("id", "secret", '{"token":"abc"}', None))
    monkeypatch.setattr(service, "_sync_refreshed_token_to_db", lambda _original: None)

    captured = {}

    class _FakeProcess:
        stdout = iter([])
        returncode = 0

        def wait(self):
            return None

    monkeypatch.setattr("services.rclone.subprocess.Popen", lambda args, **_kw: (captured.update(args=args), _FakeProcess())[1])

    result = service.sync_folder("drive-123", tmp_path / "local", exclude_dirs=["backgrounds", "squareart"])
    assert result["success"] is True

    args = captured["args"]
    filter_rules = [args[i + 1] for i, flag in enumerate(args) if flag == "--filter"]
    junk_rules = [JUNK_FILTER_ARGS[i] for i in range(1, len(JUNK_FILTER_ARGS), 2)]
    assert filter_rules == junk_rules + ["- /backgrounds/**", "- /squareart/**", f"+ {SYNC_INCLUDE_REGEX}", "- **"]
    # Excluded paths are invisible to the transfer, so local copies must not be pruned here.
    assert "--delete-excluded" not in args


def test_sync_folder_rejects_malformed_exclude_dirs(monkeypatch, tmp_path):
    """Exclude names go straight into a filter rule, so anything path-like is refused."""
    monkeypatch.setattr(settings, "config_dir", tmp_path)
    monkeypatch.setattr("services.rclone.shutil.which", lambda _binary: "/usr/bin/rclone")
    service = RcloneService()

    for bad in ("../escape", "nested/dir", "", "with\nnewline"):
        with pytest.raises(ValueError):
            service._dir_exclude_filter_args([bad])

    assert service._dir_exclude_filter_args(None) == ()
    assert service._dir_exclude_filter_args(["logos"]) == ("--filter", "- /logos/**")


def test_upload_folder_excludes_junk_and_prunes_it_only_in_mirror_mode(monkeypatch, tmp_path):
    """Synology/QNAP/OS metadata never uploads, and a mirror sync also deletes junk that
    reached the drive before these filters existed. Copy mode must never delete anything."""
    from services.rclone import JUNK_FILTER_ARGS

    monkeypatch.setattr(settings, "config_dir", tmp_path)
    monkeypatch.setattr("services.rclone.shutil.which", lambda _binary: "/usr/bin/rclone")
    service = RcloneService()
    monkeypatch.setattr(service, "_get_credentials", lambda: ("id", "secret", '{"token":"abc"}', None))

    src = tmp_path / "src"
    src.mkdir()
    (src / "poster.jpg").write_text("x")

    captured = {}

    def _fake_popen(args, **_kwargs):
        captured["args"] = args
        proc = SimpleNamespace(stdout=io.StringIO("INFO  : poster.jpg: Copied (new)\n"), returncode=0)
        proc.wait = lambda: None
        return proc

    monkeypatch.setattr("services.rclone.subprocess.Popen", _fake_popen)

    junk_rules = [JUNK_FILTER_ARGS[i] for i in range(1, len(JUNK_FILTER_ARGS), 2)]

    assert service.upload_folder(src, "drive-123", mode="sync")["success"] is True
    sync_args = captured["args"]
    assert [sync_args[i + 1] for i, flag in enumerate(sync_args) if flag == "--filter"] == junk_rules
    assert "--delete-excluded" in sync_args

    assert service.upload_folder(src, "drive-123", mode="copy")["success"] is True
    copy_args = captured["args"]
    assert [copy_args[i + 1] for i, flag in enumerate(copy_args) if flag == "--filter"] == junk_rules
    assert "--delete-excluded" not in copy_args


# ---------------------------------------------------------------------------
# _build_remote_root_path — injection-prevention validation
# ---------------------------------------------------------------------------

class TestBuildRemoteRootPath:
    def _service(self, monkeypatch, tmp_path):
        monkeypatch.setattr(settings, "config_dir", tmp_path)
        return RcloneService()

    def test_valid_alphanumeric_id(self, monkeypatch, tmp_path):
        svc = self._service(monkeypatch, tmp_path)
        result = svc._build_remote_root_path("AbCdEf123")
        assert result == "gdrive,root_folder_id=AbCdEf123:"

    def test_valid_id_with_hyphens_and_underscores(self, monkeypatch, tmp_path):
        svc = self._service(monkeypatch, tmp_path)
        result = svc._build_remote_root_path("drive_id-123_XYZ")
        assert result == "gdrive,root_folder_id=drive_id-123_XYZ:"

    @pytest.mark.parametrize("bad_id", [
        "",
        "  ",
        "../../../etc",
        "id with spaces",
        "id;rm -rf /",
        "id\x00null",
        "id\nnewline",
        "id$(injection)",
    ])
    def test_rejects_invalid_drive_ids(self, monkeypatch, tmp_path, bad_id):
        svc = self._service(monkeypatch, tmp_path)
        with pytest.raises(ValueError, match="Invalid drive_id format"):
            svc._build_remote_root_path(bad_id)


# ---------------------------------------------------------------------------
# _sanitize_remote_relative_path — traversal and control character rejection
# ---------------------------------------------------------------------------

class TestSanitizeRemoteRelativePath:
    def _service(self, monkeypatch, tmp_path):
        monkeypatch.setattr(settings, "config_dir", tmp_path)
        return RcloneService()

    def test_clean_relative_path_unchanged(self, monkeypatch, tmp_path):
        svc = self._service(monkeypatch, tmp_path)
        assert svc._sanitize_remote_relative_path("Movies/2024") == "Movies/2024"

    def test_leading_slash_stripped(self, monkeypatch, tmp_path):
        svc = self._service(monkeypatch, tmp_path)
        assert svc._sanitize_remote_relative_path("/Movies/2024") == "Movies/2024"

    def test_empty_path_returns_empty(self, monkeypatch, tmp_path):
        svc = self._service(monkeypatch, tmp_path)
        assert svc._sanitize_remote_relative_path("") == ""

    def test_dot_segments_removed(self, monkeypatch, tmp_path):
        svc = self._service(monkeypatch, tmp_path)
        assert svc._sanitize_remote_relative_path("Movies/./2024") == "Movies/2024"

    @pytest.mark.parametrize("traversal", [
        "../etc/passwd",
        "Movies/../../../etc",
        "a/b/../../../c",
        "..",
    ])
    def test_rejects_path_traversal(self, monkeypatch, tmp_path, traversal):
        svc = self._service(monkeypatch, tmp_path)
        with pytest.raises(ValueError, match="Path traversal"):
            svc._sanitize_remote_relative_path(traversal)

    @pytest.mark.parametrize("bad_path", [
        "path\x00null",
        "path\nnewline",
        "path\rcarriage",
    ])
    def test_rejects_control_characters(self, monkeypatch, tmp_path, bad_path):
        svc = self._service(monkeypatch, tmp_path)
        with pytest.raises(ValueError, match="Invalid remote path characters"):
            svc._sanitize_remote_relative_path(bad_path)


# ---------------------------------------------------------------------------
# sync_folder — output parsing and result shape
# ---------------------------------------------------------------------------

class TestSyncFolder:
    def _service(self, monkeypatch, tmp_path):
        monkeypatch.setattr(settings, "config_dir", tmp_path)
        monkeypatch.setattr("services.rclone.shutil.which", lambda _: "/usr/bin/rclone")
        svc = RcloneService()
        monkeypatch.setattr(svc, "_get_credentials", lambda: ("id", "secret", '{"token":"abc"}', None))
        return svc

    def _make_popen(self, monkeypatch, output_lines, returncode=0):
        """Patch subprocess.Popen to yield fake rclone output."""
        _rc = returncode

        def _fake_popen(*args, **kwargs):
            proc = SimpleNamespace(
                stdout=io.StringIO("\n".join(output_lines) + "\n"),
                returncode=_rc,
            )
            proc.wait = lambda: None
            return proc

        monkeypatch.setattr("services.rclone.subprocess.Popen", _fake_popen)

    def test_returns_success_true_on_zero_exit(self, monkeypatch, tmp_path):
        svc = self._service(monkeypatch, tmp_path)
        self._make_popen(monkeypatch, ["There was nothing to transfer"], returncode=0)
        result = svc.sync_folder("drive-123", tmp_path / "dest")
        assert result["success"] is True

    def test_returns_success_false_on_nonzero_exit(self, monkeypatch, tmp_path):
        svc = self._service(monkeypatch, tmp_path)
        self._make_popen(monkeypatch, ["ERROR : something went wrong"], returncode=1)
        result = svc.sync_folder("drive-123", tmp_path / "dest")
        assert result["success"] is False

    def test_files_transferred_counted_from_output(self, monkeypatch, tmp_path):
        svc = self._service(monkeypatch, tmp_path)
        # Simulate rclone INFO lines for two copied files and a stats Transferred line
        output = [
            "2024/01/01 00:00:00 INFO  : poster1.jpg: Copied (new)",
            "2024/01/01 00:00:01 INFO  : poster2.jpg: Copied (new)",
            "Transferred:            2 / 2, 100%",
        ]
        self._make_popen(monkeypatch, output, returncode=0)
        result = svc.sync_folder("drive-123", tmp_path / "dest")
        assert result["success"] is True
        assert result["files_transferred"] >= 2

    def test_returns_error_when_no_rclone_binary(self, monkeypatch, tmp_path):
        monkeypatch.setattr(settings, "config_dir", tmp_path)
        monkeypatch.setattr("services.rclone.shutil.which", lambda _: None)
        svc = RcloneService()
        result = svc.sync_folder("drive-123", tmp_path / "dest")
        assert result["success"] is False
        assert "rclone" in result.get("error", "").lower()

    def test_returns_error_when_credentials_missing(self, monkeypatch, tmp_path):
        svc = self._service(monkeypatch, tmp_path)
        monkeypatch.setattr(svc, "_get_credentials", lambda: (None, None, None, None))
        result = svc.sync_folder("drive-123", tmp_path / "dest")
        assert result["success"] is False
        assert "credentials" in result.get("error", "").lower()

    def test_progress_callback_invoked(self, monkeypatch, tmp_path):
        svc = self._service(monkeypatch, tmp_path)
        output = [
            "2024/01/01 00:00:00 INFO  : poster1.jpg: Copied (new)",
        ]
        self._make_popen(monkeypatch, output, returncode=0)

        calls = []
        svc.sync_folder("drive-123", tmp_path / "dest", progress_callback=lambda *a: calls.append(a))
        assert len(calls) > 0

    def _command(self, monkeypatch, svc, tmp_path, **limits):
        commands = []

        def _fake_popen(cmd, *args, **kwargs):
            commands.append(cmd)
            proc = SimpleNamespace(stdout=io.StringIO("There was nothing to transfer\n"), returncode=0)
            proc.wait = lambda: None
            return proc

        monkeypatch.setattr("services.rclone.subprocess.Popen", _fake_popen)
        svc.sync_folder("drive-123", tmp_path / "dest", **limits)
        return commands[0]

    def test_a_sync_takes_the_whole_rate_unless_given_a_share(self, monkeypatch, tmp_path):
        svc = self._service(monkeypatch, tmp_path)
        monkeypatch.setattr(settings, "rclone_tps_limit", 10)

        assert "--tpslimit=10" in self._command(monkeypatch, svc, tmp_path)
        assert "--tpslimit=2.5" in self._command(monkeypatch, svc, tmp_path, tps_limit=2.5)

    def _stepping_aside(self, monkeypatch, lines):
        """rclone output that goes on after a stop is asked for, as the real one's does while it exits."""
        stops = []
        proc = SimpleNamespace(stdout=io.StringIO("\n".join(lines) + "\n"), returncode=-15)
        proc.wait = lambda: None
        proc.terminate = lambda: stops.append("terminate")
        proc.kill = lambda: stops.append("kill")
        monkeypatch.setattr("services.rclone.subprocess.Popen", lambda *a, **k: proc)
        return stops

    def test_a_sync_with_a_lot_to_fetch_steps_aside(self, monkeypatch, tmp_path):
        svc = self._service(monkeypatch, tmp_path)
        stops = self._stepping_aside(monkeypatch, [
            "2024/01/01 00:00:00 INFO  : poster1.jpg: Copied (new)",
            "Transferred:            1 / 212, 0%",
            "2024/01/01 00:00:01 INFO  : poster2.jpg: Copied (new)",
            "2024/01/01 00:00:01 INFO  : poster3.jpg.1a2b3c4d.partial: Removing failed copy",
            "Transferred:            2 / 212, 1%",
        ])
        lines: list[str] = []
        sink = logger.add(lines.append, level="INFO", format="{message}")
        try:
            result = svc.sync_folder("drive-123", tmp_path / "dest", progress_callback=lambda *a: None, defer_above=50)
        finally:
            logger.remove(sink)

        assert result == {"success": False, "files_transferred": 2, "deferred": True}
        assert stops == ["terminate"]
        # the file fetched while rclone was stopping is in the log like any other
        assert sum("Copied (new)" in line for line in lines) == 2
        assert any("211 files left to download: waiting for the other drives to finish" in line for line in lines)

    @pytest.mark.parametrize("stats, fetched", [("0 / 50, 0%", 0), ("150 / 200, 75%", 150)])
    def test_a_sync_with_little_left_to_fetch_does_not_step_aside(self, monkeypatch, tmp_path, stats, fetched):
        svc = self._service(monkeypatch, tmp_path)
        self._make_popen(monkeypatch, [f"Transferred:           {stats}"], returncode=0)

        result = svc.sync_folder("drive-123", tmp_path / "dest", defer_above=50)

        assert result == {"success": True, "files_transferred": fetched}

    def test_google_rejecting_the_token_is_an_auth_failure(self, monkeypatch, tmp_path):
        svc = self._service(monkeypatch, tmp_path)
        self._make_popen(monkeypatch, [
            "2026/10/04 22:49:36 ERROR : Attempt 3/3 failed with 1 errors and: couldn't fetch token: invalid_grant: maybe token expired?",
            "2026/10/04 22:49:36 NOTICE: Failed to sync: couldn't list directory: couldn't fetch token: invalid_grant: maybe token expired?",
        ], returncode=1)
        result = svc.sync_folder("drive-123", tmp_path / "dest")
        assert result["success"] is False
        assert result["auth_failed"] is True
        assert "invalid_grant" in result["error"]

    def test_ordinary_failure_is_not_an_auth_failure(self, monkeypatch, tmp_path):
        svc = self._service(monkeypatch, tmp_path)
        self._make_popen(monkeypatch, ["2026/10/04 22:49:36 ERROR : poster.jpg: Failed to copy: disk full"], returncode=1)
        result = svc.sync_folder("drive-123", tmp_path / "dest")
        assert result["success"] is False
        assert not result.get("auth_failed")
        assert result["error"] == "poster.jpg: Failed to copy: disk full"

    def test_unparseable_token_fails_before_rclone_starts(self, monkeypatch, tmp_path):
        svc = self._service(monkeypatch, tmp_path)
        monkeypatch.setattr(svc, "_get_credentials", lambda: ("id", "secret", "1//0bareRefreshToken", None))
        monkeypatch.setattr("services.rclone.subprocess.Popen", lambda *a, **k: pytest.fail("rclone must not start"))
        result = svc.sync_folder("drive-123", tmp_path / "dest")
        assert result["success"] is False
        assert result["auth_failed"] is True
        assert "not valid JSON" in result["error"]

    def test_failure_log_names_the_reason_instead_of_the_output_tail(self, monkeypatch, tmp_path):
        svc = self._service(monkeypatch, tmp_path)
        errors = []
        monkeypatch.setattr("services.rclone.log_error", lambda tag, message, **_context: errors.append(message))
        self._make_popen(monkeypatch, [
            "2026/10/03 12:31:16 INFO  : Starting transaction limiter: max 10 transactions/s with burst 1",
            '2026/10/03 12:31:16 CRITICAL: Failed to create file system for "gdrive,root_folder_id=abc:": drive: failed when making oauth client: bad token',
        ], returncode=1)
        result = svc.sync_folder("drive-123", tmp_path / "dest")
        assert errors[0] == (
            "Failed: 'drive-123' - Failed to create file system for \"gdrive,root_folder_id=abc:\": "
            "drive: failed when making oauth client: bad token"
        )
        assert result["auth_failed"] is True

    def test_sync_drops_a_silent_connection_after_a_minute(self, monkeypatch, tmp_path):
        svc = self._service(monkeypatch, tmp_path)
        captured = {}

        def _fake_popen(args, **_kwargs):
            captured["args"] = args
            return SimpleNamespace(stdout=iter([]), returncode=0, wait=lambda: None)

        monkeypatch.setattr("services.rclone.subprocess.Popen", _fake_popen)
        svc.sync_folder("drive-123", tmp_path / "dest")
        args = captured["args"]
        assert args[args.index("--timeout") + 1] == "60s"

    def _waiting_lines(self, monkeypatch, tmp_path, blocks):
        """Run a sync over stats blocks one second apart; return its waiting lines."""
        svc = self._service(monkeypatch, tmp_path)
        clock = SimpleNamespace(now=0.0)
        monkeypatch.setattr("services.rclone.time", SimpleNamespace(monotonic=lambda: clock.now))

        def _output():
            for block in blocks:
                clock.now += 1
                yield from (f"{line}\n" for line in block)

        monkeypatch.setattr(
            "services.rclone.subprocess.Popen",
            lambda *_args, **_kwargs: SimpleNamespace(stdout=_output(), returncode=0, wait=lambda: None),
        )
        infos = []
        monkeypatch.setattr("services.rclone.log_info", lambda tag, message, **_context: infos.append(message.strip()))
        svc.sync_folder("drive-123", tmp_path / "dest")
        return [message for message in infos if message.startswith("Waiting")]

    @staticmethod
    def _stats_block(moved, speed, done):
        """One rclone 1.76 stats block, as printed while a transfer is in flight."""
        return [
            "2026/12/16 00:31:59 NOTICE: ",
            f"Transferred:   \t    {moved} / 4.168 MiB, 97%, {speed}, ETA 0s",
            "Checks:                 0 / 0, -, Listed 19",
            f"Transferred:           {done} / 19, 95%",
            "Elapsed time:         3.0s",
            "Transferring:",
            f" * Monster Ships (2019) - Season 1.jpg: 42% / 224.609 KiB, {speed}, 1s",
            "",
        ]

    def test_stalled_download_says_it_is_waiting(self, monkeypatch, tmp_path):
        # the speed keeps falling during a stall, so it must not count as progress
        stalled = [self._stats_block("4.042 MiB", f"{900 - second}.5 KiB/s", 18) for second in range(50)]
        finished = [
            ["2026/12/16 00:32:52 INFO  : Monster Ships (2019) - Season 1.jpg: Copied (new)"],
            self._stats_block("4.168 MiB", "80.1 KiB/s", 19),
        ]
        still_done = [self._stats_block("4.168 MiB", "80.1 KiB/s", 19) for _ in range(5)]

        assert self._waiting_lines(monkeypatch, tmp_path, stalled + finished + still_done) == [
            "Waiting on Google Drive, no data for 15s (18 of 19 files downloaded)",
            "Waiting on Google Drive, no data for 30s (18 of 19 files downloaded)",
            "Waiting on Google Drive, no data for 45s (18 of 19 files downloaded)",
        ]

    def test_wait_past_a_minute_reads_in_minutes(self, monkeypatch, tmp_path):
        stalled = [self._stats_block("4.042 MiB", "0 B/s", 18) for _ in range(80)]
        assert self._waiting_lines(monkeypatch, tmp_path, stalled)[3:] == [
            "Waiting on Google Drive, no data for 1m0s (18 of 19 files downloaded)",
            "Waiting on Google Drive, no data for 1m15s (18 of 19 files downloaded)",
        ]

    def test_slow_large_download_is_not_called_waiting(self, monkeypatch, tmp_path):
        moving = [self._stats_block(f"{second}.5 MiB", "1.0 MiB/s", 18) for second in range(60)]
        assert self._waiting_lines(monkeypatch, tmp_path, moving) == []

    def test_silence_before_any_transfer_is_named_without_counts(self, monkeypatch, tmp_path):
        listing = [[
            "2026/12/16 00:31:57 NOTICE: ",
            "Transferred:   \t          0 B / 0 B, -, 0 B/s, ETA -",
            "Elapsed time:         1.0s",
            "",
        ] for _ in range(20)]
        assert self._waiting_lines(monkeypatch, tmp_path, listing) == ["Waiting on Google Drive, no answer for 15s"]

    def _finished_sync(self, monkeypatch, tmp_path, output):
        """Run a sync over rclone output; return its result, its Completed line and its progress calls."""
        svc = self._service(monkeypatch, tmp_path)
        done = []
        monkeypatch.setattr("services.rclone.log_success", lambda tag, message, **_context: done.append(message.strip()))
        self._make_popen(monkeypatch, output)
        calls = []
        result = svc.sync_folder("drive-123", tmp_path / "dest", progress_callback=lambda *a: calls.append(a))
        return result, done, calls

    def test_whole_number_byte_total_is_not_a_file_count(self, monkeypatch, tmp_path):
        # until a first file finishes, rclone's byte total is a whole number of KiB
        result, done, calls = self._finished_sync(monkeypatch, tmp_path, [
            "2026/12/15 19:19:26 NOTICE: ",
            "Transferred:   \t       96 KiB / 1.844 MiB, 5%, 0 B/s, ETA -",
            "Checks:               897 / 897, 100%, Listed 1799",
            "Transferred:            0 / 5, 0%",
            "Elapsed time:         4.0s",
            *(f"2026/12/15 19:19:27 INFO  : poster{number}.jpg: Copied (new)" for number in range(5)),
            "2026/12/15 19:19:27 NOTICE: ",
            "Transferred:   \t    1.844 MiB / 1.844 MiB, 100%, 461.2 KiB/s, ETA 0s",
            "Checks:               897 / 897, 100%, Listed 1799",
            "Transferred:            5 / 5, 100%",
            "Elapsed time:         5.4s",
        ])
        assert result["files_transferred"] == 5
        assert done == ["Completed: 5 files downloaded (1.844 MiB), 897 already up to date in 5.4s"]
        assert max(call[2] for call in calls) == 5

    def test_first_sync_into_an_empty_folder_calls_nothing_up_to_date(self, monkeypatch, tmp_path):
        result, done, calls = self._finished_sync(monkeypatch, tmp_path, [
            "2026/12/16 00:50:52 NOTICE: ",
            "Transferred:   \t      160 KiB / 1.844 MiB, 8%, 0 B/s, ETA -",
            "Checks:                 0 / 0, -, Listed 5",
            "Transferred:            0 / 5, 0%",
            "Elapsed time:         1.0s",
            *(f"2026/12/16 00:51:05 INFO  : poster{number}.jpg: Copied (new)" for number in range(5)),
            "2026/12/16 00:51:05 NOTICE: ",
            "Transferred:   \t    1.844 MiB / 1.844 MiB, 100%, 154.098 KiB/s, ETA 0s",
            "Checks:                 0 / 0, -, Listed 5",
            "Transferred:            5 / 5, 100%",
            "Elapsed time:        13.7s",
        ])
        assert result["files_transferred"] == 5
        assert done == ["Completed: 5 files downloaded (1.844 MiB) in 13.7s"]
        assert any(call[0] == "Listing remote and local files..." for call in calls)

    @pytest.mark.parametrize("line, expected", [
        ("Transferred:            0 / 5, 0%", (0, 5)),
        ("Transferred:            5 / 5, 100%\n", (5, 5)),
        ("Transferred:            0 / 0, -", (0, 0)),
        ("Transferred:   \t       96 KiB / 1.844 MiB, 5%, 0 B/s, ETA -", None),
        ("Transferred:   \t          0 B / 0 B, -, 0 B/s, ETA -", None),
        ("Transferred:   \t    1.844 MiB / 1.844 MiB, 100%, 461.2 KiB/s, ETA 0s", None),
        ("Transferred:   \t        512 / 1024 Bytes, 50%, 128 Bytes/s, ETA 4s", None),
        ("Checks:               897 / 897, 100%, Listed 1799", None),
    ])
    def test_only_the_file_count_line_gives_file_counts(self, line, expected):
        assert _file_stats(line) == expected


# ---------------------------------------------------------------------------
# sync_multiple_folders — per-drive results and stopping on refused credentials
# ---------------------------------------------------------------------------

class TestSyncMultipleFolders:
    def _service(self, monkeypatch, tmp_path):
        monkeypatch.setattr(settings, "config_dir", tmp_path)
        monkeypatch.setattr("services.rclone.shutil.which", lambda _: "/usr/bin/rclone")
        return RcloneService()

    def _tasks(self, tmp_path, count):
        return [
            {"drive_id": f"drive-{i}", "drive_name": f"Drive {i}", "local_folder": tmp_path / f"d{i}", "task_index": i}
            for i in range(count)
        ]

    def test_each_drive_keeps_its_own_outcome(self, monkeypatch, tmp_path):
        svc = self._service(monkeypatch, tmp_path)
        outcomes = {
            "drive-0": {"success": True, "files_transferred": 3},
            "drive-1": {"success": False, "files_transferred": 0, "error": "boom"},
        }
        monkeypatch.setattr(svc, "sync_folder", lambda drive_id, *_a, **_k: outcomes[drive_id])

        results = svc.sync_multiple_folders(self._tasks(tmp_path, 2))

        assert results["drive-0"]["success"] is True
        assert results["drive-0"]["files_transferred"] == 3
        assert results["drive-1"]["success"] is False

    def test_refused_credentials_stop_the_batch_after_one_drive(self, monkeypatch, tmp_path):
        svc = self._service(monkeypatch, tmp_path)
        calls = []

        def _sync_folder(drive_id, *_a, **_k):
            calls.append(drive_id)
            return {"success": False, "files_transferred": 0, "error": "Google rejected the token", "auth_failed": True}

        monkeypatch.setattr(svc, "sync_folder", _sync_folder)

        results = svc.sync_multiple_folders(self._tasks(tmp_path, 3))

        assert calls == ["drive-0"]
        assert [r["success"] for r in results.values()] == [False, False, False]
        assert results["drive-1"]["skipped"] is True
        assert results["drive-2"]["error"] == "Google rejected the token"

    def test_drives_side_by_side_share_the_rate(self, monkeypatch, tmp_path):
        svc = self._service(monkeypatch, tmp_path)
        monkeypatch.setattr(settings, "rclone_tps_limit", 24)
        together = threading.Barrier(3, timeout=5)
        limits = []

        def _sync_folder(drive_id, *_a, **kwargs):
            together.wait()  # passes only when three drives are syncing at once
            limits.append((kwargs.get("tps_limit"), kwargs.get("defer_above")))
            return {"success": True, "files_transferred": 0}

        monkeypatch.setattr(svc, "sync_folder", _sync_folder)

        results = svc.sync_multiple_folders(self._tasks(tmp_path, 3), max_workers=8)

        assert limits == [(8.0, SIDE_BY_SIDE_FILES)] * 3
        assert all(r["success"] for r in results.values())

    def test_one_drive_at_a_time_keeps_the_whole_rate(self, monkeypatch, tmp_path):
        svc = self._service(monkeypatch, tmp_path)
        limits = []
        monkeypatch.setattr(svc, "sync_folder", lambda drive_id, *_a, **kwargs: limits.append(kwargs) or {"success": True, "files_transferred": 0})

        svc.sync_multiple_folders(self._tasks(tmp_path, 3), max_workers=1)
        svc.sync_multiple_folders(self._tasks(tmp_path, 1), max_workers=4)

        assert all("tps_limit" not in kwargs and "defer_above" not in kwargs for kwargs in limits)

    def test_a_drive_that_stepped_aside_syncs_alone_afterwards(self, monkeypatch, tmp_path):
        svc = self._service(monkeypatch, tmp_path)
        calls, reports = [], []
        side_by_side_over = threading.Event()

        def _sync_folder(drive_id, *_a, **kwargs):
            alone = "defer_above" not in kwargs
            calls.append((drive_id, "alone" if alone else "beside"))
            if drive_id == "drive-1":
                if alone:
                    assert side_by_side_over.is_set()
                    return {"success": True, "files_transferred": 200}
                return {"success": False, "files_transferred": 3, "deferred": True}
            return {"success": True, "files_transferred": 1}

        monkeypatch.setattr(svc, "sync_folder", _sync_folder)

        def _progress(task_index, drive_name, filename, checked, transferred, phase, transfer_total=0):
            reports.append((task_index, phase))
            if len([r for r in reports if r[1] == "done"]) == 2:
                side_by_side_over.set()

        results = svc.sync_multiple_folders(self._tasks(tmp_path, 3), max_workers=3, progress_callback=_progress)

        assert sorted(calls[:3]) == [("drive-0", "beside"), ("drive-1", "beside"), ("drive-2", "beside")]
        assert calls[3:] == [("drive-1", "alone")]
        assert results["drive-1"]["success"] is True
        assert results["drive-1"]["files_transferred"] == 203
        assert "deferred" not in results["drive-1"]
        # each drive says it is done once, the one that stepped aside only after its own turn
        assert sorted(reports) == [(0, "done"), (1, "done"), (1, "waiting"), (2, "done")]
        assert reports.index((1, "waiting")) < reports.index((1, "done")) == 3
        assert reports[-1] == (1, "done")

    def test_side_by_side_log_lines_are_written_in_drive_order(self, monkeypatch, tmp_path):
        svc = self._service(monkeypatch, tmp_path)
        lines: list[str] = []
        others_done = threading.Semaphore(0)
        seen_while_first_drive_ran = []

        def _sync_folder(drive_id, *_a, **_k):
            log_info(LogTags.RCLONE, f"start {drive_id}")
            if drive_id == "drive-0":
                assert others_done.acquire(timeout=5) and others_done.acquire(timeout=5)
                seen_while_first_drive_ran.extend(lines)
            log_info(LogTags.RCLONE, f"end {drive_id}")
            if drive_id != "drive-0":
                others_done.release()
            return {"success": True, "files_transferred": 0}

        monkeypatch.setattr(svc, "sync_folder", _sync_folder)
        sink = logger.add(lambda message: lines.append(message.record["message"].split("• ")[-1]), level="INFO", format="{message}")
        try:
            svc.sync_multiple_folders(self._tasks(tmp_path, 3), max_workers=3)
        finally:
            logger.remove(sink)

        # the first drive writes as it goes; the others, though finished first, wait for their turn
        assert seen_while_first_drive_ran == ["start drive-0"]
        assert lines[:6] == ["start drive-0", "end drive-0", "start drive-1", "end drive-1", "start drive-2", "end drive-2"]

    def test_a_stopped_batch_still_writes_what_its_drives_said(self, monkeypatch, tmp_path):
        svc = self._service(monkeypatch, tmp_path)
        lines: list[str] = []
        second_drive_spoke = threading.Event()
        stop_asked = threading.Event()

        def _sync_folder(drive_id, *_a, **_k):
            if drive_id == "drive-0":
                assert second_drive_spoke.wait(timeout=5)
                stop_asked.set()
                raise JobCancelled()
            log_info(LogTags.RCLONE, f"start {drive_id}")
            second_drive_spoke.set()
            assert stop_asked.wait(timeout=5)
            raise JobCancelled()

        monkeypatch.setattr(svc, "sync_folder", _sync_folder)
        sink = logger.add(lambda message: lines.append(message.record["message"].split("• ")[-1]), level="INFO", format="{message}")
        try:
            with pytest.raises(JobCancelled):
                svc.sync_multiple_folders(self._tasks(tmp_path, 2), max_workers=2)
        finally:
            logger.remove(sink)

        assert "start drive-1" in lines

    def test_lines_held_behind_a_drive_that_never_ran_are_still_written(self, monkeypatch, tmp_path):
        """A stop can drop a waiting drive while one after it has already started."""
        import services.rclone as rclone_module

        class _DropsTheFirstDrive:
            def __init__(self, max_workers):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def submit(self, fn, position, task):
                future = Future()
                if position == 0:
                    future.cancel()
                    future.set_running_or_notify_cancel()
                else:
                    future.set_result(fn(position, task))
                return future

        svc = self._service(monkeypatch, tmp_path)
        lines: list[str] = []

        def _sync_folder(drive_id, *_a, **_k):
            log_info(LogTags.RCLONE, f"start {drive_id}")
            return {"success": True, "files_transferred": 0}

        monkeypatch.setattr(svc, "sync_folder", _sync_folder)
        monkeypatch.setattr(rclone_module, "ThreadPoolExecutor", _DropsTheFirstDrive)
        sink = logger.add(lambda message: lines.append(message.record["message"].split("• ")[-1]), level="INFO", format="{message}")
        try:
            svc.sync_multiple_folders(self._tasks(tmp_path, 3), max_workers=3)
        finally:
            logger.remove(sink)

        assert [line for line in lines if line.startswith("start")] == ["start drive-1", "start drive-2"]

    def test_ordinary_failure_does_not_stop_the_batch(self, monkeypatch, tmp_path):
        svc = self._service(monkeypatch, tmp_path)
        calls = []

        def _sync_folder(drive_id, *_a, **_k):
            calls.append(drive_id)
            return {"success": False, "files_transferred": 0, "error": "boom"}

        monkeypatch.setattr(svc, "sync_folder", _sync_folder)

        svc.sync_multiple_folders(self._tasks(tmp_path, 3))

        assert calls == ["drive-0", "drive-1", "drive-2"]


# ---------------------------------------------------------------------------
# google_token_problem — what the save-time check accepts and rejects
# ---------------------------------------------------------------------------

VALID_TOKEN = (
    '{"access_token":"ya29.abc","token_type":"Bearer","refresh_token":"1//0abc",'
    '"expiry":"2026-10-04T15:33:52.4695466-05:00","expires_in":3599}'
)


class TestGoogleTokenProblem:
    def test_full_token_from_rclone_authorize_is_accepted(self):
        assert google_token_problem(VALID_TOKEN) is None

    def test_utc_expiry_is_accepted(self):
        assert google_token_problem(VALID_TOKEN.replace("15:33:52.4695466-05:00", "20:33:52Z")) is None

    def test_bare_refresh_token_is_rejected(self):
        assert "full JSON" in google_token_problem("1//0abc")

    def test_missing_comma_points_at_the_spot(self):
        problem = google_token_problem(VALID_TOKEN.replace('","token_type"', '""token_type"'))
        assert "near character 27" in problem

    def test_token_without_refresh_token_is_rejected(self):
        assert "refresh_token" in google_token_problem('{"access_token":"ya29.abc","token_type":"Bearer"}')

    def test_damaged_expiry_is_rejected(self):
        assert "expiry" in google_token_problem(VALID_TOKEN.replace("2026-10-04T", "202610-04T"))

    def test_space_inside_a_token_value_is_rejected(self):
        assert "space or line break" in google_token_problem(VALID_TOKEN.replace("1//0abc", "1//0a bc"))


# ---------------------------------------------------------------------------
# upload_folder — listing-phase progress so the bar moves while rclone lists
# the remote drive (Checks pinned at 0 / total during that slow window)
# ---------------------------------------------------------------------------

class TestUploadFolderProgress:
    def _service(self, monkeypatch, tmp_path):
        monkeypatch.setattr(settings, "config_dir", tmp_path)
        monkeypatch.setattr("services.rclone.shutil.which", lambda _: "/usr/bin/rclone")
        svc = RcloneService()
        monkeypatch.setattr(svc, "_get_credentials", lambda: ("id", "secret", '{"token":"abc"}', None))
        return svc

    def _make_popen(self, monkeypatch, output_lines, returncode=0):
        captured = {}

        def _fake_popen(args, **kwargs):
            captured["args"] = args
            proc = SimpleNamespace(
                stdout=io.StringIO("\n".join(output_lines) + "\n"),
                returncode=returncode,
            )
            proc.wait = lambda: None
            return proc

        monkeypatch.setattr("services.rclone.subprocess.Popen", _fake_popen)
        return captured

    def test_listing_phase_reports_growing_listed_count(self, monkeypatch, tmp_path):
        """While Checks stays 0/total, the growing 'Listed N' count must drive a
        'listing' phase so the progress bar moves instead of freezing."""
        svc = self._service(monkeypatch, tmp_path)
        src = tmp_path / "src"
        src.mkdir()
        (src / "poster.jpg").write_text("x")

        output = [
            "Checks:                 0 / 5233, 0%, Listed 1200",
            "Checks:                 0 / 5233, 0%, Listed 4800",
            "Checks:              5233 / 5233, 100%, Listed 5233",
        ]
        self._make_popen(monkeypatch, output, returncode=0)

        calls = []
        result = svc.upload_folder(src, "drive-123", progress_callback=lambda *a: calls.append(a))
        assert result["success"] is True

        listing_calls = [c for c in calls if c[2] == "listing"]
        assert listing_calls, "expected a 'listing' phase while Checks were pinned at 0"
        # current arg (listed count) must increase across the listing window
        listed_counts = [c[0] for c in listing_calls]
        assert listed_counts == sorted(listed_counts)
        assert max(listed_counts) >= 4800
        # Once checks complete, it switches to the 'checking' phase
        assert any(c[2] == "checking" for c in calls)

    def test_upload_uses_check_first(self, monkeypatch, tmp_path):
        svc = self._service(monkeypatch, tmp_path)
        src = tmp_path / "src"
        src.mkdir()
        captured = self._make_popen(monkeypatch, ["There was nothing to transfer"], returncode=0)
        svc.upload_folder(src, "drive-123")
        assert "--check-first" in captured["args"]

    def test_upload_tuning_flags_come_from_settings(self, monkeypatch, tmp_path):
        """Upload throughput is latency-bound (~1s round-trip per small file), so it tracks
        --transfers almost linearly. That makes it a knob rather than a constant: Google
        documents ~3 sustained writes/sec but does not appear to enforce it, so the safe
        move is a conservative default that can be raised by env and measured."""
        svc = self._service(monkeypatch, tmp_path)
        src = tmp_path / "src"
        src.mkdir()
        captured = self._make_popen(monkeypatch, ["There was nothing to transfer"], returncode=0)
        svc.upload_folder(src, "drive-123")
        args = captured["args"]

        assert f"--drive-chunk-size={settings.rclone_upload_chunk_size}" in args
        assert "--drive-stop-on-upload-limit" in args
        assert f"--transfers={settings.rclone_upload_transfers}" in args

    def test_upload_transfers_default_stays_conservative(self):
        """The default ships to every user, on quotas we cannot see. Raising it is an opt-in
        experiment via env, not a new baseline for everyone."""
        assert Settings().rclone_upload_transfers == 4

    def test_upload_rate_knobs_default_to_the_shared_download_values(self, monkeypatch, tmp_path):
        """Unset upload knobs must not silently slow uploads below the shared setting."""
        svc = self._service(monkeypatch, tmp_path)
        src = tmp_path / "src"
        src.mkdir()
        monkeypatch.setattr(settings, "rclone_tps_limit", 12)
        monkeypatch.setattr(settings, "rclone_pacer_min_sleep", "60ms")
        monkeypatch.setattr(settings, "rclone_upload_tps_limit", None)
        monkeypatch.setattr(settings, "rclone_upload_pacer_min_sleep", None)
        captured = self._make_popen(monkeypatch, ["There was nothing to transfer"], returncode=0)
        svc.upload_folder(src, "drive-123")

        assert "--tpslimit=12" in captured["args"]
        assert "--drive-pacer-min-sleep=60ms" in captured["args"]

    def test_upload_rate_knobs_override_without_touching_downloads(self, monkeypatch, tmp_path):
        """Uploads cost 50 quota units vs 200 for a download, so they can run hotter. Raising
        the upload knobs must not raise the download path along with them."""
        svc = self._service(monkeypatch, tmp_path)
        src = tmp_path / "src"
        src.mkdir()
        monkeypatch.setattr(settings, "rclone_tps_limit", 12)
        monkeypatch.setattr(settings, "rclone_pacer_min_sleep", "60ms")
        monkeypatch.setattr(settings, "rclone_upload_tps_limit", 30)
        monkeypatch.setattr(settings, "rclone_upload_pacer_min_sleep", "30ms")

        captured = self._make_popen(monkeypatch, ["There was nothing to transfer"], returncode=0)
        svc.upload_folder(src, "drive-123")
        assert "--tpslimit=30" in captured["args"]
        assert "--drive-pacer-min-sleep=30ms" in captured["args"]

        # The download path must still be on the conservative shared numbers.
        captured = self._make_popen(monkeypatch, ["There was nothing to transfer"], returncode=0)
        svc.sync_folder("drive-123", tmp_path / "dst")
        assert "--tpslimit=12" in captured["args"]
        assert "--drive-pacer-min-sleep=60ms" in captured["args"]

    def test_check_first_stats_do_not_report_uploading(self, monkeypatch, tmp_path):
        """--check-first makes rclone print 'Transferred: 0 / 0 Bytes' every second while
        it is still listing/checking. Reading that as a file count emits an uploading
        phase at ratio 0, which pins the caller's monotonic progress bar at the uploading
        floor for the whole run (the 'stuck on checking' bug)."""
        svc = self._service(monkeypatch, tmp_path)
        src = tmp_path / "src"
        src.mkdir()
        (src / "poster.jpg").write_text("x")

        output = [
            "Transferred:   \t         0 / 0 Bytes, -, 0 Bytes/s, ETA -",
            "Checks:                 0 / 0, -, Listed 1200",
            "Transferred:   \t         0 / 0 Bytes, -, 0 Bytes/s, ETA -",
            "Checks:              2142 / 9963, 21%, Listed 19926",
        ]
        self._make_popen(monkeypatch, output, returncode=0)

        calls = []
        svc.upload_folder(src, "drive-123", progress_callback=lambda *a: calls.append(a))

        phases = [c[2] for c in calls]
        assert "uploading_stats" not in phases, (
            "nothing has transferred yet; an uploading phase here freezes the progress bar"
        )
        assert "listing" in phases and "checking" in phases

    def test_stale_checks_line_stops_reporting_once_transfers_start(self, monkeypatch, tmp_path):
        """After --check-first finishes, rclone keeps reprinting the final 'Checks:' line in
        every stats block. Reporting it as the checking phase overwrites the live upload
        message once a second, so the bar reads 'Checked 5,712/18,618' forever while files
        are actually uploading."""
        svc = self._service(monkeypatch, tmp_path)
        src = tmp_path / "src"
        src.mkdir()
        (src / "poster.jpg").write_text("x")

        output = [
            # still checking -- this one must report
            "Checks:              5712 / 18618, 31%, Listed 19926",
            "INFO  : Local file system at remote: Checks finished, now starting transfers",
            "INFO  : squareart/Cats (1998) - squareart.jpg: Copied (new)",
            # rclone keeps reprinting the finished Checks line alongside real transfers
            "Transferred:            479 / 12906, 3%",
            "Checks:              5712 / 18618, 31%, Listed 19926",
            "Transferred:            960 / 12906, 7%",
            "Checks:              5712 / 18618, 31%, Listed 19926",
        ]
        self._make_popen(monkeypatch, output, returncode=0)

        calls = []
        svc.upload_folder(src, "drive-123", progress_callback=lambda *a: calls.append(a))

        phases = [c[2] for c in calls]
        # The one real checking report (before transfers began) is fine.
        assert phases.count("checking") == 1, f"stale Checks lines re-reported: {phases}"
        # Nothing may report checking again once uploading has started.
        first_upload = next(i for i, p in enumerate(phases) if p.startswith("uploading"))
        assert "checking" not in phases[first_upload:], (
            f"a stale Checks line clobbered the upload message: {phases}"
        )

    def test_byte_totals_are_not_mistaken_for_file_counts(self, monkeypatch, tmp_path):
        """The byte line ('1.2 GiB / 5.6 GiB') and the count line ('123 / 456') both start
        with 'Transferred:'. Only the count may drive progress."""
        svc = self._service(monkeypatch, tmp_path)
        src = tmp_path / "src"
        src.mkdir()
        (src / "poster.jpg").write_text("x")

        output = [
            "Transferred:   \t  1.2 GiB / 5.6 GiB, 21%, 10.5 MiB/s, ETA 7m",
            "Transferred:            123 / 456, 27%",
            "Transferred:   \t        512 / 1024 Bytes, 50%, 128 Bytes/s, ETA 4s",
        ]
        self._make_popen(monkeypatch, output, returncode=0)

        calls = []
        svc.upload_folder(src, "drive-123", progress_callback=lambda *a: calls.append(a))

        stats = [c for c in calls if c[2] == "uploading_stats"]
        assert stats, "a real file count must still report progress"
        # Only the 123/456 count line qualifies -- never 1/5 (GiB) or 512/1024 (Bytes).
        assert all((c[0], c[1]) == (123, 456) for c in stats)


# ---------------------------------------------------------------------------
# OAuth credentials written to config file (not argv)
# ---------------------------------------------------------------------------

class TestOAuthWrittenToConfig:
    def test_oauth_creds_not_in_argv(self, monkeypatch, tmp_path):
        """When OAuth creds are configured, build_drive_auth_args returns [] — creds go into the config file."""
        monkeypatch.setattr(settings, "config_dir", tmp_path)
        svc = RcloneService()
        monkeypatch.setattr(svc, "_get_credentials", lambda: ("my-client-id", "my-secret", '{"token":"abc"}', None))

        auth_args = svc._get_drive_auth_args()
        assert auth_args == [], "OAuth args must NOT be passed on the command line"

        config_text = (tmp_path / "rclone.conf").read_text()
        assert "my-client-id" in config_text
        assert "my-secret" in config_text

    def test_unchanged_credentials_leave_the_config_file_alone(self, monkeypatch, tmp_path):
        """A drive synced beside this one may be reading the file."""
        monkeypatch.setattr(settings, "config_dir", tmp_path)
        svc = RcloneService()
        svc._write_oauth_to_config("my-client-id", "my-secret", '{"token":"abc"}')
        written = (tmp_path / "rclone.conf").stat()

        svc._write_oauth_to_config("my-client-id", "my-secret", '{"token":"abc"}')

        after = (tmp_path / "rclone.conf").stat()
        assert (after.st_ino, after.st_mtime_ns) == (written.st_ino, written.st_mtime_ns)

    def test_changed_credentials_replace_the_config_file_whole(self, monkeypatch, tmp_path):
        monkeypatch.setattr(settings, "config_dir", tmp_path)
        svc = RcloneService()
        svc._write_oauth_to_config("my-client-id", "my-secret", '{"token":"abc"}')
        config_path = tmp_path / "rclone.conf"
        config_path.chmod(0o640)
        opened_in_place = []
        real_open = open

        def _open(path, mode="r", *args, **kwargs):
            if str(path) == str(config_path) and "w" in mode:
                opened_in_place.append(mode)
            return real_open(path, mode, *args, **kwargs)

        monkeypatch.setattr("builtins.open", _open)
        svc._write_oauth_to_config("my-client-id", "my-secret", '{"token":"refreshed"}')

        assert opened_in_place == []  # written beside the file and moved over it, never half written
        assert svc._read_token_from_config() == '{"token":"refreshed"}'
        assert config_path.stat().st_mode & 0o777 == 0o640  # the file's own mode, not a new file's
        assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".rclone.conf.")] == []

    def test_service_account_still_passed_as_argv(self, monkeypatch, tmp_path):
        """Service-account-file path is safe to pass as a CLI arg (it's a path, not a secret)."""
        monkeypatch.setattr(settings, "config_dir", tmp_path)
        svc = RcloneService()
        sa_file = tmp_path / "sa.json"
        sa_file.write_text('{"type":"service_account"}')
        monkeypatch.setattr(svc, "_get_credentials", lambda: (None, None, None, str(sa_file)))

        auth_args = svc._get_drive_auth_args()
        assert "--drive-service-account-file" in auth_args



# ---------------------------------------------------------------------------
# upload_files — one rclone process for a named set of files
# ---------------------------------------------------------------------------

class TestUploadFiles:
    """Single-item drops name their files instead of mirroring the folder, so the transfer
    never lists a scope holding thousands of others -- and one process covers the whole drop,
    because paying startup/auth per file cost ~2s each and gave up parallel transfers."""

    def _service(self, monkeypatch, tmp_path):
        monkeypatch.setattr(settings, "config_dir", tmp_path)
        monkeypatch.setattr("services.rclone.shutil.which", lambda _: "/usr/bin/rclone")
        svc = RcloneService()
        monkeypatch.setattr(svc, "_get_credentials", lambda: ("id", "secret", '{"token":"abc"}', None))
        return svc

    def _popen(self, monkeypatch, output_lines, returncode=0):
        captured = {}

        def _fake_popen(args, **_kwargs):
            captured["args"] = args
            captured["list_file"] = Path(args[args.index("--files-from-raw") + 1]).read_text()
            proc = SimpleNamespace(
                stdout=io.StringIO("\n".join(output_lines) + "\n"),
                returncode=returncode,
            )
            proc.wait = lambda: None
            return proc

        monkeypatch.setattr("services.rclone.subprocess.Popen", _fake_popen)
        return captured

    def _root(self, tmp_path, *names):
        root = tmp_path / "scope"
        for name in names:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x")
        return root

    def test_one_process_covers_every_file(self, monkeypatch, tmp_path):
        svc = self._service(monkeypatch, tmp_path)
        root = self._root(tmp_path, "a.jpg", "b.jpg", "logos/c.png")
        captured = self._popen(monkeypatch, [
            "INFO  : a.jpg: Copied (new)",
            "INFO  : b.jpg: Copied (new)",
            "INFO  : logos/c.png: Copied (new)",
        ])

        result = svc.upload_files(root, "drive-123", ["a.jpg", "b.jpg", "logos/c.png"])

        assert result["success"] is True
        assert result["uploaded"] == ["a.jpg", "b.jpg", "logos/c.png"]
        assert captured["list_file"].splitlines() == ["a.jpg", "b.jpg", "logos/c.png"]

    def test_never_traverses_the_destination(self, monkeypatch, tmp_path):
        """--no-traverse is what keeps this cheap against a scope with thousands of files."""
        svc = self._service(monkeypatch, tmp_path)
        root = self._root(tmp_path, "a.jpg")
        captured = self._popen(monkeypatch, ["INFO  : a.jpg: Copied (new)"])

        svc.upload_files(root, "drive-123", ["a.jpg"])

        assert "--no-traverse" in captured["args"]
        assert "--fast-list" not in captured["args"]
        assert captured["args"][1] == "copy", "copy, never sync -- this must not delete anything remote"

    def test_uses_files_from_raw_so_hash_names_are_not_comments(self, monkeypatch, tmp_path):
        """--files-from would treat '#1 (2020).jpg' as a comment and silently skip it."""
        svc = self._service(monkeypatch, tmp_path)
        root = self._root(tmp_path, "#1 (2020).jpg")
        captured = self._popen(monkeypatch, ["INFO  : #1 (2020).jpg: Copied (new)"])

        result = svc.upload_files(root, "drive-123", ["#1 (2020).jpg"])

        assert "--files-from-raw" in captured["args"]
        assert "--files-from" not in captured["args"]
        assert result["uploaded"] == ["#1 (2020).jpg"]

    def test_unchanged_file_counts_as_landed(self, monkeypatch, tmp_path):
        """A re-drop of identical bytes is skipped by rclone -- it's still on the drive."""
        svc = self._service(monkeypatch, tmp_path)
        root = self._root(tmp_path, "a.jpg")
        self._popen(monkeypatch, ["INFO  : a.jpg: Unchanged skipping"])

        result = svc.upload_files(root, "drive-123", ["a.jpg"])

        assert result["success"] is True
        assert result["failed"] == {}

    def test_partial_failure_blames_only_the_file_that_did_not_transfer(self, monkeypatch, tmp_path):
        svc = self._service(monkeypatch, tmp_path)
        root = self._root(tmp_path, "good.jpg", "bad.jpg")
        self._popen(
            monkeypatch,
            ["INFO  : good.jpg: Copied (new)", "ERROR : bad.jpg: quota exceeded"],
            returncode=1,
        )

        result = svc.upload_files(root, "drive-123", ["good.jpg", "bad.jpg"])

        assert result["success"] is False
        assert result["uploaded"] == ["good.jpg"]
        assert "bad.jpg" in result["failed"]
        assert "good.jpg" not in result["failed"]

    def test_colon_in_filename_parses_correctly(self, monkeypatch, tmp_path):
        """Titles carry colons; the action is the LAST ': ' segment, not the first."""
        svc = self._service(monkeypatch, tmp_path)
        root = self._root(tmp_path, "SI-VIS: The Sound of Heroes (2025).jpg")
        self._popen(monkeypatch, ["INFO  : SI-VIS: The Sound of Heroes (2025).jpg: Copied (new)"])

        seen = []
        result = svc.upload_files(
            root, "drive-123", ["SI-VIS: The Sound of Heroes (2025).jpg"],
            file_done_callback=lambda path, action: seen.append((path, action)),
        )

        assert result["success"] is True
        assert seen == [("SI-VIS: The Sound of Heroes (2025).jpg", "Copied (new)")]

    def test_missing_local_file_is_reported_without_running_rclone(self, monkeypatch, tmp_path):
        svc = self._service(monkeypatch, tmp_path)
        root = self._root(tmp_path, "here.jpg")

        def _must_not_run(*_args, **_kwargs):  # pragma: no cover - guard
            raise AssertionError("rclone must not run when nothing is uploadable")

        monkeypatch.setattr("services.rclone.subprocess.Popen", _must_not_run)

        result = svc.upload_files(root, "drive-123", ["gone.jpg"])

        assert result["success"] is False
        assert "Local file not found" in result["failed"]["gone.jpg"]

    def test_list_file_is_cleaned_up(self, monkeypatch, tmp_path):
        svc = self._service(monkeypatch, tmp_path)
        root = self._root(tmp_path, "a.jpg")
        captured = self._popen(monkeypatch, ["INFO  : a.jpg: Copied (new)"])

        svc.upload_files(root, "drive-123", ["a.jpg"])

        list_path = Path(captured["args"][captured["args"].index("--files-from-raw") + 1])
        assert not list_path.exists()
