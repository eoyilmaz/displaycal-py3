"""Filter the output of the ArgyllCMS tools."""

from __future__ import annotations

import re
from typing import Any, ClassVar

from displaycal.worker.interaction import INST_CAL_MSGS


class FilteredStream:
    """Wrap a stream and filter all lines written to it."""

    # Discard the whole line if it is empty after replacing patterns
    discard = ""

    # If one of the triggers is contained in a line, skip the whole line
    triggers: ClassVar[list] = [
        "Place instrument on test window",
        "key to continue",
        "key to retry",
        "key to take a reading",
        "] to read",
        "' to set",
        "' to report",
        "' to toggle",
        " or Q to ",
        "place on the white calibration reference",
        "or place on the calibration reference",
        "read failed due to the sensor being in the wrong position",
        "Ambient filter should be removed",
        "The instrument can be removed from the screen",
        *INST_CAL_MSGS,
    ]

    substitutions: ClassVar[dict] = {
        r"\^\[": "",  # ESC key on Linux/OSX
        "patch ": "Patch ",
        re.compile(r"Point \d+", re.I): "",
    }

    # Strip these patterns from input before writing. Note that this only works
    # on full lines (ending with linesep_in)
    prestrip = ""

    def __init__(
        self,
        stream,
        data_encoding=None,
        file_encoding=None,
        errors="replace",
        discard=None,
        linesep_in="\r\n",
        linesep_out="\n",
        substitutions=None,
        triggers=None,
        prestrip=None,
    ):
        self.stream = stream
        self.data_encoding = data_encoding
        self.file_encoding = file_encoding
        self.errors = errors
        if discard is not None:
            self.discard = discard
        self.linesep_in = linesep_in
        self.linesep_out = linesep_out
        if substitutions is not None:
            self.substitutions = substitutions
        if triggers is not None:
            self.triggers = triggers
        if prestrip is not None:
            self.prestrip = prestrip
        self._buffer = ""

    def __getattr__(self, name: str) -> Any:
        """Get attribute from the wrapped stream.

        Args:
            name (str): The name of the attribute to get.

        Returns:
            Any: The attribute of the wrapped stream.
        """
        return getattr(self.stream, name)

    def write(self, data):
        """Write data to stream, stripping all unwanted output.

        Incoming lines are expected to be delimited by linesep_in.
        """
        if not data:
            return

        if isinstance(data, bytes):
            data = data.decode()

        if self.prestrip and (re.search(self.prestrip, data) or self._buffer):
            if not data.endswith(self.linesep_in):
                # Buffer all data until we see a line ending
                self._buffer += data
                return
            if self._buffer:
                # Assemble the full line from the buffer
                data = self._buffer + data
                self._buffer = ""
            data = re.sub(self.prestrip, "", data)

        lines = []
        for line in data.split(self.linesep_in):
            if line and not re.sub(self.discard, "", line):
                line = ""
            write = True
            for trigger in self.triggers:
                if trigger.lower() in line.lower():
                    write = False
                    break
            if write:
                if self.data_encoding and not isinstance(line, str):
                    line = line.decode(self.data_encoding, self.errors)
                for search in self.substitutions:
                    sub = self.substitutions[search]
                    line = re.sub(search, sub, line)
                if self.file_encoding:
                    line = line.encode(self.file_encoding, self.errors)
                lines.append(line)
        if lines:
            self.stream.write(self.linesep_out.join(lines))


class ProgressFilter:
    """Skip progress lines that are followed by another one.

    Without a terminal, the ArgyllCMS tools print a new line for each patch or
    reading, instead of replacing the last one. Only the last one is worth
    logging.

    Args:
        stream: The stream to write to. Has to be written to line by line.
    """

    progress = re.compile(r"\s*(?:patch \d+ of \d+|[/\\] Current )", re.I)

    def __init__(self, stream) -> None:
        self.stream = stream
        self._last = None

    def write(self, line: str) -> None:
        """Write a line, or keep it until the next one if it's a progress line.

        Args:
            line (str): The line.
        """
        if self.progress.match(line):
            self._last = line
        else:
            self.finish()
            self.stream.write(line)

    def finish(self) -> None:
        """Write the last progress line."""
        if self._last is not None:
            self.stream.write(self._last)
            self._last = None

    def flush(self) -> None:
        """Flush the stream."""
        self.stream.flush()
