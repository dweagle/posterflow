import subprocess  # nosec B404
import json
import os
import re
import shutil
import tempfile
import threading
import time
from collections import deque
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
from core.logging import LogTags, hold_lines, log_success, log_error, log_warning, log_info, log_debug
from core.config import settings
from core.job_cancel import JobCancelled, check_cancelled
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple
from util.image_types import SOURCE_EXTENSIONS


def _terminate_process(process: Any) -> None:
    """Best-effort terminate (then kill) a still-running rclone subprocess."""
    try:
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
    except Exception:  # nosec B110
        pass

SyncProgressCallback = Callable[[str, int, int, str, int], None]
BatchProgressCallback = Callable[[int, str, str, int, int, str, int], None]
UploadProgressCallback = Callable[[int, int, str, str], None]

SYNC_ALLOWED_EXTENSIONS = tuple(ext.lstrip(".") for ext in SOURCE_EXTENSIONS)

SYNC_INCLUDE_REGEX = "{{(?i).*\\.(" + "|".join(SYNC_ALLOWED_EXTENSIONS) + ")$}}"

SYNC_MAX_FILE_SIZE = "250M"

# rclone drops a connection that carries no data for this long and asks again
SYNC_IDLE_TIMEOUT = "60s"

# A sync that gets no further for this long says so in the log, and again each time it passes
SYNC_QUIET_LOG_SECONDS = 15

# NAS/OS metadata that must never ride along in a folder transfer. Synology's @eaDir
# thumbnails are real .jpgs, so the image-extension filter alone can't keep them out.
JUNK_PATTERNS = (
    "@eaDir/**",  # Synology indexing/thumbnails
    "#recycle/**",  # Synology share recycle bin
    "#snapshot/**",  # Synology snapshots
    "@SynoResource/**",  # Synology AFP resource forks
    ".SynologyWorkingDirectory/**",  # Synology Drive client
    "@Recycle/**",  # QNAP recycle bin
    "@tmp/**",  # QNAP temp
    ".@__thumb/**",  # QNAP thumbnails
    ".Spotlight-V100/**",  # macOS volume metadata
    ".Trashes/**",
    ".fseventsd/**",
    ".DS_Store",
    "._*",  # macOS AppleDouble sidecars
    "Thumbs.db",  # Windows thumbnail caches
    "ehthumbs.db",
    "desktop.ini",
    "lost+found/**",  # ext filesystem recovery
    "*.tmp",  # partial/in-progress downloads
    "*.temp",
    "*.part",
    "*.crdownload",
)

# Ordered '- <pattern>' rules. rclone filters are first-match-wins, so these must come
# before any '+' rule (which also rules out --include/--exclude flags: rclone always
# compiles --include ahead of --filter, letting junk .jpgs match the include first).
JUNK_FILTER_ARGS = tuple(arg for pattern in JUNK_PATTERNS for arg in ("--filter", f"- {pattern}"))

# Indent a drive's per-file results / notices / completion so they read as sub-items under
# the "Syncing '<drive>' -> ..." header line. Fixed spaces (not a tab) so the offset is the
# same regardless of the tag/icon prefix width in the log viewer.
SYNC_RESULT_INDENT = "    "

# The most files a drive fetches while others sync beside it; with more left it waits and syncs alone at the full rate
SIDE_BY_SIDE_FILES = 50

# The file count line of an rclone stats block, "Transferred: 5 / 20, 25%". The byte total line starts
# the same way but has a unit after each number, whole numbers too ("96 KiB / 1.844 MiB").
FILE_STATS_RE = re.compile(r"Transferred:\s*([\d,]+)\s*/\s*([\d,]+)\s*(?:,|$)")

# rclone output meaning the credentials themselves were refused, so every drive would fail alike
AUTH_FAILURE_RE = re.compile(r"failed when making oauth client|invalid_grant|invalid_client|unauthorized_client|deleted_client")

# The timestamp shape rclone writes for a token's expiry; its parser rejects anything else
TOKEN_EXPIRY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$")

TOKEN_NOT_JSON_MESSAGE = (
    "The saved Google Drive token is not valid JSON, so rclone cannot use it. "
    "Paste the full token from rclone authorize in Settings, or use a service account."
)
MISSING_CREDENTIALS_MESSAGE = (
    "Missing Google Drive credentials. Configure either OAuth (Client ID/Secret + Token) or Service Account JSON path."
)
TOKEN_RECOPY_HINT = "Copy the full token from rclone authorize again, from { to }."


# None means rclone could not parse the token either
def _parse_token_object(token: str) -> Optional[Dict[str, Any]]:
    try:
        parsed = json.loads(token)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


# Why a pasted token cannot work, or None when it looks usable
def google_token_problem(token: str) -> Optional[str]:
    text = token.strip()
    if not text.startswith("{"):
        return "Google Drive token must be the full JSON from rclone authorize, from { to }. A refresh token on its own will not work."
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as e:
        return f"Google Drive token is not valid JSON. Something is missing or extra near character {e.pos + 1}. {TOKEN_RECOPY_HINT}"
    if not isinstance(parsed, dict):
        return f"Google Drive token is not valid JSON. {TOKEN_RECOPY_HINT}"

    refresh_token = parsed.get("refresh_token")
    if not isinstance(refresh_token, str) or not refresh_token:
        return f'Google Drive token has no "refresh_token". {TOKEN_RECOPY_HINT}'
    for field in ("access_token", "refresh_token"):
        value = parsed.get(field)
        if isinstance(value, str) and any(char.isspace() for char in value):
            return f'Google Drive token has a space or line break inside "{field}". {TOKEN_RECOPY_HINT}'
    expiry = parsed.get("expiry")
    if expiry is not None and not (isinstance(expiry, str) and TOKEN_EXPIRY_RE.fullmatch(expiry)):
        return f'Google Drive token has a damaged "expiry" value. {TOKEN_RECOPY_HINT}'
    return None


def _auth_failure_message(code: str) -> str:
    if code == "failed when making oauth client":
        return "rclone could not read the saved Google Drive credentials. Save the token or service account key again in Settings."
    return f"Google rejected the saved Google Drive credentials ({code}). Save a new token or service account key in Settings."


# The last line where rclone says why it gave up, without its timestamp
def _failure_reason(lines: Deque[str]) -> Optional[str]:
    for line in reversed(lines):
        for marker in ("CRITICAL:", "ERROR :", "ERROR:"):
            if marker in line:
                return line.split(marker, 1)[1].strip()
        if "NOTICE: Failed to" in line:
            return line.split("NOTICE:", 1)[1].strip()
    return None


# (done, total) from a stats block's file count line; None for the byte total or any other line
def _file_stats(line: str) -> Optional[Tuple[int, int]]:
    match = FILE_STATS_RE.search(line)
    if not match:
        return None
    return int(match.group(1).replace(",", "")), int(match.group(2).replace(",", ""))


# The part of an rclone stats line that changes only when the sync gets further, and which line it is
def _progress_mark(line: str) -> Optional[Tuple[str, str]]:
    if 'Transferred:' in line:
        value = line.split('Transferred:', 1)[1].strip()
        # the byte line ends in a speed and an ETA, which change while no data arrives
        return ('files', value) if _file_stats(line) else ('bytes', value.rsplit(',', 2)[0])
    if 'Checks:' in line:
        return ('checks', line.split('Checks:', 1)[1].strip())
    return None


# Fed every line of a sync's rclone output; gives the line to log when the sync has stood still
class _QuietWatch:
    def __init__(self) -> None:
        self._marks: Dict[str, str] = {}
        self._files = (0, 0)
        self._moved_at = time.monotonic()
        self._due = SYNC_QUIET_LOG_SECONDS

    def waiting_line(self, line: str) -> Optional[str]:
        now = time.monotonic()
        self._files = _file_stats(line) or self._files
        mark = _progress_mark(line)
        if 'INFO  :' in line or (mark and self._marks.get(mark[0]) != mark[1]):
            if mark:
                self._marks[mark[0]] = mark[1]
            self._moved_at = now
            self._due = SYNC_QUIET_LOG_SECONDS
            return None
        # rclone's stats arrive a second apart, so rounding keeps the lines on the interval
        quiet = round(now - self._moved_at)
        if quiet < self._due:
            return None
        self._due = (quiet // SYNC_QUIET_LOG_SECONDS + 1) * SYNC_QUIET_LOG_SECONDS
        waited = f"{quiet // 60}m{quiet % 60}s" if quiet >= 60 else f"{quiet}s"
        done, total = self._files
        if done < total:
            return f"Waiting on Google Drive, no data for {waited} ({done} of {total} files downloaded)"
        return f"Waiting on Google Drive, no answer for {waited}"


class _LogTurns:
    """Drives synced side by side write their log lines in drive order: the first unfinished drive
    writes as it goes, the others hold theirs until the drives before them are done."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._held: Dict[int, List[Callable[[], None]]] = {}
        self._done: set = set()
        self._turn = 0

    def write(self, position: int, line: Callable[[], None]) -> None:
        with self._lock:
            if position == self._turn:
                line()
            else:
                self._held.setdefault(position, []).append(line)

    def done(self, position: int) -> None:
        with self._lock:
            self._done.add(position)
            while self._turn in self._done:
                self._turn += 1
                for line in self._held.pop(self._turn, []):
                    line()

    def flush(self) -> None:
        """Write what is still held, in drive order: a stopped batch never reaches some turns."""
        with self._lock:
            for position in sorted(self._held):
                for line in self._held.pop(position):
                    line()


class RcloneService:
    """Service for managing rclone operations with Google Drive"""

    DRIVE_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")
    
    def __init__(self) -> None:
        self.config_path = settings.config_dir / "rclone.conf"
        self.rclone_binary = self._resolve_rclone_binary()
        self._ensure_config()

    def _resolve_rclone_binary(self) -> Optional[str]:
        """Resolve absolute path to the rclone binary to avoid PATH ambiguity."""
        binary = shutil.which("rclone")
        if binary:
            return binary
        log_error(LogTags.RCLONE, "rclone executable not found in PATH")
        return None

    def _build_remote_root_path(self, drive_id: str) -> str:
        """Build and validate a root-folder scoped rclone remote string."""
        normalized_drive_id = str(drive_id or "").strip()
        if not normalized_drive_id or not self.DRIVE_ID_PATTERN.fullmatch(normalized_drive_id):
            raise ValueError("Invalid drive_id format")
        return f"gdrive,root_folder_id={normalized_drive_id}:"

    def _dir_exclude_filter_args(self, exclude_dirs: Optional[List[str]]) -> tuple:
        """'- /<dir>/**' rules for top-level remote folders to leave out of a transfer.

        Anchored to the remote root so a matching name deeper in the tree isn't caught.
        These must be emitted BEFORE the '+' include rule — rclone filters are
        first-match-wins, so a later exclude would never be reached.
        """
        args: List[str] = []
        for name in exclude_dirs or []:
            clean = str(name or "").strip().strip("/")
            if not clean or "/" in clean or any(char in clean for char in ("\x00", "\n", "\r")):
                raise ValueError(f"Invalid exclude directory: {name!r}")
            args.extend(("--filter", f"- /{clean}/**"))
        return tuple(args)

    def _sanitize_remote_relative_path(self, remote_path: str) -> str:
        """Normalize remote relative path and reject control characters/traversal segments."""
        normalized_path = str(remote_path or "").strip()
        if any(char in normalized_path for char in ("\x00", "\n", "\r")):
            raise ValueError("Invalid remote path characters")

        normalized_path = normalized_path.lstrip("/")
        path_parts = [part for part in normalized_path.split("/") if part not in ("", ".")]
        if any(part == ".." for part in path_parts):
            raise ValueError("Path traversal segments are not allowed in remote path")

        return "/".join(path_parts)
    
    def _ensure_config(self) -> None:
        """Create minimal rclone config file if it does not already exist."""
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.config_path.exists():
            # Read-only by default; uploader tokens already carry auth/drive and Google
            # enforces the token's scope, not this field, so maker uploads still work.
            config_content = """[gdrive]
type = drive
scope = drive.readonly
"""
            self.config_path.write_text(config_content)

    def _write_oauth_to_config(
        self,
        client_id: str,
        client_secret: str,
        token_json: str,
    ) -> None:
        """Persist OAuth credentials into the [gdrive] rclone config section.

        Keeps secrets out of process argv (visible in ps aux / /proc).
        """
        import configparser
        config = configparser.ConfigParser()
        if self.config_path.exists():
            config.read(self.config_path)
        if "gdrive" not in config:
            config["gdrive"] = {}
        wanted = {
            "type": "drive",
            "scope": "drive.readonly",  # See _ensure_config: read-only is the default posture
            "client_id": client_id,
            "client_secret": client_secret,
            "token": token_json,
        }
        # A drive synced beside this one may be reading the file: leave it alone when nothing changes, and never half written
        if all(config["gdrive"].get(key, raw=True) == value for key, value in wanted.items()):
            return
        config["gdrive"].update(wanted)
        fd, temp_path = tempfile.mkstemp(dir=self.config_path.parent, prefix=".rclone.conf.")
        try:
            with os.fdopen(fd, "w") as f:
                config.write(f)
            if self.config_path.exists():
                shutil.copymode(self.config_path, temp_path)
            os.replace(temp_path, self.config_path)
        except BaseException:
            Path(temp_path).unlink(missing_ok=True)
            raise

    def _read_token_from_config(self) -> Optional[str]:
        """Read the current token from rclone.conf (may have been refreshed by rclone)."""
        try:
            import configparser
            config = configparser.ConfigParser()
            config.read(self.config_path)
            return config.get("gdrive", "token", fallback=None)
        except Exception:
            return None

    def _sync_refreshed_token_to_db(self, original_token: str) -> None:
        """If rclone refreshed the access token and updated rclone.conf, persist it back to DB.

        This prevents the token written to rclone.conf on the next sync from overwriting
        a freshly-refreshed token with a stale one from the DB.
        """
        try:
            current_token = self._read_token_from_config()
            if not current_token or current_token == original_token:
                return

            from database import SessionLocal
            from models.setting import Setting
            db = SessionLocal()
            try:
                record = db.query(Setting).filter(Setting.key == "google_token").first()
                if record:
                    record.value = current_token
                    db.commit()
                    log_debug(LogTags.RCLONE, "Persisted refreshed OAuth token to DB")
            finally:
                db.close()
        except Exception as e:
            log_warning(LogTags.RCLONE, f"Could not sync refreshed token to DB: {e}")
    
    def _get_credentials(self) -> Tuple[Optional[str], Optional[str], Optional[str], Optional[str]]:
        """Get Google Drive credentials from database."""
        from database import SessionLocal
        from models.setting import get_setting
        
        db = SessionLocal()
        try:
            client_id = get_setting(db, "google_client_id")
            client_secret = get_setting(db, "google_client_secret")
            token = get_setting(db, "google_token")
            service_account_file = get_setting(db, "google_service_account_file")
            
            return (
                client_id.value if client_id else None,
                client_secret.value if client_secret else None,
                token.value if token else None,
                service_account_file.value if service_account_file else None,
            )
        finally:
            db.close()
                
    def _build_drive_auth_args(
        self,
        client_id: Optional[str],
        client_secret: Optional[str],
        token_json: Optional[str],
        service_account_file: Optional[str],
    ) -> Optional[List[str]]:
        """Build rclone Drive auth args from either service-account or OAuth settings."""
        if service_account_file:
            sa_path = Path(service_account_file)
            if not sa_path.exists() or not sa_path.is_file():
                log_error(LogTags.RCLONE, f"Service account JSON file not found: {service_account_file}")
                return None
            return ["--drive-service-account-file", service_account_file]

        if all([client_id, client_secret, token_json]):
            # Write credentials into the config file so they never appear
            # in process argv (visible via ps aux / /proc/<pid>/cmdline)
            self._write_oauth_to_config(client_id, client_secret, token_json)  # type: ignore[arg-type]
            return []

        return None

    # (auth args, None) or (None, reason) when the stored credentials cannot be used
    def _resolve_drive_auth(self) -> Tuple[Optional[List[str]], Optional[str]]:
        client_id, client_secret, token_json, service_account_file = self._get_credentials()

        # rclone dies on a token it cannot parse, so catch it before launching anything
        if not service_account_file and token_json and _parse_token_object(token_json) is None:
            return None, TOKEN_NOT_JSON_MESSAGE

        auth_args = self._build_drive_auth_args(
            client_id=client_id,
            client_secret=client_secret,
            token_json=token_json,
            service_account_file=service_account_file,
        )
        if auth_args is None:
            return None, MISSING_CREDENTIALS_MESSAGE
        return auth_args, None

    def _get_drive_auth_args(self) -> Optional[List[str]]:
        """Get validated rclone auth args from stored settings."""
        auth_args, problem = self._resolve_drive_auth()
        if problem:
            log_error(LogTags.RCLONE, problem)
        return auth_args
    
    
    def sync_folder(
        self,
        drive_id: str,
        local_path: Path,
        drive_name: Optional[str] = None,
        progress_callback: Optional[SyncProgressCallback] = None,
        exclude_dirs: Optional[List[str]] = None,
        tps_limit: Optional[float] = None,
        defer_above: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Sync entire Google Drive folder to local path using rclone sync.

        Args:
            drive_id: Google Drive folder ID
            local_path: Local path to sync to
            drive_name: Optional drive name for logging
            progress_callback: Optional callback function(filename, files_checked, files_transferred, phase)
                             called during sync to report progress. Phase is 'checking' or 'transferring'.
            exclude_dirs: Top-level remote folders to skip entirely (e.g. artwork types the drive
                          isn't subscribed to). Excluded files are invisible to the sync, so local
                          copies are left alone rather than deleted — callers that want them gone
                          remove them explicitly.
            tps_limit: This sync's share of the Drive API rate; the whole of rclone_tps_limit when not given.
            defer_above: Stop and answer 'deferred' when more files than this are still to be fetched.

        Returns:
            dict with 'success' (bool) and 'files_transferred' (int)
        """
        try:
            if not self.rclone_binary:
                return {"success": False, "files_transferred": 0, "error": "rclone executable not found"}

            # Capture token BEFORE _get_drive_auth_args() writes it to rclone.conf so we
            # can detect if rclone refreshed it during the sync and persist the new value.
            _, _, original_token, _ = self._get_credentials()

            auth_args, auth_problem = self._resolve_drive_auth()
            if auth_args is None:
                log_error(LogTags.RCLONE, auth_problem)
                return {"success": False, "files_transferred": 0, "error": auth_problem, "auth_failed": True}
            
            local_path.mkdir(parents=True, exist_ok=True)
            
            remote_path = self._build_remote_root_path(drive_id)
            dir_exclude_args = self._dir_exclude_filter_args(exclude_dirs)

            display_name = drive_name or drive_id
            log_info(LogTags.RCLONE, f"Syncing '{display_name}' -> {local_path}")
            if dir_exclude_args:
                log_info(LogTags.RCLONE, f"{SYNC_RESULT_INDENT}Skipping folders: {', '.join(exclude_dirs)}", drive=display_name)

            # Run rclone sync with streaming output
            process = subprocess.Popen(  # nosec B603
                [
                    self.rclone_binary, 'sync', remote_path, str(local_path),
                    '--config', str(self.config_path),
                    *auth_args,
                    *JUNK_FILTER_ARGS,  # NAS/OS junk stays on the drive it came from
                    *dir_exclude_args,  # Unsubscribed folders, before the include (first-match-wins)
                    '--filter', f'+ {SYNC_INCLUDE_REGEX}',  # Only pull poster/PSD file types...
                    '--filter', '- **',  # ...and nothing else
                    '--max-size', SYNC_MAX_FILE_SIZE,  # Skip oversized files (disk-fill protection)
                    '--timeout', SYNC_IDLE_TIMEOUT,  # A download that goes silent is dropped and asked for again
                    '--fast-list',  # Faster for large folders
                    f'--tpslimit={tps_limit or settings.rclone_tps_limit:g}',  # Cap Drive API calls/sec to avoid rate limits
                    f'--drive-pacer-min-sleep={settings.rclone_pacer_min_sleep}',  # Lift rclone's own 10/sec pacer ceiling
                    f'--transfers={settings.rclone_transfers}',  # Concurrent downloads
                    '--size-only',  # Compare by size only (fast)
                    '--no-update-modtime',  # Preserve original mtimes for filecmp change detection
                    '--check-first',  # Check all files before transferring
                    '--stats', '1s',  # Show stats every 1 second
                    '--stats-log-level', 'NOTICE',  # Log stats at NOTICE level
                    '-v'
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                universal_newlines=True
            )
            
            recent_lines: Deque[str] = deque(maxlen=50)
            files_transferred = 0
            files_checked = 0
            files_compared = 0  # files rclone checked against a local copy; a listing count is not one
            transfer_total = 0
            deferred_left = 0  # files still to fetch when the sync stepped aside for defer_above
            stop_for_sure: Optional[threading.Timer] = None
            _stat_transferred = 0
            _stat_transfer_size = ""
            _stat_elapsed = ""
            quiet_watch = _QuietWatch()
            
            # Stream output and log rclone messages
            for line in process.stdout:
                recent_lines.append(line)
                line_stripped = line.strip()

                waiting = quiet_watch.waiting_line(line)
                if waiting:
                    log_info(LogTags.RCLONE, f"{SYNC_RESULT_INDENT}{waiting}")

                # Track summary stats inline (avoids buffering all output lines)
                file_stats = _file_stats(line)
                if file_stats:
                    _stat_transferred = file_stats[0]
                    if defer_above is not None and not deferred_left and file_stats[1] - file_stats[0] > defer_above:
                        deferred_left = file_stats[1] - file_stats[0]
                        # The loop reads on to the end of rclone's output, so a file it fetched before stopping is still logged and counted
                        process.terminate()
                        stop_for_sure = threading.Timer(5, process.kill)
                        stop_for_sure.start()
                elif 'Transferred:' in line and '/' in line:
                    _stat_transfer_size = line.split('Transferred:', 1)[1].split('/')[0].strip()
                elif 'Elapsed time:' in line:
                    try:
                        _stat_elapsed = line.split('Elapsed time:')[1].strip()
                    except Exception:  # nosec B110
                        pass
                
                # Log rclone's INFO messages (file operations)
                if 'INFO  :' in line:
                    # Extract message after "INFO  :"
                    try:
                        msg = line.split('INFO  :')[1].strip()
                        # Only log meaningful operations (Copied, Not copying, etc.)
                        if any(keyword in msg for keyword in ['Copied', 'Not copying', 'Deleted', 'Renamed', 'There was nothing to transfer']):
                            log_info(LogTags.RCLONE, f"{SYNC_RESULT_INDENT}{msg}")
                    except Exception as parse_error:
                        log_debug(LogTags.RCLONE, f"Failed to parse rclone INFO line: {parse_error}")

                # Log rclone warnings (skip stats-related NOTICE lines)
                elif 'NOTICE:' in line or 'WARNING:' in line:
                    try:
                        if 'NOTICE:' in line:
                            msg = line.split('NOTICE:')[1].strip()
                            # Skip stats output (Transferred, Checks, etc.)
                            if msg and not any(skip in msg for skip in ['Transferred:', 'Checks:', 'Elapsed time']):
                                log_warning(LogTags.RCLONE, f"{SYNC_RESULT_INDENT}Notice: {msg}")
                        else:
                            msg = line.split('WARNING:')[1].strip()
                            if msg:
                                log_warning(LogTags.RCLONE, f"{SYNC_RESULT_INDENT}Warning: {msg}")
                    except Exception as parse_error:
                        log_debug(LogTags.RCLONE, f"Failed to parse rclone warning line: {parse_error}")
                
                # Log rclone errors
                elif 'ERROR :' in line or 'ERROR:' in line:
                    try:
                        msg = line.split('ERROR')[1].strip().lstrip(':').strip()
                        log_error(LogTags.RCLONE, f"Error: {msg}")
                    except Exception as parse_error:
                        log_debug(LogTags.RCLONE, f"Failed to parse rclone error line: {parse_error}")
                
                # Update on any meaningful rclone output for smooth progress
                if progress_callback and line_stripped:
                    update_progress = False
                    filename = None
                    phase = 'checking'
                    
                    # Parse for listing/checking phase from stats
                    if 'Listed' in line:
                        try:
                            # During initial listing: "Checks: 0 / 0, -, Listed 15863"
                            # During checking: "Checks: 2142 / 9963, 21%, Listed 19926"
                            listed_match = line.split('Listed')[1].strip().split()[0]
                            if listed_match.isdigit():
                                listed_count = int(listed_match)
                                
                                # Check if we're in listing phase (Checks: 0/0) or checking phase
                                if 'Checks:' in line:
                                    checks_part = line.split('Checks:')[1].split(',')[0].strip()
                                    if '/' in checks_part:
                                        current = checks_part.split('/')[0].strip()
                                        total = checks_part.split('/')[1].strip()
                                        
                                        if current.isdigit() and total.isdigit() and int(total) > 0:
                                            # Actual checking phase
                                            files_checked = files_compared = int(current)
                                            filename = f"Checking files: {current}/{total}"
                                            phase = 'checking'
                                            update_progress = True
                                        elif listed_count > 0:
                                            # Listing phase (Checks still 0/0). Keep message generic to avoid misleading counts.
                                            files_checked = listed_count
                                            filename = "Listing remote and local files..."
                                            phase = 'checking'
                                            update_progress = True
                        except Exception:
                            log_debug(LogTags.RCLONE, "Failed to parse rclone listing/checking stats line")
                    
                    # Parse for file operations from INFO messages
                    elif 'INFO  :' in line:
                        try:
                            parts = line.split('INFO  :')
                            if len(parts) > 1:
                                file_info = parts[1].strip()
                                # Skip progress summary lines
                                if not any(skip in file_info for skip in ['Transferred:', 'Checks:', 'Elapsed time', 'Transferring:', 'Checking:']):
                                    # Extract operation and filename
                                    if ':' in file_info:
                                        operation_and_file = file_info.split(':', 1)
                                        if len(operation_and_file) == 2:
                                            raw_filename = operation_and_file[0].strip()
                                            operation = operation_and_file[1].strip().lower()
                                            if raw_filename:
                                                file_display_name = Path(raw_filename).name or raw_filename
                                                filename = file_display_name if len(file_display_name) <= 200 else f"{file_display_name[:197]}..."
                                                if any(op in operation for op in ['copied', 'updated', 'renamed']):
                                                    files_transferred += 1
                                                    phase = 'transferring'
                                                    update_progress = True
                        except Exception as e:
                            log_debug(LogTags.RCLONE, f"Progress parse error: {e}")
                    
                    # Parse stats line for transfer count
                    elif file_stats:
                        new_count, new_total = file_stats
                        if new_count > files_transferred:
                            files_transferred = new_count
                            filename = f"{files_transferred} files transferred"
                            phase = 'transferring'
                            update_progress = True
                        # the files this run has to move, not the total in the drive
                        if new_total > 0:
                            transfer_total = new_total
                    
                    if update_progress:
                        progress_callback(filename or 'Processing...', files_checked, files_transferred, phase, transfer_total)
            
            process.wait()

            if deferred_left:
                stop_for_sure.cancel()
                log_info(LogTags.RCLONE, f"{SYNC_RESULT_INDENT}{deferred_left:,} files left to download: waiting for the other drives to finish")
                return {"success": False, "files_transferred": max(files_transferred, _stat_transferred), "deferred": True}

            if process.returncode == 0:
                # Use stats tracked inline during streaming
                # Prefer the rclone stats summary count; fall back to per-file INFO count
                transferred = max(files_transferred, _stat_transferred)
                checked = files_compared
                transfer_size = _stat_transfer_size
                elapsed_time = _stat_elapsed

                # Format completion summary
                summary_parts = []
                if transferred > 0:
                    if transfer_size:
                        summary_parts.append(f"{transferred} files downloaded ({transfer_size})")
                    else:
                        summary_parts.append(f"{transferred} files downloaded")
                if checked > 0:
                    summary_parts.append(f"{checked} already up to date")
                
                summary = ", ".join(summary_parts) if summary_parts else "No files to sync"
                if elapsed_time:
                    summary += f" in {elapsed_time}"
                
                log_success(LogTags.RCLONE, f"{SYNC_RESULT_INDENT}Completed: {summary}")
                # Persist any token refresh rclone performed back to the DB so the
                # next sync doesn't overwrite a freshly-refreshed token with the old one.
                if original_token:
                    self._sync_refreshed_token_to_db(original_token)
                return {"success": True, "files_transferred": transferred}
            else:
                error_output = ''.join(recent_lines)  # Last 50 lines (capped by deque)
                # errors were already logged line by line, so name the reason once instead of the whole tail
                reason = _failure_reason(recent_lines) or error_output
                log_error(LogTags.RCLONE, f"Failed: '{display_name}' - {reason}")
                auth_match = AUTH_FAILURE_RE.search(error_output)
                if auth_match:
                    auth_message = _auth_failure_message(auth_match.group(0))
                    log_error(LogTags.RCLONE, auth_message)
                    return {"success": False, "files_transferred": 0, "error": auth_message, "auth_failed": True}
                return {"success": False, "files_transferred": 0, "error": reason}

        except JobCancelled:
            # User stopped the sync — kill rclone so it doesn't run orphaned, then
            # propagate so the job finalizes as 'cancelled' rather than failed.
            _terminate_process(locals().get('process'))
            log_info(LogTags.RCLONE, f"Sync of '{display_name}' stopped by user")
            raise
        except Exception as e:
            import traceback
            log_error(LogTags.RCLONE, f"Error in sync_folder: {str(e)}\n{traceback.format_exc()}")
            return {"success": False, "files_transferred": 0}
    
    def list_files(self, drive_id: str, path: str = "") -> Optional[List[Dict[str, Any]]]:
        """List files in a Google Drive folder by folder ID"""
        try:
            if not self.rclone_binary:
                return None

            auth_args = self._get_drive_auth_args()
            if auth_args is None:
                return None
            
            remote_root = self._build_remote_root_path(drive_id)
            relative_path = self._sanitize_remote_relative_path(path)
            remote_path = f"{remote_root}{relative_path}" if relative_path else remote_root
            
            result = subprocess.run(  # nosec B603
                [
                    self.rclone_binary, 'lsjson', remote_path,
                    '--config', str(self.config_path),
                    *auth_args,
                ],
                capture_output=True,
                text=True,
                timeout=60
            )
            
            if result.returncode == 0:
                files = json.loads(result.stdout)
                return files
            else:
                log_error(LogTags.RCLONE, f"List failed: {result.stderr}")
                return None
                
        except Exception as e:
            import traceback
            log_error(LogTags.RCLONE, f"Error in list_files: {str(e)}\n{traceback.format_exc()}")
            return None

    def upload_folder(
        self,
        local_path: Path,
        drive_id: str,
        *,
        drive_name: Optional[str] = None,
        mode: str = "copy",
        progress_callback: Optional[UploadProgressCallback] = None,
    ) -> Dict[str, Any]:
        """Upload a local folder to a Google Drive folder using rclone copy/sync."""
        try:
            if not self.rclone_binary:
                return {"success": False, "error": "rclone executable not found"}

            auth_args = self._get_drive_auth_args()
            if auth_args is None:
                return {"success": False, "error": "Missing Google Drive credentials"}

            if not local_path.exists() or not local_path.is_dir():
                return {"success": False, "error": f"Local path not found: {local_path}"}

            sync_mode = mode.lower().strip()
            if sync_mode not in {"copy", "sync"}:
                sync_mode = "copy"

            remote_path = self._build_remote_root_path(drive_id)
            display_name = drive_name or drive_id

            log_info(LogTags.RCLONE, f"Uploading '{local_path}' -> '{display_name}' via rclone {sync_mode}")

            # Uploads may run hotter than downloads; fall back to the shared values when unset.
            upload_tps = settings.rclone_upload_tps_limit or settings.rclone_tps_limit
            upload_pacer = settings.rclone_upload_pacer_min_sleep or settings.rclone_pacer_min_sleep

            process = subprocess.Popen(  # nosec B603
                [
                    self.rclone_binary, sync_mode, str(local_path), remote_path,
                    '--config', str(self.config_path),
                    *auth_args,
                    *JUNK_FILTER_ARGS,  # Never push Synology/QNAP/OS metadata to a drive
                    # Mirror mode also prunes junk that reached the drive before these filters existed.
                    *(('--delete-excluded',) if sync_mode == 'sync' else ()),
                    '--fast-list',
                    f'--tpslimit={upload_tps}',
                    f'--drive-pacer-min-sleep={upload_pacer}',
                    f'--transfers={settings.rclone_upload_transfers}',
                    # Bigger chunks move large PSDs in FEWER requests, which helps throughput
                    # without adding to the write rate.
                    f'--drive-chunk-size={settings.rclone_upload_chunk_size}',
                    '--drive-stop-on-upload-limit',  # Fail fast on the 750GiB/day cap instead of retrying into a wall
                    '--check-first',
                    '--stats', '1s',
                    '--stats-log-level', 'NOTICE',
                    '-v',
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                universal_newlines=True,
            )

            recent_lines: Deque[str] = deque(maxlen=50)
            files_uploaded = 0
            total_files = sum(1 for path in local_path.rglob("*") if path.is_file())
            checks_re = re.compile(r"Checks:\s*([\d,]+)\s*/\s*([\d,]+)")
            listed_re = re.compile(r"Listed\s+([\d,]+)")
            max_listed = 0
            transfers_started = False

            if progress_callback:
                try:
                    progress_callback(0, max(total_files, 1), "start", f"Preparing upload ({sync_mode})")
                except Exception as callback_error:
                    log_warning(LogTags.RCLONE, f"Upload progress callback error: {callback_error}")

            for line in process.stdout:
                recent_lines.append(line)

                listed_match = listed_re.search(line)
                if listed_match:
                    try:
                        max_listed = max(max_listed, int(listed_match.group(1).replace(",", "")))
                    except Exception:  # nosec B110
                        pass

                # Once transfers begin, rclone reprints the now-final "Checks:" line in every
                # stats block. Reporting that as the checking phase overwrites the live upload
                # message once a second with a frozen "Checked X/Y" -- the bar looks stuck on
                # checking while files are in fact uploading.
                if not transfers_started and (
                    "now starting transfers" in line
                    or any(k in line for k in ("Copied (", "Updated (", "Renamed ("))
                ):
                    transfers_started = True

                checks_match = checks_re.search(line)
                if checks_match and progress_callback and not transfers_started:
                    try:
                        checked = int(checks_match.group(1).replace(",", ""))
                        checked_total = int(checks_match.group(2).replace(",", ""))
                        effective_total = max(total_files, checked_total, 1)
                        if checked <= 0:
                            progress_callback(
                                max_listed,
                                effective_total,
                                "listing",
                                "Listing remote and local files...",
                            )
                        else:
                            progress_callback(
                                min(checked, effective_total),
                                effective_total,
                                "checking",
                                f"Checked {checked:,}/{effective_total:,} files",
                            )
                    except Exception as callback_error:
                        log_warning(LogTags.RCLONE, f"Upload progress callback error: {callback_error}")

                file_stats = _file_stats(line)
                if file_stats and progress_callback:
                    try:
                        transferred_count, transferred_total = file_stats
                        # Nothing transferred yet means we're still listing/checking. --check-first
                        # prints "0 / 0" every second; emitting an uploading phase here pins the
                        # bar at the uploading floor for the rest of the run.
                        if transferred_count <= 0:
                            continue
                        transfers_started = True
                        effective_total = max(transferred_total, transferred_count, 1)
                        progress_callback(
                            min(transferred_count, effective_total),
                            effective_total,
                            "uploading_stats",
                            f"Transferred {transferred_count:,}/{effective_total:,} files",
                        )
                    except Exception as callback_error:
                        log_warning(LogTags.RCLONE, f"Upload progress callback error: {callback_error}")

                if 'INFO  :' in line:
                    try:
                        msg = line.split('INFO  :', 1)[1].strip()
                        if any(keyword in msg for keyword in ['Copied', 'Updated', 'Deleted', 'Renamed', 'There was nothing to transfer']):
                            log_info(LogTags.RCLONE, f"{SYNC_RESULT_INDENT}{msg}")
                            if any(keyword in msg for keyword in ['Copied', 'Updated', 'Renamed']):
                                files_uploaded += 1
                                if progress_callback:
                                    try:
                                        progress_callback(
                                            files_uploaded,
                                            max(total_files, files_uploaded, 1),
                                            "uploading_file",
                                            msg,
                                        )
                                    except Exception as callback_error:
                                        log_warning(LogTags.RCLONE, f"Upload progress callback error: {callback_error}")
                    except Exception:
                        log_debug(LogTags.RCLONE, "Failed to parse upload INFO line")
                elif 'NOTICE:' in line or 'WARNING:' in line:
                    try:
                        if 'NOTICE:' in line:
                            msg = line.split('NOTICE:', 1)[1].strip()
                            if msg and not any(skip in msg for skip in ['Transferred:', 'Checks:', 'Elapsed time']):
                                log_warning(LogTags.RCLONE, f"{SYNC_RESULT_INDENT}Notice: {msg}")
                        else:
                            msg = line.split('WARNING:', 1)[1].strip()
                            if msg:
                                log_warning(LogTags.RCLONE, f"{SYNC_RESULT_INDENT}Warning: {msg}")
                    except Exception:
                        log_debug(LogTags.RCLONE, "Failed to parse upload NOTICE/WARNING line")
                elif 'ERROR :' in line or 'ERROR:' in line:
                    try:
                        msg = line.split('ERROR', 1)[1].strip().lstrip(':').strip()
                        log_error(LogTags.RCLONE, f"Error: {msg}")
                    except Exception:
                        log_debug(LogTags.RCLONE, "Failed to parse upload ERROR line")

            process.wait()

            if process.returncode == 0:
                if progress_callback:
                    try:
                        final_total = max(total_files, files_uploaded, 1)
                        progress_callback(
                            final_total,
                            final_total,
                            "complete",
                            f"Upload complete to {display_name} ({sync_mode})",
                        )
                    except Exception as callback_error:
                        log_warning(LogTags.RCLONE, f"Upload progress callback error: {callback_error}")
                log_success(LogTags.RCLONE, f"{SYNC_RESULT_INDENT}Upload complete to '{display_name}' ({sync_mode})")
                return {"success": True, "mode": sync_mode, "files_uploaded": files_uploaded}

            error_output = ''.join(recent_lines).strip()
            log_error(LogTags.RCLONE, f"Upload failed to '{display_name}': {error_output}")
            return {"success": False, "mode": sync_mode, "error": error_output}
        except JobCancelled:
            _terminate_process(locals().get('process'))
            log_info(LogTags.RCLONE, f"Upload of '{display_name}' stopped by user")
            raise
        except Exception as e:
            import traceback
            log_error(LogTags.RCLONE, f"Error in upload_folder: {str(e)}\n{traceback.format_exc()}")
            return {"success": False, "error": str(e)}
    
    def upload_files(
        self,
        local_root: Path,
        drive_id: str,
        relative_paths: List[str],
        *,
        drive_name: Optional[str] = None,
        file_done_callback: Optional[Callable[[str, str], None]] = None,
    ) -> Dict[str, Any]:
        """Upload a named set of files under local_root in ONE rclone process.

        `--files-from` restricts the transfer to exactly these paths and `--no-traverse` keeps
        rclone from listing the destination, so this stays cheap against a big scope while paying
        process startup, auth and connection setup once instead of once per file. Nothing remote
        is ever deleted — stale names are left for the next full mirror sync.

        Returns the paths that made it and, for anything that didn't, why.
        """
        display_name = drive_name or drive_id
        list_file: Optional[Path] = None
        process = None
        try:
            if not self.rclone_binary:
                return {"success": False, "uploaded": [], "failed": {}, "error": "rclone executable not found"}

            auth_args = self._get_drive_auth_args()
            if auth_args is None:
                return {"success": False, "uploaded": [], "failed": {}, "error": "Missing Google Drive credentials"}

            failed: Dict[str, str] = {}
            wanted: List[str] = []
            for raw_path in relative_paths:
                relative_path = self._sanitize_remote_relative_path(raw_path)
                if not relative_path:
                    continue
                if not (local_root / relative_path).is_file():
                    failed[relative_path] = f"Local file not found: {local_root / relative_path}"
                    continue
                wanted.append(relative_path)

            if not wanted:
                return {"success": not failed, "uploaded": [], "failed": failed, "error": ""}

            remote_root = self._build_remote_root_path(drive_id)
            upload_tps = settings.rclone_upload_tps_limit or settings.rclone_tps_limit
            upload_pacer = settings.rclone_upload_pacer_min_sleep or settings.rclone_pacer_min_sleep

            # --files-from-raw, not --files-from: the latter treats a line starting with '#' or
            # ';' as a comment, and poster filenames can legitimately start with either.
            list_fd, list_name = tempfile.mkstemp(prefix="rclone-upload-", suffix=".txt", text=True)
            list_file = Path(list_name)
            with os.fdopen(list_fd, "w") as handle:
                handle.write("\n".join(wanted) + "\n")

            log_info(
                LogTags.RCLONE,
                f"Uploading {len(wanted)} file(s) from '{local_root}' to '{display_name}' via rclone copy (--files-from)",
            )

            process = subprocess.Popen(  # nosec B603
                [
                    self.rclone_binary, 'copy', str(local_root), remote_root,
                    '--config', str(self.config_path),
                    *auth_args,
                    '--files-from-raw', str(list_file),
                    # Checking each named file beats listing a scope holding thousands of others.
                    '--no-traverse',
                    f'--tpslimit={upload_tps}',
                    f'--drive-pacer-min-sleep={upload_pacer}',
                    f'--transfers={settings.rclone_upload_transfers}',
                    f'--drive-chunk-size={settings.rclone_upload_chunk_size}',
                    '--drive-stop-on-upload-limit',
                    '-v',
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                universal_newlines=True,
            )

            recent_lines: Deque[str] = deque(maxlen=50)
            transferred: set = set()
            wanted_set = set(wanted)

            for line in process.stdout:
                recent_lines.append(line)
                if 'INFO  :' not in line:
                    continue
                message = line.split('INFO  :', 1)[1].strip()
                # "<relative path>: Copied (new)" — rsplit so a colon inside the filename is safe.
                path_part, _, action = message.rpartition(': ')
                if not path_part or not any(
                    action.startswith(keyword) for keyword in ('Copied', 'Updated', 'Renamed', 'Unchanged')
                ):
                    continue
                if path_part not in wanted_set:
                    continue
                transferred.add(path_part)
                if file_done_callback:
                    try:
                        file_done_callback(path_part, action)
                    except JobCancelled:
                        raise
                    except Exception as callback_error:
                        log_warning(LogTags.RCLONE, f"Upload callback error: {callback_error}")

            process.wait()

            if process.returncode == 0:
                # rclone exits non-zero if any transfer failed, so a clean exit means every
                # requested file is on the drive -- including ones it skipped as unchanged.
                log_success(LogTags.RCLONE, f"{SYNC_RESULT_INDENT}Uploaded {len(wanted)} file(s) to '{display_name}'")
                return {"success": not failed, "uploaded": wanted, "failed": failed, "error": ""}

            error_output = ''.join(recent_lines).strip()
            for relative_path in wanted:
                if relative_path not in transferred:
                    failed[relative_path] = error_output or f"rclone exited with code {process.returncode}"
            log_error(LogTags.RCLONE, f"Upload to '{display_name}' failed: {error_output}")
            return {
                "success": False,
                "uploaded": sorted(transferred),
                "failed": failed,
                "error": error_output or f"rclone exited with code {process.returncode}",
            }
        except JobCancelled:
            _terminate_process(process)
            log_info(LogTags.RCLONE, f"Upload to '{display_name}' stopped by user")
            raise
        except Exception as e:
            import traceback
            log_error(LogTags.RCLONE, f"Error in upload_files: {str(e)}\n{traceback.format_exc()}")
            return {"success": False, "uploaded": [], "failed": {}, "error": str(e)}
        finally:
            if list_file is not None:
                try:
                    list_file.unlink()
                except OSError:  # nosec B110
                    pass

    
    def sync_multiple_folders(
        self,
        sync_tasks: List[Dict[str, Any]],
        max_workers: int = 1,
        progress_callback: Optional[BatchProgressCallback] = None,
    ) -> Dict[str, Dict[str, Any]]:
        """
        Sync multiple Google Drive folders, one after another or several side by side.

        Side by side the drives share rclone_tps_limit between them, and a drive with more than
        SIDE_BY_SIDE_FILES files left to fetch steps aside and syncs alone afterwards at the full rate.
        Their log lines are written in drive order, as if they had run one after another.

        Args:
            sync_tasks: List of dicts with 'drive_id', 'drive_name', 'local_folder', and optional
                        'task_index' / 'exclude_dirs'
            max_workers: Most drives synced at once (default 1 for one after another)
            progress_callback: Optional callback function(task_index, drive_name, filename, files_checked,
                             files_transferred, phase) for file transfer progress during each drive sync.
                             A drive's last call has phase 'done'; one that steps aside says 'waiting' first.

        Returns:
            Dictionary mapping drive_id to sync result
        """
        results = {}
        auth_error: List[str] = []  # filled by the first drive whose credentials are refused
        workers = max(1, min(max_workers, len(sync_tasks)))
        shared = {'tps_limit': settings.rclone_tps_limit / workers, 'defer_above': SIDE_BY_SIDE_FILES} if workers > 1 else {}
        turns = _LogTurns()

        def sync_single_drive(task: Dict[str, Any], **limits: Any) -> Tuple[str, Dict[str, Any]]:
            """Helper function to sync a single drive"""
            drive_id = task['drive_id']
            drive_name = task['drive_name']
            local_folder = task['local_folder']
            task_index = task.get('task_index', 0)
            exclude_dirs = task.get('exclude_dirs')

            # If the batch was stopped, abort before starting this drive's rclone
            # process so a cancelled Sync All doesn't briefly spin up the next drive.
            batch_job_id = task.get('job_id')
            if batch_job_id is not None:
                check_cancelled(batch_job_id)

            # Create a callback that includes the task index
            # sync_folder calls with: (filename, files_checked, files_transferred, phase)
            file_callback = None
            if progress_callback:
                file_callback = lambda filename, files_checked, files_transferred, phase, transfer_total=0: progress_callback(task_index, drive_name, filename, files_checked, files_transferred, phase, transfer_total)

            # refused credentials fail every drive the same way, so don't launch the rest
            if auth_error:
                result = {'success': False, 'files_transferred': 0, 'error': auth_error[0], 'skipped': True}
            else:
                try:
                    result = self.sync_folder(drive_id, local_folder, drive_name=drive_name, progress_callback=file_callback, exclude_dirs=exclude_dirs, **limits)
                    if result.get('auth_failed') and not auth_error:
                        auth_error.append(result.get('error') or "Google Drive credentials were refused")
                except JobCancelled:
                    # Propagate so the whole batch aborts instead of marking this
                    # drive failed and moving on to the next one.
                    raise
                except Exception as e:
                    log_error(LogTags.RCLONE, f"Exception syncing {drive_name}: {str(e)}")
                    result = {'success': False, 'error': str(e)}
            if file_callback:
                file_callback('', 0, 0, 'waiting' if result.get('deferred') else 'done')
            return drive_id, {**result, 'drive_name': drive_name}

        def in_turn(position: int, task: Dict[str, Any]) -> Tuple[str, Dict[str, Any]]:
            """One drive of several at once: its log lines wait for their turn."""
            hold_lines(lambda line: turns.write(position, line))
            try:
                return sync_single_drive(task, **shared)
            finally:
                hold_lines(None)
                turns.done(position)

        try:
            with ThreadPoolExecutor(max_workers=workers) as executor:
                # Submit all tasks
                if workers > 1:
                    future_to_task = {executor.submit(in_turn, position, task): task for position, task in enumerate(sync_tasks)}
                else:
                    future_to_task = {executor.submit(sync_single_drive, task): task for task in sync_tasks}

                # Collect results as they complete
                for future in as_completed(future_to_task):
                    try:
                        drive_id, result = future.result()
                        results[drive_id] = result
                    except JobCancelled:
                        # Stop requested — drop any drives that haven't started yet and
                        # abort the batch so the job finalizes as cancelled.
                        for pending_future in future_to_task:
                            pending_future.cancel()
                        raise
                    except Exception as e:
                        task = future_to_task[future]
                        log_error(LogTags.RCLONE, f"Exception for {task['drive_name']}: {str(e)}")
                        results[task['drive_id']] = {'success': False, 'error': str(e)}
        finally:
            turns.flush()

        # The drives that stepped aside, one at a time at the full rate
        for task in sync_tasks:
            earlier = results.get(task['drive_id'], {})
            if earlier.get('deferred'):
                drive_id, result = sync_single_drive(task)
                results[drive_id] = {**result, 'files_transferred': result.get('files_transferred', 0) + earlier.get('files_transferred', 0)}

        successful = sum(1 for r in results.values() if r.get('success', False))
        skipped = sum(1 for r in results.values() if r.get('skipped'))
        if skipped:
            log_warning(LogTags.RCLONE, f"Skipped {skipped} remaining drive(s) that would fail the same way")
        summary = f"Batch sync completed: {successful}/{len(sync_tasks)} drives synced successfully"
        if successful == len(sync_tasks):
            log_success(LogTags.RCLONE, summary)
        else:
            log_warning(LogTags.RCLONE, summary)
        
        return results


