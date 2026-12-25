"""PDFShrink — compresor de PDF que cuida la calidad."""
from .engine import (NotAPdf, PasswordRequired, PdfShrinkError, Result, compress, compress_file, compress_path,
                     fmt_pct, fmt_size, parse_size)
from .levels import DEFAULT_LEVEL, LADDER, LEVELS

__version__ = "1.0.0"
__all__ = ["compress", "compress_file", "compress_path", "Result", "LEVELS", "LADDER", "DEFAULT_LEVEL",
           "PdfShrinkError", "NotAPdf", "PasswordRequired", "fmt_pct", "fmt_size", "parse_size", "__version__"]
