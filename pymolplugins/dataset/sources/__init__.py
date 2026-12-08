"""Dataset source adapters (CSV, local directory, and SSH)."""

from .csv_source import (
    AUTO_DELIMITER,
    CSVSource,
    DEFAULT_ENCODING,
    CsvDatasetSource,
    CsvReadCancelled,
    CsvSourceConfig,
    CsvSourceError,
    load_csv_dataset,
    read_csv_header,
)
from .directory import (
    DEFAULT_STRUCTURE_PATTERN,
    DIRECTORY_COLUMNS,
    DirectoryDatasetSource,
    DirectorySource,
    DirectorySourceConfig,
    DirectorySourceError,
    directory_entry_id,
    load_directory_dataset,
)
from .ssh_source import (
    SshPathResolution,
    load_ssh_directory,
    resolve_ssh_dataset,
)


__all__ = [
    "AUTO_DELIMITER",
    "CSVSource",
    "DEFAULT_ENCODING",
    "DEFAULT_STRUCTURE_PATTERN",
    "DIRECTORY_COLUMNS",
    "CsvDatasetSource",
    "CsvReadCancelled",
    "CsvSourceConfig",
    "CsvSourceError",
    "DirectoryDatasetSource",
    "DirectorySource",
    "DirectorySourceConfig",
    "DirectorySourceError",
    "SshPathResolution",
    "directory_entry_id",
    "load_csv_dataset",
    "load_directory_dataset",
    "load_ssh_directory",
    "read_csv_header",
    "resolve_ssh_dataset",
]
