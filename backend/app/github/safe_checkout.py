"""
RepoMind GitHub Integration – Race-Resistant Checkout Traversal
================================================================
Eliminates TOCTOU symlink/reparse-point traversal and file-replacement races
during Git fallback checkout extraction by keeping operations pinned to
single-owner kernel handles/file descriptors rather than pathname re-opens.

Handle Ownership Model:
  - Every opened Win32 HANDLE is immediately wrapped in `_OwnedWinHandle`, and every
    POSIX fd is wrapped in `_OwnedPosixFd`.
  - Each wrapper owns at most one raw handle/fd, clears its internal slot atomically
    before invoking OS close, and guarantees the underlying OS handle is closed
    AT MOST ONCE (never double-closed, even on exceptions or early generator close).
  - Subdirectory handle queues use `collections.deque` with `popleft()` ownership
    transfer into a `with` block, so a directory handle is never closed twice and never
    closed while an active traversal frame still owns it.

Windows (`os.name == "nt"`):
  - Opens checkout root with FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT.
  - Lists entries directly from open directory handles via NtQueryDirectoryFile.
  - Opens each child strictly relative to its pinned parent handle via NtOpenFile
    (FILE_OPEN_REPARSE_POINT | FILE_SYNCHRONOUS_IO_NONALERT).
  - Validates the OPENED handle itself before traversal/reading:
      * GetFileType == FILE_TYPE_DISK
      * GetFileInformationByHandleEx(FileAttributeTagInfo): rejects reparse points & tags
      * GetFileInformationByHandle: volume serial match & nNumberOfLinks == 1 on files
      * GetFinalPathNameByHandleW: exact expected child path & checkout-root containment
  - Reads file bytes directly from the validated open handle via kernel32.ReadFile.

POSIX (`os.name != "nt"`):
  - Opens directories and files relative to pinned directory fds (`dir_fd + O_NOFOLLOW`)
    and validates `os.fstat()` type, device, and `st_nlink == 1`.
"""

from collections import deque
from dataclasses import dataclass
import ntpath
import os
import stat
from typing import Callable, Deque, Generator, List, Optional, Tuple

from app.code_analysis.file_filter import (
    is_binary_extension,
    is_file_ignored,
    is_file_oversized,
)
from app.core.logging import get_logger

logger = get_logger(__name__)


@dataclass
class SafeFileEntry:
    """Validated regular file entry extracted from an isolated checkout handle."""
    rel_path: str
    size_bytes: int
    extension: str
    is_binary: bool
    is_ignored: bool
    content: Optional[str]


def _decode_source_bytes(raw_bytes: bytes, max_size_bytes: int) -> Tuple[Optional[str], bool]:
    """Decode bounded file bytes to text or flag binary/oversized content safely."""
    if len(raw_bytes) > max_size_bytes:
        return None, False
    if b"\x00" in raw_bytes:
        return None, True
    try:
        return raw_bytes.decode("utf-8"), False
    except UnicodeDecodeError:
        return raw_bytes.decode("latin-1"), False


def _validate_single_segment_name(name: str) -> bool:
    """Reject empty, '.', '..', null bytes, or embedded path separators."""
    if not name or name in (".", ".."):
        return False
    if "/" in name or "\\" in name or "\x00" in name:
        return False
    return True


# ---------------------------------------------------------------------------
# Windows Handle-Pinned Kernel Implementation
# ---------------------------------------------------------------------------

if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _ntdll = ctypes.WinDLL("ntdll")

    INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
    GENERIC_READ = 0x80000000
    FILE_LIST_DIRECTORY = 0x0001
    FILE_READ_ATTRIBUTES = 0x0080
    SYNCHRONIZE = 0x00100000
    FILE_SHARE_ALL = 0x00000007
    OPEN_EXISTING = 3
    FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
    FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000

    FILE_DIRECTORY_FILE = 0x00000001
    FILE_SYNCHRONOUS_IO_NONALERT = 0x00000020
    FILE_NON_DIRECTORY_FILE = 0x00000040
    FILE_OPEN_REPARSE_POINT = 0x00200000

    FILE_ATTRIBUTE_DIRECTORY = 0x00000010
    FILE_ATTRIBUTE_DEVICE = 0x00000040
    FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400

    FILE_TYPE_DISK = 0x0001
    FILE_NAME_NORMALIZED = 0x0
    FILE_ATTRIBUTE_TAG_INFO_CLASS = 9
    FILE_DIRECTORY_INFO_CLASS = 1
    OBJ_CASE_INSENSITIVE = 0x00000040
    STATUS_NO_MORE_FILES = 0x80000006

    class UNICODE_STRING(ctypes.Structure):
        _fields_ = [
            ("Length", wintypes.USHORT),
            ("MaximumLength", wintypes.USHORT),
            ("Buffer", wintypes.LPWSTR),
        ]

    class OBJECT_ATTRIBUTES(ctypes.Structure):
        _fields_ = [
            ("Length", wintypes.ULONG),
            ("RootDirectory", wintypes.HANDLE),
            ("ObjectName", ctypes.POINTER(UNICODE_STRING)),
            ("Attributes", wintypes.ULONG),
            ("SecurityDescriptor", ctypes.c_void_p),
            ("SecurityQualityOfService", ctypes.c_void_p),
        ]

    class IO_STATUS_BLOCK(ctypes.Structure):
        _fields_ = [
            ("Status", ctypes.c_long),
            ("Information", ctypes.c_size_t),
        ]

    class FILE_ATTRIBUTE_TAG_INFO(ctypes.Structure):
        _fields_ = [
            ("FileAttributes", wintypes.DWORD),
            ("ReparseTag", wintypes.DWORD),
        ]

    class BY_HANDLE_FILE_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("dwFileAttributes", wintypes.DWORD),
            ("ftCreationTime", wintypes.FILETIME),
            ("ftLastAccessTime", wintypes.FILETIME),
            ("ftLastWriteTime", wintypes.FILETIME),
            ("dwVolumeSerialNumber", wintypes.DWORD),
            ("nFileSizeHigh", wintypes.DWORD),
            ("nFileSizeLow", wintypes.DWORD),
            ("nNumberOfLinks", wintypes.DWORD),
            ("nFileIndexHigh", wintypes.DWORD),
            ("nFileIndexLow", wintypes.DWORD),
        ]

    class FILE_DIRECTORY_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("NextEntryOffset", wintypes.ULONG),
            ("FileIndex", wintypes.ULONG),
            ("CreationTime", ctypes.c_int64),
            ("LastAccessTime", ctypes.c_int64),
            ("LastWriteTime", ctypes.c_int64),
            ("ChangeTime", ctypes.c_int64),
            ("EndOfFile", ctypes.c_int64),
            ("AllocationSize", ctypes.c_int64),
            ("FileAttributes", wintypes.ULONG),
            ("FileNameLength", wintypes.ULONG),
            ("FileName", wintypes.WCHAR * 1),
        ]

    _kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    _kernel32.CreateFileW.restype = wintypes.HANDLE

    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL

    _kernel32.GetFinalPathNameByHandleW.argtypes = [
        wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD,
    ]
    _kernel32.GetFinalPathNameByHandleW.restype = wintypes.DWORD

    _kernel32.GetFileInformationByHandleEx.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
    ]
    _kernel32.GetFileInformationByHandleEx.restype = wintypes.BOOL

    _kernel32.GetFileInformationByHandle.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(BY_HANDLE_FILE_INFORMATION),
    ]
    _kernel32.GetFileInformationByHandle.restype = wintypes.BOOL

    _kernel32.GetFileType.argtypes = [wintypes.HANDLE]
    _kernel32.GetFileType.restype = wintypes.DWORD

    _kernel32.GetFileSizeEx.argtypes = [wintypes.HANDLE, ctypes.POINTER(ctypes.c_int64)]
    _kernel32.GetFileSizeEx.restype = wintypes.BOOL

    _kernel32.ReadFile.argtypes = [
        wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p,
    ]
    _kernel32.ReadFile.restype = wintypes.BOOL

    _ntdll.NtOpenFile.argtypes = [
        ctypes.POINTER(wintypes.HANDLE), wintypes.ULONG, ctypes.POINTER(OBJECT_ATTRIBUTES),
        ctypes.POINTER(IO_STATUS_BLOCK), wintypes.ULONG, wintypes.ULONG,
    ]
    _ntdll.NtOpenFile.restype = ctypes.c_long

    _ntdll.NtQueryDirectoryFile.argtypes = [
        wintypes.HANDLE, wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
        ctypes.POINTER(IO_STATUS_BLOCK), ctypes.c_void_p, wintypes.ULONG,
        ctypes.c_int, wintypes.BOOLEAN, ctypes.c_void_p, wintypes.BOOLEAN,
    ]
    _ntdll.NtQueryDirectoryFile.restype = ctypes.c_long

    def _win_close_handle(h: Optional[int]) -> None:
        if h is not None and h != INVALID_HANDLE_VALUE and h != 0:
            _kernel32.CloseHandle(h)

    class _OwnedWinHandle:
        """
        Single-owner RAII wrapper for a Win32 kernel HANDLE.
        Guarantees the underlying handle is closed AT MOST ONCE, preventing
        double-close hazards after kernel handle table slot reuse.
        """

        __slots__ = ("_handle",)

        def __init__(self, handle: Optional[int]):
            if handle is None or handle == INVALID_HANDLE_VALUE or handle == 0:
                self._handle: Optional[int] = None
            else:
                self._handle = int(handle)

        @property
        def is_valid(self) -> bool:
            return self._handle is not None

        @property
        def raw(self) -> int:
            if self._handle is None:
                raise ValueError("Attempted to use an invalid or already-closed Win32 handle.")
            return self._handle

        def close(self) -> None:
            """Close handle at most once, clearing state before calling CloseHandle."""
            h = self._handle
            if h is not None:
                self._handle = None
                _win_close_handle(h)

        def __enter__(self) -> "_OwnedWinHandle":
            return self

        def __exit__(self, exc_type, exc_val, exc_tb) -> None:
            self.close()

    def _win_get_final_path(h: int) -> Optional[str]:
        """Query Windows normalized final path strictly from an open kernel HANDLE."""
        size = 512
        for _ in range(4):
            buf = ctypes.create_unicode_buffer(size)
            n = _kernel32.GetFinalPathNameByHandleW(h, buf, size, FILE_NAME_NORMALIZED)
            if n == 0:
                return None
            if n < size:
                return buf.value[:n]
            size = n + 1
        return None

    def _win_get_handle_attributes(h: int) -> Optional[Tuple[int, int]]:
        """Query (FileAttributes, ReparseTag) directly from an open kernel HANDLE."""
        info = FILE_ATTRIBUTE_TAG_INFO()
        ok = _kernel32.GetFileInformationByHandleEx(
            h, FILE_ATTRIBUTE_TAG_INFO_CLASS, ctypes.byref(info), ctypes.sizeof(info)
        )
        if not ok:
            return None
        return int(info.FileAttributes), int(info.ReparseTag)

    def _win_get_volume_and_links(h: int) -> Optional[Tuple[int, int]]:
        """Query (VolumeSerialNumber, NumberOfLinks) directly from an open kernel HANDLE."""
        info = BY_HANDLE_FILE_INFORMATION()
        if not _kernel32.GetFileInformationByHandle(h, ctypes.byref(info)):
            return None
        return int(info.dwVolumeSerialNumber), int(info.nNumberOfLinks)

    def _win_validate_opened_handle(
        h: int,
        root_final_norm: str,
        root_vol_serial: int,
        expected_final_path: str,
        expect_dir: bool,
    ) -> bool:
        """
        Validate an ALREADY-OPENED kernel HANDLE before trusting or reading from it:
          1. Confirm FileType is FILE_TYPE_DISK (never pipe, COM, or device).
          2. Confirm NO FILE_ATTRIBUTE_REPARSE_POINT or ReparseTag != 0.
          3. Confirm exact directory vs regular-file attribute bit and no device bit.
          4. Confirm handle volume matches checkout root volume and nNumberOfLinks == 1 for files.
          5. Confirm GetFinalPathNameByHandleW(h) matches expected_final_path and is
             strictly contained inside root_final_norm.
        """
        if _kernel32.GetFileType(h) != FILE_TYPE_DISK:
            return False

        attr_res = _win_get_handle_attributes(h)
        if attr_res is None:
            return False
        attrs, reparse_tag = attr_res

        if (attrs & FILE_ATTRIBUTE_REPARSE_POINT) != 0 or reparse_tag != 0:
            return False
        if (attrs & FILE_ATTRIBUTE_DEVICE) != 0:
            return False

        is_dir = (attrs & FILE_ATTRIBUTE_DIRECTORY) != 0
        if expect_dir != is_dir:
            return False

        vol_links = _win_get_volume_and_links(h)
        if vol_links is None:
            return False
        vol_serial, num_links = vol_links
        if vol_serial != root_vol_serial:
            return False
        if not expect_dir and num_links != 1:
            return False

        final_path = _win_get_final_path(h)
        if not final_path:
            return False

        final_norm = ntpath.normcase(final_path.rstrip("\\"))
        expected_norm = ntpath.normcase(expected_final_path.rstrip("\\"))
        if final_norm != expected_norm:
            return False

        try:
            if ntpath.commonpath([root_final_norm, final_norm]) != root_final_norm:
                return False
        except ValueError:
            return False

        return True

    def _win_nt_open_relative(
        parent_handle: int,
        child_name: str,
        desired_access: int,
        open_options: int,
    ) -> _OwnedWinHandle:
        """Open a direct child entry strictly relative to parent_handle as a single-owner wrapper."""
        if not _validate_single_segment_name(child_name):
            return _OwnedWinHandle(None)

        name_buf = ctypes.create_unicode_buffer(child_name)
        byte_len = len(child_name) * 2
        us = UNICODE_STRING()
        us.Length = byte_len
        us.MaximumLength = byte_len + 2
        us.Buffer = ctypes.cast(name_buf, wintypes.LPWSTR)

        oa = OBJECT_ATTRIBUTES()
        oa.Length = ctypes.sizeof(OBJECT_ATTRIBUTES)
        oa.RootDirectory = parent_handle
        oa.ObjectName = ctypes.pointer(us)
        oa.Attributes = OBJ_CASE_INSENSITIVE
        oa.SecurityDescriptor = None
        oa.SecurityQualityOfService = None

        iosb = IO_STATUS_BLOCK()
        child_h = wintypes.HANDLE()
        status = _ntdll.NtOpenFile(
            ctypes.byref(child_h),
            desired_access,
            ctypes.byref(oa),
            ctypes.byref(iosb),
            FILE_SHARE_ALL,
            open_options,
        )
        if status != 0 or not child_h.value or child_h.value == INVALID_HANDLE_VALUE:
            return _OwnedWinHandle(None)
        return _OwnedWinHandle(int(child_h.value))

    def _win_list_directory_handle(h_dir: int) -> List[str]:
        """Enumerate direct child names strictly from an open directory handle."""
        buf_size = 65536
        buf = ctypes.create_string_buffer(buf_size)
        iosb = IO_STATUS_BLOCK()
        names: List[str] = []
        restart = True
        name_offset = FILE_DIRECTORY_INFORMATION.FileName.offset

        while True:
            status = _ntdll.NtQueryDirectoryFile(
                h_dir, None, None, None, ctypes.byref(iosb),
                buf, buf_size, FILE_DIRECTORY_INFO_CLASS, False, None, restart,
            )
            restart = False
            code = status & 0xFFFFFFFF
            if code == STATUS_NO_MORE_FILES:
                break
            if code != 0:
                raise OSError(f"NtQueryDirectoryFile failed with NTSTATUS={hex(code)}")

            offset = 0
            base_addr = ctypes.addressof(buf)
            while True:
                info = FILE_DIRECTORY_INFORMATION.from_address(base_addr + offset)
                char_count = info.FileNameLength // 2
                entry_name = ctypes.wstring_at(base_addr + offset + name_offset, char_count)
                if _validate_single_segment_name(entry_name):
                    names.append(entry_name)
                if info.NextEntryOffset == 0:
                    break
                offset += info.NextEntryOffset

        return sorted(names)

    def _win_read_handle_bounded(h_file: int, limit_plus_one: int) -> Optional[bytes]:
        """Read up to limit_plus_one bytes directly from a validated open HANDLE."""
        chunks: List[bytes] = []
        total = 0
        chunk_buf = ctypes.create_string_buffer(65536)

        while total < limit_plus_one:
            to_read = min(65536, limit_plus_one - total)
            bytes_read = wintypes.DWORD(0)
            ok = _kernel32.ReadFile(h_file, chunk_buf, to_read, ctypes.byref(bytes_read), None)
            if not ok:
                return None
            if bytes_read.value == 0:
                break
            chunks.append(chunk_buf.raw[:bytes_read.value])
            total += bytes_read.value

        return b"".join(chunks)

    def _iter_safe_windows(
        root_dir: str,
        max_files: int,
        max_size_bytes: int,
        on_after_dir_list: Optional[Callable[[str, List[str]], None]] = None,
    ) -> Generator[Tuple[Optional[SafeFileEntry], bool], None, None]:
        """
        Walk checkout directory tree strictly via single-owner pinned Windows handles.
        """
        raw_root = _kernel32.CreateFileW(
            root_dir,
            FILE_LIST_DIRECTORY | FILE_READ_ATTRIBUTES | SYNCHRONIZE,
            FILE_SHARE_ALL,
            None,
            OPEN_EXISTING,
            FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT,
            None,
        )
        root_owner = _OwnedWinHandle(raw_root)
        if not root_owner.is_valid:
            raise OSError("Failed to open checkout root directory handle safely.")

        emitted = 0
        truncated = False

        with root_owner:
            attr_res = _win_get_handle_attributes(root_owner.raw)
            vol_res = _win_get_volume_and_links(root_owner.raw)
            root_final = _win_get_final_path(root_owner.raw)
            if (
                _kernel32.GetFileType(root_owner.raw) != FILE_TYPE_DISK
                or attr_res is None
                or (attr_res[0] & FILE_ATTRIBUTE_REPARSE_POINT) != 0
                or attr_res[1] != 0
                or (attr_res[0] & FILE_ATTRIBUTE_DIRECTORY) == 0
                or vol_res is None
                or not root_final
            ):
                raise OSError("Checkout root failed handle-level reparse/directory verification.")

            root_final_clean = root_final.rstrip("\\")
            root_final_norm = ntpath.normcase(root_final_clean)
            root_vol_serial = vol_res[0]

            def walk_handle(
                dir_owner: _OwnedWinHandle,
                dir_final_clean: str,
                rel_prefix: str,
            ) -> Generator[Tuple[Optional[SafeFileEntry], bool], None, None]:
                nonlocal emitted, truncated
                entries = _win_list_directory_handle(dir_owner.raw)
                if on_after_dir_list is not None:
                    on_after_dir_list(rel_prefix, list(entries))

                # Owned handles queued for child traversal; drained via popleft() so each
                # child has exactly ONE active owner at any point in time.
                child_queue: Deque[Tuple[_OwnedWinHandle, str, str]] = deque()
                try:
                    for entry_name in entries:
                        if truncated or emitted >= max_files:
                            truncated = True
                            break

                        rel_path = f"{rel_prefix}/{entry_name}" if rel_prefix else entry_name
                        expected_child_final = f"{dir_final_clean}\\{entry_name}"

                        obj_owner = _win_nt_open_relative(
                            dir_owner.raw,
                            entry_name,
                            FILE_READ_ATTRIBUTES | SYNCHRONIZE,
                            FILE_OPEN_REPARSE_POINT | FILE_SYNCHRONOUS_IO_NONALERT,
                        )
                        if not obj_owner.is_valid:
                            logger.warning("git_unsafe_or_missing_entry_skipped", path=rel_path)
                            continue

                        with obj_owner:
                            attr_pair = _win_get_handle_attributes(obj_owner.raw)
                            if attr_pair is None:
                                continue
                            obj_attrs, obj_reparse = attr_pair

                            if (obj_attrs & FILE_ATTRIBUTE_REPARSE_POINT) != 0 or obj_reparse != 0:
                                logger.warning(
                                    "git_reparse_point_rejected",
                                    path=rel_path,
                                    reparse_tag=hex(obj_reparse),
                                )
                                continue

                            is_dir_entry = (obj_attrs & FILE_ATTRIBUTE_DIRECTORY) != 0
                            if is_dir_entry:
                                if not _win_validate_opened_handle(
                                    obj_owner.raw,
                                    root_final_norm,
                                    root_vol_serial,
                                    expected_child_final,
                                    expect_dir=True,
                                ):
                                    logger.warning("git_directory_handle_validation_failed", path=rel_path)
                                    continue
                                if rel_path == ".git" or is_file_ignored(f"{rel_path}/", is_dir=True):
                                    continue

                                sub_owner = _win_nt_open_relative(
                                    dir_owner.raw,
                                    entry_name,
                                    FILE_LIST_DIRECTORY | FILE_READ_ATTRIBUTES | SYNCHRONIZE,
                                    FILE_DIRECTORY_FILE | FILE_OPEN_REPARSE_POINT | FILE_SYNCHRONOUS_IO_NONALERT,
                                )
                                if not sub_owner.is_valid:
                                    logger.warning("git_subdir_reopen_rejected", path=rel_path)
                                    continue
                                if not _win_validate_opened_handle(
                                    sub_owner.raw,
                                    root_final_norm,
                                    root_vol_serial,
                                    expected_child_final,
                                    expect_dir=True,
                                ):
                                    sub_owner.close()
                                    logger.warning("git_subdir_handle_validation_failed", path=rel_path)
                                    continue
                                child_queue.append((sub_owner, expected_child_final, rel_path))
                            else:
                                if not _win_validate_opened_handle(
                                    obj_owner.raw,
                                    root_final_norm,
                                    root_vol_serial,
                                    expected_child_final,
                                    expect_dir=False,
                                ):
                                    logger.warning("git_file_handle_validation_failed", path=rel_path)
                                    continue

                                size_li = ctypes.c_int64(0)
                                file_size = (
                                    int(size_li.value)
                                    if _kernel32.GetFileSizeEx(obj_owner.raw, ctypes.byref(size_li))
                                    else 0
                                )

                                _, ext = os.path.splitext(entry_name.lower())
                                is_bin = is_binary_extension(rel_path)
                                is_ign = is_file_ignored(rel_path, is_dir=False)
                                oversized = is_file_oversized(file_size, max_size_bytes=max_size_bytes)

                                content: Optional[str] = None
                                if not is_bin and not is_ign and not oversized:
                                    read_owner = _win_nt_open_relative(
                                        dir_owner.raw,
                                        entry_name,
                                        GENERIC_READ | FILE_READ_ATTRIBUTES | SYNCHRONIZE,
                                        FILE_NON_DIRECTORY_FILE | FILE_OPEN_REPARSE_POINT | FILE_SYNCHRONOUS_IO_NONALERT,
                                    )
                                    if not read_owner.is_valid:
                                        logger.warning("git_file_read_open_rejected", path=rel_path)
                                        continue
                                    with read_owner:
                                        if not _win_validate_opened_handle(
                                            read_owner.raw,
                                            root_final_norm,
                                            root_vol_serial,
                                            expected_child_final,
                                            expect_dir=False,
                                        ):
                                            logger.warning("git_read_handle_validation_failed", path=rel_path)
                                            continue
                                        read_sz_li = ctypes.c_int64(0)
                                        if _kernel32.GetFileSizeEx(read_owner.raw, ctypes.byref(read_sz_li)):
                                            file_size = int(read_sz_li.value)
                                        if not is_file_oversized(file_size, max_size_bytes=max_size_bytes):
                                            raw_bytes = _win_read_handle_bounded(read_owner.raw, max_size_bytes + 1)
                                            if raw_bytes is not None:
                                                content, detected_bin = _decode_source_bytes(raw_bytes, max_size_bytes)
                                                if detected_bin:
                                                    is_bin = True
                                                    content = None

                                emitted += 1
                                yield (
                                    SafeFileEntry(
                                        rel_path=rel_path,
                                        size_bytes=file_size,
                                        extension=ext,
                                        is_binary=is_bin,
                                        is_ignored=is_ign,
                                        content=content,
                                    ),
                                    False,
                                )

                    while child_queue:
                        sub_owner, sub_final, sub_rel = child_queue.popleft()
                        with sub_owner:
                            if not truncated and emitted < max_files:
                                yield from walk_handle(sub_owner, sub_final, sub_rel)
                finally:
                    # Only unpopped child handles remain here; closed strictly once
                    while child_queue:
                        rem_owner, _, _ = child_queue.popleft()
                        rem_owner.close()

            yield from walk_handle(root_owner, root_final_clean, "")
            if truncated:
                yield (None, True)


# ---------------------------------------------------------------------------
# POSIX Handle-Relative Implementation (dir_fd + O_NOFOLLOW)
# ---------------------------------------------------------------------------

class _OwnedPosixFd:
    """Single-owner RAII wrapper for a POSIX file descriptor (closed at most once)."""

    __slots__ = ("_fd",)

    def __init__(self, fd: Optional[int]):
        self._fd: Optional[int] = int(fd) if fd is not None and fd >= 0 else None

    @property
    def raw(self) -> int:
        if self._fd is None:
            raise ValueError("Attempted to access closed POSIX fd.")
        return self._fd

    def close(self) -> None:
        fd = self._fd
        if fd is not None:
            self._fd = None
            os.close(fd)

    def __enter__(self) -> "_OwnedPosixFd":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()


def _iter_safe_posix(
    root_dir: str,
    max_files: int,
    max_size_bytes: int,
    on_after_dir_list: Optional[Callable[[str, List[str]], None]] = None,
) -> Generator[Tuple[Optional[SafeFileEntry], bool], None, None]:
    """Walk checkout directory tree strictly via single-owner dir_fd + O_NOFOLLOW on POSIX."""
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    file_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)

    root_owner = _OwnedPosixFd(os.open(root_dir, dir_flags))
    emitted = 0
    truncated = False

    with root_owner:
        root_stat = os.fstat(root_owner.raw)
        if not stat.S_ISDIR(root_stat.st_mode):
            raise OSError("Checkout root is not a real directory.")
        root_dev = root_stat.st_dev

        def walk_fd(
            dir_owner: _OwnedPosixFd,
            rel_prefix: str,
        ) -> Generator[Tuple[Optional[SafeFileEntry], bool], None, None]:
            nonlocal emitted, truncated
            names = sorted(
                entry.name
                for entry in os.scandir(dir_owner.raw)
                if _validate_single_segment_name(entry.name)
            )
            if on_after_dir_list is not None:
                on_after_dir_list(rel_prefix, list(names))

            sub_queue: Deque[Tuple[_OwnedPosixFd, str]] = deque()
            try:
                for entry_name in names:
                    if truncated or emitted >= max_files:
                        truncated = True
                        break

                    rel_path = f"{rel_prefix}/{entry_name}" if rel_prefix else entry_name
                    try:
                        st = os.lstat(entry_name, dir_fd=dir_owner.raw)
                    except OSError:
                        continue

                    if stat.S_ISLNK(st.st_mode):
                        logger.warning("git_posix_symlink_rejected", path=rel_path)
                        continue

                    if stat.S_ISDIR(st.st_mode):
                        if rel_path == ".git" or is_file_ignored(f"{rel_path}/", is_dir=True):
                            continue
                        try:
                            sub_owner = _OwnedPosixFd(os.open(entry_name, dir_flags, dir_fd=dir_owner.raw))
                        except OSError:
                            logger.warning("git_posix_dir_open_rejected", path=rel_path)
                            continue
                        sub_st = os.fstat(sub_owner.raw)
                        if not stat.S_ISDIR(sub_st.st_mode) or sub_st.st_dev != root_dev:
                            sub_owner.close()
                            logger.warning("git_posix_dir_validation_failed", path=rel_path)
                            continue
                        sub_queue.append((sub_owner, rel_path))
                    elif stat.S_ISREG(st.st_mode):
                        try:
                            file_owner = _OwnedPosixFd(os.open(entry_name, file_flags, dir_fd=dir_owner.raw))
                        except OSError:
                            logger.warning("git_posix_file_open_rejected", path=rel_path)
                            continue

                        file_size = 0
                        content: Optional[str] = None
                        is_bin = is_binary_extension(rel_path)
                        is_ign = is_file_ignored(rel_path, is_dir=False)
                        _, ext = os.path.splitext(entry_name.lower())

                        with file_owner:
                            f_st = os.fstat(file_owner.raw)
                            if not stat.S_ISREG(f_st.st_mode) or f_st.st_dev != root_dev or f_st.st_nlink != 1:
                                logger.warning("git_posix_file_validation_failed", path=rel_path)
                                continue
                            file_size = int(f_st.st_size)
                            if not is_bin and not is_ign and not is_file_oversized(file_size, max_size_bytes=max_size_bytes):
                                with os.fdopen(file_owner.raw, "rb", closefd=False) as rf:
                                    raw_bytes = rf.read(max_size_bytes + 1)
                                content, detected_bin = _decode_source_bytes(raw_bytes, max_size_bytes)
                                if detected_bin:
                                    is_bin = True
                                    content = None

                        emitted += 1
                        yield (
                            SafeFileEntry(
                                rel_path=rel_path,
                                size_bytes=file_size,
                                extension=ext,
                                is_binary=is_bin,
                                is_ignored=is_ign,
                                content=content,
                            ),
                            False,
                        )

                while sub_queue:
                    sub_owner, sub_rel = sub_queue.popleft()
                    with sub_owner:
                        if not truncated and emitted < max_files:
                            yield from walk_fd(sub_owner, sub_rel)
            finally:
                while sub_queue:
                    rem_owner, _ = sub_queue.popleft()
                    rem_owner.close()

        yield from walk_fd(root_owner, "")
        if truncated:
            yield (None, True)


def iter_safe_checkout_entries(
    root_dir: str,
    max_files: int,
    max_size_bytes: int,
    on_after_dir_list: Optional[Callable[[str, List[str]], None]] = None,
) -> Generator[Tuple[Optional[SafeFileEntry], bool], None, None]:
    """
    Platform-safe entry point iterating verified regular files inside a Git checkout
    without pathname-based check-then-use races or double-close handle hazards.
    """
    if os.name == "nt":
        yield from _iter_safe_windows(
            root_dir=root_dir,
            max_files=max_files,
            max_size_bytes=max_size_bytes,
            on_after_dir_list=on_after_dir_list,
        )
    else:
        yield from _iter_safe_posix(
            root_dir=root_dir,
            max_files=max_files,
            max_size_bytes=max_size_bytes,
            on_after_dir_list=on_after_dir_list,
        )
