"""Download files and extract archives."""

from __future__ import annotations

import http.client
import math
import mimetypes
import os
import random
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from hashlib import sha256
from pathlib import Path
from time import sleep, time

from displaycal import config
from displaycal import localization as lang
from displaycal.config import ISAPP
from displaycal.meta import DOMAIN
from displaycal.options import ALWAYS_FAIL_DOWNLOAD, DEBUG, TEST, TEST_BADSSL, VERBOSE
from displaycal.utils.debughelpers import DownloadError, Error
from displaycal.utils.http_util import get_default_headers
from displaycal.utils.network import LoggingHTTPRedirectHandler, NoHTTPRedirectHandler
from displaycal.utils.os_util import mksfile
from displaycal.utils.streams import TarFileProper
from displaycal.utils.strings import make_filename_safe, safe_str


class DownloadMixin:
    """Download files and extract archives."""

    def download(self, uri, force=False, download_dir=None):
        """Download a file from the specified URI.

        Args:
            uri (str): The URI of the file to download.
            force (bool, optional): If True, forces a re-download even if the
                file exists locally. Defaults to False.
            download_dir (str, optional): Directory to save the downloaded
                file. If None, uses a default download directory.
        """
        # Set timeout to a sane value
        default_timeout = socket.getdefaulttimeout()
        socket.setdefaulttimeout(20)  # 20 seconds
        try:
            max_attempts = 3
            retry_wait = 1.0
            for attempt in range(1, max_attempts + 1):
                result = self._download(uri, force=force, download_dir=download_dir)
                if not isinstance(result, Exception):
                    return result
                if (
                    self.thread_abort
                    or attempt >= max_attempts
                    or not self._is_retryable_download_error(result)
                ):
                    return result
                wait_seconds = retry_wait + random.uniform(0, 0.25)
                retrying = lang.getstr(
                    "download.retrying", (attempt + 1, max_attempts, wait_seconds)
                )
                print(f"{result}\n{retrying}")
                sleep(wait_seconds)
                retry_wait *= 2
                # Ensure next attempt refreshes server state and local file.
                force = True
        finally:
            socket.setdefaulttimeout(default_timeout)

    @staticmethod
    def _is_retryable_download_error(error: Exception) -> bool:
        """Return True for network/transient download errors."""
        return bool(getattr(error, "retryable", False))

    def _download(self, uri, force=False, download_dir=None):
        """Download a file from the specified URI.

        Optional hash verification and progress reporting are available.

        This method handles downloading files (such as ArgyllCMS archives) from
        a given URI. It supports forced downloads, custom download directories,
        and can verify file hashes if available. The method also manages HTTP
        redirects, SSL certificate verification, and provides progress feedback
        during the download.

        Notes:
            - For certain domains, the method always forces a download to
              ensure hash checking.
            - Handles SSL certificate errors and HTTP redirects.
            - If the file already exists and matches the expected size, it is
              not re-downloaded unless forced.
            - If hash verification is enabled, the method checks the downloaded
              file's hash.
            - Provides progress updates during the download process.

        Args:
            uri (str): The URI of the file to download.
            force (bool, optional): If True, forces a re-download even if the
                file exists locally. Defaults to False.
            download_dir (str, optional): Directory to save the downloaded
                file. If None, uses a default download directory.

        Returns:
            str: The path to the downloaded file if successful.
            Exception: An Exception object if the download fails.
        """
        if TEST_BADSSL:
            uri = f"https://{TEST_BADSSL}.badssl.com/"
        orig_uri = uri
        total_size = None
        filename = os.path.basename(uri)
        if not download_dir:
            download_dir = os.path.join(config.DATA_HOME, "dl")
        download_path = os.path.join(download_dir, filename)
        response = None
        hashes = None
        expectedhash_hex = None
        actualhash = None

        def make_download_error(message: str, retryable: bool = False) -> DownloadError:
            error = DownloadError(message, orig_uri)
            error.retryable = retryable
            return error

        is_main_dl = uri.startswith(f"https://{DOMAIN}/download/")
        if is_main_dl:
            # Always force connection to server even if local file exists for
            # displaycal.net/downloads/* and displaycal.net/Argyll/*
            # to force a hash check
            force = True
        if force or not os.path.isfile(download_path):
            cafile = None
            try:
                import ssl
                from ssl import CertificateError, SSLError
            except ImportError:
                CertificateError = ValueError
                SSLError = socket.error
            else:
                if hasattr(ssl, "get_default_verify_paths"):
                    cafile = ssl.get_default_verify_paths().cafile
                    if cafile:
                        print("Using CA file", cafile)
            components = urllib.parse.urlparse(uri)
            # Don't use socket.getservbyname, as it apparently can fail with
            # socket.error under Windows 10 (although why remains a mystery,
            # we're only dealing with HTTP and HTTPS protocols...)
            scheme2port = {"http": 80, "https": 443}
            print(
                lang.getstr(
                    "connecting.to",
                    (
                        f"{components.scheme}://{components.hostname}",
                        components.port or scheme2port.get(components.scheme, "?"),
                    ),
                )
            )
            LoggingHTTPRedirectHandler.newurl = uri
            opener = urllib.request.build_opener(LoggingHTTPRedirectHandler)
            opener.addheaders = list(get_default_headers().items())
            argyllcms_binaries_base = (
                "https://github.com/eoyilmaz/argyllcms-binaries/releases/download/"
            )
            try:
                response = opener.open(uri)
                if ALWAYS_FAIL_DOWNLOAD or TEST_BADSSL:
                    raise urllib.error.URLError("")
                newurl = getattr(LoggingHTTPRedirectHandler, "newurl", uri)
                if not orig_uri.startswith(argyllcms_binaries_base) and (
                    is_main_dl or not newurl.startswith(f"https://{DOMAIN}/")
                ):
                    # Get SHA-256 hashes so we can verify the downloaded file.
                    # Only do this for 3rd party hosts/mirrors (no sense
                    # doing it for files downloaded securely directly from
                    # displaycal.net when that is also the source of our hashes
                    # file, unless we are verifying an existing local app setup
                    # or portable archive). argyllcms-binaries uses the GitHub
                    # API digest field instead (handled below).
                    noredir = urllib.request.build_opener(NoHTTPRedirectHandler)
                    noredir.addheaders = list(get_default_headers().items())
                    hashes = noredir.open(f"https://{DOMAIN}/sha256sums.txt")
            except (
                OSError,
                urllib.error.URLError,
                http.client.HTTPException,
                CertificateError,
                SSLError,
            ) as exception:
                if response:
                    response.close()
                if "CERTIFICATE_VERIFY_FAILED" in safe_str(exception):
                    ekey = "ssl.certificate_verify_failed"
                    if not cafile and ISAPP:
                        ekey += ".root_ca_missing"
                    print(lang.getstr(ekey))
                elif "SSLV3_ALERT_HANDSHAKE_FAILURE" in safe_str(exception):
                    print(lang.getstr("ssl.handshake_failure"))
                elif "SSL:" not in safe_str(exception):
                    exception.retryable = True
                    return exception
                else:
                    print(exception)
                if getattr(LoggingHTTPRedirectHandler, "newurl", uri) != uri:
                    uri = LoggingHTTPRedirectHandler.newurl
                return make_download_error(
                    lang.getstr("download.fail")
                    + " "
                    + lang.getstr("connection.fail", uri),
                    retryable=True,
                )
            uri = response.geturl()
            filename = os.path.basename(Path(uri).name)
            actualhash = sha256()
            if orig_uri.startswith(argyllcms_binaries_base):
                # Use the GitHub API digest field, available for every release
                # asset without any separate upload step.
                # URL: .../releases/download/{version}/{filename}
                path_tail = orig_uri[len("https://github.com/") :]
                parts = path_tail.split("/")
                # parts: ["eoyilmaz", "argyllcms-binaries", "releases",
                #         "download", version, filename]
                if len(parts) >= 6:
                    version, asset_name = parts[4], parts[5]
                    api_url = (
                        "https://api.github.com/repos/eoyilmaz/argyllcms-binaries"
                        f"/releases/tags/{version}"
                    )
                    try:
                        import json

                        api_resp = urllib.request.urlopen(api_url, timeout=20)  # noqa: S310
                        release_data = json.loads(api_resp.read())
                        for asset in release_data.get("assets", []):
                            if asset["name"] == asset_name:
                                digest = asset.get("digest", "")
                                if digest.startswith("sha256:"):
                                    expectedhash_hex = digest[7:].lower()
                                break
                    except (urllib.error.URLError, OSError, KeyError, ValueError):
                        pass
            if hashes:
                # Read max. 64 KB hashes
                hashesdata = hashes.read(1024 * 64)
                hashes.close()
                hashesdict = {}
                for line in hashesdata.splitlines():
                    if not line.strip():
                        continue
                    name_hash = [value.strip() for value in line.split(None, 1)]
                    if len(name_hash) != 2 or b"" in name_hash:
                        response.close()
                        return make_download_error(
                            lang.getstr("file.hash.malformed", filename),
                            retryable=False,
                        )
                    hash_filename = Path(
                        name_hash[1].decode("utf-8", "replace").lstrip("*")
                    )
                    hashesdict[hash_filename.name] = (
                        name_hash[0].decode("ascii", "replace").lower()
                    )
                expectedhash_hex = hashesdict.get(filename)
                if not expectedhash_hex:
                    response.close()
                    return make_download_error(
                        lang.getstr("file.hash.missing", filename), retryable=False
                    )
            total_size = response.info().get("Content-Length")
            if total_size is not None:
                try:
                    total_size = int(total_size)
                except (TypeError, ValueError):
                    return make_download_error(
                        lang.getstr(
                            "download.fail.wrong_size",
                            ("<{}>".format(lang.getstr("unknown")),) * 2,
                        ),
                        retryable=True,
                    )
                else:
                    if not total_size:
                        total_size = None
            contentdispo = response.info().get("Content-Disposition")
            if contentdispo:
                m = re.search(
                    r'filename[*]?=(?:"([^"]+)"|([^\s;]+))', contentdispo, re.I
                )
                if m:
                    filename = (m.group(1) or m.group(2)).strip()
            if not filename:
                filename = make_filename_safe(uri.rstrip("/"), concat=False)
                content_type = response.info().get("Content-Type")
                if content_type:
                    content_type = content_type.split(";", 1)[0]
                ext = mimetypes.guess_extension(content_type or "", False)
                filename += ext or ".html"
            download_path = os.path.join(download_dir, filename)
        if not os.path.isfile(download_path) or (
            total_size is not None and os.stat(download_path).st_size != total_size
        ):
            if not os.path.isdir(download_dir):
                os.makedirs(download_dir)

            # Acquire files safely so no-one but us can mess with them
            download_path = mksfile(download_path)
            tmp_download_path = mksfile(f"{download_path}.download")
            print(lang.getstr("downloading"), uri, "\u2192", download_path)
            self.recent.write(lang.getstr(f"downloading {filename}\n"))
            min_chunk_size = 1024 * 8
            chunk_size = min_chunk_size
            bytes_so_far = 0
            prev_bytes_so_far = 0
            unit = "Bytes"
            unit_size = 1.0
            if total_size and total_size > 1048576:
                unit = "MiB"
                unit_size = 1048576.0
            elif total_size and total_size > 1024:
                unit = "KiB"
                unit_size = 1024.0

            ts = time()
            bps = 0

            prev_percent = -1
            update_ts = time()
            fps = 20
            frametime = 1.0 / fps

            download_file_exception = None
            download_succeeded = False
            try:
                with open(tmp_download_path, "wb+") as tmp_download_file:
                    while True:
                        if self.thread_abort:
                            print(lang.getstr("aborted"))
                            return False
                        chunk = response.read(chunk_size)
                        if not chunk:
                            break
                        bytes_read = len(chunk)
                        bytes_so_far += bytes_read
                        tmp_download_file.write(chunk)
                        if expectedhash_hex:
                            actualhash.update(chunk)

                        # Determine data rate
                        tdiff = time() - ts
                        if tdiff >= 1:
                            bps = (bytes_so_far - prev_bytes_so_far) / tdiff
                            prev_bytes_so_far = bytes_so_far
                            ts = time()
                        elif not bps:
                            bps = bytes_so_far / tdiff if tdiff else bytes_read
                        bps_unit = "Bytes"
                        bps_unit_size = 1.0
                        if bps > 1048576:
                            bps_unit = "MiB"
                            bps_unit_size = 1048576.0
                        elif bps > 1024:
                            bps_unit = "KiB"
                            bps_unit_size = 1024.0

                        if total_size:
                            percent = math.floor(float(bytes_so_far) / total_size * 100)
                            if (
                                percent > prev_percent
                                or time() >= update_ts + frametime
                            ):
                                self.lastmsg.write(
                                    f"\r{percent:d}% ({bytes_so_far / unit_size:.1f} "
                                    f"/ {total_size / unit_size:.1f} {unit}, "
                                    f"{round(bps / bps_unit_size, 2):.2f} {bps_unit}/s)"
                                )
                                prev_percent = percent
                                update_ts = time()
                        elif time() >= update_ts + frametime:
                            if bytes_so_far > 1048576 > unit_size:
                                unit = "MiB"
                                unit_size = 1048576.0
                            elif bytes_so_far > 1024 > unit_size:
                                unit = "KiB"
                                unit_size = 1024.0
                            self.lastmsg.write(
                                f"\r{bytes_so_far / unit_size:.1f} {unit} "
                                f"({round(bps / bps_unit_size, 2):.2f} "
                                f"{bps_unit}/s)"
                            )
                            update_ts = time()

                        # Adjust chunk size based on DL rate
                        if int(bps / fps) > chunk_size or min_chunk_size <= int(
                            bps / fps
                        ) < int(chunk_size * 0.75):
                            if DEBUG or TEST or VERBOSE > 1:
                                print(
                                    "Download buffer size changed from "
                                    f"{chunk_size / 1024.0:0.0f} KB to "
                                    f"{bps / fps / 1024:0.0f} KB"
                                )
                            chunk_size = int(bps / fps)

                    if not bytes_so_far:
                        return make_download_error(
                            lang.getstr("download.fail.empty_response", uri),
                            retryable=True,
                        )
                    if total_size is not None and bytes_so_far != total_size:
                        return make_download_error(
                            lang.getstr(
                                "download.fail.wrong_size", (total_size, bytes_so_far)
                            ),
                            retryable=True,
                        )
                    if total_size is None or bytes_so_far == total_size:
                        # Successful download, persist and atomically place file.
                        download_succeeded = True
                        tmp_download_file.flush()
                        os.fsync(tmp_download_file.fileno())

                if download_succeeded:
                    try:
                        os.replace(tmp_download_path, download_path)
                    except OSError as e:
                        return e
                    print(lang.getstr("success"))
            finally:
                if response:
                    response.close()
                if (
                    self.thread_abort
                    or download_file_exception
                    or not download_succeeded
                ):
                    # Remove destination file if download aborted, incomplete
                    # or there was an error writing destination.
                    try:
                        os.remove(download_path)
                    except OSError as exception:
                        print(exception)
                if not download_succeeded:
                    try:
                        os.remove(tmp_download_path)
                    except OSError as exception:
                        print(exception)
        else:
            # File already exists
            if response:
                response.close()
            if expectedhash_hex:
                # Verify hash. Get hash of existing file
                with open(download_path, "rb") as download_file:
                    while True:
                        chunk = download_file.read(1024 * 1024)
                        if not chunk:
                            break
                        actualhash.update(chunk)
        if expectedhash_hex:
            # Verify hash. Compare to expected hash
            actualhash_hex = actualhash.hexdigest().lower()
            if actualhash_hex != expectedhash_hex:
                if os.path.isfile(download_path):
                    os.remove(download_path)
                return Error(
                    lang.getstr(
                        "file.hash.verification.fail",
                        (
                            download_path,
                            f"SHA-256= {expectedhash_hex}",
                            f"SHA-256= {actualhash_hex}",
                        ),
                    )
                )
            print(f"Verified hash SHA-256= {actualhash_hex}")
        return download_path

    def extract_archive(self, filename):
        """Extract the contents of a ZIP or TGZ archive file.

        Notes:
            - For ZIP files, files are extracted using the `zipfile.ZipFile`
              class.
            - For TGZ files, files are extracted using the `TarFileProper.open`
              method.
            - The method ensures that all extracted files remain within the
              intended output directory to prevent directory traversal
              vulnerabilities.
            - If the archive is invalid or extraction fails, the method may
              delete the archive file.

        Args:
            filename (str): The path to the archive file to extract. Supported
                formats are .zip and .tgz.

        Raises:
            EOFError: If the archive file is incomplete or corrupted (e.g.,
                unexpected end of file).
            Exception: If a file in the archive would be extracted outside the
                intended directory.

        Returns:
            list: A list of extracted file paths. If the archive is invalid or
                extraction fails, returns an empty list or an Exception.

        """
        extracted = []
        if filename.lower().endswith(".zip"):
            cls = zipfile.ZipFile
            mode = "r"
        elif filename.lower().endswith(".tgz"):
            cls = TarFileProper.open  # classmethod
            mode = "r:gz"
        else:
            return extracted
        try:
            with cls(filename, mode) as z:
                outdir = os.path.realpath(os.path.dirname(filename))
                method = z.getnames if cls is not zipfile.ZipFile else z.namelist
                names = method()
                names.sort()
                extracted = [
                    os.path.join(outdir, os.path.normpath(name)) for name in names
                ]
                if names:
                    name0 = os.path.normpath(names[0])
                for outpath in extracted:
                    if not os.path.realpath(outpath).startswith(
                        os.path.join(outdir, name0)
                    ):
                        return Error(lang.getstr("file.invalid") + "\n" + filename)
                if cls is not zipfile.ZipFile:
                    z.extractall(outdir)
                else:
                    for name in names:
                        # If the ZIP file was created with Unicode names stored
                        # in the file, 'name' will already be Unicode.
                        # Otherwise, it'll either be 7-bit ASCII or (legacy)
                        # cp437 encoding
                        outname = name
                        outpath = os.path.join(outdir, os.path.normpath(outname))
                        if outname.endswith("/"):
                            if not os.path.isdir(outpath):
                                os.makedirs(outpath)
                        elif not os.path.isfile(outpath):
                            with open(outpath, "wb") as outfile:
                                outfile.write(z.read(name))
        except Exception:
            # Corrupt/incomplete archive. Delete it so a retry gets a clean file.
            if os.path.isfile(filename):
                print(lang.getstr("archive.extract.fail.delete", filename))
                os.remove(filename)
            raise
        return extracted
